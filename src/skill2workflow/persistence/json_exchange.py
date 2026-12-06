"""Offline JSON interchange for unified workspaces and historical JSON directories."""

import hashlib
import json
import math
import os
import re
import stat
from contextlib import closing, contextmanager, ExitStack
from itertools import chain, islice
from pathlib import Path

from . import schema, snapshot_shapes
from .._directory_publish import publish_directory, staged_directory, write_staged_member
from ..models import is_local_run_id
from .._sqlite_access import sqlite_connection
from .._json_values import reject_constant, unique_json_object
from ..artifact_io import encode_workflow_artifact, read_workflow_artifact
from ..backup import _create_state_backup, _validate_runtime_state
from ..domain.backup import MAX_CONNECTOR_INVENTORY_BYTES, workflow_artifact_path
from ..control_plane import LocalControlPlane, _safe_artifact_reference
from ..schedules import MAX_SCHEDULE_FILE_BYTES, RecurringScheduleStore, normalize_schedule_definition
from ..security.safe_io import file_identity, open_directory_fd, read_stable_regular_file, stable_descriptor
from ..state_layout import CURRENT_STATE_LAYOUT_VERSION, UNIFIED_DATABASE
from ..storage import (MAX_JSON_CONTROL_INDEX_BYTES, MAX_JSON_RUN_STATE_BYTES, MAX_AUDIT_EVENT_BYTES,
                       _append_audit_connection, _decode_audit_event, _retention_links, upgrade_run_checkpoints, validate_run_checkpoints)

FORMAT = "skill2workflow-json-exchange-1"
MAX_LINE = 32 * 1024 * 1024
_AUDIT_BATCH = 128
_DIRECTORY_FDS = (os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.listdir in os.supports_fd
                  and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW"))
FILE = "state.jsonl"


@contextmanager
def _output(source, destination):
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or not source.is_dir():
        raise ValueError("state exchange requires an existing source directory")
    if destination.exists() or destination.is_symlink() or destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("state exchange requires a new output outside the source directory")
    with staged_directory(destination, "exchange-") as tmp:
        stage = tmp / "workspace"
        stage.mkdir(mode=0o700)
        yield source, stage
        publish_directory(stage, destination, "state exchange output")


def _tables(db):
    tables = {}
    for name in sorted(set(schema.table_names(db)) - snapshot_shapes.TABLES):
        if not re.fullmatch(r"[a-z_]+", name):
            raise ValueError("unsupported table in state exchange")
        tables[name] = list(schema.column_names(db, name))
    return tables


def export_json(source, destination):
    with _output(source, destination) as (root, stage):
        # Seal all domains while the source is stopped; export the verified copy.
        sealed = stage.parent/"snapshot"
        _create_state_backup(root, sealed, include_workspace_files=True, follow_schedule_links=False)
        if not (sealed/UNIFIED_DATABASE).is_file():
            raise ValueError("upgrade the split workspace before JSON export")
        digest = hashlib.sha256()
        with sqlite_connection(sealed / UNIFIED_DATABASE, mode="ro") as db, (stage/FILE).open("xb") as sink:
            def write(record):
                raw = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()+b"\n"
                if len(raw) > MAX_LINE:
                    raise ValueError("state exchange record exceeds its byte limit")
                sink.write(raw)
                digest.update(raw)
            tables = _tables(db)
            write([FORMAT, tables])
            for table in tables:
                for row in db.execute(f'select * from "{table}"'):
                    write(["row", table, row])
            for (relative,) in db.execute("select artifact from workflow_versions group by artifact order by min(record_key)"):
                if not _safe_artifact_reference(relative):
                    raise ValueError("invalid workflow artifact reference")
                write(["artifact", relative, read_workflow_artifact(sealed/relative)])
            for kind, key, raw in _file_records(sealed):
                write([kind, key, json.loads(raw, object_pairs_hook=unique_json_object)])
            sink.write(json.dumps(["end", digest.hexdigest()]).encode()+b"\n")
        (stage/FILE).chmod(0o600)
    return {"status": "exported", "format": FORMAT}


def _read_row(handle):
    raw = handle.readline(MAX_LINE + 1)
    if not raw or not raw.endswith(b"\n") or len(raw) > MAX_LINE:
        raise ValueError("invalid or incomplete state exchange record")
    try:
        return raw, json.loads(raw.decode(), object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        raise ValueError("invalid state exchange JSON record") from None


def _restore_stream(root, stage, control):
    with stable_descriptor(root/FILE, "state exchange", owner_only=False) as (fd, _), \
            os.fdopen(fd, "rb", closefd=False) as handle, sqlite_connection(control.store.db_path, mode="rw") as db:
        schema.install(db, schema.JOBS + schema.NOTIFICATIONS)
        _retention_links.initialize(db)
        db.commit()
        raw, header = _read_row(handle)
        trusted = _tables(db)
        if (not isinstance(header, list) or len(header) != 2 or header[0] != FORMAT or not isinstance(header[1], dict)
                or not {"runs", "run_events", "workflow_versions", "audit_events"} <= header[1].keys() <= trusted.keys()):
            raise ValueError("unrecognized state exchange schema")
        inserts = {}
        for table, fields in header[1].items():
            projection = schema.column_projection(trusted[table], fields)
            inserts[table] = f'insert into "{table}" ({projection}) values({",".join("?" for _ in fields)})'
        db.execute("pragma foreign_keys=on")
        db.execute("begin immediate")
        db.execute("pragma defer_foreign_keys=on")
        # Rebuild derived shape IDs from the trusted rows after import.
        snapshot_shapes.discard(db)
        # Only use trigger DDL from our freshly initialized, trusted schema.
        triggers = db.execute("select name,sql from sqlite_schema where type='trigger'").fetchall()
        for name, _ in triggers:
            db.execute(f'drop trigger "{name}"')
        for table in header[1]:
            db.execute(f'delete from "{table}"')
        digest = hashlib.sha256(raw)
        sequences = {}
        while True:
            raw, row = _read_row(handle)
            if not isinstance(row, list) or len(row) != 3:
                if row == ["end", digest.hexdigest()] and not handle.read(1):
                    break
                raise ValueError("invalid state exchange contents or checksum")
            digest.update(raw)
            kind, key, value = row
            if kind == "row" and isinstance(key, str) and key in header[1] and isinstance(value, list) and len(value) == len(trusted[key]):
                if key == "sqlite_sequence":
                    values = dict(zip(header[1][key], value, strict=True))
                    table, sequence = values["name"], values["seq"]
                    if not isinstance(table, str) or table not in trusted or type(sequence) is not int or sequence < 0 or table in sequences:
                        raise ValueError("invalid SQLite sequence in state exchange")
                    sequences[table] = sequence
                    continue
                db.execute(inserts[key], value)
            elif kind == "artifact" and _safe_artifact_reference(key):
                relative = workflow_artifact_path(key)
                write_staged_member(stage, relative, encode_workflow_artifact(value))
            elif kind in ("schedule", "connectors"):
                relative, _, raw = _workspace_member(kind, key, value)
                write_staged_member(stage, relative, raw)
            else:
                raise ValueError("invalid state exchange record")
        if "sqlite_sequence" in header[1]:
            for table, generated in db.execute("select name,seq from sqlite_sequence"):
                if sequences.get(table, -1) < generated:
                    raise ValueError("state exchange contains an obsolete SQLite sequence")
            db.execute("delete from sqlite_sequence")
            db.executemany("insert into sqlite_sequence values(?,?)", sequences.items())
        for _, sql in triggers:
            db.execute(sql)
        upgrade_run_checkpoints(db)
        snapshot_shapes.install(db)
        if db.execute("pragma foreign_key_check").fetchone():
            raise ValueError("inconsistent state exchange references")


def _legacy_document(path, label, maximum, *, reject_duplicates=False):
    raw = read_stable_regular_file(path, label=label, max_bytes=maximum, oversized_message=f"{label} exceeds {maximum} bytes",
                                   owner_only=False, preserve_os_errors=True)
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json_object if reject_duplicates else None)


def read_legacy_run(path, *, reject_duplicates=False):
    return _legacy_document(path, "JSON run state", MAX_JSON_RUN_STATE_BYTES, reject_duplicates=reject_duplicates)


def read_legacy_index(path, *, reject_duplicates=False):
    return _legacy_document(path, "workflow index", MAX_JSON_CONTROL_INDEX_BYTES, reject_duplicates=reject_duplicates)


def legacy_audit_events(handle):
    """Bound the line before allocation and enforce the UTF-8 payload budget when decoding."""
    for line in iter(lambda: handle.readline(MAX_AUDIT_EVENT_BYTES + 2), ""):
        payload = line.removesuffix("\r\n") if line.endswith("\r\n") else line.removesuffix("\n")
        if len(payload) > MAX_AUDIT_EVENT_BYTES:
            raise ValueError(f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes")
        if payload.strip():
            yield _decode_audit_event(line)


def _file_records(root, *, follow_schedule_links=False):
    with ExitStack() as stack:
        directory = schedule_fd = None
        if _DIRECTORY_FDS:
            directory = open_directory_fd(root)
            stack.callback(os.close, directory)
        schedules = root / "schedules"
        try:
            before = schedules.lstat()
        except FileNotFoundError:
            before = None
        if before is not None:
            if not stat.S_ISDIR(before.st_mode):
                raise ValueError("unsafe schedule directory")
            if directory is not None:
                schedule_fd = open_directory_fd("schedules", dir_fd=directory)
                stack.callback(os.close, schedule_fd)
                if file_identity(os.fstat(schedule_fd)) != file_identity(before):
                    raise ValueError("schedule directory changed during snapshot")
            for name in sorted(os.listdir(schedules if schedule_fd is None else schedule_fd)):
                if name.endswith(".json"):
                    path = schedules / name if schedule_fd is None else name
                    raw = read_stable_regular_file(path, dir_fd=schedule_fd, label="schedule file",
                                                   max_bytes=MAX_SCHEDULE_FILE_BYTES,
                                                   oversized_message="schedule exceeds size limit", owner_only=False,
                                                   follow_links=follow_schedule_links)
                    yield "schedule", name[:-5], raw
            if file_identity(schedules.lstat()) != file_identity(before):
                raise ValueError("schedule directory changed during snapshot")
        path = root / "connectors.json" if directory is None else "connectors.json"
        try:
            os.stat(path, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        raw = read_stable_regular_file(path, dir_fd=directory, label="connector inventory", max_bytes=MAX_CONNECTOR_INVENTORY_BYTES,
                                       oversized_message="connector inventory exceeds size limit", owner_only=False)
        yield "connectors", "connectors.json", raw


def _finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _decode_workspace_file(kind, raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json_object,
                          parse_float=_finite_float, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise ValueError(f"invalid {kind} document") from None


def validate_workspace_file(kind, key, raw):
    _workspace_value(kind, key, _decode_workspace_file(kind, raw))


def workspace_members(root, *, preserve_bytes=False, follow_schedule_links=True):
    """Yield each validated local member in its byte-preserving or JSON interchange form."""
    for kind, key, raw in _file_records(root, follow_schedule_links=preserve_bytes and follow_schedule_links):
        document = (_decode_workspace_file(kind, raw) if preserve_bytes else
                    json.loads(raw, object_pairs_hook=unique_json_object))
        yield _workspace_member(kind, key, document, raw if preserve_bytes else None)


def copy_workspace_files(root, stage, *, preserve_bytes=False, follow_schedule_links=True):
    for relative, _, raw in workspace_members(root, preserve_bytes=preserve_bytes, follow_schedule_links=follow_schedule_links):
        write_staged_member(stage, relative, raw)


def _workspace_value(kind, key, document):
    if kind == "schedule":
        document = normalize_schedule_definition(document, persisted=True)
        if document["schedule"]["id"] != key:
            raise ValueError("schedule document identity mismatch")
    elif kind != "connectors" or key != "connectors.json" or not isinstance(document, list):
        raise ValueError("invalid connector inventory")
    return document


def _workspace_member(kind, key, document, raw=None):
    value = _workspace_value(kind, key, document)
    relative = f"schedules/{key}.json" if kind == "schedule" else key
    return relative, kind, raw if raw is not None else json.dumps(value, ensure_ascii=False, allow_nan=False).encode()


def _restore_legacy(root, stage, control):
    workflows, runs = root/"workflows", root/"runs"
    audit = root/"audit.log.jsonl"
    if any(p.is_symlink() for p in (workflows, runs, audit)):
        raise ValueError("legacy exchange must contain regular files and directories")
    if not (runs.is_dir() or (workflows/"index.json").is_file() or audit.is_file() or (root/"schedules").is_dir() or (root/"connectors.json").is_file()):
        raise ValueError("legacy workspace has no workflow, run or audit documents")
    if (workflows/"index.json").is_file():
        index = read_legacy_index(workflows/"index.json", reject_duplicates=True)
        if not isinstance(index, dict):
            raise ValueError("invalid legacy workflow index")
        for key, record in index.items():
            if (not isinstance(record, dict) or not isinstance(record.get("workflow_id"), str)
                    or not isinstance(record.get("version"), str)
                    or key != record["workflow_id"] + "@" + record["version"]):
                raise ValueError("invalid legacy workflow version identity")
            relative = _safe_artifact_reference(record.get("artifact"))
            relative = workflow_artifact_path(relative)
            if (root/relative).parent.is_symlink():
                raise ValueError("invalid legacy workflow reference")
            path = stage/relative
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(encode_workflow_artifact(read_workflow_artifact(root/relative)))
            path.chmod(0o600)
        control.store.save_index(index)
    for path in sorted(runs.glob("*.json")):
        state = read_legacy_run(path, reject_duplicates=True)
        if not isinstance(state, dict) or state.get("run_id") != path.stem or not is_local_run_id(path.stem):
            raise ValueError("legacy run identity mismatch")
        control.executor.store.save(state)
        if (runs/(path.stem+".cancel")).exists():
            if state.get("status") not in ("completed","failed","cancelled","interrupted"):
                control.executor.store.request_cancellation(path.stem)
    copy_workspace_files(root, stage)
    if audit.is_file():
        with stable_descriptor(audit, "legacy audit", owner_only=False) as (fd, _), os.fdopen(fd, encoding="utf-8", closefd=False) as handle:
            events = legacy_audit_events(handle)
            for first in events:
                # Keep the WAL transaction bounded and validate each record before reading the next.
                with control.store._writer() as db:
                    previous = None
                    for event in chain((first,), islice(events, _AUDIT_BATCH - 1)):
                        _, previous = _append_audit_connection(db, event, previous)


def import_json(source, destination):
    with _output(source, destination) as (root, stage):
        with closing(LocalControlPlane(stage, storage="sqlite")) as control:
            RecurringScheduleStore(stage)
            if (root/FILE).exists() or (root/FILE).is_symlink():
                _restore_stream(root, stage, control)
            else:
                _restore_legacy(root, stage, control)
            if control.verify_audit_integrity()["status"] != "valid" or control.inspect_workflow_artifacts()["status"] != "clean":
                raise ValueError("imported workflow or audit evidence is inconsistent")
            _validate_runtime_state(stage, expected_layout=CURRENT_STATE_LAYOUT_VERSION)
            with control.executor.store._snapshot() as db:
                validate_run_checkpoints(db)
    return {"status": "imported", "format": FORMAT}
