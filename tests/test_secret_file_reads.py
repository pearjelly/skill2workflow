import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.credentials import CredentialResolutionError, DirectoryCredentialProvider, load_credential_file
from skill2workflow.service import FileBearerTokenAuthenticator, MAX_AUTH_TOKEN_BYTES, read_service_bearer_token
from skill2workflow.service_client import fetch_run_detail
from tests.test_approval_preconditions import _sequence, _service
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN


def _private_file(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


@contextmanager
def _after_first_read(path, action):
    initial = path.stat()
    original = os.read
    calls = []

    def read_then_change(fd, count):
        data = original(fd, count)
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) == (initial.st_dev, initial.st_ino):
            if not calls:
                action()
            calls.append(len(data))
        return data

    with patch("os.read", side_effect=read_then_change):
        yield calls


class SecretFileReadTests(TestCase):
    def test_ingress_cache_reuses_only_the_same_private_file_identity(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            _private_file(path, b"a" * 48)
            auth = FileBearerTokenAuthenticator(path)
            with patch("skill2workflow.service.read_service_bearer_token", wraps=read_service_bearer_token) as read:
                for _ in range(2):
                    self.assertTrue(auth.authenticate("Bearer " + "a" * 48)[0])
                self.assertEqual(read.call_count, 0)
                path.chmod(0o644)
                self.assertFalse(auth.is_ready())
                path.unlink()
                _private_file(path, b"b" * 48)
                self.assertFalse(auth.authenticate("Bearer " + "a" * 48)[0])
                self.assertTrue(auth.authenticate("Bearer " + "b" * 48)[0])

    def test_inflight_ingress_rotation_refuses_the_decision_then_accepts_fresh_token(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, runtime, waiting, config):
            token_file = config.auth_token_file
            fresh = "r" * 48
            replacement = token_file.with_name("replacement-token")
            _private_file(replacement, fresh.encode())
            route = f"/runs/{waiting['run_id']}/resume"
            body = json.dumps({"approved": True, "expected_waiting_sequence": _sequence(waiting)})
            original_auth = service.authenticator.authenticate
            changes = []

            def rotate():
                replacement.replace(token_file)
                changes.append(True)

            def authenticate_during_rotation(header):
                os.utime(token_file, ns=(1, 1))  # Force a cache miss.
                with _after_first_read(token_file, rotate):
                    return original_auth(header)

            with patch.object(service.authenticator, "authenticate", side_effect=authenticate_during_rotation):
                status, response = _post(service.server_address, route, body, token=AUTH_TOKEN)

            self.assertEqual(changes, [True])
            self.assertEqual((status, response), (503, {"error": "authentication unavailable"}))
            self.assertEqual(runtime.calls, [])
            self.assertEqual(service.control_plane.get_run(waiting["run_id"]), waiting)
            self.assertEqual(_post(service.server_address, route, body, token=AUTH_TOKEN),
                             (401, {"error": "authentication required"}))
            status, response = _post(service.server_address, route, body, token=fresh)
            self.assertEqual((status, response["status"]), (200, "waiting"))
            self.assertEqual(runtime.calls, ["effect_one"])

    def test_all_secret_file_readers_refuse_a_fifo_swapped_in_before_open(self):
        for reader in ("ingress", "directory", "local"):
            with self.subTest(reader=reader), TemporaryDirectory() as tmp:
                directory = Path(tmp) / "secrets"
                directory.mkdir(mode=0o700)
                path = directory / "value"
                fifo = directory / "pending"
                _private_file(path, b"x" * 48)
                os.mkfifo(fifo, mode=0o600)
                provider = DirectoryCredentialProvider(directory)
                if reader == "ingress":
                    operation, error = lambda path=path: read_service_bearer_token(path), ValueError
                elif reader == "directory":
                    operation, error = lambda path=path, provider=provider: provider.resolve(path.name), CredentialResolutionError
                else:
                    operation, error = lambda path=path: load_credential_file(path), ValueError
                original = os.open
                swapped = []

                def replace_before_open(name, flags, *args, fifo=fifo, original=original, path=path, swapped=swapped, **kwargs):
                    if Path(name) in (path, Path(path.name)):
                        self.assertTrue(flags & os.O_NONBLOCK, "a swapped FIFO must never block open")
                        fifo.replace(path)
                        swapped.append(True)
                    return original(name, flags, *args, **kwargs)

                with patch("os.open", side_effect=replace_before_open), \
                        patch("os.read", side_effect=AssertionError("read an unverified descriptor")):
                    with self.assertRaises(error) as caught:
                        operation()
                self.assertEqual(swapped, [True])
                self.assertNotIn(str(directory), str(caught.exception))

    def test_service_client_does_not_send_a_token_replaced_during_its_read(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, replacement = root / "token", root / "replacement"
            _private_file(path, b"a" * 48)
            _private_file(replacement, b"b" * 48)
            with _after_first_read(path, lambda: replacement.replace(path)), \
                    patch("skill2workflow.service_client.urllib.request.build_opener") as opener:
                with self.assertRaisesRegex(ValueError, "^service auth token file changed while being read$"):
                    fetch_run_detail("https://service.example", path, "run_example")
                opener.assert_not_called()

    def test_ingress_rejects_permission_and_same_inode_content_changes_during_read(self):
        for change in ("permissions", "content"):
            with self.subTest(change=change), TemporaryDirectory() as tmp:
                path = Path(tmp) / "ingress.token"
                old = b"a" * 48
                _private_file(path, old)
                auth = FileBearerTokenAuthenticator(path)
                os.utime(path, ns=(2, 2))  # Force a cache miss before injecting the in-flight mutation.
                inode = path.stat().st_ino

                def modify(change=change, old=old, path=path):
                    if change == "permissions":
                        path.chmod(0o644)
                    else:
                        path.write_bytes(b"b" * len(old))
                        os.utime(path, ns=(1, 1))

                with _after_first_read(path, modify):
                    self.assertEqual(auth.authenticate("Bearer " + old.decode()),
                                     (False, "provider_unavailable"))
                self.assertEqual(path.stat().st_ino, inode)

    def test_directory_provider_refuses_replaced_directory_then_reads_the_new_value(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory, saved = root / "secrets", root / "saved"
            directory.mkdir(mode=0o700)
            provider = DirectoryCredentialProvider(directory)
            path = directory / "value"
            _private_file(path, b"synthetic-old")

            def switch_directory():
                directory.rename(saved)
                directory.mkdir(mode=0o700)
                _private_file(path, b"synthetic-new")

            with _after_first_read(path, switch_directory):
                with self.assertRaisesRegex(CredentialResolutionError, "^credential handle not found: value$"):
                    provider.resolve("value")
            self.assertEqual(provider.resolve("value"), "synthetic-new")

    def test_rotating_an_unrelated_handle_does_not_refuse_an_unchanged_file(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            directory.chmod(0o700)
            provider = DirectoryCredentialProvider(directory)
            value, other, replacement = (directory / name for name in ("value", "other", "replacement"))
            _private_file(value, b"same-value")
            _private_file(other, b"old-other")
            _private_file(replacement, b"new-other")
            with _after_first_read(value, lambda: replacement.replace(other)):
                self.assertEqual(provider.resolve("value"), "same-value")
            self.assertEqual(provider.resolve("other"), "new-other")

    def test_local_map_refuses_same_size_rewrite_during_read(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            _private_file(path, b'{"credentials":{"value":"old"}}')

            def rewrite():
                path.write_bytes(b'{"credentials":{"value":"new"}}')
                os.utime(path, ns=(1, 1))

            with _after_first_read(path, rewrite):
                with self.assertRaisesRegex(ValueError, "^credential file changed while being read$"):
                    load_credential_file(path)
            self.assertEqual(load_credential_file(path).resolve("value"), "new")

    def test_token_growth_reads_at_most_one_byte_beyond_its_limit(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ingress.token"
            _private_file(path, b"a" * MAX_AUTH_TOKEN_BYTES)

            def append():
                with path.open("ab") as handle:
                    handle.write(b"b" * 4096)

            with _after_first_read(path, append) as reads:
                with self.assertRaisesRegex(ValueError, "size limit"):
                    read_service_bearer_token(path)
            self.assertEqual(sum(reads), MAX_AUTH_TOKEN_BYTES + 1)
