import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from tests.wheel_source_fixtures import seed_wheel_sources

from scripts.release_manifest import (
    _DATA_LAYOUTS,
    PACKAGED_DATA_FILES,
    PACKAGED_EXAMPLE_SKILL_FILES,
    MANIFEST_SCHEMA_VERSION,
    PACKAGED_UI_DATA_FILES,
    build_release_manifest,
    verify_current_wheel_sources,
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

    def test_historical_layouts_keep_the_exact_recorded_names(self):
        # Fingerprints of the *sorted names*, independently read from the
        # release manifests at 1550f91 .. cf7532c and from retained wheels.
        fingerprints = {
            (38, "b0f2362b6d8d7983bcd14e3a21fd27168ed245c7bada9920c6c199a463f0a48d"),
            (44, "bd9a836196212da9b193f80e63d99827e35daa2316ac362e2f5e599bbad64560"),
            (29, "fc9c1ae3c21da1dd21d3cc0f2c10e8346e4a041e382a55a619d0bdefb8fd43de"),
            (18, "151aa9b5a088eb499031dc7db00ab77d37edcab3b0db642873e7aaed6da7d1db"),
            (22, "12d4cb1b7ed1752bd009d2ffc4f37157363d08d4733144f91d50372b69c4001e"),
            (23, "6f098da1d82295a73ebe26987c7e67f3a12b12cf27234013fa1f34d5bd50f70f"),
            (25, "844925cbbdd5da2588449e556d70292f8974ba81c4107eb3ce4fe6063321fccb"),
            (26, "d81d0e28bc4d37eff4a3bf30731da826134359e9848da7c8a91d0d69d37c64ca"),
            (35, "4c38776d7948e9a33a69ca9def6cd8d5e70a43397e162f15f8c79b3489969cea"),
            (36, "279e906aa3bce6c662fc056ea0afad0f29079f4de6bd1fb4f3c24a1bac8678a5"),
            (39, "93a766d35b17de9dbf22e6631a7f3aae853a2348f4eba94c938ae00995907486"),
            (40, "7f9694756178f92563bbb2e0e5f0670f05ef353d2493ecb02cd0283b41c35e52"),
            (41, "236698561b8c7dc634e19c90956ebe02cf1b6ff6774c6730c5c4c8bf7ea43292"),
            (39, "bf59d1bb9188064fffae9bc6966ffa11def4adf3272a07f4aafe50b082b5318c"),
        }
        actual = set()
        self.assertEqual(_DATA_LAYOUTS[-1], PACKAGED_DATA_FILES)
        with TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "old.whl"
            for layout in _DATA_LAYOUTS[:-1]:
                raw = json.dumps(sorted(layout), separators=(",", ":")).encode("ascii")
                actual.add((len(layout), hashlib.sha256(raw).hexdigest()))
                _write_wheel(wheel, extra={"skill2workflow-0.1.0.data/" + p: "fixture" for p in layout})
                self.assertEqual(len(build_release_manifest(wheel)["files"]), len(layout) + 3)
        self.assertEqual(actual, fingerprints)

    def test_only_complete_recorded_data_inventories_are_admitted_for_provenance(self):
        # Populated layouts from preserved wheels: 35, 36, 39, 40 and 41
        # data members. Any other combination of these additions is incomplete.
        prefix = "skill2workflow-0.1.0.data/data/share/skill2workflow/"
        schema = {"schemas/service-config-0.2.0.schema.json"}
        retry = {"examples/skills/http-operation-retry/SKILL.md", "examples/workflows/http-operation-retry.workflow.json",
                 "examples/workflows/http-operation-retry.litegraph.json"}
        helper, reader = {"web/editor-helper.js"}, {"web/editor-json.js"}
        changes = schema | retry | helper | reader
        extras = [set(), schema, schema | retry, schema | retry | helper, changes]
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "checkout"
            payload = seed_wheel_sources(root)
            wheel = Path(tmp) / "skill2workflow-0.1.0-py3-none-any.whl"
            base = {p.removeprefix("data/share/skill2workflow/") for p in next(x for x in _DATA_LAYOUTS if len(x) == 35)}
            historical = dict(payload)
            for retired in base | changes:
                historical.setdefault(prefix + retired, b"historical fixture")
            for n in range(len(changes) + 1):
                for selected in combinations(sorted(changes), n):
                    selected = set(selected)
                    with self.subTest(selected=sorted(selected)):
                        _write_wheel(wheel, extra={prefix + p: historical[prefix + p] for p in base | selected})
                        if selected not in extras:
                            with self.assertRaisesRegex(RuntimeError, "unexpected or missing"):
                                build_release_manifest(wheel)
                            continue
                        manifest = build_release_manifest(wheel)
                        self.assertEqual({item['path'][len(prefix):] for item in manifest['files']
                                          if item['path'].startswith(prefix)}, base | selected)
                        if {prefix + p for p in base | selected} == set(payload):
                            verify_current_wheel_sources(manifest, root)
                        else:
                            with self.assertRaisesRegex(RuntimeError, "missing packaged"):
                                verify_current_wheel_sources(manifest, root)

            contents = {p: value for p, value in payload.items() if p.startswith(prefix)}
            path = prefix + "schemas/service-config-0.2.0.schema.json"
            for wrong in (b"{}", b" " * len(payload[path])):
                _write_wheel(wheel, extra={**contents, path: wrong})
                with self.assertRaisesRegex(RuntimeError, "differs from checkout: schemas/"):
                    verify_current_wheel_sources(build_release_manifest(wheel), root)
            _write_wheel(wheel, extra={**contents, path + ".old": b"{}"})
            with self.assertRaisesRegex(RuntimeError, "unexpected or missing"):
                build_release_manifest(wheel)

    def test_cli_skill_sources_are_mandatory_in_a_populated_data_area_but_not_ui_assets(self):
        self.assertEqual(PACKAGED_UI_DATA_FILES & PACKAGED_EXAMPLE_SKILL_FILES, set())
        sources = Path(__file__).resolve().parents[1] / "examples/skills"
        self.assertEqual(PACKAGED_EXAMPLE_SKILL_FILES, {
            "data/share/skill2workflow/examples/skills/" + p.parent.name + "/SKILL.md" for p in sources.glob("*/SKILL.md")
        })
        with TemporaryDirectory() as temporary:
            wheel = Path(temporary) / "skill2workflow-0.1.0-py3-none-any.whl"
            prefix = "skill2workflow-0.1.0.data/"
            contents = {prefix + name: "fixture" for name in PACKAGED_DATA_FILES}
            _write_wheel(wheel, extra=contents)
            self.assertTrue(build_release_manifest(wheel)["files"])
            del contents[prefix + sorted(PACKAGED_EXAMPLE_SKILL_FILES)[0]]
            _write_wheel(wheel, extra=contents)
            with self.assertRaisesRegex(RuntimeError, "unexpected or missing"):
                build_release_manifest(wheel)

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
            for path in ("../outside.txt", "skill2workflow/./__init__.py", "skill2workflow//__init__.py"):
                with self.subTest(path=path):
                    _write_wheel(traversal, extra={path: "blocked"})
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
