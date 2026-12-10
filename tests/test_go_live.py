import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skill2workflow import go_live
from tests.support.cli import invoke_cli
from tests.support.runtime import serving
from skill2workflow.go_live import assess_go_live
from skill2workflow.service import load_service_config
from skill2workflow.service_bootstrap import initialize_service_workspace


TARGET = (Path("service.json"), "https://service.example", Path("token"))
TARGET_ARGS = ["service-go-live-check", "--config", "service.json", "--service-url", "https://service.example",
               "--auth-token-file", "token"]


def doctor_result(ready):
    status, check, code = ("ready", "passed", "valid") if ready else ("not_ready", "failed", "invalid")
    return {"status": status, "checks": [{"id": "config", "status": check, "code": code}]}


def probe_result(status):
    return {"status": status, "health": {"status": "ok"}, "readiness": {"status": status}}


class GoLiveTests(TestCase):
    def test_running_service_gate_uses_bind_skip_and_real_protected_checks(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, port=0)
            config_path = Path(initialized["config_file"])
            with serving(load_service_config(config_path), ready_timeout=2, join_timeout=2) as service:
                result = assess_go_live(config_path, f"http://127.0.0.1:{service.server_address[1]}",
                                        Path(initialized["token_file"]))

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["local_doctor"]["skipped_check_ids"], ["bind"])
        self.assertEqual(result["service_probe"]["status"], "ready")
        self.assertEqual(result["operational_readiness"]["status"], "ready")

    def assess(self, *, verify=False, **stages):
        """Assert the exact sequence and arguments of every external assessment stage."""
        expected = {
            "doctor": ("diagnose_service", call.doctor(TARGET[0], check_bind=False)),
            "credential": ("check_lark_tenant_credential", call.credential(TARGET[0])),
            "probe": ("fetch_service_probe", call.probe(TARGET[1])),
            "operational": ("fetch_operational_readiness", call.operational(TARGET[1], TARGET[2])),
        }
        trace = Mock()
        with ExitStack() as stack:
            for stage, (method, _) in expected.items():
                check = stack.enter_context(patch.object(go_live, method))
                trace.attach_mock(check, stage)
                value = stages.get(stage)
                if isinstance(value, Exception):
                    check.side_effect = value
                else:
                    check.return_value = value
            options = {"verify_lark_tenant_credential": True} if verify else {}
            result = assess_go_live(*TARGET, **options)
        self.assertEqual(trace.mock_calls, [expected[stage][1] for stage in stages])
        return result

    def test_local_doctor_failure_skips_network_and_token_use(self):
        doctor = doctor_result(False)
        doctor["checks"].append({"id": "auth", "status": "skipped", "code": "blocked_by_config"})
        result = self.assess(doctor=doctor)
        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["local_doctor"]["failed_check_ids"], ["config"])
        self.assertEqual(result["local_doctor"]["skipped_check_ids"], ["auth"])
        self.assertEqual(result["service_probe"]["status"], "not_checked")
        self.assertEqual(result["operational_readiness"]["status"], "not_checked")

    def test_ready_path_composes_only_fixed_safe_summaries(self):
        operational = {"status": "ready", "blocking_reasons": [], "operator_notes": ["offline_backup_requires_stop"]}
        result = self.assess(doctor=doctor_result(True), probe=probe_result("ready"), operational=operational)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["service_probe"], {"status": "ready", "health": "ok", "readiness": "ready"})
        self.assertEqual(result["operational_readiness"], operational)

    def test_explicit_lark_credential_check_runs_after_doctor_and_short_circuits(self):
        credential = {"status": "not_ready", "provider": "lark_tenant_access_token", "reason": "credential_unavailable"}
        result = self.assess(verify=True, doctor=doctor_result(True), credential={
            "schema_version": "skill2workflow-lark-tenant-credential-check-0.1.0", **credential,
        })
        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["lark_tenant_credential"], credential)
        self.assertEqual(result["service_probe"]["status"], "not_checked")
        self.assertEqual(result["operational_readiness"]["status"], "not_checked")

    def test_explicit_ready_lark_credential_check_precedes_service_checks(self):
        result = self.assess(verify=True, doctor=doctor_result(True), credential={"status": "ready", "reason": "validated"},
                             probe=probe_result("ready"), operational={"status": "ready", "blocking_reasons": [], "operator_notes": []})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["lark_tenant_credential"]["reason"], "validated")

    def test_explicit_lark_credential_check_normalizes_unexpected_provider_output(self):
        for status, reason in (("ready", "private-provider-message"), ("ready", "not_configured"),
                               ("ready", ["private-provider-message"]), ({"private-provider-message": True}, "validated")):
            with self.subTest(status=status, reason=reason):
                result = self.assess(verify=True, doctor=doctor_result(True), credential={"status": status, "reason": reason})
                self.assertEqual(result["status"], "not_ready")
                self.assertEqual(result["lark_tenant_credential"]["reason"], "credential_unavailable")
                self.assertNotIn("private-provider-message", json.dumps(result))

    def test_explicit_lark_credential_check_stays_blocked_by_failed_doctor(self):
        result = self.assess(verify=True, doctor=doctor_result(False))
        self.assertEqual(result["lark_tenant_credential"]["reason"], "blocked_by_local_doctor")

    def test_default_go_live_path_never_checks_lark_credential(self):
        self.assertNotIn("lark_tenant_credential", self.assess(doctor=doctor_result(False)))

    def test_probe_or_operational_failure_stays_redacted_and_non_ready(self):
        not_ready = self.assess(doctor=doctor_result(True), probe=probe_result("not_ready"))
        self.assertEqual(not_ready["status"], "not_ready")
        self.assertEqual(not_ready["operational_readiness"]["status"], "not_checked")
        unavailable = self.assess(doctor=doctor_result(True), probe=probe_result("ready"), operational=ValueError("secret"))
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertEqual(unavailable["operational_readiness"]["status"], "unavailable")
        self.assertNotIn("secret", json.dumps(unavailable))

    def test_cli_returns_nonzero_for_a_nonready_gate(self):
        report = {
            "schema_version": "skill2workflow-go-live-check-0.1.0",
            "status": "not_ready",
            "local_doctor": {},
            "service_probe": {},
            "operational_readiness": {},
        }
        with patch("skill2workflow.cli.assess_go_live", return_value=report):
            reply = invoke_cli(*TARGET_ARGS)
        self.assertEqual(reply.status, 1)
        self.assertEqual(json.loads(reply.stdout), report)

    def test_cli_forwards_explicit_lark_credential_check_switch(self):
        report = {"schema_version": "skill2workflow-go-live-check-0.1.0", "status": "ready"}
        with patch("skill2workflow.cli.assess_go_live", return_value=report) as assess:
            reply = invoke_cli(*TARGET_ARGS, "--verify-lark-tenant-credential")

        self.assertEqual(reply.status, 0)
        assess.assert_called_once_with(*TARGET, verify_lark_tenant_credential=True)


class GoLiveTextTests(TestCase):
    def test_text_cli_explains_doctor_refusal_without_contacting_service(self):
        with TemporaryDirectory(prefix="private-config-canary-") as temporary:
            args = ["service-go-live-check", "--config", str(Path(temporary) / "missing.json"),
                    "--configured-instance", "--format", "text"]
            with patch("skill2workflow.go_live.fetch_service_probe") as probe, \
                    patch("skill2workflow.go_live.fetch_workspace_operational_readiness") as protected:
                text = invoke_cli(*args).checked_stdout(self, status=1)
            probe.assert_not_called()
            protected.assert_not_called()
        self.assertTrue(text.startswith("Go-live: BLOCKED\n"))
        self.assertIn("FAIL  Local Doctor", text)
        self.assertIn("Configuration", text)
        self.assertIn("service-doctor --format text", text)
        self.assertIn("SKIP  Service probe", text)
        self.assertIn("SKIP  Operational readiness", text)
        self.assertNotIn(temporary, text)

    def test_json_default_and_explicit_json_keep_the_same_machine_report(self):
        args = ["service-go-live-check", "--config", "missing.json", "--configured-instance"]
        outputs = [invoke_cli(*args, *extra).checked_stdout(self, status=1) for extra in ([], ["--format", "json"])]
        self.assertEqual(outputs[0], outputs[1])
        report = json.loads(outputs[0])
        self.assertEqual(report["schema_version"], "skill2workflow-go-live-check-0.1.0")
        self.assertEqual(report["configured_instance"], {"status": "not_checked"})

    def test_text_reports_only_fixed_guidance_for_blockers_and_notes(self):
        from skill2workflow.go_live import render_go_live_text

        report = {
            "status": "not_ready",
            "local_doctor": {"status": "ready", "failed_check_ids": []},
            "service_probe": {"status": "ready"},
            "configured_instance": {"status": "matched"},
            "operational_readiness": {
                "status": "attention",
                "blocking_reasons": ["workflow_artifacts_attention", "audit_integrity_not_valid",
                                     "offline_backup_unavailable", "private-reason-canary\x1b[2J"],
                "operator_notes": ["offline_backup_requires_stop", "private-note-canary"],
            },
            "private": "private-value-canary",
        }
        before = json.dumps(report)
        text = render_go_live_text(report)
        self.assertEqual(json.dumps(report), before)
        self.assertTrue(text.startswith("Go-live: BLOCKED\n"))
        self.assertIn("PASS  Configured workspace", text)
        self.assertIn("FAIL  Operational readiness", text)
        for instruction in ("service-workflow-artifacts", "service-audit-integrity",
                            "service-backup-readiness", "Stop the service before making an offline backup"):
            self.assertIn(instruction, text)
        self.assertNotIn("private-", text)
        self.assertNotIn("\x1b", text)

    def test_text_distinguishes_skipped_and_unavailable_checks(self):
        from skill2workflow.go_live import render_go_live_text

        common = {
            "local_doctor": {"status": "ready"},
            "service_probe": {"status": "not_checked"},
            "operational_readiness": {"status": "not_checked"},
        }
        cases = (
            ({"status": "not_ready", "configured_instance": {"status": "port_not_configured"}},
             "FAIL  Configured workspace", "nonzero loopback port"),
            ({"status": "not_ready", "lark_tenant_credential": {"status": "not_ready", "reason": "not_configured"}},
             "FAIL  Feishu credential", "not configured for this deployment"),
            ({"status": "not_ready", "service_probe": {"status": "not_ready"}},
             "FAIL  Service probe", "responded but is not ready"),
            ({"status": "not_ready", "service_probe": {"status": "unavailable"}},
             "UNAVAILABLE  Service probe", "configured listener"),
            ({"status": "unavailable", "service_probe": {"status": "ready"},
              "operational_readiness": {"status": "unavailable"}},
             "UNAVAILABLE  Operational readiness", "protected readiness route"),
            ({"status": "ready", "service_probe": {"status": "ready"}, "operational_readiness": {"status": "ready"}},
             "Go-live: READY", "checked independently"),
        )
        for changes, stage, guidance in cases:
            with self.subTest(stage=stage):
                text = render_go_live_text({**common, **changes})
                self.assertIn(stage, text)
                self.assertIn(guidance, text)
