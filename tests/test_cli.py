import json
import threading
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.skill2workflow_testing.external_connector_smoke import _external_connector_workflow
from scripts.skill2workflow_testing.service import approval_workflow, linear_workflow
from skill2workflow.cli import MAX_CLI_JSON_DOCUMENT_BYTES, main
from skill2workflow.compiler import validate_workflow
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.state_layout import STATE_LAYOUT_MARKER
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES
from tests.http_fixtures import HTTPServer
from tests.support.cli import invoke_cli
from tests.support.service_reports import (
    audit_integrity, disabled_schedule, ready_probe, release_preflight, release_target_review, runtime_info, trigger_receipt,
)


class CliTests(TestCase):
    def assert_cli(self, *arguments, status=0):
        reply = invoke_cli(*arguments)
        self.assertEqual(reply.status, status, reply.stderr)
        return reply

    def make_bundle(self, root, workflow, *, name="workflow"):
        source, bundle = root / f"{name}.json", root / f"{name}.s2w"
        source.write_text(json.dumps(workflow), encoding="utf-8")
        self.assert_cli("bundle-create", source, "--output", bundle)
        return bundle

    def assert_service_report(self, operation, command, expected, *sdk_args, **sdk_options):
        origin = "https://service.example"
        token = Path("/private/ingress.token")
        with patch("skill2workflow.cli." + operation, return_value=expected) as action:
            reply = self.assert_cli(*command, "--service-url", origin, "--auth-token-file", token)
        self.assertEqual(json.loads(reply.stdout), expected)
        action.assert_called_once_with(origin, token, *sdk_args, **sdk_options)

    def test_remote_preflight_text_format_matches_local_and_preserves_exit_codes(self):
        from skill2workflow.preflight import build_workflow_preflight, render_workflow_preflight_text
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        workflow['workflow']['status'] = 'published'
        node = next(item for item in workflow['nodes'] if item.get('connector', {}).get('id') == 'http')
        node['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/v'}]
        for detailed, supplied in ((False, {'v': 'ok'}), (False, {}), (True, {'v': 'ok'}), (True, {'v': {'private-value-canary': 1}})):
            report = build_workflow_preflight(workflow, supplied, input_present=True, http_mapping_checks=detailed)
            args = ['service-workflow-preflight', workflow['workflow']['id'], '--version', workflow['workflow']['version'],
                    '--service-url', 'http://127.0.0.1:8080', '--auth-token-file', '/unused', '--format', 'text']
            if detailed:
                args.append("--http-mapping-checks")
            output, error = StringIO(), StringIO()
            with patch('skill2workflow.cli.fetch_workflow_preflight', return_value=report) as fetch, redirect_stdout(output), redirect_stderr(error):
                status = main(args)
            self.assertEqual(status, 0 if report['ready'] else 1)
            self.assertEqual(output.getvalue(), render_workflow_preflight_text(report))
            self.assertEqual(error.getvalue(), '')
            self.assertEqual(fetch.call_args.kwargs.get('http_mapping_checks', False), detailed)
            self.assertNotIn('private-value-canary', output.getvalue())
            if detailed and not report['ready']:
                self.assertIn('Use a string, number, or boolean', output.getvalue())

    def test_remote_preflight_text_cannot_inject_terminal_control_characters(self):
        from skill2workflow.preflight import build_workflow_preflight
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        workflow['workflow']['status'] = 'published'
        report = build_workflow_preflight(workflow)
        report['nodes'][0]['type'] = 'start\x1b[2J\nspoof\u202e'
        args = ['service-workflow-preflight', workflow['workflow']['id'], '--version', workflow['workflow']['version'],
                '--service-url', 'http://127.0.0.1:8080', '--auth-token-file', '/unused', '--format', 'text']
        output = StringIO()
        with patch('skill2workflow.service_client._post_json', return_value=report), redirect_stdout(output):
            main(args)
        self.assertNotIn('\x1b', output.getvalue())
        self.assertNotIn('\u202e', output.getvalue())
        self.assertNotIn('\nspoof', output.getvalue())

    def test_remote_preflight_malformed_response_is_value_free(self):
        from skill2workflow.preflight import build_workflow_preflight
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        workflow['workflow']['status'] = 'published'
        for detailed in (False, True):
            report = build_workflow_preflight(workflow, http_mapping_checks=detailed)
            report['input']['status'] = {'private-canary': True}
            args = ['service-workflow-preflight', workflow['workflow']['id'], '--version', workflow['workflow']['version'],
                    '--service-url', 'http://127.0.0.1:8080', '--auth-token-file', '/unused']
            if detailed:
                args.append("--http-mapping-checks")
            output, error = StringIO(), StringIO()
            with patch('skill2workflow.service_client._post_json', return_value=report), redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(main(args), 1)
            self.assertEqual(output.getvalue(), '')
            self.assertEqual(error.getvalue().strip(), 'service action unavailable')
            self.assertNotIn('private-canary', error.getvalue())

    def test_remote_preflight_http_mapping_checks_are_explicit(self):
        for enabled in (False, True):
            report = {'ready': False, 'schema_version': 'test'}
            args = ['service-workflow-preflight', 'workflow_test', '--version', '0.1.0',
                    '--service-url', 'http://127.0.0.1:8080', '--auth-token-file', '/unused']
            if enabled:
                args.append('--http-mapping-checks')
            output = StringIO()
            with patch('skill2workflow.cli.fetch_workflow_preflight', return_value=report) as fetch, redirect_stdout(output):
                self.assertEqual(main(args), 1)
            self.assertEqual(fetch.call_args.kwargs.get('http_mapping_checks', False), enabled)
            self.assertEqual(json.loads(output.getvalue()), report)

    def test_corrupt_one_shot_schedule_cli_refuses_without_traceback(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            schedules = root / 'schedules'
            schedules.mkdir()
            (schedules / 'broken.json').write_bytes(b'[' * 200000 + b'"private-canary"' + b']' * 200000)
            for command in (['schedules'], ['schedule-run-due', '--now', '2026-07-06T00:00:00Z']):
                output, error = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(error):
                    code = main(command + ['--state-dir', str(root)])
                self.assertEqual(code, 1)
                self.assertEqual(error.getvalue().strip(), 'schedule file cannot be decoded as JSON')
                self.assertNotIn('private-canary', output.getvalue() + error.getvalue())
                self.assertNotIn('Traceback', error.getvalue())

    def test_cli_round_trip_preserves_large_integer_metadata_exactly(self):
        huge = 9007199254740993
        workflow = _workflow()
        workflow['nodes'][0]['metadata'] = {'source': {'line': huge}, 'counter': huge}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, graph, edited = root / 'workflow.json', root / 'graph.json', root / 'edited.json'
            source.write_text(json.dumps(workflow), encoding='utf-8')
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(['validate', str(source), '--format', 'json']), 0)
                self.assertEqual(main(['visualize', str(source), '-o', str(graph)]), 0)
                self.assertEqual(main(['write-back', str(source), str(graph), '-o', str(edited)]), 0)
                self.assertEqual(main(['validate', str(edited), '--format', 'json']), 0)
            result = json.loads(edited.read_text(encoding='utf-8'))
            self.assertEqual(result['nodes'][0]['metadata'], workflow['nodes'][0]['metadata'])
            self.assertEqual(json.loads(source.read_text(encoding='utf-8')), workflow)

    def test_cli_round_trip_preserves_large_retry_and_http_body_integers(self):
        huge = 9007199254740993
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        node = next(node for node in workflow['nodes'] if node['id'] == 'call_api')
        node['retry']['max_attempts'] = huge
        node['connector']['request']['body']['counter'] = huge
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, graph, edited = root / 'workflow.json', root / 'graph.json', root / 'edited.json'
            source.write_text(json.dumps(workflow), encoding='utf-8')
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(['validate', str(source), '--format', 'json']), 0)
                self.assertEqual(main(['visualize', str(source), '-o', str(graph)]), 0)
                graph_data = json.loads(graph.read_text(encoding='utf-8'))
                target = next(item for item in graph_data['nodes'] if item['properties']['workflow_node_id'] == 'call_api')
                target['title'] = 'Reviewed HTTP endpoint'
                graph.write_text(json.dumps(graph_data), encoding='utf-8')
                self.assertEqual(main(['write-back', str(source), str(graph), '-o', str(edited)]), 0)
                self.assertEqual(main(['validate', str(edited), '--format', 'json']), 0)
            result = json.loads(edited.read_text(encoding='utf-8'))
            updated = next(item for item in result['nodes'] if item['id'] == 'call_api')
            self.assertEqual(updated['title'], 'Reviewed HTTP endpoint')
            self.assertEqual(updated['retry']['max_attempts'], huge)
            self.assertEqual(updated['connector']['request']['body']['counter'], huge)
            self.assertEqual(json.loads(source.read_text(encoding='utf-8')), workflow)

    def test_compile_preserves_frontmatter_identity_and_fixed_duplicate_refusal(self):
        with TemporaryDirectory() as temporary:
            source = Path(temporary) / 'SKILL.md'
            source.write_text('---\nname: intended-name\ndescription: >-\n  First sentence.\n  Next sentence.\nmetadata:\n  name: private-metadata-canary\n---\n## Steps\n1. Review\n', encoding='utf-8')
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(main(['compile', str(source)]), 0)
            workflow = json.loads(stdout.getvalue())
            self.assertEqual(workflow['workflow']['id'], 'workflow_intended_name')
            self.assertEqual(workflow['workflow']['description'], 'First sentence. Next sentence.')
            self.assertNotIn('private-metadata-canary', stdout.getvalue())
            source.write_text('---\nname: intended\nname: private-value-canary\n---\n## Steps\n1. Review\n', encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source)]), 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertIn('Invalid SKILL.md frontmatter', stderr.getvalue())
            self.assertNotIn('private-value-canary', stderr.getvalue())

    def test_version_flag_reports_package_version_without_subcommand(self):
        stdout = StringIO()
        with redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                main(["--version"])

        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(stdout.getvalue(), "skill2workflow 0.1.0\n")

    def test_compile_review_is_source_free_and_keeps_default_output_compatible(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output = root / "workflow.json"
            skill.write_text(
                "---\nname: cli-review\n---\n\n## Checklist\n\n1. Ask for approval\n2. Verify completion\n",
                encoding="utf-8",
            )

            plain_reply = self.assert_cli("compile", skill)
            plain = json.loads(plain_reply.stdout)

            review_reply = self.assert_cli("compile", skill, "--output", output, "--review")
            review = json.loads(review_reply.stdout)
            written_workflow = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(plain["workflow"]["id"], "workflow_cli_review")
        self.assertNotIn("review", plain)
        self.assertEqual(written_workflow, plain)
        self.assertEqual(
            review,
            {
                "schema_version": "skill2workflow-skill-compile-review-0.1.0",
                "ordered_step_count": 2,
                "executable_node_count": 2,
                "human_gate_count": 1,
                "verification_node_count": 1,
                "hard_gate_count": 0,
                "notices": ["inferred_node:1:human_gate:approval", "inferred_node:2:verification:verify"],
            },
        )
        self.assertNotIn("Ask for approval", json.dumps(review))

    def test_compile_review_wraps_draft_only_when_no_output_file_is_requested(self):
        with TemporaryDirectory() as temporary:
            skill = Path(temporary) / "SKILL.md"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            reply = self.assert_cli("compile", skill, "--review")
            compiled = json.loads(reply.stdout)

        self.assertEqual(set(compiled), {"workflow", "review"})
        self.assertEqual(compiled["workflow"]["workflow"]["id"], "workflow_skill_workflow")
        self.assertEqual(compiled["review"]["ordered_step_count"], 1)

    def test_compile_review_recognizes_numbered_workflow_and_steps_sections(self):
        for section in ("Workflow", "Steps"):
            with self.subTest(section=section), TemporaryDirectory() as temporary:
                skill = Path(temporary) / "SKILL.md"
                skill.write_text(
                    "---\nname: cli-process\n---\n\n"
                    f"## {section}\n\n"
                    "1. Prepare output\n"
                    "2. Ask user for approval\n"
                    "3. Verify completion\n",
                    encoding="utf-8",
                )
                reply = self.assert_cli("compile", skill, "--review")
                compiled = json.loads(reply.stdout)
                workflow = compiled["workflow"]
                self.assertEqual(validate_workflow(workflow), [])
                self.assertEqual(
                    compiled["review"],
                    {
                        "schema_version": "skill2workflow-skill-compile-review-0.1.0",
                        "ordered_step_count": 3,
                        "executable_node_count": 3,
                        "human_gate_count": 1,
                        "verification_node_count": 1,
                        "hard_gate_count": 0,
                        "notices": ["inferred_node:1:step:", "inferred_node:2:human_gate:approval", "inferred_node:3:verification:verify"],
                    },
                )
                nodes = workflow["nodes"][1:-2]
                self.assertEqual(
                    [node["title"] for node in nodes],
                    ["Prepare output", "Ask user for approval", "Verify completion"],
                )
                self.assertEqual(
                    [node["type"] for node in nodes],
                    ["step", "human_gate", "verification"],
                )
                self.assertEqual(
                    [node["metadata"]["source"] for node in nodes],
                    [
                        {
                            "file": str(skill),
                            "kind": "ordered_step",
                            "index": index,
                            "line": index + 6,
                            "section": section,
                            "inferred_type": ["step", "human_gate", "verification"][index - 1],
                            "matched_term": [None, "approval", "verify"][index - 1],
                        }
                        for index in range(1, 4)
                    ],
                )
                self.assertNotIn("Review skill guidance", json.dumps(workflow))

    def test_compile_rejects_ambiguous_process_sections_without_writing_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output = root / "workflow.json"
            marker = "private source step must not be echoed"
            skill.write_text(
                f"## Workflow\n\n1. {marker}\n\n"
                "## Steps\n\n1. Verify completion\n",
                encoding="utf-8",
            )
            reply = self.assert_cli("compile", skill, "--output", output, "--review", status=1)
            self.assertFalse(output.exists())
            self.assertEqual(reply.stdout, "")
            self.assertEqual(
                reply.stderr,
                "SKILL.md has multiple Workflow or Steps sections; "
                "use one process section or an explicit Checklist\n",
            )
            self.assertNotIn(marker, reply.stderr)

    def test_authoring_export_creates_workflow_review_and_graph(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text(
                "---\nname: authoring-export\n---\n\n## Checklist\n\n1. Review draft\n",
                encoding="utf-8",
            )
            reply = self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            result = json.loads(reply.stdout)

        self.assertEqual(result["status"], "created")
        self.assertTrue(result["valid"])
        self.assertEqual(result["workflow_id"], "workflow_authoring_export")
        self.assertEqual(result["files"], [
            "workflow.json",
            "workflow.litegraph.json",
            "compile-review.json",
            "manifest.json",
        ])

    def test_authoring_export_refuses_secret_like_source_before_creating_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text(
                "## Checklist\n\n1. Send Bearer abcdefghijklmnop\n",
                encoding="utf-8",
            )
            reply = self.assert_cli("authoring-export", skill, "--output-dir", output_dir, status=1)
            self.assertFalse(output_dir.exists())

        self.assertIn("secret-like", reply.stderr)
        self.assertNotIn("abcdefghijklmnop", reply.stderr)

    def test_authoring_verify_reports_invalid_tampered_artifacts_with_a_failure_exit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            workflow_path = output_dir / "workflow.json"
            workflow_path.write_text("{}", encoding="utf-8")
            reply = self.assert_cli("authoring-verify", output_dir, status=1)
            report = json.loads(reply.stdout)

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"], [{"code": "artifact_file_digest_mismatch"}])

    def test_authoring_repair_rebuilds_a_tampered_set_and_preserves_a_backup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            backup_dir = root / "authoring-before-repair"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            (output_dir / "workflow.json").write_text("{}", encoding="utf-8")
            reply = self.assert_cli("authoring-repair", skill, output_dir, "--backup-dir", backup_dir)
            result = json.loads(reply.stdout)
            backup_exists = backup_dir.is_dir()
            verification_reply = self.assert_cli("authoring-verify", output_dir)

        self.assertEqual(result["status"], "repaired")
        self.assertFalse(result["previous_valid"])
        self.assertEqual(result["previous_errors"], ["artifact_file_digest_mismatch"])
        self.assertTrue(backup_exists)
        self.assertTrue(json.loads(verification_reply.stdout)["valid"])

    def test_authoring_repair_dry_run_does_not_create_the_requested_backup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            backup_dir = root / "authoring-before-repair"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            before = (output_dir / "workflow.json").read_bytes()
            reply = self.assert_cli(
                "authoring-repair", skill, output_dir, "--backup-dir", backup_dir, "--dry-run",
            )
            result = json.loads(reply.stdout)
            after = (output_dir / "workflow.json").read_bytes()
            backup_exists = backup_dir.exists()

        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["valid"])
        self.assertTrue(result["previous_valid"])
        self.assertEqual(after, before)
        self.assertFalse(backup_exists)

    def test_authoring_bundle_creates_a_portable_bundle_only_after_artifact_verification(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            bundle_path = root / "authoring.s2w"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            bundle_reply = self.assert_cli("authoring-bundle", output_dir, "--output", bundle_path)
            verified_reply = self.assert_cli("bundle-verify", bundle_path)

        self.assertTrue(json.loads(bundle_reply.stdout)["valid"])
        self.assertTrue(json.loads(verified_reply.stdout)["valid"])

    def test_authoring_bundle_refuses_a_tampered_artifact_before_creating_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            bundle_path = root / "authoring.s2w"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            with redirect_stdout(StringIO()):
                main(["authoring-export", str(skill), "--output-dir", str(output_dir)])
            (output_dir / "workflow.json").write_text("{}", encoding="utf-8")

            self.assert_cli("authoring-bundle", output_dir, "--output", bundle_path, status=1)

            self.assertFalse(bundle_path.exists())

    def test_authoring_publish_verifies_and_publishes_without_running(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            state_dir = root / "state"
            skill.write_text(
                """---
name: authoring-publish
---

## Checklist

1. Ask an operator for approval
2. Record completion
""",
                encoding="utf-8",
            )
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            reply = self.assert_cli(
                "authoring-publish", output_dir, "--state-dir", state_dir, "--storage", "sqlite",
            )

        result = json.loads(reply.stdout)
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["workflow_id"], "workflow_authoring_publish")
        self.assertFalse("run_id" in result)

    def test_authoring_publish_refuses_tampered_artifact_before_state_initialization(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skill = root / "SKILL.md"
            output_dir = root / "authoring"
            state_dir = root / "state"
            skill.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            self.assert_cli("authoring-export", skill, "--output-dir", output_dir)
            (output_dir / "workflow.json").write_text("{}", encoding="utf-8")
            reply = self.assert_cli(
                "authoring-publish", output_dir, "--state-dir", state_dir, "--storage", "sqlite", status=1,
            )
            self.assertEqual(reply.stderr, "authoring artifact verification failed\n")
            self.assertFalse(state_dir.exists())

    def test_explicit_connector_fixture_runs_local_and_bundle_workflows(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = Path(__file__).resolve().parents[1] / "examples" / "connectors" / "local_echo_connector.py"
            workflow = _external_connector_workflow()
            connector = workflow["nodes"][1]["connector"]
            connector["request"]["input_mapping"] = []
            connector["credentials"] = []
            workflow_path = root / "workflow.json"
            bundle_path = root / "workflow.s2w"
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")

            run_reply = self.assert_cli(
                "run", workflow_path, "--state-dir", root / "run-state", "--storage", "sqlite",
                "--connector-fixture", fixture,
            )

            self.assert_cli("bundle-create", workflow_path, "--output", bundle_path)
            bundle_reply = self.assert_cli(
                "bundle-run", bundle_path, "--state-dir", root / "bundle-state", "--storage", "sqlite",
                "--allow-side-effects", "--connector-fixture", fixture,
            )

        run_result = json.loads(run_reply.stdout)
        bundle_result = json.loads(bundle_reply.stdout)
        self.assertEqual(run_result["status"], "completed")
        self.assertEqual(bundle_result["status"], "completed")
        self.assertEqual(
            run_result["node_results"]["call_echo"]["connector"]["id"],
            "local_echo",
        )
        self.assertEqual(
            bundle_result["node_results"]["call_echo"]["connector"]["id"],
            "local_echo",
        )

    def test_connectors_command_inspects_explicit_fixture_manifest(self):
        fixture = Path(__file__).resolve().parents[1] / "examples" / "connectors" / "local_echo_connector.py"
        reply = self.assert_cli("connectors", "--connector-fixture", fixture)

        manifests = json.loads(reply.stdout)
        self.assertEqual(
            [manifest["id"] for manifest in manifests],
            ["manual", "http", "http_assert", "local_echo"],
        )
        local_echo = manifests[-1]
        self.assertEqual(local_echo["execution_contract"]["mode"], "external")
        self.assertEqual(local_echo["node_types"], ["tool_call"])

    def test_resume_accepts_explicit_connector_fixture_for_local_processes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = Path(__file__).resolve().parents[1] / "examples" / "connectors" / "local_echo_connector.py"
            workflow = _approval_workflow()
            workflow["nodes"].insert(
                2,
                {
                    "id": "call_echo",
                    "type": "tool_call",
                    "title": "Call local echo",
                    "connector": {
                        "id": "local_echo",
                        "kind": "local_echo",
                        "request": {"body": {"source": "cli"}},
                    },
                    "on_success": "end",
                    "on_failure": "failure",
                },
            )
            workflow["nodes"][1]["on_success"] = "call_echo"
            workflow["edges"] = [
                edge for edge in workflow["edges"] if edge["id"] != "edge_review_end"
            ]
            workflow["edges"].append(
                {"id": "edge_review_echo", "from": "review", "to": "call_echo", "label": "next"}
            )
            workflow["edges"].append(
                {"id": "edge_echo_end", "from": "call_echo", "to": "end", "label": "next"}
            )
            workflow["edges"].append(
                {"id": "edge_echo_failure", "from": "call_echo", "to": "failure", "label": "failure"}
            )
            workflow_path = root / "workflow.json"
            state_dir = root / "state"
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            run_reply = self.assert_cli(
                "run", workflow_path, "--state-dir", state_dir, "--connector-fixture", fixture,
            )
            run_id = json.loads(run_reply.stdout)["run_id"]
            resume_reply = self.assert_cli(
                "resume", run_id, "--state-dir", state_dir, "--connector-fixture", fixture,
            )

        self.assertEqual(json.loads(run_reply.stdout)["status"], "waiting")
        self.assertEqual(json.loads(resume_reply.stdout)["status"], "completed")

    def test_cancel_run_command_cancels_waiting_published_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            workflow_path = root / "workflow.json"
            workflow_path.write_text(json.dumps(_approval_workflow()), encoding="utf-8")
            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            run_reply = self.assert_cli(
                "run-published", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--storage", "sqlite",
            )
            run_id = json.loads(run_reply.stdout)["run_id"]

            cancel_reply = self.assert_cli("cancel-run", run_id, "--state-dir", state_dir, "--storage", "sqlite")

        cancellation = json.loads(cancel_reply.stdout)
        self.assertEqual(cancellation["status"], "cancelled")
        self.assertEqual(set(cancellation), {"run_id", "status"})

    def test_cancel_run_missing_id_uses_fixed_error_without_traceback(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            from skill2workflow.control_plane import LocalControlPlane

            LocalControlPlane(state_dir, storage="sqlite")
            reply = self.assert_cli(
                "cancel-run", "run_missing123", "--state-dir", state_dir, "--storage", "sqlite", status=1,
            )

        self.assertEqual(reply.stderr, "run not found\n")

    def test_service_action_commands_keep_remote_operator_contract_compact(self):
        run_id = "run_remote_1"
        self.assert_service_report(
            "post_run_resume", ["service-resume", run_id, "--reject"],
            {"run_id": run_id, "status": "failed", "approved": False}, run_id, approved=False,
        )
        self.assert_service_report(
            "post_run_cancel", ["service-cancel", run_id],
            {"run_id": run_id, "status": "cancelled"}, run_id,
        )

    def test_service_show_command_prints_redacted_run_detail(self):
        expected = {
            "schema_version": "skill2workflow-run-detail-0.1.0",
            "run": {"run_id": "run_remote_1", "status": "waiting"},
            "events": [],
            "window": {"max_events": 50, "total": 0, "returned": 0, "truncated": False},
        }
        self.assert_service_report(
            'fetch_run_detail', ['service-show', 'run_remote_1'], expected,
            'run_remote_1', detail_version=None,
        )

    def test_service_runs_command_prints_redacted_run_list(self):
        expected = {
            "schema_version": "skill2workflow-run-list-0.1.0",
            "summary": {
                "total": 0,
                "status_counts": {
                    "created": 0,
                    "running": 0,
                    "waiting": 0,
                    "completed": 0,
                    "failed": 0,
                    "cancelled": 0,
                    "interrupted": 0,
                    "other": 0,
                },
            },
            "runs": [],
            "window": {"max_items": 100, "total": 0, "returned": 0, "truncated": False},
        }
        self.assert_service_report(
            'fetch_run_list', ['service-runs'], expected,
        )

    def test_service_run_page_command_prints_filtered_cursor_page(self):
        expected = {
            "schema_version": "skill2workflow-run-list-0.2.0",
            "summary": {"total": 0, "status_counts": {
                "created": 0, "running": 0, "waiting": 0, "completed": 0,
                "failed": 0, "cancelled": 0, "interrupted": 0, "other": 0,
            }},
            "filters": {"status": "failed", "workflow_id": "workflow"},
            "runs": [],
            "window": {"max_items": 25, "total": 0, "returned": 0, "has_more": False, "next_cursor": None},
        }
        self.assert_service_report(
            'fetch_run_page',
            [
                'service-run-page', '--status', 'failed', '--workflow-id', 'workflow', '--cursor',
                'cursor-token', '--max-items', '25',
            ], expected,
            max_items=25, cursor='cursor-token', status='failed', workflow_id='workflow',
        )

    def test_service_recurring_schedules_command_prints_redacted_inventory(self):
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-list-0.1.0",
            "summary": {
                "total": 0,
                "status_counts": {"active": 0, "disabled": 0, "other": 0},
            },
            "schedules": [],
            "window": {"max_items": 100, "total": 0, "returned": 0, "truncated": False},
        }
        self.assert_service_report(
            'fetch_recurring_schedule_list', ['service-recurring-schedules'], expected,
        )

    def test_service_recurring_dispatches_command_supports_schedule_filter(self):
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
            "schedule_id": "schedule_hourly_report",
            "summary": {
                "total": 0,
                "status_counts": {
                    "claimed": 0,
                    "completed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "uncertain": 0,
                    "other": 0,
                },
            },
            "dispatches": [],
            "window": {"max_items": 100, "total": 0, "returned": 0, "truncated": False},
        }
        self.assert_service_report(
            'fetch_recurring_schedule_dispatches',
            ['service-recurring-dispatches', '--schedule-id', 'schedule_hourly_report'], expected,
            'schedule_hourly_report',
        )

    def test_service_recurring_dispatch_page_command_supports_cursor(self):
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-dispatch-page-0.1.0",
            "schedule_id": "schedule_hourly_report",
            "summary": {
                "total": 1,
                "status_counts": {
                    "claimed": 0, "completed": 1, "failed": 0,
                    "skipped": 0, "uncertain": 0, "other": 0,
                },
            },
            "dispatches": [],
            "window": {
                "max_items": 1, "total": 1, "returned": 0,
                "has_more": True, "next_cursor": "next-page",
            },
        }
        self.assert_service_report(
            'fetch_recurring_schedule_dispatch_page',
            [
                'service-recurring-dispatch-page', '--schedule-id', 'schedule_hourly_report', '--cursor',
                'cursor-token', '--max-items', '1',
            ], expected,
            schedule_id='schedule_hourly_report', max_items=1, cursor='cursor-token',
        )

    def test_service_recurring_dispatch_review_commands_preserve_cas_and_outcome(self):
        stdout = StringIO()
        token_file = Path("/private/ingress.token")
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-dispatch-review-0.1.0",
            "dispatch_id": "dispatch_001",
            "schedule_id": "schedule_hourly_report",
            "scheduled_for": "2026-08-11T00:00:00+00:00",
            "status": "uncertain",
            "expected_completed_at": "2026-08-11T00:01:00+00:00",
            "outcome": "effect_not_observed",
            "reviewed_at": "2026-08-11T00:02:00+00:00",
            "changed": True,
        }
        with patch(
            "skill2workflow.cli.post_recurring_schedule_dispatch_review",
            return_value=expected,
        ) as review:
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "service-recurring-dispatch-review",
                        "dispatch_001",
                        "--expected-completed-at",
                        "2026-08-11T00:01:00+00:00",
                        "--outcome",
                        "effect_not_observed",
                        "--service-url",
                        "https://service.example",
                        "--auth-token-file",
                        str(token_file),
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), expected)
        review.assert_called_once_with(
            "https://service.example",
            token_file,
            "dispatch_001",
            expected_completed_at="2026-08-11T00:01:00+00:00",
            outcome="effect_not_observed",
        )

        stdout = StringIO()
        expected["changed"] = False
        with patch(
            "skill2workflow.cli.fetch_recurring_schedule_dispatch_review",
            return_value=expected,
        ) as fetch:
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        "service-recurring-dispatch-review-get",
                        "dispatch_001",
                        "--service-url",
                        "https://service.example",
                        "--auth-token-file",
                        str(token_file),
                    ]
                )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), expected)
        fetch.assert_called_once_with("https://service.example", token_file, "dispatch_001")

    def test_service_workflow_artifacts_command_prints_report(self):
        expected = {
            "schema_version": "skill2workflow-workflow-artifact-report-0.1.0",
            "status": "clean",
            "summary": {
                "registry_records": 0,
                "referenced_artifacts": 0,
                "filesystem_artifacts": 0,
                "healthy": 0,
                "issue_count": 0,
                "missing": 0,
                "unsafe_reference": 0,
                "unsafe_artifact": 0,
                "invalid_json": 0,
                "oversized": 0,
                "checksum_mismatch": 0,
                "orphaned": 0,
                "truncated": False,
            },
            "issues": [],
        }
        self.assert_service_report(
            'fetch_workflow_artifact_report', ['service-workflow-artifacts'], expected,
        )

    def test_service_backup_readiness_command_prints_report(self):
        expected = {
            "schema_version": "skill2workflow-backup-readiness-0.1.0",
            "status": "blocked",
            "storage": "sqlite",
            "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
            "database_count": 3,
            "workflow_artifact_count": 0,
            "active_scheduler_lease": True,
            "scheduler_database_synthesized": False,
            "backup_allowed": False,
            "blocking_reasons": ["active_scheduler_lease"],
        }
        self.assert_service_report(
            'fetch_backup_readiness', ['service-backup-readiness'], expected,
        )

    def test_service_backup_inventory_command_prints_inventory(self):
        expected = {
            "schema_version": "skill2workflow-remote-backup-inventory-0.1.0",
            "status": "ok",
            "total": 1,
            "backups": [],
            "window": {"max_items": 7, "returned": 0, "truncated": True},
        }
        self.assert_service_report(
            'fetch_backup_inventory', ['service-backup-inventory', '--max-items', '7'], expected,
            max_items=7,
        )

    def test_service_backup_inventory_page_command_prints_page(self):
        expected = {
            "schema_version": "skill2workflow-remote-backup-inventory-page-0.1.0",
            "status": "ok",
            "total": 2,
            "backups": [],
            "window": {
                "max_items": 7,
                "total": 2,
                "returned": 0,
                "has_more": True,
                "next_cursor": "cursor-next",
            },
        }
        self.assert_service_report(
            'fetch_backup_inventory_page',
            ['service-backup-inventory-page', '--max-items', '7', '--cursor', 'cursor-token'], expected,
            max_items=7, cursor='cursor-token',
        )

    def test_service_backup_retention_plan_command_prints_plan(self):
        token_file = Path("/private/ingress.token")
        policy_file = Path("/private/backup-retention.json")
        expected = {
            "schema_version": "skill2workflow-remote-backup-retention-plan-0.1.0",
            "status": "blocked",
            "storage": "filesystem",
            "policy_sha256": "a" * 64,
            "expire_before": "2026-08-14T00:00:03+00:00",
            "minimum_keep": 1,
            "inventory": {"max_items": 1000, "returned": 1000, "truncated": True},
            "summary": {
                "valid_backups": None,
                "invalid_backups": None,
                "eligible_backups": None,
                "eligible_bytes": None,
                "preserved_backups": None,
                "preserved_bytes": None,
            },
            "blocking_reasons": ["inventory_truncated"],
        }
        with patch(
            "skill2workflow.cli.fetch_backup_retention_plan", return_value=expected
        ) as fetch, patch(
            "skill2workflow.cli._load_json", return_value={"policy": "value"}
        ):
            reply = self.assert_cli(
                "service-backup-retention-plan", policy_file, "--service-url", "https://service.example",
                "--auth-token-file", token_file,
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        fetch.assert_called_once_with(
            "https://service.example", token_file, {"policy": "value"}
        )

    def test_service_retention_readiness_command_loads_policy_and_prints_report(self):
        token_file = Path("/private/ingress.token")
        policy_file = Path("/private/retention.json")
        policy = {"schema_version": "skill2workflow-retention-policy-0.3.0"}
        expected = {
            "schema_version": "skill2workflow-retention-readiness-0.1.0",
            "status": "blocked",
        }
        with patch("skill2workflow.cli._load_json", return_value=policy) as load, patch(
            "skill2workflow.cli.fetch_retention_readiness",
            return_value=expected,
        ) as fetch:
            reply = self.assert_cli(
                "service-retention-readiness", policy_file, "--service-url", "https://service.example",
                "--auth-token-file", token_file,
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        load.assert_called_once_with(policy_file)
        fetch.assert_called_once_with("https://service.example", token_file, policy)

    def test_service_operational_readiness_command_prints_report(self):
        expected = {
            "schema_version": "skill2workflow-operational-readiness-0.1.0",
            "status": "ready",
        }
        self.assert_service_report(
            'fetch_operational_readiness', ['service-operational-readiness'], expected,
        )

    def test_service_probe_command_prints_contract_and_maps_ready_exit_code(self):
        expected = ready_probe()
        with patch("skill2workflow.cli.fetch_service_probe", return_value=expected) as fetch:
            reply = self.assert_cli("service-probe", "--service-url", "https://service.example")

        self.assertEqual(json.loads(reply.stdout), expected)
        fetch.assert_called_once_with("https://service.example")

    def test_service_probe_command_maps_not_ready_exit_code(self):
        expected = {
            "schema_version": "skill2workflow-service-probe-0.1.0",
            "status": "not_ready",
            "health": {"status": "ok", "http_status": 200},
            "readiness": {"status": "not_ready", "http_status": 503},
        }
        with patch("skill2workflow.cli.fetch_service_probe", return_value=expected):
            reply = self.assert_cli("service-probe", "--service-url", "https://service.example", status=1)

        self.assertEqual(json.loads(reply.stdout), expected)

    def test_service_wait_command_prints_ready_contract_and_options(self):
        expected = ready_probe()
        with patch("skill2workflow.cli.wait_for_service_ready", return_value=expected) as wait:
            reply = self.assert_cli(
                "service-wait", "--service-url", "https://service.example", "--timeout-seconds", "12",
                "--poll-interval-seconds", "0.25",
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        wait.assert_called_once_with(
            "https://service.example",
            timeout_seconds=12.0,
            poll_interval_seconds=0.25,
        )

    def test_service_wait_command_maps_unavailable_exit_code(self):
        expected = {
            "schema_version": "skill2workflow-service-probe-0.1.0",
            "status": "unavailable",
            "health": {"status": "unavailable", "http_status": 0},
            "readiness": {"status": "unavailable", "http_status": 0},
        }
        with patch("skill2workflow.cli.wait_for_service_ready", return_value=expected):
            reply = self.assert_cli("service-wait", "--service-url", "https://service.example", status=2)

        self.assertEqual(json.loads(reply.stdout), expected)

    def test_service_wait_config_uses_only_the_configured_loopback_address(self):
        from skill2workflow.service_bootstrap import initialize_service_workspace

        report = ready_probe()
        for host, origin in (("127.0.0.1", "127.0.0.1"), ("localhost", "127.0.0.1"), ("::1", "[::1]")):
            with self.subTest(host=host), TemporaryDirectory() as temporary:
                root = Path(temporary) / "workspace"
                workspace = initialize_service_workspace(root, host=host, port=43210)
                Path(workspace["token_file"]).unlink()
                Path(workspace["state_dir"]).rename(root / "offline-state")
                stdout, stderr = StringIO(), StringIO()
                with patch("skill2workflow.cli.wait_for_service_ready", return_value=report) as wait, \
                        redirect_stdout(stdout), redirect_stderr(stderr):
                    status = main(["service-wait", "--config", workspace["config_file"],
                                   "--timeout-seconds", "2.5", "--poll-interval-seconds", "0.25"])
                self.assertEqual((status, json.loads(stdout.getvalue()), stderr.getvalue()), (0, report, ""))
                wait.assert_called_once_with(f"http://{origin}:43210", timeout_seconds=2.5, poll_interval_seconds=0.25)
                self.assertFalse(Path(workspace["state_dir"]).exists())
                self.assertFalse(Path(workspace["token_file"]).exists())

    def test_service_wait_config_refuses_bad_targets_without_contacting_a_listener(self):
        from skill2workflow.service_bootstrap import initialize_service_workspace

        with TemporaryDirectory(prefix="private-config-canary-") as temporary:
            root = Path(temporary)
            workspace = initialize_service_workspace(root / "workspace", port=0)
            config = Path(workspace["config_file"])
            nonloopback = root / "nonloopback.json"
            payload = json.loads(config.read_text(encoding="utf-8"))
            payload["service"] = {"host": "private-target.invalid", "port": 43210}
            nonloopback.write_text(json.dumps(payload), encoding="utf-8")
            nonloopback.chmod(0o600)
            symlink = root / "symlink.json"
            symlink.symlink_to(config)
            for path, error in ((config, "service configuration must use a nonzero port"),
                                (nonloopback, "service configuration is unavailable or invalid"),
                                (root / "absent.json", "service configuration is unavailable or invalid"),
                                (symlink, "service configuration is unavailable or invalid")):
                with self.subTest(path=path.name):
                    stdout, stderr = StringIO(), StringIO()
                    with patch("skill2workflow.cli.wait_for_service_ready") as wait, \
                            redirect_stdout(stdout), redirect_stderr(stderr):
                        self.assertEqual(main(["service-wait", "--config", str(path)]), 1)
                    wait.assert_not_called()
                    self.assertEqual((stdout.getvalue(), stderr.getvalue().strip()), ("", error))

    def test_service_wait_rejects_conflicting_target_options_before_probing(self):
        for targets in ([], ["--config", "config.json", "--service-url", "http://127.0.0.1:8080"]):
            with self.subTest(targets=targets), patch("skill2workflow.cli.wait_for_service_ready") as wait, \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as refused:
                main(["service-wait", *targets])
            self.assertEqual(refused.exception.code, 2)
            wait.assert_not_called()

    def test_service_audit_integrity_command_prints_report(self):
        expected = audit_integrity()
        self.assert_service_report(
            'fetch_audit_integrity', ['service-audit-integrity'], expected,
        )

    def test_service_runtime_info_command_prints_report(self):
        expected = runtime_info()
        self.assert_service_report(
            'fetch_runtime_info', ['service-runtime-info'], expected,
        )

    def test_service_trigger_command_loads_input_and_requires_retry_key(self):
        expected = trigger_receipt()
        with TemporaryDirectory() as tmp:
            input_file = Path(tmp) / "input.json"
            input_file.write_text(
                json.dumps({"customer_id": "customer_123"}), encoding="utf-8"
            )
            self.assert_service_report(
                "post_workflow_trigger",
                ["service-trigger", "workflow_remote", "--version", "production",
                 "--idempotency-key", "remote-001", "--input", input_file],
                expected, "workflow_remote", "production", idempotency_key='remote-001', source='service-cli',
                trigger_input={'customer_id': 'customer_123'},
            )

    def test_service_release_commands_submit_the_supplied_workflow(self):
        workflow = _approval_workflow()
        workflow_id, version = "workflow_demo", "0.1.0"
        published = {"schema_version": "skill2workflow-workflow-release-0.1.0",
                     "workflow_id": workflow_id, "version": version, "status": "published", "checksum": "a" * 64}
        cases = (
            ("service-workflow-publish", "post_workflow_release", published),
            ("service-workflow-release-preflight", "post_workflow_release_preflight",
             release_preflight(workflow_id, version, nodes=3, issues=1)),
            ("service-workflow-release-target-review", "post_workflow_release_target_review",
             release_target_review(workflow_id, version, nodes=3, issues=1, checksum="a" * 64)),
        )
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "workflow.json"
            source.write_text(json.dumps(workflow), encoding="utf-8")
            for command, operation, expected in cases:
                with self.subTest(command=command):
                    self.assert_service_report(operation, [command, source], expected, workflow)

    def test_authoring_release_commands_submit_only_verified_artifact_bytes(self):
        cases = (
            ("authoring-remote-release", "authoring-service-release-preflight", "post_workflow_release_preflight",
             release_preflight("workflow_authoring_remote_release", "0.1.0", nodes=1)),
            ("authoring-target-review", "authoring-service-release-target-review", "post_workflow_release_target_review",
             release_target_review("workflow_authoring_target_review", "0.1.0", nodes=1, checksum="a" * 64)),
            ("authoring-remote-publish", "authoring-service-publish", "post_workflow_release",
             {"schema_version": "skill2workflow-workflow-release-0.1.0", "workflow_id": "workflow_authoring_remote_publish",
              "version": "0.1.0", "status": "published", "checksum": "a" * 64}),
        )
        for name, command, operation, expected in cases:
            with self.subTest(command=command), TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, artifact = root / "SKILL.md", root / "authoring"
                source.write_text(f"---\nname: {name}\n---\n\n## Checklist\n\n1. Review release\n", encoding="utf-8")
                self.assert_cli("authoring-export", source, "--output-dir", artifact)
                document = artifact / "workflow.json"
                workflow = json.loads(document.read_text(encoding="utf-8"))
                self.assert_service_report(operation, [command, artifact], expected, workflow)

    def test_tampered_authoring_artifact_is_refused_before_remote_call(self):
        cases = (("authoring-service-publish", "post_workflow_release"),
                 ("authoring-service-release-target-review", "post_workflow_release_target_review"))
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, artifact = root / "SKILL.md", root / "authoring"
            source.write_text("## Checklist\n\n1. Review release\n", encoding="utf-8")
            self.assert_cli("authoring-export", source, "--output-dir", artifact)
            (artifact / "workflow.json").write_text("{}", encoding="utf-8")
            for command, operation in cases:
                with self.subTest(command=command), patch("skill2workflow.cli." + operation) as send:
                    reply = self.assert_cli(command, artifact, "--service-url", "https://service.example",
                                            "--auth-token-file", "/private/ingress.token", status=1)
                    self.assertEqual(reply.stderr, "authoring artifact verification failed\n")
                    send.assert_not_called()

    def test_service_workflow_promote_command_uses_cas_options(self):
        expected = {
            "schema_version": "skill2workflow-workflow-promotion-0.1.0",
            "workflow_id": "workflow_demo",
            "version": "0.2.0",
            "alias": "production",
            "status": "promoted",
            "checksum": "b" * 64,
        }
        self.assert_service_report(
            'post_workflow_promotion',
            [
                'service-workflow-promote', 'workflow_demo', '--version', '0.2.0', '--alias', 'production',
                '--expected-current-version', '0.1.0',
            ], expected,
            'workflow_demo', '0.2.0', alias='production', expected_current_version='0.1.0',
        )

    def test_service_workflow_diff_command_uses_version_options(self):
        expected = {
            "schema_version": "skill2workflow-workflow-diff-0.1.0",
            "workflow_id": "workflow_demo",
            "from": {"version": "0.1.0", "status": "published", "checksum": "a" * 64, "aliases": []},
            "to": {"version": "0.2.0", "status": "published", "checksum": "b" * 64, "aliases": ["production"]},
            "changed": False,
            "changes": {
                "sections": [],
                "workflow_changed": False,
                "entry_changed": False,
                "input_schema_changed": False,
                "policies_changed": False,
                "other_changed": False,
                "nodes": {"added": [], "removed": [], "changed": []},
                "edges": {"added": [], "removed": [], "changed": []},
            },
        }
        self.assert_service_report(
            'fetch_workflow_diff',
            [
                'service-workflow-diff', 'workflow_demo', '--from-version', '0.1.0', '--to-version', '0.2.0',
            ], expected,
            'workflow_demo', '0.1.0', '0.2.0',
        )

    def test_service_workflows_command_prints_inventory(self):
        expected = {
            "schema_version": "skill2workflow-workflow-inventory-0.1.0",
            "summary": {
                "total": 1,
                "status_counts": {"published": 1, "deprecated": 0, "other": 0},
            },
            "versions": [
                {
                    "workflow_id": "workflow_demo",
                    "version": "0.1.0",
                    "status": "published",
                    "aliases": ["production"],
                    "checksum": "a" * 64,
                }
            ],
            "window": {"max_items": 100, "total": 1, "returned": 1, "truncated": False},
        }
        self.assert_service_report(
            'fetch_workflow_inventory', ['service-workflows'], expected,
        )

    def test_service_workflow_deprecate_command_uses_version_options(self):
        expected = {
            "schema_version": "skill2workflow-workflow-deprecation-0.1.0",
            "workflow_id": "workflow_demo",
            "version": "0.1.0",
            "status": "deprecated",
            "checksum": "a" * 64,
        }
        self.assert_service_report(
            'post_workflow_deprecation',
            ['service-workflow-deprecate', 'workflow_demo', '--version', '0.1.0'], expected,
            'workflow_demo', '0.1.0',
        )

    def test_service_schedule_state_command_prints_action(self):
        expected = disabled_schedule()
        self.assert_service_report(
            'post_recurring_schedule_state', ['service-schedule-disable', 'schedule_hourly_report'], expected,
            'schedule_hourly_report', enabled=False,
        )

    def test_service_schedule_state_command_accepts_expected_next_run_at(self):
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-action-0.1.0",
            "schedule_id": "schedule_hourly_report",
            "enabled": True,
            "status": "active",
            "changed": True,
        }
        self.assert_service_report(
            'post_recurring_schedule_state',
            [
                'service-schedule-enable', 'schedule_hourly_report', '--expected-next-run-at',
                '2026-08-11T00:00:00Z',
            ], expected,
            'schedule_hourly_report', enabled=True, expected_next_run_at='2026-08-11T00:00:00Z',
        )

    def test_service_recurring_schedule_add_command_prints_create_result(self):
        token_file = Path("/private/ingress.token")
        schedule_file = Path("/private/schedule.json")
        definition = {
            "schema_version": "skill2workflow-schedule-0.2.0",
            "schedule": {"id": "schedule_remote", "workflow_id": "workflow", "version": "1.0.0"},
            "trigger": {"input": {}},
        }
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-create-0.1.0",
            "schedule_id": "schedule_remote",
            "workflow_id": "workflow",
            "workflow_version": "1.0.0",
            "status": "active",
            "enabled": True,
            "starts_at": "2026-08-11T00:00:00+00:00",
            "next_run_at": "2026-08-11T00:00:00+00:00",
            "interval_seconds": 60,
            "missed_run_policy": "latest",
            "created": True,
        }
        with patch("skill2workflow.cli._load_json", return_value=definition), patch(
            "skill2workflow.cli.post_recurring_schedule_create",
            return_value=expected,
        ) as create:
            reply = self.assert_cli(
                "service-recurring-schedule-add", schedule_file, "--service-url", "https://service.example",
                "--auth-token-file", token_file,
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        create.assert_called_once_with("https://service.example", token_file, definition)

    def test_service_recurring_schedule_update_command_prints_update_result(self):
        token_file = Path("/private/ingress.token")
        schedule_file = Path("/private/schedule-update.json")
        definition = {
            "schema_version": "skill2workflow-schedule-0.2.0",
            "schedule": {
                "id": "schedule_remote",
                "workflow_id": "workflow",
                "version": "1.0.0",
                "starts_at": "2026-08-11T00:00:00Z",
                "interval_seconds": 120,
                "missed_run_policy": "latest",
                "enabled": True,
            },
            "trigger": {"input": {}},
        }
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-update-0.1.0",
            "schedule_id": "schedule_remote",
            "workflow_id": "workflow",
            "workflow_version": "1.0.0",
            "status": "active",
            "enabled": True,
            "starts_at": "2026-08-11T00:00:00+00:00",
            "next_run_at": "2026-08-11T00:00:00+00:00",
            "interval_seconds": 120,
            "missed_run_policy": "latest",
            "changed": True,
        }
        with patch("skill2workflow.cli._load_json", return_value=definition), patch(
            "skill2workflow.cli.put_recurring_schedule_update",
            return_value=expected,
        ) as update:
            reply = self.assert_cli(
                "service-recurring-schedule-update", "schedule_remote", schedule_file,
                "--expected-next-run-at", "2026-08-11T00:00:00+00:00",
                "--service-url", "https://service.example", "--auth-token-file", token_file,
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        update.assert_called_once_with(
            "https://service.example",
            token_file,
            "schedule_remote",
            definition,
            expected_next_run_at="2026-08-11T00:00:00+00:00",
        )

    def test_service_recurring_schedule_patch_command_prints_patch_result(self):
        token_file = Path("/private/ingress.token")
        schedule_file = Path("/private/schedule-patch.json")
        patch_fields = {
            "workflow_id": "workflow_v2",
            "version": "2.0.0",
            "interval_seconds": 120,
        }
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-patch-0.1.0",
            "schedule_id": "schedule_remote",
            "workflow_id": "workflow_v2",
            "workflow_version": "2.0.0",
            "status": "active",
            "enabled": True,
            "starts_at": "2026-08-11T00:00:00+00:00",
            "next_run_at": "2026-08-11T00:01:00+00:00",
            "interval_seconds": 120,
            "missed_run_policy": "latest",
            "changed": True,
        }
        with patch("skill2workflow.cli._load_json", return_value=patch_fields), patch(
            "skill2workflow.cli.patch_recurring_schedule",
            return_value=expected,
        ) as patch_schedule:
            reply = self.assert_cli(
                "service-recurring-schedule-patch", "schedule_remote", schedule_file,
                "--expected-next-run-at", "2026-08-11T00:00:00+00:00",
                "--service-url", "https://service.example", "--auth-token-file", token_file,
            )

        self.assertEqual(json.loads(reply.stdout), expected)
        patch_schedule.assert_called_once_with(
            "https://service.example",
            token_file,
            "schedule_remote",
            patch_fields,
            expected_next_run_at="2026-08-11T00:00:00+00:00",
        )

    def test_service_recurring_schedule_delete_command_prints_delete_result(self):
        expected = {
            "schema_version": "skill2workflow-recurring-schedule-delete-0.1.0",
            "schedule_id": "schedule_remote",
            "deleted": True,
        }
        self.assert_service_report(
            'delete_recurring_schedule',
            [
                'service-recurring-schedule-delete', 'schedule_remote', '--expected-next-run-at',
                '2026-08-11T00:00:00+00:00',
            ], expected,
            'schedule_remote', expected_next_run_at='2026-08-11T00:00:00+00:00',
        )

    def test_service_audit_consistency_command_prints_report(self):
        expected = {
            "schema_version": "skill2workflow-run-audit-report-0.1.0",
            "status": "clean",
            "summary": {
                "run_count": 0,
                "checked_runs": 0,
                "attention_runs": 0,
                "missing_events": 0,
                "duplicate_events": 0,
                "unexpected_events": 0,
                "truncated": False,
            },
            "runs": [],
        }
        self.assert_service_report(
            'fetch_audit_consistency', ['service-audit-consistency'], expected,
        )

    def test_service_audit_consistency_command_accepts_one_run_id(self):
        expected = {
            "schema_version": "skill2workflow-run-audit-report-0.1.0",
            "status": "clean",
            "summary": {
                "run_count": 1,
                "checked_runs": 1,
                "attention_runs": 0,
                "missing_events": 0,
                "duplicate_events": 0,
                "unexpected_events": 0,
                "truncated": False,
            },
            "runs": [],
        }
        self.assert_service_report(
            'fetch_audit_consistency', ['service-audit-consistency', '--run-id', 'run_remote_1'], expected,
            'run_remote_1',
        )

    def test_service_audit_events_command_prints_filtered_page(self):
        expected = _audit_event_page_fixture()
        self.assert_service_report(
            'fetch_audit_events',
            [
                'service-audit-events', '--max-items', '10', '--cursor', 'cursor-token', '--workflow-id',
                'workflow', '--workflow-version', '0.1.0', '--run-id', 'run_remote_1', '--event-type',
                'connector_failed',
            ], expected,
            max_items=10, cursor='cursor-token', workflow_id='workflow', workflow_version='0.1.0',
            run_id='run_remote_1', event_type='connector_failed',
        )

    def test_service_support_bundle_writes_private_output(self):
        token_file = Path("/private/ingress.token")
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "support-bundle.json"
            expected = {
                "schema_version": "skill2workflow-support-bundle-0.1.0",
                "service": {"status": "ready"},
                "run_list": {"runs": []},
                "observability": {"audit_event_count": 0},
            }
            with patch(
                "skill2workflow.cli.fetch_support_bundle",
                return_value=expected,
            ) as fetch:
                reply = self.assert_cli(
                    "service-support-bundle", "--service-url", "https://service.example",
                    "--auth-token-file", token_file, "--output", output,
                )

            written = json.loads(output.read_text(encoding="utf-8"))
            output_mode = output.stat().st_mode & 0o777

        self.assertEqual(written, expected)
        self.assertEqual(output_mode, 0o600)
        self.assertEqual(
            json.loads(reply.stdout),
            {
                "schema_version": "skill2workflow-support-bundle-0.1.0",
                "output": str(output),
            },
        )
        fetch.assert_called_once_with("https://service.example", token_file)

    def test_state_retention_plan_and_apply_commands_publish_new_copy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            output_dir = root / "retained"
            workflow_path = root / "workflow.json"
            policy_path = root / "retention.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            policy_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-retention-policy-0.1.0",
                        "retention": {
                            "delete_before": "2026-01-01T00:00:00Z",
                            "terminal_run_statuses": ["completed", "failed"],
                            "terminal_dispatch_statuses": [
                                "completed",
                                "failed",
                                "skipped",
                                "uncertain",
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            RecurringScheduleStore(state_dir)
            plan_reply = self.assert_cli("state-retention-plan", policy_path, "--state-dir", state_dir)
            apply_reply = self.assert_cli(
                "state-retention-apply", policy_path, "--state-dir", state_dir, "--output-dir", output_dir,
            )

        self.assertEqual(json.loads(plan_reply.stdout)["status"], "ready")
        self.assertEqual(
            json.loads(apply_reply.stdout)["status"],
            "retained_copy_created",
        )

    def test_state_retention_command_normalizes_unexpected_storage_failure(self):
        with patch(
            "skill2workflow.cli.apply_state_retention",
            side_effect=OSError("private retention filesystem detail"),
        ):
            reply = self.assert_cli(
                "state-retention-apply", "/private/policy.json", "--state-dir", "/private/state",
                "--output-dir", "/private/output", status=1,
            )

        self.assertEqual(reply.stderr, "state retention operation failed\n")
        self.assertNotIn("private retention filesystem detail", reply.stderr)

    def test_state_upgrade_plan_and_upgrade_commands_migrate_legacy_copy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            source = root / "legacy"
            output = root / "upgraded"
            backup = root / "pre-upgrade-backup"
            from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
            source.mkdir()
            write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            self.assert_cli("publish", workflow_path, "--state-dir", source, "--storage", "sqlite")
            RecurringScheduleStore(source)
            (source / STATE_LAYOUT_MARKER).unlink()

            plan_reply = self.assert_cli("state-upgrade-plan", "--state-dir", source)
            upgrade_reply = self.assert_cli(
                "state-upgrade", "--state-dir", source, "--output-dir", output, "--backup-dir", backup,
            )
            plan = json.loads(plan_reply.stdout)
            upgraded = json.loads(upgrade_reply.stdout)

        self.assertEqual(plan["status"], "upgrade_required")
        self.assertEqual(upgraded["status"], "upgraded")

    def test_backup_commands_support_uri_characters_without_creating_other_paths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow = root / "workflow.json"
            workflow.write_text(json.dumps(_workflow()), encoding="utf-8")
            state, backup, restored = root / "state?team", root / "backup#safe", root / "restored%25"
            self.assert_cli("publish", workflow, "--state-dir", state, "--storage", "sqlite")
            RecurringScheduleStore(state)
            for arguments in (
                ["backup", "--state-dir", str(state), "--output-dir", str(backup)],
                ["backup-verify", "--backup-dir", str(backup)],
                ["restore", "--backup-dir", str(backup), "--state-dir", str(restored)],
            ):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(main(arguments), 0, arguments[0])
            self.assertEqual(set(root.iterdir()), {workflow, state, backup, restored})

    def test_backup_verify_and_restore_commands_round_trip_sqlite_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            schedule_path = root / "schedule.json"
            state_dir = root / "state"
            backup_dir = root / "backup"
            restored_dir = root / "restored"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            schedule_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-schedule-0.2.0",
                        "schedule": {
                            "id": "schedule_backup_cli",
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "starts_at": "2026-08-11T00:00:00Z",
                            "interval_seconds": 3600,
                            "missed_run_policy": "latest",
                        },
                        "trigger": {"input": {}},
                    }
                ),
                encoding="utf-8",
            )
            outputs = []
            for arguments in (
                ["publish", str(workflow_path), "--state-dir", str(state_dir), "--storage", "sqlite"],
                ["schedule-add", str(schedule_path), "--state-dir", str(state_dir), "--storage", "sqlite"],
                ["backup", "--state-dir", str(state_dir), "--output-dir", str(backup_dir)],
                ["backup-verify", "--backup-dir", str(backup_dir)],
                ["restore", "--backup-dir", str(backup_dir), "--state-dir", str(restored_dir)],
            ):
                stdout = StringIO()
                with redirect_stdout(stdout):
                    self.assertEqual(main(arguments), 0)
                outputs.append(json.loads(stdout.getvalue()))
            restored_reply = self.assert_cli("workflows", "--state-dir", restored_dir, "--storage", "sqlite")
            restored_workflows = json.loads(restored_reply.stdout)

        self.assertEqual(outputs[2]["status"], "created")
        self.assertEqual(outputs[3]["status"], "valid")
        self.assertEqual(outputs[4]["status"], "restored")
        self.assertEqual(restored_workflows[0]["workflow_id"], "workflow_demo")

    def test_backup_list_command_reports_bounded_verified_inventory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            state_dir = root / "state"
            backup_parent = root / "backups"
            backup_dir = backup_parent / "backup-2026-08-14"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            backup_parent.mkdir()
            backup_parent.chmod(0o700)
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    main(
                        [
                            "publish",
                            str(workflow_path),
                            "--state-dir",
                            str(state_dir),
                            "--storage",
                            "sqlite",
                        ]
                    ),
                    0,
                )
                RecurringScheduleStore(state_dir)
                self.assertEqual(
                    main(
                        [
                            "backup",
                            "--state-dir",
                            str(state_dir),
                            "--output-dir",
                            str(backup_dir),
                        ]
                    ),
                    0,
                )
            reply = self.assert_cli("backup-list", "--parent-dir", backup_parent, "--limit", "1")

        inventory = json.loads(reply.stdout)
        self.assertEqual(inventory["status"], "ok")
        self.assertEqual(inventory["window"]["max_items"], 1)
        self.assertEqual(inventory["backups"][0]["status"], "valid")

    def test_backup_retention_plan_command_is_read_only_and_bounded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            state_dir = root / "state"
            backup_parent = root / "backups"
            backup_dir = backup_parent / "backup-2026-08-14"
            policy_path = root / "backup-retention.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            backup_parent.mkdir()
            backup_parent.chmod(0o700)
            policy_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-backup-retention-policy-0.1.0",
                        "retention": {
                            "expire_before": "2026-08-14T00:00:03Z",
                            "minimum_keep": 1,
                        },
                    }
                ),
                encoding="utf-8",
            )
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    main(
                        [
                            "publish",
                            str(workflow_path),
                            "--state-dir",
                            str(state_dir),
                            "--storage",
                            "sqlite",
                        ]
                    ),
                    0,
                )
                RecurringScheduleStore(state_dir)
                self.assertEqual(
                    main(
                        [
                            "backup",
                            "--state-dir",
                            str(state_dir),
                            "--output-dir",
                            str(backup_dir),
                        ]
                    ),
                    0,
                )
            before = sorted(path.name for path in backup_parent.iterdir())
            reply = self.assert_cli("backup-retention-plan", policy_path, "--parent-dir", backup_parent)
            after = sorted(path.name for path in backup_parent.iterdir())

        plan = json.loads(reply.stdout)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["summary"]["eligible_backups"], 0)
        self.assertEqual(before, after)

    def test_backup_command_normalizes_unexpected_storage_failure(self):
        with patch(
            "skill2workflow.cli.create_state_backup",
            side_effect=OSError("private filesystem detail"),
        ):
            reply = self.assert_cli(
                "backup", "--state-dir", "/private/state", "--output-dir", "/private/backup", status=1,
            )

        self.assertEqual(reply.stderr, "state backup operation failed\n")
        self.assertNotIn("private filesystem detail", reply.stderr)

    def test_state_upgrade_command_normalizes_unexpected_storage_failure(self):
        with patch(
            "skill2workflow.cli.upgrade_state",
            side_effect=OSError("private migration filesystem detail"),
        ):
            reply = self.assert_cli(
                "state-upgrade", "--state-dir", "/private/state", "--backup-dir", "/private/backup",
                "--output-dir", "/private/output", status=1,
            )

        self.assertEqual(reply.stderr, "state upgrade operation failed\n")
        self.assertNotIn("private migration filesystem detail", reply.stderr)

    def test_service_command_loads_validated_configuration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "service.json"
            state_dir = root / "state"
            token_file = root / "ingress.token"
            credential_dir = root / "credentials"
            config_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-service-0.2.0",
                        "service": {"host": "127.0.0.1", "port": 8080},
                        "runtime": {"state_dir": str(state_dir), "storage": "sqlite"},
                        "auth": {
                            "provider": "bearer_token_file",
                            "token_file": str(token_file),
                        },
                        "credentials": {
                            "provider": "directory",
                            "directory": str(credential_dir),
                        },
                    }
                ),
                encoding="utf-8",
            )
            captured = {}

            def fake_service(config, event_logger=None):
                captured["config"] = config
                captured["event_logger"] = event_logger

            with patch("skill2workflow.cli.serve_runtime_service", side_effect=fake_service):
                exit_code = main(["service", "--config", str(config_path)])

        self.assertEqual(exit_code, 0)
        self.assertEqual(captured["config"].state_dir, state_dir)
        self.assertEqual(captured["config"].storage, "sqlite")
        self.assertEqual(captured["config"].auth_token_file, token_file)
        self.assertEqual(captured["config"].credential_dir, credential_dir)
        self.assertIsNotNone(captured["event_logger"])

    def test_visualize_command_writes_litegraph_json(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            run_state_path = tmp_path / "run.json"
            output_path = tmp_path / "graph.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            run_state_path.write_text(
                json.dumps(
                    {
                        "status": "completed",
                        "current_node": "end",
                        "node_results": {"end": {"status": "completed"}},
                    }
                ),
                encoding="utf-8",
            )

            exit_code = main(
                [
                    "visualize",
                    str(workflow_path),
                    "--run-state",
                    str(run_state_path),
                    "-o",
                    str(output_path),
                ]
            )

            graph = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertEqual(graph["version"], "skill2workflow-litegraph-0.1.0")
        self.assertEqual(graph["nodes"][-1]["properties"]["run_status"], "completed")

    def test_control_plane_commands_publish_list_and_run_published_workflow(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            with redirect_stdout(StringIO()):
                publish_exit = main(["publish", str(workflow_path), "--state-dir", str(state_dir)])
                workflows_exit = main(["workflows", "--state-dir", str(state_dir)])
                run_exit = main(
                    [
                        "run-published",
                        "workflow_demo",
                        "--version",
                        "0.1.0",
                        "--state-dir",
                        str(state_dir),
                    ]
                )

            from skill2workflow.control_plane import LocalControlPlane

            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow_records = control.list_workflows()
            run_summary = control.list_runs()[0]

        self.assertEqual(publish_exit, 0)
        self.assertEqual(workflows_exit, 0)
        self.assertEqual(run_exit, 0)
        self.assertEqual(workflow_records[0]["workflow_id"], "workflow_demo")
        self.assertEqual(workflow_records[0]["status"], "published")
        self.assertEqual(run_summary["workflow_version"], "0.1.0")

    def test_workflows_command_supports_bounded_redacted_inventory_window(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            first_path = root / "workflow-v1.json"
            second = _workflow()
            second["workflow"]["version"] = "0.2.0"
            second["nodes"][0]["title"] = "private workflow title"
            second_path = root / "workflow-v2.json"
            first_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            second_path.write_text(json.dumps(second), encoding="utf-8")

            self.assert_cli("publish", first_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli("publish", second_path, "--state-dir", state_dir, "--storage", "sqlite")

            reply = self.assert_cli("workflows", "--state-dir", state_dir, "--storage", "sqlite", "--limit", "1")

        inventory = json.loads(reply.stdout)
        self.assertEqual(
            inventory["schema_version"],
            "skill2workflow-workflow-inventory-0.1.0",
        )
        self.assertEqual(inventory["summary"]["total"], 2)
        self.assertEqual(inventory["window"], {
            "max_items": 1,
            "total": 2,
            "returned": 1,
            "truncated": True,
        })
        self.assertEqual(inventory["versions"][0]["version"], "0.2.0")
        self.assertEqual(
            set(inventory["versions"][0]),
            {"workflow_id", "version", "status", "aliases", "checksum"},
        )
        self.assertNotIn("private workflow title", reply.stdout)

    def test_workflows_command_rejects_invalid_bounded_inventory_limit(self):
        with TemporaryDirectory() as tmp:
            reply = self.assert_cli("workflows", "--state-dir", Path(tmp) / "state", "--limit", "101", status=1)

        self.assertEqual(reply.stderr.strip(), "max_items must be a positive bounded integer")

    def test_trigger_command_starts_published_workflow_with_input_metadata(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            input_path = tmp_path / "trigger-input.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            input_path.write_text(json.dumps({"customer_id": "customer_123"}), encoding="utf-8")

            self.assert_cli("publish", workflow_path, "--state-dir", state_dir)
            trigger_reply = self.assert_cli(
                "trigger", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--source", "local-cli", "--idempotency-key", "demo-1", "--input", input_path,
            )
            result = json.loads(trigger_reply.stdout)
            detail_reply = self.assert_cli("control-run", result["run_id"], "--state-dir", state_dir)

            from skill2workflow.control_plane import LocalControlPlane

            detail = json.loads(detail_reply.stdout)
            audit_events = LocalControlPlane(state_dir, storage="sqlite").list_audit_events(run_id=result["run_id"])

        self.assertTrue(result["trigger_id"].startswith("trigger_"))
        self.assertEqual(result["workflow_id"], "workflow_demo")
        self.assertEqual(result["workflow_version"], "0.1.0")
        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(result["source"], "local-cli")
        self.assertEqual(result["idempotency_key"], "demo-1")
        self.assertEqual(result["input_keys"], ["customer_id"])
        self.assertEqual(detail["context"]["input"], {"customer_id": "customer_123"})
        self.assertEqual(detail["context"]["trigger"]["trigger_id"], result["trigger_id"])
        self.assertEqual(detail["context"]["trigger"]["source"], "local-cli")
        self.assertEqual([event["type"] for event in audit_events], ["run_started", "node_completed", "run_completed"])
        self.assertEqual(audit_events[0]["trigger_id"], result["trigger_id"])
        self.assertNotIn("input", audit_events[0])

    def test_trigger_command_maps_input_into_http_connector_body(self):
        server = _CliConnectorTestServer()

        try:
            with TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                workflow_path = tmp_path / "mapped-workflow.json"
                input_path = tmp_path / "trigger-input.json"
                state_dir = tmp_path / "state"
                workflow_path.write_text(json.dumps(_mapped_connector_workflow(server.url)), encoding="utf-8")
                input_path.write_text(json.dumps({"customer_id": "customer_123"}), encoding="utf-8")

                self.assert_cli("publish", workflow_path, "--state-dir", state_dir)
                trigger_reply = self.assert_cli(
                    "trigger", "workflow_mapped_connector", "--version", "0.1.0", "--state-dir", state_dir,
                    "--source", "local-cli", "--input", input_path,
                )

                result = json.loads(trigger_reply.stdout)
        finally:
            server.close()

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(
            server.requests[0]["body"],
            {
                "source": "skill2workflow",
                "customer_id": "customer_123",
            },
        )

    def test_trigger_command_rejects_non_object_input_json(self):
        with TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "trigger-input.json"
            input_path.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")

            reply = self.assert_cli(
                "trigger", "workflow_demo", "--version", "0.1.0", "--input", input_path, status=1,
            )

        self.assertEqual(reply.stdout, "")
        self.assertIn("trigger input must be a JSON object", reply.stderr)

    def test_trigger_command_rejects_oversized_input_before_opening_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "trigger-input.json"
            state_dir = root / "state"
            input_path.write_text(
                json.dumps({"payload": "x" * MAX_TRIGGER_INPUT_BYTES}),
                encoding="utf-8",
            )
            reply = self.assert_cli(
                "trigger", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--input", input_path, status=1,
            )
            self.assertFalse(state_dir.exists())

        self.assertIn("trigger input exceeds", reply.stderr)

    def test_validate_command_rejects_oversized_json_without_traceback(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "oversized-workflow.json"
            workflow_path.write_text(
                json.dumps({"payload": "x" * MAX_CLI_JSON_DOCUMENT_BYTES}),
                encoding="utf-8",
            )

            with patch("pathlib.Path.open") as open_file:
                reply = self.assert_cli("validate", workflow_path, status=1)
            open_file.assert_not_called()

        self.assertEqual(reply.stdout, "")
        self.assertIn(
            f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes",
            reply.stderr,
        )
        self.assertNotIn("Traceback", reply.stderr)

    def test_validate_command_rejects_json_that_grows_after_size_check(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "growing-workflow.json"
            workflow_path.write_text("{}", encoding="utf-8")
            original_stat = Path.stat

            def stat_then_grow(path, *args, **kwargs):
                details = original_stat(path, *args, **kwargs)
                if path == workflow_path:
                    workflow_path.write_bytes(b"{}" + b"x" * MAX_CLI_JSON_DOCUMENT_BYTES)
                return details

            with patch("pathlib.Path.stat", new=stat_then_grow):
                reply = self.assert_cli("validate", workflow_path, status=1)

        self.assertEqual(reply.stdout, "")
        self.assertIn(
            f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes",
            reply.stderr,
        )
        self.assertNotIn("Traceback", reply.stderr)

    def test_validate_command_rejects_non_object_json_without_traceback(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "non-object-workflow.json"
            workflow_path.write_text(json.dumps(["not", "a", "workflow"]), encoding="utf-8")

            reply = self.assert_cli("validate", workflow_path, status=1)

        self.assertEqual(reply.stdout, "")
        self.assertIn("workflow document must be a JSON object", reply.stderr)
        self.assertNotIn("Traceback", reply.stderr)

    def test_validate_json_non_object_roots_keep_structured_refusal_and_input(self):
        expected = {
            "valid": False,
            "schema_version": None,
            "notices": [],
            "errors": [{
                "code": "workflow_not_object",
                "message": "workflow document must be a JSON object",
                "path": [],
                "severity": "error",
            }],
        }
        for value in ([], ["private-root-canary"], None, "private-root-canary", True, 42, 1.5):
            for format_name in ("json", "text"):
                with self.subTest(value=value, format=format_name), TemporaryDirectory() as tmp:
                    workflow_path = Path(tmp) / "workflow.json"
                    original = json.dumps(value).encode("utf-8")
                    workflow_path.write_bytes(original)
                    stdout, stderr = StringIO(), StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        status = main(["validate", str(workflow_path), "--format", format_name])
                    self.assertEqual(status, 1)
                    if format_name == "json":
                        self.assertEqual(json.loads(stdout.getvalue()), expected)
                        self.assertEqual(stderr.getvalue(), "")
                    else:
                        self.assertEqual(stdout.getvalue(), "")
                        self.assertEqual(stderr.getvalue(), expected["errors"][0]["message"] + "\n")
                    self.assertNotIn("private-root-canary", stdout.getvalue() + stderr.getvalue())
                    self.assertEqual(workflow_path.read_bytes(), original)
                    self.assertEqual(list(Path(tmp).iterdir()), [workflow_path])

    def test_validate_json_object_reports_preserve_schema_and_validator_results(self):
        from skill2workflow.compiler import validate_workflow_structured, validate_workflow_notices
        unsupported = _workflow()
        unsupported["schema_version"] = "unsupported"
        for workflow in (_workflow(), {}, unsupported):
            with self.subTest(schema=workflow.get("schema_version")), TemporaryDirectory() as tmp:
                source = Path(tmp) / "workflow.json"
                source.write_text(json.dumps(workflow), encoding="utf-8")
                stdout, stderr = StringIO(), StringIO()
                errors = validate_workflow_structured(workflow)
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    status = main(["validate", str(source), "--format", "json"])
                self.assertEqual(status, 1 if errors else 0)
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(json.loads(stdout.getvalue()), {
                    "valid": not errors,
                    "schema_version": workflow.get("schema_version"),
                    "errors": errors,
                    "notices": validate_workflow_notices(workflow),
                })

    def test_schedule_commands_add_list_and_run_due(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            schedule_path = tmp_path / "schedule.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            schedule_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-schedule-0.1.0",
                        "schedule": {
                            "id": "schedule_daily_report",
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "run_at": "2026-07-06T00:00:00Z",
                        },
                        "trigger": {"input": {"customer_id": "customer_123"}},
                    }
                ),
                encoding="utf-8",
            )

            with redirect_stdout(StringIO()):
                publish_exit = main(["publish", str(workflow_path), "--state-dir", str(state_dir)])
                add_exit = main(["schedule-add", str(schedule_path), "--state-dir", str(state_dir)])
            schedules_reply = self.assert_cli("schedules", "--state-dir", state_dir)
            run_due_reply = self.assert_cli(
                "schedule-run-due", "--state-dir", state_dir, "--now", "2026-07-06T00:00:00Z",
            )
            result = json.loads(run_due_reply.stdout)
            schedules = json.loads(schedules_reply.stdout)

            from skill2workflow.control_plane import LocalControlPlane

            control = LocalControlPlane(state_dir, storage="sqlite")
            detail = control.get_run(result["runs"][0]["run_id"])
            audit_events = control.list_audit_events(run_id=result["runs"][0]["run_id"])

        self.assertEqual(publish_exit, 0)
        self.assertEqual(add_exit, 0)
        self.assertEqual(schedules[0]["schedule"]["id"], "schedule_daily_report")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["runs"][0]["schedule_id"], "schedule_daily_report")
        self.assertEqual(result["runs"][0]["source"], "local-schedule:schedule_daily_report")
        self.assertEqual(detail["context"]["input"], {"customer_id": "customer_123"})
        self.assertEqual(audit_events[0]["trigger_source"], "local-schedule:schedule_daily_report")
        self.assertNotIn("input", audit_events[0])

    def test_schedule_list_command_supports_bounded_compact_window(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            definitions = []
            for schedule_id, run_at in (
                ("schedule_old", "2026-07-06T00:00:00Z"),
                ("schedule_new", "2026-07-07T00:00:00Z"),
            ):
                path = root / f"{schedule_id}.json"
                path.write_text(
                    json.dumps(
                        {
                            "schema_version": "skill2workflow-schedule-0.1.0",
                            "schedule": {
                                "id": schedule_id,
                                "workflow_id": "workflow_demo",
                                "version": "0.1.0",
                                "run_at": run_at,
                            },
                            "trigger": {"input": {"private": "not-in-bounded-output"}},
                        }
                    ),
                    encoding="utf-8",
                )
                definitions.append(path)
            with redirect_stdout(StringIO()):
                for definition in definitions:
                    self.assertEqual(
                        main(["schedule-add", str(definition), "--state-dir", str(state_dir)]),
                        0,
                    )
            reply = self.assert_cli("schedules", "--state-dir", state_dir, "--limit", "1")

        inventory = json.loads(reply.stdout)
        self.assertEqual(inventory["schema_version"], "skill2workflow-local-schedule-list-0.1.0")
        self.assertEqual(inventory["window"]["total"], 2)
        self.assertEqual(inventory["schedules"][0]["schedule_id"], "schedule_new")
        self.assertNotIn("not-in-bounded-output", reply.stdout)

    def test_schedule_run_due_command_supports_bounded_batch_budget(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            workflow_path = root / "workflow.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    main(["publish", str(workflow_path), "--state-dir", str(state_dir)]),
                    0,
                )
                for schedule_id in ("schedule_a", "schedule_b"):
                    schedule_path = root / f"{schedule_id}.json"
                    schedule_path.write_text(
                        json.dumps(
                            {
                                "schema_version": "skill2workflow-schedule-0.1.0",
                                "schedule": {
                                    "id": schedule_id,
                                    "workflow_id": "workflow_demo",
                                    "version": "0.1.0",
                                    "run_at": "2026-07-06T00:00:00Z",
                                },
                                "trigger": {"input": {"private": schedule_id}},
                            }
                        ),
                        encoding="utf-8",
                    )
                    self.assertEqual(
                        main(["schedule-add", str(schedule_path), "--state-dir", str(state_dir)]),
                        0,
                    )

            reply = self.assert_cli(
                "schedule-run-due", "--state-dir", state_dir, "--now", "2026-07-06T00:00:00Z",
                "--max-items", "1",
            )

        result = json.loads(reply.stdout)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["window"], {
            "max_items": 1,
            "processed": 1,
            "budget_exhausted": True,
        })
        self.assertEqual(result["runs"][0]["schedule_id"], "schedule_a")

    def test_schedule_commands_support_sqlite_recurring_definitions_and_dispatch_records(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            schedule_path = root / "recurring.json"
            state_dir = root / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            schedule_path.write_text(
                json.dumps(
                    {
                        "schema_version": "skill2workflow-schedule-0.2.0",
                        "schedule": {
                            "id": "schedule_recurring_cli",
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "starts_at": "2026-08-11T00:00:00Z",
                            "interval_seconds": 60,
                            "missed_run_policy": "latest",
                        },
                        "trigger": {"input": {}},
                    }
                ),
                encoding="utf-8",
            )
            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli("schedule-add", schedule_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli(
                "schedule-disable", "schedule_recurring_cli", "--state-dir", state_dir, "--storage", "sqlite",
            )
            self.assert_cli(
                "schedule-enable", "schedule_recurring_cli", "--state-dir", state_dir, "--storage", "sqlite",
            )
            self.assert_cli(
                "schedule-run-due", "--state-dir", state_dir, "--storage", "sqlite",
                "--now", "2026-08-11T00:00:00Z",
            )
            dispatch_reply = self.assert_cli(
                "schedule-dispatches", "--state-dir", state_dir, "--storage", "sqlite",
                "--schedule-id", "schedule_recurring_cli",
            )

        dispatches = json.loads(dispatch_reply.stdout)
        self.assertEqual(len(dispatches), 1)
        self.assertEqual(dispatches[0]["status"], "completed")
        self.assertNotIn("input", dispatches[0])

    def test_webhook_server_command_wires_local_control_plane(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            captured = {}

            def fake_server(host, port, control_plane, once=False):
                captured["host"] = host
                captured["port"] = port
                captured["state_dir"] = control_plane.state_dir
                captured["once"] = once

            with patch("skill2workflow.cli.serve_webhook_requests", side_effect=fake_server):
                self.assert_cli(
                    "webhook-server", "--host", "127.0.0.1", "--port", "0", "--state-dir", state_dir,
                    "--storage", "sqlite", "--once",
                )

        self.assertEqual(captured["host"], "127.0.0.1")
        self.assertEqual(captured["port"], 0)
        self.assertEqual(captured["state_dir"], state_dir)
        self.assertEqual(captured["once"], True)

    def test_run_published_command_can_use_sqlite_storage(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            with redirect_stdout(StringIO()):
                publish_exit = main(["publish", str(workflow_path), "--state-dir", str(state_dir)])
                run_exit = main(
                    [
                        "run-published",
                        "workflow_demo",
                        "--version",
                        "0.1.0",
                        "--state-dir",
                        str(state_dir),
                        "--storage",
                        "sqlite",
                    ]
                )
                runs_exit = main(["runs", "--state-dir", str(state_dir), "--storage", "sqlite"])

            from skill2workflow.control_plane import LocalControlPlane

            run_summary = LocalControlPlane(state_dir, storage="sqlite").list_runs()[0]
            db_exists = (state_dir / "state.sqlite3").exists()

        self.assertEqual(publish_exit, 0)
        self.assertEqual(run_exit, 0)
        self.assertEqual(runs_exit, 0)
        self.assertEqual(run_summary["workflow_id"], "workflow_demo")
        self.assertTrue(db_exists)

    def test_control_plane_commands_can_use_sqlite_storage(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            workflows_reply = self.assert_cli("workflows", "--state-dir", state_dir, "--storage", "sqlite")
            workflow_reply = self.assert_cli(
                "workflow", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--storage", "sqlite",
            )
            self.assert_cli(
                "deprecate", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--storage", "sqlite",
            )
            audit_reply = self.assert_cli("audit", "--state-dir", state_dir, "--storage", "sqlite")

            workflow_records = json.loads(workflows_reply.stdout)
            workflow_detail = json.loads(workflow_reply.stdout)
            audit_events = json.loads(audit_reply.stdout)
            control_db_exists = (state_dir / "state.sqlite3").exists()

        self.assertEqual(workflow_records[0]["workflow_id"], "workflow_demo")
        self.assertEqual(workflow_detail["workflow"]["id"], "workflow_demo")
        self.assertEqual([event["type"] for event in audit_events], ["workflow_published", "workflow_deprecated"])
        self.assertTrue(control_db_exists)

    def test_promote_command_assigns_alias_and_trigger_resolves_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            first_path = root / "workflow-v1.json"
            second_path = root / "workflow-v2.json"
            first_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            second = _workflow()
            second["workflow"]["version"] = "0.2.0"
            second_path.write_text(json.dumps(second), encoding="utf-8")

            self.assert_cli("publish", first_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli("publish", second_path, "--state-dir", state_dir, "--storage", "sqlite")

            promote_reply = self.assert_cli(
                "promote", "workflow_demo", "--version", "0.1.0", "--alias", "production",
                "--state-dir", state_dir, "--storage", "sqlite",
            )
            trigger_reply = self.assert_cli(
                "trigger", "workflow_demo", "--version", "production",
                "--idempotency-key", "cli-production-001", "--state-dir", state_dir, "--storage", "sqlite",
            )

        self.assertEqual(json.loads(promote_reply.stdout)["aliases"], ["production"])
        self.assertEqual(json.loads(trigger_reply.stdout)["workflow_version"], "0.1.0")

    def test_workflow_artifacts_command_reports_bounded_consistency_without_values(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            workflow_path = root / "workflow.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            report_reply = self.assert_cli("workflow-artifacts", "--state-dir", state_dir, "--storage", "sqlite")

        report = json.loads(report_reply.stdout)
        self.assertEqual(
            report["schema_version"],
            "skill2workflow-workflow-artifact-report-0.1.0",
        )
        self.assertEqual(report["status"], "clean")
        self.assertNotIn("Start", report_reply.stdout)
        self.assertNotIn("Sensitive", report_reply.stdout)

    def test_audit_consistency_command_reports_run_evidence_without_values(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            workflow_path = root / "workflow.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli(
                "run-published", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--storage", "sqlite",
            )

            reply = self.assert_cli("audit-consistency", "--state-dir", state_dir, "--storage", "sqlite")

        report = json.loads(reply.stdout)
        self.assertEqual(
            report["schema_version"],
            "skill2workflow-run-audit-report-0.1.0",
        )
        self.assertEqual(report["status"], "clean")
        self.assertNotIn("Start", reply.stdout)

    def test_workflow_diff_and_expected_promotion_version_are_safe_cli_contracts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            first_path = root / "workflow-v1.json"
            second_path = root / "workflow-v2.json"
            first_path.write_text(json.dumps(_workflow()), encoding="utf-8")
            second = _workflow()
            second["workflow"]["version"] = "0.2.0"
            second["nodes"][0]["title"] = "Sensitive customer instruction"
            second_path.write_text(json.dumps(second), encoding="utf-8")

            self.assert_cli("publish", first_path, "--state-dir", state_dir, "--storage", "sqlite")
            self.assert_cli("publish", second_path, "--state-dir", state_dir, "--storage", "sqlite")

            diff_reply = self.assert_cli(
                "workflow-diff", "workflow_demo", "--from-version", "0.1.0", "--to-version", "0.2.0",
                "--state-dir", state_dir, "--storage", "sqlite",
            )
            with redirect_stdout(StringIO()):
                first_promote_exit = main(
                    [
                        "promote",
                        "workflow_demo",
                        "--version",
                        "0.1.0",
                        "--state-dir",
                        str(state_dir),
                        "--storage",
                        "sqlite",
                    ]
                )
                second_promote_exit = main(
                    [
                        "promote",
                        "workflow_demo",
                        "--version",
                        "0.2.0",
                        "--expected-current-version",
                        "0.1.0",
                        "--state-dir",
                        str(state_dir),
                        "--storage",
                        "sqlite",
                    ]
                )
            stale_reply = self.assert_cli(
                "promote", "workflow_demo", "--version", "0.1.0", "--expected-current-version", "0.1.0",
                "--state-dir", state_dir, "--storage", "sqlite", status=1,
            )

        diff = json.loads(diff_reply.stdout)
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["changes"]["nodes"]["changed"], ["start"])
        self.assertNotIn("Sensitive customer instruction", diff_reply.stdout)
        self.assertEqual(first_promote_exit, 0)
        self.assertEqual(second_promote_exit, 0)
        self.assertIn("workflow alias precondition failed", stale_reply.stderr)

    def test_published_run_resume_detail_and_audit_filters(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "approval-workflow.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_approval_workflow()), encoding="utf-8")

            self.assert_cli("publish", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            run_reply = self.assert_cli(
                "run-published", "workflow_demo", "--version", "0.1.0", "--state-dir", state_dir,
                "--storage", "sqlite",
            )
            run_state = json.loads(run_reply.stdout)
            resume_reply = self.assert_cli(
                "resume-published", run_state["run_id"], "--state-dir", state_dir, "--storage", "sqlite",
            )
            runs_reply = self.assert_cli("control-runs", "--state-dir", state_dir, "--storage", "sqlite")
            detail_reply = self.assert_cli(
                "control-run", run_state["run_id"], "--state-dir", state_dir, "--storage", "sqlite",
            )
            audit_reply = self.assert_cli(
                "audit", "--state-dir", state_dir, "--storage", "sqlite", "--run-id", run_state["run_id"],
                "--event-type", "run_completed",
            )

            resumed = json.loads(resume_reply.stdout)
            run_summaries = json.loads(runs_reply.stdout)
            detail = json.loads(detail_reply.stdout)
            audit_events = json.loads(audit_reply.stdout)

        self.assertEqual(run_state["status"], "waiting")
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(run_summaries[0]["run_id"], run_state["run_id"])
        self.assertEqual(detail["status"], "completed")
        self.assertEqual([event["type"] for event in audit_events], ["run_completed"])
        self.assertEqual(audit_events[0]["run_id"], run_state["run_id"])

    def test_local_run_commands_support_bounded_windows_for_json_and_sqlite(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            for storage in ("json", "sqlite"):
                state_dir = root / storage
                self.assert_cli("run", workflow_path, "--state-dir", state_dir, "--storage", storage)
                self.assert_cli("run", workflow_path, "--state-dir", state_dir, "--storage", storage)
                runs_reply = self.assert_cli(
                    "runs", "--state-dir", state_dir, "--storage", storage, "--limit", "1",
                )
                control_runs_reply = self.assert_cli(
                    "control-runs", "--state-dir", state_dir, "--storage", storage, "--limit", "1",
                )

                self.assertEqual(len(json.loads(runs_reply.stdout)), 1)
                self.assertEqual(len(json.loads(control_runs_reply.stdout)), 1)

    def test_local_run_commands_reject_invalid_limit_without_traceback(self):
        with TemporaryDirectory() as tmp:
            reply = self.assert_cli("runs", "--state-dir", Path(tmp) / "state", "--limit", "0", status=1)

        self.assertEqual(reply.stderr, "run list limit must be an integer from 1 through 1000\n")

    def test_audit_command_supports_bounded_tail_after_filters(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            from skill2workflow.control_plane import LocalControlPlane

            control = LocalControlPlane(state_dir, storage="sqlite")
            for index, event_type in enumerate(
                ("run_started", "connector_started", "connector_failed", "run_completed")
            ):
                control.store.append_audit(
                    {
                        "type": event_type,
                        "workflow_id": "workflow_audit",
                        "workflow_version": "0.1.0",
                        "run_id": "run_audit",
                        "timestamp": f"2026-08-14T00:00:{index:02d}Z",
                    }
                )
            reply = self.assert_cli(
                "audit", "--state-dir", state_dir, "--storage", "sqlite", "--run-id", "run_audit",
                "--limit", "2",
            )

        self.assertEqual(
            [event["type"] for event in json.loads(reply.stdout)],
            ["connector_failed", "run_completed"],
        )

    def test_audit_command_rejects_unbounded_limit_without_traceback(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            reply = self.assert_cli(
                "audit", "--state-dir", state_dir, "--storage", "sqlite", "--limit", "1001", status=1,
            )

        self.assertEqual(reply.stderr, "audit event limit must be an integer from 1 to 1000\n")

    def test_control_snapshot_command_writes_operator_snapshot(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            state_dir = tmp_path / "state"
            output_path = tmp_path / "snapshot.json"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            with redirect_stdout(StringIO()):
                publish_exit = main(["publish", str(workflow_path), "--state-dir", str(state_dir)])
                run_exit = main(
                    [
                        "run-published",
                        "workflow_demo",
                        "--version",
                        "0.1.0",
                        "--state-dir",
                        str(state_dir),
                    ]
                )
                snapshot_exit = main(
                    [
                        "control-snapshot",
                        "--state-dir",
                        str(state_dir),
                        "-o",
                        str(output_path),
                    ]
                )

            snapshot = json.loads(output_path.read_text(encoding="utf-8"))
            output_mode = output_path.stat().st_mode & 0o777

        self.assertEqual(publish_exit, 0)
        self.assertEqual(run_exit, 0)
        self.assertEqual(snapshot_exit, 0)
        self.assertEqual(snapshot["schema_version"], "skill2workflow-control-snapshot-0.1.0")
        self.assertEqual(snapshot["summary"]["workflow_count"], 1)
        self.assertEqual(snapshot["summary"]["run_count"], 1)
        self.assertEqual(snapshot["workflows"][0]["workflow_id"], "workflow_demo")
        self.assertEqual(snapshot["runs"][0]["workflow_id"], "workflow_demo")
        self.assertIn("run_completed", {event["type"] for event in snapshot["audit_events"]})
        self.assertEqual(output_mode, 0o600)

    def test_control_snapshot_command_accepts_bounded_offline_window(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            first = root / "first.json"
            second = root / "second.json"
            first.write_text(json.dumps(_workflow()), encoding="utf-8")
            second_workflow = _workflow()
            second_workflow["workflow"]["version"] = "0.2.0"
            second.write_text(json.dumps(second_workflow), encoding="utf-8")
            self.assert_cli("publish", first, "--state-dir", state_dir)
            self.assert_cli("publish", second, "--state-dir", state_dir)
            reply = self.assert_cli("control-snapshot", "--state-dir", state_dir, "--max-items", "1")

        snapshot = json.loads(reply.stdout)
        self.assertEqual(snapshot["window"]["max_items"], 1)
        self.assertEqual(len(snapshot["workflows"]), 1)
        self.assertEqual(snapshot["window"]["workflows"]["truncated"], True)

    def test_control_snapshot_command_rejects_max_items_for_live_service(self):
        reply = self.assert_cli(
            "control-snapshot", "--service-url", "https://workflow.example.test",
            "--auth-token-file", "/private/ingress.token", "--max-items", "1", status=1,
        )

        self.assertEqual(reply.stderr, "--max-items is only valid for offline snapshots\n")

    def test_control_snapshot_command_fetches_live_service_without_printing_token(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            token_file = root / "ingress.token"
            output_path = root / "live-snapshot.json"
            token_file.write_text("t" * 48, encoding="utf-8")
            token_file.chmod(0o600)
            snapshot = {
                "schema_version": "skill2workflow-control-snapshot-0.1.0",
                "window": {"max_items": 100},
            }

            with patch(
                "skill2workflow.cli.fetch_live_control_snapshot",
                return_value=snapshot,
            ) as fetch:
                exit_code = main(
                    [
                        "control-snapshot",
                        "--service-url",
                        "https://workflow.example.test",
                        "--auth-token-file",
                        str(token_file),
                        "-o",
                        str(output_path),
                    ]
                )
                fetched_call = fetch.call_args
            written_snapshot = json.loads(output_path.read_text(encoding="utf-8"))
            written_mode = output_path.stat().st_mode & 0o777

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            fetched_call.args,
            ("https://workflow.example.test", token_file),
        )
        self.assertEqual(written_snapshot, snapshot)
        self.assertEqual(written_mode, 0o600)

    def test_systemd_unit_command_writes_a_redacted_hardened_unit(self):
        from skill2workflow.service_bootstrap import initialize_service_workspace

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialized = initialize_service_workspace(
                root / "workspace",
                token_factory=lambda: "t" * 48,
            )
            executable = root / "bin" / "skill2workflow"
            executable.parent.mkdir()
            executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable.chmod(0o700)
            output = root / "skill2workflow.service"

            reply = self.assert_cli(
                "systemd-unit", "--config", initialized["config_file"], "--output", output,
                "--service-user", "workflow", "--executable", executable,
            )

            result = json.loads(reply.stdout)
            content = output.read_text(encoding="utf-8")

        self.assertEqual(reply.stderr, "")
        self.assertEqual(result["status"], "written")
        self.assertEqual(result["unit_name"], "skill2workflow.service")
        self.assertIn("ExecStart=", content)
        self.assertIn("ProtectSystem=strict", content)
        self.assertNotIn("t" * 48, reply.stdout)
        self.assertNotIn("t" * 48, content)

    def test_run_and_list_runs_can_use_sqlite_storage(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            state_dir = tmp_path / "state"
            workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

            run_reply = self.assert_cli("run", workflow_path, "--state-dir", state_dir, "--storage", "sqlite")
            runs_reply = self.assert_cli("runs", "--state-dir", state_dir, "--storage", "sqlite")

            run_state = json.loads(run_reply.stdout)
            run_summaries = json.loads(runs_reply.stdout)
            db_exists = (state_dir / "state.sqlite3").exists()

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(run_summaries[0]["run_id"], run_state["run_id"])
        self.assertEqual(run_summaries[0]["status"], "completed")
        self.assertTrue(db_exists)

    def test_run_command_uses_local_credential_file_without_printing_secret(self):
        server = _CliConnectorTestServer()

        try:
            with TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                workflow_path = tmp_path / "credential-workflow.json"
                credentials_path = tmp_path / "credentials.json"
                state_dir = tmp_path / "state"
                workflow_path.write_text(json.dumps(_credential_workflow(server.url)), encoding="utf-8")
                credentials_path.write_text(
                    json.dumps({"credentials": {"demo_api_token": "secret-token"}}),
                    encoding="utf-8",
                )

                reply = self.assert_cli(
                    "run", workflow_path, "--state-dir", state_dir, "--credential-file", credentials_path,
                )

                run_state = json.loads(reply.stdout)
        finally:
            server.close()

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(server.requests[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertNotIn("secret-token", reply.stdout)

    def test_validate_command_can_emit_structured_json_errors(self):
        with TemporaryDirectory() as tmp:
            workflow_path = Path(tmp) / "workflow.json"
            invalid = _workflow()
            invalid["edges"][0]["to"] = "missing"
            workflow_path.write_text(json.dumps(invalid), encoding="utf-8")

            reply = self.assert_cli("validate", workflow_path, "--format", "json", status=1)

        payload = json.loads(reply.stdout)

        self.assertEqual(reply.stderr, "")
        self.assertEqual(payload["valid"], False)
        self.assertEqual(payload["schema_version"], "0.1.0")
        self.assertIn("errors", payload)
        self.assertTrue(any(error["code"] == "edge_target_missing" for error in payload["errors"]))

    def test_write_back_command_writes_edited_workflow_dsl(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            workflow_path = tmp_path / "workflow.json"
            graph_path = tmp_path / "graph.json"
            output_path = tmp_path / "edited-workflow.json"
            workflow = _workflow()
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")

            from skill2workflow.visualizer import workflow_to_litegraph

            graph = workflow_to_litegraph(workflow)
            graph["nodes"][0]["title"] = "Edited Start"
            graph["nodes"][0]["properties"]["description"] = "Edited entry point."
            graph_path.write_text(json.dumps(graph), encoding="utf-8")

            reply = self.assert_cli("write-back", workflow_path, graph_path, "-o", output_path)

            edited = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(reply.stdout, "")
        self.assertEqual(edited["nodes"][0]["title"], "Edited Start")
        self.assertEqual(edited["nodes"][0]["description"], "Edited entry point.")
        self.assertEqual(edited["edges"], workflow["edges"])

    def test_bundle_commands_create_and_verify_a_portable_artifact(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow_path = root / "workflow.json"
            bundle_path = root / "workflow.s2w"
            workflow_path.write_text(json.dumps(_approval_workflow()), encoding="utf-8")
            created_reply = self.assert_cli("bundle-create", workflow_path, "--output", bundle_path)
            verified_reply = self.assert_cli("bundle-verify", bundle_path)

        self.assertTrue(json.loads(created_reply.stdout)["valid"])
        self.assertTrue(json.loads(verified_reply.stdout)["valid"])

    def test_bundle_publish_verifies_and_publishes_to_local_control_plane(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            bundle_path = self.make_bundle(root, _approval_workflow())
            published_reply = self.assert_cli(
                "bundle-publish", bundle_path, "--state-dir", state_dir, "--storage", "sqlite",
            )

        result = json.loads(published_reply.stdout)
        self.assertEqual(result["workflow_id"], "workflow_demo")
        self.assertEqual(result["version"], "0.1.0")
        self.assertEqual(result["status"], "published")
        self.assertNotIn("Review", published_reply.stdout)

    def test_bundle_publish_rejects_different_document_for_immutable_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            changed = _approval_workflow()
            changed["nodes"][0]["title"] = "Changed"
            first_bundle = self.make_bundle(root, _approval_workflow(), name="first")
            self.assert_cli("bundle-publish", first_bundle, "--state-dir", state_dir, "--storage", "sqlite")
            second_bundle = self.make_bundle(root, changed, name="second")
            reply = self.assert_cli(
                "bundle-publish", second_bundle, "--state-dir", state_dir, "--storage", "sqlite", status=1,
            )

        self.assertIn("immutable", reply.stderr)

    def test_bundle_diff_is_read_only_and_value_free(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = _approval_workflow()
            second = _approval_workflow()
            second["nodes"][0]["description"] = "private-value"
            first_bundle = self.make_bundle(root, first, name="first")
            second_bundle = self.make_bundle(root, second, name="second")
            reply = self.assert_cli("bundle-diff", first_bundle, second_bundle)

        report = json.loads(reply.stdout)
        self.assertTrue(report["changed"])
        self.assertNotIn("private-value", reply.stdout)
        self.assertEqual(report["changes"]["nodes"]["changed"], ["start"])

    def test_bundle_run_verifies_before_using_the_normal_executor(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "input.json"
            state_dir = root / "state"
            input_path.write_text(json.dumps({"customer_id": "customer_123"}), encoding="utf-8")
            bundle_path = self.make_bundle(root, _workflow())
            reply = self.assert_cli(
                "bundle-run", bundle_path, "--state-dir", state_dir, "--storage", "sqlite",
                "--input", input_path,
            )
            self.assertTrue((state_dir / "state.sqlite3").is_file())

        result = json.loads(reply.stdout)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["workflow_id"], "workflow_demo")
        self.assertEqual(result["context"]["input"], {"customer_id": "customer_123"})
        bundle_context = result["context"]["bundle_run"]
        self.assertEqual(
            set(bundle_context),
            {"bundle_verified", "side_effects_authorized", "bundle_sha256"},
        )
        self.assertTrue(bundle_context["bundle_verified"])
        self.assertFalse(bundle_context["side_effects_authorized"])
        self.assertRegex(
            bundle_context["bundle_sha256"],
            r"^[0-9a-f]{64}$",
        )

    def test_bundle_run_summary_is_value_free_and_preserves_run_evidence(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            bundle_path = self.make_bundle(root, _workflow())
            reply = self.assert_cli("bundle-run", bundle_path, "--summary", "--state-dir", state_dir)

        summary = json.loads(reply.stdout)
        self.assertEqual(
            set(summary),
            {
                "schema_version",
                "run_id",
                "workflow_id",
                "workflow_version",
                "status",
                "current_node",
                "event_count",
                "node_result_count",
                "bundle_run",
            },
        )
        self.assertEqual(
            summary["schema_version"],
            "skill2workflow-workflow-bundle-summary-0.1.0",
        )
        self.assertEqual(summary["status"], "completed")
        self.assertGreater(summary["event_count"], 0)
        self.assertEqual(summary["bundle_run"]["bundle_verified"], True)
        self.assertEqual(summary["bundle_run"]["side_effects_authorized"], False)
        self.assertRegex(summary["bundle_run"]["bundle_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("context", summary)
        self.assertNotIn("node_results", summary)
        self.assertNotIn("workflow", summary)

    def test_bundle_preflight_is_value_free_and_does_not_create_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "input.json"
            input_path.write_text(json.dumps({"customer_id": "private-value"}), encoding="utf-8")
            bundle_path = self.make_bundle(root, _mapped_connector_workflow("https://example.com/task"))
            reply = self.assert_cli("bundle-preflight", bundle_path, "--input", input_path)

        report = json.loads(reply.stdout)
        self.assertTrue(report["ready"])
        self.assertTrue(report["safety"]["side_effect_free"])
        self.assertNotIn("private-value", reply.stdout)

    def test_bundle_run_blocks_unready_input_before_creating_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "input.json"
            state_dir = root / "state"
            input_path.write_text(json.dumps({"other": "private-value"}), encoding="utf-8")
            bundle_path = self.make_bundle(root, _mapped_connector_workflow("https://example.com/task"))
            reply = self.assert_cli(
                "bundle-run", bundle_path, "--input", input_path, "--state-dir", state_dir, status=1,
            )
            self.assertFalse(state_dir.exists())

        report = json.loads(reply.stdout)
        self.assertFalse(report["ready"])
        self.assertNotIn("private-value", reply.stdout)

    def test_bundle_run_requires_explicit_side_effect_consent_before_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "input.json"
            state_dir = root / "state"
            input_path.write_text(json.dumps({"customer_id": "customer_123"}), encoding="utf-8")
            bundle_path = self.make_bundle(root, _mapped_connector_workflow("http://127.0.0.1:9/task"))
            reply = self.assert_cli(
                "bundle-run", bundle_path, "--input", input_path, "--state-dir", state_dir, status=1,
            )
            self.assertFalse(state_dir.exists())

        self.assertIn("--allow-side-effects", reply.stderr)

    def test_bundle_run_json_consent_report_is_value_free_and_stable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "input.json"
            state_dir = root / "state"
            input_path.write_text(
                json.dumps({"customer_id": "private-customer"}), encoding="utf-8"
            )
            bundle_path = self.make_bundle(root, _mapped_connector_workflow("http://127.0.0.1:9/task"))
            reply = self.assert_cli(
                "bundle-run", bundle_path, "--input", input_path, "--format", "json",
                "--state-dir", state_dir, status=1,
            )
            self.assertFalse(state_dir.exists())

        report = json.loads(reply.stdout)
        self.assertEqual(
            set(report),
            {"schema_version", "status", "workflow", "bundle_sha256", "reason", "summary", "safety"},
        )
        self.assertEqual(
            report["schema_version"],
            "skill2workflow-workflow-bundle-run-0.1.0",
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"]["code"], "side_effect_consent_required")
        self.assertEqual(report["reason"]["required_flag"], "--allow-side-effects")
        self.assertEqual(report["summary"]["side_effecting_node_count"], 1)
        self.assertEqual(
            report["safety"],
            {
                "state_created": False,
                "credentials_resolved": False,
                "connector_calls": False,
                "raw_values_included": False,
            },
        )
        self.assertRegex(report["bundle_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("private-customer", reply.stdout)

    def test_bundle_run_executes_connector_only_with_explicit_consent(self):
        server = _CliConnectorTestServer()
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                input_path = root / "input.json"
                state_dir = root / "state"
                input_path.write_text(json.dumps({"customer_id": "customer_123"}), encoding="utf-8")
                bundle_path = self.make_bundle(root, _mapped_connector_workflow(server.url))
                reply = self.assert_cli(
                    "bundle-run", bundle_path, "--input", input_path, "--allow-side-effects",
                    "--state-dir", state_dir,
                )
                result = json.loads(reply.stdout)
        finally:
            server.close()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(server.requests[0]["body"]["customer_id"], "customer_123")
        self.assertEqual(result["context"]["bundle_run"]["side_effects_authorized"], True)
        self.assertRegex(
            result["context"]["bundle_run"]["bundle_sha256"],
            r"^[0-9a-f]{64}$",
        )

    def test_bundle_run_rejects_invalid_bundle_before_creating_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle_path = root / "invalid.s2w"
            state_dir = root / "state"
            bundle_path.write_bytes(b"not a zip")
            reply = self.assert_cli("bundle-run", bundle_path, "--state-dir", state_dir, status=1)
            self.assertFalse(state_dir.exists())

        self.assertIn("verification failed", reply.stderr)

    def test_bundle_verify_maps_invalid_artifact_to_nonzero_without_traceback(self):
        with TemporaryDirectory() as tmp:
            bundle_path = Path(tmp) / "invalid.s2w"
            bundle_path.write_bytes(b"not a zip")
            reply = self.assert_cli("bundle-verify", bundle_path, status=1)

        self.assertEqual(reply.stderr, "")
        report = json.loads(reply.stdout)
        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"][0]["code"], "bundle_unreadable")


def _workflow():
    return linear_workflow('workflow_demo', 'demo')


def _approval_workflow():
    return approval_workflow('workflow_demo', 'demo')


def _credential_workflow(url: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {"id": "workflow_credential", "name": "credential", "version": "0.1.0", "status": "draft"},
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "call_api"},
            {
                "id": "call_api",
                "type": "tool_call",
                "title": "Call API",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "GET",
                        "url": url,
                        "timeout_ms": 2000,
                    },
                    "credentials": [
                        {
                            "target": "header",
                            "name": "Authorization",
                            "handle": "demo_api_token",
                            "prefix": "Bearer ",
                        }
                    ],
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_call", "from": "start", "to": "call_api", "label": "next"},
            {"id": "edge_call_end", "from": "call_api", "to": "end", "label": "next"},
            {"id": "edge_call_failure", "from": "call_api", "to": "failure", "label": "failure"},
        ],
    }


def _mapped_connector_workflow(url: str):
    workflow = _credential_workflow(url)
    workflow["workflow"] = {
        "id": "workflow_mapped_connector",
        "name": "mapped-connector",
        "version": "0.1.0",
        "status": "draft",
    }
    connector = workflow["nodes"][1]["connector"]
    connector.pop("credentials")
    connector["request"] = {
        "method": "POST",
        "url": url,
        "headers": {"Content-Type": "application/json"},
        "body": {"source": "skill2workflow"},
        "input_mapping": [
            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
        ],
        "timeout_ms": 2000,
    }
    return workflow


def _audit_event_page_fixture():
    return {
        "schema_version": "skill2workflow-audit-event-list-0.1.0",
        "filters": {
            "workflow_id": "workflow",
            "workflow_version": "0.1.0",
            "run_id": "run_remote_1",
            "event_type": "connector_failed",
        },
        "events": [],
        "window": {
            "max_items": 10,
            "total": 0,
            "returned": 0,
            "truncated": False,
            "next_cursor": "",
        },
    }


class _CliConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append({"headers": dict(self.headers.items())})
        payload = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw_body) if raw_body else None
        self.server.requests.append({"headers": dict(self.headers.items()), "body": body})
        payload = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


class _CliConnectorTestServer:
    def __init__(self):
        self._server = HTTPServer(("127.0.0.1", 0), _CliConnectorRequestHandler)
        self._server.requests = []
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/credential"

    @property
    def requests(self):
        return self._server.requests

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
