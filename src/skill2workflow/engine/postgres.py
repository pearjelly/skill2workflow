"""PostgreSQL worker queue with row-level claims and cross-replica wakeups."""

import math
import re
import threading
import time

from .job_store import CLAIMABLE, JobQueue


def _buffers_notifications(version):
    # Earlier generators can lose notices outside iteration; keep their maintenance probes.
    release = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\+.+)?", version)
    return release is not None and tuple(map(int, release.groups())) >= (3, 2, 4)


class _TimerWatch:
    """Trust the listener only through a recently delivered, unexpired scheduler lease."""

    def __init__(self):
        self.until = 0.0

    def is_set(self):
        return time.monotonic() < self.until

    def confirm(self, expiry):
        try:
            remaining = float(expiry) - time.time()
        except ValueError:
            return False
        if not math.isfinite(remaining) or remaining <= 0:
            return False
        expired = not self.is_set()
        # An unusually long lease or a writer's wall-clock skew cannot extend
        # the local delivery guarantee past a normal service lease.
        self.until = time.monotonic() + min(remaining, 10.0)
        return expired


class PostgresJobQueue(JobQueue):
    # Normal leases use the existing owner index. Historical ownerless leases
    # have a separate partial index requiring no entries for healthy jobs.
    _recovery_deadlines = (JobQueue._recovery_deadlines + " and owner is not null union all " +
                           JobQueue._recovery_deadlines + " and owner is null")

    @staticmethod
    def transient_dispatch_error(error):
        from psycopg import OperationalError
        from psycopg_pool import PoolClosed

        # Shared transactional methods redact the driver error and preserve its cause.
        cause = error.__cause__ if isinstance(error, OSError) else error
        if not isinstance(cause, OperationalError) or isinstance(cause, PoolClosed):
            return False
        state = cause.sqlstate
        return state is None or state.startswith(("08", "40")) or state in ("55P03", "57P01", "57P02", "57P03")

    def __init__(self, backend):
        self._connections = backend
        self._pool = backend.pool
        self._namespace = backend.namespace
        self.timer_listening = _TimerWatch()
        self._stop = threading.Event()
        self._watcher = None

    def watch(self, callback):
        """LISTEN on a dedicated connection until shutdown; heartbeat claims cover reconnects."""
        def listen():
            import psycopg
            from psycopg import sql
            reliable = _buffers_notifications(psycopg.__version__)
            while not self._stop.is_set():
                try:
                    with psycopg.connect(self._pool.conninfo, autocommit=True, connect_timeout=3) as db:
                        db.execute(sql.SQL("listen {}").format(sql.Identifier(self._namespace)))
                        # LISTEN is committed before catch-up reads. Changes after those
                        # snapshots are delivered on this same connection.
                        try:
                            callback("resync")
                            while not self._stop.is_set():
                                for notice in db.notifies(timeout=0.5, stop_after=16):
                                    if notice.payload.startswith("clock:"):
                                        if reliable and self.timer_listening.confirm(notice.payload[6:]):
                                            callback("resync")
                                    else:
                                        callback(notice.payload)
                        finally:
                            self.timer_listening.until = 0.0
                            if not self._stop.is_set():
                                callback("resync")
                except psycopg.Error:
                    self._stop.wait(1)

        self._watcher = threading.Thread(target=listen, daemon=True, name="workflow-job-notifications")
        self._watcher.start()

    def close(self):
        self._stop.set()
        if self._watcher is not None:
            self._watcher.join()

    def _recovery_due(self, epoch):
        # A composing caller keeps the workspace writer through its outer commit.
        return self._connections.has_transaction_context or super()._recovery_due(epoch)

    def _claim_rows(self, owner, count, lease, *, now):
        with self._pool.connection() as db:
            return db.execute(f"""with claimed as (
                  select j.job_id from worker_jobs j where {CLAIMABLE.format(position="sequence")} order by j.sequence
                  limit %s for update of j skip locked)
                update worker_jobs j set status='leased', owner=%s, lease_until=%s
                from claimed c where c.job_id=j.job_id returning j.job_id,j.run_id,j.operation,j.request_json""",
                              (count, owner, (time.time() if now is None else now) + lease)).fetchall()
