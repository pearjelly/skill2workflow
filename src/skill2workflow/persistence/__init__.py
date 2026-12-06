"""Workspace storage factories used by the control plane and executor."""
from contextlib import ExitStack, closing, contextmanager
from functools import wraps
from operator import attrgetter
from pathlib import Path
from types import MethodType
from typing import Protocol


class StorageBackend(Protocol):
    name: str

    def run_store(self, workspace: Path): ...
    def control_store(self, workspace: Path): ...


@contextmanager
def read_rows(connection, query, parameters=(), *, batch_size=None):
    """Iterate a statement in the caller's transaction without buffering its full result."""
    stream = getattr(connection, "read_rows", None)
    with (stream(query, parameters) if stream is not None else closing(connection.execute(query, parameters))) as rows:
        if batch_size is not None and getattr(rows, "itersize", 0) > batch_size:
            rows.itersize = batch_size
        yield rows


def delegate_query(method, owner="store", *, normalize_external=None, trusted_store=None):
    """Expose a reader with its original signature and the instance's current backend."""
    lookup = attrgetter(f"{owner}.{method.__name__}")

    @wraps(method)
    def read(instance, *args, **kwargs):
        query = lookup(instance)
        result = query(*args, **kwargs)
        if normalize_external is not None and not (
            trusted_store is not None and isinstance(query, MethodType)
            and query.__func__ is method and trusted_store(query.__self__)
        ):
            return normalize_external(result)
        return result
    return read


class SQLWorkspaceStore:
    @staticmethod
    def _begin_write(connection, cleanup):
        connection.execute("begin immediate")

    @contextmanager
    def _writer(self, guard=None):
        """Acquire this workspace's SQLite writer or PostgreSQL transaction lock before checking ownership."""
        # Release any local writer slot after the connection commits or rolls back.
        with ExitStack() as cleanup, self._connection() as connection:
            self._begin_write(connection, cleanup)
            if guard is not None:
                guard()
            yield connection


class SQLiteBackend:
    name = "sqlite"

    def run_store(self, workspace):
        from ..storage import SqliteRunStore
        return SqliteRunStore(workspace)

    def control_store(self, workspace):
        from ..storage import SqliteControlStore
        return SqliteControlStore(workspace)


SQLITE = SQLiteBackend()


def runtime_backend(storage, root):
    """Keep the historical selector usable for new workspaces on the relational backend."""
    return "sqlite" if storage == "json" else storage


def create_store(root, storage, domain):
    backend = SQLITE if runtime_backend(storage, root) == "sqlite" else storage
    factory = getattr(backend, domain + "_store", None)
    if not callable(factory):
        raise ValueError(f"unsupported {domain} storage: {storage}")
    return factory(root)
