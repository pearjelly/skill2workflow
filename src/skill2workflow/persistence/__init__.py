"""Workspace storage factories used by the control plane and executor."""
from pathlib import Path
from typing import Protocol


class StorageBackend(Protocol):
    name: str

    def run_store(self, workspace: Path): ...
    def control_store(self, workspace: Path): ...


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
