import json
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorCancelled
from skill2workflow.credentials import (
    CredentialResolutionError,
    LarkTenantAccessTokenCredentialProvider,
    StaticCredentialProvider,
)
from skill2workflow.engine.io_window import bind
from tests.support.http import LoopbackServer, json_peer


class _Response:
    def __init__(self, payload):
        self.payload = payload
        self.closed = False

    def read(self, amount=None):
        if amount is None:
            return self.payload
        return self.payload[:amount]

    def close(self):
        self.closed = True


class LarkTenantAccessTokenCredentialProviderTests(TestCase):
    def test_default_exchange_does_not_follow_provider_redirects(self):
        provider = LarkTenantAccessTokenCredentialProvider(StaticCredentialProvider({"source": "local-app-secret"}),
                                                           handle="derived", app_id="example", app_secret_handle="source")
        forwarded = []
        accepted = {"code": 0, "expire": 100, "tenant_access_token": "unexpected-token"}
        with LoopbackServer(json_peer("GET", accepted, observed=forwarded)) as other:
            sent = []
            redirect = json_peer("POST", {}, status=302, observed=sent, headers={"Location": other.url("/redirect")},
                                 fields=("path", "body"))
            with LoopbackServer(redirect) as origin, patch("skill2workflow.credentials.LARK_TENANT_ACCESS_TOKEN_URL",
                                                           origin.url("/exchange")):
                with self.assertRaisesRegex(CredentialResolutionError, "credential handle not found: derived"):
                    provider.resolve("derived")
            self.assertEqual(sent, [{"path": "/exchange", "body": {"app_id": "example", "app_secret": "local-app-secret"}}])
        self.assertEqual(forwarded, [])

    def test_cancelled_workflow_refuses_default_exchange_before_sending(self):
        provider = LarkTenantAccessTokenCredentialProvider(StaticCredentialProvider({"source": "local-app-secret"}),
                                                           handle="derived", app_id="example", app_secret_handle="source")
        observed = []
        with LoopbackServer(json_peer("POST", {}, observed=observed)) as origin, \
                patch("skill2workflow.credentials.LARK_TENANT_ACCESS_TOKEN_URL", origin.url("/exchange")), \
                bind((), 5, lambda: True):
            with self.assertRaises(ConnectorCancelled):
                provider.resolve("derived")
        self.assertEqual(observed, [])

    def test_exchanges_only_target_handle_and_reserves_app_secret(self):
        observed = []

        def transport(request, timeout):
            observed.append((request, timeout))
            return _Response(
                json.dumps(
                    {"code": 0, "tenant_access_token": "short-lived-private-token"}
                ).encode("utf-8")
            )

        provider = LarkTenantAccessTokenCredentialProvider(
            StaticCredentialProvider(
                {"lark_app_secret": "private-app-secret", "other": "ordinary"}
            ),
            handle="lark_bot_access_token",
            app_id="cli_example",
            app_secret_handle="lark_app_secret",
            token_transport=transport,
        )

        self.assertEqual(provider.resolve("other"), "ordinary")
        self.assertEqual(observed, [])
        with self.assertRaisesRegex(
            CredentialResolutionError,
            "credential handle not found: lark_app_secret",
        ):
            provider.resolve("lark_app_secret")
        self.assertEqual(observed, [])

        self.assertEqual(provider.resolve("lark_bot_access_token"), "short-lived-private-token")
        self.assertEqual(len(observed), 1)
        request, timeout = observed[0]
        self.assertEqual(timeout, 5.0)
        self.assertEqual(request.full_url, "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {"app_id": "cli_example", "app_secret": "private-app-secret"},
        )

    def test_cached_exchange_expires_and_observes_source_rotation(self):
        secrets = {"source": "first"}
        issued = []

        def exchange(request, timeout):
            issued.append(1)
            return _Response(json.dumps({"code": 0, "expire": 100, "tenant_access_token": str(len(issued))}).encode())

        provider = LarkTenantAccessTokenCredentialProvider(
            type("Provider", (), {"resolve": staticmethod(secrets.__getitem__)})(),
            handle="derived", app_id="example", app_secret_handle="source", token_transport=exchange,
        )
        with patch("time.monotonic", return_value=1000):
            self.assertEqual(provider.resolve("derived"), "1")
            self.assertEqual(provider.resolve("derived"), "1")
            secrets["source"] = "second"
            self.assertEqual(provider.resolve("derived"), "2")
        with patch("time.monotonic", return_value=1101):
            self.assertEqual(provider.resolve("derived"), "3")

    def test_exchange_failure_is_redacted_as_missing_target_credential(self):
        provider = LarkTenantAccessTokenCredentialProvider(
            StaticCredentialProvider({"lark_app_secret": "private-app-secret"}),
            handle="lark_bot_access_token",
            app_id="cli_example",
            app_secret_handle="lark_app_secret",
            token_transport=lambda request, timeout: _Response(b'{"code":999,"msg":"private provider detail"}'),
        )

        with self.assertRaisesRegex(
            CredentialResolutionError,
            "credential handle not found: lark_bot_access_token",
        ) as raised:
            provider.resolve("lark_bot_access_token")
        self.assertNotIn("private-app-secret", str(raised.exception))
        self.assertNotIn("private provider detail", str(raised.exception))

    def test_oversized_exchange_response_is_rejected_without_provider_detail(self):
        provider = LarkTenantAccessTokenCredentialProvider(
            StaticCredentialProvider({"lark_app_secret": "private-app-secret"}),
            handle="lark_bot_access_token",
            app_id="cli_example",
            app_secret_handle="lark_app_secret",
            token_transport=lambda request, timeout: _Response(b"x" * (64 * 1024 + 2)),
        )

        with self.assertRaisesRegex(
            CredentialResolutionError,
            "credential handle not found: lark_bot_access_token",
        ) as raised:
            provider.resolve("lark_bot_access_token")
        self.assertNotIn("private-app-secret", str(raised.exception))

    def test_rejects_unsafe_configuration_before_source_read(self):
        with self.assertRaisesRegex(ValueError, "must differ"):
            LarkTenantAccessTokenCredentialProvider(
                StaticCredentialProvider({"lark_app_secret": "private-app-secret"}),
                handle="lark_bot_access_token",
                app_id="cli_example",
                app_secret_handle="lark_bot_access_token",
            )
