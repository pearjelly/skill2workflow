"""Process and loopback lifecycle shared by checkout verification journeys."""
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


def source_environment():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(ROOT / "src"), env.get("PYTHONPATH"))))
    return env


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


def stop_service(process, *, diagnose_timeout=False):
    if process.poll() is None:
        process.terminate()
    try:
        _, stderr = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        if diagnose_timeout:
            # The five-second deadline already expired. Never read or log the service payload.
            try:
                print(f"service stop timeout: {_timeout_state(process)}", file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass
        process.kill()
        process.communicate(timeout=5)
        raise RuntimeError("service did not stop after SIGTERM") from None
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


def linear_workflow(workflow_id, name, version="0.1.0", *, start_title="Start"):
    return {
        "schema_version": "0.1.0",
        "workflow": {"id": workflow_id, "name": name, "version": version, "status": "draft"},
        "entry": "start",
        "nodes": [{"id": "start", "type": "start", "title": start_title, "on_success": "end"},
                  {"id": "end", "type": "end", "title": "End"}],
        "edges": [{"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}],
    }


def approval_workflow(workflow_id, name, version="0.1.0"):
    flow = linear_workflow(workflow_id, name, version)
    flow["nodes"][0]["on_success"] = "review"
    flow["nodes"][1:1] = [
        {"id": "review", "type": "human_gate", "title": "Review", "on_success": "end", "on_failure": "failure"},
        {"id": "failure", "type": "failure", "title": "Failure"},
    ]
    flow["edges"] = [
        {"id": "edge_start_review", "from": "start", "to": "review", "label": "next"},
        {"id": "edge_review_end", "from": "review", "to": "end", "label": "next"},
        {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "failure"},
    ]
    return flow


def write_config(path, state_dir, token_file, credential_dir, port, *, hold_dispatch=False):
    from skill2workflow.service import SERVICE_SCHEMA_VERSION
    runtime = {"state_dir": str(state_dir), "storage": "sqlite"}
    if hold_dispatch:
        runtime["recurring_dispatch_enabled"] = False
    config = {"schema_version": SERVICE_SCHEMA_VERSION, "service": {"host": "127.0.0.1", "port": port},
              "runtime": runtime, "auth": {"provider": "bearer_token_file", "token_file": str(token_file)},
              "credentials": {"provider": "directory", "directory": str(credential_dir)}}
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    path.chmod(0o600)
    return path


def open_json(request, *, timeout=2):
    import urllib.error
    import urllib.request
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, json.loads(response.read().decode("utf-8"))


def request_json(url, method="GET", payload=None, token=None, *, timeout=2):
    import urllib.request
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return open_json(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout)
