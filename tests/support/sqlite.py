from contextlib import closing, contextmanager
import sqlite3

from skill2workflow.state_layout import runtime_database


def install_run_fixture(store, state):
    """Replace one disposable evidence fixture independently of the live append protocol."""
    from skill2workflow.storage import _upsert_sqlite_state
    with store._connection() as db:
        db.execute("begin immediate")
        for table in ("run_checkpoint_changes", "run_checkpoint_workflows", "run_events"):
            db.execute(f"delete from {table} where run_id=?", (state["run_id"],))
        _upsert_sqlite_state(db, state)


def durable_files(root):
    """Capture durable bytes, including committed WAL frames, around a read."""
    return {
        path.relative_to(root): path.read_bytes() for path in root.rglob("*")
        if path.is_file() and not path.name.endswith(".sqlite3-shm")
        and (not path.name.endswith(".sqlite3-wal") or path.stat().st_size)
    }


def before_query(open_connection, fragment, action):
    """Schedule one real writer commit between two reads on the original connection."""
    fired = False

    def observe(sql):
        nonlocal fired
        if not fired and fragment in sql.lower():
            fired = True
            action()

    @contextmanager
    def opening(*args, **kwargs):
        with open_connection(*args, **kwargs) as db:
            db.set_trace_callback(observe)
            try:
                yield db
            finally:
                db.set_trace_callback(None)

    return opening


class StreamingConnection:
    """Fail if the matching evidence query materializes its entire result."""

    def __init__(self, connection, query_fragment):
        self.connection = connection
        self.fragment = query_fragment

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def execute(self, query, parameters=()):
        cursor = self.connection.execute(query, parameters)
        if self.fragment in " ".join(query.lower().split()):
            return _StreamingCursor(cursor)
        return cursor


class _StreamingCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def __iter__(self):
        return iter(self.cursor)

    def fetchall(self):
        raise AssertionError("the selected query must stream its result")

    def __getattr__(self, name):
        return getattr(self.cursor, name)



@contextmanager
def state_database(root, component):
    """Commit fixture edits in the unified store or the selected legacy component."""
    with closing(sqlite3.connect(runtime_database(root, component))) as db, db:
        yield db
