import json
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.docker_service_smoke import (
    _complete_restored_recovery_run, _recovery_state_checksums, _seed_waiting_recovery_run,
    _verify_waiting_recovery_run, _write_waiting_recovery_workflow,
)
from skill2workflow import operational_readiness
from skill2workflow import run_audit_scan
from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.go_live import assess_go_live
from skill2workflow.operational_readiness import build_operational_readiness_report, workspace_readiness_proof
from skill2workflow.service import RuntimeService, load_service_config, mark_service_state_initialized
from skill2workflow.service_bootstrap import initialize_service_workspace
from skill2workflow.service_client import ServiceActionError, fetch_workspace_operational_readiness
from tests.test_approval_review import _invoke
from tests.support.runtime import serving_address as _runtime
from tests.test_service import AUTH_TOKEN, _get_json, _post_json, _service_config, _workflow


@contextmanager
def _configured_runtime(config_path, *client_config_paths):
    # Advertise the port allocated to the live listener in every workspace being compared.
    config = load_service_config(config_path)
    with _runtime(replace(config, port=0)) as address:
        for path in (config_path, *client_config_paths):
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["service"]["port"] = address[1]
            path.write_text(json.dumps(payload), encoding="utf-8")
        yield address


def _audit_gate_fixture(root):
    initialized = initialize_service_workspace(root / "workspace", port=0)
    path = Path(initialized["config_file"])
    config = load_service_config(path)
    control = LocalControlPlane(config.state_dir, storage="sqlite")
    control.publish_workflow(_workflow())
    run = control.run_published_workflow("workflow_service", "0.1.0")
    return path, config, control, run


def _readiness_fixture(root):
    with _runtime(_service_config(root)) as (host, port):
        status, report = _get_json(f"http://{host}:{port}/api/v1/operational-readiness", token=AUTH_TOKEN)
    if status != 200:
        raise AssertionError(f"operational readiness returned {status}")
    return report


class ConfiguredGoLiveTests(TestCase):
    def test_dispatch_hold_gate_checks_loaded_process_not_just_the_edited_config(self):
        with TemporaryDirectory(prefix="private-dispatch-hold-") as tmp:
            path, _, control, _ = _audit_gate_fixture(Path(tmp))
            base = ["service-go-live-check", "--config", str(path), "--configured-instance"]
            strict = base + ["--require-recurring-dispatch-held", "--require-clean-run-audit"]
            with _configured_runtime(path):
                payload = json.loads(path.read_text(encoding="utf-8"))
                payload["runtime"]["recurring_dispatch_enabled"] = False
                path.write_text(json.dumps(payload), encoding="utf-8")
                before = control.list_audit_events()
                code, output, errors = _invoke(base)
                self.assertEqual((code, errors), (0, ""))
                self.assertNotIn("recurring_dispatch", json.loads(output))
                code, output, errors = _invoke(strict)
                self.assertEqual((code, errors), (1, ""))
                report = json.loads(output)
                self.assertEqual(report["status"], "not_ready")
                self.assertEqual(report["configured_instance"], {"status": "matched"})
                self.assertEqual(report["recurring_dispatch"], {"status": "enabled"})
                self.assertEqual(report["run_audit"]["status"], "not_checked")
                self.assertNotIn(tmp, output)
                code, text, errors = _invoke(strict + ["--format", "text"])
                self.assertEqual((code, errors), (1, ""))
                self.assertIn("FAIL  Recurring dispatch hold", text)
                self.assertIn("restart", text)
                self.assertEqual(control.list_audit_events(), before)
            with _configured_runtime(path):
                code, output, errors = _invoke(strict)
                self.assertEqual((code, errors), (0, ""))
                report = json.loads(output)
                self.assertEqual(report["recurring_dispatch"], {"status": "held"})
                self.assertEqual(report["run_audit"]["status"], "clean")
                self.assertEqual(report["configured_instance"], {"status": "matched"})
                payload = json.loads(path.read_text(encoding="utf-8"))
                payload["runtime"]["recurring_dispatch_enabled"] = True
                path.write_text(json.dumps(payload), encoding="utf-8")
                with patch("skill2workflow.go_live.fetch_service_probe") as probe:
                    code, output, errors = _invoke(strict)
                self.assertEqual((code, errors), (1, ""))
                self.assertEqual(json.loads(output)["recurring_dispatch"], {"status": "not_configured"})
                probe.assert_not_called()

    def test_dispatch_mode_read_is_opt_in_authenticated_and_strictly_versioned(self):
        with TemporaryDirectory() as tmp:
            path, config, control, _ = _audit_gate_fixture(Path(tmp))
            with _runtime(config) as (host, port):
                url = f"http://{host}:{port}/api/v1/operational-readiness"
                token = config.auth_token_file.read_text(encoding="utf-8").strip()
                request = {"challenge": "a" * 32,
                           "workspace_proof": workspace_readiness_proof(config.state_dir, "a" * 32)}
                before = control.list_audit_events()
                original = _post_json(url, request, token=token)
                self.assertEqual(original[0], 200)
                self.assertEqual(original[1]["schema_version"], "skill2workflow-workspace-readiness-0.1.0")
                self.assertNotIn("recurring_dispatch", original[1])
                code, report = _post_json(url, {**request, "include_recurring_dispatch": True}, token=token)
                self.assertEqual(code, 200)
                self.assertEqual(report, {**original[1], "schema_version": "skill2workflow-workspace-readiness-0.2.0",
                                          "recurring_dispatch": "enabled"})
                self.assertEqual(_post_json(url, {**request, "include_recurring_dispatch": True})[0], 401)
                for value in (False, None, 0, 1, "true", [], {}):
                    with self.subTest(value=value):
                        self.assertEqual(_post_json(url, {**request, "include_recurring_dispatch": value}, token=token),
                                         (400, {"error": "operational readiness workspace check rejected"}))
                self.assertEqual(control.list_audit_events(), before)

    def test_dispatch_hold_client_never_downgrades_or_guesses_a_legacy_reply(self):
        with TemporaryDirectory() as tmp:
            response = {"schema_version": "skill2workflow-workspace-readiness-0.2.0", "workspace": "matched",
                        "challenge": "a" * 32, "operational_readiness": _readiness_fixture(Path(tmp)),
                        "recurring_dispatch": "held"}
            variants = [
                {key: value for key, value in response.items() if key != "recurring_dispatch"},
                {**response, "schema_version": "skill2workflow-workspace-readiness-0.1.0"},
                {**response, "challenge": "b" * 32},
                {**response, "recurring_dispatch": "private-response-canary"},
                {**response, "recurring_dispatch": False},
                {**response, "unknown": "private-response-canary"},
            ]
            for variant in variants:
                with self.subTest(response=variant), patch("secrets.token_hex", return_value="a" * 32), \
                        patch("skill2workflow.service_client._post_json", return_value=variant) as request:
                    with self.assertRaises(ServiceActionError) as rejected:
                        fetch_workspace_operational_readiness("http://127.0.0.1:8080", Path("token"), Path(tmp),
                                                              require_recurring_dispatch_held=True)
                    request.assert_called_once()
                    self.assertIs(request.call_args.args[3]["include_recurring_dispatch"], True)
                    self.assertTrue(request.call_args.kwargs["reject_duplicate_keys"])
                    self.assertNotIn("canary", str(rejected.exception))

    def test_dispatch_hold_gate_rejects_unsupported_services_without_fallback(self):
        with TemporaryDirectory(prefix="private-hold-gate-") as tmp:
            path, _, _, _ = _audit_gate_fixture(Path(tmp))
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["runtime"]["recurring_dispatch_enabled"] = False
            path.write_text(json.dumps(payload), encoding="utf-8")
            args = ["service-go-live-check", "--config", str(path), "--configured-instance",
                    "--require-recurring-dispatch-held"]
            with _configured_runtime(path), \
                    patch("skill2workflow.service_client._post_json",
                          side_effect=ServiceActionError("private-transport-canary", status_code=400)) as request:
                code, output, errors = _invoke(args)
                self.assertEqual((code, errors), (1, ""))
                report = json.loads(output)
                self.assertEqual(report["status"], "unavailable")
                self.assertEqual(report["recurring_dispatch"], {"status": "unavailable"})
                self.assertNotIn("canary", output)
                request.assert_called_once()
                self.assertIs(request.call_args.args[3]["include_recurring_dispatch"], True)
            with patch("skill2workflow.go_live.fetch_service_probe") as probe, \
                    patch("skill2workflow.go_live.fetch_workspace_operational_readiness") as protected:
                code, output, errors = _invoke([*args[:2], str(Path(tmp) / "missing.json"), *args[3:]])
            self.assertEqual((code, errors), (1, ""))
            self.assertEqual(json.loads(output)["recurring_dispatch"], {"status": "not_checked"})
            probe.assert_not_called()
            protected.assert_not_called()
            with patch("skill2workflow.go_live.fetch_service_probe",
                       return_value={"status": "ready", "health": {"status": "ok"}, "readiness": {"status": "ready"}}), \
                    patch("skill2workflow.go_live.fetch_workspace_operational_readiness", side_effect=KeyboardInterrupt):
                self.assertEqual(_invoke(args), (130, "", "go-live check interrupted\n"))
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as rejected:
                main(["service-go-live-check", "--config", str(path), "--require-recurring-dispatch-held",
                      "--service-url", "https://service.example", "--auth-token-file", "not-read"])
            self.assertEqual((rejected.exception.code, output.getvalue()), (2, ""))
            self.assertIn("--require-recurring-dispatch-held requires --configured-instance", errors.getvalue())

    def test_run_audit_gate_is_opt_in_and_blocks_a_valid_chain_with_missing_events(self):
        with TemporaryDirectory(prefix="private-go-live-audit-") as tmp:
            path, _, control, run = _audit_gate_fixture(Path(tmp))
            base = ["service-go-live-check", "--config", str(path), "--configured-instance"]
            strict = base + ["--require-clean-run-audit"]
            with _configured_runtime(path):
                code, output, errors = _invoke(strict)
                self.assertEqual((code, errors), (0, ""))
                self.assertEqual(json.loads(output)["run_audit"],
                                 {"status": "clean", "checked_runs": 1, "attention_runs": 0})
                gap = "run_private_go_live_gap"
                control.executor.store.save({**run, "run_id": gap})
                audits = control.list_audit_events()
                code, output, errors = _invoke(base)
                self.assertEqual((code, errors), (0, ""))
                self.assertNotIn("run_audit", json.loads(output))
                code, output, errors = _invoke(strict)
                self.assertEqual((code, errors), (1, ""))
                report = json.loads(output)
                self.assertEqual(report["status"], "not_ready")
                self.assertEqual(report["configured_instance"], {"status": "matched"})
                self.assertEqual(report["operational_readiness"]["status"], "ready")
                self.assertEqual(report["run_audit"],
                                 {"status": "attention", "checked_runs": 2, "attention_runs": 1})
                self.assertNotIn(gap, output)
                self.assertNotIn(tmp, output)
                code, text, errors = _invoke(strict + ["--format", "text"])
                self.assertEqual((code, errors), (1, ""))
                self.assertIn("FAIL  Run audit coverage", text)
                self.assertIn("Do not replay", text)
                self.assertEqual(control.list_audit_events(), audits)

    def test_run_audit_gate_never_accepts_partial_or_changing_live_state(self):
        with TemporaryDirectory(prefix="private-go-live-scan-") as tmp:
            path, config, control, run = _audit_gate_fixture(Path(tmp))
            for ordinal in range(32):
                control.executor.store.save({**run, "run_id": f"run_private_{ordinal:02d}"})
            # Let the independent writer commit while the live reader holds
            # its snapshot. Rollback-journal mode makes the writer wait instead.
            database = config.state_dir / "state.sqlite3"
            with closing(sqlite3.connect(database)) as setup:
                self.assertEqual(setup.execute("pragma journal_mode=wal").fetchone(), ("wal",))
            args = ["service-go-live-check", "--config", str(path), "--configured-instance", "--require-clean-run-audit"]
            with _configured_runtime(path):
                with patch.object(run_audit_scan, "MAX_LIVE_RUN_AUDIT_BATCHES", 1):
                    code, output, errors = _invoke(args)
                self.assertEqual((code, errors), (1, ""))
                partial = json.loads(output)
                self.assertEqual(partial["status"], "not_ready")
                self.assertEqual(partial["run_audit"]["status"], "incomplete")
                self.assertEqual(partial["run_audit"]["checked_runs"], 32)
                self.assertNotIn("cursor", output)

                read = control.executor.store._read_run_audit_page

                def change_after_first_read(*args, **kwargs):
                    page = read(*args, **kwargs)
                    if not kwargs.get("after_run_id"):
                        subprocess.run([sys.executable, "-I", "-c",
                                        "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
                                        "db.execute('create table synthetic_scan_write(n integer)'); db.commit(); db.close()",
                                        str(database)], check=True, timeout=5)
                    return page

                with patch("skill2workflow.storage.SqliteRunStore._read_run_audit_page", side_effect=change_after_first_read) as pages:
                    code, output, errors = _invoke(args)
                # A writer timeout can yield the same public "unavailable";
                # prove the independent commit and continued snapshot read.
                with closing(sqlite3.connect(database)) as check:
                    self.assertIsNotNone(check.execute(
                        "select 1 from sqlite_master where type='table' and name='synthetic_scan_write'"
                    ).fetchone(), "concurrent writer did not commit")
                self.assertEqual(pages.call_count, 2)
                self.assertEqual((code, errors), (1, ""))
                changed = json.loads(output)
                self.assertEqual(changed["status"], "unavailable")
                self.assertEqual(changed["run_audit"],
                                 {"status": "unavailable", "checked_runs": None, "attention_runs": None})
                self.assertNotIn(tmp, output)

    def test_run_audit_gate_requires_workspace_match_and_reports_interrupt_without_a_pass(self):
        with TemporaryDirectory() as tmp:
            path, _, _, _ = _audit_gate_fixture(Path(tmp))
            base = ["service-go-live-check", "--config", str(path), "--require-clean-run-audit"]
            output, errors = StringIO(), StringIO()
            with patch("skill2workflow.go_live.fetch_service_probe") as probe, \
                    redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                main(base + ["--service-url", "https://service.example", "--auth-token-file", "private-token"])
            self.assertEqual((raised.exception.code, output.getvalue()), (2, ""))
            self.assertIn("--require-clean-run-audit requires --configured-instance", errors.getvalue())
            probe.assert_not_called()
            args = base + ["--configured-instance"]
            with _configured_runtime(path):
                with patch("skill2workflow.go_live.fetch_workspace_operational_readiness",
                           side_effect=ServiceActionError(status_code=412)), \
                        patch("skill2workflow.go_live.scan_live_run_audit", create=True) as scan:
                    code, output, errors = _invoke(args)
                self.assertEqual((code, errors), (1, ""))
                self.assertEqual(json.loads(output)["run_audit"]["status"], "not_checked")
                scan.assert_not_called()
                with patch("skill2workflow.run_audit_scan.SqliteRunStore._read_run_audit_page", side_effect=KeyboardInterrupt):
                    code, output, errors = _invoke(args)
                self.assertEqual((code, output, errors), (130, "", "go-live check interrupted\n"))

    def test_go_live_never_passes_an_authenticated_contradictory_report(self):
        with TemporaryDirectory(prefix='private-readiness-') as tmp:
            root = Path(tmp)
            initialized = initialize_service_workspace(root / 'workspace', port=0)
            config_path = Path(initialized['config_file'])
            config = load_service_config(config_path)
            base = ['service-go-live-check', '--config', str(config_path)]

            def contradictory(service):
                report = build_operational_readiness_report(service)
                report['checks']['audit_integrity']['status'] = 'invalid'
                return report

            with _configured_runtime(config_path) as (_, port):
                explicit = ['--service-url', f'http://127.0.0.1:{port}', '--auth-token-file', str(config.auth_token_file)]
                self.assertEqual(_invoke(base + ['--configured-instance'])[0], 0)
                with patch('skill2workflow.service.build_operational_readiness_report', side_effect=contradictory):
                    for args in (explicit, ['--configured-instance']):
                        with self.subTest(mode=args[0]):
                            code, stdout, stderr = _invoke(base + args)
                            self.assertEqual((code, stderr), (1, ''))
                            report = json.loads(stdout)
                            self.assertEqual(report['status'], 'unavailable')
                            self.assertEqual(report['service_probe']['status'], 'ready')
                            self.assertEqual(report['operational_readiness']['status'], 'unavailable')
                            self.assertNotIn(tmp, stdout)
                            if args[0] == '--configured-instance':
                                self.assertEqual(report['configured_instance']['status'], 'unavailable')

    def test_report_checks_service_readiness_after_scanning_artifacts(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            artifact = operational_readiness._artifact_check

            def drain_during_report(service):
                result = artifact(service)
                service.begin_shutdown()
                return result

            with _runtime(config) as (host, port), \
                    patch('skill2workflow.operational_readiness._artifact_check', side_effect=drain_during_report):
                code, report = _get_json(f'http://{host}:{port}/api/v1/operational-readiness', AUTH_TOKEN)
                self.assertEqual(code, 200)
                self.assertIn(report['service']['status'], ('draining', 'stopped'))
                self.assertFalse(report['service']['ready'])
                self.assertEqual(report['status'], 'attention')
                self.assertIn('service_not_ready', report['blocking_reasons'])

    def test_running_service_refuses_proof_for_a_replacement_at_its_configured_path(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            root = Path(tmp)
            initialized = initialize_service_workspace(root / 'workspace', port=0)
            config = load_service_config(Path(initialized['config_file']))
            other = initialize_service_workspace(root / 'other', port=0)
            other_config = load_service_config(Path(other['config_file']))
            with _runtime(other_config):
                pass  # Give the replacement a valid initialized SQLite layout.
            token = config.auth_token_file.read_text(encoding='utf-8').strip()
            state = config.state_dir
            original = root / 'original'
            challenge = 'a' * 32

            def replace_state():
                state.rename(original)
                other_config.state_dir.rename(state)

            def restore_original():
                state.rename(other_config.state_dir)
                original.rename(state)

            with _runtime(config) as (_, port):
                url = f'http://127.0.0.1:{port}/api/v1/operational-readiness'
                request = {'challenge': challenge, 'workspace_proof': workspace_readiness_proof(state, challenge)}
                self.assertEqual(_post_json(url, request, token=token)[0], 200)
                replace_state()
                try:
                    request['workspace_proof'] = workspace_readiness_proof(state, challenge)
                    with patch('skill2workflow.service.build_operational_readiness_report',
                               wraps=build_operational_readiness_report) as aggregate:
                        refused = _post_json(url, request, token=token)
                    self.assertEqual(refused, (412, {'error': 'operational readiness workspace mismatch'}))
                    aggregate.assert_not_called()
                finally:
                    restore_original()
                request['workspace_proof'] = workspace_readiness_proof(state, challenge)

                def replace_during_report(service):
                    report = build_operational_readiness_report(service)
                    replace_state()
                    return report

                try:
                    with patch('skill2workflow.service.build_operational_readiness_report', side_effect=replace_during_report):
                        refused = _post_json(url, request, token=token)
                    self.assertEqual(refused, (412, {'error': 'operational readiness workspace mismatch'}))
                finally:
                    if original.exists():
                        restore_original()
                self.assertEqual(_post_json(url, request, token=token)[0], 200)

    def test_service_does_not_bind_if_workspace_changes_during_initialization(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            parent = Path(tmp)
            initialized = initialize_service_workspace(parent / 'workspace', port=0)
            config = load_service_config(Path(initialized['config_file']))

            def replace_on_initialization(state):
                mark_service_state_initialized(state)
                state.rename(parent / 'original')
                state.mkdir(mode=0o700)

            with patch('skill2workflow.service.mark_service_state_initialized', side_effect=replace_on_initialization), \
                    patch('skill2workflow.service.socket.create_server') as listener:
                with self.assertRaisesRegex(ValueError, '^service state directory changed during startup$'):
                    RuntimeService(config)
            listener.assert_not_called()
            self.assertEqual(list(config.state_dir.iterdir()), [])

    def test_workspace_client_refuses_a_match_after_its_local_path_changes(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            parent = Path(tmp)
            state = parent / 'state'
            readiness = _readiness_fixture(parent)

            def swap_while_in_flight(_url, _token, _route, request, **kwargs):
                state.rename(parent / 'moved')
                state.mkdir()
                return {'schema_version': 'skill2workflow-workspace-readiness-0.1.0',
                        'workspace': 'matched', 'challenge': request['challenge'], 'operational_readiness': readiness}

            with patch('skill2workflow.service_client._post_json', side_effect=swap_while_in_flight):
                with self.assertRaises(ServiceActionError) as refused:
                    fetch_workspace_operational_readiness('http://127.0.0.1:8080', parent / 'token', state)
            self.assertEqual(refused.exception.status_code, 412)
            self.assertNotIn(tmp, str(refused.exception))

    def test_go_live_does_not_send_a_proof_for_a_directory_doctor_did_not_check(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            parent = Path(tmp)
            initialized = initialize_service_workspace(parent / 'workspace', port=8080)
            config_path = Path(initialized['config_file'])
            state = Path(initialized['state_dir'])

            def swap_after_doctor(_url):
                state.rename(parent / 'moved')
                state.mkdir(mode=0o700)
                return {'status': 'ready', 'health': {'status': 'ok'}, 'readiness': {'status': 'ready'}}

            with patch('skill2workflow.go_live.fetch_service_probe', side_effect=swap_after_doctor), \
                    patch('skill2workflow.service_client._post_json') as request:
                result = assess_go_live(config_path, configured_instance=True)
            self.assertEqual(result['status'], 'not_ready')
            self.assertEqual(result['configured_instance'], {'status': 'mismatch'})
            self.assertEqual(result['operational_readiness']['status'], 'not_checked')
            request.assert_not_called()

    def test_restored_service_matches_its_state_without_accepting_or_changing_original(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialized = initialize_service_workspace(root / 'workspace', port=0)
            config_path = Path(initialized['config_file'])
            config = load_service_config(config_path)
            workflow_path = root / 'waiting.workflow.json'
            checksum = _write_waiting_recovery_workflow(workflow_path)

            def cli(*args):
                code, output, errors = _invoke(list(args))
                self.assertEqual((code, errors), (0, ''))
                return output

            with _configured_runtime(config_path) as (_, port):
                self.assertEqual(assess_go_live(config_path, configured_instance=True)['status'], 'ready')
                fixture = _seed_waiting_recovery_run(cli, str(workflow_path), checksum, port, str(config.auth_token_file))

            backup = root / 'backup'
            restored = root / 'restored'
            self.assertEqual(create_state_backup(config.state_dir, backup)['status'], 'created')
            self.assertEqual(restore_state_backup(backup, restored)['status'], 'restored')
            restored_config = root / 'restored-service.json'
            payload = json.loads(config_path.read_text(encoding='utf-8'))
            payload['runtime']['state_dir'] = str(restored)
            restored_config.write_text(json.dumps(payload), encoding='utf-8')
            restored_config.chmod(0o600)

            with _configured_runtime(config_path) as (_, port):
                _verify_waiting_recovery_run(cli, fixture, port, str(config.auth_token_file))
            before = _recovery_state_checksums(config.state_dir)
            self.assertTrue(before['databases'])
            with _configured_runtime(restored_config, config_path) as (_, port):
                accepted = assess_go_live(restored_config, configured_instance=True)
                refused = assess_go_live(config_path, configured_instance=True)
                self.assertEqual((accepted['status'], accepted['configured_instance']['status']), ('ready', 'matched'))
                self.assertEqual((refused['status'], refused['configured_instance']['status']), ('not_ready', 'mismatch'))
                self.assertEqual(refused['service_probe']['status'], 'ready')
                self.assertEqual(refused['operational_readiness']['status'], 'not_checked')
                _complete_restored_recovery_run(cli, fixture, port, str(config.auth_token_file))
            self.assertEqual(_recovery_state_checksums(config.state_dir), before)

    def test_same_port_and_token_do_not_hide_a_different_workspace(self):
        with TemporaryDirectory(prefix='private-instance-') as tmp:
            root = Path(tmp)
            first = initialize_service_workspace(root / 'first', port=0)
            other = initialize_service_workspace(root / 'other', port=0)
            config_path = Path(first['config_file'])
            other_path = Path(other['config_file'])
            token_file = Path(first['token_file'])
            token = token_file.read_text(encoding='utf-8')
            Path(other['token_file']).write_text(token, encoding='utf-8')
            args = ['service-go-live-check', '--config', str(config_path), '--configured-instance']
            with _configured_runtime(other_path, config_path) as (_, port):
                url = f'http://127.0.0.1:{port}'
                self.assertEqual(assess_go_live(config_path, url, token_file)['status'], 'ready')
                code, stdout, stderr = _invoke(args)
                self.assertEqual((code, stderr), (1, ''))
                rejected = json.loads(stdout)
                self.assertEqual(rejected['status'], 'not_ready')
                self.assertEqual(rejected['configured_instance'], {'status': 'mismatch'})
                self.assertEqual(rejected['operational_readiness']['status'], 'not_checked')
                self.assertNotIn(str(root), stdout)
                self.assertNotIn(token.strip(), stdout)
                code, stdout, stderr = _invoke(args + ['--format', 'text'])
                self.assertEqual((code, stderr), (1, ''))
                self.assertTrue(stdout.startswith('Go-live: BLOCKED\n'))
                self.assertIn('FAIL  Configured workspace', stdout)
                self.assertIn('SKIP  Operational readiness', stdout)
                self.assertNotIn(str(root), stdout)
                self.assertNotIn(token.strip(), stdout)

            with _configured_runtime(config_path, other_path) as (_, port):
                code, stdout, stderr = _invoke(args)
                self.assertEqual((code, stderr), (0, ''))
                accepted = json.loads(stdout)
                self.assertEqual(accepted['status'], 'ready')
                self.assertEqual(accepted['configured_instance'], {'status': 'matched'})
                self.assertEqual(accepted['operational_readiness']['status'], 'ready')
                self.assertNotIn(str(root), stdout)
                self.assertNotIn(token.strip(), stdout)
                code, stdout, stderr = _invoke(args + ['--format', 'text'])
                self.assertEqual((code, stderr), (0, ''))
                self.assertTrue(stdout.startswith('Go-live: READY\n'))
                self.assertIn('PASS  Configured workspace', stdout)
                self.assertIn('PASS  Operational readiness', stdout)
                self.assertNotIn(str(root), stdout)
                self.assertNotIn(token.strip(), stdout)
                endpoint = f'http://127.0.0.1:{port}/api/v1/operational-readiness'
                proof = {'challenge': 'a' * 32, 'workspace_proof': '0' * 64}
                self.assertEqual(_post_json(endpoint, proof)[0], 401)
                self.assertEqual(_post_json(endpoint, proof, token=token.strip()),
                                 (412, {'error': 'operational readiness workspace mismatch'}))
                self.assertEqual(_post_json(endpoint, {**proof, 'extra': str(root)}, token=token.strip()),
                                 (400, {'error': 'operational readiness workspace check rejected'}))

    def test_configured_instance_rejects_ephemeral_port_before_network(self):
        with TemporaryDirectory() as tmp:
            initialized = initialize_service_workspace(Path(tmp) / 'workspace', port=0)
            with patch('skill2workflow.go_live.fetch_service_probe') as probe:
                result = assess_go_live(Path(initialized['config_file']), configured_instance=True)
            self.assertEqual(result['status'], 'not_ready')
            self.assertEqual(result['configured_instance'], {'status': 'port_not_configured'})
            self.assertEqual(result['service_probe']['status'], 'not_checked')
            probe.assert_not_called()

    def test_configured_mode_cannot_use_a_separately_supplied_address_or_token(self):
        args = ['service-go-live-check', '--config', 'service.json', '--configured-instance']
        for extra in (['--service-url', 'http://127.0.0.1:8080'], ['--auth-token-file', 'token']):
            with self.subTest(option=extra[0]), self.assertRaises(SystemExit) as error:
                _invoke(args + extra)
            self.assertEqual(error.exception.code, 2)

    def test_workspace_client_does_not_accept_a_stale_or_legacy_response(self):
        with TemporaryDirectory() as tmp:
            for response in (
                {'schema_version': 'skill2workflow-operational-readiness-0.1.0', 'status': 'ready'},
                {'schema_version': 'skill2workflow-workspace-readiness-0.1.0', 'workspace': 'matched',
                 'challenge': '0' * 32, 'operational_readiness': _readiness_fixture(Path(tmp))},
            ):
                with self.subTest(schema=response['schema_version']), \
                        patch('secrets.token_hex', return_value='a' * 32), \
                        patch('skill2workflow.service_client._post_json', return_value=response) as request:
                    with self.assertRaises(ServiceActionError):
                        fetch_workspace_operational_readiness('http://127.0.0.1:8080', Path('token'), Path(tmp))
                    request.assert_called_once()
                    self.assertTrue(request.call_args.kwargs['reject_duplicate_keys'])
                    self.assertEqual(request.call_args.args[3]['challenge'], 'a' * 32)
