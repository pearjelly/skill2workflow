"""Watch unified SQLite workspaces without adding a persistent table or trigger."""
import sqlite3
import sys
import threading
import time

from .._sqlite_access import _needs_mode_isolation, observe_timer_writes, sqlite_connection
from ..state_layout import UNIFIED_DATABASE

READ = "(select data_version from pragma_data_version)"


class SQLiteTimerWatch:
    @classmethod
    def attach(cls, path, scheduler, notify):
        if (sys.platform not in ("darwin", "linux") or sqlite3.sqlite_version_info < (3, 35) or _needs_mode_isolation()
                or path.name != UNIFIED_DATABASE or path != scheduler.dispatcher.store.db_path):
            return None
        clock = cls(path, notify, scheduler)
        try:
            if sys.platform == "linux":
                from ._inotify_timer import FileEvents
            else:
                from ._fsevents import FileEvents
            info = path.stat()
            clock.identity = info.st_dev, info.st_ino
            with sqlite_connection(path, mode="rw") as db:
                db.execute("select " + READ).fetchone()
            clock.stream = FileEvents(path.parent.resolve(), clock.file_event)
            clock.unregister = observe_timer_writes(clock.identity, clock)
            if clock.stopped:
                clock.close()
                return None
        except BaseException as error:
            clock.close()
            if isinstance(error, (AttributeError, ImportError, OSError, RuntimeError, sqlite3.Error)):
                return None
            raise
        return clock

    def __init__(self, path, notify, scheduler):
        self.path, self.notify, self.scheduler = path, notify, scheduler
        self.external = threading.Event()
        self.lock = threading.Lock()
        self.until = self.sampled_at = 0.0
        self.revision = None
        self.owner = object()
        self.generation = 0
        self.stopped = False
        self.stream = self.unregister = None

    def is_set(self):
        return not self.stopped and time.monotonic() < self.until

    def job_observation(self, period):
        """Fall back after two missed renewals, with a third still inside the worker period."""
        lease = self.scheduler.dispatcher.lease_seconds
        with self.lock:
            deadline = min(self.until, self.sampled_at + 2 * lease / 3)
            if (lease <= period and not self.stopped and self.scheduler._recovery_complete.is_set()
                    and time.monotonic() < deadline):
                return self.revision, deadline
        return None, 0.0

    def reset(self):
        with self.lock:
            self.generation += 1
            self.until = 0.0
        self.notify("resync")

    def file_event(self, invalid=False):
        if self.stopped:
            return
        if invalid:
            self.fail()
        else:
            # Linux listens only to producers that have finished their transaction.
            if sys.platform != "linux":
                self.external.set()
            self.scheduler._clock_hint.set()

    def fail(self):
        with self.lock:
            first = not self.stopped
            self.stopped = True
            self.until = 0.0
        self.scheduler._clock_hint.set()
        if first:
            if self.unregister:
                self.unregister()
            self.notify("resync")

    def renew_lease(self, db, update, args):
        if db.file_identity != self.identity:
            self.fail()
            return db.execute(update, args).rowcount == 1, None
        sampled = time.monotonic()
        row = db.execute(update + " returning " + READ, args).fetchone()
        # This connection's own lease UPDATE does not advance its data_version.
        if row is None:
            self.until = 0.0
        return row is not None, self._observation(db, row[0], sampled) if row else None

    def _observation(self, db, stamp, sampled):
        # SQLite versions may be compared only on the same connection. A fresh
        # handle, a different service, or a new owner always starts with both heads.
        token = self.owner, self.generation, stamp
        previous = getattr(db, "timer_data_version", None)
        if previous is None or previous[0] != token:
            db.timer_data_version = (token, object())
        return db.timer_data_version[1], sampled

    def observe(self, observation, generation, expires_at=None):
        with self.lock:
            if self.stopped or self.generation != generation:
                return
            revision, self.sampled_at = observation
            changed = revision is not self.revision
            self.revision = revision
            if expires_at is not None:
                self.until = time.monotonic() + max(0, min(10, expires_at - time.time()))
        if changed:
            self.notify("resync")

    def wait_for_heartbeat(self, delay):
        # Only the heartbeat's own connection may compare its SQLite data_version.
        # Hints wake it before its scheduled renewal without extending the lease.
        due = time.monotonic() + delay
        wake = self.scheduler._clock_hint
        while wake.wait(max(0, due - time.monotonic())):
            wake.clear()
            if self.stopped or self.scheduler._heartbeat_stop.is_set() or time.monotonic() >= due:
                return
            if not self.scheduler._recovery_complete.is_set():
                continue
            generation = self.generation
            try:
                if self.external.is_set():
                    self.external.clear()
                    # A cache spill can signal before commit. A bounded writer turn
                    # covers both committed writes and the abrupt exit of a writer.
                    with sqlite_connection(self.path, mode="rw", timeout=.5) as barrier:
                        barrier.execute("begin immediate")
                with self.scheduler.dispatcher.store._connection() as db:
                    if db.file_identity != self.identity:
                        self.fail()
                        return
                    sampled = time.monotonic()
                    observation = self._observation(db, db.execute("pragma data_version").fetchone()[0], sampled)
                self.observe(observation, generation)
            except (OSError, sqlite3.Error):
                self.fail()
                return

    def close(self):
        with self.lock:
            self.stopped = True
            self.until = 0.0
        if self.unregister:
            self.unregister()
        self.scheduler._clock_hint.set()
        if self.stream:
            self.stream.close()
