"""Minimal source checkout and matching wheel payload for release-gate tests."""

import json
import stat
import zipfile
from pathlib import Path

from scripts.release_manifest import PACKAGED_DATA_FILES


def seed_wheel_sources(repo):
    init = repo / "src/skill2workflow/__init__.py"
    init.parent.mkdir(parents=True, exist_ok=True)
    init.write_bytes(b"__version__ = '0.1.0'\n")
    payload = {"skill2workflow/__init__.py": init.read_bytes()}
    for name in sorted(PACKAGED_DATA_FILES):
        path = repo / name.removeprefix("data/share/skill2workflow/")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"fixture")
        payload["skill2workflow-0.1.0.data/" + name] = path.read_bytes()
    return payload


def write_release_test_wheel(
    path: Path,
    *,
    extra=None,
    duplicate_member: bool = False,
    metadata_extra: str = "",
    symlink_member: bool = False,
    license_expression: str = "Apache-2.0",
    wheel_record: bool = True,
) -> None:
    metadata = (
        "Metadata-Version: 2.4\n"
        "Name: skill2workflow\n"
        "Version: 0.1.0\n"
        "Requires-Python: >=3.9\n"
        f"License-Expression: {license_expression}\n"
        + metadata_extra
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("skill2workflow/__init__.py", "__version__ = '0.1.0'\n")
        archive.writestr("skill2workflow-0.1.0.dist-info/METADATA", metadata)
        if wheel_record:
            archive.writestr("skill2workflow-0.1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        for name, value in (extra or {}).items():
            archive.writestr(name, value)
        if duplicate_member:
            archive.writestr("skill2workflow/__init__.py", "duplicate\n")
        if symlink_member:
            info = zipfile.ZipInfo("skill2workflow/link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../outside")


def assert_public_receipt(case, output, evidence, writer):
    writer(output, evidence)
    case.assertEqual(json.loads(output.read_bytes()), evidence)
    case.assertEqual(output.stat().st_mode & 0o777, 0o644)
    case.assertEqual(list(output.parent.glob("*.tmp")), [])
