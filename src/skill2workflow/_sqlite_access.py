"""SQLite connection admission for a verified mixed-mode platform failure."""

import os
import sqlite3
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack, closing, contextmanager, suppress
from functools import cached_property, lru_cache
from pathlib import Path
from weakref import WeakSet, WeakValueDictionary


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


def native_existing_file(path, *, writable=False, timeout=5):
    """Open SQLite by URI without runtime admission, creation or an implicit transaction."""
    mode = "rw" if writable else "ro"
    return closing(sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=timeout))


@contextmanager
def sqlite_connection(path: Path, *, mode: str = "rwc", timeout: float = 5):
    """Keep SQLite's actual open modes and transaction/close ordering intact."""
    if mode not in ("ro", "rw", "rwc"):
        raise ValueError("unsupported SQLite connection mode")
    path = Path(path)
    with sqlite_mode_guard(path, read_only=mode == "ro", timeout=timeout):
        opened = (closing(sqlite3.connect(path, timeout=timeout)) if mode == "rwc"
                  else native_existing_file(path, writable=mode == "rw", timeout=timeout))
        with opened as connection, connection:
            yield connection


@contextmanager
def sampled_readers(paths, *, watch_single_file=True):
    """Open each physical path once. Check for commits after leaving the read transactions."""
    with ExitStack() as stack:
        readers = {path: stack.enter_context(sqlite_connection(path, mode="ro")) for path in dict.fromkeys(paths)}
        watched = readers.values() if watch_single_file or len(readers) > 1 else ()

        def versions():
            return tuple(db.execute("pragma data_version").fetchone()[0] for db in watched)

        before = versions()
        yield readers, lambda: versions() != before


class _RuntimeConnection(sqlite3.Connection):
    timer_wakes = None

    def __del__(self):
        # Cyclic GC may finalize the native connection before its pool handle.
        # The handle still closes idle connections immediately when released.
        try:
            self.close()
        except sqlite3.ProgrammingError:
            pass  # A failed sqlite3.connect may leave the base uninitialized.

    @cached_property
    def checkpoint_documents(self):
        # The copy-on-write layout is fixed for this file. Pool recycling
        # opens a fresh handle if another workspace replaces it.
        from .persistence.schema import has_table
        return has_table(self, "run_checkpoint_workflows")


def _enable_wal(db):
    # Two fresh handles can both hold a read lock while upgrading journal mode.
    # SQLite returns BUSY immediately on that upgrade, even with a busy handler.
    deadline = time.monotonic() + 5
    while True:
        try:
            mode = db.execute("pragma journal_mode=wal").fetchone()
            break
        except sqlite3.OperationalError as error:
            code = getattr(error, "sqlite_errorcode", None)
            busy = code & 0xff == 5 if code is not None else str(error) == "database is locked"
            remaining = deadline - time.monotonic()
            if not busy or remaining <= 0:
                raise
            time.sleep(min(0.01, remaining))
    if mode != ("wal",):
        raise sqlite3.OperationalError("SQLite WAL mode unavailable")
    db.execute("pragma busy_timeout=5000")


class _RuntimeHandle:
    """A handle owned by one thread and one runtime store."""

    def __init__(self, path, *, wal=True):
        # Thread-local storage controls access. The store itself may be
        # disposed by a different thread after workers have exited.
        self._closing = os.getpid(), threading.RLock()
        self.db = sqlite3.connect(path, timeout=0 if wal else 5, check_same_thread=False, factory=_RuntimeConnection)
        try:
            if wal:
                _enable_wal(self.db)
            self.db.execute("pragma synchronous=normal")
            self.db.execute("pragma foreign_keys=on")
            self.db.execute("pragma cache_size=-32000")
            info = path.stat()
            self.db.file_identity = self.identity = info.st_dev, info.st_ino
        except BaseException:
            self.close()
            raise
        self.in_use = False

    def close(self):
        # A weak reference can still resolve this handle while its finalizer
        # is inside sqlite3_close. Wait for that close before returning.
        pid = os.getpid()
        if self._closing[0] != pid:
            self._closing = pid, threading.RLock()
        with self._closing[1]:
            db = self.__dict__.pop("db", None)
            if db is not None:
                db.close()

    __del__ = close


class _ThreadHandles:
    """Track idle and checked-out connections without keeping exited threads alive."""

    def __init__(self):
        self.pid = os.getpid()
        self.lock = threading.Lock()
        self.local = threading.local()
        self.handles = WeakSet()


# Most workspaces have no registered clock. Keep their connection/commit path unchanged.
_clock_subscribers = {}
_clock_registry_lock = threading.Lock()


def _reset_clock_registry():
    # A child owns neither the parent's FSEvents streams nor its registry lock.
    global _clock_subscribers, _clock_registry_lock
    _clock_subscribers = {}
    _clock_registry_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_clock_registry)


def observe_timer_writes(key, clock):
    with _clock_registry_lock:
        _clock_subscribers[key] = (*_clock_subscribers.get(key, ()), clock)

    def unregister():
        with _clock_registry_lock:
            others = tuple(item for item in _clock_subscribers.get(key, ()) if item is not clock)
            if others:
                _clock_subscribers[key] = others
            else:
                _clock_subscribers.pop(key, None)
    return unregister


def timer_written(db):
    """Hand this transaction's timer hint to registered workers when the handle returns."""
    if isinstance(db, _RuntimeConnection) and (_clock_subscribers or sys.platform == "linux"):
        db.timer_wakes = _clock_subscribers.get(getattr(db, "file_identity", None), ())


def _notify_timers(path, pending):
    # Hints are best-effort. The next owned lease renewal reconciles any misses.
    if sys.platform == "linux":
        with suppress(Exception):
            from .persistence._inotify_timer import pulse
            pulse(path)
    for clock in pending:
        with suppress(Exception):
            clock.scheduler._clock_hint.set()


class SQLiteRuntimeConnections:
    """Keep at most one idle writer per store/thread, outside any transaction."""

    def __init__(self, path: Path):
        self.path = path
        self._filename = os.fspath(path)
        self._threads = _ThreadHandles()
        self._writer = os.getpid(), threading.RLock()

    def begin_write(self, db, cleanup):
        """Hand off local writers promptly and share SQLite's wait budget with external writers."""
        pid = os.getpid()
        if self._writer[0] != pid:
            self._writer = pid, threading.RLock()
        lock = self._writer[1]
        if lock.acquire(blocking=False):
            cleanup.callback(lock.release)
            db.execute("begin immediate")
            return

        timeout_ms = db.execute("pragma busy_timeout").fetchone()[0]
        started = time.monotonic()
        if not lock.acquire(timeout=timeout_ms / 1000):
            raise sqlite3.OperationalError("database is locked")
        cleanup.callback(lock.release)
        remaining_ms = max(0, int(timeout_ms - (time.monotonic() - started) * 1000))
        db.execute(f"pragma busy_timeout={remaining_ms}")
        try:
            db.execute("begin immediate")
        finally:
            db.execute(f"pragma busy_timeout={timeout_ms}")

    def _thread_handles(self):
        # A child must not wait on a lock held by a vanished parent thread.
        if self._threads.pid != os.getpid():
            self._threads = _ThreadHandles()
        return self._threads

    def close(self):
        """Close idle connections now; outstanding borrowers close on return."""
        threads = self._thread_handles()
        with threads.lock:
            idle = [handle for handle in threads.handles if not handle.in_use]
            threads.handles.clear()
            threads.local = threading.local()
        for handle in idle:
            handle.close()

    @contextmanager
    def connection(self):
        if _needs_mode_isolation():
            # This Apple build needs mode admission over the full lifetime
            # of the handle and cannot cold-open a WAL database read-only.
            with sqlite_mode_guard(self.path, read_only=False):
                handle = _RuntimeHandle(self.path, wal=False)
                with closing(handle), handle.db:
                    yield handle.db
            return
        threads = self._thread_handles()
        with threads.lock:
            local = threads.local
            handle = getattr(local, "handle", None)
            if handle is not None:
                try:
                    info = os.stat(self._filename)
                    current = (info.st_dev, info.st_ino) == handle.identity
                except FileNotFoundError:
                    current = False
                if not current:
                    threads.handles.discard(handle)
                    if not handle.in_use:
                        handle.close()
                    local.handle = handle = None
            nested = handle is not None and handle.in_use
            if handle is not None and not nested:
                handle.in_use = True

        if handle is None or nested:
            # Opening SQLite can wait for an external writer. Other borrowers
            # must still be able to return their handles or shut the pool down.
            handle = _RuntimeHandle(self.path)
            handle.in_use = True
            with threads.lock:
                if local is threads.local and not nested:
                    local.handle = handle
                    threads.handles.add(handle)
        failed = False
        try:
            with handle.db:
                yield handle.db
        except BaseException:
            failed = True
            raise
        finally:
            pending = handle.db.timer_wakes
            if pending is not None:
                handle.db.timer_wakes = None
            with threads.lock:
                handle.in_use = False
                retired = handle not in threads.handles
            if retired:
                handle.close()
            if pending is not None:
                # An explicit commit may have succeeded before a later error.
                try:
                    _notify_timers(self.path, pending)
                except BaseException:
                    if not failed:
                        raise
