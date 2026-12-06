"""PostgreSQL worker queue with row-level claims and cross-replica wakeups."""

import json
import threading
import time
from contextlib import contextmanager

from .job_store import CLAIMABLE, JobQueue


class PostgresJobQueue(JobQueue):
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
        self._stop = threading.Event()
        self._watcher = None

    @contextmanager
    def _write(self):
        with self._connections.connection() as db:
            db.execute("begin immediate")
            yield db

    def watch(self, callback):
        """LISTEN on a dedicated connection until shutdown; heartbeat claims cover reconnects."""
        def listen():
            import psycopg
            from psycopg import sql
            while not self._stop.is_set():
                try:
                    with psycopg.connect(self._pool.conninfo, autocommit=True, connect_timeout=3) as db:
                        db.execute(sql.SQL("listen {}").format(sql.Identifier(self._namespace)))
                        callback("work")
                        while not self._stop.is_set():
                            for notice in db.notifies(timeout=0.5, stop_after=16):
                                callback(notice.payload)
                except psycopg.Error:
                    self._stop.wait(1)

        self._watcher = threading.Thread(target=listen, daemon=True, name="workflow-job-notifications")
        self._watcher.start()

    def close(self):
        self._stop.set()
        if self._watcher is not None:
            self._watcher.join()

    def claim(self, owner, count, lease, *, now=None):
        with self._pool.connection() as db:
            rows = db.execute(f"""with claimed as (
                  select j.job_id from worker_jobs j where {CLAIMABLE.format(position="sequence")} order by j.sequence
                  limit %s for update of j skip locked)
                update worker_jobs j set status='leased', owner=%s, lease_until=%s
                from claimed c where c.job_id=j.job_id returning j.job_id,j.run_id,j.operation,j.request_json""",
                              (count, owner, (time.time() if now is None else now) + lease)).fetchall()
        return [{"job_id": key, "run_id": run, "operation": op, "request": json.loads(raw)}
                for key, run, op, raw in rows]

