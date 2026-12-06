"""Bounded, redacted local exports for independently retained audit evidence."""

from __future__ import annotations

import json
import sqlite3
from functools import total_ordering
from pathlib import Path
from typing import Dict

from .state_layout import VERSIONED_LAYOUTS, runtime_database
from ._sqlite_access import sqlite_connection
from .private_json import (
    ensure_private_directory_anchored,
    read_json_anchored,
    write_private_json_anchored,
)
from .dashboard import (
    AUDIT_EVENT_LIST_SCHEMA_VERSION,
    MAX_AUDIT_EVENT_LIST_ITEMS,
    _encode_audit_page_cursor,
    build_audit_event_page_from_control,
)
from .state_layout import LEGACY_STATE_LAYOUT_VERSION, inspect_state_layout
from .storage import (
    AUDIT_INTEGRITY_ALGORITHM,
    AUDIT_INTEGRITY_SCHEMA_VERSION,
    _audit_page_from_connection,
    _sqlite_read_snapshot,
    _verify_audit_integrity_connection,
)


AUDIT_EVIDENCE_SCHEMA_VERSION = "skill2workflow-audit-evidence-0.1.0"
AUDIT_EVIDENCE_VERIFICATION_SCHEMA_VERSION = "skill2workflow-audit-evidence-verification-0.1.0"
MAX_AUDIT_EVIDENCE_BYTES = 1024 * 1024

_EVIDENCE_FIELDS = {"schema_version", "integrity", "audit_page"}
_INTEGRITY_FIELDS = {"schema_version", "status", "algorithm", "event_count", "head_digest"}
_PAGE_FIELDS = {"schema_version", "filters", "events", "window"}
_FILTER_FIELDS = {"workflow_id", "workflow_version", "run_id", "event_type"}
_EVENT_FIELDS = {
    "sequence", "type", "run_id", "workflow_id", "workflow_version", "timestamp",
    "node_id", "connector_id", "connector_kind", "connector_status", "attempt",
    "max_attempts", "next_attempt", "backoff_ms", "approved", "has_error",
}
_WINDOW_FIELDS = {"max_items", "total", "returned", "truncated", "next_cursor"}


@total_ordering
class _LargeEvidenceInteger:
    """Compare large JSON integer tokens without expensive decimal conversion."""

    def __init__(self, token: str):
        self.negative = token.startswith("-")
        self.digits = token[1:] if self.negative else token

    def _compare(self, other):
        if isinstance(other, _LargeEvidenceInteger):
            negative, digits = other.negative, other.digits
        elif isinstance(other, int) and not isinstance(other, bool):
            negative = other < 0
            digits = str(-other if negative else other)
        else:
            return NotImplemented
        if self.negative != negative:
            return -1 if self.negative else 1
        magnitude = (len(self.digits) > len(digits)) - (len(self.digits) < len(digits))
        if not magnitude:
            magnitude = (self.digits > digits) - (self.digits < digits)
        return -magnitude if self.negative else magnitude

    def __eq__(self, other):
        result = self._compare(other)
        return NotImplemented if result is NotImplemented else result == 0

    def __lt__(self, other):
        result = self._compare(other)
        return NotImplemented if result is NotImplemented else result < 0


def _parse_evidence_integer(token: str):
    # Small values retain normal int behavior; large values remain decimal text.
    if len(token) <= 128:
        return int(token)
    return _LargeEvidenceInteger(token)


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
        "integrity": _safe_integrity(integrity),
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
    if not isinstance(evidence, dict) or set(evidence) != _EVIDENCE_FIELDS:
        raise ValueError("audit evidence is invalid")
    integrity = evidence.get("integrity")
    page = evidence.get("audit_page")
    if not _valid_integrity(integrity) or not _valid_page(page):
        raise ValueError("audit evidence is invalid")
    if check_page_consistency and not _consistent_page(integrity, page):
        raise ValueError("audit evidence page consistency check failed")
    return {
        "schema_version": AUDIT_EVIDENCE_VERIFICATION_SCHEMA_VERSION,
        "valid": True,
        "event_count": len(page["events"]),
        "truncated": page["window"]["truncated"],
        "head_digest": integrity["head_digest"],
    }


def _consistent_page(integrity: Dict[str, object], page: Dict[str, object]) -> bool:
    """Check first-page arithmetic, not authenticity or snapshot provenance."""

    window = page["window"]
    events = page["events"]
    total = window["total"]
    count = integrity["event_count"]
    max_items = window["max_items"]
    if total > count or (not any(page["filters"].values()) and total != count):
        return False
    if len(events) != min(total, max_items) or window["truncated"] != (total > max_items):
        return False
    if window["truncated"]:
        # A cursor containing this many digits cannot fit the 128-character limit.
        if events and isinstance(events[0]["sequence"], _LargeEvidenceInteger):
            return False
        return bool(events) and window["next_cursor"] == _encode_audit_page_cursor(events[0]["sequence"])
    return not window["next_cursor"]


def _safe_integrity(integrity: Dict[str, object]) -> Dict[str, object]:
    """Retain only verification facts that do not disclose audit event values."""

    return {
        "schema_version": str(integrity.get("schema_version", "")),
        "status": str(integrity.get("status", "")),
        "algorithm": str(integrity.get("algorithm", "")),
        "event_count": int(integrity.get("event_count", 0)),
        "head_digest": str(integrity.get("head_digest", "")),
    }


def _valid_integrity(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != _INTEGRITY_FIELDS:
        return False
    count = value.get("event_count")
    digest = value.get("head_digest")
    if (
        value.get("schema_version") != AUDIT_INTEGRITY_SCHEMA_VERSION
        or value.get("status") != "valid"
        or value.get("algorithm") != AUDIT_INTEGRITY_ALGORITHM
        or not _non_negative_integer(count)
        or not isinstance(digest, str)
    ):
        return False
    return (count == 0 and digest == "") or (count > 0 and _hex_digest(digest))


def _valid_page(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != _PAGE_FIELDS:
        return False
    if value.get("schema_version") != AUDIT_EVENT_LIST_SCHEMA_VERSION:
        return False
    filters, events, window = value.get("filters"), value.get("events"), value.get("window")
    if not isinstance(filters, dict) or set(filters) != _FILTER_FIELDS:
        return False
    if any(not isinstance(filters.get(field), str) for field in _FILTER_FIELDS):
        return False
    if (
        len(filters["workflow_id"]) > 128
        or len(filters["workflow_version"]) > 128
        or len(filters["run_id"]) > 128
        or len(filters["event_type"]) > 64
        or not isinstance(events, list)
        or len(events) > MAX_AUDIT_EVENT_LIST_ITEMS
        or not isinstance(window, dict)
        or set(window) != _WINDOW_FIELDS
    ):
        return False
    previous_sequence = 0
    for event in events:
        if not _valid_event(event, filters) or event["sequence"] <= previous_sequence:
            return False
        previous_sequence = event["sequence"]
    return _valid_window(window, len(events))


def _valid_event(event: object, filters: Dict[str, object]) -> bool:
    if not isinstance(event, dict) or set(event) != _EVENT_FIELDS:
        return False
    if (
        not _non_negative_integer(event.get("sequence"))
        or event["sequence"] < 1
        or not isinstance(event.get("type"), str)
        or not event["type"]
        or len(event["type"]) > 64
        or not all(isinstance(event.get(field), str) for field in (
            "run_id", "workflow_id", "workflow_version", "timestamp", "node_id",
            "connector_id", "connector_kind", "connector_status",
        ))
        or any(len(event[field]) > 128 for field in (
            "run_id", "workflow_id", "workflow_version", "node_id", "connector_id",
            "connector_kind", "connector_status",
        ))
        or len(event["timestamp"]) > 256
        or not all(_non_negative_integer(event.get(field)) for field in (
            "attempt", "max_attempts", "next_attempt", "backoff_ms",
        ))
        or not isinstance(event.get("approved"), bool)
        or not isinstance(event.get("has_error"), bool)
    ):
        return False
    filter_event_fields = {
        "workflow_id": "workflow_id",
        "workflow_version": "workflow_version",
        "run_id": "run_id",
        "event_type": "type",
    }
    return all(
        not filters[filter_field] or event[event_field] == filters[filter_field]
        for filter_field, event_field in filter_event_fields.items()
    )


def _valid_window(window: Dict[str, object], returned: int) -> bool:
    max_items, total, declared = window.get("max_items"), window.get("total"), window.get("returned")
    cursor = window.get("next_cursor")
    if (
        not _non_negative_integer(max_items)
        or max_items < 1
        or max_items > MAX_AUDIT_EVENT_LIST_ITEMS
        or not _non_negative_integer(total)
        or isinstance(declared, bool)
        or declared != returned
        or returned > total
        or returned > max_items
        or not isinstance(window.get("truncated"), bool)
        or not isinstance(cursor, str)
        or len(cursor) > 128
        or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for character in cursor)
    ):
        return False
    return window["truncated"] == bool(cursor)


def _non_negative_integer(value: object) -> bool:
    return ((isinstance(value, int) and not isinstance(value, bool) and value >= 0)
            or (isinstance(value, _LargeEvidenceInteger) and not value.negative))


def _hex_digest(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)
