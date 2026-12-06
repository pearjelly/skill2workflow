import http.client
import json
import socket
import threading
from contextlib import closing
from tests.support.service_reports import audit_page, dispatch_page, schedule_list
from tests.support.http import GATEWAY_TOKEN, json_peer, workspace_gateway, workspace_request
import urllib.error
import urllib.request
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow
from skill2workflow.ui import find_ui_root, serve_ui
ROOT = Path(__file__).resolve().parents[1]


class UiTests(TestCase):
    def test_ui_port_zero_reports_the_actual_owned_loopback_port(self):
        import queue
        import subprocess
        import sys

        process = subprocess.Popen([sys.executable, "-m", "skill2workflow.cli", "ui", "--port", "0", "--once"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = queue.Queue()
        reader = threading.Thread(target=lambda: line.put(process.stdout.readline()), daemon=True)
        reader.start()
        try:
            url = line.get(timeout=5).strip()
            self.assertRegex(url, r"^http://127[.]0[.]0[.]1:[1-9][0-9]*/web/$")
            with urllib.request.urlopen(url, timeout=2) as response:
                self.assertIn(b"workflow-workspace", response.read())
            self.assertEqual(process.wait(timeout=3), 0)
        finally:
            if process.poll() is None:
                process.kill()
            reader.join(3)
            process.communicate(timeout=3)

    def test_localhost_binds_numeric_loopback_without_name_resolution(self):
        class Ready(Exception):
            pass

        real_bind, observed = socket.socket.bind, []

        def bind(sock, address):
            observed.append(address)
            return real_bind(sock, address)

        with patch.object(socket.socket, 'bind', new=bind):
            with self.assertRaises(Ready):
                serve_ui(host='LOCALHOST', port=0, once=True,
                         ready_callback=lambda _server: (_ for _ in ()).throw(Ready()))
        self.assertEqual(observed[0][0], '127.0.0.1')

    def test_ui_serves_ipv6_loopback_in_single_and_threaded_modes(self):
        if not socket.has_ipv6:
            self.skipTest('IPv6 unavailable')
        try:
            with closing(socket.socket(socket.AF_INET6, socket.SOCK_STREAM)) as probe:
                probe.bind(('::1', 0))
        except OSError:
            self.skipTest('IPv6 loopback unavailable')

        for once in (True, False):
            with self.subTest(once=once):
                ready = threading.Event()
                observed = {}

                def on_ready(server, observed=observed, ready=ready):
                    observed['server'] = server
                    server.timeout = 2
                    ready.set()

                def run(observed=observed, once=once, ready=ready):
                    try:
                        serve_ui(host='::1', port=0, once=once, ready_callback=on_ready)
                    except Exception as error:
                        observed['error'] = error
                        ready.set()

                with patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')):
                    thread = threading.Thread(target=run, daemon=True)
                    thread.start()
                    self.assertTrue(ready.wait(3))
                    self.assertNotIn('error', observed)
                    server = observed['server']
                    try:
                        with closing(http.client.HTTPConnection('::1', server.server_port, timeout=3)) as connection:
                            connection.request('GET', '/web/index.html')
                            response = connection.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertIn(b'skill2workflow Workspace', response.read())
                    finally:
                        if not once:
                            server.shutdown()
                        thread.join(timeout=3)
                    self.assertFalse(thread.is_alive())
                    self.assertNotIn('error', observed)

    def test_ui_binds_both_server_modes_without_reverse_dns(self):
        class Ready(Exception):
            pass

        for once in (True, False):
            with self.subTest(once=once):
                seen = []

                def ready(server, seen=seen):
                    seen.append((server.server_name, server.server_port))
                    raise Ready()

                with patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')):
                    with self.assertRaises(Ready):
                        serve_ui(host='127.0.0.1', port=0, once=once, ready_callback=ready)
                self.assertEqual(seen[0][0], '127.0.0.1')
                self.assertGreater(seen[0][1], 0)

    def test_ui_compile_excludes_indented_fenced_checklist_examples(self):
        markdown = ('## Checklist\n1. Prepare output\n    ~~~~markdown\n'
                    '    2. Run private nested example\n    ~~~~\n'
                    '2. Review <!-- skill2workflow: human_gate -->\n3. Deliver output\n')
        status, raw = self._post_local_skill_compile(markdown)
        self.assertEqual(status, 200)
        compiled = json.loads(raw)
        self.assertEqual([node['type'] for node in compiled['workflow']['nodes']],
                         ['start', 'step', 'human_gate', 'step', 'failure', 'end'])
        self.assertEqual(compiled['review']['ordered_step_count'], 3)
        self.assertNotIn(b'private nested example', raw)

    def test_ui_compile_excludes_fenced_checklist_examples(self):
        markdown = ('## Checklist\n1. Prepare output\n~~~~markdown\n'
                    '2. Run private example\n<HARD-GATE>private example</HARD-GATE>\n~~~~\n'
                    '2. Review <!-- skill2workflow: human_gate -->\n3. Deliver output\n')
        status, raw = self._post_local_skill_compile(markdown)
        self.assertEqual(status, 200)
        compiled = json.loads(raw)
        self.assertEqual([node['type'] for node in compiled['workflow']['nodes']],
                         ['start', 'step', 'human_gate', 'step', 'failure', 'end'])
        self.assertEqual(compiled['review']['ordered_step_count'], 3)
        self.assertEqual(compiled['review']['hard_gate_count'], 0)
        self.assertNotIn(b'private example', raw)

    def test_ui_compile_utf8_signature_matches_unmarked_and_keeps_frontmatter_refusals(self):
        skill = '---\nname: dispatch-review\n---\n## Steps\n1. Ask for approval\n'
        code, plain = self._post_local_skill_compile(skill)
        self.assertEqual(code, 200)
        self.assertEqual(self._post_local_skill_compile('\ufeff' + skill), (200, plain))
        malformed = '\ufeff---\nname: reviewed\nname: private-canary\n---\n'
        status, error = self._post_local_skill_compile(malformed, diagnostics=True)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(error)['diagnostic']['line'], 3)
        self.assertNotIn(b'private-canary', error)
        self.assertEqual(self._post_local_skill_compile('\ufeff\ufeff' + skill)[0], 400)

    def test_ui_compile_preserves_frontmatter_scope_and_refuses_duplicate_identity(self):
        status, raw = self._post_local_skill_compile('---\nname: intended-name\ndescription: >-\n  First sentence.\n  Next sentence.\nmetadata:\n  name: private-metadata-canary\n---\n## Steps\n1. Review\n')
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertEqual(result['workflow']['workflow']['id'], 'workflow_intended_name')
        self.assertEqual(result['workflow']['workflow']['description'], 'First sentence. Next sentence.')
        self.assertNotIn(b'private-metadata-canary', raw)
        status, raw = self._post_local_skill_compile('---\nname: intended\nname: private-value-canary\n---\n## Steps\n1. Review\n')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})

    def test_skill_input_schema_declaration_compiles_and_has_fixed_refusal(self):
        schema = {'type': 'object', 'properties': {'record_id': {'type': 'string'}},
                  'required': ['record_id'], 'additionalProperties': False}
        status, raw = self._post_local_skill_compile(
            '<!-- skill2workflow: input_schema ' + json.dumps(schema) + ' -->\n## Steps\n1. Deliver\n')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['workflow']['input_schema'], schema)
        status, raw = self._post_local_skill_compile(
            '<!-- skill2workflow: input_schema {"private-source":"private-value"} -->\n## Steps\n1. Deliver\n')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})

    def test_skill_http_action_compiles_with_metadata_retention_and_fixed_refusal(self):
        config = {'request': {'method': 'POST', 'url': 'https://example.invalid/tasks', 'body': {'source': 'workflow'}}}
        status, raw = self._post_local_skill_compile('## Steps\n1. 提交 <!-- skill2workflow: http ' + json.dumps(config) + ' -->\n')
        self.assertEqual(status, 200)
        node = json.loads(raw)['workflow']['nodes'][1]
        self.assertEqual(node['connector']['id'], 'http')
        self.assertEqual(node['connector']['request']['response_mode'], 'metadata')
        self.assertEqual(node['title'], '提交')
        status, raw = self._post_local_skill_compile('## Steps\n1. private-source <!-- skill2workflow: http {} -->\n')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})

    def test_skill_http_assertion_declaration_compiles_and_rejects_invalid_config(self):
        config = {'request': {'url': 'https://example.invalid/result'}, 'assertions': [{'path': '/ready', 'equals': True}]}
        status, raw = self._post_local_skill_compile('## Steps\n1. 校验 <!-- skill2workflow: http_assert ' + json.dumps(config) + ' -->\n')
        self.assertEqual(status, 200)
        compiled = json.loads(raw)
        self.assertEqual(compiled['workflow']['nodes'][1]['connector']['id'], 'http_assert')
        self.assertEqual(compiled['review']['verification_node_count'], 1)
        status, raw = self._post_local_skill_compile('## Steps\n1. private-source <!-- skill2workflow: http_assert {} -->\n')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})

    def test_http_skill_compile_refuses_non_executable_scheme_without_disclosure(self):
        for connector in ('http', 'http_assert'):
            config = {'request': {'url': 'HTTPS://private-canary.invalid/path'}}
            if connector == 'http_assert':
                config['assertions'] = [{'path': '/ready', 'equals': True}]
            skill = '## Steps\n1. Check <!-- skill2workflow: ' + connector + ' ' + json.dumps(config) + ' -->\n'
            with self.subTest(connector=connector):
                status, raw = self._post_local_skill_compile(skill)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})
                self.assertNotIn('private-canary', raw.decode('utf-8'))

    def test_explicit_chinese_approval_and_fixed_annotation_errors(self):
        status, raw = self._post_local_skill_compile(
            '## Steps\n1. 等待负责人审核 <!-- skill2workflow: human_gate -->\n'
        )
        self.assertEqual(status, 200)
        compiled = json.loads(raw.decode('utf-8'))
        self.assertEqual(compiled['review']['human_gate_count'], 1)
        self.assertEqual(compiled['workflow']['nodes'][1]['title'], '等待负责人审核')
        status, raw = self._post_local_skill_compile(
            '## Steps\n1. private-source <!-- skill2workflow: unknown -->\n'
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode('utf-8')), {'error': 'skill compile rejected'})

    def test_find_ui_root_discovers_source_assets(self):
        root = find_ui_root()

        self.assertEqual(root, ROOT)
        self.assertTrue((root / "web" / "index.html").is_file())
        self.assertTrue((root / "examples" / "control-plane-snapshot.json").is_file())

    def test_ui_server_is_loopback_only_and_serves_static_assets_once(self):
        with self.assertRaisesRegex(ValueError, "loopback"):
            serve_ui(host="0.0.0.0", port=0, once=True)

        with workspace_gateway() as port:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/web/index.html", timeout=2
            ) as response:
                body = response.read()
                self.assertEqual(response.status, 200)
        self.assertIn(b"workflow-workspace", body)
        self.assertIn(b"./assets/workspace.js", body)
        self.assertNotIn(b"https://", body)

    def test_ui_server_compiles_one_bounded_skill_without_service_credentials(self):
        with workspace_gateway() as port:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/skill-compiles",
                data=json.dumps(
                    {
                        "skill_markdown": "---\nname: local-preview\n---\n\n## Checklist\n\n1. Review draft\n",
                    },
                    separators=(",", ":"),
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                compiled = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
        workflow = compiled["workflow"]
        self.assertEqual(workflow["workflow"]["id"], "workflow_local_preview")
        self.assertEqual(workflow["nodes"][1]["metadata"]["source"]["file"], "SKILL.md")
        self.assertEqual(
            compiled["review"],
            {
                "schema_version": "skill2workflow-skill-compile-review-0.1.0",
                "ordered_step_count": 1,
                "executable_node_count": 1,
                "human_gate_count": 0,
                "verification_node_count": 0,
                "hard_gate_count": 0,
                "notices": ["human_gate_not_inferred", "verification_not_inferred", "inferred_node:1:step:"],
            },
        )
        self.assertNotIn("Review draft", json.dumps(compiled["review"]))

    def test_ui_server_compiles_numbered_workflow_and_steps_without_credentials(self):
        for section in ("Workflow", "Steps"):
            with self.subTest(section=section):
                status, raw = self._post_local_skill_compile(
                    "---\nname: local-process\n---\n\n"
                    f"## {section}\n\n"
                    "1. Prepare output\n"
                    "2. Ask user for approval\n"
                    "3. Verify completion\n"
                )
                self.assertEqual(status, 200)
                compiled = json.loads(raw.decode("utf-8"))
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
                            "file": "SKILL.md",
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

    def test_ui_server_rejects_ambiguous_process_sections_without_echoing_source(self):
        marker = "private source step must not be echoed"
        status, raw = self._post_local_skill_compile(
            f"## Workflow\n\n1. {marker}\n\n"
            "## Steps\n\n1. Verify completion\n"
        )

        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"error": "skill compile rejected"})
        self.assertNotIn(marker.encode("utf-8"), raw)

    def _post_local_skill_compile(self, markdown, diagnostics=None, diagnostic_version=None):
        payload = {"skill_markdown": markdown}
        if diagnostics is not None:
            payload["diagnostics"] = diagnostics
        if diagnostic_version is not None:
            payload["diagnostic_version"] = diagnostic_version
        with workspace_gateway() as port:
            status, headers, body = workspace_request(port, "POST", "/api/v1/skill-compiles",
                                                     body=json.dumps(payload).encode(),
                                                     headers={"Content-Type": "application/json"})
        self.assertEqual(headers["Cache-Control"], "no-store")
        return status, body

    def test_ui_server_validates_one_workflow_with_a_source_free_result(self):
        workflow = json.loads(
            (ROOT / "examples" / "workflows" / "approval-flow.workflow.json").read_text(
                encoding="utf-8"
            )
        )
        with workspace_gateway() as port:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/workflow-validations",
                data=json.dumps({"workflow": workflow}, separators=(",", ":")).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                result = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(
            result,
            {
                "schema_version": "skill2workflow-local-workflow-validation-0.1.0",
                "valid": True,
                "error_count": 0,
                "errors": [],
                "truncated": False,
            },
        )

    def test_ui_server_validation_does_not_echo_workflow_values(self):
        secret_marker = "private authoring text must not be echoed"
        workflow = {
            "schema_version": "0.1.0",
            "workflow": {
                "id": "workflow_private",
                "name": secret_marker,
                "version": "0.1.0",
                "status": "draft",
            },
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "title": secret_marker, "on_success": "missing"},
                {"id": "end", "type": "end", "title": "end"},
            ],
            "edges": [],
        }
        with workspace_gateway() as port:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/workflow-validations",
                data=json.dumps({"workflow": workflow}, separators=(",", ":")).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=2) as response:
                raw = response.read()
                result = json.loads(raw.decode("utf-8"))
                self.assertEqual(response.status, 200)
        self.assertFalse(result["valid"])
        self.assertGreater(result["error_count"], 0)
        self.assertTrue(result["errors"])
        self.assertFalse(result["truncated"])
        self.assertNotIn(secret_marker.encode("utf-8"), raw)
        self.assertTrue(
            all(set(error) in ({"code"}, {"code", "node_index"}) for error in result["errors"])
        )
        self.assertIn(
            {"code": "node_transition_target_missing", "node_index": 0},
            result["errors"],
        )

    def test_ui_server_rejects_malformed_skill_compile_before_parsing(self):
        with workspace_gateway() as port:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/skill-compiles",
                data=b'{"skill_markdown":"draft","source_path":"outside"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request, timeout=2)
            error = raised.exception
            try:
                self.assertEqual(error.code, 400)
                self.assertEqual(
                    json.loads(error.read().decode("utf-8")),
                    {"error": "skill compile body is malformed"},
                )
            finally:
                error.close()

    def test_cli_ui_command_forwards_loopback_server_options(self):
        captured = {}

        def fake_serve_ui(**kwargs):
            captured.update(kwargs)

        from unittest.mock import patch

        with patch("skill2workflow.cli.serve_ui", side_effect=fake_serve_ui):
            exit_code = main(["ui", "--host", "localhost", "--port", "4317", "--once"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            captured,
            {
                "host": "localhost",
                "port": 4317,
                "once": True,
                "service_url": None,
                "auth_token_file": None,
            },
        )

    def test_live_mode_requires_a_complete_configuration(self):
        with self.assertRaisesRegex(ValueError, "both"):
            serve_ui(
                host="127.0.0.1",
                port=0,
                once=True,
                service_url="https://service.example.test",
            )

    def test_native_public_probes_do_not_forward_credentials(self):
        observed = []
        replies = {"/healthz": {"service": "skill2workflow", "status": "ok"}, "/readyz": {"status": "ready"}}
        with workspace_gateway(json_peer("GET", replies.get, observed=observed), once=False) as port:
            for path, expected in replies.items():
                status, _, body = workspace_request(port, "GET", path)
                self.assertEqual((status, json.loads(body)), (200, expected))
        self.assertEqual(observed, [{"path": path, "authorization": None} for path in replies])

    def test_live_reads_reuse_an_upstream_connection_without_retaining_credentials_or_cookies(self):
        from http.server import BaseHTTPRequestHandler
        from tempfile import TemporaryDirectory
        from skill2workflow.service_bootstrap import rotate_service_token
        from tests.support.http import LoopbackServer, send_json

        observed = []

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                observed.append((self.client_address, self.headers.get("Authorization"), self.headers.get("Cookie")))
                send_json(self, 200, {"ok": True}, headers={"Set-Cookie": "sample=discard; Path=/"})

            def log_message(self, *_):
                pass

        replacement = "rotated-ui-test-token-012345678901234567890"
        with TemporaryDirectory() as temporary, LoopbackServer(Upstream, threaded=True) as upstream:
            token = Path(temporary) / "token"
            token.write_text(GATEWAY_TOKEN, encoding="utf-8")
            token.chmod(0o600)
            with workspace_gateway(service_url=upstream.url(), token_file=token, once=False) as port:
                self.assertEqual(workspace_request(port, "GET", "/api/v1/control-snapshot")[0], 200)
                rotate_service_token(token, token_factory=lambda: replacement)
                self.assertEqual(workspace_request(port, "GET", "/api/v1/control-snapshot")[0], 200)
                self.assertEqual(workspace_request(port, "GET", "/healthz")[0], 200)
        self.assertEqual([entry[1:] for entry in observed], [
            (f"Bearer {GATEWAY_TOKEN}", None), (f"Bearer {replacement}", None), (None, None),
        ])
        self.assertEqual(len({entry[0] for entry in observed}), 1)

    def test_browser_authority_is_checked_before_sending_service_credentials(self):
        observed = []
        with workspace_gateway(json_peer("POST", {}, observed=observed), once=False) as port:
            for path in ("/api/v1/runs/run_demo/resume?wait_ms=3000", "/runs/run_demo/cancel"):
                for name, value in (("Origin", "https://other.invalid"), ("Host", "other.invalid"),
                                    ("Sec-Fetch-Site", "cross-site")):
                    with self.subTest(path=path, header=name):
                        status, _, body = workspace_request(port, "POST", path, body=b"{}",
                            headers={"Content-Type": "application/json", name: value})
                        self.assertEqual((status, json.loads(body)), (403, {"error": "local browser origin required"}))
        self.assertEqual(observed, [])

    def test_workspace_exposes_the_same_reads_and_opaque_cursor_as_the_service(self):
        from skill2workflow.dashboard import _encode_run_page_cursor

        cursor = _encode_run_page_cursor({"updated_at": "2026-10-28T00:00:00Z", "run_id": "run_" + "x" * 124})
        self.assertGreater(len(cursor), 128)
        replies = {
            "/api/v1/runs?max_items=100&cursor=" + cursor: {"window": {"next_cursor": cursor}},
            "/api/v1/workflows": {"versions": []},
            "/api/v1/recurring-schedules": schedule_list(),
            "/api/v1/audit-events?max_items=100&cursor=older123": audit_page("run_audit"),
            "/api/v1/recurring-schedules/schedule_hourly_report/dispatch-pages?max_items=100": dispatch_page("schedule_hourly_report"),
            "/api/v1/workflow-explanations/review/1.0": {"workflow": {"id": "review"}},
            "/api/v1/workflow-definitions/review/1.0": {"entry": "start", "nodes": [], "edges": []},
            "/api/v1/workflow-diffs/review/1.0/2.0": {"changed": True},
            "/api/v1/operational-readiness": {"status": "ready"},
            "/api/v1/control-snapshot": json.loads((ROOT / "examples/control-plane-snapshot.json").read_text()),
            "/api/v1/support-bundle": {"schema_version": "skill2workflow-support-bundle-0.1.0"},
            "/api/v1/jobs/job_" + "a" * 32: {"status": "completed"},
            "/runs/run_test": {"run": {"run_id": "run_test"}},
            "/api/v1/runs/run_test/approval": {"run_id": "run_test", "gate": None},
        }
        observed = []
        with workspace_gateway(json_peer("GET", replies.get, observed=observed), once=False) as port:
            for path, expected in replies.items():
                with self.subTest(path=path):
                    status, headers, body = workspace_request(port, "GET", path)
                    self.assertEqual((status, json.loads(body)), (200, expected))
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    self.assertNotIn(GATEWAY_TOKEN.encode(), body)
        self.assertEqual(observed, [{"path": path, "authorization": f"Bearer {GATEWAY_TOKEN}"} for path in replies])

    def test_browser_disconnect_cannot_start_a_second_response(self):
        import struct
        from http.server import BaseHTTPRequestHandler
        from socketserver import BaseServer

        started, finish = threading.Event(), threading.Event()

        def reply(_):
            started.set()
            if not finish.wait(2):
                raise TimeoutError("browser did not close")
            return {"run_id": "run_demo"}

        statuses = []
        with patch.object(BaseServer, "handle_error") as lost_request:
            with patch.object(BaseHTTPRequestHandler, "log_request", lambda h, code, *_: statuses.append(code)):
                with workspace_gateway(json_peer("GET", reply)) as port:
                    try:
                        with socket.create_connection(("127.0.0.1", port)) as browser:
                            browser.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                            browser.sendall(f"GET /runs/run_demo HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
                            self.assertTrue(started.wait(2))
                    finally:
                        finish.set()
        self.assertEqual(statuses, [200, 200])  # One upstream reply and one browser reply.
        lost_request.assert_not_called()

    def test_native_actions_preserve_request_bytes_accepted_jobs_and_error_responses(self):
        cases = [
            ("/api/v1/triggers/demo/1.0?wait_ms=3000", {"input": {"invoice": 7}}, 202, {"job_id": "job_accepted"}),
            ("/api/v1/runs/run_demo/resume?wait_ms=3000", {"approved": True, "form": {"region": "CA"}},
             202, {"job_id": "job_vote"}),
            ("/runs/run_demo/cancel", {}, 409, {"error": "run is terminal"}),
            ("/api/v1/workflow-preflights/demo/1.0", {"input": {"code": 2}}, 200, {"ready": True}),
            ("/api/v1/workflow-release-preflights", {"workflow": {}}, 400, {"error": "invalid workflow"}),
            ("/api/v1/workflow-release-target-reviews", {"workflow": {}}, 200, {"status": "available"}),
            ("/api/v1/workflow-releases", {"workflow": {}, "expected_candidate_checksum": "c" * 64},
             412, {"error": "publication candidate has changed"}),
            ("/api/v1/workflow-promotions", {"expected_current_version": "1.0"}, 409, {"error": "version conflict"}),
            ("/api/v1/workflow-deprecations", {"expected_aliases": [], "expected_checksum": "f" * 64},
             404, {"error": "workflow version not found"}),
            ("/api/v1/recurring-schedule-dispatches/dispatch_demo/review", {"outcome": "effect_confirmed"},
             200, {"changed": True}),
        ]
        for path, payload, status, reply in cases:
            with self.subTest(path=path):
                observed = []
                raw = json.dumps(payload, indent=2).encode()
                peer = json_peer("POST", reply, status=status, observed=observed, raw_body=True,
                                 fields=("method", "path", "body", "authorization"))
                with workspace_gateway(peer) as port:
                    actual, headers, body = workspace_request(port, "POST", path, body=raw,
                                                               headers={"Content-Type": "application/json"})
                self.assertEqual((actual, json.loads(body)), (status, reply))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertNotIn(GATEWAY_TOKEN.encode(), body)
                self.assertEqual(observed, [{"method": "POST", "path": path, "body": raw,
                                             "authorization": f"Bearer {GATEWAY_TOKEN}"}])

    def test_workspace_only_forwards_selected_service_resources(self):
        observed = []
        with workspace_gateway(json_peer("GET", {}, observed=observed), once=False) as port:
            for path in ("/api/v1/run-page", "/api/v1/audit-page", "/api/v1/service-probe",
                         "/api/v1/workflow-input-triggers", "/api/v1/recurring-schedules/extra/unknown",
                         "/api/v1/backup-retention", "/api/v1/runs/run_%2Fother/approval"):
                with self.subTest(path=path):
                    self.assertEqual(workspace_request(port, "GET", path)[0], 404)
        self.assertEqual(observed, [])
