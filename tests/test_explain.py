import copy
import json
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.explain import (
    MAX_WORKFLOW_EXPLANATION_BYTES,
    WORKFLOW_EXPLANATION_SCHEMA_VERSION,
    build_workflow_explanation,
    render_workflow_explanation_text,
)


class WorkflowExplanationTests(TestCase):
    def test_preflight_and_plan_distinguish_declared_metadata_from_dispatched_tools(self):
        from skill2workflow.preflight import build_workflow_preflight
        workflow = _workflow()
        workflow["nodes"][1]["connector"] = {"id": "manual", "credentials": [{"name": "private-handle"}]}
        original = copy.deepcopy(workflow)
        for builder in (build_workflow_explanation, build_workflow_preflight):
            with self.subTest(builder=builder.__name__):
                report = builder(workflow)
                self.assertEqual(report["summary"]["connector_node_count"], 2)
                self.assertEqual(report["summary"]["side_effecting_node_count"], 1)
                self.assertEqual(report["nodes"][1]["connector"]["credential_handle_count"], 1)
                self.assertNotIn("private-handle", json.dumps(report))
        self.assertEqual(workflow, original)

    def test_text_preserves_existing_plain_output_exactly(self):
        explanation = build_workflow_explanation(_workflow())
        self.assertEqual(render_workflow_explanation_text(explanation),
            "Workflow workflow_explain@0.1.0 (draft)\n"
            "entry: start\n"
            "nodes: 5; edges: 5; human gates: 1; external side effects: 1\n"
            "inputs: 2 properties (1 required)\n"
            "nodes:\n"
            "- start [start]; success=review\n"
            "- review [human_gate]; success=call_api, failure=failure\n"
            "- call_api [tool_call] connector=http; success=end, failure=failure\n"
            "- failure [failure]; terminal\n"
            "- end [end]; terminal\n")

    def test_text_escapes_every_displayed_identifier_without_mutating_report(self):
        report = build_workflow_explanation(_workflow())
        value = '中文-é-\x1b[2J\r\n\t\x00\x07\x08\x7f\u0085\u009b\u061c\u200b\u2028\u2029\u202e\u2066\ufeff\ud800'
        locations = [
            (report['workflow'], 'id'), (report['workflow'], 'version'),
            (report['workflow'], 'status'), (report, 'entry'),
            (report['nodes'][0], 'id'), (report['nodes'][0], 'type'),
            (report['nodes'][2]['connector'], 'id'),
            (report['nodes'][1]['transitions'], 'success'),
            (report['nodes'][1]['transitions'], 'failure'),
            (report['nodes'][1]['transitions'], 'fallback'),
        ]
        escaped = ''.join(json.dumps(char, ensure_ascii=True)[1:-1]
                          if unicodedata.category(char) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'} else char
                          for char in value)
        for container, key in locations:
            previous = container[key]
            container[key] = value
            with self.subTest(key=key):
                before = copy.deepcopy(report)
                rendered = render_workflow_explanation_text(report)
                self.assertIn(escaped, rendered)
                self.assertEqual(len(rendered.splitlines()), 10)
                self.assertFalse(any(unicodedata.category(char) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'}
                                     for char in rendered if char != '\n'))
                self.assertEqual(report, before)
            container[key] = previous

    def test_cli_text_escapes_valid_dsl_metadata_but_json_and_source_stay_literal(self):
        workflow = _workflow()
        workflow['workflow']['id'] = '流程\x1b[2J\u202e'
        workflow['workflow']['version'] = '版本\r\nFAKE'
        rename = {'start': '起点\nFAKE', 'end': '终点\u2028FAKE',
                  'failure': '失败\u009b2J'}
        workflow['entry'] = rename[workflow['entry']]
        for node in workflow['nodes']:
            node['id'] = rename.get(node['id'], node['id'])
            for field in ('on_success', 'on_failure', 'on_fallback'):
                if field in node:
                    node[field] = rename.get(node[field], node[field])
        for edge in workflow['edges']:
            for field in ('from', 'to'):
                edge[field] = rename.get(edge[field], edge[field])
        workflow['nodes'][2]['connector']['id'] = '连接器\x1b]0;FAKE\x07'
        expected = build_workflow_explanation(workflow)
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'workflow.json'
            source = json.dumps(workflow, ensure_ascii=False).encode('utf-8')
            path.write_bytes(source)
            rendered, raw, errors = StringIO(), StringIO(), StringIO()
            with redirect_stdout(rendered), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path), '--format', 'text']), 0)
            with redirect_stdout(raw), redirect_stderr(errors):
                self.assertEqual(main(['explain', str(path)]), 0)
            self.assertEqual(errors.getvalue(), '')
            self.assertEqual(json.loads(raw.getvalue()), expected)
            self.assertEqual(raw.getvalue(), json.dumps(expected, ensure_ascii=False, indent=2) + '\n')
            self.assertEqual(path.read_bytes(), source)
            self.assertEqual(len(rendered.getvalue().splitlines()), 10)
            self.assertIn('流程\\u001b[2J\\u202e', rendered.getvalue())
            self.assertIn('版本\\r\\nFAKE', rendered.getvalue())
            self.assertIn('entry: 起点\\nFAKE', rendered.getvalue())
            self.assertIn('success=终点\\u2028FAKE', rendered.getvalue())
            self.assertIn('connector=连接器\\u001b]0;FAKE\\u0007', rendered.getvalue())
            self.assertNotIn('do-not-copy', rendered.getvalue())

    def test_explanation_is_structural_and_does_not_copy_connector_values(self):
        workflow = _workflow()

        explanation = build_workflow_explanation(workflow)

        self.assertEqual(
            explanation["schema_version"], WORKFLOW_EXPLANATION_SCHEMA_VERSION
        )
        self.assertEqual(explanation["workflow"], {
            "id": "workflow_explain",
            "version": "0.1.0",
            "status": "draft",
        })
        self.assertEqual(explanation["entry"], "start")
        self.assertEqual(explanation["summary"]["node_count"], 5)
        self.assertEqual(explanation["summary"]["human_gate_count"], 1)
        self.assertEqual(explanation["summary"]["connector_node_count"], 1)
        self.assertEqual(explanation["summary"]["side_effecting_node_count"], 1)
        self.assertEqual(explanation["input_contract"]["required"], ["customer_id"])
        self.assertEqual(explanation["input_contract"]["properties"][0], {
            "name": "customer_id",
            "type": "string",
            "required": True,
            "nested": False,
        })
        connector = next(node for node in explanation["nodes"] if node["id"] == "call_api")
        self.assertEqual(connector["connector"], {
            "id": "http",
            "kind": "http",
            "method": "POST",
            "credential_handle_count": 1,
            "input_mapping_count": 1,
            "external_side_effect": True,
        })
        self.assertEqual(explanation["safety"], {
            "side_effect_free": True,
            "connector_calls": False,
            "credentials_resolved": False,
            "raw_values_included": False,
        })
        encoded = json.dumps(explanation, ensure_ascii=False, sort_keys=True)
        for secret in ("https://private.example/secret", "Bearer private-header", "private-body", "private-credential", "do-not-copy"):
            self.assertNotIn(secret, encoded)

    def test_explanation_is_deterministic_and_bounded(self):
        workflow = _workflow()
        first = build_workflow_explanation(workflow)
        second = build_workflow_explanation(json.loads(json.dumps(workflow)))
        self.assertEqual(first, second)
        encoded = json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertLessEqual(len(encoded), MAX_WORKFLOW_EXPLANATION_BYTES)

    def test_cli_explain_json_and_text_are_read_only(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "workflow.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            json_stdout = StringIO()
            with redirect_stdout(json_stdout):
                self.assertEqual(main(["explain", str(workflow_path)]), 0)
            payload = json.loads(json_stdout.getvalue())
            self.assertEqual(payload["schema_version"], WORKFLOW_EXPLANATION_SCHEMA_VERSION)

            text_stdout = StringIO()
            with redirect_stdout(text_stdout):
                self.assertEqual(main(["explain", str(workflow_path), "--format", "text"]), 0)
            self.assertIn("workflow_explain@0.1.0", text_stdout.getvalue())
            self.assertIn("external side effects: 1", text_stdout.getvalue())

    def test_cli_explain_rejects_invalid_workflow_without_traceback(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "invalid.json"
            workflow_path.write_text("{}", encoding="utf-8")
            stderr = StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(["explain", str(workflow_path)]), 1)
            self.assertIn("workflow.schema_version must be 0.1.0", stderr.getvalue())


def _workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_explain",
            "name": "private name should not be copied",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string"},
                "private_field": {"type": "string"},
            },
            "required": ["customer_id"],
            "additionalProperties": False,
        },
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "title": "Start",
                "on_success": "review",
            },
            {
                "id": "review",
                "type": "human_gate",
                "title": "Review",
                "on_success": "call_api",
                "on_failure": "failure",
                "retry": {"max_attempts": 0},
            },
            {
                "id": "call_api",
                "type": "tool_call",
                "title": "Call endpoint",
                "on_success": "end",
                "on_failure": "failure",
                "timeout_ms": 2500,
                "retry": {"max_attempts": 2, "backoff_ms": 100},
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "credentials": [{"handle": "private-credential"}],
                    "request": {
                        "method": "POST",
                        "url": "https://private.example/secret",
                        "headers": {"Authorization": "Bearer private-header"},
                        "body": {"value": "private-body"},
                        "input_mapping": [
                            {"from": "/input/customer_id", "to": "/body/customer_id"}
                        ],
                    },
                },
                "action": {"instruction": "do-not-copy"},
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "e1", "from": "start", "to": "review", "label": "next"},
            {"id": "e2", "from": "review", "to": "call_api", "label": "next"},
            {"id": "e3", "from": "review", "to": "failure", "label": "failure", "condition": {"expr": "secret"}},
            {"id": "e4", "from": "call_api", "to": "end", "label": "next"},
            {"id": "e5", "from": "call_api", "to": "failure", "label": "failure", "condition": {"expr": "secret"}},
        ],
        "policies": {
            "default_retry": {"max_attempts": 1, "backoff_ms": 50},
            "default_timeout_ms": 300000,
            "workflow_timeout_ms": 600000,
        },
    }
