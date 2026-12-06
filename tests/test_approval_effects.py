"""Read-only branch scope for a real local published approval handoff."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.rehearsal import _bound_plan, _receiver, _start
from skill2workflow.sqlite_lock_probe import _wal_writer
from skill2workflow.storage import SqliteRunStore
from tests.support.sqlite import before_query, install_run_fixture
from tests.test_approval_preconditions import _approve_in_wal_writer, _control, _sequence
from tests.test_approval_review import _invoke, _quickstart
from tests.test_bundle_gate_preview import _routes


PRIVATE = "private-operation-input"


class ApprovalEffectsTests(TestCase):
    def test_http_checks_use_saved_input_on_both_branches_without_deciding(self):
        with TemporaryDirectory() as temp:
            origin = "http://127.0.0.1:1"
            workflow = _routes(cycle=True)
            nodes = {node["id"]: node for node in workflow["nodes"]}
            def request(source):
                return {"id": "http", "request": {"url": origin + "/" + PRIVATE, "input_mapping": [
                    {"from": "/input/" + source, "to": "/query/private"}]}}
            nodes["prepare"]["connector"] = request(PRIVATE)  # Would fail if checked with empty input.
            nodes["notify"]["connector"] = {**request("absent"), "id": "http_assert", "assertions": [
                {"path": "/private", "equals": PRIVATE}]}
            nodes["decoy"]["connector"] = request("unreachable")
            control, run = _start(workflow, temp, origin, {PRIVATE: PRIVATE}, "routes", StringIO())
            reader = SqliteRunStore(Path(temp), read_only=True)
            self.assertNotIn("saved_input", reader.get_approval_effects_projection(run["run_id"], 10))
            self.assertNotIn("saved_input", reader.get_run_detail_projection(run["run_id"], 10))
            args = ["approval-review", run["run_id"], "--state-dir", temp]
            previous = [_invoke([*args, *mode, "--format", "json"]) for mode in ([], ["--show-effects"])]
            audit = control.list_audit_events(run_id=run["run_id"])
            with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError), \
                    patch("skill2workflow.connectors._apply_http_credentials", side_effect=AssertionError):
                code, raw, err = _invoke([*args, "--http-request-checks", "--format", "json"])
                self.assertEqual((code, err), (0, ""))
                report = json.loads(raw)
                schema = json.loads((Path(__file__).resolve().parents[1] /
                                     "schemas/approval-review-0.3.0.schema.json").read_bytes())
                self.assertEqual(report["schema_version"], schema["properties"]["schema_version"]["const"])
                self.assertEqual(set(report), set(schema["required"]))
                effects = json.loads(previous[1][1])
                for key in ("run", "waiting_event_sequence", "effects", "operator_commands"):
                    self.assertEqual(report[key], effects[key])
                self.assertEqual(report["http_request_checks"], [
                    {"node_id": "prepare", "status": "passed", "issue": None},
                    {"node_id": "notify", "status": "blocked", "issue": "required_mapping_input_missing"},
                ])
                code, text, err = _invoke([*args, "--show-effects", "--http-request-checks"])
                self.assertEqual((code, err), (0, ""))
                self.assertIn("HTTP request check (saved input): passed", text.split("Reject: start at")[0])
                self.assertIn("missing a required mapping source", text.split("Reject: start at")[1])
                for sensitive in (origin, PRIVATE, "/query/private", "/input/absent", "unreachable"):
                    self.assertNotIn(sensitive, raw + text)
            for result, mode in zip(previous, ([], ["--show-effects"]), strict=True):
                self.assertNotIn("http_request_checks", json.loads(result[1]))
                self.assertEqual(_invoke([*args, *mode, "--format", "json"]), result)
            self.assertEqual(control.get_run(run["run_id"]), run)
            self.assertEqual(control.list_audit_events(run_id=run["run_id"]), audit)

    def test_http_checks_fail_closed_on_invalid_saved_input_without_affecting_old_reviews(self):
        with TemporaryDirectory() as temp:
            _, run = _start(_routes(), temp, "http://127.0.0.1:1", {}, "routes", StringIO())
            args = ["approval-review", run["run_id"], "--state-dir", temp]
            store = SqliteRunStore(Path(temp))
            for context in (None, {"input": PRIVATE}, {"input": {"large": PRIVATE * 65536}}):
                with self.subTest(context_type=type(context)), store._connection() as db:
                    db.execute("delete from run_checkpoint_changes where run_id=?", (run["run_id"],))
                    db.execute("update runs set state_json=? where run_id=?",
                               (json.dumps({**run, "context": context}), run["run_id"]))
                self.assertEqual(_invoke([*args, "--show-effects"])[0], 0)
                code, out, err = _invoke([*args, "--http-request-checks"])
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn(PRIVATE, err)

    def test_explicit_preview_distinguishes_no_http_from_unchecked_and_refuses_over_budget(self):
        with TemporaryDirectory() as temp:
            workflow = _routes()
            nodes = {node["id"]: node for node in workflow["nodes"]}
            nodes["prepare"]["connector"] = {"id": "manual"}
            control, run = _start(workflow, temp, "http://127.0.0.1:1", {}, "routes", StringIO())
            args = ["approval-review", run["run_id"], "--state-dir", temp, "--http-request-checks"]
            code, raw, err = _invoke([*args, "--format", "json"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(raw)["http_request_checks"], [])
            self.assertIn("No reachable HTTP requests", _invoke(args)[1])
            report = json.loads(raw)
            report["effects"]["approve"]["referenced_workflows"] = [{"node_id": "prepare", "role": "compensation"}]
            from skill2workflow.approval_review import render_approval_review_text
            rendered = render_approval_review_text(report)
            self.assertIn("Review its published definition", rendered)
            self.assertNotIn("No reachable HTTP requests", rendered)
            nodes = {node["id"]: node for node in run["workflow"]["nodes"]}
            nodes["prepare"]["connector"] = {"id": "http", "request": {"url": "http://127.0.0.1:1",
                "input_mapping": [{"from": "/input/source", "to": "/query/target"}]}}
            install_run_fixture(control.executor.store, run)
            with patch("skill2workflow.preflight.MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES", 1):
                for fmt in ("text", "json"):
                    self.assertEqual(_invoke([*args, "--format", fmt]), (
                        1, "", "approval effects unavailable; no decision commands generated\n"))

    def test_guard_and_effects_follow_real_published_run_only_to_next_gate(self):
        with TemporaryDirectory() as temp, _receiver(PRIVATE) as (origin, received):
            workflow, (gate, prepare, next_gate, commit) = _bound_plan("two-stage-http", origin, (
                ("human_gate", None), ("http", "/prepare"), ("human_gate", None), ("http", "/commit")))
            prepare["retry"] = {"max_attempts": 1}
            control, run = _start(workflow, temp, origin, {"case_id": PRIVATE}, "two-stage-http", StringIO())
            args = ["approval-review", run["run_id"], "--state-dir", temp]
            before = _invoke([*args, "--format", "json"])
            audit = control.list_audit_events(run_id=run["run_id"])
            with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError), \
                    patch("skill2workflow.connectors._apply_http_credentials", side_effect=AssertionError):
                code, raw, err = _invoke([*args, "--show-effects", "--format", "json"])
                self.assertEqual((code, err), (0, ""))
                report = json.loads(raw)
                self.assertEqual(report["schema_version"], "skill2workflow-approval-review-0.2.0")
                self.assertEqual(report["operator_commands"], json.loads(before[1])["operator_commands"])
                self.assertEqual(report["run"]["current_node"], gate["id"])
                approve, reject = report["effects"]["approve"], report["effects"]["reject"]
                self.assertEqual([(r["node_id"], r["http_method"], r["attempt_limit_per_visit"])
                                  for r in approve["connector_nodes"]], [(prepare["id"], "POST", 2)])
                self.assertEqual(approve["next_gates"], [next_gate["id"]])
                self.assertEqual((reject["connector_nodes"], reject["terminal_states"]), ([], ["failed"]))
                code, text, err = _invoke([*args, "--show-effects"])
                self.assertEqual((code, err), (0, ""))
                self.assertIn("HTTP POST; up to 2 attempts per visit", text)
                self.assertLess(text.index("up to 2 attempts"), text.index("resume-published"))
                for value in (origin, PRIVATE, commit["id"], "/prepare", "/commit"):
                    self.assertNotIn(value, raw + text)
            self.assertEqual(_invoke([*args, "--format", "json"]), before)
            self.assertEqual(control.get_run(run["run_id"]), run)
            self.assertEqual((received, control.list_audit_events(run_id=run["run_id"])), ([], audit))
            decide = report["operator_commands"]["approve_run"][1:]
            self.assertEqual(_invoke(decide)[0], 0)
            self.assertEqual(received, ["prepare"])
            fresh = json.loads(_invoke([*args, "--show-effects", "--format", "json"])[1])
            self.assertNotEqual(report["waiting_event_sequence"], fresh["waiting_event_sequence"])
            self.assertEqual([r["node_id"] for r in fresh["effects"]["approve"]["connector_nodes"]], [commit["id"]])
            self.assertEqual(_invoke(decide)[0], 1)
            self.assertEqual(_invoke(fresh["operator_commands"]["reject_run"][1:])[0], 0)
            done = json.loads(_invoke([*args, "--show-effects", "--format", "json"])[1])
            self.assertEqual((done["status"], done["effects"], set(done["operator_commands"])),
                             ("not_waiting", None, {"inspect_run"}))
            checked = json.loads(_invoke([*args, "--http-request-checks", "--format", "json"])[1])
            self.assertEqual((checked["effects"], checked["http_request_checks"], checked["operator_commands"]),
                             (None, None, done["operator_commands"]))
            self.assertEqual(received, ["prepare"])

    def test_rejection_can_dispatch_and_fallback_and_cycle_are_not_summed(self):
        with TemporaryDirectory() as temp:
            _, run = _start(_routes(cycle=True), temp, "http://127.0.0.1:1", {}, "routes", StringIO())
            args = ["approval-review", run["run_id"], "--state-dir", temp, "--show-effects"]
            code, raw, err = _invoke([*args, "--format", "json"])
            self.assertEqual((code, err), (0, ""))
            left, right = (json.loads(raw)["effects"][choice] for choice in ("approve", "reject"))
            self.assertEqual([r["node_id"] for r in left["connector_nodes"]], ["prepare", "backup"])
            self.assertTrue(left["may_repeat_nodes"])
            self.assertEqual(left["next_gates"], ["next"])
            self.assertEqual([r["node_id"] for r in right["connector_nodes"]], ["notify"])
            self.assertEqual(right["next_gates"], ["gate"])
            self.assertNotIn("private-preview-canary", raw)
            self.assertNotIn("decoy", raw)

    def test_concurrent_approval_cannot_mix_a_gate_with_a_later_runs_saved_dsl(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            control, _, waiting = _control(root)
            args = ["approval-review", waiting["run_id"], "--state-dir", temp, "--http-request-checks", "--format", "json"]
            original, changed = SqliteRunStore._connection, []
            with _wal_writer(control.executor.store.db_path, _approve_in_wal_writer) as commit:
                opening = before_query(original, "select run_id, length(cast(state_json as blob))", lambda: changed.append(commit(root, waiting["run_id"])))
                with patch.object(SqliteRunStore, "_connection", opening):
                    code, raw, err = _invoke(args)
                self.assertEqual((code, err, changed), (0, "", [("gate_two", ["effect_one"])]))
                old = json.loads(raw)
                self.assertEqual((old["run"]["current_node"], old["waiting_event_sequence"]), ("gate_one", _sequence(waiting)))
                self.assertEqual([r["node_id"] for r in old["effects"]["approve"]["connector_nodes"]], ["effect_one"])
                fresh = json.loads(_invoke(args)[1])
                self.assertEqual(fresh["run"]["current_node"], "gate_two")
                self.assertEqual([r["node_id"] for r in fresh["effects"]["approve"]["connector_nodes"]],
                                 ["effect_two", "effect_three"])
                self.assertNotEqual(old["waiting_event_sequence"], fresh["waiting_event_sequence"])

    def test_unconfirmed_wait_and_excessive_graph_never_offer_scoped_commands(self):
        with TemporaryDirectory() as temp:
            result, args = _quickstart(Path(temp))
            store = SqliteRunStore(Path(result["state_dir"]))
            saved = store.load(result["run_id"])
            checkpoint = {"type": "checkpoint", "node_id": PRIVATE}
            store.save({**saved, "events": [*saved["events"], *([checkpoint] * 50)]})
            report = json.loads(_invoke([*args, "--show-effects", "--format", "json"])[1])
            self.assertEqual((report["status"], report["effects"], list(report["operator_commands"])),
                             ("waiting_evidence_unavailable", None, ["inspect_run"]))
            checked = json.loads(_invoke([*args, "--http-request-checks", "--format", "json"])[1])
            self.assertEqual((checked["effects"], checked["http_request_checks"], checked["operator_commands"]),
                             (None, None, report["operator_commands"]))
        with TemporaryDirectory() as temp:
            result, args = _quickstart(Path(temp))
            store = SqliteRunStore(Path(result["state_dir"]))
            saved = store.load(result["run_id"])
            graph = saved["workflow"]
            graph["nodes"].extend({"id": f"unused_{i}", "type": "end"} for i in range(1000))
            # Simulate an oversized historical document presented for a read-only review.
            with store._connection() as db:
                db.execute("delete from run_checkpoint_changes where run_id=?", (result["run_id"],))
                db.execute("update runs set state_json=? where run_id=?", (json.dumps(saved), result["run_id"]))
            for fmt in ("text", "json"):
                code, out, err = _invoke([*args, "--show-effects", "--format", fmt])
                self.assertEqual((code, out, err), (1, "", "approval effects unavailable; no decision commands generated\n"))

    def test_each_rendered_format_is_bounded_before_any_command_is_printed(self):
        for name, json_fits in (("node" + "\u202e" * 7000, True), ("wide" * 9000, False)):
            with self.subTest(json_fits=json_fits), TemporaryDirectory() as temp:
                workflow = json.loads(json.dumps(_routes()).replace('"prepare"', json.dumps(name)))
                _, run = _start(workflow, temp, "http://127.0.0.1:1", {}, "routes", StringIO())
                args = ["approval-review", run["run_id"], "--state-dir", temp, "--show-effects"]
                code, raw, err = _invoke([*args, "--format", "json"])
                if json_fits:
                    self.assertEqual((code, err), (0, ""))
                    self.assertLessEqual(len(raw.encode()), 64 * 1024)
                    self.assertEqual(json.loads(raw)["effects"]["approve"]["starts_at"], name)
                else:
                    self.assertEqual((code, raw), (1, ""))
                code, text, err = _invoke(args)
                self.assertEqual((code, text, err), (1, "", "approval effects unavailable; no decision commands generated\n"))

    def test_inconsistent_or_unreadable_saved_state_cannot_yield_decision_commands(self):
        with TemporaryDirectory() as temp:
            result, args = _quickstart(Path(temp))
            store = SqliteRunStore(Path(result["state_dir"]))
            saved = store.load(result["run_id"])
            for change in ({"status": "completed"}, {"current_node": PRIVATE}, {"workflow_id": PRIVATE},
                           {"events": saved["events"] + [{"type": "note"}]}, {"events": [None] * len(saved["events"])},
                           {"workflow": {}}):
                with self.subTest(change=list(change)), store._connection() as db:
                    db.execute("update runs set state_json=? where run_id=?",
                               (json.dumps({**saved, **change}), result["run_id"]))
                self.assertEqual(_invoke(args)[0], 0)  # The old compact contract doesn't read state_json.
                self.assertEqual(_invoke([*args, "--show-effects"])[:2], (1, ""))
            for raw in (PRIVATE, ' ' * (8 * 1024 * 1024 + 1)):
                with store._connection() as db:
                    db.execute("update runs set state_json=? where run_id=?", (raw, result["run_id"]))
                code, out, err = _invoke([*args, "--show-effects", "--format", "json"])
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn(PRIVATE, err)
