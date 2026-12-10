import io
import json
import os
import socket
import uuid
from datetime import datetime
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib import error as urllib_error

from skill2workflow.connectors import (
    ConnectorExecutionError,
    ConnectorRuntime,
    ExternalConnector,
    validate_connector_manifest,
)
from skill2workflow.credentials import StaticCredentialProvider
from skill2workflow.external_connectors import load_external_connector


ROOT = Path(__file__).resolve().parents[1]


PROVIDER_URL = "https://open.feishu.cn/open-apis/task/v2/tasks"


def _http_error(code, reason, stream):
    return urllib_error.HTTPError(PROVIDER_URL, code, reason, {}, stream)


class LarkTaskConnectorTests(TestCase):
    def check_transport_failure(self, transport, expected, *private, token="local-lark-secret", closed=None):
        runtime = _runtime(transport)
        result = _execute_live(runtime, token=token)
        self.assert_live_failure(result, expected, token, *private)
        self.assertTrue(result["audit"]["idempotency_key_present"])
        self.assertFalse(result["audit"]["lark_task_id_present"])
        if closed is not None:
            self.assertTrue(closed.close_attempted)
        return result

    def check_stream_failure(self, token, phase, expected, *, close_fails=False):
        reason = "raw response read failure" if phase == "read" else "raw status failure"
        failures = {phase + "_error": ValueError(f"{reason}: {token}")}
        if close_fails:
            failures["close_error"] = ValueError(f"raw close failure: {token}")
        stream = _FakeResponse(**failures)
        self.check_transport_failure(_FakeTransport(response=stream), expected, reason, "raw close failure",
                                     token=token, closed=stream)

    def assert_live_failure(self, result, provider_status, *private_values):
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["audit"]["provider_status"], provider_status)
        self.assertEqual(result["error"], f"lark_task live request failed: {provider_status}")
        encoded = json.dumps(result, ensure_ascii=False)
        for value in private_values:
            self.assertNotIn(value, encoded)

    def test_lark_task_manifest_is_explicit_external_connector(self):
        connector = _load_lark_task_connector()

        self.assertEqual(validate_connector_manifest(connector.manifest), [])
        self.assertEqual(connector.manifest["id"], "lark_task")
        self.assertEqual(connector.manifest["kind"], "lark_task")
        self.assertEqual(connector.manifest["execution_contract"]["mode"], "external")
        self.assertEqual(
            connector.manifest["execution_contract"]["entrypoint"],
            "examples/connectors/lark_task_connector.py:execute",
        )
        self.assertEqual([manifest["id"] for manifest in ConnectorRuntime().list_connectors()], ["manual", "http", "http_assert"])
        self.assertEqual(
            [manifest["id"] for manifest in ConnectorRuntime([connector]).list_connectors()],
            ["manual", "http", "http_assert", "lark_task"],
        )
        self.assertEqual(
            connector.manifest["config_schema"]["properties"]["mode"]["enum"],
            ["dry_run", "live"],
        )
        self.assertIn("dry-run-default", connector.manifest["description"])

    def test_lark_task_dry_run_returns_compact_metadata_without_payload_values(self):
        runtime = _runtime()

        result = runtime.execute_connector(
            _lark_task_node(),
            credential_provider=StaticCredentialProvider({"lark_bot_access_token": "local-lark-secret"}),
            context={"input": _execution_context()["input"]},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["connector"], {"id": "lark_task", "kind": "lark_task"})
        self.assertEqual(result["credentials"], {"status": "resolved", "handles": ["lark_bot_access_token"]})
        self.assertEqual(
            result["input_mapping"],
            {"status": "applied", "input_keys": ["assignee_open_id", "description", "due_at", "title"]},
        )
        self.assertEqual(
            result["audit"],
            {
                "operation": "create_task",
                "mode": "dry_run",
                "task_title_present": True,
                "task_description_present": True,
                "assignee_present": True,
                "due_at_present": True,
            },
        )
        self.assertEqual(result["output"]["operation"], "create_task")
        self.assertEqual(result["output"]["mode"], "dry_run")
        self.assertTrue(result["output"]["task_title_present"])

        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("local-lark-secret", encoded)
        self.assertNotIn("Renewal risk follow-up", encoded)
        self.assertNotIn("Customer ACME needs executive review", encoded)
        self.assertNotIn("ou_123456", encoded)
        self.assertNotIn("2026-07-09T09:00:00Z", encoded)

    def test_lark_task_rejects_live_mode_and_missing_credentials(self):
        runtime = _runtime()

        with self.assertRaisesRegex(ConnectorExecutionError, "credential handle not found: lark_bot_access_token"):
            runtime.execute_connector(_lark_task_node(), context={"input": {"title": "Task"}})

    def test_lark_task_live_mode_requires_exact_environment_opt_in(self):
        transport = _FakeTransport()
        runtime = _runtime(transport)

        for value in (None, "", "true", "yes", "0"):
            environment = {} if value is None else {"SKILL2WORKFLOW_LARK_TASK_LIVE": value}
            with self.subTest(value=value), patch.dict(os.environ, environment, clear=True):
                result = runtime.execute_connector(
                    _lark_task_node(mode="live"),
                    credential_provider=_FailIfResolvedCredentialProvider(),
                    context=_execution_context(),
                )

            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["audit"]["provider_status"], "live_disabled")

        self.assertEqual(transport.calls, [])

    def test_lark_task_preflight_constructs_the_live_payload_without_credentials_or_transport(self):
        connector = _load_lark_task_connector()
        preflight = connector.preflight

        result = preflight(
            _lark_task_node(mode="live")["connector"],
            context=_execution_context(),
        )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["connector"], {"id": "lark_task", "kind": "lark_task"})
        self.assertEqual(
            result["output"],
            {
                "operation": "create_task",
                "mode": "live",
                "provider_payload_constructed": True,
                "credential_resolution_attempted": False,
                "network_called": False,
            },
        )
        self.assertEqual(
            result["audit"],
            {
                "operation": "create_task",
                "mode": "live",
                "task_title_present": True,
                "task_description_present": True,
                "assignee_present": True,
                "due_at_present": True,
            },
        )

        encoded = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "Renewal risk follow-up",
            "Customer ACME needs executive review",
            "ou_123456",
            "2026-07-09T09:00:00Z",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_lark_task_preflight_rejects_provider_invalid_text_without_leaking_it(self):
        connector = _load_lark_task_connector()
        for field in ("title", "description"):
            with self.subTest(field=field):
                context = _execution_context()
                invalid_text = "private-text-" + ("x" * 3000)
                context["input"][field] = invalid_text

                result = connector.preflight(
                    _lark_task_node(mode="live")["connector"],
                    context=context,
                )

                self.assertEqual(result["status"], "invalid")
                self.assertFalse(result["output"]["provider_payload_constructed"])
                self.assertFalse(result["output"]["credential_resolution_attempted"])
                self.assertFalse(result["output"]["network_called"])
                self.assertNotIn(invalid_text, json.dumps(result, ensure_ascii=False))

    def test_lark_task_live_mode_sends_fixed_redacted_idempotent_request(self):
        transport = _FakeTransport()
        runtime = _runtime(transport)

        result = _execute_live(runtime)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        request = call["request"]
        request_body = json.loads(request.data.decode("utf-8"))
        expected_due = str(int(datetime.fromisoformat("2026-07-09T09:00:00+00:00").timestamp() * 1000))

        self.assertEqual(request.method, "POST")
        self.assertEqual(
            request.full_url,
            "https://open.feishu.cn/open-apis/task/v2/tasks?user_id_type=open_id",
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer local-lark-secret")
        self.assertEqual(request.get_header("Content-type"), "application/json; charset=utf-8")
        self.assertEqual(request_body["summary"], "Renewal risk follow-up")
        self.assertEqual(request_body["description"], "Customer ACME needs executive review")
        self.assertEqual(
            request_body["members"],
            [{"id": "ou_123456", "type": "user", "role": "assignee"}],
        )
        self.assertEqual(request_body["due"], {"timestamp": expected_due, "is_all_day": False})
        self.assertEqual(len(request_body["client_token"]), 36)
        self.assertEqual(str(uuid.UUID(request_body["client_token"])), request_body["client_token"])
        self.assertNotIn("source", request_body)
        self.assertEqual(call["timeout"], 10.0)
        self.assertEqual(result["audit"]["provider_status"], "completed")
        self.assertTrue(result["audit"]["idempotency_key_present"])
        self.assertTrue(result["audit"]["lark_task_id_present"])

        encoded = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            "local-lark-secret",
            "Renewal risk follow-up",
            "Customer ACME needs executive review",
            "ou_123456",
            "2026-07-09T09:00:00Z",
            "task-guid-must-not-leak",
            request_body["client_token"],
        ):
            self.assertNotIn(forbidden, encoded)

    def test_lark_task_live_mode_resolves_only_approved_credential_handle(self):
        transport = _FakeTransport()
        runtime = _runtime(transport)
        node = _lark_task_node(mode="live")
        node["connector"]["credentials"].append(
            {
                "target": "header",
                "name": "X-Unrelated-Secret",
                "handle": "unrelated_header_secret",
            }
        )
        provider = _RecordingCredentialProvider(
            {
                "lark_bot_access_token": "local-lark-secret",
                "unrelated_header_secret": "must-not-be-materialized",
            }
        )

        result = _execute_live(runtime, node=node, provider=provider)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(provider.calls, ["lark_bot_access_token"])
        self.assertEqual(
            result["credentials"],
            {"status": "resolved", "handles": ["lark_bot_access_token"]},
        )
        self.assertNotIn("must-not-be-materialized", json.dumps(result))

    def test_lark_task_live_mode_normalizes_provider_failures_without_leakage(self):
        cases = [
            (401, {"code": 999, "msg": "raw-auth-detail"}, "authorization_failed"),
            (400, {"code": 99991663, "msg": "raw-token-detail"}, "authorization_failed"),
            (403, {"code": 1470403, "msg": "raw-permission-detail"}, "permission_denied"),
            (429, {"code": 999, "msg": "raw-rate-detail"}, "rate_limited"),
            (400, {"code": 1470400, "msg": "raw-validation-detail"}, "validation_failed"),
            (404, {"code": 1470404, "msg": "raw-resource-detail"}, "resource_not_found"),
            (500, {"code": 1470422, "msg": "raw-idempotency-detail"}, "idempotency_conflict"),
            (500, {"code": 1470500, "msg": "raw-provider-detail"}, "provider_unavailable"),
            (500, b"not-json-provider-body", "provider_unavailable"),
        ]

        for status, payload, expected_status in cases:
            with self.subTest(status=status, expected_status=expected_status):
                result = self.check_transport_failure(_FakeTransport(status=status, payload=payload),
                                                      expected_status, "raw-", "not-json-provider-body")
                self.assertEqual(result["output"], result["audit"])

    def test_lark_task_live_mode_normalizes_timeout_and_malformed_success(self):
        cases = [
            (_FakeTransport(error=TimeoutError("raw timeout body")), "timeout"),
            (_FakeTransport(error=urllib_error.URLError(socket.timeout("raw socket timeout"))), "timeout"),
            (_FakeTransport(error=urllib_error.URLError("raw network failure")), "provider_unavailable"),
            (_FakeTransport(error=_http_error(403, "raw http reason",
                                              io.BytesIO(b'{"code":1470403,"msg":"raw-http-body"}'))),
             "permission_denied"),
            (_FakeTransport(payload=b"not-json-success-body"), "malformed_response"),
            (_FakeTransport(payload={"code": 0, "data": {}}), "malformed_response"),
            (_FakeTransport(payload={"code": 0, "data": {"task": {"guid": ""}}}), "malformed_response"),
        ]

        for transport, expected_status in cases:
            with self.subTest(expected_status=expected_status):
                self.check_transport_failure(transport, expected_status, "raw timeout body", "raw socket timeout",
                                             "raw network failure", "raw http reason", "raw-http-body",
                                             "not-json-success-body")

    def test_lark_task_live_mode_normalizes_response_read_failures_and_closes(self):
        private = ("raw response read timeout", "raw http error read timeout", "raw http error reason",
                   "raw response read network failure")
        for failure, http_error, expected in (
            (TimeoutError(private[0]), False, "timeout"),
            (urllib_error.URLError(socket.timeout(private[1])), True, "timeout"),
            (urllib_error.URLError(private[3]), False, "provider_unavailable"),
        ):
            with self.subTest(expected_status=expected, http_error=http_error):
                stream = _FakeResponse(read_error=failure)
                transport = (_FakeTransport(error=_http_error(503, private[2], stream)) if http_error
                             else _FakeTransport(response=stream))
                self.check_transport_failure(transport, expected, *private, closed=stream)

    def test_lark_task_live_mode_normalizes_ordinary_transport_failures_without_leakage(self):
        token = "dummy-transport-token"

        def transport(request, timeout):
            raise ValueError(f"raw transport failure: {request.get_header('Authorization')}")

        runtime = _runtime(transport)
        result = _execute_live(runtime, token=token)

        self.assert_live_failure(result, "provider_unavailable", token, "raw transport failure")

    def test_lark_task_live_mode_normalizes_ordinary_response_read_failures_and_closes(self):
        self.check_stream_failure("dummy-read-token", "read", "provider_unavailable")

    def test_lark_task_live_mode_normalizes_ordinary_status_failures_and_closes(self):
        self.check_stream_failure("dummy-status-token", "status", "malformed_response")

    def test_lark_task_live_mode_normalizes_request_construction_failures_without_leakage(self):
        token = "dummy-construction-token"
        connector = _load_lark_task_connector(in_process=True)
        request_module = connector.executor.__globals__["urllib_request"]
        runtime = ConnectorRuntime([connector])

        with patch.object(
            request_module,
            "Request",
            side_effect=ValueError(f"raw request construction failure: {token}"),
        ):
            result = _execute_live(runtime, token=token)

        self.assert_live_failure(result, "credential_failed", token, "raw request construction failure")

    def test_lark_task_live_mode_normalizes_read_and_close_failures_without_leakage(self):
        self.check_stream_failure("dummy-read-close-token", "read", "provider_unavailable", close_fails=True)

    def test_lark_task_live_mode_normalizes_status_and_close_failures_without_leakage(self):
        self.check_stream_failure("dummy-status-close-token", "status", "malformed_response", close_fails=True)

    def test_lark_task_live_mode_normalizes_http_error_code_and_close_failures_without_leakage(self):
        token = "dummy-http-close-token"
        body = _FakeResponse(close_error=ValueError(f"raw close failure: {token}"))
        code = _IntErrorCode(ValueError(f"raw http status failure: {token}"))
        error = _http_error(code, "raw http error reason", body)
        self.check_transport_failure(_FakeTransport(error=error), "malformed_response", "raw http status failure",
                                     "raw close failure", token=token, closed=body)

    def test_lark_task_live_mode_requires_2xx_for_provider_success(self):
        payload = {"code": 0, "msg": "raw false success detail", "data": {"task": {"guid": "raw-false-success-guid"}}}
        for status, expected in ((401, "authorization_failed"), (403, "permission_denied"), (429, "rate_limited"),
                                 (500, "provider_unavailable")):
            with self.subTest(status=status, expected_status=expected):
                self.check_transport_failure(_FakeTransport(status=status, payload=payload), expected,
                                             "raw false success detail", "raw-false-success-guid")

    def test_lark_task_live_preflight_failures_never_call_transport(self):
        missing_execution = {"input": dict(_execution_context()["input"])}
        invalid_due = json.loads(json.dumps(_execution_context()))
        invalid_due["input"]["due_at"] = "2026-07-09T09:00:00"
        valid = {"lark_bot_access_token": "secret"}
        cases = [(missing_execution, valid, "validation_failed", False),
                 (invalid_due, valid, "validation_failed", False),
                 (_execution_context(), {}, "credential_failed", True)]

        for context, provider, expected_status, idempotency_key_present in cases:
            with self.subTest(expected_status=expected_status):
                transport = _FakeTransport()
                runtime = _runtime(transport)
                result = _execute_live(runtime, provider=StaticCredentialProvider(provider), context=context)

                self.assert_live_failure(result, expected_status, "secret")
                self.assertEqual(
                    result["audit"]["idempotency_key_present"],
                    idempotency_key_present,
                )
                self.assertFalse(result["audit"]["lark_task_id_present"])
                self.assertEqual(transport.calls, [])

    def test_lark_task_client_token_is_stable_per_execution_identity(self):
        transport = _FakeTransport()
        runtime = _runtime(transport)

        _execute_live(runtime)
        _execute_live(runtime)
        _execute_live(runtime, context=_execution_context(run_id="run_other"))
        _execute_live(runtime, context=_execution_context(node_id="create_other_lark_task"))

        tokens = [json.loads(call["request"].data.decode("utf-8"))["client_token"] for call in transport.calls]
        self.assertEqual(tokens[0], tokens[1])
        self.assertNotEqual(tokens[0], tokens[2])
        self.assertNotEqual(tokens[0], tokens[3])
        for token in tokens:
            self.assertEqual(str(uuid.UUID(token)), token)

    def test_lark_task_missing_mode_remains_dry_run(self):
        node = _lark_task_node()
        del node["connector"]["mode"]
        runtime = _runtime()

        result = runtime.execute_connector(
            node,
            credential_provider=StaticCredentialProvider(
                {"lark_bot_access_token": "local-lark-secret"}
            ),
            context={"input": {"title": "Task"}},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["audit"]["mode"], "dry_run")


def _runtime(transport=None):
    return ConnectorRuntime([_load_lark_task_connector(transport)])


def _execute_live(runtime, *, node=None, context=None, provider=None, token="local-lark-secret"):
    if provider is None:
        provider = StaticCredentialProvider({"lark_bot_access_token": token})
    with patch.dict(os.environ, {"SKILL2WORKFLOW_LARK_TASK_LIVE": "1"}, clear=True):
        return runtime.execute_connector(
            _lark_task_node(mode="live") if node is None else node,
            credential_provider=provider, context=_execution_context() if context is None else context,
        )


def _load_lark_task_connector(transport=None, *, in_process=False):
    path = ROOT / "examples" / "connectors" / "lark_task_connector.py"
    if transport is None and not in_process:
        return load_external_connector(path)
    # Unit-test transport and request-construction failures inside the example.
    # Production fixture admission always uses the supervised RPC process.
    from runpy import run_path
    module = run_path(str(path))
    connector = ExternalConnector(module["MANIFEST"], module["execute"], module["preflight"])
    if transport is None:
        return connector

    def execute_with_transport(binding, credential_provider=None, context=None):
        return connector.executor(
            binding,
            credential_provider=credential_provider,
            context=context,
            transport=transport,
        )

    return ExternalConnector(manifest=connector.manifest, executor=execute_with_transport)


class _FakeResponse:
    """A provider stream can fail while reading its status, its bytes or during closure."""

    def __init__(self, status=200, payload=None, *, read_error=None, status_error=None, close_error=None):
        self._status = status
        self.payload = payload
        self.read_error = read_error
        self.status_error = status_error
        self.close_error = close_error
        self.close_attempted = False

    @property
    def status(self):
        if self.status_error is not None:
            raise self.status_error
        return self._status

    def read(self):
        if self.read_error is not None:
            raise self.read_error
        if isinstance(self.payload, bytes):
            return self.payload
        return json.dumps(self.payload).encode("utf-8")

    def close(self):
        self.close_attempted = True
        if self.close_error is not None:
            raise self.close_error


class _IntErrorCode:
    def __init__(self, error):
        self.error = error

    def __int__(self):
        raise self.error


class _FakeTransport:
    def __init__(self, status=200, payload=None, error=None, response=None):
        self.status = status
        self.payload = payload if payload is not None else {
            "code": 0,
            "msg": "success",
            "data": {"task": {"guid": "task-guid-must-not-leak"}},
        }
        self.error = error
        self.response = response
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append({"request": request, "timeout": timeout})
        if self.error is not None:
            raise self.error
        if self.response is not None:
            return self.response
        return _FakeResponse(self.status, self.payload)


class _FailIfResolvedCredentialProvider:
    def resolve(self, handle):
        raise AssertionError(f"credential resolution must not run: {handle}")


class _RecordingCredentialProvider:
    def __init__(self, values):
        self.values = values
        self.calls = []

    def resolve(self, handle):
        self.calls.append(handle)
        return self.values[handle]


def _execution_context(run_id="run_live", node_id="create_lark_task"):
    return {
        "input": {
            "title": "Renewal risk follow-up",
            "description": "Customer ACME needs executive review",
            "assignee_open_id": "ou_123456",
            "due_at": "2026-07-09T09:00:00Z",
        },
        "_execution": {
            "workflow_id": "workflow_lark_live",
            "workflow_version": "0.1.0",
            "run_id": run_id,
            "node_id": node_id,
        },
    }


def _lark_task_node(operation="create_task", mode="dry_run"):
    return {
        "id": "create_lark_task",
        "type": "tool_call",
        "connector": {
            "id": "lark_task",
            "kind": "lark_task",
            "operation": operation,
            "mode": mode,
            "request": {
                "body": {"source": "unit-test"},
                "input_mapping": [
                    {"from": "/input/title", "to": "/body/title", "required": True},
                    {"from": "/input/description", "to": "/body/description", "required": False},
                    {"from": "/input/assignee_open_id", "to": "/body/assignee_open_id", "required": False},
                    {"from": "/input/due_at", "to": "/body/due_at", "required": False},
                ],
            },
            "credentials": [
                {
                    "target": "header",
                    "name": "Authorization",
                    "handle": "lark_bot_access_token",
                    "prefix": "Bearer ",
                }
            ],
        },
    }
