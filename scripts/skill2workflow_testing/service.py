"""Process and loopback lifecycle shared by checkout verification journeys."""
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[2]


def available_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def source_environment(root=ROOT):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root / "src"), env.get("PYTHONPATH"))))
    return env


class SmokeCLI:
    """Run a selected CLI in the source or isolated installed environment of a drill."""

    def __init__(self, command, directory, environment):
        self.command = command
        self.directory = directory
        self.environment = environment

    def run(self, *args, timeout=10, input=None):
        return subprocess.run([*self.command, *map(str, args)], cwd=str(self.directory), env=self.environment,
                              input=input, capture_output=True, text=True, timeout=timeout)

    def checked(self, *args, failure, expected=0, timeout=10):
        result = self.run(*args, timeout=timeout)
        if result.returncode != expected:
            raise RuntimeError(failure)
        return result

    @contextmanager
    def service(self, config):
        child = subprocess.Popen([*self.command, "service", "--config", str(config)], cwd=str(self.directory),
                                 env=self.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            yield child
        finally:
            try:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
            finally:
                child.stdout.close()
                child.stderr.close()


def run_source_cli(*args, timeout=10):
    cli = SmokeCLI([sys.executable, "-m", "skill2workflow.cli"], ROOT, source_environment())
    return cli.run(*args, timeout=timeout)


def start_service(config_path, *, capture_stdout=False, capture_stderr=True):
    return subprocess.Popen([sys.executable, "-m", "skill2workflow.cli", "service", "--config", str(config_path)],
                            cwd=ROOT, env=source_environment(), text=True,
                            stderr=subprocess.PIPE if capture_stderr else subprocess.DEVNULL,
                            stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL)


def _timeout_state(process):
    child = "running" if process.poll() is None else "exited"
    wait = "unavailable"
    if child == "running" and sys.platform.startswith("linux"):
        try:
            channel = Path(f"/proc/{process.pid}/wchan").read_text().strip()
            wait = next((label for fragment, label in (
                ("futex", "lock"), ("poll", "poll"), ("pipe", "pipe"), ("sock", "socket"),
                ("io_schedule", "disk"), ("sleep", "sleep"), ("wait", "wait"),
            ) if fragment in channel), "running_or_hidden" if channel == "0" else "other")
        except OSError:
            pass
    writer, queued = "unavailable", "unavailable"
    try:
        import array
        import fcntl
        import select
        import termios

        fd = process.stderr.fileno()
        pending = array.array("i", [0])
        fcntl.ioctl(fd, termios.FIONREAD, pending)
        queued = str(pending[0])
        poller = select.poll()
        poller.register(fd, select.POLLHUP)
        writer = "closed" if any(events & select.POLLHUP for _, events in poller.poll(0)) else "open"
    except (AttributeError, ImportError, OSError, ValueError):
        pass
    return f"child={child} kernel_wait={wait} stderr_writer={writer} queued_stderr_bytes={queued}"


def collect_service_output(process):
    """Drain both output streams while the service handles SIGTERM."""
    if process.poll() is None:
        process.terminate()
    try:
        return process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        # The five-second deadline already expired. Never read or log the service payload.
        try:
            print(f"service stop timeout: {_timeout_state(process)}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
        process.kill()
        process.communicate(timeout=5)
        raise RuntimeError("service did not stop after SIGTERM") from None


def stop_service(process):
    _, stderr = collect_service_output(process)
    return process.returncode, stderr or ""


def wait_until_ready(port, process, timeout=5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError(f"service stopped before readiness (exit {process.returncode})")
        conn = HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            conn.request("GET", "/readyz")
            response = conn.getresponse()
            if response.status == 200 and json.loads(response.read()).get("status") == "ready":
                return True
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.05)
    raise RuntimeError("service readiness timed out")


@contextmanager
def ready_service(config_path, port):
    """Yield a real service after readiness and wait for SIGTERM/exit on every path."""
    process = start_service(config_path)
    try:
        wait_until_ready(port, process)
        yield process
    finally:
        stop_service(process)


def linear_workflow(workflow_id, name, version="0.1.0", *, start_title="Start"):
    return {
        "schema_version": "0.1.0",
        "workflow": {"id": workflow_id, "name": name, "version": version, "status": "draft"},
        "entry": "start",
        "nodes": [{"id": "start", "type": "start", "title": start_title, "on_success": "end"},
                  {"id": "end", "type": "end", "title": "End"}],
        "edges": [{"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}],
    }


def _action_workflow(workflow_id, name, version, action, edge_name):
    node_id = action["id"]
    flow = linear_workflow(workflow_id, name, version)
    flow["nodes"][0]["on_success"] = node_id
    flow["nodes"][1:1] = [
        {**action, "on_success": "end", "on_failure": "failure"},
        {"id": "failure", "type": "failure", "title": "Failure"},
    ]
    flow["edges"] = [
        {"id": f"edge_start_{edge_name}", "from": "start", "to": node_id, "label": "next"},
        {"id": f"edge_{edge_name}_end", "from": node_id, "to": "end", "label": "next"},
        {"id": f"edge_{edge_name}_failure", "from": node_id, "to": "failure", "label": "failure"},
    ]
    return flow


def approval_workflow(workflow_id, name, version="0.1.0"):
    gate = {"id": "review", "type": "human_gate", "title": "Review"}
    return _action_workflow(workflow_id, name, version, gate, "review")


def tool_workflow(version, workflow_id, name, node_id, title, connector):
    action = {"id": node_id, "type": "tool_call", "title": title, "connector": connector}
    return _action_workflow(workflow_id, name, version, action, "call")


def cancellation_workflow(workflow_id, name, *, connector=None):
    if connector is None:
        flow = approval_workflow(workflow_id, name)
        flow["nodes"][1]["connector"] = {"id": "manual", "kind": "manual"}
        flow["edges"][1]["label"] = "approved"
        flow["edges"][2]["label"] = "rejected"
    else:
        flow = tool_workflow("0.1.0", workflow_id, name, "call", "call", connector)
        flow["edges"][1]["label"] = "success"
    for node in flow["nodes"]:
        node["title"] = node["id"]
    return flow


def recovery_workflow(workflow_id, name, steps, *, version="0.1.0", end_title="Done", failure_title="Failed"):
    """Start at the interrupted action and give each action a failure exit."""
    nodes, edges = [], []
    for index, step in enumerate(steps):
        successor = steps[index + 1]["id"] if index + 1 < len(steps) else "end"
        nodes.append({**step, "on_success": successor, "on_failure": "failure"})
        for target, label in ((successor, "next"), ("failure", "failure")):
            edges.append({"id": f"edge_{step['id']}_{target}", "from": step["id"], "to": target, "label": label})
    nodes.extend([{"id": "end", "type": "end", "title": end_title},
                  {"id": "failure", "type": "failure", "title": failure_title}])
    return {
        "schema_version": "0.1.0",
        "workflow": {"id": workflow_id, "name": name, "version": version, "status": "draft"},
        "entry": steps[0]["id"], "nodes": nodes, "edges": edges,
    }


def recovery_gate(workflow_id, name):
    return recovery_workflow(workflow_id, name, [{"id": "review", "type": "human_gate", "title": "Review"}])


def service_credentials(work_dir, token, *, exist_ok=False):
    directory = work_dir / "credentials"
    directory.mkdir(parents=True, exist_ok=exist_ok)
    directory.chmod(0o700)
    token_file = work_dir / "ingress.token"
    token_file.write_text(token, encoding="utf-8")
    token_file.chmod(0o600)
    return token_file, directory


def write_config(path, state_dir, token_file, credential_dir, port, *, hold_dispatch=False, owner_only=True):
    from skill2workflow.service import SERVICE_SCHEMA_VERSION
    runtime = {"state_dir": str(state_dir), "storage": "sqlite"}
    if hold_dispatch:
        runtime["recurring_dispatch_enabled"] = False
    config = {"schema_version": SERVICE_SCHEMA_VERSION, "service": {"host": "127.0.0.1", "port": port},
              "runtime": runtime, "auth": {"provider": "bearer_token_file", "token_file": str(token_file)},
              "credentials": {"provider": "directory", "directory": str(credential_dir)}}
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    if owner_only:
        path.chmod(0o600)
    return path


def request_bytes(url, method="GET", payload=None, token=None, *, timeout=2, require_success=False):
    import urllib.error
    import urllib.request
    try:
        response = urllib.request.urlopen(_request(url, method, payload, token), timeout=timeout)
    except urllib.error.HTTPError as error:
        if require_success:
            raise
        response = error
    with response:
        return response.status, response.read()


def request_text(url, token=None, *, timeout=2, require_success=False):
    status, data = request_bytes(url, token=token, timeout=timeout, require_success=require_success)
    return status, data.decode("utf-8")


def post_webhook(port, workflow_id, key, token):
    """Return the status and body so each cutover drill checks its own contract."""
    url = f"http://127.0.0.1:{port}/webhooks/{workflow_id}/0.1.0"
    return request_bytes(url, "POST", {"idempotency_key": key}, token)


def seed_trigger(workflow_id, key, *, source="", inputs=None):
    trigger = {"workflow_id": workflow_id, "version": "0.1.0", "idempotency_key": key,
               "input": {} if inputs is None else inputs}
    if source:
        trigger["source"] = source
    return trigger


def _request(url, method, payload, token):
    import urllib.request
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, data=data, headers=headers, method=method)


def request_json(url, method="GET", payload=None, token=None, *, timeout=2, require_success=False):
    status, data = request_bytes(url, method, payload, token, timeout=timeout, require_success=require_success)
    return status, json.loads(data.decode("utf-8"))
