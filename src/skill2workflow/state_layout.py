"""Explicit state-layout identity for the self-hosted SQLite runtime."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Dict, Literal, get_args
from pydantic import TypeAdapter, ValidationError

from ._atomic_publish import publish_new_file, staged_file
from ._json_values import unique_json_object
from .domain.api import RequestFields
from .security.safe_io import read_stable_regular_file


STATE_LAYOUT_MARKER = "state-layout.json"
STATE_LAYOUT_MARKER_SCHEMA = "skill2workflow-state-layout-marker-0.1.0"
SPLIT_STATE_LAYOUT_VERSION = "skill2workflow-sqlite-layout-0.1.0"
CURRENT_STATE_LAYOUT_VERSION = "skill2workflow-sqlite-layout-0.2.0"
VersionedLayout = Literal[SPLIT_STATE_LAYOUT_VERSION, CURRENT_STATE_LAYOUT_VERSION]
VERSIONED_LAYOUTS = frozenset(get_args(VersionedLayout))
UNIFIED_DATABASE = "state.sqlite3"
LEGACY_STATE_LAYOUT_VERSION = "skill2workflow-sqlite-layout-legacy-unversioned"
EMPTY_STATE_LAYOUT = "empty"
_DATABASES = ("control.sqlite3", "runs.sqlite3", "scheduler.sqlite3")
MAX_STATE_LAYOUT_MARKER_BYTES = 16 * 1024


class StateMarker(RequestFields):
    schema_version: Literal[STATE_LAYOUT_MARKER_SCHEMA]
    state_layout_version: VersionedLayout
    service_initialized: bool


MARKER = TypeAdapter(StateMarker)


def database_names(layout: str):
    return (UNIFIED_DATABASE,) if layout == CURRENT_STATE_LAYOUT_VERSION else _DATABASES


def component_database(root, layout, name):
    return root / (UNIFIED_DATABASE if layout == CURRENT_STATE_LAYOUT_VERSION else name)


def component_databases(root, layout):
    """Resolve logical domains together, in runtime lock order, against one marker."""
    return tuple(component_database(root, layout, name) for name in ("runs.sqlite3", "control.sqlite3", "scheduler.sqlite3"))


def runtime_database(root: Path, split_name: str, *, initialize=False) -> Path:
    """Resolve a physical file for a versioned runtime or a split rollback copy."""
    layout = ensure_current_state_layout(root) if initialize else inspect_state_layout(root)
    return component_database(root, layout, split_name)


def inspect_state_layout(state_dir: Path) -> str:
    """Return the supported current, legacy, or empty state-layout identity."""

    return _inspect_layout(Path(state_dir))[0]


def _inspect_layout(root):
    if root.is_symlink():
        raise ValueError("state directory must not be a symbolic link")
    # Initializers publish the marker before creating a database. Observe the
    # databases first so a concurrently initialized store cannot look legacy.
    has_database = any((root / name).exists() or (root / name).is_symlink() for name in (*_DATABASES, UNIFIED_DATABASE))
    marker_path = root / STATE_LAYOUT_MARKER
    if marker_path.is_symlink():
        raise ValueError("state layout marker must be a regular non-symlink file")
    if marker_path.exists():
        marker = _read_marker(marker_path)
        return marker["state_layout_version"], marker
    return (LEGACY_STATE_LAYOUT_VERSION if has_database else EMPTY_STATE_LAYOUT), None


def ensure_current_state_layout(state_dir: Path) -> str:
    """Initialize a fresh state marker or reject state needing an explicit upgrade."""

    root = Path(state_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    layout = inspect_state_layout(root)
    if layout == EMPTY_STATE_LAYOUT:
        legacy = (root / "runs", root / "workflows" / "index.json", root / "audit.log.jsonl")
        if any(path.is_symlink() or path.exists() for path in legacy):
            raise ValueError("import the legacy JSON workspace with state import-json into a new directory")
        return write_state_layout_marker(root)["state_layout_version"]
    if layout == LEGACY_STATE_LAYOUT_VERSION:
        raise ValueError(
            "legacy SQLite state requires an explicit state-upgrade into a new directory"
        )
    return layout


def ensure_service_state_layout(state_dir: Path) -> None:
    inspect_service_layout(state_dir)


def inspect_service_layout(state_dir: Path) -> str:
    """Reject incompatible or partial existing state before service initialization."""

    root = Path(state_dir)
    layout, marker = _inspect_layout(root)
    if layout == EMPTY_STATE_LAYOUT:
        return layout
    if layout == LEGACY_STATE_LAYOUT_VERSION:
        raise ValueError(
            "legacy SQLite state requires an explicit state-upgrade into a new directory"
        )
    _check_database_files(root, marker, required=marker["service_initialized"])
    return layout if marker["service_initialized"] else EMPTY_STATE_LAYOUT


def _check_database_files(root, marker, *, required):
    for name in database_names(marker["state_layout_version"]):
        path = root / name
        try:
            details = path.lstat()
        except OSError as error:
            if required:
                raise ValueError(
                    "service refuses incomplete current state; restore or upgrade a verified copy"
                ) from error
            continue
        if not stat.S_ISREG(details.st_mode):
            raise ValueError(
                "service refuses incomplete current state; SQLite databases must be regular files"
            )


def write_state_layout_marker(
    state_dir: Path,
    service_initialized: bool = False,
    *, layout: str = CURRENT_STATE_LAYOUT_VERSION,
) -> Dict[str, object]:
    """Create the current owner-only marker without exposing a partial file."""

    root = Path(state_dir)
    if root.is_symlink():
        raise ValueError("state directory must not be a symbolic link")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker_path = root / STATE_LAYOUT_MARKER
    if layout not in VERSIONED_LAYOUTS:
        raise ValueError("unsupported state layout")
    marker = {
        "schema_version": STATE_LAYOUT_MARKER_SCHEMA,
        "state_layout_version": layout,
        "service_initialized": bool(service_initialized),
    }
    try:
        _publish_marker(marker_path, marker, replace=False)
    except FileExistsError:
        existing = validate_current_state_marker(root)
        if existing["state_layout_version"] != layout:
            raise ValueError("state layout marker already exists with an incompatible value") from None
        return existing
    return marker


def _publish_marker(path, marker, *, replace):
    payload = (json.dumps(marker, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with staged_file(path, payload, mode=0o600) as temporary:
        if replace:
            os.replace(temporary, path)
        else:
            publish_new_file(temporary, path, prefer_rename=True)


def mark_service_state_initialized(state_dir: Path) -> Dict[str, object]:
    """Durably record that all service databases were initialized successfully."""

    root = Path(state_dir)
    marker_path = root / STATE_LAYOUT_MARKER
    marker = _read_marker(marker_path)
    _check_database_files(root, marker, required=True)
    if marker["service_initialized"]:
        return marker
    marker["service_initialized"] = True
    _publish_marker(marker_path, marker, replace=True)
    return marker


def validate_current_state_marker(state_dir: Path) -> Dict[str, object]:
    """Validate and return the current marker document."""

    layout, marker = _inspect_layout(Path(state_dir))
    if layout not in VERSIONED_LAYOUTS:
        raise ValueError("state layout marker is not current")
    return marker


def read_state_layout_marker_bytes(path: Path) -> bytes:
    try:
        return read_stable_regular_file(path, label="state layout marker", max_bytes=MAX_STATE_LAYOUT_MARKER_BYTES,
                                        oversized_message="state layout marker exceeds the size limit", preserve_os_errors=True)
    except OSError as error:
        raise ValueError("state layout marker changed or could not be opened safely") from error
    except ValueError as error:
        if "changed while being read" in str(error):
            raise ValueError("state layout marker changed or could not be opened safely") from error
        raise


def _read_marker(path: Path) -> Dict[str, object]:
    payload = read_state_layout_marker_bytes(path)
    try:
        marker = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("state layout marker is not valid owner-only UTF-8 JSON") from error
    try:
        return MARKER.validate_python(marker)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        messages = {("state_layout_version",): "unsupported state layout",
                    ("schema_version",): "unsupported state layout marker schema",
                    ("service_initialized",): "state layout marker service_initialized must be a boolean"}
        message = messages.get(issue["loc"]) if issue["type"] != "missing" else None
        raise ValueError(message or "state layout marker has an invalid shape") from None
