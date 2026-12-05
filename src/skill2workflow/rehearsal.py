"""Shared loopback rehearsal boundaries and the two-approval walkthrough."""

import json
import socket
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from secrets import token_hex
from socketserver import TCPServer
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from .compiler import compile_ir_to_workflow
from .connectors import ConnectorRuntime
from .control_plane import LocalControlPlane, _current_waiting_sequence
from .example_skills import read_example_skill
from .parser import parse_skill_text
from .retry_policy import effective_retry_policy


_STAGES = ("prepare", "commit")
_PLACEHOLDER = "https://example.invalid"


def _bound_plan(name, origin, steps, *, retry_policies=None):
    """Match a fixed path in the compiled Skill before rebinding its reserved targets."""
    workflow = compile_ir_to_workflow(parse_skill_text(read_example_skill(name)))
    nodes = {n["id"]: n for n in workflow["nodes"]}
    invalid = "bundled Skill does not match the " + name + " rehearsal"
    current = nodes[workflow["entry"]]
    ordered = []
    if current["type"] != "start":
        raise ValueError(invalid)
    for kind, path in steps:
        current = nodes.get(current.get("on_success"), {})
        if (current.get("type") != ("tool_call" if path else kind) or current.get("on_fallback")
                or nodes.get(current.get("on_failure"), {}).get("type") != "failure"):
            raise ValueError(invalid)
        if path:
            binding = current["connector"]
            request = binding.get("request") or {}
            policy = effective_retry_policy(current.get("retry"), workflow.get("policies"))
            expected = (retry_policies or {}).get(path, {"max_attempts": 0})
            if (binding["id"] != kind or request.get("method", "GET") != ("POST" if kind == "http" else "GET")
                    or any(policy[key] != value for key, value in expected.items())
                    or request.get("url") != _PLACEHOLDER + path or request.get("allowed_origins") != [_PLACEHOLDER]):
                raise ValueError(invalid)
            request.update(url=origin + path, allowed_origins=[origin])
        ordered.append(current)
    if nodes.get(current.get("on_success"), {}).get("type") != "end":
        raise ValueError(invalid)
    return workflow, ordered


class _Receiver(TCPServer):
    """One bounded local connection at a time; even a partial request cannot hold exit open."""

    def __init__(self, handler):
        self.lock, self.peer, self.stopping = Lock(), None, False
        super().__init__(("127.0.0.1", 0), handler)  # numeric IPv4, no reverse DNS

    def finish_request(self, request, address):
        with self.lock:
            if self.stopping:
                return
            self.peer = request
        try:
            super().finish_request(request, address)
        finally:
            with self.lock:
                self.peer = None

    def shutdown(self):
        with self.lock:
            self.stopping = True
            if self.peer is not None:
                with suppress(OSError):
                    self.peer.shutdown(socket.SHUT_RDWR)
        super().shutdown()

    def handle_error(self, request, client_address):
        pass  # A disconnected peer is not part of the rehearsal transcript.


class _FixtureHandler(BaseHTTPRequestHandler):
    timeout = 2

    def bounded_json(self):
        sizes = self.headers.get_all("Content-Length") or []
        if (len(sizes) == 1 and len(sizes[0]) <= 3 and sizes[0].isascii() and sizes[0].isdigit()
                and int(sizes[0]) <= 256 and "Transfer-Encoding" not in self.headers):
            with suppress(ValueError, UnicodeError):
                return json.loads(self.rfile.read(int(sizes[0])))
        return None

    def reply(self, status, payload=b"{}"):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@contextmanager
def _receiver(case_id):
    received = []

    class Handler(_FixtureHandler):
        def do_POST(self):
            ok = False
            if len(received) < len(_STAGES):
                stage = _STAGES[len(received)]
                if self.path == "/" + stage:
                    ok = self.bounded_json() == {"case_id": case_id, "stage": stage}
                    if ok:
                        received.append(stage)
            self.reply(200 if ok else 400)

    with _serving(Handler) as origin:
        yield origin, received


@contextmanager
def _serving(handler):
    with _Receiver(handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_address[1])
        finally:
            server.shutdown()
            thread.join()


def _choice(stdin, stdout):
    while True:
        print("Type approve, reject, or quit:", file=stdout, flush=True)
        line = stdin.readline(64)
        if not line:
            return "eof"
        if len(line) >= 64:
            return "invalid"
        choice = line.strip().lower()
        if choice in ("approve", "reject", "quit"):
            return choice
        print("No decision recorded. Enter one of the three words.", file=stdout)


def _observed(received, stdout):
    print("Receiver observed: " + (", ".join("POST /" + s for s in received) or "no requests"), file=stdout)


def _start(workflow, root, origin, inputs, name, stdout, credentials=None):
    control = LocalControlPlane(Path(root), storage="sqlite", credential_provider=credentials,
                                connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]))
    control.publish_workflow(workflow)
    print(f"Compiled the bundled {name} Skill and published it to temporary SQLite.", file=stdout)
    meta = workflow["workflow"]
    receipt = control.trigger_workflow({"workflow_id": meta["id"], "version": meta["version"],
        "source": "local-rehearsal", "idempotency_key": "first-run", "input": inputs})
    return control, control.get_run(receipt["run_id"])


def _audit_choices(control, run_id, choices, stdout, show_observed):
    rows = control.list_audit_events(run_id=run_id, event_type="run_resumed", limit=3)
    recorded = [row.get("approved") for row in rows]
    if any(type(value) is not bool for value in recorded) or recorded != choices:
        show_observed()
        raise ValueError("SQLite audit did not confirm the expected decisions; stopping the rehearsal")
    print("SQLite audit: " + ", ".join("approved" if v else "rejected" for v in recorded), file=stdout)


def rehearse_two_stage(stdin, stdout, stderr):
    case_id = token_hex(12)  # only this run's bounded synthetic payload counts as evidence
    print("Two approvals, two local HTTP actions. No external provider. Temporary state is removed on exit.", file=stdout)
    try:
        with TemporaryDirectory(prefix="skill2workflow-rehearsal-") as temp, _receiver(case_id) as (origin, received):
            workflow, (first, _, second, _) = _bound_plan("two-stage-http", origin, (
                ("human_gate", None), ("http", "/prepare"), ("human_gate", None), ("http", "/commit")))
            gates = [first["id"], second["id"]]
            control, run = _start(workflow, temp, origin, {"case_id": case_id}, "two-stage-http", stdout)
            choices = []
            for index, stage in enumerate(_STAGES):
                seq = _current_waiting_sequence(run)
                if seq is None or run["current_node"] != gates[index] or received != list(_STAGES[:index]):
                    raise ValueError("rehearsal did not reach its expected waiting gate")
                _observed(received, stdout)
                print(f"Gate {index + 1} of 2: approve to send POST /{stage}; reject to stop.", file=stdout)
                if index:
                    print("Rejecting now does not undo POST /prepare.", file=stdout)
                choice = _choice(stdin, stdout)
                if choice not in ("approve", "reject"):
                    print("Stopped while waiting. No decision submitted at this gate.", file=stdout)
                    _observed(received, stdout)
                    return 0 if choice == "quit" else 1
                approved = choice == "approve"
                run = control.resume_published_run(run["run_id"], approved=approved, expected_waiting_sequence=seq)
                choices.append(approved)
                _audit_choices(control, run["run_id"], choices, stdout, lambda: _observed(received, stdout))
                if not approved or index == 1:
                    expected = list(_STAGES[:index + int(approved)])
                    if received != expected or run["status"] != ("completed" if approved else "failed"):
                        raise ValueError("rehearsal result did not match the local receiver; completion not verified")
                    print("Run status: " + run["status"] + (" (gate rejected)" if not approved else ""), file=stdout)
                    break
            _observed(received, stdout)
            return 0
    except KeyboardInterrupt:
        print("\nRehearsal interrupted. No further decision will be submitted.", file=stderr)
        return 130
