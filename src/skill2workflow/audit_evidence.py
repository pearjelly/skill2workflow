"""Bounded, redacted local exports for independently retained audit evidence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict

from .state_layout import VERSIONED_LAYOUTS, runtime_database
from ._sqlite_access import sqlite_connection
from pydantic import ValidationError

from .domain.evidence import (
    AUDIT_EVIDENCE_SCHEMA_VERSION, AuditEvidence, EvidenceIntegrity, parse_evidence_integer as _parse_evidence_integer,
)
from .private_json import (
    ensure_private_directory_anchored,
    read_json_anchored,
    write_private_json_anchored,
)
from .dashboard import (
    _encode_audit_page_cursor,
    build_audit_event_page_from_control,
)
from .state_layout import LEGACY_STATE_LAYOUT_VERSION, inspect_state_layout
from .storage import (
    _audit_page_from_connection,
    _sqlite_read_snapshot,
    _verify_audit_integrity_connection,
)


AUDIT_EVIDENCE_VERIFICATION_SCHEMA_VERSION = "skill2workflow-audit-evidence-verification-0.1.0"
MAX_AUDIT_EVIDENCE_BYTES = 1024 * 1024

def export_audit_evidence(
    state_dir: Path,
    output: Path,
    *,
    max_items: int = 100,
    workflow_id: str = "",
    workflow_version: str = "",
    run_id: str = "",
    event_type: str = "",
) -> Dict[str, object]:
    """Create one new private export from a valid SQLite audit-chain window.

    The export is intentionally one bounded, redacted page, not a historical
    archive. It is never written unless the full local SQLite audit chain is
    valid in the same snapshot as the exported page.
    """

    root = Path(state_dir)
    if (root / "audit.log.jsonl").exists() and not (runtime_database(root, "control.sqlite3")).exists():
        raise ValueError("audit evidence export requires SQLite storage")
    layout = inspect_state_layout(root)
    if layout == LEGACY_STATE_LAYOUT_VERSION:
        raise ValueError("legacy SQLite state requires an explicit state-upgrade into a new directory")
    if layout not in VERSIONED_LAYOUTS:
        raise ValueError("audit evidence source unavailable")
    database = runtime_database(root, "control.sqlite3")
    try:
        with sqlite_connection(database, mode="ro") as connection:
            with _sqlite_read_snapshot(connection):
                integrity = _verify_audit_integrity_connection(connection)
                if integrity.get("status") != "valid":
                    raise ValueError("audit evidence export requires valid SQLite audit integrity")
                page = build_audit_event_page_from_control(
                    _SnapshotAuditReader(connection),
                    max_items=max_items,
                    workflow_id=workflow_id,
                    workflow_version=workflow_version,
                    run_id=run_id,
                    event_type=event_type,
                )
    except sqlite3.Error as error:
        raise ValueError("audit evidence source unavailable") from error
    evidence = {
        "schema_version": AUDIT_EVIDENCE_SCHEMA_VERSION,
        "integrity": {field: integrity.get(field) for field in EvidenceIntegrity.model_fields},
        "audit_page": page,
    }
    validate_audit_evidence(evidence, check_page_consistency=True)
    if len(json.dumps(evidence, ensure_ascii=False, indent=2).encode("utf-8")) + 1 > MAX_AUDIT_EVIDENCE_BYTES:
        raise ValueError("audit evidence export exceeds its byte limit")
    output_path = Path(output)
    ensure_private_directory_anchored(output_path.parent)
    write_private_json_anchored(output_path, evidence, require_missing=True)
    window = page["window"]
    return {
        "output": str(output_path),
        "event_count": len(page["events"]),
        "truncated": bool(window["truncated"]),
        "head_digest": str(integrity.get("head_digest", "")),
    }


class _SnapshotAuditReader:
    """Adapt a read-only SQLite snapshot to the existing redacted page builder."""

    def __init__(self, connection):
        self.connection = connection

    def audit_page(self, max_items, **kwargs):
        return _audit_page_from_connection(self.connection, max_items, **kwargs)


def verify_audit_evidence_file(path: Path, *, check_page_consistency: bool = False) -> Dict[str, object]:
    """Read one bounded private export and validate only its public contract."""

    evidence = read_json_anchored(
        Path(path), owner_only=True, max_bytes=MAX_AUDIT_EVIDENCE_BYTES,
        parse_int=_parse_evidence_integer,
    )
    return validate_audit_evidence(evidence, check_page_consistency=check_page_consistency)


def validate_audit_evidence(evidence: object, *, check_page_consistency: bool = False) -> Dict[str, object]:
    """Validate the fixed value-free envelope without asserting provenance."""

    if not isinstance(check_page_consistency, bool):
        raise ValueError("audit evidence page consistency option must be boolean")
    try:
        checked = AuditEvidence.model_validate(evidence)
    except ValidationError:
        raise ValueError("audit evidence is invalid") from None
    page = checked.audit_page
    if check_page_consistency and not _consistent_page(checked):
        raise ValueError("audit evidence page consistency check failed")
    return {
        "schema_version": AUDIT_EVIDENCE_VERIFICATION_SCHEMA_VERSION,
        "valid": True,
        "event_count": len(page.events),
        "truncated": page.window.truncated,
        "head_digest": checked.integrity.head_digest,
    }


def _consistent_page(evidence: AuditEvidence) -> bool:
    """Check first-page arithmetic against the declared chain size."""
    page = evidence.audit_page
    window = page.window
    total, count = window.total, evidence.integrity.event_count
    if total > count or (not any(page.filters.model_dump().values()) and total != count):
        return False
    if len(page.events) != min(total, window.max_items) or window.truncated != (total > window.max_items):
        return False
    if window.truncated:
        # A sequence this large cannot fit inside the 128-character encoded cursor.
        sequence = page.events[0].sequence
        return sequence < 10**128 and window.next_cursor == _encode_audit_page_cursor(sequence)
    return not window.next_cursor
