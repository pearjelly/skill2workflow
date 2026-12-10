"""Durable job storage backed by the runtime SQLite database."""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .._sqlite_access import SQLiteRuntimeConnections, timer_written
from ..persistence import schema
from ..storage import ExecutionFencedError
from ..triggers import TriggerIdempotencyError


_PUBLIC = "job_id, run_id, operation, status, result_json, error_json"
# Votes, signals and timers share the waiting run's execution ticket. An explicit
# recovery instead claims an interrupted checkpoint after the old owner is fenced.
_CONTINUATIONS = "('resume','signal','timer')"
CLAIMABLE = f"""j.status='queued' and (j.operation not in {_CONTINUATIONS} or not exists (
    select 1 from worker_jobs earlier where earlier.run_id=j.run_id and earlier.operation in {_CONTINUATIONS}
    and earlier.status in ('queued','leased','running') and earlier.{{position}}<j.{{position}}))"""


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def job_is_terminal(report):
    return report["status"] in ("succeeded", "failed", "cancelled", "uncertain")


def _job(row):
    if row is None:
        raise FileNotFoundError("job not found")
    job_id, run_id, operation, status, result, error = row
    report = {"job_id": job_id, "run_id": run_id, "operation": operation,
              "status": "queued" if status == "leased" else status}
    if result is not None:
        report["result"] = json.loads(result)
    if error is not None:
        report["error"] = json.loads(error)
    return report


class JobQueue:
    """Shared idempotency, lease transitions, and public result encoding."""
    _recovery_deadlines = "select lease_until from worker_jobs where status in ('leased','running')"

    @contextmanager
    def _write(self):
        with self._connections.connection() as db:
            db.execute("begin immediate")
            yield db

    def claim(self, owner, count, lease, *, now=None):
        rows = self._claim_rows(owner, count, lease, now=now)
        return [{"job_id": key, "run_id": run, "operation": op, "request": json.loads(raw)}
                for key, run, op, raw in rows]

    def get(self, job_id):
        with self._connections.connection() as db:
            return _job(db.execute(f"select {_PUBLIC} from worker_jobs where job_id=?", (job_id,)).fetchone())

    def replay(self, key, fingerprint):
        if key is None:
            return None
        with self._connections.connection() as db:
            row = db.execute(f"select {_PUBLIC}, fingerprint from worker_jobs where request_key=?", (key,)).fetchone()
        if row is None:
            return None
        if row[-1] != fingerprint:
            raise TriggerIdempotencyError("conflict")
        return _job(row[:-1])

    def enqueue(self, operation, run_id, request, key, fingerprint, result=None):
        job_id = "job_" + uuid.uuid4().hex
        with self._write() as db:
            saved = db.execute(
                """insert into worker_jobs
                   (job_id,run_id,operation,request_key,fingerprint,request_json,status,result_json)
                   values(?,?,?,?,?,?,?,?) on conflict(request_key) do nothing""",
                (job_id, run_id, operation, key, fingerprint, _encode(request) if result is None else None,
                 "queued" if result is None else "succeeded", _encode(result) if result is not None else None),
            ).rowcount
            row = db.execute(
                f"select {_PUBLIC}, fingerprint from worker_jobs where " + ("job_id=?" if saved else "request_key=?"),
                (job_id if saved else key,),
            ).fetchone()
            if row[-1] != fingerprint:
                raise TriggerIdempotencyError("conflict")
        return _job(row[:-1])

    def enqueue_unkeyed(self, items):
        with self._write() as db:
            for job, request in items:
                db.execute("insert into worker_jobs(job_id,run_id,operation,fingerprint,request_json,status) "
                           "values(?,?,'trigger','',?,'queued')", (job["job_id"], job["run_id"], _encode(request)))

    def begin(self, job_id, owner, *, now=None):
        with self._write() as db:
            epoch = time.time() if now is None else now
            return db.execute(
                "update worker_jobs set status='running' where job_id=? and owner=? and status='leased' and lease_until>?",
                (job_id, owner, epoch),
            ).rowcount == 1

    def guard(self, job_id, owner):
        with self._connections.connection() as db:
            row = db.execute("select lease_until from worker_jobs where job_id=? and owner=? and status='running'",
                             (job_id, owner)).fetchone()
        if not row or row[0] <= time.time():
            raise ExecutionFencedError("job execution lease expired")

    def maintain(self, owner, lease, active_jobs):
        if active_jobs:
            with self._write() as db:
                now = time.time()
                db.executemany("update worker_jobs set lease_until=? where job_id=? and owner=? and lease_until>?",
                               [(now + lease, job_id, owner, now) for job_id in active_jobs])
        self.recover()

    def _recovery_due(self, epoch):
        with self._connections.connection() as db:
            return db.execute(f"select 1 from ({self._recovery_deadlines}) jobs where lease_until<=? limit 1",
                              (epoch,)).fetchone() is not None

    def recover(self, *, now=None):
        if not self._recovery_due(time.time() if now is None else now):
            return
        with self._write() as db:
            epoch = time.time() if now is None else now
            from .recover_jobs import recover_expired
            recover_expired(db, epoch)

    def finish(self, job_id, owner, *, result=None, error=None, uncertain=False, now=None):
        status = "uncertain" if uncertain else ("failed" if error else "succeeded")
        with self._write() as db:
            epoch = time.time() if now is None else now
            return db.execute("""
                update worker_jobs set status=?, result_json=?, error_json=?, run_id=coalesce(?,run_id), request_json=null, owner=null, lease_until=null
                where job_id=? and owner=? and status='running' and lease_until>?
            """, (status, _encode(result) if result is not None else None, _encode(error) if error else None,
                  result.get("run_id") if result else None, job_id, owner, epoch)).rowcount == 1

    def next_timer_at(self):
        with self._connections.connection() as db:
            return self._first_timer(db)

    @staticmethod
    def _first_timer(db):
        return db.execute("select min(due_at) from run_timers").fetchone()[0]

    def admit_timers(self):
        """Move due timers into the queue atomically and return the next deadline."""
        with self._connections.connection() as db:
            deadline = self._first_timer(db)
            if deadline is None or deadline > time.time():
                return deadline
            db.execute("begin immediate")
            due = db.execute("select run_id,sequence,identity_json from run_timers "
                             "where due_at<=? order by due_at,run_id limit 64", (time.time(),)).fetchall()
            for run_id, seq, identity in due:
                payload = _encode({"sequence": seq, "_identity": json.loads(identity)})
                request_key = _encode(["timer", run_id, seq])
                db.execute("insert into worker_jobs(job_id,run_id,operation,request_key,fingerprint,request_json,status) "
                           "values(?,?,'timer',?,?,?,'queued') on conflict(request_key) do nothing",
                           ("job_" + uuid.uuid4().hex, run_id, request_key, request_key, payload))
                db.execute("delete from run_timers where run_id=? and sequence=?", (run_id, seq))
            if due:
                timer_written(db)
            return self._first_timer(db)

    def cancel_queued(self, run_id):
        return bool(self.cancel_trigger_jobs(run_id))

    def cancel_trigger_jobs(self, run_id):
        with self._write() as db:
            # Cover the gap between claiming a trigger and allocating its run.
            # The executor rechecks the job guard under the run's writer lock.
            db.execute("""
                update worker_jobs set status='cancelled', request_json=null, owner=null, lease_until=null
                where run_id=? and operation='trigger' and (status in ('queued','leased') or
                    (status='running' and not exists(select 1 from runs where run_id=?)))
            """, (run_id, run_id))
            return [key for key, in db.execute(
                "select job_id from worker_jobs where run_id=? and operation='trigger' and status='cancelled'", (run_id,),
            )]


class SQLiteJobQueue(JobQueue):
    @staticmethod
    def transient_dispatch_error(error):
        if not isinstance(error, sqlite3.OperationalError):
            return False
        code = getattr(error, "sqlite_errorcode", None)
        if code is not None:
            return code & 0xff in (5, 6)  # SQLITE_BUSY / SQLITE_LOCKED, including extended result codes
        return str(error) in ("database is locked", "database table is locked", "SQLite connection mode wait timed out")

    def __init__(self, path):
        self._connections = SQLiteRuntimeConnections(path)
        with self._write() as db:
            schema.install(db, schema.JOBS)

    def close(self):
        self._connections.close()

    def no_unfinished_jobs(self):
        # A claim miss can hide a continuation behind a live peer or orphaned lease.
        with self._connections.connection() as db:
            return db.execute("select 1 from worker_jobs where status in ('queued','leased','running') limit 1").fetchone() is None

    def _claim_rows(self, owner, count, lease, *, now):
        source = "from worker_jobs j where " + CLAIMABLE.format(position="rowid")
        with self._connections.connection() as db:
            if not db.execute(f"select 1 {source} limit 1").fetchone():
                return []
            # Another writer may have claimed or cancelled before this lock.
            db.execute("begin immediate")
            epoch = time.time() if now is None else now
            rows = db.execute(
                f"select job_id,run_id,operation,request_json {source} order by j.rowid limit ?", (count,),
            ).fetchall()
            db.executemany(
                "update worker_jobs set status='leased', owner=?, lease_until=? where job_id=?",
                [(owner, epoch + lease, row[0]) for row in rows],
            )
        return rows
