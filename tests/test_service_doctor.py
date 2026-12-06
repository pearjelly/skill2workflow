import json
import socket
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.smoke import check_workspace_smoke
from skill2workflow.cli import main
from skill2workflow.service import RuntimeService, _RuntimeListener, load_service_config
from skill2workflow.service_bootstrap import initialize_service_workspace
from skill2workflow.service_doctor import diagnose_service
from tests.support.cli import invoke_cli


class ServiceDoctorTests(TestCase):
    def test_lark_tenant_descriptor_doctor_stays_local_and_does_not_exchange(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(
                root,
                port=0,
                lark_app_id="cli_example",
                lark_app_secret_handle="lark_app_secret",
            )
            secret = root / "secrets" / "connectors" / "lark_app_secret"
            secret.write_text("private-app-secret", encoding="utf-8")
            secret.chmod(0o600)
            before = _workspace_snapshot(root)
            with patch("skill2workflow.credentials.request_bytes") as exchange:
                result = diagnose_service(Path(initialized["config_file"]))
            after = _workspace_snapshot(root)

        self.assertEqual(result["status"], "ready")
        exchange.assert_not_called()
        self.assertEqual(before, after)

    def test_doctor_checks_tenant_startup_policy_without_opening_its_database(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialized = initialize_service_workspace(root / "runtime", port=0)
            path = Path(initialized["config_file"])
            config = json.loads(path.read_bytes())
            policy = root / "access.json"
            state = root / "tenant-state"
            state.mkdir(mode=0o700)
            secrets = root / "tenant-credentials"
            secrets.mkdir(mode=0o700)
            profile = root / "adapters.json"
            notifications = root / "outbound.json"
            workspace = {"state_dir": str(state), "credential_dir": str(secrets), "adapters_file": str(profile)}
            access = {"workspaces": {"customer": workspace}}
            policy.write_text(json.dumps(access))
            policy.chmod(0o600)
            config["auth"]["access_file"] = str(policy)
            path.write_text(json.dumps(config))
            for change, failed in (("missing profiles", "credentials"), ("invalid notification", "credentials"),
                                   ("missing key", "auth"), ("missing state", "state")):
                with self.subTest(change=change):
                    if change == "invalid notification":
                        profile.write_text("{}")
                        profile.chmod(0o600)
                        workspace["notifications_file"] = str(notifications)
                        notifications.write_text("[]")
                        notifications.chmod(0o600)
                    elif change == "missing key":
                        del workspace["notifications_file"]
                        access["keys"] = [{"actor_id": "jane", "tenant_id": "customer", "role": "viewer",
                                           "token_file": str(root / "private-missing-key")}]
                    elif change == "missing state":
                        del access["keys"]
                        workspace["state_dir"] = str(root / "absent")
                    policy.write_text(json.dumps(access))
                    before = _workspace_snapshot(root)
                    report = diagnose_service(path, check_bind=False)
                    self.assertEqual(_workspace_snapshot(root), before)
                    self.assertEqual(report["status"], "not_ready")
                    self.assertEqual([c["id"] for c in report["checks"] if c["status"] == "failed"], [failed])
                    self.assertNotIn(str(root), json.dumps(report))

    def test_running_service_mode_skips_only_the_bind_check(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, port=0)

            result = diagnose_service(
                Path(initialized["config_file"]), check_bind=False
            )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["checks"][-1], {
            "id": "bind",
            "status": "skipped",
            "code": "running_service",
        })
        self.assertTrue(
            all(check["status"] == "passed" for check in result["checks"][:-1])
        )

    def test_ready_workspace_has_fixed_secret_free_checks_without_mutation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            token = "doctor-secret-value-0123456789abcdef"
            initialized = initialize_service_workspace(
                root,
                port=0,
                token_factory=lambda: token,
            )
            before = _workspace_snapshot(root)

            result = diagnose_service(Path(initialized["config_file"]))

            after = _workspace_snapshot(root)

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["schema_version"], "skill2workflow-service-doctor-result-0.1.0")
        self.assertEqual(
            [check["id"] for check in result["checks"]],
            ["config", "auth", "credentials", "state", "bind"],
        )
        self.assertTrue(all(check["status"] == "passed" for check in result["checks"]))
        self.assertNotIn(token, json.dumps(result))
        self.assertEqual(before, after)

    def test_unsafe_credential_directory_and_busy_port_fail_independently(self):
        with TemporaryDirectory() as temporary:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, port=port)
            (root / "secrets" / "connectors").chmod(0o755)
            try:
                result = diagnose_service(Path(initialized["config_file"]))
            finally:
                listener.close()

        checks = {check["id"]: check for check in result["checks"]}
        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(checks["credentials"], {
            "id": "credentials",
            "status": "failed",
            "code": "unsafe_permissions",
        })
        self.assertEqual(checks["bind"], {
            "id": "bind",
            "status": "failed",
            "code": "address_unavailable",
        })
        self.assertEqual(checks["auth"]["status"], "passed")
        self.assertEqual(checks["state"]["status"], "passed")

    def test_bind_check_agrees_with_runtime_on_a_recently_closed_listener(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            with _RuntimeListener("localhost", 0).socket as server:
                host, port = server.getsockname()
                initialized = initialize_service_workspace(root, host="localhost", port=port)
                config_file = Path(initialized["config_file"])
                active = diagnose_service(config_file)
                self.assertEqual(active["checks"][-1]["code"], "address_unavailable")
                with socket.create_connection((host, port), timeout=2) as client:
                    accepted, _ = server.accept()
                    with accepted:
                        # Put the server side into TIME_WAIT, not the client.
                        accepted.settimeout(2)
                        accepted.shutdown(socket.SHUT_WR)
                        self.assertEqual(client.recv(1), b"")
                        client.shutdown(socket.SHUT_WR)
                        self.assertEqual(accepted.recv(1), b"")

            before = _workspace_snapshot(root)
            report = diagnose_service(config_file)
            with _RuntimeListener("localhost", port).socket as restarted:
                self.assertEqual(restarted.getsockname(), (host, port))
            self.assertEqual(report["checks"][-1], {
                "id": "bind", "status": "passed", "code": "address_available",
            })
            self.assertEqual(_workspace_snapshot(root), before)

    def test_bind_check_detects_listen_failure_and_closes_the_socket(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", host="localhost", port=0)
            bound = []

            def fail_to_listen(listener, *_):
                self.assertEqual(listener.getsockname()[0], "127.0.0.1")
                bound.append(listener)
                raise OSError("private listener failure")

            with patch.object(socket.socket, "listen", new=fail_to_listen), \
                    patch.object(socket, "create_server", wraps=socket.create_server) as create:
                report = diagnose_service(Path(initialized["config_file"]))
            create.assert_called_once_with(("127.0.0.1", 0), family=socket.AF_INET)
            self.assertEqual(report["checks"][-1], {
                "id": "bind", "status": "failed", "code": "address_unavailable",
            })
            self.assertEqual([sock.fileno() for sock in bound], [-1])
            self.assertNotIn("private listener failure", json.dumps(report))

    def test_text_doctor_has_fixed_guidance_and_the_same_exit_as_json(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "private-workspace-canary"
            token = "private-token-canary-0123456789abcdef"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                initialized = initialize_service_workspace(root, port=listener.getsockname()[1], token_factory=lambda: token)
                config_file = initialized["config_file"]
                (root / "secrets" / "connectors").chmod(0o755)
                before = _workspace_snapshot(root)
                machine = _doctor_cli(config_file)
                self.assertEqual(_doctor_cli(config_file, "--format", "json"), machine)
                status, text, stderr = _doctor_cli(config_file, "--format", "text")
                self.assertEqual((status, stderr), (machine[0], ""))
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(machine[1])["status"], "not_ready")
                for phrase in ("NOT READY", "unsafe_permissions", "owner", "address_unavailable",
                               "loopback port", "service-go-live-check"):
                    self.assertIn(phrase, text)
                for private in (str(root), token, "private-workspace-canary"):
                    self.assertNotIn(private, text)
                self.assertEqual(_workspace_snapshot(root), before)

            (root / "secrets" / "connectors").chmod(0o700)
            status, text, stderr = _doctor_cli(config_file, "--format", "text")
            self.assertEqual((status, stderr), (0, ""))
            self.assertEqual(text.splitlines()[0], "Service pre-start checks: READY")
            self.assertIn("initializable", text)
            self.assertIn("does not reserve", text)

    def test_text_doctor_explains_skipped_checks_without_echoing_invalid_config(self):
        with TemporaryDirectory() as temporary:
            config_file = Path(temporary) / "private-config-canary.json"
            config_file.write_text('{"private-value-canary": true}', encoding="utf-8")
            status, text, stderr = _doctor_cli(str(config_file), "--format", "text")
        self.assertEqual((status, stderr), (1, ""))
        self.assertIn("Service pre-start checks: NOT READY", text)
        self.assertIn("Configuration [invalid]", text)
        self.assertEqual(text.count("[blocked_by_config]"), 4)
        self.assertNotIn("canary", text)

    def test_invalid_config_returns_machine_readable_failure_and_skips_dependents(self):
        with TemporaryDirectory() as temporary:
            config = Path(temporary) / "service.json"
            config.write_text("{}", encoding="utf-8")
            exit_code, stdout, stderr = invoke_cli("service-doctor", "--config", str(config))

        result = json.loads(stdout)
        self.assertEqual(exit_code, 1)
        self.assertEqual(stderr, "")
        self.assertEqual(result["status"], "not_ready")
        self.assertEqual(result["checks"][0], {
            "id": "config",
            "status": "failed",
            "code": "invalid",
        })
        self.assertTrue(
            all(check["status"] == "skipped" for check in result["checks"][1:])
        )
        self.assertNotIn(str(config), stdout)

    def test_corrupt_initialized_state_and_socket_creation_return_fixed_failures(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, port=0)
            config_file = Path(initialized["config_file"])
            service = RuntimeService(load_service_config(config_file))
            service._server.server_close()
            # Corrupt the active registry itself, including when its newest
            # committed pages are still in the WAL.
            with service.control_plane.store._connection() as connection:
                connection.execute("drop table workflow_versions")

            corrupt = diagnose_service(config_file)
            with patch(
                "socket.socket",
                side_effect=OSError("socket unavailable"),
            ):
                no_socket = diagnose_service(config_file)

        corrupt_checks = {check["id"]: check for check in corrupt["checks"]}
        socket_checks = {check["id"]: check for check in no_socket["checks"]}
        self.assertEqual(corrupt["status"], "not_ready")
        self.assertEqual(corrupt_checks["state"], {
            "id": "state",
            "status": "failed",
            "code": "invalid",
        })
        self.assertEqual(socket_checks["bind"], {
            "id": "bind",
            "status": "failed",
            "code": "address_unavailable",
        })

    def test_doctor_refuses_a_different_layout_from_the_one_it_admitted(self):
        from skill2workflow import service
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
        from tests.test_state_migration import _populate_state

        with TemporaryDirectory() as tmp:
            initialized = initialize_service_workspace(Path(tmp) / "runtime", port=0)
            cfg = Path(initialized["config_file"])
            state = Path(load_service_config(cfg).state_dir)
            _populate_state(state)
            service.mark_service_state_initialized(state)
            marker = state / "state-layout.json"
            unified_marker = marker.replace(Path(tmp) / "unified-marker")
            write_state_layout_marker(state, layout=SPLIT_STATE_LAYOUT_VERSION)
            _populate_state(state)
            service.mark_service_state_initialized(state)
            check = service.inspect_state_backup_readiness

            def cutover(*args, **kwargs):
                unified_marker.replace(marker)
                return check(*args, **kwargs)

            with patch.object(service, "inspect_state_backup_readiness", side_effect=cutover):
                report = diagnose_service(cfg, check_bind=False)
            self.assertEqual(report["checks"][3], {"id": "state", "status": "failed", "code": "invalid"})
            self.assertEqual(diagnose_service(cfg, check_bind=False)["status"], "ready")

    def test_real_process_smoke_proves_read_only_failure_diagnostics(self):
        check_workspace_smoke(self, "service_doctor_smoke.py", 30, private=("secret",))


def _workspace_snapshot(root: Path):
    snapshot = []
    for path in sorted([root, *root.rglob("*")], key=lambda item: str(item)):
        details = path.lstat()
        snapshot.append(
            (
                str(path.relative_to(root)),
                details.st_mode,
                details.st_size,
                details.st_mtime_ns,
                path.read_bytes() if path.is_file() else None,
            )
        )
    return snapshot


def _doctor_cli(config_file, *flags):
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            status = main(["service-doctor", "--config", config_file, *flags])
        except SystemExit as error:
            status = error.code
    return status, stdout.getvalue(), stderr.getvalue()
