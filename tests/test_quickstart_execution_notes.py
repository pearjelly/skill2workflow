import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import quickstart
from skill2workflow.preflight import render_workflow_preflight_text
from tests.test_quickstart_handoff import _cli


def _write_skill(parent):
    schema = {"type": "object", "properties": {"record_id": {"type": "string"}},
              "required": ["record_id"], "additionalProperties": False}
    request = {"url": "https://private-endpoint-canary.invalid/tasks", "method": "POST",
               "headers": {"X-Private": "private-header-canary"},
               "body": {"note": "private-body-canary"}}
    assertion = {"request": {"url": "https://private-endpoint-canary.invalid/result"},
                 "assertions": [{"path": "/ok", "equals": True}],
                 "credentials": [{"target": "header", "name": "Authorization", "handle": "private-handle-canary"}]}
    source = parent / "private-source-canary.SKILL.md"
    source.write_text(
        "---\nname: execution-preview\n---\n"
        "<!-- skill2workflow: input_schema " + json.dumps(schema) + " -->\n"
        "## Steps\n"
        "1. Prepare private-instruction-canary\n"
        "2. Review <!-- skill2workflow: human_gate -->\n"
        "3. Submit <!-- skill2workflow: http " + json.dumps({"request": request}) + " -->\n"
        "4. Verify business outcome\n"
        "5. Check response <!-- skill2workflow: http_assert " + json.dumps(assertion) + " -->\n",
        encoding="utf-8",
    )
    return source, schema


class QuickstartExecutionNotesTests(TestCase):
    def test_larger_ready_preview_is_not_rejected_by_an_unprinted_json_plan(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            source, root = parent / 'SKILL.md', parent / 'workspace'
            skill = "## Steps\n1. Review <!-- skill2workflow: human_gate -->\n" + "".join(
                str(index + 2) + ". Record stage " + str(index) + "\n" for index in range(100)
            )
            source.write_text(skill, encoding='utf-8')
            args = ['quickstart', '--root', str(root), '--skill', str(source), '--dry-run', '--format', 'text']
            status, plain, errors = _cli(*args)
            self.assertEqual((status, errors), (0, ''))
            with patch('skill2workflow.quickstart._provision_service_workspace') as provision, \
                    patch('skill2workflow.connectors._open_http_request') as request:
                status, text, errors = _cli(*args, '--execution-notes')
            self.assertEqual((status, errors), (0, ''))
            self.assertTrue(text.startswith(plain + '\nExecution notes'))
            self.assertIn('node_101_record_stage_99: records progress only', text)
            self.assertLess(len(text.encode('utf-8')), 65536)
            self.assertEqual(source.read_text(encoding='utf-8'), skill)
            provision.assert_not_called()
            request.assert_not_called()
            self.assertFalse(root.exists())

    def test_bundled_preview_explains_recording_and_decisions_without_initialization(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            with patch("skill2workflow.quickstart._provision_service_workspace") as provision, \
                    patch("skill2workflow.connectors._open_http_request") as request, \
                    patch("skill2workflow.connectors._apply_http_credentials") as credentials:
                status, text, errors = _cli("quickstart", "--root", str(root), "--dry-run",
                                            "--format", "text", "--execution-notes")
            self.assertEqual((status, errors), (0, ""))
            self.assertTrue(text.startswith("READY\n"))
            self.assertIn("Execution notes (static; built-in runtime):", text)
            self.assertIn("records progress only; does not execute the instruction", text)
            self.assertIn("waits for an explicit approve/reject decision", text)
            self.assertNotIn("attempts the declared HTTP request", text)
            self.assertIn("Completion does not prove the described business work was done.", text)
            self.assertNotIn("resume-published", text)
            self.assertFalse(root.exists())
            provision.assert_not_called()
            request.assert_not_called()
            credentials.assert_not_called()

    def test_source_preview_reuses_one_compilation_for_corrections_and_execution_notes(self):
        with TemporaryDirectory(prefix="private-preview-canary-") as temporary:
            parent = Path(temporary).resolve()
            source, _ = _write_skill(parent)
            original = source.read_text(encoding="utf-8")
            root, data = parent / "workspace", parent / "private-input-canary.json"
            read = quickstart.read_skill_text
            compile_skill = quickstart.compile_ir_to_workflow

            def accepted_read(path):
                accepted = read(path)
                source.write_text("## Steps\n1. Different source canary <!-- skill2workflow: human_gate -->\n",
                                  encoding="utf-8")
                return accepted

            cases = (
                ({}, 1, 'Add the required field "/record_id".'),
                ({"record_id": "private-input-value-canary"}, 0, None),
                ({"record_id": "ok", "private-unknown-input-canary": "private-input-value-canary"}, 1,
                 "Remove undeclared fields from the input."),
            )
            for supplied, expected, correction in cases:
                with self.subTest(ready=not expected), \
                        patch("skill2workflow.quickstart.read_skill_text", side_effect=accepted_read) as reading, \
                        patch("skill2workflow.quickstart.compile_ir_to_workflow", wraps=compile_skill) as compiling, \
                        patch("skill2workflow.quickstart._provision_service_workspace") as provision, \
                        patch("skill2workflow.connectors._open_http_request") as request, \
                        patch("skill2workflow.connectors._apply_http_credentials") as credentials:
                    source.write_text(original, encoding="utf-8")
                    data.write_text(json.dumps(supplied), encoding="utf-8")
                    status, text, errors = _cli("quickstart", "--root", str(root), "--skill", str(source),
                                                "--input", str(data), "--dry-run", "--format", "text",
                                                "--execution-notes")
                    self.assertEqual((status, errors), (expected, ""))
                    self.assertTrue(text.startswith("BLOCKED\n" if expected else "READY\n"))
                    if correction:
                        self.assertIn(correction, text)
                    self.assertIn("records progress only; does not execute the instruction", text)
                    self.assertIn("does not verify business results", text)
                    self.assertIn("attempts the declared HTTP request", text)
                    self.assertIn("checks the declared JSON assertions", text)
                    for private in (temporary, "private-", "Different source canary", "resume-published"):
                        self.assertNotIn(private, text)
                    reading.assert_called_once()
                    compiling.assert_called_once()
                    provision.assert_not_called()
                    request.assert_not_called()
                    credentials.assert_not_called()
                    self.assertFalse(root.exists())

    def test_notes_require_explicit_text_preview_before_loading_dependencies_or_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            base = ["quickstart", "--root", str(root), "--skill", str(Path(temporary) / "missing.SKILL.md")]
            for options in ([], ["--format", "text"], ["--dry-run"], ["--dry-run", "--format", "json"]):
                with self.subTest(options=options), \
                        patch("skill2workflow.cli._load_command_dependencies") as load, \
                        patch("skill2workflow.quickstart.read_skill_text") as reading, \
                        patch("skill2workflow.quickstart._provision_service_workspace") as provision:
                    status, text, errors = _cli(*base, *options, "--execution-notes")
                    self.assertEqual((status, text), (2, ""))
                    self.assertIn("--execution-notes requires --dry-run --format text", errors)
                    load.assert_not_called()
                    reading.assert_not_called()
                    provision.assert_not_called()
                    self.assertFalse(root.exists())

    def test_default_json_plain_text_and_existing_schema_context_remain_unchanged(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            source, schema = _write_skill(parent)
            root = parent / "workspace"
            before = quickstart.initialize_quickstart_workspace(root, skill_path=source, dry_run=True)
            self.assertEqual(quickstart.preview_quickstart_workspace(root, skill_path=source), (before, schema))
            base = ["quickstart", "--root", str(root), "--skill", str(source), "--dry-run"]
            status, raw, errors = _cli(*base)
            self.assertEqual((status, errors), (1, ""))
            self.assertEqual(json.loads(raw), before)
            status, text, errors = _cli(*base, "--format", "text")
            self.assertEqual((status, errors), (1, ""))
            self.assertEqual(text, render_workflow_preflight_text(before, input_schema=schema, local_input={}))
            self.assertNotIn("Execution notes", text)
            self.assertFalse(root.exists())

    def test_combined_notes_limit_counts_utf8_and_refuses_partial_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            args = ["quickstart", "--root", str(root), "--dry-run", "--format", "text"]
            status, plain, errors = _cli(*args)
            self.assertEqual((status, errors), (0, ""))
            exact = "n" * (65536 - len(plain.encode("utf-8")) - 1)
            for notes, accepted in (("n" * 65536, False), ("界" * 24000, False), (exact, True)):
                with self.subTest(bytes=len(notes.encode("utf-8"))), \
                        patch("skill2workflow.quickstart.render_workflow_execution_notes", return_value=notes), \
                        patch("skill2workflow.quickstart._provision_service_workspace") as provision:
                    status, text, errors = _cli(*args, "--execution-notes")
                    if accepted:
                        self.assertEqual((status, errors), (0, ""))
                        self.assertEqual(len(text.encode("utf-8")), 65536)
                    else:
                        self.assertEqual((status, text), (1, ""))
                        self.assertEqual(errors, "quickstart preview with execution notes exceeds 65536 bytes\n")
                    provision.assert_not_called()
                    self.assertFalse(root.exists())
