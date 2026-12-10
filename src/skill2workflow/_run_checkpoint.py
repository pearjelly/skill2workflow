"""Normalized SQLite checkpoints and immutable workflow documents."""

import hashlib
import json
from typing import NamedTuple

from ._json_values import unique_json_object
from .persistence import schema

FORMAT = "s2w-checkpoint-1"
REFERENCE = "s2w-run-stream-2"
_ANCHOR_INTERVAL = 32
EVENT_BATCH_SIZE = 128
# Encoder options are invariant. encode() creates a fresh traversal for each
# document and can be reused across threads without sharing per-run data.
_workflow_json = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode
_checkpoint_json = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
_general_event_json = json.JSONEncoder(ensure_ascii=False, sort_keys=True).encode


def _event_record(event):
    """Build the indexed values and original JSON together while the event is in hand."""
    kind, node = event.get("type"), event.get("node_id")
    stamp = event.get("timestamp")
    if type(event) is dict and len(event) == 4:
        execution = event.get("execution")
        if type(kind) is str and type(node) is str and type(execution) is str and type(stamp) is str:
            quote = json.encoder.encode_basestring
            payload = (f'{{"execution": {quote(execution)}, "node_id": {quote(node)}, '
                       f'"timestamp": {quote(stamp)}, "type": {quote(kind)}}}')
            return kind, node, stamp, payload
    payload = _general_event_json(event)
    return (str(kind) if kind is not None else "event",
            str(node) if node is not None else "",
            str(stamp) if stamp is not None else "", payload)


def initialize_documents(db):
    schema.install(db, schema.CHECKPOINTS)
    for operation in ("delete", "update of digest"):
        name = operation.split()[0]
        db.execute(f"""create trigger if not exists release_workflow_on_{name} after {operation} on run_checkpoint_workflows
                      begin delete from run_workflow_documents where digest=old.digest and not exists
                      (select 1 from run_checkpoint_workflows where digest=old.digest); end""")


class Checkpoint(NamedTuple):
    fields_json: str
    digest: str
    document: str
    history: list[str]
    indexed_events: list[tuple[str, str, str, str]] | None
    fields: dict
    start: int
    event_bytes: int
    delta: str | None

    @property
    def kind(self):
        return "workflow" if self.document else "events"


class Revision(NamedTuple):
    number: int
    event_sequence: int
    event_bytes: int
    kind: str
    workflow_digest: str
    fields: dict
    fields_byte_bound: int


EMPTY = Revision(0, 0, 0, "", "", {}, 0)


def pack(state, max_bytes, validate_size, *, start=0, historical_bytes=0, base=EMPTY):
    """Detach lossless histories while keeping the original document size limit."""
    events = state.get("events")
    workflow = state.get("workflow")
    if not isinstance(events, list):
        return None
    added = events[start:] if start else events
    if not all(isinstance(event, dict) for event in added):
        return None
    try:
        document = _workflow_json(workflow) if isinstance(workflow, dict) else ""
        digest = hashlib.sha256(document.encode()).hexdigest() if document else ""
        checkpoint = dict(state)
        del checkpoint["events"]
        if document:
            del checkpoint["workflow"]
        delta = None
        if base.number % _ANCHOR_INTERVAL and len(events) >= base.event_sequence and (
                base.kind != "workflow" or document):
            delta = _bounded_delta(base.fields, checkpoint)
        payload = _checkpoint_json(checkpoint) if delta is None else ""
        # The changes include every inserted key and value plus their paths.
        # Allow for compact exponent spellings in historical JSON: a float
        # literal takes at least three characters and repr at most 24.
        fields_bound = len(payload) if delta is None else 8 * base.fields_byte_bound + len(delta)
        # Keep at most one SQL batch of index values alongside the JSON history.
        indexed = list(map(_event_record, added)) if len(added) <= EVENT_BATCH_SIZE else None
        history = [row[3] for row in indexed] if indexed is not None else list(map(_general_event_json, added))
        event_bytes = historical_bytes + sum(len(row.encode()) for row in history)
        # Even four-byte UTF-8 and the original spaced separators fit within
        # this conservative bound. Near the boundary use the exact old codec.
        overhead = 8 * (len(document) + len(events) + 64) + event_bytes
        if overhead + 8 * fields_bound > max_bytes:
            if delta is not None:
                payload = _checkpoint_json(checkpoint)
            if overhead + 8 * len(payload) > max_bytes:
                validate_size(state)
                if len(document.encode()) + len(payload.encode()) + event_bytes > max_bytes:
                    return None
        return Checkpoint(payload, digest, document, history, indexed, checkpoint, start, event_bytes, delta)
    except (TypeError, UnicodeError, OverflowError, RecursionError) as error:
        raise ValueError("SQLite run state is not JSON serializable") from error


def bind(db, state, prepared, *, expected_digest=""):
    run_id = state["run_id"]
    if prepared is None or not prepared.document:
        db.execute("delete from run_checkpoint_workflows where run_id=?", (run_id,))
        return
    digest, document = prepared.digest, prepared.document
    if expected_digest:
        if expected_digest != digest:
            raise ValueError("checkpoint workflow history is immutable")
        return
    db.execute("insert or ignore into run_workflow_documents values (?,?)", (digest, document))
    db.execute("""insert into run_checkpoint_workflows (run_id,digest,record_key)
                  values (?,?,(select record_key from workflow_versions where record_key=? and checksum=?))
                  on conflict(run_id) do update set digest=excluded.digest, record_key=excluded.record_key
                  where run_checkpoint_workflows.digest != excluded.digest
                     or run_checkpoint_workflows.record_key is not excluded.record_key""",
               (run_id, digest, f"{state.get('workflow_id')}@{state.get('workflow_version')}", digest))


def _diff(previous, current, path=(), *, bounded=False):
    for key in previous.keys() - current.keys():
        yield [*path, key], []
    for key, value in current.items():
        if bounded and (type(key) is not str or isinstance(value, dict) and type(value) is not dict):
            # Custom mapping equality may conceal a differently sized JSON key or value.
            raise TypeError("use the full checkpoint encoder")
        prior = previous.get(key)
        if (isinstance(value, dict) and value and isinstance(prior, dict) and prior
                and all(isinstance(k, str) for k in value)):
            yield from _diff(prior, value, (*path, key), bounded=bounded)
        elif key not in previous or type(value) is not type(prior) or value != prior or (
                isinstance(value, (list, float)) and _checkpoint_json(value) != _checkpoint_json(prior)):
            yield [*path, key], [value]


def _bounded_delta(previous, fields):
    try:
        return _checkpoint_json(list(_diff(previous, fields, bounded=True)))
    except (TypeError, ValueError, OverflowError, RecursionError):
        # Preserve validation and errors from the original complete document.
        return None


def replay_fields(db, run_id, max_bytes, *, through=2**63-1):
    """Fold at most one anchor and 31 subsequent changes, in revision order."""
    # Start at the most recent full anchor. Both databases can seek directly
    # using the (run_id,revision) key, and large changes are streamed one by one.
    rows = db.execute("""select revision,event_sequence,event_bytes,kind,workflow_digest,
        case when typeof(changes_json)='text' and length(cast(changes_json as blob))<=? then changes_json end
        from run_checkpoint_changes where run_id=? and revision<=? and revision>=(
            select max(revision)-((max(revision)-1) % ?) from run_checkpoint_changes where run_id=? and revision<=?)
        order by revision""", (max_bytes, run_id, through, _ANCHOR_INTERVAL, run_id, through))
    first, cursor, event_bytes, kind, workflow_digest, fields, accumulated = EMPTY
    for revision, sequence, event_bytes, kind, digest, raw in rows:
        if (raw is None or type(sequence) is not int or sequence < 0 or type(revision) is not int or revision < 1
                or type(event_bytes) is not int or not 0 <= event_bytes <= max_bytes
                or kind not in ("workflow", "events", "document")
                or (kind == "workflow") != bool(digest) or workflow_digest and digest != workflow_digest):
            raise ValueError("SQLite run checkpoint change is invalid")
        workflow_digest = digest
        if not first:
            fields = json.loads(raw, object_pairs_hook=unique_json_object)
            if (revision - 1) % _ANCHOR_INTERVAL or not isinstance(fields, dict) or fields.get("run_id") != run_id:
                raise ValueError("SQLite run checkpoint anchor is unavailable")
            first, cursor = revision, sequence
            accumulated = len(raw.encode())
            continue
        delta = json.loads(raw, object_pairs_hook=unique_json_object)
        if revision != first + 1 or sequence < cursor or not isinstance(delta, list):
            raise ValueError("SQLite run checkpoint revisions are inconsistent")
        for change in delta:
            if not isinstance(change, list) or len(change) != 2:
                raise ValueError("SQLite run checkpoint change is invalid")
            path, values = change
            if (not isinstance(path, list) or not path or not all(isinstance(k, str) for k in path)
                    or path[0] == "run_id" or not isinstance(values, list) or len(values) > 1):
                raise ValueError("SQLite run checkpoint change is invalid")
            target = fields
            for key in path[:-1]:
                target = target.get(key) if isinstance(target, dict) else None
            if not isinstance(target, dict) or not values and path[-1] not in target:
                raise ValueError("SQLite run checkpoint change path is invalid")
            if values:
                target[path[-1]] = values[0]
            else:
                del target[path[-1]]
        first, cursor = revision, sequence
        accumulated += len(raw.encode())
        if accumulated > max_bytes:
            accumulated = len(_checkpoint_json(fields).encode())
            if accumulated > max_bytes:
                raise ValueError("SQLite run checkpoint exceeds the byte limit")
    return Revision(first, cursor, event_bytes, kind, workflow_digest, fields, accumulated)


def reference(fields, revision):
    # Operational fencing queries use these two projections without decoding
    # private inputs, node results or the event stream.
    info = {"run_id": fields["run_id"]}
    execution = fields.get("execution")
    if isinstance(execution, dict) and execution.get("job_id"):
        info["execution"] = {"job_id": execution["job_id"]}
    if fields.get("error_code") == "workflow_timeout":
        info["error_code"] = "workflow_timeout"
    return _checkpoint_json([REFERENCE, revision, info])


def prepare_change(state, prepared, max_bytes, base):
    fields = prepared.fields if prepared else state
    kind = prepared.kind if prepared else "document"
    run_id = fields["run_id"]
    revision, cursor, _, previous_kind, _, previous, _ = base
    sequence = len(state["events"]) if isinstance(state.get("events"), list) else 0
    if previous_kind == "workflow" and kind != "workflow":
        raise ValueError("checkpoint workflow history is immutable")
    if sequence < cursor:
        raise ValueError("checkpoint event history moved backwards")
    delta = prepared.delta if prepared else None
    changes = list(_diff(previous, fields)) if revision and delta is None else None
    if revision and not changes and delta in (None, "[]") and sequence == cursor and kind == previous_kind:
        return reference(fields, revision), None
    if revision % _ANCHOR_INTERVAL == 0:
        payload = prepared.fields_json if prepared else _checkpoint_json(fields)
    else:
        payload = delta if delta is not None else _checkpoint_json(changes)
    if len(payload.encode()) > max_bytes:
        raise ValueError("SQLite run checkpoint change exceeds the byte limit")
    revision += 1
    record = (run_id, revision, sequence, prepared.event_bytes if prepared else 0, kind,
              prepared.digest if prepared else "", payload)
    return reference(fields, revision), record


def append_change(db, change):
    db.execute("""insert into run_checkpoint_changes
                  select ?,?,?,?,?,?,?,updated_at from runs where run_id=?""", (*change, change[0]))


def replay(db, run_id, max_bytes, *, revision=None, historical=False):
    through = revision if historical and revision is not None else 2**63-1
    current, sequence, _, kind, digest, fields, _ = replay_fields(db, run_id, max_bytes, through=through)
    if not current or revision is not None and current != revision:
        raise ValueError("SQLite run checkpoint reference is inconsistent")
    size = len(_checkpoint_json(fields).encode())
    if size > max_bytes:
        raise ValueError("SQLite run checkpoint exceeds the byte limit")
    if kind == "document":
        return fields
    return hydrate(db, [FORMAT, sequence, fields], max_bytes=max_bytes, bytes_used=size,
                   object_pairs_hook=unique_json_object, workflow_document=kind == "workflow",
                   historical=historical, expected_digest=digest)


def hydrate(db, envelope, *, max_bytes, bytes_used, object_pairs_hook, workflow_document=True,
            historical=False, expected_digest=""):
    _, event_count, state = envelope
    if (not isinstance(state, dict) or not isinstance(state.get("run_id"), str)
            or type(event_count) is not int or not 0 <= event_count <= max_bytes // 2
            or "events" in state or workflow_document and "workflow" in state):
        raise ValueError("SQLite run checkpoint is inconsistent")
    run_id = state["run_id"]
    remaining = max_bytes - bytes_used
    if workflow_document:
        row = db.execute("""select document, w.digest from run_checkpoint_workflows r
                        join run_workflow_documents w using(digest)
                        where r.run_id=? and typeof(document)='text' and length(cast(document as blob))<=?""",
                         (run_id, remaining)).fetchone()
        if row is None or expected_digest and row[1] != expected_digest or hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise ValueError("SQLite run checkpoint workflow is unavailable")
        remaining -= len(row[0].encode())
        state["workflow"] = json.loads(row[0], object_pairs_hook=object_pairs_hook)
        if not isinstance(state["workflow"], dict):
            raise ValueError("SQLite run checkpoint workflow is inconsistent")
    events = []
    for sequence, size, raw in db.execute(
            """select sequence,length(cast(payload_json as blob)),
                      case when typeof(payload_json)='text' and length(cast(payload_json as blob))<=? then payload_json end
               from run_events where run_id=? order by sequence limit ?""", (remaining, run_id, event_count if historical else event_count + 1)):
        if sequence != len(events) + 1 or sequence > event_count or raw is None or size > remaining:
            raise ValueError("SQLite run checkpoint event history is inconsistent")
        event = json.loads(raw, object_pairs_hook=object_pairs_hook)
        if not isinstance(event, dict):
            raise ValueError("SQLite run checkpoint event is inconsistent")
        remaining -= size
        events.append(event)
    if len(events) != event_count:
        raise ValueError("SQLite run checkpoint event history is incomplete")
    state["events"] = events
    return state
