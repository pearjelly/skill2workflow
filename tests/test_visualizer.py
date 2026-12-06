import copy
from unittest import TestCase

from skill2workflow.compiler import validate_workflow
from skill2workflow.visualizer import apply_litegraph_edits_to_workflow, run_overlay_for_nodes, workflow_to_litegraph


class VisualizerTests(TestCase):
    def test_fanout_ports_are_projected_once_with_or_without_explicit_edges(self):
        from unittest.mock import patch
        from skill2workflow.visualizer import _output_ports

        workflow = _approval_workflow()
        workflow["schema_version"] = "0.3.0"
        root = workflow["nodes"][0]
        root.update(type="parallel", branches=[f"child_{index}" for index in range(64)])
        workflow["nodes"].extend({"id": child, "type": "step", "on_success": "end"} for child in root["branches"])
        explicit = [{"from": root["id"], "to": child, "label": f"parallel_{index}"}
                    for index, child in enumerate(root["branches"])]
        for edges in (explicit, []):
            with self.subTest(derived=not edges), patch("skill2workflow.visualizer._output_ports", wraps=_output_ports) as ports:
                workflow["edges"] = edges
                graph = workflow_to_litegraph(workflow)
                self.assertEqual([output["name"] for output in graph["nodes"][0]["outputs"]],
                                 ["success"] + [f"parallel_{index}" for index in range(64)])
                self.assertTrue(all(output["links"] for output in graph["nodes"][0]["outputs"][1:]))
                self.assertEqual(ports.call_count, len(workflow["nodes"]))

    def test_http_repair_preserves_literal_title_and_unedited_action_fields(self):
        workflow = _authoring_workflow()
        node = workflow["nodes"][2]
        node.update(title=" Send\r\nsummary ", description="First\r\nSecond\rThird")
        node["action"].update(instruction="Review\r\nWrite", prompt=None)
        graph = workflow_to_litegraph(workflow)
        graph["nodes"][2]["properties"]["connector"]["request"]["url"] = "https://example.invalid/work"
        expected = copy.deepcopy(workflow)
        expected["nodes"][2]["connector"]["request"]["url"] = "https://example.invalid/work"
        self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), expected)
        graph["nodes"][2]["title"] = "  New title  "
        self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph)["nodes"][2]["title"], "New title")
        graph["nodes"][2]["title"] = "  "
        with self.assertRaisesRegex(ValueError, "title must not be empty"):
            apply_litegraph_edits_to_workflow(workflow, graph)

    def test_unchanged_legacy_http_metadata_survives_other_edits_without_coercion(self):
        for value in (None, False, 0, 1.0, ["private-canary"], {"b": [True, 1], "a": 0}):
            workflow = _authoring_workflow()
            request = workflow["nodes"][2]["connector"]["request"]
            request.update(method=value, url=value, headers=value)
            # A historical draft can be inspected and edited before it satisfies
            # the current DSL shape required for admission.
            self.assertTrue(validate_workflow(workflow))
            graph = workflow_to_litegraph(workflow)
            graph["nodes"][2]["properties"]["connector"]["request"]["body"] = {"reviewed": True}
            actual = apply_litegraph_edits_to_workflow(workflow, graph, preserve_http_draft=True)["nodes"][2]["connector"]["request"]
            for key in ("method", "url", "headers"):
                self.assertIs(type(actual[key]), type(value))
                self.assertEqual(actual[key], value)
            self.assertEqual(actual["body"], {"reviewed": True})

    def test_new_ill_typed_http_graph_edits_are_not_coerced_or_mistaken_for_the_original(self):
        for key in ("url", "method", "headers"):
            for old, changed in ((False, 0), ([1], [True]), ([1], [1.0]), ("ok", ["private-canary"])):
                with self.subTest(key=key, old=old, changed=changed):
                    workflow = _authoring_workflow()
                    workflow["nodes"][2]["connector"]["request"][key] = old
                    graph = workflow_to_litegraph(workflow)
                    graph["nodes"][2]["properties"]["connector"]["request"][key] = changed
                    with self.assertRaisesRegex(ValueError, "connector.request." + key) as error:
                        apply_litegraph_edits_to_workflow(workflow, graph)
                    self.assertNotIn("private-canary", str(error.exception))
            workflow = _authoring_workflow()
            request = workflow["nodes"][2]["connector"]["request"]
            request.pop(key, None)
            graph = workflow_to_litegraph(workflow)
            graph["nodes"][2]["properties"]["connector"]["request"][key] = None
            with self.assertRaisesRegex(ValueError, "connector.request." + key):
                apply_litegraph_edits_to_workflow(workflow, graph)

    def test_layout_only_edits_preserve_source_http_timeout_value_and_type(self):
        for value in (0.5, 1.0, "3000", True, False, None, 0, 125):
            with self.subTest(value=value):
                workflow = _authoring_workflow()
                request = next(n["connector"]["request"] for n in workflow["nodes"] if n["type"] == "tool_call")
                request["timeout_ms"] = value
                graph = workflow_to_litegraph(workflow)
                graph["nodes"][0]["pos"] = [100, 120]
                result = apply_litegraph_edits_to_workflow(workflow, graph)
                actual = next(n["connector"]["request"] for n in result["nodes"] if n["type"] == "tool_call")
                self.assertIs(type(actual["timeout_ms"]), type(value))
                self.assertEqual(actual["timeout_ms"], value)

    def test_http_timeout_edits_require_exact_integers_without_confusing_bool_with_one(self):
        for value, expected in ((True, None), (False, None), (0.5, None), (-0.5, None), (None, None),
                                ("3000", 3000), (25, 25), (2.0, 2), (0, 0)):
            with self.subTest(value=value):
                workflow = _authoring_workflow()
                request = next(n["connector"]["request"] for n in workflow["nodes"] if n["type"] == "tool_call")
                request["timeout_ms"] = 1
                graph = workflow_to_litegraph(workflow)
                graph_request = next(n["properties"]["connector"]["request"] for n in graph["nodes"]
                                     if n["properties"]["node_type"] == "tool_call")
                graph_request["timeout_ms"] = value
                if expected is None:
                    with self.assertRaisesRegex(ValueError, r"connector\.request\.timeout_ms"):
                        apply_litegraph_edits_to_workflow(workflow, graph)
                else:
                    updated = apply_litegraph_edits_to_workflow(workflow, graph)
                    actual = next(n["connector"]["request"]["timeout_ms"] for n in updated["nodes"] if n["type"] == "tool_call")
                    self.assertIs(type(actual), int)
                    self.assertEqual(actual, expected)
                self.assertIs(type(request["timeout_ms"]), int)
                self.assertEqual(request["timeout_ms"], 1)

    def test_workflow_to_litegraph_preserves_nodes_edges_and_properties(self):
        workflow = _approval_workflow()

        graph = workflow_to_litegraph(workflow)

        self.assertEqual(graph["version"], "skill2workflow-litegraph-0.1.0")
        self.assertEqual(graph["last_node_id"], 4)
        self.assertEqual(graph["last_link_id"], 3)
        self.assertEqual(len(graph["nodes"]), 4)
        self.assertEqual(len(graph["links"]), 3)

        start = graph["nodes"][0]
        review = graph["nodes"][1]
        self.assertEqual(start["type"], "skill2workflow/start")
        self.assertEqual(start["properties"]["workflow_node_id"], "start")
        self.assertEqual(start["properties"]["node_type"], "start")
        self.assertEqual(review["title"], "Review")
        self.assertEqual(review["type"], "skill2workflow/human_gate")
        self.assertEqual(review["properties"]["description"], "Human review gate.")
        self.assertEqual(review["properties"]["source"], {"file": "SKILL.md", "line": 12})

        start_to_review = graph["links"][0]
        self.assertEqual(start_to_review, [1, 1, 0, 2, 0, "flow"])
        self.assertEqual(start["outputs"][0]["links"], [1])
        self.assertEqual(review["inputs"][0]["link"], 1)

    def test_workflow_to_litegraph_includes_run_state_status(self):
        run_state = {
            "status": "waiting",
            "current_node": "review",
            "node_results": {
                "start": {"status": "completed"},
            },
        }

        graph = workflow_to_litegraph(_approval_workflow(), run_state=run_state)
        nodes = {node["properties"]["workflow_node_id"]: node for node in graph["nodes"]}

        self.assertEqual(nodes["start"]["properties"]["run_status"], "completed")
        self.assertEqual(nodes["review"]["properties"]["run_status"], "waiting")
        self.assertEqual(nodes["end"]["properties"]["run_status"], "not_started")

    def test_workflow_to_litegraph_attaches_read_only_run_overlay(self):
        run_state = _run_state_with_overlay_evidence()

        graph = workflow_to_litegraph(
            _authoring_workflow(),
            run_state=run_state,
            audit_events=[
                {
                    "type": "connector_completed",
                    "run_id": "run_overlay",
                    "node_id": "call_api",
                    "timestamp": "2026-07-06T00:00:03Z",
                }
            ],
        )
        nodes = {node["properties"]["workflow_node_id"]: node for node in graph["nodes"]}
        overlay = graph["extra"]["run_overlay"]

        self.assertEqual(overlay["run_id"], "run_overlay")
        self.assertEqual(overlay["status"], "completed")
        self.assertEqual(overlay["current_node"], "end")
        self.assertEqual(
            overlay["trigger"],
            {
                "trigger_id": "trigger_123",
                "source": "local-webhook",
                "idempotency_key": "event-001",
                "input_keys": ["customer_id"],
            },
        )
        self.assertNotIn("input", overlay["trigger"])
        self.assertEqual(nodes["call_api"]["properties"]["run_status"], "completed")
        self.assertEqual(
            nodes["call_api"]["properties"]["run_overlay"],
            {
                "node_id": "call_api",
                "status": "completed",
                "current": False,
                "event_count": 8,
                "latest_event_type": "node_completed",
                "result_status": "completed",
                "execution": "",
                "attempts": 2,
                "max_attempts": 1,
                "backoff_ms": 0,
                "retry_count": 1,
                "recovered": True,
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "completed",
                "error": "HTTP 503",
                "audit_event_count": 1,
            },
        )
        self.assertNotIn("output", nodes["call_api"]["properties"]["run_overlay"])
        self.assertNotIn("customer_123", str(nodes["call_api"]["properties"]["run_overlay"]))
        node_view = nodes["call_api"]["properties"]["run_overlay"]
        summary_view = overlay["nodes"]["call_api"]
        self.assertEqual(node_view, summary_view)
        node_view["status"] = "node edit"
        summary_view["error"] = "summary edit"
        self.assertEqual(summary_view["status"], "completed")
        self.assertEqual(node_view["error"], "HTTP 503")
        self.assertEqual(run_state["node_results"]["call_api"]["last_error"], "HTTP 503")

    def test_compact_and_full_overlays_keep_identical_lifecycle_and_provider_evidence(self):
        ids = ["current", "retry", "recovered", "unvisited", "7"]
        state = {"current_node": "current", "status": "waiting", "node_results": {
            "current": {"status": ["historical"], "execution": "descriptive"},
            "retry": {"last_error": "recoverable", "attempts": "invalid"},
            "7": {"status": "completed"},
        }, "events": [
            {"type": "node_retrying", "node_id": "retry", "attempt": 4, "backoff_ms": 50},
            {"type": "node_retrying", "node_id": "retry", "backoff_ms": "invalid"},
            {"type": "node_recovered", "node_id": "recovered", "execution": "enforced"},
            {"type": "node_completed", "node_id": 7, "execution": "z" * 300},
        ]}
        audit = [{"node_id": "retry"}, {"node_id": "retry"}]
        full = run_overlay_for_nodes(ids, state, audit)
        compact = run_overlay_for_nodes(ids, state, audit, compact=True)
        self.assertEqual(compact, {node: {key: value for key, value in values.items() if key != "node_id"
                                  and (value != "not_started" if key == "status" else bool(value))}
                                  for node, values in full.items()})
        self.assertEqual(compact["current"], {"current": True, "status": "", "result_status": "['historical']",
                                               "execution": "descriptive"})
        self.assertEqual(compact["retry"], {"event_count": 2, "latest_event_type": "node_retrying",
                                            "retry_count": 2, "audit_event_count": 2, "error": "recoverable"})
        self.assertEqual(compact["7"]["execution"], "z" * 256)
        self.assertEqual(compact["recovered"]["recovered"], True)
        self.assertEqual(compact["unvisited"], {})

    def test_run_overlay_for_nodes_marks_waiting_current_node(self):
        run_state = {
            "run_id": "run_waiting",
            "status": "waiting",
            "current_node": "review",
            "node_results": {"start": {"status": "completed", "timestamp": "2026-07-06T00:00:00Z"}},
            "events": [
                {"type": "node_started", "node_id": "start", "timestamp": "2026-07-06T00:00:00Z"},
                {"type": "node_completed", "node_id": "start", "timestamp": "2026-07-06T00:00:01Z"},
                {"type": "human_gate_waiting", "node_id": "review", "timestamp": "2026-07-06T00:00:02Z"},
            ],
        }

        overlay = run_overlay_for_nodes(["start", "review", "end"], run_state)

        self.assertEqual(overlay["start"]["status"], "completed")
        self.assertEqual(overlay["start"]["latest_event_type"], "node_completed")
        self.assertEqual(overlay["review"]["status"], "waiting")
        self.assertEqual(overlay["review"]["current"], True)
        self.assertEqual(overlay["review"]["latest_event_type"], "human_gate_waiting")
        self.assertEqual(overlay["end"]["status"], "not_started")

    def test_run_overlay_for_nodes_marks_only_current_node_interrupted(self):
        run_state = {
            "run_id": "run_interrupted",
            "status": "interrupted",
            "current_node": "call_api",
            "node_results": {"start": {"status": "completed"}},
            "events": [
                {"type": "node_completed", "node_id": "start"},
                {
                    "type": "connector_started",
                    "node_id": "call_api",
                    "connector_id": "http",
                    "connector_status": "running",
                },
                {"type": "run_interrupted", "node_id": "call_api"},
            ],
        }

        overlay = run_overlay_for_nodes(["start", "call_api", "end"], run_state)

        self.assertEqual(overlay["start"]["status"], "completed")
        self.assertEqual(overlay["call_api"]["status"], "interrupted")
        self.assertTrue(overlay["call_api"]["current"])
        self.assertEqual(
            overlay["call_api"]["latest_event_type"], "run_interrupted"
        )
        self.assertEqual(overlay["end"]["status"], "not_started")

    def test_workflow_to_litegraph_derives_transition_edges_when_edges_are_absent(self):
        workflow = _approval_workflow()
        workflow["edges"] = []

        graph = workflow_to_litegraph(workflow)

        self.assertEqual(
            graph["links"],
            [
                [1, 1, 0, 2, 0, "flow"],
                [2, 2, 0, 4, 0, "flow"],
                [3, 2, 1, 3, 0, "flow"],
            ],
        )

    def test_workflow_to_litegraph_preserves_fallback_transition_slot(self):
        workflow = _authoring_workflow()
        workflow["nodes"][2]["on_fallback"] = "end"
        workflow["edges"].append(
            {"id": "edge_api_fallback", "from": "call_api", "to": "end", "label": "fallback"}
        )

        graph = workflow_to_litegraph(workflow)
        api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")

        self.assertEqual([output["name"] for output in api["outputs"]], ["success", "failure", "fallback"])
        self.assertEqual(graph["links"][5], [6, 3, 2, 5, 1, "flow"])

    def test_workflow_to_litegraph_compacts_fallback_slot_without_failure_transition(self):
        workflow = _authoring_workflow()
        workflow["nodes"][2].pop("on_failure")
        workflow["nodes"][2]["on_fallback"] = "end"
        workflow["edges"] = [
            edge
            for edge in workflow["edges"]
            if edge.get("id") != "edge_api_failure"
        ]
        workflow["edges"].append(
            {"id": "edge_api_fallback", "from": "call_api", "to": "end", "label": "fallback"}
        )

        graph = workflow_to_litegraph(workflow)
        api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")

        self.assertEqual([output["name"] for output in api["outputs"]], ["success", "fallback"])
        self.assertEqual(graph["links"][-1], [5, 3, 1, 5, 1, "flow"])

    def test_unlabeled_failure_and_fallback_edges_round_trip_without_changing_dsl(self):
        for branch in ("failure", "fallback"):
            for label in (None, "next", "legacy_hint"):
                with self.subTest(branch=branch, label=label):
                    workflow = _authoring_workflow()
                    if branch == "fallback":
                        workflow["nodes"][2]["on_fallback"] = "review"
                        edge = {"id": "edge_api_fallback", "from": "call_api", "to": "review"}
                        workflow["edges"].append(edge)
                    else:
                        edge = workflow["edges"][-1]
                        edge.pop("label")
                    if label is not None:
                        edge["label"] = label
                    self.assertEqual(validate_workflow(workflow), [])
                    original = copy.deepcopy(workflow)
                    graph = workflow_to_litegraph(workflow)
                    self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), original)
                    self.assertEqual(workflow, original)
                    graph["links"][-1][2] = 0
                    with self.assertRaisesRegex(ValueError, "graph topology does not match"):
                        apply_litegraph_edits_to_workflow(workflow, graph)

    def test_shared_transition_target_prefers_fallback_unless_branch_label_is_explicit(self):
        for label, expected in ((None, "fallback"), ("next", "fallback"), ("failure", "failure")):
            with self.subTest(label=label):
                workflow = _authoring_workflow()
                workflow["nodes"][2]["on_fallback"] = "failure"
                edge = workflow["edges"][-1]
                edge.pop("label")
                if label is not None:
                    edge["label"] = label
                self.assertEqual(validate_workflow(workflow), [])
                graph = workflow_to_litegraph(workflow)
                api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")
                self.assertEqual(api["outputs"][graph["links"][-1][2]]["name"], expected)
                self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)
                graph["links"][-1][2] = 0
                with self.assertRaisesRegex(ValueError, "graph topology does not match"):
                    apply_litegraph_edits_to_workflow(workflow, graph)

    def test_expression_dsl_next_label_disambiguates_shared_targets(self):
        workflow = _authoring_workflow()
        workflow["schema_version"] = "0.3.0"
        step = workflow["nodes"][2]
        step["on_failure"] = step["on_success"]
        edge = next(edge for edge in workflow["edges"] if edge["from"] == step["id"])
        edge.update(to=step["on_success"], label="next")
        graph = workflow_to_litegraph(workflow)
        canvas = next(n for n in graph["nodes"] if n["properties"]["workflow_node_id"] == step["id"])
        link = next(link for link in graph["links"] if link[1] == canvas["id"])
        self.assertEqual(canvas["outputs"][link[2]]["name"], "success")
        self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_write_back_rejects_conflicting_node_types_but_accepts_omitted_legacy_metadata(self):
        workflow = _authoring_workflow()
        for change in ("graph_type", "property_type", "both"):
            with self.subTest(change=change):
                graph = workflow_to_litegraph(workflow)
                node = graph["nodes"][2]
                if change in ("graph_type", "both"):
                    node["type"] = "skill2workflow/step"
                if change in ("property_type", "both"):
                    node["properties"]["node_type"] = "step"
                with self.assertRaisesRegex(ValueError, "node type.*workflow DSL"):
                    apply_litegraph_edits_to_workflow(workflow, graph)
        for omission in ("graph_type", "property_type", "both"):
            with self.subTest(omission=omission):
                graph = workflow_to_litegraph(workflow)
                node = graph["nodes"][2]
                if omission in ("graph_type", "both"):
                    node.pop("type")
                if omission in ("property_type", "both"):
                    node["properties"].pop("node_type")
                self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_write_back_keeps_source_connector_when_legacy_graph_omits_it(self):
        workflow = _authoring_workflow()
        for omission in ("missing", "null"):
            with self.subTest(omission=omission):
                graph = workflow_to_litegraph(workflow)
                props = graph["nodes"][2]["properties"]
                if omission == "missing":
                    props.pop("connector")
                else:
                    props["connector"] = None
                self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_write_back_preserves_source_http_request_when_graph_omits_it_or_its_url(self):
        workflow = _authoring_workflow()
        for omission in ("missing", "null", "url"):
            with self.subTest(omission=omission):
                graph = workflow_to_litegraph(workflow)
                connector = graph["nodes"][2]["properties"]["connector"]
                if omission == "missing":
                    connector.pop("request")
                elif omission == "null":
                    connector["request"] = None
                else:
                    connector["request"].pop("url")
                self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_apply_litegraph_edits_to_workflow_updates_parameters_only(self):
        workflow = _approval_workflow()
        graph = workflow_to_litegraph(workflow)
        review = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "review")
        review["title"] = "Executive Review"
        review["properties"]["description"] = "Executive approval gate."

        updated = apply_litegraph_edits_to_workflow(workflow, graph)
        updated_review = next(node for node in updated["nodes"] if node["id"] == "review")
        original_review = next(node for node in workflow["nodes"] if node["id"] == "review")

        self.assertEqual(updated_review["title"], "Executive Review")
        self.assertEqual(updated_review["description"], "Executive approval gate.")
        self.assertEqual(updated_review["on_success"], "end")
        self.assertEqual(updated_review["on_failure"], "failure")
        self.assertEqual(updated_review["metadata"], {"source": {"file": "SKILL.md", "line": 12}})
        self.assertEqual(original_review["title"], "Review")

    def test_apply_litegraph_edits_to_workflow_updates_safe_authoring_fields(self):
        workflow = _authoring_workflow()
        graph = workflow_to_litegraph(workflow)
        review = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "review")
        api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")

        review["properties"]["action"]["prompt"] = "Escalate to finance reviewer."
        review["properties"]["retry"]["max_attempts"] = 2
        review["properties"]["retry"]["backoff_ms"] = 250
        api["properties"]["action"]["instruction"] = "Send the normalized approval payload."
        api["properties"]["connector"]["request"]["method"] = "PUT"
        api["properties"]["connector"]["request"]["url"] = "https://example.test/approval"
        api["properties"]["connector"]["request"]["headers"] = {"X-Workflow": "approval"}
        api["properties"]["connector"]["request"]["body"] = {"approved": True}
        api["properties"]["connector"]["request"]["timeout_ms"] = 1000
        api["properties"]["connector"]["request"]["response_mode"] = "metadata"
        api["properties"]["connector"]["request"]["allowed_origins"] = [
            "https://example.test/"
        ]
        api["properties"]["timeout_ms"] = 1500

        updated = apply_litegraph_edits_to_workflow(workflow, graph)
        updated_review = next(node for node in updated["nodes"] if node["id"] == "review")
        updated_api = next(node for node in updated["nodes"] if node["id"] == "call_api")

        self.assertEqual(updated_review["action"]["prompt"], "Escalate to finance reviewer.")
        self.assertEqual(updated_review["retry"]["max_attempts"], 2)
        self.assertEqual(updated_review["retry"]["backoff_ms"], 250)
        self.assertEqual(updated_api["action"]["instruction"], "Send the normalized approval payload.")
        self.assertEqual(updated_api["timeout_ms"], 1500)
        self.assertEqual(
            updated_api["connector"],
            {
                "id": "http",
                "kind": "http",
                "request": {
                    "method": "PUT",
                    "url": "https://example.test/approval",
                    "headers": {"X-Workflow": "approval"},
                    "body": {"approved": True},
                    "timeout_ms": 1000,
                    "response_mode": "metadata",
                    "allowed_origins": ["https://example.test/"],
                },
            },
        )
        self.assertEqual(workflow["nodes"][1]["action"]["prompt"], "Review request.")

    def test_apply_litegraph_edits_to_workflow_rejects_connector_identity_changes(self):
        workflow = _authoring_workflow()
        graph = workflow_to_litegraph(workflow)
        api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")
        api["properties"]["connector"]["id"] = "lark"

        with self.assertRaisesRegex(ValueError, "connector identity cannot be changed"):
            apply_litegraph_edits_to_workflow(workflow, graph)

    def test_apply_litegraph_edits_to_workflow_can_remove_node_timeout(self):
        workflow = _authoring_workflow()
        workflow["nodes"][2]["timeout_ms"] = 1500
        graph = workflow_to_litegraph(workflow)
        api = next(node for node in graph["nodes"] if node["properties"]["workflow_node_id"] == "call_api")
        api["properties"]["timeout_ms"] = None

        updated = apply_litegraph_edits_to_workflow(workflow, graph)

        updated_api = next(node for node in updated["nodes"] if node["id"] == "call_api")
        self.assertNotIn("timeout_ms", updated_api)

    def test_apply_litegraph_edits_to_workflow_accepts_object_links(self):
        workflow = _approval_workflow()
        graph = workflow_to_litegraph(workflow)
        graph["links"] = [
            {
                "id": link[0],
                "origin_id": link[1],
                "origin_slot": link[2],
                "target_id": link[3],
                "target_slot": link[4],
                "type": link[5],
            }
            for link in graph["links"]
        ]

        updated = apply_litegraph_edits_to_workflow(workflow, graph)

        self.assertEqual(updated["nodes"], workflow["nodes"])

    def test_reviewed_export_preserves_decision_loop_and_fanout_ports(self):
        import json
        from pathlib import Path
        from skill2workflow.editor_exports import verify_editor_exports
        from tests.test_dag_runner import dag

        decision = json.loads((Path(__file__).resolve().parents[1] / "examples/workflows/risk-routing.workflow.json").read_bytes())
        for workflow, node_id, ports in [(decision, "node_002_route_risk", ["branch_0", "branch_1", "default"]),
                                         (dag(), "collect", ["success", "parallel_0", "parallel_1"]),
                                         (dag("for_each"), "collect", ["success", "body"])]:
            with self.subTest(node_id=node_id, ports=ports):
                graph = workflow_to_litegraph(workflow)
                visual = next(n for n in graph["nodes"] if n["properties"]["workflow_node_id"] == node_id)
                self.assertEqual([p["name"] for p in visual["outputs"]], ports)
                self.assertTrue(all(p["links"] for p in visual["outputs"]))
                verify_editor_exports(workflow, graph, workflow)

    def test_apply_litegraph_edits_to_workflow_rejects_topology_changes(self):
        workflow = _approval_workflow()
        graph = workflow_to_litegraph(workflow)
        graph["links"] = graph["links"][:-1]

        with self.assertRaisesRegex(ValueError, "graph topology does not match workflow DSL"):
            apply_litegraph_edits_to_workflow(workflow, graph)

    def test_apply_litegraph_edits_to_workflow_rejects_duplicate_node_mapping(self):
        workflow = _approval_workflow()
        graph = workflow_to_litegraph(workflow)
        graph["nodes"].append(dict(graph["nodes"][0]))

        with self.assertRaisesRegex(ValueError, "graph node set does not match workflow DSL"):
            apply_litegraph_edits_to_workflow(workflow, graph)


def _approval_workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_approval",
            "name": "approval",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "title": "Start",
                "description": "Workflow entry point.",
                "on_success": "review",
            },
            {
                "id": "review",
                "type": "human_gate",
                "title": "Review",
                "description": "Human review gate.",
                "on_success": "end",
                "on_failure": "failure",
                "metadata": {"source": {"file": "SKILL.md", "line": 12}},
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_review", "from": "start", "to": "review", "label": "next"},
            {"id": "edge_review_end", "from": "review", "to": "end", "label": "next"},
            {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "failure"},
        ],
    }


def _authoring_workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_authoring",
            "name": "authoring",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "title": "Start",
                "description": "Workflow entry point.",
                "on_success": "review",
            },
            {
                "id": "review",
                "type": "human_gate",
                "title": "Review",
                "description": "Human review gate.",
                "action": {"kind": "human_approval", "prompt": "Review request."},
                "retry": {"max_attempts": 0},
                "connector": {"id": "manual", "kind": "manual"},
                "on_success": "call_api",
                "on_failure": "failure",
                "metadata": {"source": {"file": "SKILL.md", "line": 12}},
            },
            {
                "id": "call_api",
                "type": "tool_call",
                "title": "Call API",
                "description": "Notify API.",
                "action": {"kind": "tool_call", "instruction": "Send approval payload."},
                "retry": {"max_attempts": 0},
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": "https://example.test/old",
                        "headers": {"Content-Type": "application/json"},
                        "body": {"approved": False},
                        "timeout_ms": 2000,
                    },
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_review", "from": "start", "to": "review", "label": "next"},
            {"id": "edge_review_api", "from": "review", "to": "call_api", "label": "next"},
            {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "failure"},
            {"id": "edge_api_end", "from": "call_api", "to": "end", "label": "next"},
            {"id": "edge_api_failure", "from": "call_api", "to": "failure", "label": "failure"},
        ],
    }


def _run_state_with_overlay_evidence():
    return {
        "run_id": "run_overlay",
        "status": "completed",
        "current_node": "end",
        "context": {
            "trigger": {
                "trigger_id": "trigger_123",
                "source": "local-webhook",
                "idempotency_key": "event-001",
                "input_keys": ["customer_id"],
            },
            "input": {"customer_id": "customer_123"},
        },
        "node_results": {
            "start": {"status": "completed", "title": "Start", "timestamp": "2026-07-06T00:00:00Z"},
            "review": {"status": "approved", "approved": True, "timestamp": "2026-07-06T00:00:01Z"},
            "call_api": {
                "status": "completed",
                "title": "Call API",
                "connector": {"id": "http", "kind": "http"},
                "output": {"secret_like_payload": "do-not-copy"},
                "attempts": 2,
                "max_attempts": 1,
                "last_error": "HTTP 503",
                "timestamp": "2026-07-06T00:00:03Z",
            },
            "end": {"status": "completed", "title": "End", "timestamp": "2026-07-06T00:00:04Z"},
        },
        "events": [
            {"type": "node_started", "node_id": "call_api", "timestamp": "2026-07-06T00:00:01Z"},
            {
                "type": "connector_started",
                "node_id": "call_api",
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "running",
                "attempt": 1,
                "max_attempts": 1,
                "timestamp": "2026-07-06T00:00:01Z",
            },
            {
                "type": "connector_failed",
                "node_id": "call_api",
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "failed",
                "attempt": 1,
                "max_attempts": 1,
                "error": "HTTP 503",
                "timestamp": "2026-07-06T00:00:02Z",
            },
            {
                "type": "node_retrying",
                "node_id": "call_api",
                "attempt": 1,
                "next_attempt": 2,
                "max_attempts": 1,
                "error": "HTTP 503",
                "timestamp": "2026-07-06T00:00:02Z",
            },
            {
                "type": "connector_started",
                "node_id": "call_api",
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "running",
                "attempt": 2,
                "max_attempts": 1,
                "timestamp": "2026-07-06T00:00:03Z",
            },
            {
                "type": "connector_completed",
                "node_id": "call_api",
                "connector_id": "http",
                "connector_kind": "http",
                "connector_status": "completed",
                "attempt": 2,
                "max_attempts": 1,
                "timestamp": "2026-07-06T00:00:03Z",
            },
            {
                "type": "node_recovered",
                "node_id": "call_api",
                "attempt": 2,
                "max_attempts": 1,
                "error": "HTTP 503",
                "timestamp": "2026-07-06T00:00:03Z",
            },
            {"type": "node_completed", "node_id": "call_api", "timestamp": "2026-07-06T00:00:04Z"},
        ],
    }
