"""Public command and persisted-evidence assertions for a two-gate human review."""
import json
import shlex

from tests.support.cli import invoke_cli
from tests.support.state import StateWorkspaceTestCase


def waiting_sequence(state):
    events = state["events"]
    return next(i + 1 for i in range(len(events) - 1, -1, -1) if events[i].get("type") == "human_gate_waiting")


class ApprovalReviewCase(StateWorkspaceTestCase):
    def review_json(self, command, *, hidden=()):
        wire = invoke_cli(*command, "--format", "json").checked_stdout(self)
        for value in hidden:
            self.assertNotIn(value, wire)
        return json.loads(wire)

    def review_commands(self, command, schema_file, waiting, *hidden):
        text = invoke_cli(*command).checked_stdout(self)
        for value in hidden:
            self.assertNotIn(value, text)
        report = self.review_json(command, hidden=hidden)
        schema = json.loads(schema_file.read_bytes())
        self.assertEqual(set(report), set(schema["required"]))
        self.assertEqual(report["schema_version"], schema["properties"]["schema_version"]["const"])
        self.assertEqual(report["waiting_event_sequence"], waiting_sequence(waiting))
        commands = report["operator_commands"]
        for key, argv in commands.items():
            rule = schema["properties"]["operator_commands"]["properties"][key]
            self.assertEqual(len(argv), rule["minItems"])
            self.assertEqual(len(argv), rule["maxItems"])
        pasted = [shlex.split(line.strip()) for line in text.splitlines() if line.strip().startswith("skill2workflow ")]
        self.assertEqual(pasted, [commands[key] for key in ("inspect_run", "approve_run", "reject_run")])
        return report, pasted

    def decide(self, argv, expected):
        wire = invoke_cli(*argv[1:]).checked_stdout(self)
        self.assertEqual(json.loads(wire)["status"], expected)

    def advance_and_check_stale(self, control, run_id, pasted, error):
        self.decide(pasted[1], "waiting")
        second = control.get_run(run_id)
        for command in pasted[1:]:
            self.assertEqual(invoke_cli(*command[1:]), (1, "", error))
        self.assertEqual(control.get_run(run_id), second)
        return second

    def next_commands(self, command, first, second):
        report = self.review_json(command)
        self.assertEqual(report["waiting_event_sequence"], waiting_sequence(second))
        self.assertGreater(report["waiting_event_sequence"], first["waiting_event_sequence"])
        return report["operator_commands"]

    def assert_inspect_only(self, report, status):
        self.assertEqual(report["status"], status)
        self.assertIsNone(report["waiting_event_sequence"])
        self.assertEqual(set(report["operator_commands"]), {"inspect_run"})
