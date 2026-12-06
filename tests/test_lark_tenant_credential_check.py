import json
from pathlib import Path
from unittest.mock import patch

from tests.support.deployment import bootstrapped_config
from tests.support.cli import invoke_cli
from tests.support.state import StateWorkspaceTestCase
from skill2workflow.tenant_credentials import check_lark_tenant_credential


class LarkTenantCredentialCheckTests(StateWorkspaceTestCase):
    def configured(self):
        return bootstrapped_config(self.root / "runtime", lark_app_id="cli_example",
                                            lark_app_secret_handle="lark_app_secret")

    def assert_cli_check(self, status, reason, expected_exit):
        config = self.configured()
        result = {"schema_version": "skill2workflow-lark-tenant-credential-check-0.1.0", "status": status,
                  "provider": "lark_tenant_access_token", "reason": reason}
        with patch("skill2workflow.cli.check_lark_tenant_credential", return_value=result):
            reply = invoke_cli("service-lark-tenant-credential-check", "--config", config)
        self.assertEqual((reply.status, reply.stderr), (expected_exit, ""))
        self.assertEqual(json.loads(reply.stdout), result)
        self.assertNotIn("private", reply.stdout)

    def test_cli_reports_fixed_ready_result_and_exit_code(self):
        self.assert_cli_check("ready", "validated", 0)

    def test_ready_check_is_value_free_and_resolves_only_configured_target(self):
        root = self.root / "runtime"
        config = self.configured()
        secret = root / "secrets" / "connectors" / "lark_app_secret"
        secret.write_text("private-app-secret", encoding="utf-8")
        secret.chmod(0o600)
        with patch(
            "skill2workflow.tenant_credentials.LarkTenantAccessTokenCredentialProvider.resolve",
            return_value="private-tenant-token",
        ) as resolve:
            result = check_lark_tenant_credential(config)

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["reason"], "validated")
        self.assertNotIn("private", str(result))
        resolve.assert_called_once_with("lark_bot_access_token")

    def test_refuses_unconfigured_credential_without_network_provider(self):
        config = bootstrapped_config(self.root / "runtime")
        with patch("skill2workflow.tenant_credentials.LarkTenantAccessTokenCredentialProvider") as provider:
            result = check_lark_tenant_credential(config)

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["reason"], "not_configured")
        provider.assert_not_called()

    def test_missing_or_unreadable_config_is_a_fixed_not_ready_result(self):
        result = check_lark_tenant_credential(Path("/missing/private/service.json"))

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["reason"], "invalid_config")
        self.assertNotIn("/missing/private/service.json", str(result))

    def test_cli_missing_config_is_value_free_and_returns_one(self):
        missing = "/missing/private/service.json"
        reply = invoke_cli("service-lark-tenant-credential-check", "--config", missing)
        self.assertEqual(reply.status, 1)
        result = json.loads(reply.stdout)
        self.assertEqual((result["status"], result["reason"]), ("not_ready", "invalid_config"))
        self.assertNotIn(missing, reply.stdout)

    def test_cli_unavailable_credential_is_value_free_and_returns_one(self):
        self.assert_cli_check("not_ready", "credential_unavailable", 1)
