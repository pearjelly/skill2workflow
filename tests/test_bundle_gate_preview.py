"""A review previews only this gate's declared continuation, without deciding."""

import json
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.bundles import create_workflow_bundle
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.gate_preview import build_gate_preview, render_gate_preview
from skill2workflow.parser import parse_skill_text
from tests.http_fixtures import HTTPServer
from tests.test_approval_review import _invoke


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "private-preview-canary"


def _two_stage():
    skill = (ROOT / "examples/skills/two-stage-http/SKILL.md").read_text(encoding="utf-8")
    return compile_ir_to_workflow(parse_skill_text(skill.replace("https://example.invalid", "http://127.0.0.1:1")))


def _start(case, root, storage, workflow, *, payload=None):
    bundle, inputs, review = (root / name for name in ("example.s2w", "input.json", "gate.json"))
    create_workflow_bundle(workflow, bundle)
    inputs.write_text(json.dumps({"case_id": PRIVATE} if payload is None else payload), encoding="utf-8")
    args = ["--storage", storage, "--state-dir", str(root / "state")]
    code, out, err = _invoke(["bundle-run", str(bundle), *args, "--allow-side-effects",
                              "--input", str(inputs), "--summary"])
    case.assertEqual((code, err), (0, ""))
    summary = json.loads(out)
    case.assertEqual(summary["status"], "waiting")
    review.write_text(out, encoding="utf-8")
    bundle.unlink()
    return summary, args, ["resume", summary["run_id"], *args, "--reviewed-bundle-summary", str(review)]


def _routes(*, cycle=False):
    def node(key, kind, ok=None, fail=None, **extra):
        result = {"id": key, "title": key, "type": kind, **extra}
        if ok:
            result["on_success"] = ok
        if fail:
            result["on_failure"] = fail
        return result

    external = {"id": PRIVATE, "kind": "local"}
    nodes = [
        node("start", "start", "gate"),
        node("gate", "human_gate", "prepare", "notify"),
        node("prepare", "tool_call", "join", "decoy", on_fallback="backup", connector={"id": "http", "request": {}},
             retry={"max_attempts": 0}),
        node("backup", "tool_call", "prepare" if cycle else "join", connector=external),
        node("join", "step", "next", "decoy", connector={"id": "http", "request": {}}),
        node("next", "human_gate", "end", "failed"),
        node("notify", "tool_call", "gate", "failed", connector=external),
        node("decoy", "tool_call", "end", connector=external),
        node("end", "end"), node("failed", "failure"),
    ]
    edges = [{"id": n["id"] + key, "from": n["id"], "to": n[key], "label": key}
             for n in nodes for key in ("on_success", "on_failure", "on_fallback") if key in n]
    return {"schema_version": "0.1.0", "workflow": {"id": "route_review", "name": "routes",
            "version": "0.1.0", "status": "draft"}, "nodes": list(reversed(nodes)), "edges": list(reversed(edges)),
            "entry": "start", "policies": {"default_retry": {"max_attempts": 2}}}


class BundleGatePreviewTests(TestCase):
    def test_approval_preview_follows_parallel_iteration_and_decision_routes(self):
        from skill2workflow.gate_preview import gate_effects
        from tests.test_dag_runner import dag
        review = {"current_node": "approve", "workflow_id": "fan", "workflow_version": "1"}
        for kind, ids in (("parallel", ["left", "right"]), ("for_each", ["left"])):
            flow = dag(kind)
            flow["nodes"][0]["on_success"] = "approve"
            flow["nodes"].append({"id": "approve", "title": "Approve", "type": "human_gate",
                                  "on_success": "choose", "on_failure": "failure"})
            flow["nodes"].append({"id": "choose", "title": "Choose", "type": "decision", "default": "end",
                                  "branches": [{"when": {"path": "/input/go", "equals": True},
                                                "to": "collect"}]})
            flow["edges"][0]["to"] = "approve"
            for src, target in (("approve", "choose"), ("approve", "failure"), ("choose", "collect"), ("choose", "end")):
                label = ("branch_0" if target == "collect" else "default") if src == "choose" else "next"
                flow["edges"].append({"id": src + "_" + target, "from": src, "to": target, "label": label})
            from skill2workflow.compiler import validate_workflow_structured
            self.assertEqual(validate_workflow_structured(flow), [])
            with self.subTest(kind=kind):
                branches = gate_effects(flow, review)
                self.assertEqual([row["node_id"] for row in branches["approve"]["connector_nodes"]], ids)
                self.assertEqual(branches["approve"]["may_repeat_nodes"], kind == "for_each")
                self.assertEqual(branches["reject"]["connector_nodes"], [])

    def test_parallel_continuation_waits_for_a_gate_in_every_required_branch(self):
        from skill2workflow.gate_preview import gate_effects
        from tests.test_dag_runner import dag
        flow = dag()
        flow["nodes"][0].update(type="human_gate", on_failure="failure")
        flow["edges"].append({"id": "decline", "from": "start", "to": "failure"})
        left, join = flow["nodes"][2], flow["nodes"][4]
        left.update(type="human_gate")
        del left["connector"]
        join.update(type="tool_call", connector={"id": "downstream", "kind": "tool"})
        review = {"current_node": "start", "workflow_id": "fan", "workflow_version": "1"}
        branch = gate_effects(flow, review)["approve"]
        self.assertEqual(branch["next_gates"], ["left"])
        self.assertEqual([item["node_id"] for item in branch["connector_nodes"]], ["right"])
        self.assertNotIn("completed", branch["terminal_states"])

    def test_child_definition_and_compensation_are_explicit_in_effects_and_selected_http_checks(self):
        from skill2workflow.gate_preview import gate_effects, render_gate_effect_lines, require_gate_http_ready, GateHttpRequestBlocked
        from tests.test_dag_runner import dag
        flow = dag()
        review = {"current_node": "gate", "workflow_id": "fan", "workflow_version": "1"}
        gate = {"type": "human_gate", "id": "gate", "title": "Gate", "on_success": "collect", "on_failure": "failure"}
        flow["nodes"][0]["on_success"] = "gate"
        flow["edges"][0]["to"] = "gate"
        flow["nodes"].append(gate)
        flow["edges"] += [{"id": "gate_" + target, "from": "gate", "to": target} for target in ("collect", "failure")]
        left = flow["nodes"][2]
        left.update(type="sub_workflow", workflow_id="child", version="1")
        del left["connector"]
        branches = gate_effects(flow, review)
        self.assertEqual(branches["approve"]["referenced_workflows"], [{"node_id": "left", "role": "sub_workflow"}])
        self.assertNotIn("referenced_workflows", branches["reject"])
        require_gate_http_ready(flow, review, approved=False, saved_input={})
        with self.assertRaisesRegex(GateHttpRequestBlocked, "approve"):
            require_gate_http_ready(flow, review, approved=True, saved_input={})
        left["compensation"] = {"workflow_id": "undo", "version": "1"}
        branches = gate_effects(flow, review)
        self.assertEqual(branches["reject"]["referenced_workflows"], [{"node_id": "left", "role": "compensation"}])
        self.assertIn("Possible compensation at left", "\n".join(render_gate_effect_lines(branches)))

    def test_opt_in_http_checks_use_saved_input_and_only_this_gates_connectors(self):
        for backend in ("json", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as temp:
                workflow = _routes()
                rows = {n["id"]: n for n in workflow["nodes"]}
                def binding(url, **fields):
                    return {"id": "http", "request": {"url": url, **fields}}
                origin = "http://127.0.0.1:1"
                rows["prepare"]["connector"] = binding(origin, allowed_origins=[origin + "0"])
                rows["backup"]["connector"] = binding(origin + "/" + PRIVATE, input_mapping=[
                    {"from": "/input/" + PRIVATE, "to": "/query/term"}])
                rows["notify"]["connector"] = {"id": "http_assert", "request": {"url": origin,
                    "input_mapping": [{"from": "/input/absent", "to": "/query/q", "required": False}]},
                    "assertions": [{"path": "/private", "equals": PRIVATE}]}
                rows["decoy"]["connector"] = binding(origin, method="bad method")
                root = Path(temp)
                summary, args, decide = _start(self, root, backend, workflow, payload={PRIVATE: {"nested": PRIVATE}})
                before = _invoke(["show", summary["run_id"], *args])
                structural = _invoke([*decide, "--dry-run"])
                self.assertNotIn("http_request_checks", json.loads(structural[1]))
                import skill2workflow.preflight as preflight
                with patch.object(preflight, "_http_request_status", wraps=preflight._http_request_status) as checked, \
                        patch("skill2workflow.bundle_runs.LocalExecutor") as executor, \
                        patch("skill2workflow.bundle_runs._decision_lock") as lock:
                    code, out, err = _invoke([*decide, "--dry-run", "--http-request-checks",
                                              "--credential-file", "absent", "--connector-fixture", "absent"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(checked.call_count, 3)
                    executor.assert_not_called()
                    lock.assert_not_called()
                report = json.loads(out)
                self.assertEqual(report["schema_version"], "skill2workflow-bundle-gate-preview-0.2.0")
                schema = json.loads((ROOT / "schemas/bundle-gate-preview-0.2.0.schema.json").read_bytes())
                self.assertEqual(set(report), set(schema["required"]))
                self.assertEqual(report["branches"], json.loads(structural[1])["branches"])
                self.assertEqual(report["http_request_checks"], [
                    {"node_id": "prepare", "status": "blocked", "issue": "http_workflow_origin_blocked"},
                    {"node_id": "backup", "status": "blocked", "issue": "http_query_value_invalid"},
                    {"node_id": "notify", "status": "passed", "issue": None},
                ])
                code, shown, err = _invoke([*decide, "--dry-run", "--http-request-checks", "--format", "text"])
                self.assertEqual((code, err), (0, ""))
                self.assertIn("workflow HTTP origin policy", shown)
                self.assertIn("string, number, or boolean", shown)
                self.assertIn("passed", shown)
                for secret in (PRIVATE, origin, "/private", "/query/term", "decoy"):
                    self.assertNotIn(secret, out + shown)
                self.assertEqual(_invoke(["show", summary["run_id"], *args]), before)
                self.assertEqual(_invoke([*decide, "--dry-run"]), structural)

    def test_http_preview_checks_shared_nodes_once_and_refuses_excess_work_without_partial_output(self):
        workflow = _two_stage()
        gate = next(n for n in workflow["nodes"] if n["type"] == "human_gate")
        edge = next(e for e in workflow["edges"] if e["from"] == gate["id"] and e["to"] == gate["on_failure"])
        gate["on_failure"] = edge["to"] = gate["on_success"]
        with TemporaryDirectory() as temp:
            _, _, decide = _start(self, Path(temp), "json", workflow)
            code, out, err = _invoke([*decide, "--dry-run", "--http-request-checks"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["http_request_checks"], [
                {"node_id": gate["on_success"], "status": "passed", "issue": None}])
            with patch("skill2workflow.preflight.MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES", 1), \
                    patch("skill2workflow.preflight._mapped_http_request") as mapping:
                code, out, err = _invoke([*decide, "--dry-run", "--http-request-checks"])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("work budget", err)
                self.assertNotIn(PRIVATE, err)
                mapping.assert_not_called()
            for invalid in (decide, [*decide, "--outcome-only"], ["resume", "unknown"]):
                with self.assertRaises(SystemExit) as failure:
                    _invoke([*invalid, "--http-request-checks"])
                self.assertEqual(failure.exception.code, 2)

    def test_actual_local_refusal_agrees_with_preview_and_precedes_transport(self):
        for issue in ("http_workflow_origin_blocked", "http_query_value_invalid"):
            with self.subTest(issue=issue), TemporaryDirectory() as temp:
                workflow = _two_stage()
                del workflow["input_schema"]
                first = next(n for n in workflow["nodes"] if n["type"] == "tool_call")
                request = first["connector"]["request"]
                if issue == "http_workflow_origin_blocked":
                    request["allowed_origins"] = ["http://127.0.0.1:2"]
                else:
                    request["input_mapping"][0]["to"] = "/query/id"
                summary, args, decide = _start(self, Path(temp), "sqlite", workflow,
                                               payload={"case_id": [PRIVATE]})
                with patch("skill2workflow.connectors._open_http_request") as transport:
                    code, out, err = _invoke([*decide, "--dry-run", "--http-request-checks"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(json.loads(out)["http_request_checks"], [
                        {"node_id": first["id"], "status": "blocked", "issue": issue}])
                    self.assertEqual(json.loads(_invoke(["show", summary["run_id"], *args])[1])["status"], "waiting")
                    code, outcome, err = _invoke(decide)
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(json.loads(outcome)["status"], "failed")
                    state = json.loads(_invoke(["show", summary["run_id"], *args])[1])
                    self.assertEqual(state["node_results"][first["id"]]["status"], "failed")
                    transport.assert_not_called()

    def test_preview_compares_both_routes_without_crossing_another_gate_or_loading_a_writer(self):
        for backend in ("json", "sqlite"):
            with self.subTest(backend=backend), TemporaryDirectory() as temp:
                root = Path(temp)
                summary, args, decide = _start(self, root, backend, _two_stage())
                show = ["show", summary["run_id"], *args]
                before = _invoke(show)
                with patch("skill2workflow.bundle_runs.LocalExecutor") as executor, \
                        patch("skill2workflow.bundle_runs._decision_lock") as lock, \
                        patch("skill2workflow.cli._connector_runtime") as runtime, \
                        patch("skill2workflow.cli._credential_provider") as credentials:
                    code, out, err = _invoke([*decide, "--dry-run", "--credential-file", "absent",
                                              "--connector-fixture", "absent"])
                    self.assertEqual((code, err), (0, ""))
                    report = json.loads(out)
                    schema = json.loads((ROOT / "schemas/bundle-gate-preview-0.1.0.schema.json").read_bytes())
                    self.assertEqual(set(report), set(schema["required"]))
                    self.assertEqual(report["schema_version"], "skill2workflow-bundle-gate-preview-0.1.0")
                    self.assertEqual(report["schema_version"], schema["properties"]["schema_version"]["const"])
                    self.assertEqual(report["gate_node"], summary["current_node"])
                    self.assertEqual(report["waiting_event_sequence"], summary["event_count"])
                    self.assertEqual(report["bundle_sha256"], summary["bundle_run"]["bundle_sha256"])
                    self.assertEqual(report["selected_decision"], "approve")
                    approve, reject = (report["branches"][name] for name in ("approve", "reject"))
                    self.assertEqual(set(approve), set(schema["$defs"]["branch"]["required"]))
                    self.assertEqual(set(approve["connector_nodes"][0]), set(schema["$defs"]["connector"]["required"]))
                    self.assertEqual(approve["starts_at"], "node_002_submit_the_first_action")
                    self.assertEqual(approve["connector_nodes"], [{
                        "node_id": approve["starts_at"], "kind": "http", "http_method": "POST",
                        "http_target_issue": None, "attempt_limit_per_visit": 1,
                    }])
                    self.assertEqual(approve["next_gates"], ["node_003_review_the_second_action"])
                    self.assertEqual(approve["terminal_states"], ["failed"])
                    self.assertEqual(reject, {"starts_at": "failure", "connector_nodes": [], "next_gates": [],
                                              "terminal_states": ["failed"], "may_repeat_nodes": False})
                    code, text, err = _invoke([*decide, "--dry-run", "--reject", "--format", "text"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn("Reject (selected)", text)
                    self.assertIn("HTTP POST", text)
                    self.assertIn(approve["next_gates"][0], text)
                    for value in (PRIVATE, "127.0.0.1", "/prepare", "/commit", "node_004_submit", "case_id"):
                        self.assertNotIn(value, out + text)
                for unused in (executor, lock, runtime, credentials):
                    unused.assert_not_called()
                self.assertEqual(_invoke(show), before)
                self.assertFalse((root / "state" / ".bundle-decision.lock").exists())

    def test_preview_refuses_a_stale_observation_and_never_initializes_missing_state(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            summary, args, decide = _start(self, root, "sqlite", _two_stage())
            self.assertEqual(_invoke([*decide, "--reject"])[0], 0)
            after = _invoke(["show", summary["run_id"], *args])
            code, out, err = _invoke([*decide, "--dry-run"])
            self.assertEqual((code, out), (1, ""))
            self.assertIn("reviewed waiting gate", err)
            self.assertEqual(_invoke(["show", summary["run_id"], *args]), after)
            missing = root / "absent"
            self.assertEqual(_invoke([*decide, "--dry-run", "--state-dir", str(missing)])[:2], (1, ""))
            self.assertFalse(missing.exists())
            for argv in (["resume", summary["run_id"], "--dry-run"], [*decide, "--dry-run", "--outcome-only"],
                         [*decide, "--format", "text"]):
                with self.assertRaises(SystemExit) as caught:
                    _invoke(argv)
                self.assertEqual(caught.exception.code, 2)

    def test_fallback_precedes_failure_rejection_can_dispatch_and_only_real_cycles_warn(self):
        for cycle in (False, True):
            with self.subTest(cycle=cycle), TemporaryDirectory() as temp:
                summary, _, decide = _start(self, Path(temp), "json", _routes(cycle=cycle))
                code, out, err = _invoke([*decide, "--reject", "--dry-run", "--format", "json"])
                self.assertEqual((code, err), (0, ""))
                report = json.loads(out)
                self.assertEqual(report["selected_decision"], "reject")
                approve, reject = report["branches"]["approve"], report["branches"]["reject"]
                self.assertEqual([c["node_id"] for c in approve["connector_nodes"]], ["prepare", "backup"])
                self.assertEqual([c["attempt_limit_per_visit"] for c in approve["connector_nodes"]], [1, 3])
                self.assertEqual(approve["connector_nodes"][0]["http_target_issue"], "missing_url")
                self.assertEqual(approve["next_gates"], ["next"])
                self.assertEqual(approve["terminal_states"], ["failed"])
                self.assertEqual(approve["may_repeat_nodes"], cycle)
                self.assertEqual([c["node_id"] for c in reject["connector_nodes"]], ["notify"])
                self.assertEqual(reject["next_gates"], [summary["current_node"]])
                self.assertFalse(reject["may_repeat_nodes"])
                self.assertNotIn("decoy", out)
                self.assertNotIn(PRIVATE, out)

    def test_oversized_or_inconsistent_graph_refuses_instead_of_returning_a_partial_preview(self):
        with TemporaryDirectory() as temp:
            workflow = _routes()
            summary, _, _ = _start(self, Path(temp), "json", workflow)
            with patch("skill2workflow.gate_preview.MAX_WORKFLOW_EXPLANATION_BYTES", 64):
                with self.assertRaisesRegex(ValueError, "64 KiB"):
                    build_gate_preview(workflow, summary, approved=True)
            with patch("skill2workflow.gate_preview.MAX_WORKFLOW_EXPLANATION_NODES", 1), \
                    patch("skill2workflow.gate_preview.validate_workflow_structured") as validator:
                with self.assertRaisesRegex(ValueError, "graph review limit"):
                    build_gate_preview(workflow, summary, approved=True)
                validator.assert_not_called()
            for invalid in ({**workflow, "edges": []},
                            {**workflow, "workflow": {**workflow["workflow"], "id": PRIVATE}}):
                with self.assertRaisesRegex(ValueError, "^stored Workflow DSL cannot establish the reviewed gate's branches$"):
                    build_gate_preview(invalid, summary, approved=True)

    def test_terminal_text_escapes_node_identifiers_and_never_prints_arbitrary_http_methods(self):
        workflow = _routes()
        prepare = next(n for n in workflow["nodes"] if n["id"] == "prepare")
        prepare["connector"]["request"] = {"url": "http://127.0.0.1:1/" + PRIVATE, "method": PRIVATE}
        prepare["id"] = "prepare\u202e"
        for node in workflow["nodes"]:
            if node.get("on_success") == "prepare":
                node["on_success"] = prepare["id"]
        for edge in workflow["edges"]:
            for key in ("from", "to"):
                if edge[key] == "prepare":
                    edge[key] = prepare["id"]
        with TemporaryDirectory() as temp:
            summary, _, _ = _start(self, Path(temp), "json", workflow)
            report = build_gate_preview(workflow, summary, approved=True)
            text = render_gate_preview(report)
            self.assertIn("HTTP custom", text)
            self.assertIn(r"prepare\u202e", text)
            self.assertNotIn("\u202e", text)
            self.assertNotIn(PRIVATE, text + json.dumps(report))

    def test_http_assertions_are_dispatches_but_assertion_and_header_values_are_not_review_output(self):
        workflow = _routes()
        next(n for n in workflow["nodes"] if n["id"] == "prepare")["connector"] = {
            "id": "http_assert", "kind": "http_assert",
            "request": {"url": "http://127.0.0.1:1", "headers": {"X-Case": PRIVATE}},
            "assertions": [{"path": "/check", "equals": PRIVATE}],
        }
        with TemporaryDirectory() as temp:
            _, _, decide = _start(self, Path(temp), "json", workflow)
            code, out, err = _invoke([*decide, "--dry-run", "--format", "text"])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("HTTP GET (JSON assertion)", out)
            for value in ("/check", PRIVATE, "X-Case"):
                self.assertNotIn(value, out)

    def test_next_gate_needs_a_fresh_preview_and_both_previews_match_real_loopback_dispatch(self):
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Provider) as provider, TemporaryDirectory() as temp:
            server = threading.Thread(target=provider.serve_forever, daemon=True)
            server.start()
            try:
                origin = "http://127.0.0.1:" + str(provider.server_port)
                skill = (ROOT / "examples/skills/two-stage-http/SKILL.md").read_text(encoding="utf-8")
                workflow = compile_ir_to_workflow(parse_skill_text(skill.replace("https://example.invalid", origin)))
                first, args, decide = _start(self, Path(temp), "sqlite", workflow)
                for index, target in enumerate(("prepare", "commit")):
                    with self.subTest(stage=target):
                        code, out, err = _invoke([*decide, "--dry-run"])
                        self.assertEqual((code, err), (0, ""))
                        preview = json.loads(out)
                        effects = preview["branches"]["approve"]["connector_nodes"]
                        self.assertEqual(len(effects), 1)
                        code, detail, err = _invoke([*decide, "--dry-run", "--http-request-checks"])
                        self.assertEqual((code, err), (0, ""))
                        self.assertEqual(json.loads(detail)["http_request_checks"], [
                            {"node_id": effects[0]["node_id"], "status": "passed", "issue": None}])
                        self.assertEqual(len(requests), index)
                        self.assertNotIn(origin, out)
                        self.assertNotIn(PRIVATE, out)
                        code, receipt, err = _invoke(decide)
                        self.assertEqual((code, err), (0, ""))
                        self.assertEqual(json.loads(receipt)["status"], "waiting" if index == 0 else "completed")
                        raw = json.loads(_invoke(["show", first["run_id"], *args])[1])
                        admitted = [e["node_id"] for e in raw["events"][preview["waiting_event_sequence"]:]
                                    if e["type"] == "connector_started"]
                        self.assertEqual(admitted, [effects[0]["node_id"]])
                        self.assertEqual(requests[-1], ("/" + target, {"case_id": PRIVATE, "stage": target}))
                        self.assertEqual(_invoke([*decide, "--dry-run"])[:2], (1, ""))
                        self.assertEqual(_invoke([*decide, "--dry-run", "--http-request-checks"])[:2], (1, ""))
                        self.assertEqual(len(requests), index + 1)
                        review = Path(temp) / "next.json"
                        review.write_text(receipt, encoding="utf-8")
                        decide = ["resume", first["run_id"], *args, "--reviewed-bundle-summary", str(review)]
            finally:
                provider.shutdown()
                server.join(3)
