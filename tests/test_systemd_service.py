import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.deployment import UnitWorkspace
from tests.support.state import StateWorkspaceTestCase
from tests.support.smoke import check_workspace_smoke
from skill2workflow.service_bootstrap import initialize_service_workspace
from skill2workflow.systemd_service import write_systemd_service_unit
from scripts.systemd_service_smoke import _verify_systemd_unit


class SystemdServiceUnitTests(StateWorkspaceTestCase):
    def unit(self, **options):
        return UnitWorkspace(self.root, token_factory=lambda: "t" * 48, **options)

    def test_writes_one_hardened_non_overwriting_unit_without_secret_value(self):
        unit = self.unit(executable=self.root / "bin" / "skill2workflow", script="#!/bin/sh\nexit 0\n")
        output = self.root / "skill2workflow-team-a.service"

        result = unit.write(output, service_group="operators")

        content = output.read_text(encoding="utf-8")
        output_mode = output.stat().st_mode & 0o777

        self.assertEqual(
            result["schema_version"],
            "skill2workflow-systemd-service-unit-result-0.1.0",
        )
        self.assertEqual(result["status"], "written")
        self.assertEqual(result["unit_name"], "skill2workflow-team-a.service")
        self.assertEqual(output_mode, 0o644)
        self.assertIn("[Unit]", content)
        self.assertIn("[Service]", content)
        self.assertIn("[Install]", content)
        self.assertIn("User=workflow", content)
        self.assertIn("Group=operators", content)
        executable_path = unit.executable.resolve()
        config_path = unit.config.resolve()
        state_path = unit.state.resolve()
        self.assertIn(f"ExecStart={executable_path} service --config {config_path}", content)
        self.assertIn(f"ReadWritePaths={state_path}", content)
        self.assertIn(f"ReadOnlyPaths={config_path}", content)
        self.assertIn("UMask=0077", content)
        self.assertIn("StandardOutput=journal", content)
        self.assertIn("StandardError=journal", content)
        self.assertIn("NoNewPrivileges=yes", content)
        self.assertIn("ProtectSystem=strict", content)
        self.assertIn("ProtectHome=read-only", content)
        self.assertIn("PrivateTmp=yes", content)
        self.assertIn("RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", content)
        self.assertIn("SendSIGKILL=no", content)
        self.assertIn("WantedBy=multi-user.target", content)
        self.assertNotIn("t" * 48, content)
        self.assertNotIn("Environment=", content)

    @patch("scripts.systemd_service_smoke.shutil.which", return_value="/usr/bin/systemd-analyze")
    @patch("scripts.systemd_service_smoke.subprocess.run")
    def test_optional_systemd_verify_returns_only_bounded_status(self, run, _which):
        run.return_value.returncode = 0

        result = _verify_systemd_unit(Path("/tmp/example.service"))

        self.assertEqual(result, {"status": "passed", "code": "verified"})
        run.assert_called_once_with(
            ["/usr/bin/systemd-analyze", "verify", "/tmp/example.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    @patch("scripts.systemd_service_smoke.shutil.which", return_value=None)
    def test_optional_systemd_verify_fails_closed_when_analyzer_is_missing(self, _which):
        self.assertEqual(
            _verify_systemd_unit(Path("/tmp/example.service")),
            {"status": "failed", "code": "systemd_analyze_missing"},
        )

    def test_rejects_existing_output_and_unsafe_service_identity_or_path(self):
        unit = self.unit()
        unit.output.write_text("existing", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "must not already exist"):
            unit.write()
        with self.assertRaisesRegex(ValueError, "service user"):
            unit.write(self.root / "fresh.service", user="workflow\nExecStart=/bin/false")
        with self.assertRaisesRegex(ValueError, "service executable"):
            unit.write(self.root / "another.service", executable=Path("/unsafe path/skill2workflow"))

    def test_requires_an_absolute_service_unit_name_and_a_regular_executable(self):
        unit = self.unit()

        with self.assertRaisesRegex(ValueError, "absolute"):
            unit.write(Path("skill2workflow.service"))
        with self.assertRaisesRegex(ValueError, "name"):
            unit.write(self.root / "skill2workflow.timer")
        unit.executable.unlink()
        unit.executable.mkdir()
        with self.assertRaisesRegex(ValueError, "regular executable"):
            unit.write(self.root / "missing-command.service")

    def test_rejects_ephemeral_listener_configurations(self):
        unit = self.unit(port=0)

        with self.assertRaisesRegex(ValueError, "port must be nonzero"):
            unit.write()

    def test_rejects_an_unsafe_credential_directory_before_writing_output(self):
        unit = self.unit()
        unit.credentials.chmod(0o755)

        with self.assertRaisesRegex(ValueError, "credential directory.*group or others"):
            unit.write()

        self.assertFalse(unit.output.exists())

    def test_unit_resolves_parent_aliases_before_checking_protected_path_leaves(self):
        unit = self.unit()
        payload = json.loads(unit.config.read_bytes())
        target = unit.config.parent.parent
        alias = self.root / "alias"
        alias.symlink_to(target, target_is_directory=True)
        leaves = {unit.executable}
        for section, key in (("runtime", "state_dir"), ("runtime", "backup_parent_dir"),
                             ("auth", "token_file"), ("credentials", "directory")):
            leaf = alias / Path(payload[section][key]).relative_to(target)
            payload[section][key] = str(leaf)
            leaves.add(leaf)
        unit.config.write_text(json.dumps(payload), encoding="utf-8")
        resolve = Path.resolve

        def resolve_without_leaf(path, *args, **kwargs):
            if path in leaves:
                raise AssertionError(f"resolved checked leaf {path.name}")
            return resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve_without_leaf):
            result = unit.write()
        self.assertEqual(result["state_dir"], str(unit.state.resolve()))
        self.assertNotIn(str(alias), unit.output.read_text())

    def test_rejects_an_executable_inside_writable_state_before_writing_output(self):
        unit = self.unit()
        executable = unit.executable.replace(unit.state / "skill2workflow")

        with self.assertRaisesRegex(ValueError, "executable.*writable service state"):
            unit.write(executable=executable)

        self.assertFalse(unit.output.exists())

    def test_rejects_oversized_or_invalid_config_before_writing_output(self):
        unit = self.unit()
        config = unit.config
        oversized_output = self.root / "oversized.service"
        config.write_bytes(config.read_bytes() + b" " * (64 * 1024))
        config.chmod(0o600)

        with self.assertRaisesRegex(ValueError, "exceeds the size limit"):
            unit.write(oversized_output)

        self.assertFalse(oversized_output.exists())
        config.write_bytes(b"\xff")
        config.chmod(0o600)
        invalid_output = self.root / "invalid.service"
        with self.assertRaisesRegex(ValueError, "service config is unavailable"):
            unit.write(invalid_output)

        self.assertFalse(invalid_output.exists())

    def test_public_output_mode_is_set_on_the_open_descriptor(self):
        unit = self.unit()

        used = []
        original = os.fchmod
        def record(descriptor, mode):
            used.append((os.fstat(descriptor).st_ino, mode))
            original(descriptor, mode)

        with patch("os.fsync", side_effect=OSError("could not flush unit")), \
                self.assertRaisesRegex(ValueError, "could not be created"):
            unit.write()
        self.assertFalse(unit.output.exists())
        self.assertEqual(set(self.root.iterdir()), {self.root / "workspace", unit.executable})

        with patch('os.chmod') as by_name, patch('os.fchmod', side_effect=record):
            unit.write()

        stat = unit.output.stat()
        self.assertEqual(stat.st_mode & 0o777, 0o644)
        self.assertIn((stat.st_ino, 0o644), used)
        by_name.assert_not_called()

    def test_portable_cli_smoke_emits_redacted_evidence(self):
        check_workspace_smoke(self, "systemd_service_smoke.py", 20, private=("token",))


class WorkspaceSystemdTests(TestCase):
    def test_each_tenant_state_is_writable_and_each_token_remains_read_only(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            setup = initialize_service_workspace(root / "workspace")
            config = Path(setup["config_file"])
            settings = json.loads(config.read_bytes())
            state, vault, access = root / "tenant-state", root / "tenant-vault", root / "access.json"
            state.mkdir(mode=0o700)
            vault.mkdir(mode=0o700)
            token = vault / "ops.token"
            token.touch(mode=0o600)
            access.write_text(json.dumps({"keys": [{"token_file": str(token), "actor_id": "ops", "tenant_id": "lab",
                                                    "role": "operator"}],
                                         "workspaces": {"lab": {"state_dir": str(state), "credential_dir": str(vault)}}}))
            access.chmod(0o600)
            settings["auth"]["access_file"] = str(access)
            config.write_text(json.dumps(settings))
            command = root / "serve"
            command.touch(mode=0o700)
            unit = root / "multi.service"
            write_systemd_service_unit(config, unit, service_user="workflow", executable=command)
            lines = unit.read_text().splitlines()
            writable = next(line for line in lines if line.startswith("ReadWritePaths="))
            protected = next(line for line in lines if line.startswith("ReadOnlyPaths="))
            self.assertIn(str(state.resolve()), writable)
            for path in (vault, access, token):
                self.assertIn(str(path.resolve()), protected)
