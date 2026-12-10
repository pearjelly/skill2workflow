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
from itertools import accumulate
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional


MANIFEST_SCHEMA_VERSION = "skill2workflow-release-artifact-manifest-0.1.0"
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
_MAX_RECEIPT_BYTES = 8 * 1024 * 1024
_MISMATCH = "wheel does not match the expected release manifest"


def locked_wheel_dependencies():
    direct = (Path(__file__).resolve().parents[1] / "requirements-runtime.in").read_text().splitlines()
    return {line.strip() for line in direct if line.strip() and not line.startswith("#")} | {
        'PyJWT[crypto]<3,>=2.10; extra == "oidc"',
        'psycopg[pool]>=3.2; extra == "postgres"',
        'opentelemetry-api>=1.27; extra == "otel"',
        'opentelemetry-sdk>=1.27; extra == "otel"',
        'opentelemetry-exporter-otlp-proto-http>=1.27; extra == "otel"',
    }


def _assets(*paths: str):
    return frozenset("data/share/skill2workflow/" + path for path in paths)


def _workflows(*names: str):
    return _assets(*(f"examples/workflows/{name}.{kind}.json"
                     for name in names for kind in ("workflow", "litegraph")))


def _skills(*names: str):
    return _assets(*(f"examples/skills/{name}/SKILL.md" for name in names))


_INITIAL_SKILLS = _skills("approval-flow", "customer-service-escalation", "http-action-flow", "operations-analysis",
                          "risk-review", "sales-follow-up", "two-stage-http")
_RETRY_SKILL = _skills("http-operation-retry")
PACKAGED_EXAMPLE_SKILL_FILES = _INITIAL_SKILLS | _RETRY_SKILL | _skills("risk-routing")
PACKAGED_SERVICE_CONFIG_SCHEMA = "data/share/skill2workflow/schemas/service-config-0.2.0.schema.json"

# Append complete, observed data-area changes in order; never infer an old
# wheel by subtracting optional files from today's allowlist. Within each
# pair the first group is public UI data; the second is for the local CLI.
_NONE = frozenset()
_DATA_ADDITIONS = (
    (_assets("web/app.js", "web/control.css", "web/control.html", "web/index.html", "web/styles.css",
             "examples/control-plane-snapshot.json") |
     _workflows("approval-flow", "customer-service-escalation", "http-connector", "operations-analysis",
                "risk-review", "sales-follow-up"), _NONE),
    (_assets(*(f"web/vendor/litegraph-0.7.18/{name}"
               for name in ("LICENSE", "README.md", "litegraph.css", "litegraph.min.js"))), _NONE),
    (_assets("web/control.js"), _NONE),
    (_workflows("http-action-flow"), _NONE),
    (_assets("web/input-review.js"), _NONE),
    (_workflows("two-stage-http"), _INITIAL_SKILLS),
    (_NONE, frozenset({PACKAGED_SERVICE_CONFIG_SCHEMA})),
    (_workflows("http-operation-retry"), _RETRY_SKILL),
    (_assets("web/editor-helper.js"), _NONE),
    (_assets("web/editor-json.js"), _NONE),
)
_DATA_LAYOUTS = tuple(accumulate((ui | cli for ui, cli in _DATA_ADDITIONS), frozenset.union))
# The DSL 0.2 mainline shipped the risk-routing example before the CLI example pack.
_MAINLINE_UI_LAYOUT = (_DATA_LAYOUTS[4] | _workflows("risk-routing")
                       | _assets("web/editor-helper.js"))
_DATA_LAYOUTS += (_MAINLINE_UI_LAYOUT, _DATA_LAYOUTS[-1] | _MAINLINE_UI_LAYOUT | _skills("risk-routing"))
_WORKSPACE_ASSETS = _assets("web/assets/workspace.css", "web/assets/workspace.js", "web/assets/licenses.md")
_RETIRED_UI = _assets("web/control.css", "web/control.js", "web/app.js", "web/editor-helper.js",
                      "web/input-review.js", "web/styles.css", *(f"web/vendor/litegraph-0.7.18/{name}"
                        for name in ("LICENSE", "README.md", "litegraph.css", "litegraph.min.js")))
_DATA_LAYOUTS += ((_DATA_LAYOUTS[-1] - _RETIRED_UI) | _WORKSPACE_ASSETS | _assets("schemas/openapi.json"),)
_VENDOR_ASSET = _assets("web/assets/vendor.js")
_DATA_LAYOUTS += (_DATA_LAYOUTS[-1] | _VENDOR_ASSET,)
# Current wheels export OpenAPI from the same typed routes they execute.
_DATA_LAYOUTS += (_DATA_LAYOUTS[-1] - _assets("schemas/openapi.json"),)
PACKAGED_DATA_FILES = _DATA_LAYOUTS[-1]
PACKAGED_UI_DATA_FILES = frozenset().union(_VENDOR_ASSET, _WORKSPACE_ASSETS, _MAINLINE_UI_LAYOUT, *(ui for ui, _ in _DATA_ADDITIONS)) - _RETIRED_UI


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

    return inspect_release_wheel(wheel, expected_artifact=expected_artifact)[0]


def inspect_release_wheel(wheel: Path, *, expected_artifact=None):
    """Read one wheel snapshot and return its provenance and distribution metadata."""
    manifest, metadata, _ = _wheel_snapshot(wheel, expected_artifact)
    return manifest, metadata


def reproducible_manifest(first: Path, second: Path):
    """Bind both fixed-epoch builds to the same bytes and published filename."""
    manifest, _, first_bytes = _wheel_snapshot(first)
    try:
        matches = (manifest["artifact"]["filename"] == second.name and
                   first_bytes == _read_regular_bytes(second, limit=len(first_bytes)))
    except (OSError, ValueError):
        matches = False
    if not matches:
        raise RuntimeError("fixed-epoch wheel builds are not reproducible")
    return manifest


def _wheel_snapshot(wheel: Path, expected_artifact=None):
    wheel = Path(wheel).resolve()
    try:
        expected_size = None
        if expected_artifact is not None:
            expected_size = expected_artifact.get("size_bytes")
            if expected_artifact.get("filename") != wheel.name or type(expected_size) is not int or expected_size < 0:
                raise RuntimeError(_MISMATCH)
        raw_wheel = _read_regular_bytes(wheel, expected_size=expected_size)
        artifact = {"filename": wheel.name, "size_bytes": len(raw_wheel), "sha256": hashlib.sha256(raw_wheel).hexdigest()}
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
            if any(_FORBIDDEN_PARTS.intersection(path.parts) or path.suffix.lower() in _FORBIDDEN_SUFFIXES
                   for path in map(PurePosixPath, all_names)):
                raise RuntimeError("wheel contains private or state artifacts")
            if data_root in roots:
                data_members = {
                    name[len(data_root) + 1 :]
                    for name in names
                    if name.startswith(f"{data_root}/")
                }
                # Provenance for an existing wheel uses its original inventory.
                # The current build qualifier separately requires all current assets.
                if data_members not in _DATA_LAYOUTS:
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
            legacy = not runtime_dependencies and metadata.get("Requires-Python") == ">=3.9"
            if not legacy and sorted(runtime_dependencies) != sorted(locked_wheel_dependencies()):
                raise RuntimeError("wheel metadata declares unexpected runtime dependencies")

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
            "runtime_dependencies": sorted(runtime_dependencies),
            "wheel_tags": wheel_tags,
        },
        "files": entries,
    }, metadata, raw_wheel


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
    assets = {prefix + name: repo / name.removeprefix("data/share/skill2workflow/") for name in PACKAGED_DATA_FILES}
    if {key for key in entries if key.startswith(prefix)} != assets.keys():
        raise RuntimeError("wheel is missing packaged assets required by the current checkout")
    for name, path in {**modules, **assets}.items():
        entry = entries[name]
        if (not path.is_file() or path.stat().st_size != entry["size_bytes"]
                or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]):
            raise RuntimeError(f"wheel payload differs from checkout: {path.relative_to(repo).as_posix()}")


def qualification_receipt(scope, digest):
    """Identify the installed wheel and the checks completed by this one runner."""
    if scope not in ("all", "operator", "runtime") or not isinstance(digest, str) or len(digest) != 64 or any(
        char not in "0123456789abcdef" for char in digest
    ):
        raise ValueError("invalid package qualification scope or digest")
    return {"schema_version": "skill2workflow-package-qualification-0.1.0", "scope": scope,
            "status": "passed", "release_artifact_sha256": digest}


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
    saved = read_release_receipt(expected)
    if not isinstance(saved, dict) or not isinstance(saved.get("artifact"), dict):
        raise RuntimeError(_MISMATCH)
    manifest = build_release_manifest(wheel, expected_artifact=saved["artifact"])
    if not same_receipt(saved, manifest):
        raise RuntimeError(_MISMATCH)
    return manifest


def same_receipt(actual, expected):
    """Compare JSON without treating false as a zero byte count."""
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def read_release_receipt(path: Path):
    """Read a bounded UTF-8 release receipt with unique keys and integer counts."""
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
        raw = _read_regular_bytes(path, limit=_MAX_RECEIPT_BYTES)
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                           parse_int=bounded_integer, parse_float=non_integer, parse_constant=non_integer)
    except (OSError, ValueError, RecursionError):
        raise ValueError("invalid or unreadable expected manifest: use a regular UTF-8 JSON file up to 8 MiB") from None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="release_manifest",
        description="Create a value-free provenance manifest for one wheel.",
    )
    parser.add_argument("--wheel", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="Write a new manifest")
    mode.add_argument("--verify", type=Path, metavar="MANIFEST", help="Compare with an existing trusted manifest without writing files")
    args = parser.parse_args(argv)
    try:
        if args.verify is not None:
            manifest = verify_release_manifest(args.wheel, args.verify)
            print(json.dumps({"status": "verified", "artifact_sha256": manifest["artifact"]["sha256"],
                              "file_count": len(manifest["files"])}, indent=2))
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
        or any(part in ("", ".", "..") for part in name.removesuffix("/").split("/"))
        for name, path in zip(names, paths, strict=True)
    ):
        raise RuntimeError("wheel contains an unsafe member path")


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
