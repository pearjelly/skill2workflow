"""Bounded SQLite dictionary for recurring dashboard projections.

The authoritative rows remain in runs and run_summaries. Their triggers maintain
the ordered directory in the same transaction, including for external writers.
Uncommon and oversized shapes can always be projected from the source rows.
"""
import sqlite3

from .schema import RUN_SUMMARY_FIELDS

TABLES = frozenset({"run_snapshot_rows", "run_snapshot_shapes"})
FIELDS = (*RUN_SUMMARY_FIELDS[1:], "detail_projection_json", "snapshot_errors_json")
_COLUMNS = ", ".join(FIELDS)
_MAX_SHAPES = 64
_MAX_SHAPE_BYTES = 16 * 1024
_ERROR = "SQLite snapshot projection is inconsistent"


def _fields(alias):
    return ", ".join(f"{alias}.{field}" for field in FIELDS)


def _same(left, right):
    return f"({_fields(left)}) is ({_fields(right)})"


def _small(alias):
    return " + ".join(f"length(cast({alias}.{field} as blob))" for field in FIELDS) + f" <= {_MAX_SHAPE_BYTES}"


def _trigger(name, event, body, when=""):
    condition = f" when {when}" if when else ""
    return f"CREATE TRIGGER snapshot_shape_{name} {event}{condition} begin {body}; end"


_SOURCE = "runs r join run_summaries s using(run_id)"
_JOIN_SHAPE = f"left join run_snapshot_shapes h on {_same('s', 'h')}"
_DIRECTORY = f"select r.run_id,r.updated_at,h.shape_id from {_SOURCE} {_JOIN_SHAPE}"
_SOURCE_MATCH = f"""select 1 from {_SOURCE} {_JOIN_SHAPE} where r.run_id=new.run_id
    and r.updated_at=new.updated_at and h.shape_id is new.shape_id"""
_UNCHANGED_UNBOUND = f"""new.shape_id is null and old.shape_id is null and exists(
    select 1 from {_SOURCE} where r.run_id=new.run_id and r.updated_at=new.updated_at)"""
_REF = "select 1 from run_snapshot_rows where shape_id=old.shape_id"
_COLLECT = f"delete from run_snapshot_shapes where shape_id=old.shape_id and not exists({_REF})"
# The initial zero-event projection is replaced on the first transition. Keep its
# directory entry uncatalogued so this short-lived definition needs no disk copy.
_ADMIT = f"""insert into run_snapshot_shapes({_COLUMNS})
    select {_fields('new')} where (new.event_count>0 or new.node_result_count>0) and not exists(select 1 from run_snapshot_shapes h where {_same('h','new')})
    and (select count(*) from run_snapshot_shapes)<{_MAX_SHAPES} and {_small('new')}
    and exists(select 1 from runs where run_id=new.run_id)"""
_SHAPE = f"(select shape_id from run_snapshot_shapes h where {_same('h','new')})"
_EXISTING = "on conflict(run_id) do update set updated_at=excluded.updated_at,shape_id=excluded.shape_id"
_INSERT = f"""insert into run_snapshot_rows(run_id,updated_at,shape_id)
    select r.run_id,r.updated_at,{_SHAPE} from runs r where r.run_id=new.run_id {_EXISTING}"""
_REBIND = f"insert into run_snapshot_rows {_DIRECTORY} where r.run_id=new.run_id {_EXISTING}"
_UPDATE = f"update run_snapshot_rows set shape_id={_SHAPE} where run_id=new.run_id"
_REJECT = f"select raise(abort,'{_ERROR}')"
_TABLE_DDL = {
    "run_snapshot_shapes": f"""CREATE TABLE run_snapshot_shapes(
        shape_id integer primary key,
        workflow_id text not null, workflow_version text not null, status text not null,
        current_node text not null, event_count integer not null, node_result_count integer not null,
        detail_projection_json text not null, snapshot_errors_json text not null, unique({_COLUMNS}))""",
    "run_snapshot_rows": """CREATE TABLE run_snapshot_rows(
        run_id text primary key references runs(run_id) on delete cascade,
        updated_at text not null, shape_id integer references run_snapshot_shapes(shape_id))""",
}
_INDEX_DDL = {
    "snapshot_shape_order": "CREATE INDEX snapshot_shape_order on run_snapshot_rows(updated_at desc,run_id desc,shape_id)",
    "snapshot_shape_users": "CREATE INDEX snapshot_shape_users on run_snapshot_rows(shape_id) where shape_id is not null",
}
_TRIGGERS = (
    _trigger("summary_insert", "after insert on run_summaries", f"{_ADMIT}; {_INSERT}"),
    _trigger("summary_update", f"after update of {_COLUMNS} on run_summaries", f"{_ADMIT}; {_UPDATE}",
             "old.run_id=new.run_id"),
    _trigger("summary_key", "after update of run_id on run_summaries",
             f"delete from run_snapshot_rows where run_id=old.run_id; {_ADMIT}; {_INSERT}", "old.run_id<>new.run_id"),
    _trigger("summary_delete", "after delete on run_summaries", "delete from run_snapshot_rows where run_id=old.run_id"),
    _trigger("run_insert", "after insert on runs", _REBIND),
    _trigger("run_key", "after update of run_id on runs",
             "delete from run_snapshot_rows where run_id=old.run_id; " + _REBIND, "new.run_id<>old.run_id"),
    _trigger("run_delete", "after delete on runs", "delete from run_snapshot_rows where run_id=old.run_id"),
    _trigger("run_sort", "after update of updated_at on runs",
             "delete from run_snapshot_rows where run_id=new.run_id and not exists("
             "select 1 from run_summaries where run_id=new.run_id); " + _REBIND,
             "old.updated_at is not new.updated_at"),
    _trigger("unused", "after update of shape_id on run_snapshot_rows", _COLLECT, "old.shape_id is not new.shape_id"),
    _trigger("removed", "after delete on run_snapshot_rows", _COLLECT, "old.shape_id is not null"),
    _trigger("no_replace", "before insert on run_snapshot_shapes", _REJECT,
             "exists(select 1 from run_snapshot_shapes where shape_id=new.shape_id)"),
    _trigger("shared", "before insert on run_snapshot_shapes", "select raise(ignore)",
             f"exists(select 1 from run_snapshot_shapes h where {_same('h','new')})"),
    _trigger("immutable", "before update on run_snapshot_shapes", _REJECT),
    _trigger("referenced", "before delete on run_snapshot_shapes", _REJECT, f"exists({_REF})"),
    _trigger("check_insert", "before insert on run_snapshot_rows", _REJECT, f"not exists({_SOURCE_MATCH})"),
    _trigger("check_update", "before update on run_snapshot_rows", _REJECT,
             f"new.run_id<>old.run_id or (not ({_UNCHANGED_UNBOUND}) and not exists({_SOURCE_MATCH}))"),
    _trigger("check_delete", "before delete on run_snapshot_rows", _REJECT,
             f"exists(select 1 from {_SOURCE} where r.run_id=old.run_id)"),
)
_DDL = {**_TABLE_DDL, **_INDEX_DDL, **{sql.split()[2]: sql for sql in _TRIGGERS}}


def _objects(db):
    return dict(db.execute("""select name,sql from sqlite_schema where
        name in ('run_snapshot_rows','run_snapshot_shapes') or name glob 'snapshot_shape_*'"""))


def _available(db):
    objects = _objects(db)
    if objects and objects != _DDL:
        raise ValueError(_ERROR)
    return bool(objects)


def validate(db):
    """Verify optional offline evidence against its source without creating or repairing it."""
    if not _available(db):
        return False
    mismatch = db.execute(f"""select 1 from {_SOURCE}
        left join run_snapshot_rows w on w.run_id=r.run_id
        left join run_snapshot_shapes h on h.shape_id=w.shape_id
        where w.run_id is null or r.updated_at<>w.updated_at or
        (w.shape_id is not null and (h.shape_id is null or not {_same('s','h')})) limit 1""").fetchone()
    extra = db.execute(f"""select 1 from run_snapshot_rows w where
        not exists(select 1 from {_SOURCE} where r.run_id=w.run_id) limit 1""").fetchone()
    unused = db.execute("""select 1 from run_snapshot_shapes h where
        not exists(select 1 from run_snapshot_rows where shape_id=h.shape_id) limit 1""").fetchone()
    too_large = db.execute(f"""select 1 from run_snapshot_shapes h where not ({_small('h')})
        union all select 1 where (select count(*) from run_snapshot_shapes)>? limit 1""", (_MAX_SHAPES,)).fetchone()
    if mismatch or extra or unused or too_large:
        raise ValueError(_ERROR)
    return True


def discard(db):
    """Drop only the optional projections when upgrading a pre-overlay source table."""
    for name in reversed(tuple(_DDL)):
        kind = _DDL[name].split()[1]
        db.execute(f"drop {kind} if exists {name}")


def install(db):
    current = _objects(db)
    if current:
        if current != _DDL:
            raise ValueError(_ERROR)
        return
    for sql in (*_TABLE_DDL.values(), *_INDEX_DDL.values()):
        db.execute(sql)
    db.execute(f"""insert into run_snapshot_shapes({_COLUMNS})
        select distinct {_fields('s')} from {_SOURCE} where (s.event_count>0 or s.node_result_count>0) and {_small('s')} limit {_MAX_SHAPES}""")
    db.execute(f"insert into run_snapshot_rows {_DIRECTORY}")
    for sql in _TRIGGERS:
        db.execute(sql)


def _check_window(db, limit):
    actual = db.execute("""select r.run_id,r.updated_at,exists(
        select 1 from run_summaries s where s.run_id=r.run_id) from runs r
        order by r.updated_at desc,r.run_id desc limit ?""", (limit,)).fetchall()
    if any(not row[2] for row in actual):
        # The general reader can continue beyond these keys to fill a partially projected window.
        return None
    directory = db.execute(f"""select w.run_id,w.updated_at,w.shape_id,
        w.shape_id is null or (h.shape_id is not null and {_same('s','h')})
        from run_snapshot_rows w left join run_summaries s using(run_id)
        left join run_snapshot_shapes h on h.shape_id=w.shape_id
        order by w.updated_at desc,w.run_id desc limit ?""", (limit,)).fetchall()
    if len(actual) != len(directory) or any(
        entry[:2] != expected[:2] or not entry[3] for expected, entry in zip(actual, directory, strict=True)
    ):
        raise ValueError(_ERROR)
    # All keys at or above this pair now agree in this transaction. If we saw
    # fewer than the requested limit, we have verified both complete populations.
    lower = (actual[-1][1], actual[-1][0]) if len(actual) == limit else None
    return lower, [(row[0], row[2]) for row in directory]


def page(db, limit, schema_version):
    """Read only a verified recent range. SQL triggers rebind every run moved into it."""
    # A different reader may already be pinned to an older WAL snapshot.
    # Only this connection's subsequent fresh transactions can inherit its proof.
    proof = getattr(db, "_snapshot_directory_proof", None)
    rows = None
    if proof is not None and proof[0] == schema_version:
        lower = proof[1]
        restricted = "where (updated_at,run_id)>=(?,?)" if lower is not None else ""
        rows = db.execute(f"""select run_id,shape_id from run_snapshot_rows {restricted}
            order by updated_at desc,run_id desc limit ?""", (*lower, limit) if lower else (limit,)).fetchall()
        if lower is not None and len(rows) < limit:
            rows = None
    elif not _available(db):
        return None
    if rows is None:
        checked = _check_window(db, limit)
        if checked is None:
            return None
        lower, rows = checked
        db._snapshot_directory_proof = schema_version, lower
    shapes = {shape for _, shape in rows}
    if not rows or None in shapes or len(shapes) > min(8, max(1, len(rows) // 4)):
        return None
    placeholders = ",".join("?" for _ in shapes)
    definitions = db.execute(
        f"select shape_id,{_fields('s')} from run_snapshot_shapes s where shape_id in ({placeholders}) and {_small('s')}",
        tuple(shapes),
    ).fetchall()
    if len(definitions) != len(shapes):
        raise sqlite3.DatabaseError(_ERROR)
    return rows, definitions
