"""SQLite connection admission for a verified mixed-mode platform failure."""

import os
import sqlite3
import sys
import threading
from collections import deque
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from weakref import WeakValueDictionary


_AFFECTED_SOURCE_ID = (
    "2026-04-09 12:25:13 "
    "8fa8248e303219400c646a885e36dfc52eae33d83f4412e3f369b2be5373aapl"
)
_gates = WeakValueDictionary()
_registry_lock = threading.Lock()


@lru_cache(maxsize=1)
def _needs_mode_isolation() -> bool:
    # Opt in only for the reproduced system build. Checking the source ID
    # against an in-memory connection avoids reading any runtime database.
    if sys.platform != "darwin" or sqlite3.sqlite_version_info != (3, 54, 0):
        return False
    with closing(sqlite3.connect(":memory:")) as connection:
        return connection.execute("select sqlite_source_id()").fetchone() == (_AFFECTED_SOURCE_ID,)


class _ModeGate:
    """Let same-mode connections overlap, but never let an older waiter starve."""

    def __init__(self):
        self._condition = threading.Condition()
        self._pending = deque()
        self._owners = {}
        self._read_only = None

    @contextmanager
    def hold(self, read_only: bool, timeout: float):
        thread_id = threading.get_ident()
        with self._condition:
            depth = self._owners.get(thread_id, 0)
            if depth:
                if self._read_only != read_only:
                    raise sqlite3.OperationalError("conflicting nested SQLite connection mode")
            else:
                ticket = object()
                self._pending.append(ticket)
                self._condition.notify_all()
                try:
                    if not self._condition.wait_for(
                        lambda: self._pending[0] is ticket and self._read_only in (None, read_only),
                        timeout=timeout,
                    ):
                        raise sqlite3.OperationalError("SQLite connection mode wait timed out")
                    self._read_only = read_only
                finally:
                    self._pending.remove(ticket)
                    self._condition.notify_all()
            self._owners[thread_id] = depth + 1
        try:
            yield
        finally:
            with self._condition:
                if self._owners[thread_id] > 1:
                    self._owners[thread_id] -= 1
                else:
                    del self._owners[thread_id]
                if not self._owners:
                    self._read_only = None
                self._condition.notify_all()


def _gate_for(path: Path) -> _ModeGate:
    # Service state uses stable local paths. Do not open the database outside
    # SQLite or attempt to reconcile arbitrary hard-linked database names.
    key = os.path.normcase(str(path.resolve()))
    with _registry_lock:
        gate = _gates.get(key)
        if gate is None:
            gate = _ModeGate()
            _gates[key] = gate
        return gate


@contextmanager
def sqlite_mode_guard(path: Path, *, read_only: bool, timeout: float = 5):
    """Cover an entire connection lifetime, including attached read handles."""
    if not _needs_mode_isolation():
        yield
        return
    with _gate_for(Path(path)).hold(read_only, timeout):
        yield


@contextmanager
def sqlite_connection(path: Path, *, mode: str = "rwc", timeout: float = 5):
    """Keep SQLite's actual open modes and transaction/close ordering intact."""
    if mode not in ("ro", "rw", "rwc"):
        raise ValueError("unsupported SQLite connection mode")
    path = Path(path)
    with sqlite_mode_guard(path, read_only=mode == "ro", timeout=timeout):
        if mode == "rwc":
            opened = sqlite3.connect(path, timeout=timeout)
        else:
            # URI parsing is explicit even when the SQLite build disables it
            # by default. Do not use immutable; live readers need current state.
            opened = sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=timeout)
        with closing(opened) as connection, connection:
            yield connection
