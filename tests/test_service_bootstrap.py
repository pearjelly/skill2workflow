import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.service import FileBearerTokenAuthenticator, MAX_AUTH_TOKEN_BYTES, load_service_config
from skill2workflow.service_bootstrap import (
    SERVICE_TOKEN_ROTATION_RESULT_SCHEMA_VERSION,
    initialize_service_workspace,
    rotate_service_token,
)


class ServiceBootstrapTests(TestCase):
    def test_workspace_replaced_before_descriptor_open_is_not_adopted_for_cleanup(self):
        from skill2workflow.service_bootstrap import _pin_workspace
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root, moved = parent / 'runtime', parent / 'moved'

            def replace_before_pin(path):
                path.rename(moved)
                path.mkdir()
                (path / 'keep.txt').write_text('unrelated-data', encoding='utf-8')
                return _pin_workspace(path)

            with patch('skill2workflow.service_bootstrap._pin_workspace', side_effect=replace_before_pin), \
                 patch('skill2workflow.service_bootstrap._write_private_file') as write:
                with self.assertRaises(OSError) as failure:
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertTrue(getattr(failure.exception, 'workspace_cleanup_unconfirmed', False))
            write.assert_not_called()
            self.assertEqual({entry.name for entry in root.iterdir()}, {'keep.txt'})
            self.assertTrue(moved.is_dir())

    def test_service_init_interrupt_cleans_a_pinned_workspace_and_returns_130(self):
        from skill2workflow.service_bootstrap import _pin_workspace
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            descriptor = _pin_workspace(parent)
            if descriptor is None:
                self.skipTest('safe directory descriptors unavailable')
            os.close(descriptor)
            root = parent / 'private-path-canary'
            stdout, stderr = StringIO(), StringIO()
            with patch('skill2workflow.service_bootstrap.os.replace',
                       side_effect=KeyboardInterrupt('private-error-canary')), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(['service-init', '--root', str(root)])
            self.assertEqual((status, stdout.getvalue()), (130, ''))
            self.assertFalse(root.exists())
            self.assertEqual(stderr.getvalue(), 'service bootstrap interrupted\n')

    def test_service_init_warns_when_cleanup_cannot_be_confirmed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'private-path-canary'
            stdout, stderr = StringIO(), StringIO()
            with patch('skill2workflow.service_bootstrap._pin_workspace', return_value=None), \
                 patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('private-error-canary')), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(['service-init', '--root', str(root)])
            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertIn('service bootstrap operation failed', stderr.getvalue())
            self.assertIn('workspace cleanup could not be confirmed', stderr.getvalue())
            self.assertIn('ingress secret', stderr.getvalue())
            self.assertNotIn('private-path-canary', stderr.getvalue())
            self.assertNotIn('private-error-canary', stderr.getvalue())
            self.assertTrue((root / 'secrets' / 'ingress-token').is_file())

    def test_initialization_preserves_exception_type_and_marks_uncertain_cleanup(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'runtime'
            with patch('skill2workflow.service_bootstrap._pin_workspace', return_value=None), \
                 patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('failure')):
                with self.assertRaises(OSError) as failure:
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertTrue(getattr(failure.exception, 'workspace_cleanup_unconfirmed', False))

    def test_cleanup_failure_marks_uncertainty_without_masking_original_error(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'runtime'
            with patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('original')), \
                 patch('skill2workflow.service_bootstrap._cleanup_workspace', return_value=False):
                with self.assertRaisesRegex(OSError, 'original') as failure:
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertTrue(getattr(failure.exception, 'workspace_cleanup_unconfirmed', False))

    def test_cleanup_result_distinguishes_removed_and_retained_workspace(self):
        from skill2workflow.service_bootstrap import _cleanup_workspace, _pin_workspace
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            for fail in (None, OSError('private cleanup error'), RuntimeError('private cleanup error')):
                root = parent / ('removed' if fail is None else type(fail).__name__)
                root.mkdir()
                (root / 'keep.txt').write_text('keep', encoding='utf-8')
                descriptor = _pin_workspace(root)
                if descriptor is None:
                    self.skipTest('safe directory descriptors unavailable')
                try:
                    if fail is not None:
                        with patch('skill2workflow.service_bootstrap.shutil.rmtree',
                                   side_effect=fail):
                            self.assertFalse(_cleanup_workspace(root, descriptor))
                        self.assertTrue(root.exists())
                    else:
                        self.assertTrue(_cleanup_workspace(root, descriptor))
                        self.assertFalse(root.exists())
                finally:
                    os.close(descriptor)

    def test_cleanup_does_not_confirm_if_path_still_exists(self):
        from skill2workflow.service_bootstrap import _cleanup_workspace, _pin_workspace
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'runtime'
            root.mkdir()
            descriptor = _pin_workspace(root)
            if descriptor is None:
                self.skipTest('safe directory descriptors unavailable')
            try:
                with patch('skill2workflow.service_bootstrap.shutil.rmtree', return_value=None):
                    self.assertFalse(_cleanup_workspace(root, descriptor))
                self.assertTrue(root.exists())
            finally:
                os.close(descriptor)

    def test_cleaned_initialization_failure_does_not_report_uncertainty(self):
        from skill2workflow.service_bootstrap import _pin_workspace
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            probe = parent / 'probe'
            probe.mkdir()
            descriptor = _pin_workspace(probe)
            if descriptor is None:
                self.skipTest('safe directory descriptors unavailable')
            os.close(descriptor)
            root = parent / 'runtime'
            with patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('failure')):
                with self.assertRaises(OSError) as failure:
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertFalse(getattr(failure.exception, 'workspace_cleanup_unconfirmed', False))
            self.assertFalse(root.exists())


    def test_workspace_identity_descriptor_is_closed_on_success_and_failure(self):
        from skill2workflow.service_bootstrap import _pin_workspace
        for fail in (False, True):
            with self.subTest(fail=fail), TemporaryDirectory() as temporary:
                root = Path(temporary) / 'runtime'
                descriptors = []

                def pin(path):
                    descriptor = _pin_workspace(path)
                    descriptors.append(descriptor)  # noqa: B023 - fixture lifetime ends in this iteration.
                    return descriptor

                with patch('skill2workflow.service_bootstrap._pin_workspace', side_effect=pin):
                    if fail:
                        with patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('failure')):
                            with self.assertRaises(OSError):
                                initialize_service_workspace(root, token_factory=lambda: 't' * 48)
                    else:
                        initialize_service_workspace(root, token_factory=lambda: 't' * 48)
                self.assertEqual(len(descriptors), 1)
                if descriptors[0] is not None:
                    with self.assertRaises(OSError):
                        os.fstat(descriptors[0])

    def test_failed_initialization_does_not_delete_a_replacement_workspace(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            root = parent / 'runtime'
            moved = parent / 'original-runtime'

            def replace_during_publication(*args):
                root.rename(moved)
                root.mkdir()
                (root / 'keep.txt').write_text('keep', encoding='utf-8')
                raise ValueError('simulated publication failure')

            with patch('skill2workflow.service_bootstrap.os.replace',
                       side_effect=replace_during_publication):
                with self.assertRaisesRegex(ValueError, 'simulated publication failure'):
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertEqual((root / 'keep.txt').read_text(encoding='utf-8'), 'keep')
            self.assertTrue(moved.is_dir())

    def test_failed_initialization_leaves_a_replacement_symlink_untouched(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary)
            root = parent / 'runtime'
            moved = parent / 'original-runtime'
            other = parent / 'other'
            other.mkdir()
            (other / 'keep.txt').write_text('keep', encoding='utf-8')

            def replace_during_publication(*args):
                root.rename(moved)
                root.symlink_to(other, target_is_directory=True)
                raise ValueError('simulated publication failure')

            with patch('skill2workflow.service_bootstrap.os.replace',
                       side_effect=replace_during_publication):
                with self.assertRaisesRegex(ValueError, 'simulated publication failure'):
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertTrue(root.is_symlink())
            self.assertEqual((other / 'keep.txt').read_text(encoding='utf-8'), 'keep')

    def test_failed_initialization_preserves_workspace_if_identity_is_unavailable(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / 'runtime'
            with patch('skill2workflow.service_bootstrap._pin_workspace', return_value=None), \
                 patch('skill2workflow.service_bootstrap.os.replace', side_effect=OSError('failure')):
                with self.assertRaises(OSError):
                    initialize_service_workspace(root, token_factory=lambda: 't' * 48)
            self.assertTrue(root.is_dir())
            self.assertTrue((root / 'secrets' / 'ingress-token').is_file())


    def test_initialize_creates_a_complete_owner_only_workspace_without_exposing_token(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            token = "t" * 48

            result = initialize_service_workspace(
                root,
                host="127.0.0.1",
                port=0,
                token_factory=lambda: token,
            )
            config_path = root / "config" / "service.json"
            token_path = root / "secrets" / "ingress-token"
            credentials = root / "secrets" / "connectors"
            state_dir = root / "state"
            backup_directory = root / "backups"
            config = load_service_config(config_path)

            self.assertEqual(result["status"], "initialized")
            self.assertEqual(
                set(result),
                {
                    "schema_version",
                    "status",
                    "root",
                    "config_file",
                    "state_dir",
                    "backup_directory",
                    "token_file",
                    "credential_directory",
                },
            )
            self.assertNotIn(token, json.dumps(result))
            self.assertNotIn(token, config_path.read_text(encoding="utf-8"))
            self.assertEqual(token_path.read_text(encoding="utf-8"), token + "\n")
            self.assertEqual(config.host, "127.0.0.1")
            self.assertEqual(config.port, 0)
            self.assertEqual(config.state_dir, state_dir.resolve())
            self.assertEqual(config.backup_parent_dir, backup_directory.resolve())
            self.assertEqual(config.auth_token_file, token_path.resolve())
            self.assertEqual(config.credential_dir, credentials.resolve())
            self.assertTrue(credentials.is_dir())
            self.assertTrue(state_dir.is_dir())
            self.assertTrue(backup_directory.is_dir())
            if os.name != "nt":
                self.assertEqual(_mode(root), 0o700)
                self.assertEqual(_mode(root / "config"), 0o700)
                self.assertEqual(_mode(root / "secrets"), 0o700)
                self.assertEqual(_mode(credentials), 0o700)
                self.assertEqual(_mode(state_dir), 0o700)
                self.assertEqual(_mode(backup_directory), 0o700)
                self.assertEqual(_mode(config_path), 0o600)
                self.assertEqual(_mode(token_path), 0o600)

    def test_initialize_writes_canonical_http_origin_policy(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialize_service_workspace(
                root,
                token_factory=lambda: "t" * 48,
                http_allowed_origins=[
                    "HTTPS://Example.com:443",
                    "http://api.example.com:80",
                ],
            )
            config = load_service_config(root / "config" / "service.json")
            raw_config = json.loads(
                (root / "config" / "service.json").read_text(encoding="utf-8")
            )

        self.assertEqual(
            config.http_allowed_origins,
            ("https://example.com", "http://api.example.com"),
        )
        self.assertEqual(
            raw_config["runtime"]["http_allowed_origins"],
            ["https://example.com", "http://api.example.com"],
        )

    def test_initialize_writes_non_secret_lark_tenant_credential_descriptor(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            result = initialize_service_workspace(
                root,
                token_factory=lambda: "t" * 48,
                lark_app_id="cli_example",
                lark_app_secret_handle="lark_app_secret",
            )
            raw_config = json.loads(
                (root / "config" / "service.json").read_text(encoding="utf-8")
            )
            config = load_service_config(root / "config" / "service.json")

        self.assertEqual(
            raw_config["credentials"]["lark_tenant_access_token"],
            {
                "handle": "lark_bot_access_token",
                "app_id": "cli_example",
                "app_secret_handle": "lark_app_secret",
            },
        )
        self.assertEqual(config.lark_tenant_access_token, raw_config["credentials"]["lark_tenant_access_token"])
        self.assertNotIn("lark_app_secret", json.dumps(result))

    def test_initialize_rejects_partial_lark_descriptor_before_creating_workspace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            with self.assertRaisesRegex(ValueError, "provided together"):
                initialize_service_workspace(root, lark_app_id="cli_example")
            self.assertFalse(root.exists())

    def test_initialize_rejects_invalid_http_origin_before_creating_workspace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            with self.assertRaisesRegex(ValueError, "must not contain a path"):
                initialize_service_workspace(
                    root,
                    http_allowed_origins=["https://example.com/path"],
                )
            self.assertFalse(root.exists())

    def test_initialize_rejects_relative_invalid_or_existing_targets_without_mutation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            root.mkdir()
            sentinel = root / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            token_factory = Mock(return_value="t" * 48)

            with self.assertRaisesRegex(ValueError, "must not already exist"):
                initialize_service_workspace(root, token_factory=token_factory)
            with self.assertRaisesRegex(ValueError, "absolute path"):
                initialize_service_workspace(Path("relative-runtime"))
            with self.assertRaisesRegex(ValueError, "loopback"):
                initialize_service_workspace(
                    Path(temporary) / "other", host="0.0.0.0"
                )
            with self.assertRaisesRegex(ValueError, "port"):
                initialize_service_workspace(Path(temporary) / "other", port=70000)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            token_factory.assert_not_called()

    def test_initialize_rejects_bad_generated_token_and_cleans_workspace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"

            with self.assertRaisesRegex(ValueError, "at least 32"):
                initialize_service_workspace(root, token_factory=lambda: "short")

            self.assertFalse(root.exists())

    def test_rotate_replaces_valid_token_atomically_without_returning_secret(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            old_token = "old-rotation-token-0123456789abcdef012345"
            new_token = "new-rotation-token-0123456789abcdef012345"
            initialize_service_workspace(root, token_factory=lambda: old_token)
            token_path = root / "secrets" / "ingress-token"

            result = rotate_service_token(token_path, token_factory=lambda: new_token)

            self.assertEqual(
                result,
                {
                    "schema_version": SERVICE_TOKEN_ROTATION_RESULT_SCHEMA_VERSION,
                    "status": "rotated",
                    "token_file": str(token_path),
                },
            )
            self.assertNotIn(old_token, json.dumps(result))
            self.assertNotIn(new_token, json.dumps(result))
            self.assertEqual(token_path.read_text(encoding="utf-8"), new_token + "\n")
            self.assertEqual(FileBearerTokenAuthenticator(token_path).authenticate("Bearer " + old_token), (False, "invalid"))
            self.assertEqual(FileBearerTokenAuthenticator(token_path).authenticate("Bearer " + new_token), (True, ""))
            if os.name != "nt":
                self.assertEqual(_mode(token_path), 0o600)

    def test_rotate_rejects_unsafe_or_invalid_inputs_without_mutating_old_token(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            old_token = "old-rotation-token-0123456789abcdef012345"
            initialize_service_workspace(root, token_factory=lambda: old_token)
            token_path = root / "secrets" / "ingress-token"

            with self.assertRaisesRegex(ValueError, "at least 32"):
                rotate_service_token(token_path, token_factory=lambda: "short")
            self.assertEqual(token_path.read_text(encoding="utf-8"), old_token + "\n")

            token_path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "group or others"):
                rotate_service_token(token_path, token_factory=lambda: "n" * 48)
            token_path.chmod(0o600)

            outside = root / "outside.token"
            outside.write_text(old_token, encoding="utf-8")
            outside.chmod(0o600)
            token_path.unlink()
            token_path.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                rotate_service_token(token_path, token_factory=lambda: "n" * 48)

    def test_rotate_fails_closed_when_token_path_changes_during_generation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            old_token = "old-race-token-0123456789abcdef0123456789"
            initialize_service_workspace(root, token_factory=lambda: old_token)
            token_path = root / "secrets" / "ingress-token"

            def race_token_factory():
                replacement = token_path.parent / "replacement.token"
                replacement.write_text(old_token, encoding="utf-8")
                replacement.chmod(0o600)
                os.rename(replacement, token_path)
                return "new-race-token-0123456789abcdef0123456789"

            with self.assertRaisesRegex(ValueError, "changed while being rotated"):
                rotate_service_token(token_path, token_factory=race_token_factory)

    def test_concurrent_cli_rotation_cannot_both_commit_after_the_final_check(self):
        with TemporaryDirectory() as temporary:
            import skill2workflow

            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            config = Path(initialized["config_file"])
            real_replace = os.replace
            at_commit, release = threading.Event(), threading.Event()

            def pause_before_commit(source, destination, **kwargs):
                if Path(destination) in (token, Path(token.name)):
                    at_commit.set()
                    if not release.wait(timeout=12):
                        raise AssertionError("test did not release the first publisher")
                return real_replace(source, destination, **kwargs)

            with ThreadPoolExecutor(max_workers=1) as executor, \
                    patch("skill2workflow.service_bootstrap.os.replace", side_effect=pause_before_commit):
                first = executor.submit(rotate_service_token, token, token_factory=lambda: "f" * 48)
                try:
                    self.assertTrue(at_commit.wait(timeout=5))
                    env = dict(os.environ, PYTHONPATH=str(Path(skill2workflow.__file__).resolve().parents[1]))
                    contender = subprocess.run(
                        [sys.executable, "-m", "skill2workflow.cli", "service-token-rotate",
                         "--config", str(config)],
                        env=env, cwd=temporary, text=True, capture_output=True, timeout=8,
                    )
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=5)["status"], "rotated")

            self.assertEqual((contender.returncode, contender.stdout, contender.stderr), (
                1, "", "service auth token rotation is already in progress\n",
            ))
            self.assertEqual(token.read_bytes(), b"f" * 48 + b"\n")
            self.assertEqual(set(token.parent.iterdir()), {token, Path(initialized["credential_directory"])})
            self.assertEqual(rotate_service_token(token, token_factory=lambda: "n" * 48)["status"], "rotated")

    def test_rotate_refuses_same_inode_rewrite_and_preserves_the_changed_value(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            initialized = initialize_service_workspace(root, token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            inode = token.stat().st_ino

            def modify_in_place():
                token.write_bytes(b"m" * 48 + b"\n")
                os.utime(token, ns=(1, 1))
                return "n" * 48

            with self.assertRaisesRegex(ValueError, "changed while being rotated"):
                rotate_service_token(token, token_factory=modify_in_place)
            self.assertEqual(token.stat().st_ino, inode)
            self.assertEqual(token.read_bytes(), b"m" * 48 + b"\n")
            self.assertEqual(set(token.parent.iterdir()), {token, Path(initialized["credential_directory"])})

    def test_rotate_does_not_remove_a_temporary_name_that_it_did_not_create(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            name = "a" * 16
            occupied = token.with_name(f".{token.name}.rotate-{name}")
            occupied.write_bytes(b"existing")
            occupied.chmod(0o600)
            with patch("skill2workflow.service_bootstrap.secrets.token_hex", return_value=name):
                with self.assertRaises(FileExistsError):
                    rotate_service_token(token, token_factory=lambda: "n" * 48)
            self.assertEqual(occupied.read_bytes(), b"existing")
            self.assertEqual(token.read_bytes(), b"o" * 48 + b"\n")

    def test_rotate_refuses_to_publish_a_value_the_reader_would_reject(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            with self.assertRaisesRegex(ValueError, "token exceeds the size limit"):
                rotate_service_token(token, token_factory=lambda: "n" * MAX_AUTH_TOKEN_BYTES)
            self.assertEqual(token.read_bytes(), b"o" * 48 + b"\n")
            self.assertEqual(set(token.parent.iterdir()), {token, Path(initialized["credential_directory"])})

    def test_rotate_sync_failure_reports_that_the_new_token_is_already_visible(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            real_fsync = os.fsync
            out, errors = StringIO(), StringIO()

            def fail_directory_sync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("private-sync-canary")
                return real_fsync(fd)

            with patch("skill2workflow.service_bootstrap.os.fsync", side_effect=fail_directory_sync), \
                    patch("skill2workflow.service_bootstrap._new_ingress_token", return_value="n" * 48), \
                    redirect_stdout(out), redirect_stderr(errors):
                code = main(["service-token-rotate", "--config", initialized["config_file"]])
            self.assertEqual((code, out.getvalue(), errors.getvalue()), (
                1, "", "service auth token was replaced but directory sync could not be confirmed; inspect before retrying\n",
            ))
            self.assertEqual(token.read_bytes(), b"n" * 48 + b"\n")
            self.assertEqual(set(token.parent.iterdir()), {token, Path(initialized["credential_directory"])})

    def test_rotate_uses_the_pinned_directory_if_the_visible_parent_changes_at_commit(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            saved = token.parent.with_name("moved-secrets")
            real_replace = os.replace

            def switch_parent_at_commit(source, destination, **kwargs):
                token.parent.rename(saved)
                token.parent.mkdir(mode=0o700)
                token.write_bytes(b"m" * 48 + b"\n")
                token.chmod(0o600)
                return real_replace(source, destination, **kwargs)

            with patch("skill2workflow.service_bootstrap.os.replace", side_effect=switch_parent_at_commit):
                with self.assertRaisesRegex(ValueError, "replaced in the original directory but its path changed"):
                    rotate_service_token(token, token_factory=lambda: "n" * 48)
            self.assertEqual(token.read_bytes(), b"m" * 48 + b"\n")
            self.assertEqual((saved / token.name).read_bytes(), b"n" * 48 + b"\n")
            self.assertEqual({entry.name for entry in saved.iterdir()}, {token.name, "connectors"})

    def test_rotate_has_no_unlocked_fallback(self):
        with TemporaryDirectory() as temporary:
            initialized = initialize_service_workspace(Path(temporary) / "runtime", token_factory=lambda: "o" * 48)
            token = Path(initialized["token_file"])
            factory = Mock(return_value="n" * 48)
            with patch("skill2workflow.service_bootstrap._TOKEN_ROTATION_DIR_FD", False):
                with self.assertRaisesRegex(ValueError, "requires a local filesystem with directory locking"):
                    rotate_service_token(token, token_factory=factory)
            factory.assert_not_called()
            self.assertEqual(token.read_bytes(), b"o" * 48 + b"\n")
            self.assertEqual(set(token.parent.iterdir()), {token, Path(initialized["credential_directory"])})

    def test_service_token_rotate_cli_prints_redacted_result(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            old_token = "old-cli-rotation-token-0123456789abcdef"
            new_token = "new-cli-rotation-token-0123456789abcdef"
            initialize_service_workspace(root, token_factory=lambda: old_token)
            config_path = root / "config" / "service.json"
            stdout = StringIO()
            stderr = StringIO()

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ResourceWarning)
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    exit_code = main(
                        [
                            "service-token-rotate",
                            "--config",
                            str(config_path),
                        ]
                    )

            result = json.loads(stdout.getvalue())
            rotated = (root / "secrets" / "ingress-token").read_text(encoding="utf-8").strip()

        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(result["status"], "rotated")
        self.assertNotIn(old_token, stdout.getvalue())
        self.assertNotIn(new_token, stdout.getvalue())
        self.assertGreaterEqual(len(rotated.encode("utf-8")), 32)

    def test_initialize_cleans_partial_workspace_when_config_publication_fails(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"

            with patch(
                "skill2workflow.service_bootstrap.os.replace",
                side_effect=OSError("simulated publication failure"),
            ):
                with self.assertRaises(OSError):
                    initialize_service_workspace(
                        root, token_factory=lambda: "t" * 48
                    )

            supports_cleanup = (hasattr(os, 'O_DIRECTORY') and hasattr(os, 'O_NOFOLLOW')
                                and getattr(shutil.rmtree, 'avoids_symlink_attacks', False))
            self.assertEqual(root.exists(), not supports_cleanup)

    def test_service_init_cli_prints_only_compact_paths(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            stdout = StringIO()
            stderr = StringIO()

            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = main(
                    ["service-init", "--root", str(root), "--port", "0"]
                )

            result = json.loads(stdout.getvalue())
            token = (root / "secrets" / "ingress-token").read_text(
                encoding="utf-8"
            ).strip()

        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertGreaterEqual(len(token.encode("utf-8")), 32)
        self.assertNotIn(token, stdout.getvalue())
        self.assertEqual(result["status"], "initialized")

    def test_service_init_cli_accepts_repeated_http_allowed_origin_options(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            stdout = StringIO()
            stderr = StringIO()

            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = main(
                    [
                        "service-init",
                        "--root",
                        str(root),
                        "--port",
                        "0",
                        "--http-allowed-origin",
                        "HTTPS://Example.com:443",
                        "--http-allowed-origin",
                        "https://api.example.com",
                    ]
                )

            config = load_service_config(root / "config" / "service.json")

        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(
            config.http_allowed_origins,
            ("https://example.com", "https://api.example.com"),
        )

    def test_real_process_bootstrap_smoke_starts_an_authenticated_service(self):
        with TemporaryDirectory() as temporary:
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/service_bootstrap_smoke.py",
                    "--work-dir",
                    str(Path(temporary) / "smoke"),
                ],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
                timeout=30,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        evidence = json.loads(completed.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(all(evidence["checks"].values()))
        self.assertNotIn("token", json.dumps(evidence).lower())


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)
