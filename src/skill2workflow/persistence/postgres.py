"""PostgreSQL implementation of workflow, checkpoint, idempotency and audit storage."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import hashlib
import hmac
import re
import struct
from uuid import uuid4

from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES, inspect_workflow_document, require_matching_publication
from ..storage import SqliteControlStore, SqliteRunStore
from .pg_schema import SCHEMA
from .schema import _POSTGRES


@lru_cache(maxsize=256)
def _sql(query):
    """Bind the shared store's fixed queries using PostgreSQL types and parameters."""
    sql = query.strip()
    if match := re.fullmatch(r"""pragma table_info\(["']?(\w+)["']?\)""", sql, re.I):
        return ("select ordinal_position-1,column_name from information_schema.columns "
                f"where table_schema=current_schema() and table_name='{match[1]}' order by ordinal_position")
    sql = re.sub(r"length\(cast\(([\w.]+) as blob\)\)", r"octet_length(\1)", sql, flags=re.I)
    sql = re.sub(r"typeof\(([\w.]+)\)\s*=\s*'text'", r"\1 is not null", sql, flags=re.I)
    sql = re.sub(r"\bindexed by \w+", "", sql, flags=re.I)
    sql = re.sub(r"cross join (\w+ \w+) on ", r"join \1 on ", sql, flags=re.I)
    sql = sql.replace("datetime('now')", "to_char(clock_timestamp() at time zone 'UTC','YYYY-MM-DD HH24:MI:SS')")
    sql = sql.replace(" is not excluded.", " is distinct from excluded.")
    sql = sql.replace("main.sqlite_schema", "sqlite_schema")
    sql = sql.replace("sqlite_schema", "workspace_relations").replace("sqlite_master", "workspace_relations")
    sql = sql.replace("main.runs", "runs").replace("main.trigger_run_bindings", "trigger_run_bindings")
    sql = sql.replace("json_extract(record_json, '$.review.outcome')", "(record_json::jsonb #>> '{review,outcome}')")
    sql = sql.replace("instr(", "strpos(")
    # SQLite treats a nonzero position as true. PostgreSQL requires a boolean.
    sql = re.sub(r"""(strpos\(payload_json,'[^']+'\))(?=\s*(?:or|\)))""", r"\1>0", sql, flags=re.I)
    if sql.lower().startswith("insert or ignore "):
        sql = sql.replace("insert or ignore", "insert", 1) + " on conflict do nothing"
    return sql.replace("%", "%%").replace("?", "%s")


class _Transaction:
    checkpoint_documents = True
    audit_returning = " returning sequence"
    ddl_types = _POSTGRES
    # PostgreSQL's native JSON grouping replaces the SQLite completion classifier.
    completion_audit_type = """case
        when payload_json::jsonb->>'type' = 'node_completed'
             and coalesce(payload_json::jsonb->>'execution','') not in ('descriptive','enforced')
        then 'legacy_node_completed' else coalesce(payload_json::jsonb->>'type','event') end"""
    scheduler_recovery_filter = """and coalesce(r.state_json::jsonb #>> '{2,execution,job_id}', '')=''"""

    def __init__(self, db, namespace):
        self.db = db
        self.namespace = namespace
        self.in_transaction = False
        self.total_changes = 0

    def execute(self, query, parameters=()):
        normalized = query.strip().lower()
        if normalized in ("begin", "begin immediate"):
            if normalized == "begin immediate":
                # Serializing writer admission protects the ordered audit head
                # and the existing multi-row compare-and-update invariants.
                self.db.execute("select pg_advisory_xact_lock(hashtext(%s))", (self.namespace,))
            elif not self.in_transaction:
                self.db.execute("set transaction isolation level repeatable read")
            self.in_transaction = True
            return self.db.cursor()
        self.in_transaction = True
        if normalized.endswith("limit ?") and parameters and parameters[-1] == -1:
            parameters = (*parameters[:-1], None)
        cursor = self.db.execute(_sql(query), parameters)
        if normalized.startswith(("insert ", "update ", "delete ")):
            self.total_changes += max(0, cursor.rowcount)
        return cursor

    @contextmanager
    def read_rows(self, query, parameters):
        # Verification can have two ordered streams open in the same snapshot.
        with self.db.cursor(name="s2w_" + uuid4().hex) as cursor:
            cursor.itersize = 64
            cursor.execute(_sql(query), parameters)
            self.in_transaction = True
            yield cursor

    def executemany(self, query, parameters):
        with self.db.cursor() as cursor:
            cursor.executemany(_sql(query), parameters)
            self.total_changes += max(0, cursor.rowcount)

    def rollback(self):
        # The snapshot helper closes only transactions that it started.
        self.db.rollback()
        self.in_transaction = False


STATE_LAYOUT_VERSION = "skill2workflow-postgres-layout-0.2.0"


def _namespace(workspace):
    return "s2w_" + hashlib.sha256(workspace.encode()).hexdigest()[:40]


def _dsn(config):
    from ..security.safe_io import read_secret_file
    return read_secret_file(config.postgres_dsn_file, label="PostgreSQL DSN", max_bytes=65536,
                            oversized_message="PostgreSQL DSN exceeds size limit").decode().strip()


def _audit_target_proof(db, namespace, challenge):
    db.execute("set transaction isolation level repeatable read, read only")
    # _namespace() supplies the only identifier. PostgreSQL searches pg_catalog first
    # implicitly. Put temporary relations behind the tables audited by the service.
    db.execute(f"set local search_path to {namespace}, pg_temp")
    row = db.execute("select oid from pg_catalog.pg_namespace where nspname=%s", (namespace,)).fetchone()
    if row is None:
        raise ValueError("PostgreSQL workspace unavailable")
    return hashlib.sha256(f"run-audit:{challenge}:{namespace}:{row[0]}".encode()).hexdigest()


@contextmanager
def configured_audit_target(config, challenge):
    """Keep a challenge-specific lock visible only in the configured live PostgreSQL database."""
    import psycopg
    try:
        with psycopg.connect(_dsn(config), connect_timeout=3) as db:
            proof = _audit_target_proof(db, _namespace(config.postgres_workspace), challenge)
            key = int.from_bytes(bytes.fromhex(proof)[:8], "big", signed=True)
            if not db.execute("select pg_try_advisory_xact_lock(%s::bigint)", (key,)).fetchone()[0]:
                raise ValueError("configured PostgreSQL workspace proof unavailable")
            yield proof
    except psycopg.Error:
        raise ValueError("configured PostgreSQL workspace unavailable") from None


def inspect_workspace(config):
    """Check the configured catalog and role without writing state."""
    try:
        import psycopg
    except ImportError:
        raise ValueError("PostgreSQL storage requires skill2workflow[postgres]") from None
    name = _namespace(config.postgres_workspace)
    try:
        with psycopg.connect(_dsn(config), connect_timeout=3) as db:
            db.execute("set transaction read only")
            namespace, may_create = db.execute(
                "select to_regnamespace(%s),has_database_privilege(current_database(),'CREATE')", (name,)).fetchone()
            if not namespace:
                if not may_create:
                    raise ValueError("PostgreSQL workflow schema cannot be created")
                from ..state_layout import EMPTY_STATE_LAYOUT
                return EMPTY_STATE_LAYOUT
            if not db.execute("select has_schema_privilege(%s,'USAGE') and has_schema_privilege(%s,'CREATE')", (name, name)).fetchone()[0]:
                raise ValueError("PostgreSQL workflow schema unavailable")
            version = db.execute(f"select layout_version from {name}.workspace_metadata where singleton").fetchone()
            if version != (STATE_LAYOUT_VERSION,):
                raise ValueError("unsupported PostgreSQL workspace layout")
            return version[0]
    except psycopg.Error:
        raise ValueError("PostgreSQL workflow storage is unavailable") from None


class PostgresBackend:
    name = "postgres"
    layout_version = STATE_LAYOUT_VERSION

    @classmethod
    def from_config(cls, config):
        return cls(_dsn(config), workspace=config.postgres_workspace)

    def __init__(self, dsn, *, workspace):
        try:
            from psycopg_pool import ConnectionPool
        except ImportError:
            raise ValueError("PostgreSQL storage requires skill2workflow[postgres]") from None
        self._active = ContextVar("postgres_workspace_transaction", default=None)
        self.namespace = _namespace(workspace)
        self.pool = ConnectionPool(dsn, min_size=1, max_size=16, timeout=5, open=False,
                                   kwargs={"options": "-c timezone=UTC -c search_path=" + self.namespace})
        try:
            self.pool.open(wait=True, timeout=5)
            with self.pool.connection() as db:
                db.execute("select pg_advisory_xact_lock(hashtext(%s))", (self.namespace,))
                # A provisioned schema only needs schema-level privileges. PostgreSQL checks
                # database CREATE even for CREATE SCHEMA IF NOT EXISTS on an existing name.
                if db.execute("select to_regnamespace(%s)", (self.namespace,)).fetchone()[0] is None:
                    db.execute("create schema if not exists " + self.namespace)
                db.execute("""create table if not exists workspace_metadata (
                           singleton boolean primary key check(singleton),layout_version text not null)""")
                db.execute("insert into workspace_metadata values(true,%s) on conflict do nothing", (STATE_LAYOUT_VERSION,))
                if db.execute("select layout_version from workspace_metadata where singleton").fetchone() != (STATE_LAYOUT_VERSION,):
                    raise ValueError("unsupported PostgreSQL workspace layout")
                db.execute("set local time zone 'UTC'")
                had_journal, = db.execute("select to_regclass('run_checkpoint_changes') is not null").fetchone()
                db.execute(SCHEMA)
                db.execute("""create or replace view workspace_relations as select relname as name,
                           case when relkind='i' then 'index' else 'table' end as type, oid::bigint as rowid from pg_class
                           where relnamespace=current_schema()::regnamespace and relkind in ('r','i')""")
                from ..storage import repair_run_projections, upgrade_run_checkpoints
                session = _Transaction(db, self.namespace)
                if not had_journal:
                    upgrade_run_checkpoints(session)
                repair_run_projections(session)
        except Exception:
            self.pool.close()
            raise ValueError("PostgreSQL workflow storage could not be initialized") from None

    def close(self):
        self.pool.close()

    @contextmanager
    def connection(self):
        active = self._active.get()
        if active is not None:
            yield active
            return
        from psycopg import Error
        from psycopg_pool import PoolTimeout
        try:
            with self.pool.connection() as db:
                transaction = _Transaction(db, self.namespace)
                token = self._active.set(transaction)
                try:
                    yield transaction
                finally:
                    self._active.reset(token)
        except (Error, PoolTimeout) as exc:
            raise OSError("PostgreSQL workflow storage is unavailable") from exc

    @property
    def has_transaction_context(self):
        return self._active.get() is not None

    def workspace_run_audit(self, challenge, expected, *, permitted):
        from ..run_audit_scan import live_audit_coverage

        from psycopg import Error
        from psycopg_pool import PoolTimeout
        matched = False
        try:
            with self.pool.connection() as db:
                if not hmac.compare_digest(_audit_target_proof(db, self.namespace, challenge), expected):
                    return None
                # pg_locks exposes a bigint advisory key as unsigned high/low halves, objsubid 1.
                halves = struct.unpack(">II", bytes.fromhex(expected)[:8])
                held = db.execute("""select 1 from pg_catalog.pg_locks where locktype='advisory' and granted
                    and database=(select oid from pg_catalog.pg_database where datname=current_database())
                    and mode='ExclusiveLock' and objsubid=1 and classid=%s::oid and objid=%s::oid""", halves)
                if held.fetchone() is None:
                    return None
                matched = True
                if permitted:
                    tx = _Transaction(db, self.namespace)
                    return live_audit_coverage(tx, tx)
            status = "not_checked"
        except (ValueError, OSError, Error, PoolTimeout):
            if not matched:
                raise ValueError("PostgreSQL workspace proof unavailable") from None
            status = "unavailable"
        return {"status": status, "checked_runs": None, "attention_runs": None}

    def job_queue(self):
        from ..engine.postgres import PostgresJobQueue
        return PostgresJobQueue(self)

    def run_store(self, workspace):
        return PostgresRunStore(self, workspace)

    def control_store(self, workspace):
        return PostgresControlStore(self, workspace)


class PostgresRunStore(SqliteRunStore):
    def __init__(self, backend, workspace):
        self.db_path = self._runtime = backend
        self.state_dir = workspace
        self.read_only = False

    def _read_connection(self):
        return self._runtime.connection()

    def enable_atomic_timeout_audits(self):
        """The native schema installs the timeout queue and acknowledgement triggers."""


class PostgresControlStore(SqliteControlStore):
    def __init__(self, backend, workspace):
        self.db_path = self._runtime = backend
        self.state_dir = workspace
        self.read_only = False
        self._checkpoint_transaction = ContextVar("pg_checkpoint_connection", default=None)

    def publish_document(self, record, payload, *, topology, audit_event):
        key = record["workflow_id"] + "@" + record["version"]
        with self._connection() as db, self.join_checkpoint(db):
            saved = super().publish_workflow_record(record, topology=topology, audit_event=audit_event)
            inserted = db.execute("""insert into workflow_artifacts(record_key,document) values(?,?)
                                  on conflict(record_key) do nothing""", (key, payload.decode("utf-8")))
            if not inserted.rowcount:
                # The writer holds the workspace transaction lock. Check even older
                # JSON layouts without requiring UPDATE privileges on immutable bodies.
                _, issue = self.inspect_document(record)
                require_matching_publication(issue, key)
            return saved

    def inspect_document(self, record):
        key = record["workflow_id"] + "@" + record["version"]
        with self._connection() as db:
            row = db.execute("""select case when octet_length(document)<=? then document end
                                from workflow_artifacts where record_key=?""", (MAX_WORKFLOW_ARTIFACT_BYTES, key)).fetchone()
        if row is None:
            return None, "missing"
        if row[0] is None:
            return None, "oversized"
        return inspect_workflow_document(row[0], record.get("checksum", ""))

    def _existing_connection(self):
        return self._connection()
