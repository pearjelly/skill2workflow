"""A portable run summary selects one local human decision, not the next one."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.approval_review import APPROVAL_OUTCOME_SCHEMA_VERSION
from skill2workflow.bundles import create_workflow_bundle
from skill2workflow import bundle_runs
from skill2workflow.storage import SqliteRunStore
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.parser import parse_skill_text
from tests.test_approval_review import _invoke
from tests.test_quickstart_approval_preconditions import TWO_GATES


class ReviewedBundleResumeTests(TestCase):
    def start(self, root, storage, workflow=None):
        bundle = root / "two-gates.s2w"
        create_workflow_bundle(workflow or compile_ir_to_workflow(parse_skill_text(TWO_GATES)), bundle)
        payload = root / "input.json"
        payload.write_text('{"review": "private-handoff-canary"}', encoding="utf-8")
        args = ["--state-dir", str(root / "state"), "--storage", storage]
        code, out, err = _invoke(["bundle-run", str(bundle), *args, "--input", str(payload), "--summary"])
        self.assertEqual((code, err), (0, ""))
        bundle.unlink()  # A decision on saved state does not reopen the source.
        review = root / "review.json"
        review.write_text(out, encoding="utf-8")
        return json.loads(out), ["--reviewed-bundle-summary", str(review)], args

    def test_review_is_single_gate_for_both_decisions_and_backends(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                first, review, args = self.start(Path(tmp), storage)
                run = first["run_id"]
                decide = ["resume", run, *args, *review]
                show = ["show", run, *args, "--bundle-summary"]
                code, out, err = _invoke(decide)
                self.assertEqual((code, err), (0, ""))
                self.assertNotIn("private-handoff-canary", out)
                next_gate = json.loads(out)
                self.assertEqual(_invoke(show), (0, out, ""))
                self.assertEqual(next_gate["status"], "waiting")
                self.assertNotEqual(next_gate["current_node"], first["current_node"])
                self.assertEqual(next_gate["bundle_run"], first["bundle_run"])
                for choice in ([], ["--reject"]):
                    with patch("skill2workflow.cli._credential_provider") as credentials, \
                            patch("skill2workflow.cli._connector_runtime") as connectors:
                        refused = _invoke(decide + choice)
                        self.assertEqual(refused[:2], (1, ""))
                        self.assertIn("review", refused[2])
                        credentials.assert_not_called()
                        connectors.assert_not_called()
                    self.assertEqual(_invoke(show), (0, out, ""))
                Path(review[1]).write_text(json.dumps(next_gate, sort_keys=True), encoding="utf-8")
                code, final, err = _invoke(decide + ["--reject"])
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(final)["status"], "failed")
                self.assertEqual(_invoke(show), (0, final, ""))
                self.assertEqual(_invoke(decide)[0], 1)
                raw = json.loads(_invoke(["show", run, *args])[1])
                self.assertEqual([e["approved"] for e in raw["events"] if e["type"] == "human_gate_resumed"],
                                 [True, False])

    def test_outcome_only_uses_the_original_gate_even_after_a_later_opposite_decision(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                first, review, args = self.start(root, storage)
                run = first["run_id"]
                decide = ["resume", run, *args, *review]

                def lookup(argv, sequence, recorded, expected, run=run):
                    with patch.object(bundle_runs, "LocalExecutor") as executor, \
                            patch.object(bundle_runs, "_decision_lock") as lock, \
                            patch("skill2workflow.cli._credential_provider") as credentials, \
                            patch("skill2workflow.cli._connector_runtime") as runtime:
                        code, out, err = _invoke([*argv, "--outcome-only", "--credential-file", "unused",
                                                  "--connector-fixture", "unused"])
                    for unused in (executor, lock, credentials, runtime):
                        unused.assert_not_called()
                    self.assertEqual((code, err), (0 if expected == "recorded" else 1, ""))
                    self.assertEqual(json.loads(out), {
                        "schema_version": APPROVAL_OUTCOME_SCHEMA_VERSION, "run_id": run,
                        "status": expected, "waiting_event_sequence": sequence,
                        "decision_event_sequence": sequence + 1 if recorded is not None else None,
                        "recorded_approved": recorded,
                    })

                lookup(decide, first["event_count"], None, "unconfirmed")
                self.assertFalse((root / "state" / ".bundle-decision.lock").exists())
                code, out, err = _invoke(decide)
                self.assertEqual((code, err), (0, ""))
                second = json.loads(out)
                next_review = root / "next-gate.json"
                next_review.write_text(out, encoding="utf-8")
                reject = ["resume", run, *args, "--reviewed-bundle-summary", str(next_review), "--reject"]
                self.assertEqual(_invoke(reject)[0], 0)
                show = ["show", run, *args]
                before = _invoke(show)
                lookup(decide, first["event_count"], True, "recorded")
                lookup([*decide, "--reject"], first["event_count"], True, "different_decision")
                lookup(reject, second["event_count"], False, "recorded")
                self.assertEqual(_invoke(show), before)

    def test_outcome_never_uses_an_unrelated_event_or_later_matching_pair(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, review, args = self.start(root, "json")
            decide = ["resume", first["run_id"], *args, *review]
            self.assertEqual(_invoke(decide)[0], 0)
            store = SqliteRunStore(root / "state")
            state = store.load(first["run_id"])
            seq = first["event_count"]
            prefix, decision = state["events"][:seq], state["events"][seq]
            for index, events in enumerate((prefix[:-1], prefix,
                           [*prefix, {"type": "note"}, prefix[-1], decision],
                           [*prefix, {**decision, "approved": "true"}],
                           [*prefix, {**decision, "node_id": "other_gate"}],
                           [*prefix[:-1], {**prefix[-1], "node_id": "other_gate"}, decision])):
                with self.subTest(case=index, events=len(events)):
                    fixture = root / f"history-{index}"
                    SqliteRunStore(fixture).save({**state, "events": events})
                    code, out, err = _invoke(["resume", first["run_id"], "--state-dir", str(fixture),
                                              "--storage", "json", *review, "--outcome-only"])
                    self.assertEqual((code, err), (1, ""))
                    report = json.loads(out)
                    self.assertEqual((report["status"], report["recorded_approved"], report["decision_event_sequence"]),
                                     ("unconfirmed", None, None))

    def test_outcome_rejects_wrong_bundle_and_malformed_review_without_creating_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, review, args = self.start(root, "json")
            query = ["resume", first["run_id"], *review, "--outcome-only"]
            missing = root / "absent"
            for choice in (None, 0, 1, "false"):
                with patch.object(bundle_runs, "read_existing_run_state") as reader:
                    with self.assertRaisesRegex(ValueError, "boolean"):
                        bundle_runs.read_reviewed_bundle_outcome(missing, "json", first["run_id"], first, approved=choice)
                    reader.assert_not_called()
            self.assertEqual(_invoke([*query, "--state-dir", str(missing)])[:2], (1, ""))
            self.assertFalse(missing.exists())
            for change in ({"workflow_version": "different"}, {"private-outcome-canary": True},
                           {"event_count": True}, {"event_count": -1}, {"node_result_count": 1.0},
                           {"bundle_run": {**first["bundle_run"], "bundle_verified": 1}},
                           {"bundle_run": {**first["bundle_run"], "bundle_sha256": "f" * 64}}):
                with self.subTest(change=change):
                    Path(review[1]).write_text(json.dumps({**first, **change}), encoding="utf-8")
                    code, out, err = _invoke([*query, *args])
                    self.assertEqual((code, out), (1, ""))
                    self.assertNotIn("private-outcome-canary", err)
            with self.assertRaises(SystemExit) as caught:
                _invoke(["resume", first["run_id"], "--outcome-only", "--state-dir", str(missing)])
            self.assertEqual(caught.exception.code, 2)
            self.assertFalse(missing.exists())

    def test_interrupted_decision_points_to_read_only_lookup_with_the_same_review(self):
        with TemporaryDirectory() as tmp:
            first, review, args = self.start(Path(tmp), "json")
            with patch.object(bundle_runs.LocalExecutor, "resume", side_effect=KeyboardInterrupt):
                code, out, err = _invoke(["resume", first["run_id"], *review, *args, "--reject"])
            self.assertEqual((code, out), (130, ""))
            self.assertIn("--outcome-only", err)
            self.assertIn("summary", err)

    def test_interrupt_after_decision_marks_only_that_run_and_keeps_the_recorded_choice(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                first, review, args = self.start(root, storage)
                other = json.loads(_invoke(["run", str(Path(__file__).resolve().parents[1] /
                                   "examples/workflows/approval-flow.workflow.json"), *args])[1])
                if storage == "sqlite":
                    SqliteRunStore(root / "state").claim_execution(
                        other["run_id"], "unrelated-owner", "other-ticket", expected_state=other,
                    )
                run = first["run_id"]
                decide = ["resume", run, *args, *review]
                with patch.object(bundle_runs.LocalExecutor, "_drive", side_effect=KeyboardInterrupt):
                    code, out, err = _invoke(decide)
                self.assertEqual((code, out), (130, ""))
                self.assertIn("--outcome-only", err)
                raw = json.loads(_invoke(["show", run, *args])[1])
                self.assertEqual(raw["status"], "interrupted")
                self.assertIn("gate decision was recorded", err)
                self.assertIn("External effects are not confirmed", err)
                self.assertEqual([e["type"] for e in raw["events"]][first["event_count"]:],
                                 ["human_gate_resumed", "run_interrupted"])
                self.assertEqual(json.loads(_invoke(decide + ["--outcome-only"])[1])["status"], "recorded")
                self.assertEqual(_invoke(decide)[:2], (1, ""))
                self.assertEqual(json.loads(_invoke(["show", other["run_id"], *args])[1]), other)
                if storage == "sqlite":
                    with closing(sqlite3.connect(root / "state" / "state.sqlite3")) as db:
                        self.assertEqual(dict(db.execute("select run_id,status from run_executions")),
                                         {run: "interrupted", other["run_id"]: "active"})

    def test_interrupt_before_first_save_keeps_original_gate_reviewable(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                first, review, args = self.start(root, storage)
                run = first["run_id"]
                decide = ["resume", run, *args, *review]
                before = _invoke(["show", run, *args])
                with patch.object(bundle_runs.LocalExecutor, "_save", side_effect=KeyboardInterrupt):
                    self.assertEqual(_invoke(decide)[:2], (130, ""))
                self.assertEqual(_invoke(["show", run, *args]), before)
                self.assertEqual(json.loads(_invoke(decide + ["--outcome-only"])[1])["status"], "unconfirmed")
                if storage == "sqlite":
                    with closing(sqlite3.connect(root / "state" / "state.sqlite3")) as db:
                        self.assertEqual(db.execute("select status from run_executions where run_id=?", (run,)).fetchone(),
                                         ("released",))
                self.assertEqual(_invoke(decide + ["--reject"])[0], 0)

    def test_interrupt_after_new_wait_or_terminal_commit_preserves_that_checkpoint(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                first, review, args = self.start(Path(tmp), storage)
                run = first["run_id"]
                decide = ["resume", run, *args, *review]
                resume = bundle_runs.LocalExecutor.resume

                def after_save(executor, *arguments, resume=resume, **options):
                    resume(executor, *arguments, **options)
                    raise KeyboardInterrupt

                for choice, status in (([], "waiting"), (["--reject"], "failed")):
                    with patch.object(bundle_runs.LocalExecutor, "resume", after_save):
                        self.assertEqual(_invoke(decide + choice)[:2], (130, ""))
                    self.assertEqual(_invoke(decide + choice + ["--outcome-only"])[0], 0)
                    current = _invoke(["show", run, *args, "--bundle-summary"])[1]
                    self.assertEqual(json.loads(current)["status"], status)
                    Path(review[1]).write_text(current, encoding="utf-8")

    def test_interrupted_json_checkpoint_never_overwrites_the_last_complete_document(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, review, args = self.start(root, "json")
            run = first["run_id"]
            store = SqliteRunStore(root / "state")
            before = store.load(run)
            original_mode = store.db_path.stat().st_mode & 0o777
            decide = ["resume", run, *args, *review]
            # Interrupt inside the writer transaction after the primary row and events.
            with patch("skill2workflow.storage._upsert_sqlite_summary", side_effect=KeyboardInterrupt):
                self.assertEqual(_invoke(decide)[:2], (130, ""))
            self.assertEqual(store.load(run), before)
            self.assertEqual(_invoke(decide + ["--reject"])[0], 0)
            self.assertEqual(store.db_path.stat().st_mode & 0o777, original_mode)

    def test_a_foreign_ticket_is_not_released_and_failed_cleanup_never_claims_interruption(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, review, args = self.start(root, "sqlite")
            run = first["run_id"]
            decide = ["resume", run, *args, *review]
            with patch.object(bundle_runs.LocalExecutor, "_drive", side_effect=KeyboardInterrupt), \
                    patch.object(SqliteRunStore, "finish_interrupted_resume", side_effect=sqlite3.OperationalError("private-canary")):
                code, out, err = _invoke(decide)
            self.assertEqual((code, out), (130, ""))
            self.assertIn("may still show running", err)
            self.assertNotIn("private-canary", err)
            show = ["show", run, *args]
            before = _invoke(show)
            self.assertEqual(json.loads(before[1])["status"], "running")
            store = SqliteRunStore(root / "state")
            self.assertEqual(store.finish_interrupted_resume(run, "not-this-tickets-owner",
                             expected_state={}, approved=True), "unchanged")
            self.assertEqual(_invoke(show), before)
            self.assertEqual(_invoke(decide + ["--outcome-only"])[0], 0)
            with closing(sqlite3.connect(root / "state" / "state.sqlite3")) as db:
                self.assertEqual(db.execute("select status from run_executions where run_id=?", (run,)).fetchone(),
                                 ("active",))

    def test_wrong_run_digest_types_or_partial_reports_cannot_start_a_decision(self):
        with TemporaryDirectory() as tmp:
            first, review, args = self.start(Path(tmp), "json")
            run = first["run_id"]
            changes = [
                {}, {**first, "run_id": "run_elsewhere"}, {**first, "event_count": float(first["event_count"])},
                {**first, "schema_version": "unknown"}, {**first, "private-handoff-canary": True},
                {**first, "bundle_run": {**first["bundle_run"], "bundle_verified": 1}},
                {**first, "bundle_run": {**first["bundle_run"], "bundle_sha256": "a" * 64}},
            ]
            for report in changes:
                Path(review[1]).write_text(json.dumps(report), encoding="utf-8")
                with patch("skill2workflow.cli._connector_runtime") as connectors:
                    code, out, err = _invoke(["resume", run, *args, *review])
                    self.assertEqual((code, out), (1, ""))
                    self.assertNotIn("private-handoff-canary", err)
                    connectors.assert_not_called()
                self.assertEqual(json.loads(_invoke(["show", run, *args, "--bundle-summary"])[1]), first)

    def test_a_second_visit_to_the_same_gate_needs_its_own_review(self):
        workflow = compile_ir_to_workflow(parse_skill_text(TWO_GATES))
        gate = next(node for node in workflow["nodes"] if node["type"] == "human_gate")
        edge = next(edge for edge in workflow["edges"] if edge["from"] == gate["id"]
                    and edge["to"] == gate["on_failure"])
        edge["to"] = gate["on_failure"] = gate["id"]
        with TemporaryDirectory() as tmp:
            first, review, args = self.start(Path(tmp), "sqlite", workflow)
            decide = ["resume", first["run_id"], *args, *review]
            code, out, err = _invoke(decide + ["--reject"])
            self.assertEqual((code, err), (0, ""))
            again = json.loads(out)
            self.assertEqual((again["status"], again["current_node"]), ("waiting", first["current_node"]))
            self.assertGreater(again["event_count"], first["event_count"])
            self.assertEqual(_invoke(decide)[:2], (1, ""))
            self.assertEqual(_invoke(["show", first["run_id"], *args, "--bundle-summary"]), (0, out, ""))
            next_review = Path(tmp) / "repeat.json"
            next_review.write_text(out, encoding="utf-8")
            repeat = ["resume", first["run_id"], *args, "--reviewed-bundle-summary", str(next_review)]
            self.assertEqual(_invoke(repeat)[0], 0)
            old = _invoke([*decide, "--outcome-only"])
            new = _invoke([*repeat, "--outcome-only"])
            self.assertEqual((old[0], json.loads(old[1])["recorded_approved"]), (1, False))
            self.assertEqual((new[0], json.loads(new[1])["recorded_approved"]), (0, True))
            # A plausible count from another visit isn't the historical summary.
            next_review.write_text(json.dumps({**again, "node_result_count": first["node_result_count"]}), encoding="utf-8")
            code, out, err = _invoke([*repeat, "--outcome-only"])
            self.assertEqual((code, err, json.loads(out)["status"]), (1, "", "unconfirmed"))

    def test_missing_state_bad_review_and_non_bundle_run_do_not_create_a_decision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, review, args = self.start(root, "sqlite")
            missing = root / "missing"
            self.assertEqual(_invoke(["resume", first["run_id"], *review, "--state-dir", str(missing)])[0], 1)
            self.assertFalse(missing.exists())
            Path(review[1]).write_text("not a review", encoding="utf-8")
            self.assertEqual(_invoke(["resume", first["run_id"], *args, *review])[:2], (1, ""))
            plain = Path(__file__).resolve().parents[1] / "examples/workflows/approval-flow.workflow.json"
            run = json.loads(_invoke(["run", str(plain), *args])[1])
            Path(review[1]).write_text(json.dumps({**first, "run_id": run["run_id"]}), encoding="utf-8")
            self.assertEqual(_invoke(["resume", run["run_id"], *args, *review])[:2], (1, ""))
            self.assertEqual(json.loads(_invoke(["show", run["run_id"], *args])[1]), run)

    def test_another_process_cannot_enter_a_busy_decision_or_leave_a_stuck_lock(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                first, review, args = self.start(root, storage)
                # Pin the subprocess to the same source package or installed wheel.
                env = dict(os.environ, PYTHONPATH=str(Path(bundle_runs.__file__).resolve().parents[1]))
                cmd = [sys.executable, "-m", "skill2workflow.cli", "resume", first["run_id"], *args, *review]
                with bundle_runs._decision_lock(root / "state"):
                    contender = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual((contender.returncode, contender.stdout), (1, ""))
                    self.assertIn("busy", contender.stderr)
                    self.assertEqual(json.loads(_invoke(["show", first["run_id"], *args, "--bundle-summary"])[1]), first)
                after = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual((after.returncode, after.stderr), (0, ""))
                self.assertNotEqual(json.loads(after.stdout)["current_node"], first["current_node"])

    def test_unavailable_writer_and_uncertain_execution_have_distinct_source_free_errors(self):
        with TemporaryDirectory() as tmp:
            first, review, args = self.start(Path(tmp), "sqlite")
            decide = ["resume", first["run_id"], *args, *review]
            error = sqlite3.OperationalError("private-storage-canary")
            with patch.object(bundle_runs, "LocalExecutor", side_effect=error):
                code, out, err = _invoke(decide)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("before submission", err)
                self.assertNotIn("private-storage-canary", err)
            with patch.object(bundle_runs.LocalExecutor, "resume", side_effect=error):
                code, out, err = _invoke(decide)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("outcome unconfirmed", err)
                self.assertNotIn("private-storage-canary", err)

    def test_second_read_refuses_a_decision_that_advanced_before_lock_acquisition(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                first, review, args = self.start(Path(tmp), storage)
                run = first["run_id"]
                lock = bundle_runs._decision_lock
                def advance(directory, args=args, first=first, lock=lock, run=run):
                    # Model a winning decision between initial admission and ownership.
                    code, out, err = _invoke(["resume", run, *args])
                    self.assertEqual((code, err), (0, ""))
                    self.assertNotEqual(json.loads(out)["current_node"], first["current_node"])
                    return lock(directory)
                with patch.object(bundle_runs, "_decision_lock", side_effect=advance):
                    code, out, err = _invoke(["resume", run, *args, *review, "--reject"])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("reviewed waiting gate", err)
                raw = json.loads(_invoke(["show", run, *args])[1])
                self.assertEqual(raw["status"], "waiting")
                self.assertEqual([e["approved"] for e in raw["events"] if e["type"] == "human_gate_resumed"], [True])
