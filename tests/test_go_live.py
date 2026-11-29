import json
import threading
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.go_live import assess_go_live
from skill2workflow.service import RuntimeService, load_service_config
from skill2workflow.service_bootstrap import initialize_service_workspace


class GoLiveTests(TestCase):
    def test_running_service_gate_uses_bind_skip_and_real_protected_checks(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, port=0)
            config_path = Path(initialized["config_file"])
            service = RuntimeService(load_service_config(config_path))
            ready = threading.Event()
            thread = threading.Thread(
                target=service.serve,
                kwargs={"ready_callback": lambda _service: ready.set()},
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            try:
                result = assess_go_live(
                    config_path,
                    "http://127.0.0.1:{}".format(service.server_address[1]),
                    Path(initialized["token_file"]),
                )
            finally:
                service.begin_shutdown()
                thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["local_doctor"]["skipped_check_ids"], ["bind"])
        self.assertEqual(result["service_probe"]["status"], "ready")
        self.assertEqual(result["operational_readiness"]["status"], "ready")

    def test_local_doctor_failure_skips_network_and_token_use(self):
        doctor = {
            "status": "not_ready",
            "checks": [
                {"id": "config", "status": "failed", "code": "invalid"},
                {"id": "auth", "status": "skipped", "code": "blocked_by_config"},
            ],
        }
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor) as diagnose, patch(
            "skill2workflow.go_live.fetch_service_probe"
        ) as probe, patch("skill2workflow.go_live.fetch_operational_readiness") as operational:
            result = assess_go_live(Path("service.json"), "https://service.example", Path("token"))

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["local_doctor"]["failed_check_ids"], ["config"])
        self.assertEqual(result["local_doctor"]["skipped_check_ids"], ["auth"])
        self.assertEqual(result["service_probe"]["status"], "not_checked")
        self.assertEqual(result["operational_readiness"]["status"], "not_checked")
        diagnose.assert_called_once_with(Path("service.json"), check_bind=False)
        probe.assert_not_called()
        operational.assert_not_called()

    def test_ready_path_composes_only_fixed_safe_summaries(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        probe = {
            "status": "ready",
            "health": {"status": "ok"},
            "readiness": {"status": "ready"},
        }
        operational = {
            "status": "ready",
            "blocking_reasons": [],
            "operator_notes": ["offline_backup_requires_stop"],
        }
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.fetch_service_probe", return_value=probe
        ), patch(
            "skill2workflow.go_live.fetch_operational_readiness", return_value=operational
        ) as fetch_operational:
            result = assess_go_live(Path("service.json"), "https://service.example", Path("token"))

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["service_probe"], {"status": "ready", "health": "ok", "readiness": "ready"})
        self.assertEqual(result["operational_readiness"], operational)
        fetch_operational.assert_called_once_with("https://service.example", Path("token"))

    def test_explicit_lark_credential_check_runs_after_doctor_and_short_circuits(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        credential = {
            "schema_version": "skill2workflow-lark-tenant-credential-check-0.1.0",
            "status": "not_ready",
            "provider": "lark_tenant_access_token",
            "reason": "credential_unavailable",
        }
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential", return_value=credential
        ) as check, patch("skill2workflow.go_live.fetch_service_probe") as probe, patch(
            "skill2workflow.go_live.fetch_operational_readiness"
        ) as operational:
            result = assess_go_live(
                Path("service.json"),
                "https://service.example",
                Path("token"),
                verify_lark_tenant_credential=True,
            )

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(
            result["lark_tenant_credential"],
            {
                "status": "not_ready",
                "provider": "lark_tenant_access_token",
                "reason": "credential_unavailable",
            },
        )
        self.assertEqual(result["service_probe"]["status"], "not_checked")
        self.assertEqual(result["operational_readiness"]["status"], "not_checked")
        check.assert_called_once_with(Path("service.json"))
        probe.assert_not_called()
        operational.assert_not_called()

    def test_explicit_ready_lark_credential_check_precedes_service_checks(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        credential = {"status": "ready", "reason": "validated"}
        probe = {"status": "ready", "health": {"status": "ok"}, "readiness": {"status": "ready"}}
        operational = {"status": "ready", "blocking_reasons": [], "operator_notes": []}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential", return_value=credential
        ) as check, patch("skill2workflow.go_live.fetch_service_probe", return_value=probe) as fetch_probe, patch(
            "skill2workflow.go_live.fetch_operational_readiness", return_value=operational
        ) as fetch_operational:
            result = assess_go_live(
                Path("service.json"),
                "https://service.example",
                Path("token"),
                verify_lark_tenant_credential=True,
            )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["lark_tenant_credential"]["reason"], "validated")
        check.assert_called_once_with(Path("service.json"))
        fetch_probe.assert_called_once_with("https://service.example")
        fetch_operational.assert_called_once_with("https://service.example", Path("token"))

    def test_explicit_lark_credential_check_normalizes_unexpected_provider_output(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential",
            return_value={"status": "ready", "reason": "private-provider-message"},
        ), patch("skill2workflow.go_live.fetch_service_probe") as probe:
            result = assess_go_live(
                Path("service.json"),
                "https://service.example",
                Path("token"),
                verify_lark_tenant_credential=True,
            )

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["lark_tenant_credential"]["reason"], "credential_unavailable")
        self.assertNotIn("private-provider-message", json.dumps(result))
        probe.assert_not_called()

    def test_explicit_lark_credential_check_rejects_inconsistent_ready_pair(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential",
            return_value={"status": "ready", "reason": "not_configured"},
        ), patch("skill2workflow.go_live.fetch_service_probe") as probe:
            result = assess_go_live(
                Path("service.json"),
                "https://service.example",
                Path("token"),
                verify_lark_tenant_credential=True,
            )

        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["lark_tenant_credential"]["reason"], "credential_unavailable")
        probe.assert_not_called()

    def test_explicit_lark_credential_check_stays_blocked_by_failed_doctor(self):
        doctor = {"status": "not_ready", "checks": [{"id": "config", "status": "failed", "code": "invalid"}]}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential"
        ) as check:
            result = assess_go_live(
                Path("service.json"),
                "https://service.example",
                Path("token"),
                verify_lark_tenant_credential=True,
            )

        self.assertEqual(result["lark_tenant_credential"]["reason"], "blocked_by_local_doctor")
        check.assert_not_called()

    def test_default_go_live_path_never_checks_lark_credential(self):
        doctor = {"status": "not_ready", "checks": [{"id": "config", "status": "failed", "code": "invalid"}]}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.check_lark_tenant_credential"
        ) as check:
            result = assess_go_live(Path("service.json"), "https://service.example", Path("token"))

        self.assertNotIn("lark_tenant_credential", result)
        check.assert_not_called()

    def test_probe_or_operational_failure_stays_redacted_and_non_ready(self):
        doctor = {"status": "ready", "checks": [{"id": "config", "status": "passed", "code": "valid"}]}
        unavailable_probe = {"status": "not_ready", "health": {"status": "ok"}, "readiness": {"status": "not_ready"}}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.fetch_service_probe", return_value=unavailable_probe
        ), patch("skill2workflow.go_live.fetch_operational_readiness") as operational:
            not_ready = assess_go_live(Path("service.json"), "https://service.example", Path("token"))
        self.assertEqual(not_ready["status"], "not_ready")
        self.assertEqual(not_ready["operational_readiness"]["status"], "not_checked")
        operational.assert_not_called()

        ready_probe = {"status": "ready", "health": {"status": "ok"}, "readiness": {"status": "ready"}}
        with patch("skill2workflow.go_live.diagnose_service", return_value=doctor), patch(
            "skill2workflow.go_live.fetch_service_probe", return_value=ready_probe
        ), patch("skill2workflow.go_live.fetch_operational_readiness", side_effect=ValueError("secret")):
            unavailable = assess_go_live(Path("service.json"), "https://service.example", Path("token"))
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
        stdout = StringIO()
        with patch("skill2workflow.cli.assess_go_live", return_value=report), redirect_stdout(stdout):
            exit_code = main(
                [
                    "service-go-live-check",
                    "--config", "service.json",
                    "--service-url", "https://service.example",
                    "--auth-token-file", "token",
                ]
            )
        self.assertEqual(exit_code, 1)
        self.assertEqual(json.loads(stdout.getvalue()), report)

    def test_cli_forwards_explicit_lark_credential_check_switch(self):
        report = {"schema_version": "skill2workflow-go-live-check-0.1.0", "status": "ready"}
        stdout = StringIO()
        with patch("skill2workflow.cli.assess_go_live", return_value=report) as assess, redirect_stdout(stdout):
            exit_code = main(
                [
                    "service-go-live-check",
                    "--config", "service.json",
                    "--service-url", "https://service.example",
                    "--auth-token-file", "token",
                    "--verify-lark-tenant-credential",
                ]
            )

        self.assertEqual(exit_code, 0)
        assess.assert_called_once_with(
            Path("service.json"),
            "https://service.example",
            Path("token"),
            verify_lark_tenant_credential=True,
        )


class GoLiveTextTests(TestCase):
    def test_text_cli_explains_doctor_refusal_without_contacting_service(self):
        with TemporaryDirectory(prefix="private-config-canary-") as temporary:
            args = ["service-go-live-check", "--config", str(Path(temporary) / "missing.json"),
                    "--configured-instance", "--format", "text"]
            stdout, stderr = StringIO(), StringIO()
            with patch("skill2workflow.go_live.fetch_service_probe") as probe, \
                    patch("skill2workflow.go_live.fetch_workspace_operational_readiness") as protected, \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(args)
            probe.assert_not_called()
            protected.assert_not_called()
        self.assertEqual((code, stderr.getvalue()), (1, ""))
        text = stdout.getvalue()
        self.assertTrue(text.startswith("Go-live: BLOCKED\n"))
        self.assertIn("FAIL  Local Doctor", text)
        self.assertIn("Configuration", text)
        self.assertIn("service-doctor --format text", text)
        self.assertIn("SKIP  Service probe", text)
        self.assertIn("SKIP  Operational readiness", text)
        self.assertNotIn(temporary, text)

    def test_json_default_and_explicit_json_keep_the_same_machine_report(self):
        args = ["service-go-live-check", "--config", "missing.json", "--configured-instance"]
        outputs = []
        for extra in ([], ["--format", "json"]):
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(main(args + extra), 1)
            outputs.append(stdout.getvalue())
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
