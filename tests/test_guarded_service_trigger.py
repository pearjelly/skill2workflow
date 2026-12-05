import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.preflight import build_workflow_preflight
from skill2workflow.service_client import (
    ServiceActionError, fetch_workflow_preflight, post_workflow_release, post_workflow_trigger,
)
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _post_json, _service_config, _workflow


WORKFLOW_ID = "workflow_service"
VERSION = "0.1.0"


def _workflow_with_gate_and_query():
    workflow = _workflow()
    workflow["nodes"][0]["on_success"] = "gate"
    workflow["nodes"][1:1] = [
        {"id": "gate", "type": "human_gate", "title": "Review", "on_success": "request", "on_failure": "failed"},
        {"id": "request", "type": "tool_call", "title": "Request", "on_success": "end",
         "connector": {"id": "http", "kind": "http", "request": {
             "url": "https://example.invalid/resource", "input_mapping": [{"from": "/input/term", "to": "/query/q"}],
         }}},
        {"id": "failed", "type": "failure", "title": "Rejected"},
    ]
    workflow["edges"] = [
        {"id": name, "from": before, "to": after}
        for name, before, after in (("start_gate", "start", "gate"), ("gate_request", "gate", "request"),
                                    ("gate_failed", "gate", "failed"), ("request_end", "request", "end"))
    ]
    return workflow


def _arguments(url, token, input_path, version=VERSION, mode="--require-ready-input"):
    return ["service-trigger", WORKFLOW_ID, "--version", version, "--service-url", url,
            "--auth-token-file", str(token), "--idempotency-key", "reviewed-trigger",
            "--input", str(input_path), mode]


class GuardedServiceTriggerTests(TestCase):
    def test_request_guard_uses_deployment_policy_without_accepting_a_caller_override(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed = 'https://private-allowed.invalid'
            config = _service_config(root, http_allowed_origins=[allowed])
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _workflow_with_gate_and_query()
            blocked_origin = 'https://private-blocked.invalid'
            request = workflow['nodes'][2]['connector']['request']
            request.update(url=blocked_origin + '/private-route', allowed_origins=[blocked_origin])
            control.publish_workflow(workflow)
            self.assertTrue(build_workflow_preflight(workflow, {'term': 'ok'}, input_present=True,
                                                     http_request_checks=True)['ready'])
            permitted = '0.2.0'
            workflow['workflow']['version'] = permitted
            request.update(url=allowed + '/private-route/' + 'x' * 1_000, allowed_origins=[allowed])
            control.publish_workflow(workflow)
            input_path = root / 'input.json'
            input_path.write_text('{"term":"ok"}', encoding='utf-8')
            with _runtime(config) as (host, port), \
                    patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                url = f'http://{host}:{port}'
                endpoint = url + '/api/v1/workflow-preflights/' + WORKFLOW_ID + '/' + VERSION
                audit = control.list_audit_events()
                self.assertEqual(_post_json(endpoint, {'report_version': '0.3.0', 'input': {'term': 'ok'},
                                                      'http_allowed_origins': [blocked_origin]}, token=AUTH_TOKEN),
                                 (400, {'error': 'workflow preflight request rejected'}))
                ref = (url, config.auth_token_file, WORKFLOW_ID, VERSION)
                self.assertTrue(fetch_workflow_preflight(*ref, input_value={'term': 'ok'}, input_present=True,
                                                         http_mapping_checks=True)['ready'])
                report = fetch_workflow_preflight(*ref, input_value={'term': 'ok'}, input_present=True,
                                                  http_request_checks=True)
                self.assertFalse(report['ready'])
                self.assertEqual(report['issues'][0]['code'], 'http_service_origin_blocked')
                self.assertNotIn('private-', json.dumps(report))
                refused = _arguments(url, config.auth_token_file, input_path, mode='--require-ready-http-request')
                code, out, errors = _invoke(refused)
                self.assertEqual((code, out), (1, ''))
                self.assertIn('service HTTP origin policy', errors)
                self.assertNotIn('private-', errors)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), audit)
                self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW_ID, VERSION, 'reviewed-trigger'))
                accepted = _arguments(url, config.auth_token_file, input_path, permitted,
                                      mode='--require-ready-http-request')
                code, out, errors = _invoke(accepted)
                self.assertEqual((code, errors), (0, ''))
                receipt = json.loads(out)
                self.assertEqual((receipt['workflow_version'], receipt['run_status']), (permitted, 'waiting'))
                self.assertEqual(len(control.list_runs()), 1)
                transport.assert_not_called()
                credentials.assert_not_called()

    def test_request_guard_blocks_body_expansion_after_a_valid_compact_publication(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            workflow = _workflow_with_gate_and_query()
            request = workflow['nodes'][2]['connector']['request']
            request.pop('input_mapping')
            # Fits the compact publication envelope, but the outbound JSON
            # encoder adds spaces between entries, exceeding the body bound.
            request.update(method='POST', body=['x' * 206] * 5_000)
            input_path = root / 'input.json'
            input_path.write_text('{}', encoding='utf-8')
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            with _runtime(config) as (host, port), \
                    patch('skill2workflow.connectors._open_http_request') as transport:
                url = f'http://{host}:{port}'
                post_workflow_release(url, config.auth_token_file, workflow)
                audit = control.list_audit_events()
                ref = (url, config.auth_token_file, WORKFLOW_ID, VERSION)
                self.assertTrue(fetch_workflow_preflight(*ref, http_mapping_checks=True)['ready'])
                report = fetch_workflow_preflight(*ref, http_request_checks=True)
                self.assertEqual(report['issues'][0]['code'], 'http_request_body_too_large')
                self.assertFalse(report['ready'])
                command = _arguments(url, config.auth_token_file, input_path, mode='--require-ready-http-request')
                code, out, errors = _invoke(command)
                self.assertEqual((code, out), (1, ''))
                self.assertIn('trigger not sent: HTTP request preflight is blocked', errors)
                self.assertIn('1 MiB', errors)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), audit)
                self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW_ID, VERSION, 'reviewed-trigger'))
                transport.assert_not_called()

    def test_request_guard_blocks_unconfigured_version_then_triggers_configured_version_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            missing = _workflow_with_gate_and_query()
            missing["nodes"][2]["connector"].pop("request")
            with self.assertRaisesRegex(ValueError, "requires connector.request"):
                control.publish_workflow(missing)
            missing["nodes"][2]["connector"]["request"] = {}
            control.publish_workflow(missing)
            fixed = _workflow_with_gate_and_query()
            fixed_version = "0.2.0"
            fixed["workflow"]["version"] = fixed_version
            control.publish_workflow(fixed)
            input_path = root / "input.json"
            input_path.write_text('{"term":"private-checked-value"}', encoding="utf-8")

            def replace_input_after_check(*positional, **keywords):
                self.assertTrue(keywords.get("http_request_checks"))
                report = fetch_workflow_preflight(*positional, **keywords)
                input_path.write_text('{"term":"not-checked"}', encoding="utf-8")
                return report

            with _runtime(config) as (host, port), \
                    patch("skill2workflow.connectors._open_http_request") as network, \
                    patch("skill2workflow.connectors._apply_http_credentials") as credentials:
                url = f"http://{host}:{port}"
                audit = control.list_audit_events()
                self.assertTrue(fetch_workflow_preflight(url, config.auth_token_file, WORKFLOW_ID, VERSION,
                                                        http_mapping_checks=True)["ready"])
                bad = _arguments(url, config.auth_token_file, input_path, mode="--require-ready-http-request")
                code, out, errors = _invoke(bad)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("trigger not sent: HTTP request preflight is blocked", errors)
                self.assertIn("Set an explicit HTTP(S) URL", errors)
                self.assertNotIn("private-checked-value", errors)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), audit)
                self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW_ID, VERSION, "reviewed-trigger"))

                good = _arguments(url, config.auth_token_file, input_path, fixed_version,
                                  mode="--require-ready-http-request")
                with patch("skill2workflow.service_client.fetch_workflow_preflight",
                           side_effect=replace_input_after_check):
                    code, out, errors = _invoke(good)
                self.assertEqual((code, errors), (0, ""))
                receipt = json.loads(out)
                self.assertEqual((receipt["workflow_version"], receipt["run_status"]), (fixed_version, "waiting"))
                self.assertNotIn("private-checked-value", out)
                self.assertEqual(control.get_run(receipt["run_id"])["context"]["input"],
                                 {"term": "private-checked-value"})
                input_path.write_text('{"term":"private-checked-value"}', encoding="utf-8")
                for command in (good, good[:-1] + ["--receipt-only"]):
                    code, out, errors = _invoke(command)
                    self.assertEqual((code, errors), (0, ""))
                    self.assertEqual(json.loads(out), receipt)
                self.assertEqual(len(control.list_runs()), 1)
                network.assert_not_called()
                credentials.assert_not_called()

    def test_request_guard_does_not_submit_after_rejected_downgraded_or_mismatched_preflight(self):
        workflow = _workflow()
        workflow["workflow"]["status"] = "published"
        valid = build_workflow_preflight(workflow, http_request_checks=True)
        for reply, reason in (
            (ServiceActionError("service action unavailable", status_code=400), "service action unavailable"),
            (build_workflow_preflight(workflow, http_mapping_checks=True), "service action unavailable"),
            ({**valid, "workflow": {**valid["workflow"], "version": "0.9.0"}}, "service action unavailable"),
            ({**valid, "input": {**valid["input"], "provided": True}}, "service action unavailable"),
            ({**valid, "workflow": {**valid["workflow"], "status": "deprecated"}}, "workflow version is not published"),
        ):
            with self.subTest(reason=reason), patch("skill2workflow.service_client._request_json") as request:
                if isinstance(reply, ServiceActionError):
                    request.side_effect = reply
                else:
                    request.return_value = reply
                with self.assertRaisesRegex(ServiceActionError, "trigger not sent: " + reason):
                    post_workflow_trigger("https://service.example", Path("/unused/token"),
                        WORKFLOW_ID, VERSION, idempotency_key="reviewed-trigger", require_ready_http_request=True)
                request.assert_called_once()
                self.assertIn("/api/v1/workflow-preflights/", request.call_args.args[2])
                self.assertEqual(json.loads(request.call_args.kwargs["body"]), {"report_version": "0.3.0"})

    def test_request_guard_is_exclusive_and_bounded_before_any_request(self):
        with patch("skill2workflow.service_client._request_json") as request:
            args = ("https://service.example", Path("/unused/token"), WORKFLOW_ID, VERSION)
            for other in ("require_ready_input", "receipt_only", "find_run"):
                with self.subTest(other=other), self.assertRaisesRegex(ValueError, "cannot be combined"):
                    post_workflow_trigger(*args, idempotency_key="reviewed-trigger",
                                          require_ready_http_request=True, **{other: True})
            cli = _arguments(args[0], args[1], Path("/unused/input"), mode="--require-ready-http-request")
            for other in ("--require-ready-input", "--receipt-only", "--find-run"):
                with self.subTest(other=other), self.assertRaises(SystemExit) as exit_status:
                    _invoke(cli + [other])
                self.assertEqual(exit_status.exception.code, 2)
            with self.assertRaisesRegex(ValueError, "must be a boolean"):
                post_workflow_trigger(*args, idempotency_key="reviewed-trigger", require_ready_http_request=1)
            trigger_input = {"term": "x" * (MAX_TRIGGER_INPUT_BYTES - len('{"term":""}'))}
            with self.assertRaises(ServiceActionError) as caught:
                post_workflow_trigger(*args, idempotency_key="reviewed-trigger", trigger_input=trigger_input,
                                      require_ready_http_request=True)
            self.assertEqual(caught.exception.status_code, 413)
            request.assert_not_called()

    def test_blocked_input_never_starts_a_run_and_success_uses_the_checked_in_memory_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            control.publish_workflow(_workflow_with_gate_and_query())
            input_path = root / "input.json"
            input_path.write_text(json.dumps({"term": {"k": "private-input-canary"}}), encoding="utf-8")
            with _runtime(config) as (host, port):
                args = _arguments(f"http://{host}:{port}", config.auth_token_file, input_path)
                audit = control.list_audit_events()
                code, out, errors = _invoke(args)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("trigger not sent: input preflight is blocked", errors)
                self.assertIn("BLOCKED", errors)
                self.assertIn("request", errors)
                self.assertNotIn("private-input-canary", errors)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), audit)
                self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW_ID, VERSION, "reviewed-trigger"))

                input_path.write_text('{"term":"checked-value"}', encoding="utf-8")

                def replace_input_after_check(*positional, **keywords):
                    report = fetch_workflow_preflight(*positional, **keywords)
                    input_path.write_text('{"term":"not-checked"}', encoding="utf-8")
                    return report

                with patch("skill2workflow.service_client.fetch_workflow_preflight",
                           side_effect=replace_input_after_check):
                    code, out, errors = _invoke(args)
                self.assertEqual((code, errors), (0, ""))
                receipt = json.loads(out)
                self.assertEqual((receipt["workflow_version"], receipt["run_status"]), (VERSION, "waiting"))
                self.assertNotIn("checked-value", out)
                state = control.get_run(receipt["run_id"])
                self.assertEqual(state["context"]["input"], {"term": "checked-value"})

                input_path.write_text('{"term":"checked-value"}', encoding="utf-8")
                retry_code, retry_out, retry_errors = _invoke(args)
                self.assertEqual((retry_code, retry_errors), (0, ""))
                self.assertEqual(json.loads(retry_out), receipt)
                self.assertEqual(len(control.list_runs()), 1)

    def test_preflight_uses_registry_status_and_never_triggers_an_alias_or_deprecated_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            workflow = _workflow()
            control.publish_workflow(workflow)
            control.promote_workflow(WORKFLOW_ID, VERSION, alias="production")
            deprecated = json.loads(json.dumps(workflow))
            deprecated["workflow"]["version"] = "0.2.0"
            control.publish_workflow(deprecated)
            control.deprecate_workflow(WORKFLOW_ID, "0.2.0")
            self.assertEqual(control.get_workflow(WORKFLOW_ID, "0.2.0")["workflow"]["status"], "published")
            input_path = root / "input.json"
            input_path.write_text("{}", encoding="utf-8")
            with _runtime(config) as (host, port):
                url = f"http://{host}:{port}"
                report = fetch_workflow_preflight(url, config.auth_token_file, WORKFLOW_ID, "0.2.0")
                self.assertEqual(report["workflow"]["status"], "deprecated")
                self.assertTrue(report["ready"])  # Input readiness is separate from publication status.
                audit = control.list_audit_events()
                for mode in ("--require-ready-input", "--require-ready-http-request"):
                    with self.subTest(mode=mode):
                        self.assertEqual(_invoke(_arguments(url, config.auth_token_file, input_path, "production", mode)),
                                         (1, "", "trigger not sent: workflow version not found\n"))
                        self.assertEqual(_invoke(_arguments(url, config.auth_token_file, input_path, "0.2.0", mode)),
                                         (1, "", "trigger not sent: workflow version is not published\n"))
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), audit)

    def test_deprecation_after_preflight_still_refuses_execution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            control.publish_workflow(_workflow())
            input_path = root / "input.json"
            input_path.write_text("{}", encoding="utf-8")

            def deprecate_after_check(*positional, **keywords):
                report = fetch_workflow_preflight(*positional, **keywords)
                self.assertTrue(report["ready"])
                self.assertEqual(report["workflow"]["status"], "published")
                control.deprecate_workflow(WORKFLOW_ID, VERSION)
                return report

            with _runtime(config) as (host, port), \
                    patch("skill2workflow.service_client.fetch_workflow_preflight",
                          side_effect=deprecate_after_check):
                code, out, errors = _invoke(_arguments(f"http://{host}:{port}", config.auth_token_file, input_path))
            self.assertEqual((code, out), (1, ""))
            self.assertNotIn("trigger not sent:", errors)
            self.assertEqual(control.list_runs(), [])
            self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW_ID, VERSION, "reviewed-trigger"))

    def test_trigger_body_budget_is_checked_before_preflight_or_network(self):
        trigger_input = {"term": "x" * (MAX_TRIGGER_INPUT_BYTES - len('{"term":""}'))}
        with patch("skill2workflow.service_client.fetch_workflow_preflight") as preflight, \
                patch("skill2workflow.service_client._request_json") as request:
            with self.assertRaises(ServiceActionError) as caught:
                post_workflow_trigger("https://service.example", Path("/unused/token"),
                    WORKFLOW_ID, VERSION, idempotency_key="reviewed-trigger",
                    trigger_input=trigger_input, require_ready_input=True)
            self.assertEqual(caught.exception.status_code, 413)
            preflight.assert_not_called()
            request.assert_not_called()

    def test_older_or_wrong_preflight_report_is_not_followed_by_trigger(self):
        workflow = _workflow()
        workflow["workflow"]["status"] = "published"
        old_report = build_workflow_preflight(workflow)
        mapped = _workflow_with_gate_and_query()
        mapped["workflow"]["status"] = "published"
        contradictory = build_workflow_preflight(mapped, http_mapping_checks=True)
        self.assertGreater(contradictory["summary"]["blocked_node_count"], 0)
        contradictory.update(ready=True, issues=[])
        contradictory["summary"]["issue_count"] = 0
        other_input = build_workflow_preflight(
            workflow, input_present=True, input_value={"term": "different"}, http_mapping_checks=True,
        )
        for report in (old_report, contradictory, other_input):
            with patch("skill2workflow.service_client._request_json", return_value=report) as request:
                with self.assertRaisesRegex(ServiceActionError, "trigger not sent: service action unavailable"):
                    post_workflow_trigger("https://service.example", Path("/unused/token"),
                        WORKFLOW_ID, VERSION, idempotency_key="reviewed-trigger", require_ready_input=True)
                self.assertEqual(request.call_count, 1)
                self.assertIn("/api/v1/workflow-preflights/", request.call_args.args[2])
                self.assertTrue(request.call_args.kwargs["reject_duplicate_keys"])

    def test_guarded_receipt_cannot_claim_a_different_version(self):
        workflow = _workflow()
        workflow["workflow"]["status"] = "published"
        receipt = {"trigger_id": "trigger_example", "workflow_id": WORKFLOW_ID, "workflow_version": "0.9.0",
                   "run_id": "run_example", "run_status": "waiting", "source": "service-cli",
                   "idempotency_key": "reviewed-trigger", "input_keys": []}
        for option, profile in (("require_ready_input", {"http_mapping_checks": True}),
                                ("require_ready_http_request", {"http_request_checks": True})):
            preflight = build_workflow_preflight(workflow, **profile)
            with self.subTest(option=option), \
                    patch("skill2workflow.service_client._request_json", side_effect=[preflight, receipt]) as request:
                with self.assertRaisesRegex(ServiceActionError, "service action unavailable"):
                    post_workflow_trigger("https://service.example", Path("/unused/token"),
                        WORKFLOW_ID, VERSION, idempotency_key="reviewed-trigger", **{option: True})
                self.assertEqual(request.call_count, 2)
                self.assertIn("/webhooks/", request.call_args.args[2])
