#!/usr/bin/env python3
"""Create a value-free provenance manifest for one skill2workflow wheel."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
import zipfile
from email.parser import Parser
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional


MANIFEST_SCHEMA_VERSION = "skill2workflow-release-artifact-manifest-0.1.0"
_MAX_RECEIPT_BYTES = 8 * 1024 * 1024
_MISMATCH = "wheel does not match the expected release manifest"
_PACKAGE_ROOT = "skill2workflow"
_FORBIDDEN_PARTS = {"__pycache__", "pilot-evidence", "private", "secrets"}
_FORBIDDEN_SUFFIXES = {
    ".db",
    ".env",
    ".jsonl",
    ".key",
    ".pem",
    ".pyc",
    ".sqlite",
    ".sqlite3",
    ".token",
}
PACKAGED_UI_DATA_FILES = frozenset(
    {
        "data/share/skill2workflow/web/app.js",
        "data/share/skill2workflow/web/control.css",
        "data/share/skill2workflow/web/control.html",
        "data/share/skill2workflow/web/control.js",
        "data/share/skill2workflow/web/index.html",
        "data/share/skill2workflow/web/editor-helper.js",
        "data/share/skill2workflow/web/input-review.js",
        "data/share/skill2workflow/web/styles.css",
        "data/share/skill2workflow/web/vendor/litegraph-0.7.18/LICENSE",
        "data/share/skill2workflow/web/vendor/litegraph-0.7.18/README.md",
        "data/share/skill2workflow/web/vendor/litegraph-0.7.18/litegraph.css",
        "data/share/skill2workflow/web/vendor/litegraph-0.7.18/litegraph.min.js",
        "data/share/skill2workflow/examples/control-plane-snapshot.json",
        "data/share/skill2workflow/examples/workflows/approval-flow.litegraph.json",
        "data/share/skill2workflow/examples/workflows/approval-flow.workflow.json",
        "data/share/skill2workflow/examples/workflows/customer-service-escalation.litegraph.json",
        "data/share/skill2workflow/examples/workflows/customer-service-escalation.workflow.json",
        "data/share/skill2workflow/examples/workflows/http-connector.litegraph.json",
        "data/share/skill2workflow/examples/workflows/http-connector.workflow.json",
        "data/share/skill2workflow/examples/workflows/http-action-flow.litegraph.json",
        "data/share/skill2workflow/examples/workflows/http-action-flow.workflow.json",
        "data/share/skill2workflow/examples/workflows/operations-analysis.litegraph.json",
        "data/share/skill2workflow/examples/workflows/operations-analysis.workflow.json",
        "data/share/skill2workflow/examples/workflows/risk-review.litegraph.json",
        "data/share/skill2workflow/examples/workflows/risk-review.workflow.json",
        "data/share/skill2workflow/examples/workflows/risk-routing.litegraph.json",
        "data/share/skill2workflow/examples/workflows/risk-routing.workflow.json",
        "data/share/skill2workflow/examples/workflows/sales-follow-up.litegraph.json",
        "data/share/skill2workflow/examples/workflows/sales-follow-up.workflow.json",
    }
)


def _read_regular_bytes(path: Path, *, limit=None, expected_size=None):
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | getattr(os, "O_NONBLOCK", 0))) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (limit is not None and info.st_size > limit):
            raise ValueError("not an admissible regular file")
        if expected_size is not None and info.st_size != expected_size:
            raise RuntimeError(_MISMATCH)
        raw = stream.read(info.st_size + 1)
    if len(raw) != info.st_size:
        raise ValueError("file changed size during inspection")
    return raw


def build_release_manifest(wheel: Path, *, expected_artifact=None) -> Dict[str, object]:
    """Return a deterministic, independently verifiable wheel manifest."""

    wheel = Path(wheel).resolve()
    try:
        expected_size = None
        if expected_artifact is not None:
            expected_size = expected_artifact.get("size_bytes")
            if expected_artifact.get("filename") != wheel.name or type(expected_size) is not int or expected_size < 0:
                raise RuntimeError(_MISMATCH)
        raw_wheel = _read_regular_bytes(wheel, expected_size=expected_size)
        artifact = {
            "filename": wheel.name,
            "size_bytes": len(raw_wheel),
            "sha256": hashlib.sha256(raw_wheel).hexdigest(),
        }
        if expected_artifact is not None and artifact != expected_artifact:
            raise RuntimeError(_MISMATCH)
        # Bind the archive digest and member digests to the very same bytes,
        # even if a build replaces the path during inspection.
        with zipfile.ZipFile(BytesIO(raw_wheel)) as archive:
            all_infos = archive.infolist()
            if any(_is_symlink(info) for info in all_infos):
                raise RuntimeError("wheel contains a symlink member")
            all_names = [info.filename for info in all_infos]
            _validate_member_names(all_names)
            if len(all_names) != len(set(all_names)):
                raise RuntimeError("wheel contains duplicate member names")
            infos = [info for info in all_infos if not info.is_dir()]
            names = [info.filename for info in infos]

            dist_info = _dist_info_root(names)
            data_root = f"{dist_info[:-len('.dist-info')]}.data"
            roots = {PurePosixPath(name).parts[0] for name in names}
            unexpected = sorted(roots - {_PACKAGE_ROOT, dist_info, data_root})
            if unexpected:
                raise RuntimeError("wheel contains unexpected top-level content")
            if data_root in roots:
                data_members = {
                    name[len(data_root) + 1 :]
                    for name in names
                    if name.startswith(f"{data_root}/")
                }
                if data_members != PACKAGED_UI_DATA_FILES:
                    raise RuntimeError("wheel data area contains unexpected or missing members")

            metadata_name = f"{dist_info}/METADATA"
            if metadata_name not in names:
                raise RuntimeError("wheel metadata is missing")
            metadata = Parser().parsestr(
                archive.read(metadata_name).decode("utf-8")
            )
            name = metadata.get("Name", "")
            version = metadata.get("Version", "")
            if name != _PACKAGE_ROOT or not version:
                raise RuntimeError("wheel metadata does not identify skill2workflow")
            if dist_info != f"{_PACKAGE_ROOT}-{version}.dist-info":
                raise RuntimeError("wheel dist-info identity does not match metadata")
            runtime_dependencies = metadata.get_all("Requires-Dist") or []
            if runtime_dependencies:
                raise RuntimeError("wheel declares unexpected runtime dependencies")

            entries = []
            for info in sorted(infos, key=lambda item: item.filename):
                content = archive.read(info)
                entries.append(
                    {
                        "path": info.filename,
                        "size_bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                    }
                )

            wheel_tags = _wheel_tags(archive, dist_info, names)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        raise RuntimeError("wheel contents could not be inspected") from error

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "artifact": artifact,
        "distribution": {
            "name": name,
            "version": version,
            "requires_python": metadata.get("Requires-Python", ""),
            "license_expression": metadata.get("License-Expression", ""),
            "runtime_dependencies": [],
            "wheel_tags": wheel_tags,
        },
        "files": entries,
    }


def verify_current_wheel_sources(manifest: Dict[str, object], repo: Path) -> None:
    """Check a freshly built manifest against the checkout, not historical wheels."""
    entries = {entry["path"]: entry for entry in manifest["files"]}
    src = repo / "src"
    modules = {path.relative_to(src).as_posix(): path for path in (src / _PACKAGE_ROOT).rglob("*.py")
               if "__pycache__" not in path.relative_to(src).parts}
    if (f"{_PACKAGE_ROOT}/__init__.py" not in modules or
            {key for key in entries if key.startswith(_PACKAGE_ROOT + "/")} != modules.keys()):
        raise RuntimeError("wheel runtime module inventory differs from checkout")
    prefix = f"{_PACKAGE_ROOT}-{manifest['distribution']['version']}.data/"
    assets = {prefix + name: repo / name.removeprefix("data/share/skill2workflow/") for name in PACKAGED_UI_DATA_FILES}
    if {key for key in entries if key.startswith(prefix)} != assets.keys():
        raise RuntimeError("wheel is missing packaged assets required by the current checkout")
    for name, path in {**modules, **assets}.items():
        entry = entries[name]
        if (not path.is_file() or path.stat().st_size != entry["size_bytes"]
                or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]):
            raise RuntimeError(f"wheel payload differs from checkout: {path.relative_to(repo).as_posix()}")


def write_release_manifest(output: Path, manifest: Dict[str, object]) -> None:
    """Atomically write one public JSON manifest without exposing source paths."""

    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temporary = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent)
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o644)
        os.replace(temporary, output)
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def verify_release_manifest(wheel: Path, expected: Path) -> Dict[str, object]:
    """Compare the whole receipt, including file order, without rewriting it."""

    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    def bounded_integer(value):
        if len(value) > 20:  # ZIP64 sizes have at most 20 decimal digits.
            raise ValueError
        return int(value)

    def non_integer(_value):
        raise ValueError

    try:
        raw = _read_regular_bytes(expected, limit=_MAX_RECEIPT_BYTES)
        saved = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_int=bounded_integer,
            parse_float=non_integer,
            parse_constant=non_integer,
        )
        canonical = json.dumps(saved, sort_keys=True)
    except (OSError, ValueError, RecursionError):
        raise ValueError("invalid or unreadable expected manifest: use a regular UTF-8 JSON file up to 8 MiB") from None
    if not isinstance(saved, dict) or not isinstance(saved.get("artifact"), dict):
        raise RuntimeError(_MISMATCH)
    manifest = build_release_manifest(wheel, expected_artifact=saved["artifact"])
    # Ordinary Python equality treats false and a zero byte length as equal.
    if canonical != json.dumps(manifest, sort_keys=True):
        raise RuntimeError(_MISMATCH)
    return manifest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="release_manifest",
        description="Create or verify a provenance manifest for one wheel.",
    )
    parser.add_argument("--wheel", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="Write a new manifest")
    mode.add_argument(
        "--verify",
        type=Path,
        metavar="MANIFEST",
        help="Compare with an existing trusted manifest without writing files",
    )
    args = parser.parse_args(argv)
    try:
        if args.verify is not None:
            manifest = verify_release_manifest(args.wheel, args.verify)
            print(
                json.dumps(
                    {
                        "status": "verified",
                        "artifact_sha256": manifest["artifact"]["sha256"],
                        "file_count": len(manifest["files"]),
                    },
                    indent=2,
                )
            )
            return 0
        manifest = build_release_manifest(args.wheel)
        if args.output:
            write_release_manifest(args.output, manifest)
            result = {
                "status": "written",
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "output": str(Path(args.output).resolve()),
                "artifact_sha256": manifest["artifact"]["sha256"],
                "file_count": len(manifest["files"]),
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


def _validate_member_names(names: List[str]) -> None:
    if not names:
        raise RuntimeError("wheel contains no files")
    paths = [PurePosixPath(name) for name in names]
    if any(
        not name
        or "\\" in name
        or path.is_absolute()
        or not path.parts
        or any(part in ("", ".", "..") for part in path.parts)
        for name, path in zip(names, paths)
    ):
        raise RuntimeError("wheel contains an unsafe member path")
    if any(
        _FORBIDDEN_PARTS.intersection(path.parts)
        or path.suffix.lower() in _FORBIDDEN_SUFFIXES
        for path in paths
    ):
        raise RuntimeError("wheel contains private or state artifacts")


def _dist_info_root(names: List[str]) -> str:
    roots = sorted(
        {
            PurePosixPath(name).parts[0]
            for name in names
            if PurePosixPath(name).parts[0].endswith(".dist-info")
        }
    )
    if len(roots) != 1:
        raise RuntimeError("wheel must contain exactly one dist-info directory")
    return roots[0]


def _wheel_tags(archive: zipfile.ZipFile, dist_info: str, names: List[str]) -> List[str]:
    wheel_name = f"{dist_info}/WHEEL"
    if wheel_name not in names:
        return []
    text = archive.read(wheel_name).decode("utf-8")
    return sorted(
        value.strip()
        for line in text.splitlines()
        if line.startswith("Tag:")
        for value in [line.split(":", 1)[1]]
        if value.strip()
    )


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_IFMT(mode) == stat.S_IFLNK


if __name__ == "__main__":
    raise SystemExit(main())
