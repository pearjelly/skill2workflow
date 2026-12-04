import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.release_manifest import (
    MANIFEST_SCHEMA_VERSION,
    PACKAGED_UI_DATA_FILES,
    build_release_manifest,
    verify_release_manifest,
    write_release_manifest,
)


class ReleaseManifestTests(TestCase):
    def test_verification_compares_the_entire_trusted_receipt_without_overwriting_it(self):
        program = Path(__file__).resolve().parents[1] / "scripts/release_manifest.py"
        with TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "skill2workflow-0.1.0-py3-none-any.whl"
            receipt = Path(tmp) / "trusted.json"
            _write_wheel(wheel, extra={"skill2workflow/empty.py": ""})
            original = build_release_manifest(wheel)

            def verify(raw, *extra):
                receipt.write_bytes(raw)
                result = subprocess.run(
                    [sys.executable, "-I", str(program), "--wheel", str(wheel), "--verify", str(receipt), *extra],
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(receipt.read_bytes(), raw)
                return result

            raw = json.dumps(original, sort_keys=True).encode()
            ok = verify(raw)
            self.assertEqual((ok.returncode, ok.stderr), (0, b""))
            self.assertEqual(
                json.loads(ok.stdout),
                {
                    "status": "verified",
                    "artifact_sha256": original["artifact"]["sha256"],
                    "file_count": len(original["files"]),
                },
            )
            for different in (
                {**original, "files": []},
                {**original, "artifact": {**original["artifact"], "sha256": "wrong"}},
                {**original, "private-canary": True},
                {**original, "files": list(reversed(original["files"]))},
            ):
                result = verify(json.dumps(different).encode())
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertIn(b"does not match", result.stderr)
                self.assertNotIn(b"private-canary", result.stderr)
            self.assertIn(b"does not match", verify(raw.replace(b'"size_bytes": 0', b'"size_bytes": false')).stderr)
            for invalid in (b'{"private-canary":', b"\xff", b'{"x":1,"x":2}', b'{"x":NaN}'):
                result = verify(invalid)
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertIn(b"invalid", result.stderr)
                self.assertNotIn(b"private-canary", result.stderr)
            self.assertEqual(verify(raw, "--output", str(receipt)).returncode, 2)
            _write_wheel(wheel, metadata_extra="Summary: different wheel\n")
            self.assertIn(b"does not match", verify(raw).stderr)
            self.assertEqual({p.name for p in Path(tmp).iterdir()}, {wheel.name, receipt.name})

    def test_archive_hash_and_member_hashes_describe_the_same_snapshot(self):
        with TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "sample.whl"
            _write_wheel(wheel)
            first, raw = build_release_manifest(wheel), wheel.read_bytes()
            _write_wheel(wheel, metadata_extra="Summary: rebuilt wheel\n")
            with patch("scripts.release_manifest._read_regular_bytes", return_value=raw):
                self.assertEqual(build_release_manifest(wheel), first)

    def test_verifier_checks_trusted_archive_identity_before_zip_inspection(self):
        with TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "sample.whl"
            _write_wheel(wheel)
            receipt = Path(tmp) / "receipt.json"
            write_release_manifest(receipt, build_release_manifest(wheel))
            # A same-size but different download must not be opened as a ZIP.
            with wheel.open("r+b") as stream:
                stream.write(b"NO")
            with patch(
                "scripts.release_manifest.zipfile.ZipFile", side_effect=AssertionError("opened mismatched wheel")
            ):
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    verify_release_manifest(wheel, receipt)

    def test_verification_requires_a_bounded_regular_receipt(self):
        with TemporaryDirectory() as tmp:
            wheel, receipt = Path(tmp) / "sample.whl", Path(tmp) / "trusted.json"
            _write_wheel(wheel)
            manifest = build_release_manifest(wheel)
            raw = json.dumps(manifest).encode()
            receipt.write_bytes(raw.ljust(8 * 1024 * 1024))
            self.assertEqual(verify_release_manifest(wheel, receipt), manifest)
            with receipt.open("ab") as stream:
                stream.write(b" ")
            for invalid in (receipt, Path(tmp), Path(tmp) / "missing"):
                with self.assertRaisesRegex(ValueError, "invalid or unreadable"):
                    verify_release_manifest(wheel, invalid)
            if hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"):
                fifo = Path(tmp) / "pipe"
                os.mkfifo(fifo)
                program = Path(__file__).resolve().parents[1] / "scripts/release_manifest.py"
                result = subprocess.run(
                    [sys.executable, "-I", str(program), "--wheel", str(wheel), "--verify", str(fifo)],
                    timeout=5,
                    capture_output=True,
                )
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertIn(b"invalid or unreadable", result.stderr)

    def test_allowed_example_members_match_packaged_workflow_fixtures(self):
        root = Path(__file__).resolve().parents[1]
        prefix = 'data/share/skill2workflow/examples/workflows/'
        expected = {prefix + path.name for path in (root / 'examples/workflows').glob('*.json')}
        actual = {name for name in PACKAGED_UI_DATA_FILES if name.startswith(prefix)}
        self.assertEqual(actual, expected)

    def test_manifest_contains_archive_and_sorted_member_hashes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheel = root / "skill2workflow-0.1.0-py3-none-any.whl"
            _write_wheel(wheel)

            manifest = build_release_manifest(wheel)
            raw = wheel.read_bytes()

            self.assertEqual(manifest["schema_version"], MANIFEST_SCHEMA_VERSION)
            self.assertEqual(manifest["artifact"]["filename"], wheel.name)
            self.assertEqual(manifest["artifact"]["size_bytes"], len(raw))
            self.assertEqual(
                manifest["artifact"]["sha256"], hashlib.sha256(raw).hexdigest()
            )
            self.assertEqual(manifest["distribution"]["name"], "skill2workflow")
            self.assertEqual(manifest["distribution"]["version"], "0.1.0")
            paths = [entry["path"] for entry in manifest["files"]]
            self.assertEqual(paths, sorted(paths))
            self.assertTrue(all(len(entry["sha256"]) == 64 for entry in manifest["files"]))

    def test_manifest_write_is_atomic_and_publicly_readable(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheel = root / "skill2workflow-0.1.0-py3-none-any.whl"
            output = root / "nested" / "manifest.json"
            _write_wheel(wheel)
            manifest = build_release_manifest(wheel)

            write_release_manifest(output, manifest)

            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), manifest)
            self.assertEqual(output.stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(output.parent.glob("*.tmp")), [])

    def test_manifest_rejects_traversal_duplicate_and_runtime_dependency_members(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            traversal = root / "traversal.whl"
            _write_wheel(traversal, extra={"../outside.txt": "blocked"})
            with self.assertRaisesRegex(RuntimeError, "unsafe member path"):
                build_release_manifest(traversal)

            duplicate = root / "duplicate.whl"
            _write_wheel(duplicate, duplicate_member=True)
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                build_release_manifest(duplicate)

            dependency = root / "dependency.whl"
            _write_wheel(dependency, metadata_extra="Requires-Dist: unexpected\n")
            with self.assertRaisesRegex(RuntimeError, "runtime dependencies"):
                build_release_manifest(dependency)

            symlink = root / "symlink.whl"
            _write_wheel(symlink, symlink_member=True)
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                build_release_manifest(symlink)


def _write_wheel(
    path: Path,
    *,
    extra=None,
    duplicate_member: bool = False,
    metadata_extra: str = "",
    symlink_member: bool = False,
) -> None:
    metadata = (
        "Metadata-Version: 2.4\n"
        "Name: skill2workflow\n"
        "Version: 0.1.0\n"
        "Requires-Python: >=3.9\n"
        "License-Expression: Apache-2.0\n"
        + metadata_extra
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("skill2workflow/__init__.py", "__version__ = '0.1.0'\n")
        archive.writestr("skill2workflow-0.1.0.dist-info/METADATA", metadata)
        archive.writestr(
            "skill2workflow-0.1.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nTag: py3-none-any\n",
        )
        for name, value in (extra or {}).items():
            archive.writestr(name, value)
        if duplicate_member:
            archive.writestr("skill2workflow/__init__.py", "duplicate\n")
        if symlink_member:
            info = zipfile.ZipInfo("skill2workflow/link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../outside")
