import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.service import load_service_config
from skill2workflow.service_bootstrap import initialize_service_workspace
from skill2workflow.systemd_service import write_systemd_service_unit


class ServiceConfigReadTests(TestCase):
    def test_optional_paths_and_origin_policy_cannot_be_disabled_by_an_explicit_null(self):
        from skill2workflow.service import parse_service_config
        with TemporaryDirectory() as tmp:
            config, _, _ = self._fixture(tmp)
            payload = json.loads(config.read_bytes())
            for section, key in (("runtime", "http_allowed_origins"), ("auth", "access_file"), ("runtime", "adapters_file")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    parse_service_config({**payload, section: {**payload[section], key: None}})
            for key in ("backup_parent_dir", "notifications_file"):
                with self.subTest(key=key):
                    with self.assertRaises(ValueError) as refused:
                        parse_service_config({**payload, "runtime": {**payload["runtime"], key: "/private/canary\0file"}})
                    self.assertNotIn("canary", str(refused.exception))

    def _fixture(self, temporary):
        root = Path(temporary)
        workspace = initialize_service_workspace(root / "workspace", port=43210)
        executable = root / "skill2workflow"
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o700)
        return Path(workspace["config_file"]), executable, root / "workflow.service"

    def _write_unit(self, config, executable, output):
        return write_systemd_service_unit(config, output, service_user="workflow", executable=executable)

    def test_sqlite_rejects_explicit_postgres_fields_even_when_the_values_are_empty(self):
        from skill2workflow.service import parse_service_config
        with TemporaryDirectory() as tmp:
            config, _, _ = self._fixture(tmp)
            payload = json.loads(config.read_bytes())
            for name, value in (("postgres_dsn_file", None), ("postgres_workspace", ""), ("postgres_workspace", False)):
                with self.subTest(name=name, value=value):
                    document = {**payload, "runtime": {**payload["runtime"], name: value}}
                    with self.assertRaisesRegex(ValueError, "PostgreSQL settings require PostgreSQL storage"):
                        parse_service_config(document)

    def test_recurring_dispatch_hold_is_explicit_and_requires_a_boolean(self):
        with TemporaryDirectory() as tmp:
            config, _, _ = self._fixture(tmp)
            payload = json.loads(config.read_text(encoding="utf-8"))
            self.assertNotIn("recurring_dispatch_enabled", payload["runtime"])
            self.assertIs(load_service_config(config).recurring_dispatch_enabled, True)
            for enabled in (False, True):
                payload["runtime"]["recurring_dispatch_enabled"] = enabled
                config.write_text(json.dumps(payload), encoding="utf-8")
                self.assertIs(load_service_config(config).recurring_dispatch_enabled, enabled)
            for invalid in (None, 0, 1, "false", [], {}):
                with self.subTest(value=invalid), self.assertRaisesRegex(
                    ValueError, "^service runtime.recurring_dispatch_enabled must be a boolean$",
                ):
                    payload["runtime"]["recurring_dispatch_enabled"] = invalid
                    config.write_text(json.dumps(payload), encoding="utf-8")
                    load_service_config(config)

    def test_systemd_unit_keeps_dispatch_hold_in_the_original_config(self):
        with TemporaryDirectory() as tmp:
            config, executable, output = self._fixture(tmp)
            payload = json.loads(config.read_text(encoding="utf-8"))
            payload["runtime"]["recurring_dispatch_enabled"] = False
            config.write_text(json.dumps(payload), encoding="utf-8")
            before = config.read_bytes()
            self.assertEqual(self._write_unit(config, executable, output)["status"], "written")
            self.assertFalse(load_service_config(config).recurring_dispatch_enabled)
            self.assertIn(f"service --config {config.resolve()}", output.read_text(encoding="utf-8"))
            self.assertEqual(config.read_bytes(), before)

    def test_config_readers_reject_duplicate_root_and_nested_fields(self):
        with TemporaryDirectory() as tmp:
            config, executable, output = self._fixture(tmp)
            original = config.read_text(encoding="utf-8")
            variants = (
                original.replace('"service":', '"service": {}, "service":', 1),
                original.replace('"port": 43210', '"port": 43211, "p\\u006frt": 43210', 1),
            )
            for index, raw in enumerate(variants):
                self.assertNotEqual(raw, original)
                config.write_text(raw, encoding="utf-8")
                unit = output.with_name(f"case-{index}.service")
                readers = {"runtime": lambda: load_service_config(config),
                           "systemd": lambda unit=unit: self._write_unit(config, executable, unit)}
                for name, reader in readers.items():
                    with self.subTest(case=index, reader=name), self.assertRaisesRegex(
                        ValueError, "^service config contains duplicate object keys$",
                    ):
                        reader()
                self.assertFalse(unit.exists())

    def test_optional_tenant_descriptor_handles_are_names_not_coerced_json(self):
        with TemporaryDirectory() as tmp:
            config, _, _ = self._fixture(tmp)
            payload = json.loads(config.read_bytes())
            field = "lark_tenant_access_token"
            payload["credentials"][field] = None
            config.write_text(json.dumps(payload), encoding="utf-8")
            self.assertIsNone(load_service_config(config).lark_tenant_access_token)
            descriptor = {"handle": "target.ref", "app_secret_handle": "source-ref", "app_id": "cli_example"}
            for key in ("handle", "app_secret_handle"):
                for value in (True, 42, None, {"private-canary": "not a name"}):
                    with self.subTest(key=key, value_type=type(value).__name__):
                        payload["credentials"][field] = dict(descriptor, **{key: value})
                        config.write_text(json.dumps(payload), encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, "^service credentials.lark_tenant_access_token is invalid$"):
                            load_service_config(config)

    def test_nesting_limit_is_checked_before_json_decode_for_both_file_readers(self):
        with TemporaryDirectory() as tmp:
            config, executable, output = self._fixture(tmp)
            for depth in (16, 17):
                value = "private-config-canary"
                for level in range(depth):
                    value = {"invalid": value} if level % 2 else [value]
                config.write_text(json.dumps(value), encoding="utf-8")
                for name, read in (("runtime", lambda: load_service_config(config)),
                                   ("systemd", lambda: self._write_unit(config, executable, output))):
                    with self.subTest(depth=depth, reader=name), \
                            patch("skill2workflow.service.json.loads", wraps=json.loads) as decode:
                        with self.assertRaises(ValueError) as refusal:
                            read()
                        if depth == 16:
                            decode.assert_called_once()
                            self.assertIn("schema_version", str(refusal.exception))
                        else:
                            decode.assert_not_called()
                            self.assertEqual(str(refusal.exception), "service config exceeds 16 levels of JSON nesting")
                        self.assertNotIn("canary", str(refusal.exception))
                self.assertFalse(output.exists())

    def test_nesting_counts_containers_not_siblings_or_quoted_path_contents(self):
        with TemporaryDirectory() as tmp:
            config, _, _ = self._fixture(tmp)
            payload = json.loads(config.read_text(encoding="utf-8"))
            state_dir = str(Path(tmp) / ('demo"' + '[{' * 40 + '\\"' + ']}' * 40 + '状态\\'))
            origins = [f"https://service-{i}.invalid" for i in range(24)]
            payload["runtime"].update(state_dir=state_dir, http_allowed_origins=origins)
            config.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            accepted = load_service_config(config)
            self.assertEqual(accepted.state_dir, Path(state_dir))
            self.assertEqual(set(accepted.http_allowed_origins), set(origins))

    def test_config_readers_reject_same_inode_content_and_permission_changes(self):
        for reader in ("runtime", "systemd"):
            for change in ("content", "permissions"):
                with self.subTest(reader=reader, change=change), TemporaryDirectory() as tmp:
                    config, executable, output = self._fixture(tmp)
                    before = config.stat()
                    original = config.read_bytes()
                    modified = original.replace(b'"port": 43210', b'"port": 43211', 1)
                    self.assertNotEqual(modified, original)
                    read = os.read
                    touched = []

                    def read_then_change(fd, size, before=before, change=change, config=config, modified=modified, read=read, touched=touched):
                        data = read(fd, size)
                        info = os.fstat(fd)
                        if (info.st_dev, info.st_ino) == (before.st_dev, before.st_ino) and not touched:
                            touched.append(True)
                            if change == "content":
                                config.write_bytes(modified)
                                os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
                            else:
                                config.chmod(0o644)
                        return data

                    with patch("os.read", side_effect=read_then_change), self.assertRaisesRegex(
                        ValueError, "^service config changed while being read$",
                    ):
                        if reader == "runtime":
                            load_service_config(config)
                        else:
                            self._write_unit(config, executable, output)
                    self.assertEqual(touched, [True])
                    self.assertEqual(config.stat().st_ino, before.st_ino)
                    self.assertFalse(output.exists())

    def test_invalid_raw_config_stops_start_doctor_and_wait_before_side_effects(self):
        with TemporaryDirectory(prefix="private-config-canary-") as tmp:
            config, _, _ = self._fixture(tmp)
            original = config.read_text(encoding="utf-8")
            for raw in (original.replace('"port": 43210', '"port": 43210, "port": 43210', 1),
                        "[" * 10000 + "]" * 10000,
                        '{"private-key-canary":' + "9" * 10000 + "}"):
                config.write_text(raw, encoding="utf-8")
                for command in ("service", "service-doctor", "service-wait"):
                    with self.subTest(command=command):
                        stdout, stderr = StringIO(), StringIO()
                        with patch("skill2workflow.cli.serve_runtime_service") as start, \
                                patch("skill2workflow.cli.wait_for_service_ready") as wait, \
                                patch("skill2workflow.service_doctor._auth_check") as auth, \
                                redirect_stdout(stdout), redirect_stderr(stderr):
                            self.assertEqual(main([command, "--config", str(config)]), 1)
                        start.assert_not_called()
                        wait.assert_not_called()
                        auth.assert_not_called()
                        if command == "service-doctor":
                            checks = json.loads(stdout.getvalue())["checks"]
                            self.assertEqual(checks[0], {"id": "config", "status": "failed", "code": "invalid"})
                            self.assertTrue(all(check["status"] == "skipped" for check in checks[1:]))
                        else:
                            self.assertEqual(stdout.getvalue(), "")
                        self.assertNotIn("canary", stdout.getvalue() + stderr.getvalue())

    def test_runtime_keeps_existing_mode_policy_and_systemd_requires_private_config(self):
        with TemporaryDirectory() as tmp:
            config, executable, output = self._fixture(tmp)
            config.chmod(0o644)
            self.assertEqual(load_service_config(config).port, 43210)
            with self.assertRaisesRegex(ValueError, "must not be accessible by group or others"):
                self._write_unit(config, executable, output)
            self.assertFalse(output.exists())
