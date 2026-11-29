import hashlib
import json
import stat
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.release_manifest import (
    PACKAGED_DATA_FILES,
    PACKAGED_EXAMPLE_SKILL_FILES,
    MANIFEST_SCHEMA_VERSION,
    PACKAGED_UI_DATA_FILES,
    build_release_manifest,
    write_release_manifest,
)


class ReleaseManifestTests(TestCase):
    def test_config_schema_is_required_for_current_wheels_but_older_manifests_still_verify(self):
        from scripts import package_smoke

        member = "data/share/skill2workflow/schemas/service-config-0.2.0.schema.json"
        root = Path(__file__).resolve().parents[1]
        self.assertIn(member, PACKAGED_DATA_FILES)
        self.assertNotIn(member, PACKAGED_UI_DATA_FILES)
        prefix = "skill2workflow-0.1.0.data/"
        retry_assets = {name for name in PACKAGED_DATA_FILES if "http-operation-retry" in name}
        self.assertEqual(len(retry_assets), 3)
        contents = {prefix + name: "fixture" for name in PACKAGED_DATA_FILES - retry_assets if name != member}
        with TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "skill2workflow-0.1.0-py3-none-any.whl"
            _write_wheel(wheel, extra=contents)
            old_manifest = build_release_manifest(wheel)
            self.assertNotIn(prefix + member, {entry["path"] for entry in old_manifest["files"]})
            with self.assertRaisesRegex(RuntimeError, "missing packaged"):
                package_smoke._verify_packaged_data_assets(wheel, root)
            source = (root / "schemas/service-config-0.2.0.schema.json").read_bytes()
            contents[prefix + member] = source
            _write_wheel(wheel, extra=contents)
            self.assertTrue(build_release_manifest(wheel)["files"])
            with self.assertRaisesRegex(RuntimeError, "missing packaged"):
                package_smoke._verify_packaged_data_assets(wheel, root)
            contents.update({prefix + name: "fixture" for name in retry_assets})
            del contents[prefix + member]
            _write_wheel(wheel, extra=contents)
            with self.assertRaisesRegex(RuntimeError, "unexpected or missing"):
                build_release_manifest(wheel)
            for wrong in (b"{}", b" " * len(source)):
                contents[prefix + member] = wrong
                _write_wheel(wheel, extra=contents)
                with self.assertRaisesRegex(RuntimeError, "schema differs"):
                    package_smoke._verify_packaged_data_assets(wheel, root)
            contents[prefix + member] = source
            _write_wheel(wheel, extra=contents)
            package_smoke._verify_packaged_data_assets(wheel, root)
            self.assertIn(prefix + member, {entry["path"] for entry in build_release_manifest(wheel)["files"]})
            contents[prefix + member + ".old"] = b"{}"
            _write_wheel(wheel, extra=contents)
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
