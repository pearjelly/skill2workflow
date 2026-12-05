"""Portable, deterministic Workflow DSL bundles.

Bundles are deliberately small and boring: a ZIP archive containing one
validated Workflow DSL document and a value-free manifest.  They are useful
for sharing examples, reviewing a change outside a checkout, and moving a
workflow between local evaluation workspaces without turning a bundle into a
second execution format or a credential container.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import zipfile
from pathlib import Path, PureWindowsPath
from typing import Dict, Optional, Tuple

from ._atomic_publish import publish_new_file, staged_file
from ._json_values import unique_json_object
from .artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from .compiler import validate_workflow_structured
from .secret_hygiene import scan_json_value
from .workflow_diff import render_bundle_diff_text, workflow_diff_changes


BUNDLE_SCHEMA_VERSION = "skill2workflow-workflow-bundle-0.1.0"
BUNDLE_VERIFICATION_SCHEMA_VERSION = "skill2workflow-workflow-bundle-verification-0.1.0"
BUNDLE_DIFF_SCHEMA_VERSION = "skill2workflow-workflow-bundle-diff-0.1.0"
BUNDLE_ARCHIVE_DIFF_SCHEMA_VERSION = "skill2workflow-workflow-bundle-diff-0.2.0"
MAX_BUNDLE_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_BUNDLE_MEMBER_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES
MAX_BUNDLE_TOTAL_MEMBER_BYTES = 4 * 1024 * 1024
MAX_BUNDLE_MEMBERS = 2
_BUNDLE_MEMBERS = ("manifest.json", "workflow.json")
_READ_CHUNK_BYTES = 64 * 1024


def create_workflow_bundle(
    workflow: Dict[str, object],
    output: Path,
    *,
    overwrite: bool = False,
) -> Dict[str, object]:
    """Create one deterministic bundle and return a redacted summary.

    The operation validates the Workflow DSL and rejects obvious secret-like
    values before writing. Output is staged beside the destination and
    published atomically; replacement is only allowed on explicit overwrite.
    """

    _validate_bundle_workflow(workflow)
    workflow_bytes = _canonical_json_bytes(workflow, "workflow artifact")
    workflow_digest = _sha256(workflow_bytes)
    metadata = workflow.get("workflow", {})
    connectors = _connector_ids(workflow)
    manifest = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "workflow": {
            "id": str(metadata.get("id") or ""),
            "version": str(metadata.get("version") or ""),
            "schema_version": str(workflow.get("schema_version") or ""),
            "status": str(metadata.get("status") or ""),
            "bytes": len(workflow_bytes),
            "sha256": workflow_digest,
        },
        "files": [
            {
                "path": "workflow.json",
                "bytes": len(workflow_bytes),
                "sha256": workflow_digest,
            }
        ],
        "connectors": connectors,
        "secret_hygiene": {"status": "passed", "findings": 0},
    }
    manifest_bytes = _canonical_json_bytes(manifest, "bundle manifest")
    archive_bytes = _build_archive(manifest_bytes, workflow_bytes)
    if len(archive_bytes) > MAX_BUNDLE_ARCHIVE_BYTES:
        raise ValueError(
            f"workflow bundle exceeds {MAX_BUNDLE_ARCHIVE_BYTES} bytes"
        )

    destination = Path(output)
    _check_output_path(destination, overwrite=overwrite)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with staged_file(destination, archive_bytes, mode=0o644) as staged:
        if overwrite:
            _check_output_path(destination, overwrite=True)
            os.replace(staged, destination)
        else:
            try:
                publish_new_file(staged, destination)
            except FileExistsError:
                raise ValueError(f"bundle output already exists: {destination}") from None

    return {
        "schema_version": BUNDLE_VERIFICATION_SCHEMA_VERSION,
        "status": "created",
        "valid": True,
        "workflow_id": str(metadata.get("id") or ""),
        "workflow_version": str(metadata.get("version") or ""),
        "workflow_sha256": workflow_digest,
        "bundle_bytes": len(archive_bytes),
        "members": list(_BUNDLE_MEMBERS),
    }


def _new_verification_report() -> Dict[str, object]:
    return {
        "schema_version": BUNDLE_VERIFICATION_SCHEMA_VERSION,
        "valid": False,
        "bundle_bytes": 0,
        "bundle_sha256": "",
        "members": 0,
        "workflow": None,
        "errors": [],
    }


def _finalize_verification_report(
    report: Dict[str, object], workflow: Dict[str, object]
) -> Dict[str, object]:
    metadata = workflow.get("workflow", {})
    workflow_digest = report.pop("_workflow_sha256")
    report["workflow"] = {
        "id": str(metadata.get("id") or ""),
        "version": str(metadata.get("version") or ""),
        "schema_version": str(workflow.get("schema_version") or ""),
        "status": str(metadata.get("status") or ""),
        "bytes": report.pop("_workflow_bytes"),
        "sha256": workflow_digest,
    }
    report["valid"] = True
    report["errors"] = []
    return report


def verify_workflow_bundle(bundle: Path) -> Dict[str, object]:
    """Verify one bundle without extracting or executing it.

    Malformed archives return a stable ``valid: false`` report.  Values from
    the archive are never copied into errors, which keeps verification safe to
    use in CI and on untrusted shared artifacts.
    """

    report = _new_verification_report()
    try:
        raw = _read_bundle_bytes(Path(bundle))
    except (OSError, ValueError, zipfile.BadZipFile):
        report["errors"] = [{"code": "bundle_unreadable", "path": "$"}]
        return report
    report["bundle_bytes"] = len(raw)
    report["bundle_sha256"] = _sha256(raw)
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r"):
            pass
    except zipfile.BadZipFile:
        report["errors"] = [{"code": "bundle_unreadable", "path": "$"}]
        return report

    try:
        inspected = _inspect_bundle(raw, report)
    except (
        OSError,
        ValueError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        zipfile.BadZipFile,
        NotImplementedError,
        RuntimeError,
        EOFError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        _invalid(report, "invalid_archive", "$")
        return report

    if inspected is None:
        return report

    workflow, _ = inspected
    return _finalize_verification_report(report, workflow)


def load_verified_workflow_bundle(
    bundle: Path, *, expected_bundle_sha256: Optional[str] = None,
) -> Dict[str, object]:
    """Load a bundle's Workflow DSL only after the full verification boundary.

    This is the explicit local-import primitive used by ``bundle-publish``.
    It reads the archive in memory, never extracts files, and raises one fixed
    error for any invalid or unreadable bundle so callers cannot accidentally
    turn archive contents into an error response.
    """

    workflow, _ = load_verified_workflow_bundle_with_report(
        bundle, expected_bundle_sha256=expected_bundle_sha256,
    )
    return workflow


def load_verified_workflow_bundle_with_report(
    bundle: Path, *, expected_bundle_sha256: Optional[str] = None,
) -> Tuple[Dict[str, object], Dict[str, object]]:
    """Load a verified workflow and its value-free report from one read.

    The workflow and report are produced from the same bounded archive bytes,
    so an optional expected digest identifies exactly the bytes consumed,
    without reopening the path. It is not a signature or execution approval.
    """

    workflow, _, report = _load_verified_contents(bundle, expected_bundle_sha256)
    return workflow, report


def _validate_bundle_pin(pin: Optional[str], prefix: str = "") -> None:
    if pin is not None and (
        not isinstance(pin, str) or len(pin) != 64 or any(c not in "0123456789abcdef" for c in pin)
    ):
        raise ValueError(prefix + "expected bundle SHA-256 must be 64 lowercase hexadecimal characters")


def _load_verified_contents(
    bundle: Path, expected_bundle_sha256: Optional[str],
) -> Tuple[Dict[str, object], bytes, Dict[str, object]]:
    workflow, payload, report = _read_inspected_contents(bundle, expected_bundle_sha256)
    return workflow, payload, _finalize_verification_report(report, workflow)


def load_bundle_for_draft_review(
    bundle: Path, *, expected_bundle_sha256: Optional[str] = None,
) -> Dict[str, object]:
    """Read the original DSL for a static explanation, checking the original member bytes and optional pin."""
    workflow, _, _ = _read_inspected_contents(bundle, expected_bundle_sha256, draft_review=True)
    return workflow


def _read_inspected_contents(
    bundle: Path, expected_bundle_sha256: Optional[str], *, draft_review: bool = False,
) -> Tuple[Dict[str, object], bytes, Dict[str, object]]:
    _validate_bundle_pin(expected_bundle_sha256)
    report = _new_verification_report()
    try:
        raw = _read_bundle_bytes(Path(bundle))
        report["bundle_bytes"] = len(raw)
        report["bundle_sha256"] = _sha256(raw)
        inspected = _inspect_bundle(raw, report, draft_review=draft_review)
    except (
        OSError,
        ValueError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        zipfile.BadZipFile,
        NotImplementedError,
        RuntimeError,
        EOFError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as error:
        raise ValueError("workflow bundle verification failed") from error
    if inspected is None:
        raise ValueError("workflow bundle verification failed")
    if expected_bundle_sha256 is not None and report["bundle_sha256"] != expected_bundle_sha256:
        raise ValueError("workflow bundle does not match the reviewed archive SHA-256")
    workflow, payload = inspected
    return workflow, payload, report


def export_bundle_dsl(
    bundle: Path, output: Path, *, expected_bundle_sha256: Optional[str] = None,
) -> Dict[str, object]:
    """Publish only the verified workflow.json bytes to a new, explicit file."""
    _, payload, report = _load_verified_contents(bundle, expected_bundle_sha256)
    destination = Path(output)
    try:
        with staged_file(destination, payload) as staged:
            publish_new_file(staged, destination)
    except FileExistsError:
        raise ValueError("bundle DSL output already exists; choose a new file") from None
    except OSError:
        raise ValueError("bundle DSL export could not finish; check the output directory") from None
    return report


def diff_workflow_bundles(
    from_bundle: Path, to_bundle: Path, *, expected_from_bundle_sha256: Optional[str] = None,
    expected_to_bundle_sha256: Optional[str] = None, include_archive_digests: bool = False,
) -> Dict[str, object]:
    """Compare two verified bundles using the published diff semantics.

    A pin binds the corresponding operand to reviewed archive bytes. The
    optional digest profile also identifies those bytes in the result; it
    never changes what counts as a structural workflow change.
    """
    report, _, _ = _compare_verified_bundles(
        from_bundle, to_bundle, expected_from_bundle_sha256, expected_to_bundle_sha256, include_archive_digests)
    return report


def diff_workflow_bundles_text(
    from_bundle: Path, to_bundle: Path, *, expected_from_bundle_sha256: Optional[str] = None,
    expected_to_bundle_sha256: Optional[str] = None, include_archive_digests: bool = False,
) -> str:
    report, before, after = _compare_verified_bundles(
        from_bundle, to_bundle, expected_from_bundle_sha256, expected_to_bundle_sha256, include_archive_digests)
    return render_bundle_diff_text(report, before, after)


def _compare_verified_bundles(from_bundle, to_bundle, expected_from_bundle_sha256,
                              expected_to_bundle_sha256, include_archive_digests):
    # Check both expectations before opening either operand. Pins constrain
    # admission, not the output schema; only the explicit profile changes it.
    if not isinstance(include_archive_digests, bool):
        raise ValueError("include_archive_digests must be a boolean")
    _validate_bundle_pin(expected_from_bundle_sha256, "from: ")
    _validate_bundle_pin(expected_to_bundle_sha256, "to: ")
    contextual_errors = (include_archive_digests or expected_from_bundle_sha256 is not None
                         or expected_to_bundle_sha256 is not None)

    def load_side(side, path, pin):
        try:
            return load_verified_workflow_bundle_with_report(path, expected_bundle_sha256=pin)
        except ValueError as error:
            if contextual_errors:
                raise ValueError(f"{side}: {error}") from None
            raise

    from_workflow, from_report = load_side("from", from_bundle, expected_from_bundle_sha256)
    to_workflow, to_report = load_side("to", to_bundle, expected_to_bundle_sha256)
    from_meta = from_report.get("workflow") or {}
    to_meta = to_report.get("workflow") or {}
    workflow_id = str(from_meta.get("id") or "")
    if not workflow_id or workflow_id != str(to_meta.get("id") or ""):
        raise ValueError("workflow bundle IDs must match")
    changes = workflow_diff_changes(from_workflow, to_workflow)
    result = {
        "schema_version": BUNDLE_ARCHIVE_DIFF_SCHEMA_VERSION if include_archive_digests else BUNDLE_DIFF_SCHEMA_VERSION,
        "workflow_id": workflow_id,
        "from": {
            "version": str(from_meta.get("version") or ""),
            "status": str(from_meta.get("status") or ""),
            "sha256": str(from_meta.get("sha256") or ""),
        },
        "to": {
            "version": str(to_meta.get("version") or ""),
            "status": str(to_meta.get("status") or ""),
            "sha256": str(to_meta.get("sha256") or ""),
        },
        "changed": bool(changes["sections"]),
        "changes": changes,
    }
    if include_archive_digests:
        result["from"]["bundle_sha256"] = from_report["bundle_sha256"]
        result["to"]["bundle_sha256"] = to_report["bundle_sha256"]
        result["archive_changed"] = from_report["bundle_sha256"] != to_report["bundle_sha256"]
    return result, from_workflow, to_workflow


def _inspect_bundle(raw: bytes, report: Dict[str, object], *, draft_review: bool = False) -> Optional[Tuple[Dict[str, object], bytes]]:
    archive = zipfile.ZipFile(io.BytesIO(raw), "r")

    try:
        infos = archive.infolist()
        report["members"] = len(infos)
        if len(infos) > MAX_BUNDLE_MEMBERS:
            return _invalid(report, "too_many_members", "$.members")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            return _invalid(report, "duplicate_member", "$")
        if tuple(sorted(names)) != tuple(sorted(_BUNDLE_MEMBERS)):
            return _invalid(report, "unexpected_members", "$.members")
        total = 0
        member_data = {}
        for info in infos:
            if _is_symlink(info) or info.filename.endswith("/"):
                return _invalid(report, "unsafe_member", "$.members")
            if info.file_size > MAX_BUNDLE_MEMBER_BYTES:
                return _invalid(report, "member_too_large", "$.members")
            total += info.file_size
            if total > MAX_BUNDLE_TOTAL_MEMBER_BYTES:
                return _invalid(report, "members_too_large", "$.members")
            member_data[info.filename] = _read_member_bounded(
                archive, info, MAX_BUNDLE_MEMBER_BYTES
            )

        try:
            manifest = _parse_object(member_data["manifest.json"])
            workflow = _parse_object(member_data["workflow.json"])
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return _invalid(report, "invalid_json", "$")

        manifest_error = _validate_manifest(manifest, workflow, member_data["workflow.json"])
        if manifest_error:
            return _invalid(report, manifest_error[0], manifest_error[1])
        document = workflow
        if draft_review:
            from .explain import draft_review_document
            document = draft_review_document(workflow)
        workflow_errors = validate_workflow_structured(document)
        if workflow_errors:
            return _invalid(report, "invalid_workflow", "$.workflow")
        if _workflow_has_absolute_local_source_path(workflow):
            return _invalid(report, "local_source_path", "$.workflow")
        try:
            findings = scan_json_value(workflow, source="workflow.json")
        except RecursionError:
            return _invalid(report, "workflow_too_deep", "$.workflow")
        if findings:
            return _invalid(report, "secret_like_value", "$.workflow")

        report["_workflow_bytes"] = len(member_data["workflow.json"])
        report["_workflow_sha256"] = _sha256(member_data["workflow.json"])
        return workflow, member_data["workflow.json"]
    finally:
        archive.close()


def _validate_bundle_workflow(workflow: object) -> None:
    if not isinstance(workflow, dict):
        raise ValueError("workflow must be a JSON object")
    try:
        errors = validate_workflow_structured(workflow)
    except (TypeError, KeyError, AttributeError, RecursionError) as error:
        raise ValueError("workflow is invalid") from error
    if errors:
        first = errors[0]
        raise ValueError("workflow is invalid: {}".format(first.get("code", "invalid_workflow")))
    if _workflow_has_absolute_local_source_path(workflow):
        raise ValueError("workflow contains an absolute local source path")
    try:
        findings = scan_json_value(workflow, source="workflow.json")
    except RecursionError as error:
        raise ValueError("workflow is too deeply nested") from error
    if findings:
        raise ValueError("workflow contains secret-like values")


def _canonical_json_bytes(value: object, label: str) -> bytes:
    try:
        raw = (
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ValueError(f"{label} must be finite JSON") from error
    limit = MAX_WORKFLOW_ARTIFACT_BYTES if label == "workflow artifact" else MAX_BUNDLE_MEMBER_BYTES
    if len(raw) > limit:
        raise ValueError(f"{label} exceeds {limit} bytes")
    return raw


def _build_archive(manifest_bytes: bytes, workflow_bytes: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in (
            ("manifest.json", manifest_bytes),
            ("workflow.json", workflow_bytes),
        ):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return output.getvalue()


def _check_output_path(path: Path, *, overwrite: bool) -> None:
    if path.exists() or path.is_symlink():
        if not overwrite:
            raise ValueError(f"bundle output already exists: {path}")
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise ValueError("bundle output must be a regular file")


def _read_bundle_bytes(path: Path) -> bytes:
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise ValueError("workflow bundle must be a regular non-symlink file")
    if before.st_size > MAX_BUNDLE_ARCHIVE_BYTES:
        raise ValueError(f"workflow bundle exceeds {MAX_BUNDLE_ARCHIVE_BYTES} bytes")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != before.st_dev
            or opened.st_ino != before.st_ino
        ):
            raise ValueError("workflow bundle changed while being read")
        chunks = []
        remaining = MAX_BUNDLE_ARCHIVE_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_BUNDLE_ARCHIVE_BYTES:
            raise ValueError(f"workflow bundle exceeds {MAX_BUNDLE_ARCHIVE_BYTES} bytes")
        after = path.lstat()
        if after.st_dev != before.st_dev or after.st_ino != before.st_ino:
            raise ValueError("workflow bundle changed while being read")
        if after.st_size > MAX_BUNDLE_ARCHIVE_BYTES:
            raise ValueError(f"workflow bundle exceeds {MAX_BUNDLE_ARCHIVE_BYTES} bytes")
        return raw
    finally:
        os.close(descriptor)


def _read_member_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    with archive.open(info, "r") as handle:
        chunks = []
        remaining = limit + 1
        while remaining:
            chunk = handle.read(min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    if len(raw) > limit:
        raise ValueError("bundle member exceeds size limit")
    return raw


def _parse_object(raw: bytes) -> Dict[str, object]:
    value = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant,
                       object_pairs_hook=unique_json_object)
    if not isinstance(value, dict):
        raise ValueError("bundle JSON member must be an object")
    return value


def _validate_manifest(
    manifest: Dict[str, object], workflow: Dict[str, object], workflow_bytes: bytes
) -> Optional[Tuple[str, str]]:
    if set(manifest) != {
        "schema_version",
        "workflow",
        "files",
        "connectors",
        "secret_hygiene",
    }:
        return "manifest_fields", "$.manifest"
    if manifest.get("schema_version") != BUNDLE_SCHEMA_VERSION:
        return "manifest_schema", "$.manifest.schema_version"
    workflow_meta = manifest.get("workflow")
    if not isinstance(workflow_meta, dict):
        return "manifest_workflow", "$.manifest.workflow"
    if set(workflow_meta) != {
        "id",
        "version",
        "schema_version",
        "status",
        "bytes",
        "sha256",
    }:
        return "manifest_workflow_fields", "$.manifest.workflow"
    actual_meta = workflow.get("workflow")
    if not isinstance(actual_meta, dict):
        return "invalid_workflow", "$.workflow"
    expected = {
        "id": str(actual_meta.get("id") or ""),
        "version": str(actual_meta.get("version") or ""),
        "schema_version": str(workflow.get("schema_version") or ""),
        "status": str(actual_meta.get("status") or ""),
        "bytes": len(workflow_bytes),
        "sha256": _sha256(workflow_bytes),
    }
    if workflow_meta != expected:
        return "manifest_workflow_mismatch", "$.manifest.workflow"
    files = manifest.get("files")
    expected_file = {
        "path": "workflow.json",
        "bytes": len(workflow_bytes),
        "sha256": _sha256(workflow_bytes),
    }
    if files != [expected_file]:
        return "manifest_files_mismatch", "$.manifest.files"
    expected_connectors = _connector_ids(workflow)
    if manifest.get("connectors") != expected_connectors:
        return "manifest_connectors_mismatch", "$.manifest.connectors"
    if not isinstance(manifest.get("connectors"), list) or not all(
        isinstance(item, str) and item for item in manifest["connectors"]
    ):
        return "manifest_connectors", "$.manifest.connectors"
    if manifest.get("secret_hygiene") != {"status": "passed", "findings": 0}:
        return "manifest_secret_hygiene", "$.manifest.secret_hygiene"
    return None


def _invalid(report: Dict[str, object], code: str, path: str):
    report["errors"] = [{"code": code, "path": path}]
    return None


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _connector_ids(workflow: Dict[str, object]):
    nodes = workflow.get("nodes", [])
    if not isinstance(nodes, list):
        return []
    return sorted(
        {
            str((node.get("connector") or {}).get("id") or "")
            for node in nodes
            if isinstance(node, dict)
            and isinstance(node.get("connector"), dict)
            and str((node.get("connector") or {}).get("id") or "")
        }
    )


def _workflow_has_absolute_local_source_path(workflow: Dict[str, object]) -> bool:
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return False
    for node in nodes:
        if not isinstance(node, dict):
            continue
        metadata = node.get("metadata")
        if not isinstance(metadata, dict):
            continue
        source = metadata.get("source")
        if not isinstance(source, dict):
            continue
        reference = source.get("file")
        if isinstance(reference, str) and _is_absolute_local_source_path(reference):
            return True
    return False


def _is_absolute_local_source_path(reference: str) -> bool:
    return (
        Path(reference).is_absolute()
        or PureWindowsPath(reference).is_absolute()
        or reference.lower().startswith("file://")
    )


def _reject_json_constant(value: str):
    raise ValueError("bundle JSON must contain finite values")
