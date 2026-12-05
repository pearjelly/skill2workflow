"""Rehearse the shipped HTTP action and verify its business result, entirely on loopback."""

from contextlib import contextmanager
from secrets import token_hex
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from .control_plane import _current_waiting_sequence
from .credentials import StaticCredentialProvider
from .rehearsal import _FixtureHandler, _audit_choices, _bound_plan, _choice, _serving, _start


_REQUESTS = ("POST /tasks", "GET /tasks/status")
_TITLE = "Example task"


@contextmanager
def _task_receiver(record_id, token, ready):
    received = []

    class Handler(_FixtureHandler):
        def do_POST(self):
            if (self.headers.get_all("Authorization") != [token] or received or self.path != "/tasks"
                    or self.bounded_json() != {"source": "skill2workflow", "id": record_id, "title": _TITLE}):
                return self.reply(400)
            received.append(_REQUESTS[0])
            self.reply(201)

        def do_GET(self):
            if (self.headers.get_all("Authorization") != [token] or received != [_REQUESTS[0]]
                    or self.path != "/tasks/status?" + urlencode({"id": record_id})):
                return self.reply(400)
            received.append(_REQUESTS[1])
            self.reply(200, b'{"ready":true}' if ready else b'{"ready":false}')

    with _serving(Handler) as origin:
        yield origin, received


def _action_plan(origin):
    workflow, steps = _bound_plan("http-action-flow", origin, (
        ("human_gate", None), ("http", "/tasks"), ("http_assert", "/tasks/status"), ("step", None)))
    checks = steps[2]["connector"].get("assertions", [])
    credential = [{"target": "header", "name": "Authorization", "handle": "task_api_token"}]
    if (len(checks) != 1 or checks[0].get("path") != "/ready" or checks[0].get("equals") is not True
            or any(step["connector"].get("credentials") != credential for step in steps[1:3])):
        raise ValueError("bundled Skill does not match the http-action-flow rehearsal")
    return workflow, [step["id"] for step in steps]


def _show_result(run, ids, approved, ready, received, stdout):
    _, post_id, assertion_id, delivery_id = ids
    results = run.get("node_results")
    invalid = "stored run does not confirm the expected rehearsal evidence"
    if not isinstance(results, dict):
        raise ValueError(invalid)
    if not approved:
        if run["status"] != "failed" or received or any(n in results for n in ids[1:]):
            raise ValueError(invalid)
        print("Run status: failed (gate rejected). Neither HTTP request ran.", file=stdout)
        return

    post, check = results.get(post_id, {}), results.get(assertion_id, {})
    if not isinstance(post, dict) or not isinstance(check, dict):
        raise ValueError(invalid)
    action_output, check_output = post.get("output", {}), check.get("output", {})
    if not isinstance(action_output, dict) or not isinstance(check_output, dict):
        raise ValueError(invalid)
    matched = check_output.get("matched")
    delivery = results.get(delivery_id, {})
    if (received != list(_REQUESTS) or post.get("status") != "completed" or type(action_output.get("status_code")) is not int
            or action_output["status_code"] != 201 or type(check_output.get("status_code")) is not int
            or check_output["status_code"] != 200 or type(check_output.get("assertion_count")) is not int
            or check_output["assertion_count"] != 1 or matched is not ready
            or check.get("status") != ("completed" if matched else "failed")
            or (not matched and check.get("error") != "http assertion did not match")
            or run["status"] != ("completed" if matched else "failed")
            or (matched and (not isinstance(delivery, dict) or delivery.get("status") != "completed"))
            or (not matched and delivery_id in results)):
        raise ValueError(invalid)
    print(f"POST /tasks: HTTP {action_output['status_code']} (accepted)", file=stdout)
    print(f"GET /tasks/status: HTTP {check_output['status_code']}", file=stdout)
    print("Assertion /ready == true: " + ("matched" if matched else "not matched"), file=stdout)
    print("Delivery step: " + ("recorded (progress only; no external delivery)." if matched else
                               "not reached. The accepted POST was not rolled back."), file=stdout)
    print("Run status: " + run["status"], file=stdout)


def rehearse_http_action(stdin, stdout, stderr, *, ready):
    record_id, token = token_hex(12), token_hex(24)
    print("One approval, one POST, then a JSON check. Local fixture only; temporary state is removed on exit.", file=stdout)
    try:
        with TemporaryDirectory(prefix="skill2workflow-rehearsal-") as root, _task_receiver(record_id, token, ready) as fixture:
            origin, received = fixture
            workflow, ids = _action_plan(origin)
            control, run = _start(workflow, root, origin, {"record_id": record_id, "title": _TITLE}, "http-action-flow",
                                  stdout, credentials=StaticCredentialProvider({"task_api_token": token}))
            seq = _current_waiting_sequence(run)
            if seq is None or run["current_node"] != ids[0] or received:
                raise ValueError("rehearsal did not reach its expected waiting gate")

            def show_observed():
                print("Receiver observed: " + (", ".join(received) or "no requests"), file=stdout)

            show_observed()
            print("Local provider scenario: ready=" + ("true" if ready else "false") + ".", file=stdout)
            print("Gate 1 of 1: approve POST /tasks and GET /tasks/status for the same synthetic record, or reject both.", file=stdout)
            choice = _choice(stdin, stdout)
            if choice not in ("approve", "reject"):
                print("Stopped while waiting. No decision submitted at this gate.", file=stdout)
                return 0 if choice == "quit" else 1
            approved = choice == "approve"
            control.resume_published_run(run["run_id"], approved=approved, expected_waiting_sequence=seq)
            _audit_choices(control, run["run_id"], [approved], stdout, show_observed)
            show_observed()
            _show_result(control.get_run(run["run_id"]), ids, approved, ready, received, stdout)
            return 0
    except KeyboardInterrupt:
        print("\nRehearsal interrupted. No further decision will be submitted.", file=stderr)
        return 130
