import json
import shlex
import sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.quickstart import initialize_quickstart_workspace
from skill2workflow.storage import SqliteRunStore
from tests.test_quickstart_approval_preconditions import TWO_GATES, _waiting_sequence


PRIVATE = "private-review-input-canary"
SCHEMA = Path(__file__).resolve().parents[1] / "schemas/approval-review-0.1.0.schema.json"


def _invoke(arguments):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(arguments)
    return status, output.getvalue(), errors.getvalue()


def _quickstart(root, name="workspace"):
    source = root / "SKILL.md"
    source.write_text(TWO_GATES, encoding="utf-8")
    result = initialize_quickstart_workspace(
        root / name, skill_path=source, trigger_input={"request": PRIVATE},
        token_factory=lambda: "p" * 48,
    )
    return result, ["approval-review", result["run_id"], "--state-dir", result["state_dir"]]


class ApprovalReviewTests(TestCase):
    def test_review_prints_copyable_gate_bound_commands_then_refreshes_for_later_gate(self):
        with TemporaryDirectory() as tmp:
            result, review = _quickstart(Path(tmp), "workspace with ' and $ signs")
            control = LocalControlPlane(Path(result["state_dir"]), storage="sqlite")
            first = control.get_run(result["run_id"])
            status, text, errors = _invoke(review)
            self.assertEqual((status, errors), (0, ""))
            self.assertNotIn(PRIVATE, text)
            self.assertNotIn("p" * 48, text)
            status, output, errors = _invoke(review + ["--format", "json"])
            self.assertEqual((status, errors), (0, ""))
            report = json.loads(output)
            schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
            self.assertEqual(set(report), set(schema["required"]))
            self.assertEqual(report["schema_version"], schema["properties"]["schema_version"]["const"])
            self.assertEqual(report["status"], "ready_for_review")
            self.assertEqual(report["waiting_event_sequence"], _waiting_sequence(first))
            self.assertEqual(report["run"]["current_node"], first["current_node"])
            commands = report["operator_commands"]
            for key, argv in commands.items():
                rule = schema["properties"]["operator_commands"]["properties"][key]
                self.assertEqual(len(argv), rule["minItems"])
                self.assertEqual(len(argv), rule["maxItems"])
            self.assertEqual(commands["approve_run"], result["operator_commands"]["approve_run"])
            self.assertEqual(commands["inspect_run"], result["operator_commands"]["inspect_run"])
            self.assertEqual(commands["reject_run"], commands["approve_run"] + ["--reject"])
            pasted = [shlex.split(line.strip()) for line in text.splitlines()
                      if line.strip().startswith("skill2workflow ")]
            self.assertEqual(pasted, [commands[key] for key in ("inspect_run", "approve_run", "reject_run")])
            self.assertEqual(control.get_run(result["run_id"]), first)

            status, output, errors = _invoke(pasted[1][1:])
            self.assertEqual((status, json.loads(output)["status"], errors), (0, "waiting", ""))
            second = control.get_run(result["run_id"])
            for stale in pasted[1:]:
                self.assertEqual(_invoke(stale[1:]), (1, "", "execution ownership was fenced\n"))
            self.assertEqual(control.get_run(result["run_id"]), second)

            status, output, errors = _invoke(review + ["--format", "json"])
            self.assertEqual((status, errors), (0, ""))
            fresh = json.loads(output)
            self.assertEqual(fresh["waiting_event_sequence"], _waiting_sequence(second))
            self.assertNotEqual(fresh["waiting_event_sequence"], report["waiting_event_sequence"])
            status, output, errors = _invoke(fresh["operator_commands"]["reject_run"][1:])
            self.assertEqual((status, json.loads(output)["status"], errors), (0, "failed", ""))
            status, output, errors = _invoke(review + ["--format", "json"])
            self.assertEqual((status, errors), (0, ""))
            terminal = json.loads(output)
            self.assertEqual(terminal["status"], "not_waiting")
            self.assertIsNone(terminal["waiting_event_sequence"])
            self.assertEqual(set(terminal["operator_commands"]), {"inspect_run"})

    def test_review_refuses_to_guess_when_latest_evidence_is_stale_or_outside_the_tail(self):
        for extra in (
            [{"type": "human_gate_resumed", "node_id": "old_gate", "approved": True}],
            [{"type": "human_gate_waiting", "node_id": "different_gate"}],
            [{"type": "run_failed", "node_id": "other_gate"}],
            [{"type": ["untrusted"], "node_id": "other_gate"}],
            [{"type": "checkpoint", "node_id": "note"} for _ in range(50)],
        ):
            with self.subTest(extra=extra[0]["type"]), TemporaryDirectory() as tmp:
                result, review = _quickstart(Path(tmp))
                control = LocalControlPlane(Path(result["state_dir"]), storage="sqlite")
                run = control.get_run(result["run_id"])
                run["events"].extend(extra)
                control.executor.store.save(run)
                status, output, errors = _invoke(review + ["--format", "json"])
                self.assertEqual((status, errors), (0, ""))
                report = json.loads(output)
                self.assertEqual(report["status"], "waiting_evidence_unavailable")
                self.assertIsNone(report["waiting_event_sequence"])
                self.assertEqual(set(report["operator_commands"]), {"inspect_run"})
                self.assertNotIn(PRIVATE, output)

    def test_review_keeps_the_absolute_waiting_ordinal_and_refuses_inconsistent_state(self):
        with TemporaryDirectory() as tmp:
            result, review = _quickstart(Path(tmp))
            root = Path(result["state_dir"])
            store = SqliteRunStore(root)
            run = store.load(result["run_id"])
            waiting = run["events"][-1].copy()
            self.assertEqual(waiting["type"], "human_gate_waiting")
            run["events"].extend({"type": "checkpoint", "node_id": "note"} for _ in range(60))
            run["events"].append(waiting)
            store.save(run)
            status, output, errors = _invoke(review + ["--format", "json"])
            self.assertEqual((status, errors), (0, ""))
            report = json.loads(output)
            self.assertGreater(report["waiting_event_sequence"], 50)
            self.assertEqual(report["waiting_event_sequence"], len(run["events"]))
            self.assertEqual(report["operator_commands"]["approve_run"][-1], str(len(run["events"])))
            with closing(sqlite3.connect(root / "runs.sqlite3")) as connection, connection:
                connection.execute("update run_summaries set current_node = ?", ("inconsistent-private-canary",))
            self.assertEqual(_invoke(review), (1, "", "approval review unavailable\n"))

    def test_review_reads_existing_compact_sqlite_state_without_running_or_writing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            result, review = _quickstart(root)
            state = Path(result["state_dir"])
            before = {path: path.read_bytes() for path in state.rglob("*") if path.is_file()}
            with patch.object(SqliteRunStore, "_initialize", side_effect=AssertionError("initialized")), \
                    patch.object(SqliteRunStore, "load", side_effect=AssertionError("loaded raw run")), \
                    patch("skill2workflow.cli.LocalControlPlane", side_effect=AssertionError("control plane constructed")):
                status, output, errors = _invoke(review + ["--format", "json"])
                self.assertEqual((status, errors), (0, ""))
            self.assertEqual(json.loads(output)["status"], "ready_for_review")
            self.assertNotIn(PRIVATE, output)
            self.assertEqual({path: path.read_bytes() for path in state.rglob("*") if path.is_file()}, before)
            missing = root / "missing"
            status, output, errors = _invoke(
                ["approval-review", result["run_id"], "--state-dir", str(missing)],
            )
            self.assertEqual((status, output, errors), (1, "", "approval review unavailable\n"))
            self.assertFalse(missing.exists())

    def test_review_text_refuses_shell_copy_for_a_control_character_path(self):
        with TemporaryDirectory() as tmp:
            result, review = _quickstart(Path(tmp))
            state = Path(result["state_dir"])
            moved = state.with_name("state\nprivate-path-canary")
            state.rename(moved)
            review[-1] = str(moved)
            status, output, errors = _invoke(review)
            self.assertEqual((status, output, errors), (
                1, "", "approval review path cannot be shown as a shell command; use --format json\n",
            ))
            status, output, errors = _invoke(review + ["--format", "json"])
            self.assertEqual((status, errors), (0, ""))
            self.assertEqual(json.loads(output)["operator_commands"]["inspect_run"][4], str(moved))
