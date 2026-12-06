import json
from pathlib import Path
from unittest import TestCase

from scripts.skill2workflow_testing.service import linear_workflow, tool_workflow
from tests.support.workflows import invalid_step_edges

from skill2workflow.compiler import (
    SKILL_COMPILE_REVIEW_SCHEMA_VERSION,
    compile_ir_to_workflow,
    summarize_skill_compile,
    validate_workflow,
    validate_workflow_structured,
)


class CompilerTests(TestCase):
    def test_compiled_edge_projection_preserves_each_dsl_wire_order_and_implicit_failure(self):
        steps = [{"title": "Check", "node_type": "human_gate"}, {"title": "Continue", "node_type": "step"}]
        classic = compile_ir_to_workflow({"ordered_step_details": steps})
        paths = [("start", "node_001_check"), ("node_001_check", "node_002_continue"), ("node_002_continue", "end")]
        expected = [{"id": f"edge_{i:03d}_{source}_to_{target}", "from": source, "to": target,
                     "condition": None, "label": "next"} for i, (source, target) in enumerate(paths, 1)]
        expected.extend({"id": f"edge_{source}_failure", "from": source, "to": "failure",
                         "condition": {"expr": "node.status == 'failed'"}, "label": "failure"} for source, _ in paths[1:])
        self.assertEqual(json.dumps(classic["edges"]), json.dumps(expected))

        steps[0]["next"] = "2"
        advanced = compile_ir_to_workflow({"ordered_step_details": steps})
        labeled_edges = [("start", "node_001_check", "next"),
                         ("node_001_check", "node_002_continue", "next"), ("node_001_check", "failure", "failure"),
                         ("node_002_continue", "end", "next"), ("node_002_continue", "failure", "failure")]
        self.assertEqual(json.dumps(advanced["edges"]), json.dumps([
            {"id": f"edge_{source}_{label}", "from": source, "to": target, "label": label, "condition": None}
            for source, target, label in labeled_edges
        ]))

        decision = {"title": "Choose", "node_type": "decision",
                    "decision": {"default": "end", "branches": [{"when": {"path": "/input/choice", "equals": True}, "to": "end"}]}}
        workflow = compile_ir_to_workflow({"ordered_step_details": [decision]})
        self.assertEqual([edge["label"] for edge in workflow["edges"]], ["next", "branch_0", "default"])
        self.assertEqual([node["id"] for node in workflow["nodes"]], ["start", "node_001_choose", "end"])

    def test_numeric_policy_errors_keep_graph_precedence_and_legacy_null_inheritance(self):
        from enum import IntEnum

        class Attempt(IntEnum):
            ONE = 1

        for version in ("0.1.0", "0.2.0", "0.3.0"):
            workflow = _http_mapping_workflow([])
            workflow["schema_version"] = version
            node = workflow["nodes"][0]
            node.update(timeout_ms=True, retry={"max_attempts": Attempt.ONE, "backoff_ms": 60001})
            workflow["policies"] = {"default_retry": {"max_attempts": -1, "backoff_ms": None},
                                    "default_timeout_ms": None, "workflow_timeout_ms": 2592000001}
            expected = [
                ("node_timeout_invalid", ["nodes", 0, "timeout_ms"], "start timeout_ms must be an integer between 0 and 86400000"),
                ("retry_max_attempts_invalid", ["nodes", 0, "retry", "max_attempts"], "retry.max_attempts must be a non-negative integer"),
                ("retry_backoff_invalid", ["nodes", 0, "retry", "backoff_ms"], "retry.backoff_ms must be an integer between 0 and 60000"),
                ("retry_max_attempts_invalid", ["policies", "default_retry", "max_attempts"], "retry.max_attempts must be a non-negative integer"),
                ("policy_timeout_invalid", ["policies", "default_timeout_ms"], "policies.default_timeout_ms must be an integer between 0 and 86400000"),
                ("policy_workflow_timeout_invalid", ["policies", "workflow_timeout_ms"], "policies.workflow_timeout_ms must be an integer between 0 and 2592000000"),
            ]
            for legacy in (False, True):
                with self.subTest(version=version, legacy=legacy):
                    self.assertEqual(validate_workflow_structured(workflow, legacy_diagnostics=legacy),
                                     [dict(code=c, path=p, message=m, severity="error") for c, p, m in expected])
            workflow["policies"] = {}
            node.update(timeout_ms=0, retry={"max_attempts": None, "backoff_ms": None})
            partial = validate_workflow_structured(workflow)
            self.assertEqual([row["path"] for row in partial], [
                ["nodes", 0, "retry", field] for field in ("max_attempts", "backoff_ms") if version == "0.3.0"
            ])

    def test_step_references_reject_ambiguous_titles_and_preserve_stable_numeric_and_id_targets(self):
        steps = [{"title": "Enter", "next": "Repeat"}, {"title": "Repeat"}, {"title": "Repeat"}]
        with self.assertRaisesRegex(ValueError, "Invalid Skill step reference"):
            compile_ir_to_workflow({"ordered_step_details": steps})
        steps[0]["next"] = "2"
        numbered = compile_ir_to_workflow({"ordered_step_details": steps})
        steps[0]["next"] = "node_002_repeat"
        self.assertEqual(compile_ir_to_workflow({"ordered_step_details": steps}), numbered)
        self.assertEqual(numbered["nodes"][1]["on_success"], "node_002_repeat")

    def test_dag_shape_and_semantic_findings_keep_public_paths_and_order(self):
        from tests.test_dag_runner import dag
        workflow = dag("for_each")
        workflow["nodes"][1].update(side_effect="invalid", compensation={"version": "x"},
                                    max_concurrency=0, items="/input/~x", max_items=0)
        findings = validate_workflow_structured(workflow)
        self.assertEqual([(row["code"], row["path"]) for row in findings], [
            ("invalid_side_effect", ["nodes", 1, "side_effect"]),
            ("workflow_reference_invalid", ["nodes", 1, "compensation"]),
            ("dag_concurrency_invalid", ["nodes", 1, "max_concurrency"]),
            ("for_each_pointer_invalid", ["nodes", 1, "items"]),
            ("for_each_limit_invalid", ["nodes", 1, "max_items"]),
        ])

    def test_compilation_reuses_mapping_shapes_but_checks_unvalidated_assertion_sources(self):
        from unittest.mock import patch

        mapping = {"from": "/input/id", "to": "/query/id"}
        workflow = _http_mapping_workflow([])
        binding = workflow["nodes"][1]["connector"]
        binding["request"] = {"url": "https://example.test/", "input_mapping": [mapping]}
        ir = {"ordered_step_details": [{"title": "Call", "node_type": "tool_call", "connector": binding}]}
        with patch("skill2workflow.compiler.http_mapping_issues") as diagnose:
            compiled = compile_ir_to_workflow(ir)
            self.assertEqual(compiled["nodes"][1]["connector"]["request"]["input_mapping"], [mapping])
            for version in ("0.1.0", "0.2.0", "0.3.0"):
                workflow["schema_version"] = version
                self.assertEqual(validate_workflow_structured(workflow), [])
            diagnose.assert_not_called()

        binding.update(id="http_assert", kind="http_assert", assertions=[{"path": "", "equals": 1}])
        mapping["from"] = "/wrong"
        with self.assertRaisesRegex(ValueError, "^Invalid Skill step annotation$"):
            compile_ir_to_workflow(ir)

    def test_source_mapping_newline_keeps_each_dsl_versions_own_diagnostic(self):
        # A legacy nonempty pointer tail can consist solely of a newline. The
        # stricter dot-pattern in DSL 0.3 still supplies its typed diagnostic.
        workflow = _http_mapping_workflow([{"from": "/input/\n", "to": "/body/id"}])
        for version in ("0.1.0", "0.2.0", "0.3.0"):
            workflow["schema_version"] = version
            expected = [] if version != "0.3.0" else [{
                "code": "workflow_field_invalid", "message": "workflow.nodes.1.connector.request.input_mapping.0.from does not match the documented JSON shape",
                "path": ["nodes", 1, "connector", "request", "input_mapping", 0, "from"], "severity": "error",
            }]
            self.assertEqual(validate_workflow_structured(workflow), expected)

    def test_http_admission_keeps_all_diagnostics_in_field_order(self):
        workflow = compile_ir_to_workflow({"ordered_steps": ["Record result"]})
        request = {"allowed_origins": [1, "https://example.test/private-path"], "input_mapping": [
            {"from": "/wrong", "to": "/query/invalid/another", "required": 1}, False,
        ]}
        workflow["nodes"][1].update(type="tool_call", connector={"id": "http", "request": request})
        findings = validate_workflow_structured(workflow)
        self.assertEqual([(row["code"], row["path"][4:]) for row in findings], [
            ("allowed_origin_entry_invalid", ["allowed_origins", 0]),
            ("allowed_origin_entry_invalid", ["allowed_origins", 1]),
            ("input_mapping_source_invalid", ["input_mapping", 0, "from"]),
            ("input_mapping_target_invalid", ["input_mapping", 0, "to"]),
            ("input_mapping_required_invalid", ["input_mapping", 0, "required"]),
            ("input_mapping_invalid", ["input_mapping", 1]),
        ])
        self.assertTrue(all(row["path"][:4] == ["nodes", 1, "connector", "request"] for row in findings))
        self.assertNotIn("private-path", str(findings))

    def test_guarded_decision_fanout_checks_each_port_without_rewalking_its_siblings(self):
        class CountedBranches(list):
            def __iter__(self):
                self.scans += 1
                return super().__iter__()

        condition = {"path": "/input/ready", "equals": True}
        branches = CountedBranches([{"when": condition, "to": "end"} for _ in range(48)])
        branches.scans = 0
        workflow = {"schema_version": "0.3.0", "entry": "select",
                    "workflow": {"id": "select", "name": "Select", "version": "1", "status": "draft"},
                    "nodes": [{"id": "select", "type": "decision", "title": "Select", "branches": branches,
                               "default": "end"}, {"id": "end", "type": "end", "title": "End"}],
                    "edges": [{"id": label, "from": "select", "to": "end", "label": label}
                              for label in [*(f"branch_{i}" for i in range(len(branches))), "default"]]}
        self.assertEqual(validate_workflow_structured(workflow), [])
        unguarded = branches.scans
        for edge in workflow["edges"]:
            edge["condition"] = condition
        branches.scans = 0
        self.assertEqual(validate_workflow_structured(workflow), [])
        self.assertLessEqual(branches.scans, unguarded + 1)

    def test_disconnected_cycles_and_multiple_roots_keep_their_ordered_diagnostics(self):
        workflow = {"entry": "entry",
                    "workflow": {"id": "fork", "name": "Fork", "version": "1", "status": "draft"},
                    "nodes": [{"id": key, "type": "step", "title": key, "on_success": target}
                              for key, target in (("first", "second"), ("second", "first"), ("entry", "done"))]
                             + [{"id": "done", "type": "end", "title": "Done"}],
                    "edges": [{"id": key, "from": key, "to": target}
                              for key, target in (("first", "second"), ("second", "first"), ("entry", "done"))]}
        for version in ("0.1.0", "0.2.0", "0.3.0"):
            workflow["schema_version"] = version
            with self.subTest(version=version):
                result = validate_workflow_structured(workflow)
                self.assertEqual([row["code"] for row in result],
                                 ([] if version == "0.1.0" else ["workflow_cycle"]) + ["unreachable_nodes"])
                self.assertEqual(result[-1]["message"], "unreachable nodes: first, second")
        workflow["nodes"][1]["on_success"] = workflow["edges"][1]["to"] = "done"
        self.assertEqual([row["message"] for row in validate_workflow_structured(workflow)],
                         ["unreachable nodes: first, second"])

    def test_cycle_through_a_long_chain_has_a_structured_diagnostic(self):
        size = 1200
        names = [f"step_{index}" for index in range(size)]
        chain = list(zip(names, names[1:] + [names[0]], strict=True))
        workflow = {
            "schema_version": "0.2.0", "entry": names[0],
            "workflow": {"id": "long_chain", "name": "Long chain", "version": "1", "status": "draft"},
            "nodes": [{"id": a, "type": "step", "title": a, "on_success": b} for a, b in chain],
            "edges": [{"id": "to_" + b, "from": a, "to": b} for a, b in chain],
        }
        self.assertIn("workflow_cycle", [row["code"] for row in validate_workflow_structured(workflow)])
        workflow["nodes"][-1] = {"id": names[-1], "type": "end", "title": "Done"}
        workflow["edges"].pop()
        self.assertEqual(validate_workflow_structured(workflow), [])

    def test_decision_requires_each_label_even_when_two_ports_share_a_destination(self):
        from unittest.mock import patch
        from skill2workflow.domain.graph import decision_routes

        workflow = {"schema_version": "0.2.0", "entry": "choose",
                    "workflow": {"id": "shared", "name": "Shared", "version": "1", "status": "draft"},
                    "nodes": [{"id": "choose", "title": "Choose", "type": "decision", "default": "end",
                               "branches": [{"when": {"path": "/input/ok", "exists": True}, "to": "end"}]},
                              {"id": "end", "type": "end", "title": "Done"}],
                    "edges": [{"id": "fallback", "from": "choose", "to": "end", "label": "default"}]}
        with patch("skill2workflow.compiler._decision_targets", wraps=decision_routes) as routes:
            missing = [row["path"] for row in validate_workflow_structured(workflow) if row["code"] == "transition_edge_missing"]
        routes.assert_called_once_with(workflow["nodes"][0])
        self.assertEqual(missing, [["nodes", 0, "branch_0"]])
        workflow["edges"].append({"id": "first", "from": "choose", "to": "end", "label": "branch_0"})
        self.assertEqual(validate_workflow_structured(workflow), [])

    def test_skill_compile_review_is_source_free_and_reports_inferred_controls(self):
        ir = {
            "metadata": {"name": "review"},
            "hard_gates": ["Obtain human approval."],
            "ordered_step_details": [
                {"title": "Ask for approval", "detail": "", "line": 10, "section": "Checklist"},
                {"title": "Verify completion", "detail": "", "line": 11, "section": "Checklist"},
            ],
            "ordered_steps": ["Ask for approval", "Verify completion"],
        }

        review = summarize_skill_compile(ir, compile_ir_to_workflow(ir))

        self.assertEqual(
            review,
            {
                "schema_version": SKILL_COMPILE_REVIEW_SCHEMA_VERSION,
                "ordered_step_count": 2,
                "executable_node_count": 2,
                "human_gate_count": 1,
                "verification_node_count": 1,
                "hard_gate_count": 1,
                "notices": ["inferred_node:1:human_gate:approval", "inferred_node:2:verification:verify"],
            },
        )
        self.assertNotIn("Obtain human approval.", str(review))

    def test_skill_compile_review_calls_out_missing_inferred_controls(self):
        ir = {"metadata": {}, "hard_gates": [], "ordered_steps": []}

        review = summarize_skill_compile(ir, compile_ir_to_workflow(ir))

        self.assertEqual(review["ordered_step_count"], 0)
        self.assertEqual(review["executable_node_count"], 1)
        self.assertEqual(
            review["notices"],
            [
                "checklist_not_found",
                "human_gate_not_inferred",
                "verification_not_inferred",
                "inferred_node:1:step:",
            ],
        )

    def test_validate_rejects_non_object_workflow_documents(self):
        structured = validate_workflow_structured(["not", "a", "workflow"])

        self.assertEqual(
            structured,
            [
                {
                    "code": "workflow_not_object",
                    "message": "workflow document must be a JSON object",
                    "path": [],
                    "severity": "error",
                }
            ],
        )
        self.assertEqual(
            validate_workflow(["not", "a", "workflow"]),
            ["workflow document must be a JSON object"],
        )

    def test_compile_ordered_steps_to_valid_workflow(self):
        ir = {
            "metadata": {"name": "approval-flow", "description": "Approval workflow"},
            "hard_gates": ["Do NOT publish until the user approves the draft."],
            "ordered_steps": ["Explore", "Ask user for approval", "Publish"],
            "tool_hints": [],
            "human_gates": [],
            "verification_rules": [],
            "source_path": "SKILL.md",
        }

        workflow = compile_ir_to_workflow(ir)
        errors = validate_workflow(workflow)

        self.assertEqual(errors, [])
        self.assertEqual(workflow["entry"], "start")
        self.assertIn(
            "node_002_ask_user_for_approval",
            {node["id"] for node in workflow["nodes"]},
        )
        human_node = next(
            node
            for node in workflow["nodes"]
            if node["id"] == "node_002_ask_user_for_approval"
        )
        self.assertEqual(human_node["type"], "human_gate")

    def test_compile_uses_ordered_step_details_for_node_metadata(self):
        ir = {
            "metadata": {"name": "brainstorming", "description": "Design workflow"},
            "hard_gates": [],
            "ordered_steps": [
                "Explore project context — check files, docs, recent commits",
                "User reviews written spec — ask user to review the spec file before proceeding",
            ],
            "ordered_step_details": [
                {
                    "title": "Explore project context",
                    "detail": "check files, docs, recent commits",
                    "line": 24,
                    "section": "Checklist",
                },
                {
                    "title": "User reviews written spec",
                    "detail": "ask user to review the spec file before proceeding",
                    "line": 31,
                    "section": "Checklist",
                },
            ],
            "tool_hints": [],
            "human_gates": [],
            "verification_rules": [],
            "source_path": "skills/brainstorming/SKILL.md",
        }

        workflow = compile_ir_to_workflow(ir)

        explore = next(node for node in workflow["nodes"] if node["id"] == "node_001_explore_project_context")
        review = next(node for node in workflow["nodes"] if node["id"] == "node_002_user_reviews_written_spec")

        self.assertEqual(explore["title"], "Explore project context")
        self.assertEqual(explore["description"], "check files, docs, recent commits")
        self.assertEqual(
            explore["metadata"]["source"],
            {
                "file": "skills/brainstorming/SKILL.md",
                "kind": "ordered_step",
                "index": 1,
                "line": 24,
                "section": "Checklist",
                "inferred_type": "verification",
                "matched_term": "check",
            },
        )
        self.assertEqual(review["type"], "human_gate")

    def test_compile_binds_default_connectors_for_connector_nodes(self):
        ir = {
            "metadata": {"name": "tool-flow", "description": "Tool workflow"},
            "hard_gates": [],
            "ordered_steps": [
                "Run tool to fetch account data",
                "Ask user for approval",
            ],
            "tool_hints": [],
            "human_gates": [],
            "verification_rules": [],
            "source_path": "SKILL.md",
        }

        workflow = compile_ir_to_workflow(ir)
        errors = validate_workflow(workflow)

        tool_node = workflow["nodes"][1]
        human_node = next(node for node in workflow["nodes"] if node["type"] == "human_gate")
        self.assertEqual(errors, [])
        self.assertEqual(tool_node["type"], "step")
        self.assertNotIn("connector", tool_node)
        self.assertEqual(human_node["connector"]["id"], "manual")
        self.assertEqual(human_node["connector"]["kind"], "manual")

    def test_validate_rejects_invalid_edges(self):
        workflow = invalid_step_edges()
        workflow["edges"].append({"id": "edge_extra", "from": "start", "to": "end", "condition": None, "label": "next"})

        errors = validate_workflow(workflow)

        self.assertIn("edge ids must be unique", errors)
        self.assertIn("edge_1.to references missing node missing", errors)
        self.assertIn("start.on_success must have matching edge to step", errors)
        self.assertIn("edge_extra from start to end is not declared by node transitions", errors)

    def test_validate_rejects_end_nodes_with_outgoing_edges(self):
        workflow = linear_workflow("workflow_bad_end", "bad-end")
        workflow["nodes"][-1]["on_success"] = "start"
        workflow["edges"][0].update(id="edge_1", condition=None)
        workflow["edges"].append({"id": "edge_2", "from": "end", "to": "start", "condition": None, "label": "next"})

        errors = validate_workflow(workflow)

        self.assertIn("end end must not define on_success", errors)
        self.assertIn("edge_2 must not originate from terminal node end", errors)

    def test_validate_rejects_tool_call_without_connector_binding(self):
        workflow = linear_workflow("workflow_missing_connector", "missing-connector")
        workflow["nodes"][0]["on_success"] = "tool"
        workflow["nodes"].insert(1, {"id": "tool", "type": "tool_call", "title": "Call tool", "on_success": "end"})
        workflow["edges"] = [
            {"id": "edge_start_tool", "from": "start", "to": "tool", "label": "next"},
            {"id": "edge_tool_end", "from": "tool", "to": "end", "label": "next"},
        ]

        errors = validate_workflow_structured(workflow)

        self.assertTrue(any(error["code"] == "connector_binding_missing" for error in errors))

    def test_validate_accepts_http_input_mapping_contract(self):
        workflow = _http_mapping_workflow(
            [
                {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                {"from": "/input/page", "to": "/query/page", "required": False},
            ]
        )

        errors = validate_workflow_structured(workflow)

        self.assertEqual(errors, [])

    def test_validate_accepts_metadata_http_response_mode(self):
        workflow = _http_mapping_workflow([])
        workflow["nodes"][1]["connector"]["request"]["response_mode"] = "metadata"

        self.assertEqual(validate_workflow_structured(workflow), [])

    def test_validate_accepts_http_origin_allowlist(self):
        workflow = _http_mapping_workflow([])
        workflow["nodes"][1]["connector"]["request"]["allowed_origins"] = [
            "http://127.0.0.1:8080",
            "https://api.example.com/",
        ]

        self.assertEqual(validate_workflow_structured(workflow), [])

    def test_validate_rejects_invalid_http_origin_allowlist(self):
        cases = [
            ([], "allowed_origins_invalid"),
            (["https://api.example.com/path?q=1"], "allowed_origin_entry_invalid"),
            (["https://user:pass@api.example.com"], "allowed_origin_entry_invalid"),
            (["http://api.example.com:bad"], "allowed_origin_entry_invalid"),
        ]
        for origins, code in cases:
            with self.subTest(origins=origins):
                workflow = _http_mapping_workflow([])
                workflow["nodes"][1]["connector"]["request"]["allowed_origins"] = origins
                self.assertIn(code, {error["code"] for error in validate_workflow_structured(workflow)})

    def test_validate_rejects_invalid_http_input_mapping_contract(self):
        cases = [
            ("not-list", "input_mapping_invalid"),
            ([{"from": "/trigger/id", "to": "/body/customer_id"}], "input_mapping_source_invalid"),
            ([{"from": "/input/", "to": "/body/customer_id"}], "input_mapping_source_invalid"),
            ([{"from": "/input/customer_id", "to": "/headers/X-Customer"}], "input_mapping_target_invalid"),
            ([{"from": "/input/customer_id", "to": "/body/"}], "input_mapping_target_invalid"),
            ([{"from": "/input/customer_id", "to": "/query/filter/customer_id"}], "input_mapping_target_invalid"),
            ([{"from": "/input/customer_id", "to": "/body/customer_id", "required": "yes"}], "input_mapping_required_invalid"),
        ]

        for input_mapping, code in cases:
            with self.subTest(code=code):
                workflow = _http_mapping_workflow(input_mapping)

                errors = validate_workflow_structured(workflow)

                self.assertTrue(any(error["code"] == code for error in errors), errors)

        workflow = _http_mapping_workflow([])
        workflow["nodes"][1]["connector"]["request"]["response_mode"] = "raw"
        self.assertTrue(
            any(error["code"] == "response_mode_invalid" for error in validate_workflow_structured(workflow))
        )

    def test_default_timeout_policy_has_a_bounded_contract(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas" / "workflow.schema.json").read_text(encoding="utf-8"))
        timeout_schema = schema["$defs"]["policies"]["properties"]["default_timeout_ms"]
        self.assertEqual(timeout_schema["minimum"], 0)
        self.assertEqual(timeout_schema["maximum"], 86400000)

        workflow = _http_mapping_workflow([])
        workflow["policies"] = {"default_timeout_ms": 86400001}
        errors = validate_workflow_structured(workflow)
        self.assertIn("policy_timeout_invalid", {error["code"] for error in errors})

    def test_node_timeout_has_a_bounded_contract(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas" / "workflow.schema.json").read_text(encoding="utf-8"))
        timeout_schema = schema["$defs"]["node"]["properties"]["timeout_ms"]
        self.assertEqual(timeout_schema["minimum"], 0)
        self.assertEqual(timeout_schema["maximum"], 86400000)

        workflow = _http_mapping_workflow([])
        workflow["nodes"][1]["timeout_ms"] = 86400001
        errors = validate_workflow_structured(workflow)
        self.assertIn("node_timeout_invalid", {error["code"] for error in errors})

    def test_workflow_timeout_policy_has_a_bounded_contract(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas" / "workflow.schema.json").read_text(encoding="utf-8"))
        timeout_schema = schema["$defs"]["policies"]["properties"]["workflow_timeout_ms"]
        self.assertEqual(timeout_schema["minimum"], 0)
        self.assertEqual(timeout_schema["maximum"], 2_592_000_000)

        workflow = _http_mapping_workflow([])
        workflow["policies"] = {"workflow_timeout_ms": 2_592_000_001}
        errors = validate_workflow_structured(workflow)
        self.assertIn("policy_workflow_timeout_invalid", {error["code"] for error in errors})

    def test_declared_fallback_transition_requires_a_matching_edge(self):
        unsupported = _http_mapping_workflow([])
        unsupported["nodes"][0]["on_fallback"] = "call_api"
        self.assertIn(
            "fallback_transition_unsupported",
            {error["code"] for error in validate_workflow_structured(unsupported)},
        )

        workflow = _http_mapping_workflow([])
        workflow["nodes"][1]["on_fallback"] = "fallback"

        errors = validate_workflow_structured(workflow)
        self.assertTrue(any(error["code"] == "node_transition_target_missing" for error in errors), errors)

        workflow["nodes"].insert(
            2,
            {"id": "fallback", "type": "step", "title": "Fallback", "on_success": "end", "on_failure": "failure"},
        )
        errors = validate_workflow_structured(workflow)
        self.assertTrue(any(error["code"] == "transition_edge_missing" for error in errors), errors)
        workflow["edges"].extend(
            [
                {"id": "edge_call_fallback", "from": "call_api", "to": "fallback", "label": "fallback"},
                {"id": "edge_fallback_end", "from": "fallback", "to": "end", "label": "next"},
                {"id": "edge_fallback_failure", "from": "fallback", "to": "failure", "label": "failure"},
            ]
        )
        errors = validate_workflow_structured(workflow)
        self.assertEqual(errors, [])


def _http_mapping_workflow(input_mapping):
    return tool_workflow("0.1.0", "workflow_mapping", "mapping", "call_api", "Call API", {
        "id": "http", "kind": "http", "request": {
            "method": "POST", "url": "http://127.0.0.1:8080/example",
            "body": {"source": "static"}, "input_mapping": input_mapping,
        },
    })
