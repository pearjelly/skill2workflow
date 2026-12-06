"""Portable review runs the existing profiles on the verified DSL, without extraction."""
import json
from hashlib import sha256
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli
from skill2workflow.bundles import create_workflow_bundle
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES


FIXTURES = Path(__file__).resolve().parents[1] / "examples/workflows"


def invoke(args, raw=b"", *, stream=None):
    out, err = StringIO(), StringIO()
    stdin = SimpleNamespace(buffer=BytesIO(raw) if stream is None else stream, isatty=lambda: False)
    with patch.object(cli.sys, "stdin", stdin), redirect_stdout(out), redirect_stderr(err):
        status = cli.main(args)
    return status, out.getvalue(), err.getvalue()


class BundleHttpPreflightTests(TestCase):
    def test_guarded_run_dispatches_once_using_only_the_admitted_bundle_and_input(self):
        from tests.test_cli import _mapped_connector_workflow
        from tests.support.http import ConnectorPeer
        from skill2workflow.preflight import build_workflow_preflight

        with ConnectorPeer("/credential", methods=("GET", "POST")) as server, TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, source = root / "flow.s2w", root / "input.json"
            create_workflow_bundle(_mapped_connector_workflow(server.url), bundle)
            digest = sha256(bundle.read_bytes()).hexdigest()
            source.write_text('{"customer_id":"admitted-value"}', encoding="utf-8")

            def observe(workflow, **options):
                report = build_workflow_preflight(workflow, **options)
                self.assertEqual(report["schema_version"], "skill2workflow-workflow-preflight-0.3.0")
                self.assertTrue(report["ready"])
                self.assertEqual(server.requests, [])
                self.assertFalse((root / "state").exists())
                # Neither file is an execution input again after the check.
                source.write_text('{"customer_id":"different-value"}', encoding="utf-8")
                bundle.unlink()
                return report

            with patch.object(cli, "build_workflow_preflight", side_effect=observe) as checked:
                status, out, err = invoke(["bundle-run", str(bundle), "--expected-bundle-sha256", digest,
                                          "--require-ready-http-request", "--input", str(source),
                                          "--allow-side-effects", "--summary", "--state-dir", str(root / "state")])
            self.assertEqual((status, err), (0, ""))
            self.assertEqual(json.loads(out)["status"], "completed")
            self.assertEqual(json.loads(out)["bundle_run"]["bundle_sha256"], digest)
            self.assertNotIn("admitted-value", out)
            self.assertEqual([r["body"]["customer_id"] for r in server.requests], ["admitted-value"])
            checked.assert_called_once()

    def test_guarded_run_refuses_the_same_report_as_review_before_runtime_or_consent(self):
        guard = "--require-ready-http-request"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.json"
            source.write_text('{"case_id":"private-case"}', encoding="utf-8")
            for problem in ("missing_request", "invalid_query"):
                draft = json.loads((FIXTURES / "two-stage-http.workflow.json").read_bytes())
                second = [n for n in draft["nodes"] if n["type"] == "tool_call"][1]
                if problem == "missing_request":
                    second["connector"].pop("request")
                    with self.assertRaisesRegex(ValueError, "connector_request_missing"):
                        create_workflow_bundle(draft, root / "invalid.s2w")
                    second["connector"]["request"] = {}
                    code = "http_url_missing"
                else:
                    draft["input_schema"]["properties"]["case_id"] = {"type": "object"}
                    source.write_text('{"case_id":{"q":"private-case"}}', encoding="utf-8")
                    second["connector"]["request"]["input_mapping"] = [{"from": "/input/case_id", "to": "/query/q"}]
                    code = "http_query_value_invalid"
                bundle = root / (problem + ".s2w")
                create_workflow_bundle(draft, bundle)
                original = bundle.read_bytes()
                args = [str(bundle), "--expected-bundle-sha256", sha256(original).hexdigest(), "--input", str(source)]
                self.assertTrue(json.loads(invoke(["bundle-preflight", *args])[1])["ready"])
                for fmt in ("json", "text"):
                    expected = invoke(["bundle-preflight", *args, "--http-request-checks", "--format", fmt])
                    self.assertEqual((expected[0], expected[2]), (1, ""))
                    if fmt == "json":
                        report = json.loads(expected[1])
                        self.assertEqual(report["schema_version"], "skill2workflow-workflow-preflight-0.3.0")
                        self.assertIn((second["id"], code), [(i["node_id"], i["code"]) for i in report["issues"]])
                    elif code == "http_query_value_invalid":
                        self.assertIn(f'Source field: /nodes/{draft["nodes"].index(second)}/connector/request/input_mapping/0/from', expected[1])
                    self.assertNotIn("private-case", expected[1])
                    for consent in ([], ["--allow-side-effects"]):
                        with self.subTest(problem=problem, fmt=fmt, consent=consent), \
                                patch.object(cli, "_credential_provider") as credentials, \
                                patch.object(cli, "_connector_runtime") as runtime, \
                                patch.object(cli, "LocalExecutor") as executor:
                            result = invoke(["bundle-run", *args, guard, *consent, "--summary", "--format", fmt,
                                             "--storage", "sqlite", "--state-dir", str(root / "state")])
                            self.assertEqual(result, expected)
                            credentials.assert_not_called()
                            runtime.assert_not_called()
                            executor.assert_not_called()
                            self.assertFalse((root / "state").exists())
                self.assertEqual(bundle.read_bytes(), original)

    def test_guarded_run_checks_identity_then_current_input_and_keeps_consent_separate(self):
        guard = "--require-ready-http-request"
        with TemporaryDirectory() as tmp, patch("skill2workflow.connectors._open_http_request") as network:
            root = Path(tmp)
            bundle, source, state = root / "review.s2w", root / "input.json", root / "state"
            draft = json.loads((FIXTURES / "two-stage-http.workflow.json").read_bytes())
            create_workflow_bundle(draft, bundle)
            digest = sha256(bundle.read_bytes()).hexdigest()
            args = ["bundle-run", str(bundle), guard, "--input", str(source), "--storage", "sqlite",
                    "--state-dir", str(state), "--format", "json"]
            with patch.object(cli, "_load_bundle_input", side_effect=AssertionError("input opened before digest check")):
                status, out, err = invoke([*args, "--expected-bundle-sha256", "0" * 64])
            self.assertEqual((status, out), (1, ""))
            self.assertIn("does not match the reviewed archive SHA-256", err)
            args += ["--expected-bundle-sha256", digest]
            source.write_text('{"case_id":"private-approved"}', encoding="utf-8")
            status, out, err = invoke(args)
            self.assertEqual((status, err), (1, ""))
            self.assertEqual(json.loads(out)["reason"]["code"], "side_effect_consent_required")
            self.assertFalse(state.exists())
            source.write_text('{}', encoding="utf-8")
            status, out, err = invoke([*args, "--allow-side-effects"])
            self.assertEqual((status, err), (1, ""))
            self.assertFalse(json.loads(out)["ready"])
            self.assertFalse(state.exists())
            source.write_text('{"case_id":"private-updated"}', encoding="utf-8")
            status, out, err = invoke([*args, "--allow-side-effects"])
            self.assertEqual((status, err), (0, ""))
            run = json.loads(out)
            self.assertEqual(run["status"], "waiting")
            self.assertEqual(run["context"]["input"], {"case_id": "private-updated"})
            self.assertEqual(run["context"]["bundle_run"]["bundle_sha256"], digest)
            self.assertTrue(state.exists())
            network.assert_not_called()

    def test_valid_input_missing_a_mapped_field_identifies_it_without_extracting_or_running(self):
        workflow = json.loads((FIXTURES / "two-stage-http.workflow.json").read_bytes())
        workflow["input_schema"]["required"] = []
        with TemporaryDirectory() as tmp, patch("skill2workflow.connectors._open_http_request") as send:
            root = Path(tmp)
            draft, bundle, state = root / "draft.json", root / "received.s2w", root / "state"
            draft.write_text(json.dumps(workflow), encoding="utf-8")
            create_workflow_bundle(workflow, bundle)
            original = bundle.read_bytes()
            for command in (["preflight", str(draft)], ["bundle-preflight", str(bundle)],
                            ["bundle-run", str(bundle), "--state-dir", str(state)]):
                code, text, err = invoke([*command, "--format", "text"])
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(text.count('mapping #1 at "/case_id". Expected: a JSON string.'), 2)
                self.assertIn("input: valid", text)
                self.assertFalse(state.exists())
            self.assertEqual(bundle.read_bytes(), original)
            send.assert_not_called()

    def test_blocked_draft_and_verified_bundle_name_only_absent_required_fields(self):
        draft = FIXTURES / "http-action-flow.workflow.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, source, state = root / 'received.s2w', root / 'input.json', root / 'state'
            create_workflow_bundle(json.loads(draft.read_bytes()), bundle)
            for supplied, missing in (({}, ['record_id', 'title']), ({'record_id': 'private-id'}, ['title'])):
                raw = json.dumps(supplied).encode()
                source.write_bytes(raw)
                for args in (['preflight', str(draft), '--input-stdin', '--http-request-checks'],
                             ['bundle-preflight', str(bundle), '--input-stdin', '--http-mapping-checks'],
                             ['bundle-run', str(bundle), '--input', str(source), '--state-dir', str(state)]):
                    code, text, err = invoke([*args, '--format', 'text'], raw)
                    self.assertEqual((code, err), (1, ''))
                    self.assertEqual([line for line in text.splitlines() if line.startswith('input correction:')],
                                     [f'input correction: Add the required field "/{name}". Expected: a JSON string.'
                                      for name in missing])
                    self.assertNotIn('private-id', text)
                    self.assertFalse(state.exists())

    def test_bundle_equals_draft_for_every_profile_with_file_and_piped_input(self):
        draft = FIXTURES / "two-stage-http.workflow.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, source = root / "received.s2w", root / "input.json"
            create_workflow_bundle(json.loads(draft.read_bytes()), bundle)
            original = bundle.read_bytes()
            for raw in (b'{"case_id":"private-input"}', b'{}'):
                source.write_bytes(raw)
                for profile in ([], ["--http-mapping-checks"], ["--http-request-checks"]):
                    for fmt in ("text", "json"):
                        with self.subTest(raw=raw, profile=profile, fmt=fmt):
                            flags = [*profile, "--format", fmt]
                            expected = invoke(["preflight", str(draft), "--input", str(source), *flags])
                            self.assertEqual((expected[0], expected[2]), (int(raw == b'{}'), ""))
                            self.assertNotIn("private-input", expected[1])
                            for inputs in (["--input", str(source)], ["--input-stdin"]):
                                self.assertEqual(invoke(["bundle-preflight", str(bundle), *inputs, *flags], raw), expected)
            self.assertEqual(bundle.read_bytes(), original)
            self.assertEqual(set(root.iterdir()), {bundle, source})

    def test_placeholder_reports_source_line_without_changing_default_or_execution(self):
        draft = FIXTURES / "operations-analysis.workflow.json"
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "received.s2w"
            workflow = json.loads(draft.read_bytes())
            next(n for n in workflow["nodes"] if (n.get("connector") or {}).get("id") == "http")["connector"]["request"].pop("url")
            create_workflow_bundle(workflow, bundle)
            args = ["bundle-preflight", str(bundle)]
            self.assertTrue(json.loads(invoke(args)[1])["ready"])
            with patch("skill2workflow.connectors._open_http_request") as network:
                code, text, err = invoke([*args, "--http-request-checks", "--format", "text"])
                self.assertEqual((code, err), (1, ""))
                self.assertIn("http_request=missing_url; recorded Skill line 16; review connector.request.url "
                              "(DSL /nodes/1/connector/request/url)", text)
                network.assert_not_called()
            self.assertEqual(list(bundle.parent.iterdir()), [bundle])

    def test_mapping_only_profile_detects_a_non_scalar_query_without_echoing_it(self):
        draft = json.loads((FIXTURES / "http-connector.workflow.json").read_bytes())
        request = next(n["connector"]["request"] for n in draft["nodes"] if n["type"] == "tool_call")
        request["input_mapping"] = [{"from": "/input/q", "to": "/query/q"}]
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "mapped.s2w"
            create_workflow_bundle(draft, bundle)
            args = ["bundle-preflight", str(bundle), "--input-stdin"]
            raw = b'{"q":{"x":"private-input"}}'
            self.assertTrue(json.loads(invoke(args, raw)[1])["ready"])
            code, out, err = invoke([*args, "--http-mapping-checks"], raw)
            self.assertEqual((code, err), (1, ""))
            self.assertNotIn("private-input", out)
            report = json.loads(out)
            self.assertEqual(report["schema_version"], "skill2workflow-workflow-preflight-0.2.0")
            self.assertEqual(report["issues"][0]["code"], "http_query_value_invalid")

    def test_received_bundle_rejects_invalid_or_oversize_piped_input_without_a_report(self):
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "received.s2w"
            create_workflow_bundle(json.loads((FIXTURES / "two-stage-http.workflow.json").read_bytes()), bundle)
            for raw in (b'', b'null', b'{"v":"private-input","v":1}', b'{}' + b' ' * MAX_TRIGGER_INPUT_BYTES):
                code, out, err = invoke(["bundle-preflight", str(bundle), "--input-stdin", "--http-request-checks"], raw)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.strip())
                self.assertNotIn("private-input", err)
            self.assertEqual(list(bundle.parent.iterdir()), [bundle])

    def test_invalid_bundle_is_rejected_before_any_file_or_stream_input_is_read(self):
        class NeverRead:
            def read(self, size):
                raise AssertionError("unexpected input read before bundle verification")

        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bad.s2w"
            bundle.write_bytes(b"not a bundle")
            args = ["bundle-preflight", str(bundle), "--http-request-checks"]
            for inputs in (["--input-stdin"], ["--input", str(Path(tmp) / "private-missing-input")]):
                code, out, err = invoke(args + inputs, stream=NeverRead())
                self.assertEqual((code, out), (1, ""))
                self.assertIn("bundle", err.lower())
                self.assertNotIn("private-", err)
            for invalid in (["--input", "unused", "--input-stdin"], ["--http-mapping-checks"]):
                with self.assertRaises(SystemExit) as conflict:
                    invoke(args + invalid, stream=NeverRead())
                self.assertEqual(conflict.exception.code, 2)
