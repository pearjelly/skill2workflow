"""Review a large local DSL in bounded, pinned, value-free pages."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.artifact_io import workflow_content_checksum
from tests.test_explain import _workflow
from tests.test_skill_preflight import invoke


class ExplanationPageTests(TestCase):
    def test_wire_model_rejects_unbounded_facts_and_private_source_fields(self):
        from pydantic import ValidationError
        from skill2workflow.domain.explanation_page import WorkflowExplanationPage
        from skill2workflow.explanation_page import build_explanation_page

        page = build_explanation_page(_workflow(), 1)
        self.assertEqual(WorkflowExplanationPage.model_validate(page).model_dump(), page)
        for update in (
            {"index": 10_000},
            {"source": {"origin": "generated_review", "line": 1}},
            {"source": {"origin": "recorded", "line": 1, "text": "private"}},
            {"repair_pointer": "/nodes/0/private-input"},
            {"retry": {"max_attempts": 2, "backoff_ms": 60001}},
        ):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                WorkflowExplanationPage.model_validate({**page, "nodes": [{**page["nodes"][0], **update}]})

    def test_long_skill_pages_cover_every_node_and_locate_dispatch_outside_the_canvas(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill, saved = root / "private.md", root / "saved.json"
            skill.write_text("## Steps\n" + "1. Record private item\n" * 999 +
                             "1. Run private command\n", encoding="utf-8")
            self.assertEqual(invoke("compile", skill, "--legacy-inference", "-o", saved)[0], 0)
            doc = json.loads(saved.read_text())
            digest = workflow_content_checksum(doc)
            for options in (["--draft-review"], ["--format", "text", "--execution-notes"]):
                code, out, err = invoke("explain", saved, *options)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("--node-page 1", err)
            with patch("socket.getaddrinfo", side_effect=AssertionError("network access")), \
                    patch("skill2workflow.explain.build_workflow_explanation", side_effect=AssertionError("full report")):
                code, raw, err = invoke("explain", saved, "--node-page", "1")
                self.assertEqual((code, err), (0, ""))
                first = json.loads(raw)
                self.assertEqual((first["page_count"], first["node_count"], first["edge_count"],
                                  first["next_page"], first["entry_index"]), (51, 1003, 2001, 2, 0))
                self.assertEqual([n["index"] for n in first["nodes"]], list(range(20)))
                self.assertEqual(first["workflow_checksum"], digest)
                self.assertEqual(first["review_index"]["http_target_issues"],
                                 {"count": 1, "first_index": 1000, "next_index": 1000})
                args = ["--node-page", "51", "--expected-workflow-checksum", digest]
                code, raw, err = invoke("explain", "--skill", skill, "--legacy-inference", *args)
                self.assertEqual((code, err), (0, ""))
                last = json.loads(raw)
                self.assertIsNone(last["next_page"])
                self.assertIsNone(last["review_index"]["http_target_issues"]["next_index"])
                self.assertEqual([n["index"] for n in last["nodes"]], [1000, 1001, 1002])
                call, fail, end = last["nodes"]
                self.assertEqual((call["behavior"], fail["behavior"], end["behavior"]),
                                 ("http_action", "fail", "complete"))
                self.assertEqual(call["transitions"], {"success": 1002, "failure": 1001, "fallback": None})
                self.assertEqual((call["source"], call["http_target_issue"]),
                                 ({"line": 1001, "origin": "inferred"}, "missing_request"))
                code, text, err = invoke("explain", saved, *args, "--format", "text")
                self.assertEqual((code, err), (0, ""))
                self.assertIn("HTTP request is missing", text)
                self.assertIn("/nodes/1000/connector/request", text)
                self.assertIn("recorded Skill line 1001", text)
                self.assertIn("success=/nodes/1002", text)
                self.assertNotIn("private", text + raw)
                first_text = invoke("explain", saved, "--node-page", "1", "--format", "text")[1]
                self.assertIn("HTTP targets to repair in workflow: 1; first: /nodes/1000 (page 51)", first_text)
                self.assertIn("--node-page 2 --expected-workflow-checksum " + digest, first_text)
            self.assertEqual(set(root.iterdir()), {skill, saved})

    def test_modified_hidden_fields_reject_a_pin_and_invalid_later_nodes_reject_the_first_page(self):
        with TemporaryDirectory() as tmp:
            skill = Path(tmp) / "SKILL.md"
            skill.write_text("## Steps\n" + "1. Record item\n" * 25)
            path = Path(tmp) / "w.json"
            self.assertEqual(invoke("compile", skill, "-o", path)[0], 0)
            doc = json.loads(path.read_text())
            pin = workflow_content_checksum(doc)
            # Pretty printing and key order are not changes to the Workflow DSL.
            path.write_text(json.dumps(doc, sort_keys=True))
            args = ["explain", path, "--node-page", "1", "--expected-workflow-checksum", pin]
            self.assertEqual(invoke(*args)[0], 0)
            doc["nodes"][-1]["title"] = "private-canary"
            path.write_text(json.dumps(doc))
            code, out, err = invoke(*args)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("checksum", err)
            doc["nodes"][-1]["on_success"] = "private-canary"
            path.write_text(json.dumps(doc))
            code, out, err = invoke(*args[:-2])
            self.assertEqual((code, out), (1, ""))
            self.assertIn("validate", err)
            self.assertNotIn("private-canary", err)

    def test_indexed_rows_cover_retry_inheritance_without_disclosing_values(self):
        doc = _workflow()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-canary.json"
            node = doc["nodes"][2]
            node["retry"] = {"backoff_ms": 20}
            doc["policies"] = {"default_retry": {"max_attempts": 3}}
            for kind, issue, behavior in (("http", None, "http_action"),
                                          ("private-canary", None, "registered_connector")):
                with self.subTest(kind=kind):
                    node["connector"]["id"] = kind
                    path.write_text(json.dumps(doc))
                    code, raw, err = invoke("explain", path, "--node-page", "1")
                    self.assertEqual((code, err), (0, ""))
                    page = json.loads(raw)
                    self.assertEqual(page["schema_version"], "skill2workflow-workflow-explanation-page-0.1.0")
                    self.assertEqual(page["nodes"][1]["behavior"], "wait_for_approval")
                    self.assertEqual(page["review_index"]["approval_waits"],
                                     {"count": 1, "first_index": 1, "next_index": None})
                    self.assertEqual(page["review_index"]["retrying_tool_calls"],
                                     {"count": 1, "first_index": 2, "next_index": None})
                    row = page["nodes"][2]
                    self.assertEqual((row["http_target_issue"], row["behavior"], row["retry"]),
                                     (issue, behavior, {"max_attempts": 3, "backoff_ms": 20}))
                    for value in ("private", "call_api", "customer_id", "workflow_explain"):
                        self.assertNotIn(value, raw)
                    self.assertLessEqual(len(raw.encode()), 65536)

    def test_argument_and_page_bounds_fail_closed(self):
        for options in (["--expected-workflow-checksum", "a" * 64], ["--node-page", "0"],
                        ["--node-page", "１"], ["--node-page", "1", "--expected-workflow-checksum", "private-canary"]):
            code, out, err = invoke("explain", "missing.json", *options)
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn("private-canary", err)
            self.assertNotIn("No such file", err)
        code, out, err = invoke("explain", "--example", "approval-flow", "--node-page", "2")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("1 page", err)

    def test_page_navigation_finds_all_problem_pages_including_noncontiguous_ones(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            marks = [2, 3, 21, 40, 87]
            path.write_text("## Steps\n" + "".join(
                "1. Run command\n" if i in marks else "1. Record item\n" for i in range(1, 89)))
            found, pin, page_number = [], None, 1
            while page_number is not None:
                args = ["--expected-workflow-checksum", pin] if pin else []
                code, raw, err = invoke("explain", "--skill", path, "--legacy-inference", "--node-page", str(page_number), *args)
                self.assertEqual((code, err), (0, ""))
                page = json.loads(raw)
                pin = page["workflow_checksum"]
                found += [r["index"] for r in page["nodes"] if r["http_target_issue"]]
                nav = page["review_index"]["http_target_issues"]
                self.assertEqual((nav["count"], nav["first_index"]), (len(marks), marks[0]))
                page_number = nav["next_index"] // page["page_size"] + 1 if nav["next_index"] is not None else None
            self.assertEqual(found, marks)

    def test_resource_bounds_apply_before_expensive_work_or_partial_output(self):
        from skill2workflow import explanation_page as pages
        doc = _workflow()
        for key, limit in (("nodes", pages.MAX_PAGE_GRAPH_NODES), ("edges", pages.MAX_PAGE_GRAPH_EDGES)):
            with patch.object(pages, "validate_workflow_structured", side_effect=AssertionError("unbounded validation")):
                with self.assertRaisesRegex(ValueError, f"{limit} {key}"):
                    pages.build_explanation_page({key: [None] * (limit + 1)}, 1)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.json"
            path.write_text(json.dumps(doc))
            for fmt in ("text", "json"):
                rendered = invoke("explain", path, "--node-page", 1, "--format", fmt)[1]
                exact = len(rendered.encode())
                with patch.object(pages, "MAX_WORKFLOW_EXPLANATION_BYTES", exact):
                    self.assertEqual(invoke("explain", path, "--node-page", 1, "--format", fmt), (0, rendered, ""))
                with patch.object(pages, "MAX_WORKFLOW_EXPLANATION_BYTES", exact - 1):
                    code, out, err = invoke("explain", path, "--node-page", 1, "--format", fmt)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("exceeds", err)
            with patch.object(pages, "MAX_PAGE_GRAPH_NODES", 1), \
                    patch("skill2workflow.compiler.compile_ir_to_workflow", side_effect=AssertionError("unbounded compile")):
                self.assertEqual(invoke("explain", "--example", "approval-flow", "--node-page", 1)[:2], (1, ""))
            with patch("skill2workflow.cli.MAX_CLI_JSON_DOCUMENT_BYTES", 200):
                code, out, err = invoke("explain", "--example", "approval-flow", "--node-page", 1)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("expands beyond", err)

    def test_boundaries_and_provenance_do_not_imply_readiness(self):
        doc = _workflow()
        node = doc["nodes"][2]
        doc["nodes"][1]["connector"] = {"id": "http", "kind": "http", "request": {}}
        node["on_fallback"] = node["on_failure"]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.json"
            for url, status in (("", "missing_url"), ("private-url", "invalid_url")):
                node["connector"]["request"]["url"] = url
                path.write_text(json.dumps(doc))
                with patch("skill2workflow.connectors._apply_http_credentials") as creds, \
                        patch("skill2workflow.connectors._open_http_request") as transport:
                    code, raw, err = invoke("explain", path, "--node-page", 1)
                creds.assert_not_called()
                transport.assert_not_called()
                self.assertEqual((code, err), (0, ""))
                page = json.loads(raw)
                gate, tool = page["nodes"][1:3]
                self.assertTrue(gate["connector_metadata_only"])
                self.assertIsNone(gate["http_target_issue"])
                self.assertEqual(tool["http_target_issue"], status)
                self.assertEqual(tool["repair_pointer"], "/nodes/2/connector/request/url")
                self.assertEqual(tool["transitions"]["fallback"], 3)
                self.assertEqual(page["review_index"]["http_target_issues"]["count"], 1)
        code, raw, err = invoke("explain", "--example", "http-action-flow", "--node-page", 1)
        self.assertEqual((code, err), (0, ""))
        row = next(r for r in json.loads(raw)["nodes"] if r["behavior"] == "http_assertion")
        self.assertEqual(row["source"], {"line": 22, "origin": "explicit"})

    def test_maximum_graph_has_no_off_by_one_at_the_last_full_page(self):
        from skill2workflow.explanation_page import MAX_PAGE_GRAPH_NODES, build_explanation_page
        size = MAX_PAGE_GRAPH_NODES
        nodes = [{"id": str(i), "title": str(i), "type": "step", "on_success": str(i + 1)} for i in range(size - 1)]
        nodes.append({"id": str(size - 1), "title": "End", "type": "end"})
        edges = [{"id": f"e{i}", "from": str(i), "to": str(i + 1)} for i in range(size - 1)]
        # Array order is neither entry order nor execution order.
        nodes[0], nodes[-1] = nodes[-1], nodes[0]
        doc = {"schema_version": "0.1.0", "workflow": _workflow()["workflow"],
               "entry": "0", "nodes": nodes, "edges": edges}
        last = build_explanation_page(doc, 500)
        self.assertEqual((last["page_count"], last["next_page"], last["entry_index"]), (500, None, 9999))
        self.assertEqual(len(last["nodes"]), last["page_size"])
        self.assertEqual(last["nodes"][-1]["transitions"]["success"], 1)
        self.assertEqual(last["nodes"][-2]["transitions"]["success"], 0)

    def test_only_fresh_narrative_source_identifies_the_synthetic_review_step(self):
        with TemporaryDirectory() as tmp:
            skill, saved = Path(tmp) / "SKILL.md", Path(tmp) / "w.json"
            skill.write_text("# Instructions\nA private narrative, without a checklist.\n")
            self.assertEqual(invoke("compile", skill, "-o", saved)[0], 0)
            fresh = json.loads(invoke("explain", "--skill", skill, "--node-page", 1)[1])
            self.assertEqual(fresh["nodes"][1]["source"], {"line": None, "origin": "generated_review"})
            self.assertIsNone(json.loads(invoke("explain", saved, "--node-page", 1)[1])["nodes"][1]["source"])
            text = invoke("explain", "--skill", skill, "--node-page", 1, "--format", "text")[1]
            self.assertIn("generated review step; no supported ordered steps", text)
            self.assertNotIn("private narrative", text)
