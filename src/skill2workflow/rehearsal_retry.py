"""Demonstrate an ambiguous POST response and a provider-owned operation key."""

from secrets import token_hex
from tempfile import TemporaryDirectory

from .control_plane import _current_waiting_sequence
from .rehearsal import _FixtureHandler, _audit_choices, _bound_plan, _choice, _serving, _start
from .run_http_results import project_run_http_results, render_run_http_results


def rehearse_operation_retry(stdin, stdout, stderr):
    inputs = {"operation_id": token_hex(16), "title": "Example operation"}
    writes, responses = {}, []

    class Provider(_FixtureHandler):
        def do_POST(self):
            body = self.bounded_json()
            if self.path != "/operations" or body != inputs or len(responses) >= 2:
                return self.reply(400)
            key = body["operation_id"]
            if key not in writes:
                writes[key] = body["title"]
                status = 503  # The effect happened; the reply does not confirm it.
            else:
                status = 200
            responses.append(status)
            self.reply(status)

    def observed():
        n = len(writes)
        print(f"Local receiver: {len(responses)} POST requests; {n} provider write{'s' if n != 1 else ''}.", file=stdout)

    print("Local retry rehearsal. Temporary state only; no external provider or credentials.", file=stdout)
    try:
        with TemporaryDirectory(prefix="skill2workflow-rehearsal-") as root, _serving(Provider) as origin:
            name = "http-operation-retry"
            workflow, (gate, post) = _bound_plan(name, origin, (("human_gate", None), ("http", "/operations")),
                                                   retry_policies={"/operations": {"max_attempts": 1, "backoff_ms": 25}})
            control, run = _start(workflow, root, origin, inputs, name, stdout)
            sequence = _current_waiting_sequence(run)
            if sequence is None or run["current_node"] != gate["id"] or writes or responses:
                raise ValueError("rehearsal did not reach the expected gate before dispatch")
            print("Approve one POST and up to one retry for the same operation, or reject both.", file=stdout)
            decision = _choice(stdin, stdout)
            if decision not in ("approve", "reject"):
                print("Stopped while waiting. No decision submitted.", file=stdout)
                observed()
                return 0 if decision == "quit" else 1
            approved = decision == "approve"
            control.resume_published_run(run["run_id"], approved=approved, expected_waiting_sequence=sequence)
            _audit_choices(control, run["run_id"], [approved], stdout, observed)
            saved = control.get_run(run["run_id"])
            report, details = project_run_http_results(saved, attempts=True)
            rows = report["nodes"]
            expected = (("completed", "response_received", 2, 200) if approved else ("failed", "no_result", None, None))
            if (len(rows) != 1 or rows[0]["node_id"] != post["id"]
                    or (report["run_status"], rows[0]["outcome"], rows[0]["attempts"], rows[0]["http_status"]) != expected
                    or responses != ([503, 200] if approved else [])
                    or writes != ({inputs["operation_id"]: inputs["title"]} if approved else {})):
                raise ValueError("stored run and local provider do not confirm the expected result")
            print(render_run_http_results(report, details=details), end="", file=stdout)
            observed()
            if approved:
                print("The provider recorded the key before returning 503. Its key check prevented a second write.", file=stdout)
            return 0
    except KeyboardInterrupt:
        print("\nRehearsal interrupted. No further decision will be submitted.", file=stderr)
        return 130
