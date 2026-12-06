"""Workspace storage factories used by the control plane and executor."""
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Protocol


class StorageBackend(Protocol):
    name: str

    def run_store(self, workspace: Path): ...
    def control_store(self, workspace: Path): ...


def read_rows(connection, query, parameters=()):
    """Iterate a statement in the caller's transaction without buffering its full result."""
    stream = getattr(connection, "read_rows", None)
    return stream(query, parameters) if stream is not None else closing(connection.execute(query, parameters))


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
