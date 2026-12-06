#!/usr/bin/env python3
"""Run an advisory mixed-read/write SQLite probe using only disposable data."""

import argparse
import re
import sqlite3
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skill2workflow._sqlite_access import native_existing_file


SCHEMA_VERSION = "skill2workflow-sqlite-lock-probe-0.1.0"
WAL_READ_SCHEMA_VERSION = "skill2workflow-sqlite-wal-read-probe-0.1.0"
MAX_ITERATIONS = 10000
WORKERS_PER_MODE = 2
_WAL_WAIT_SECONDS = 5


def _failure(operation, error):
    if isinstance(error, sqlite3.OperationalError):
        category = "sqlite_operational_error"
    elif isinstance(error, sqlite3.DatabaseError):
        category = "sqlite_database_error"
    elif isinstance(error, sqlite3.Error):
        category = "sqlite_error"
    elif isinstance(error, OSError):
        category = "os_error"
    else:
        category = "other_error"
    try:
        code = getattr(error, "sqlite_errorcode", None) if isinstance(error, sqlite3.Error) else None
    except Exception:
        code = None
    if type(code) is not int or code < 0 or code > 0x7FFFFFFF:
        code = None
    indicator = "other_or_unknown"
    source = "unavailable"
    if code is not None:
        source = "error_code"
        if code & 0xFF == 10:  # SQLITE_IOERR, including extended codes
            indicator = "sqlite_io_error"
        elif code & 0xFF in (5, 6):  # SQLITE_BUSY or SQLITE_LOCKED
            indicator = "sqlite_lock_contention"
    elif isinstance(error, sqlite3.Error):
        try:
            message = str(error)
        except Exception:
            message = ""
        if message == "disk I/O error":
            indicator, source = "sqlite_io_error", "standard_message"
        elif message in ("database is locked", "database table is locked"):
            indicator, source = "sqlite_lock_contention", "standard_message"
    return {"operation": operation, "category": category, "sqlite_errorcode": code,
            "indicator": indicator, "indicator_source": source}


def _source_id(connection):
    source = connection.execute("select sqlite_source_id()").fetchone()[0]
    return source if isinstance(source, str) and re.fullmatch(r"[0-9A-Za-z: .+\-]{1,128}", source) else None


def _disposable_probe(schema, prefix, temp_dir, exercise, **fields):
    report = {"schema_version": schema, "outcome": "probe_unavailable", "failure": None,
              "python_version": ".".join(map(str, sys.version_info[:3])),
              "sqlite_version": sqlite3.sqlite_version, "sqlite_source_id": None, **fields}
    try:
        with tempfile.TemporaryDirectory(prefix=prefix, dir=temp_dir) as directory:
            def counter(name, initial):
                database = Path(directory).absolute() / (name + ".sqlite3")
                with closing(sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)) as connection, connection:
                    connection.execute("create table counter (value integer not null)")
                    connection.execute("insert into counter values (?)", (initial,))
                    report["sqlite_source_id"] = _source_id(connection)
                return database

            exercise(counter, report)
    except Exception as error:
        report.update(outcome="probe_unavailable", failure=report["failure"] or _failure("setup", error))
    return report


def probe(iterations=1000, temp_dir=None):
    """Return bounded observations from a disposable mixed-mode workload."""
    if type(iterations) is not int or not 1 <= iterations <= MAX_ITERATIONS:
        raise ValueError("iterations must be between 1 and 10000")
    return _disposable_probe(
        SCHEMA_VERSION, "s2w-sqlite-lock-probe-temp-", temp_dir,
        lambda counter, report: _mixed_workload(counter("probe", 0), iterations, report),
        iterations_per_worker=iterations, readers=WORKERS_PER_MODE, writers=WORKERS_PER_MODE,
        reads_completed=0, writes_completed=0, integrity="not_checked", committed_writes_match=None,
    )


def _mixed_workload(database, iterations, report):
    start = threading.Event()
    stop = threading.Event()
    guard = threading.Lock()

    def record(operation, error):
        with guard:
            if report["failure"] is None:
                report["failure"] = _failure(operation, error)
            stop.set()

    def worker(operation):
        start.wait()
        completed = 0
        try:
            while completed < iterations and not stop.is_set():
                if operation == "read":
                    with native_existing_file(database, timeout=_WAL_WAIT_SECONDS) as reader:
                        _counter_value(reader)
                else:
                    with closing(sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)) as writer, writer:
                        writer.execute("begin immediate")
                        writer.execute("update counter set value = value + 1")
                completed += 1
        except Exception as error:
            record(operation, error)
        return completed

    with ThreadPoolExecutor(max_workers=2 * WORKERS_PER_MODE) as pool:
        jobs = {}
        try:
            for operation in ("read", "write") * WORKERS_PER_MODE:
                jobs[pool.submit(worker, operation)] = operation
        except Exception as error:
            record("start", error)
        finally:
            start.set()
        for job, operation in jobs.items():
            report[operation + "s_completed"] += job.result()

    try:
        with closing(sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)) as connection:
            report["integrity"] = _integrity(connection)
            report["committed_writes_match"] = _counter_value(connection) == (report["writes_completed"],)
        if report["integrity"] != "ok" or not report["committed_writes_match"]:
            record("verify", ValueError("synthetic state mismatch"))
    except Exception as error:
        record("verify", error)
    if report["failure"]:
        report["outcome"] = "error_observed"
    elif report["reads_completed"] == report["writes_completed"] == WORKERS_PER_MODE * iterations:
        report["outcome"] = "no_failure_observed"
    else:
        record("verify", ValueError("incomplete probe"))


class _WalWriterFailure(RuntimeError):
    def __init__(self, failure):
        super().__init__("disposable WAL writer failed")
        self.failure = failure


def _enable_wal(connection):
    if connection.execute("pragma journal_mode=wal").fetchone() != ("wal",):
        raise ValueError("disposable database does not support WAL")


_writer_connection = None  # Private to the one spawned worker of each probe.


def _writer_stage(phase, database, operation, args):
    global _writer_connection
    try:
        result = None
        if phase == "writer_setup":
            _writer_connection = sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)
            _enable_wal(_writer_connection)
            _writer_connection.execute("select name from sqlite_master limit 1").fetchone()
        elif phase == "writer_commit":
            with _writer_connection:
                result = operation(_writer_connection, *args)
        elif _writer_connection is not None:
            _writer_connection.close()
        return result, None
    except Exception as error:
        return None, _failure("writer_setup" if phase == "writer_setup" else "writer_commit", error)


def _set_wal_counter(connection, value):
    connection.execute("update counter set value = ?", (value,))


@contextmanager
def _wal_writer(database, operation=_set_wal_counter):
    """Keep a native SQLite writer open across the reader's pinned snapshot."""
    import multiprocessing

    # A single spawned worker owns the connection. Pool termination also reaps
    # it when the reader aborts or a native operation exceeds the time bound.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        def invoke(phase, args=()):
            result, failure = pool.apply_async(_writer_stage, (phase, database, operation, args)).get(_WAL_WAIT_SECONDS)
            if failure is not None:
                raise _WalWriterFailure(failure)
            return result

        invoke("writer_setup")
        try:
            yield lambda *args: invoke("writer_commit", args)
        finally:
            invoke("close")


def _counter_value(connection):
    return connection.execute("select value from counter").fetchone()


def _integrity(connection):
    return "ok" if connection.execute("pragma integrity_check").fetchone() == ("ok",) else "failed"


def _read_cold_wal(database):
    with native_existing_file(database, timeout=_WAL_WAIT_SECONDS) as reader:
        if _counter_value(reader) != (1,):
            raise ValueError("unexpected cold WAL counter")


def _probe_live_wal(database, result):
    with _wal_writer(database) as commit:
        with native_existing_file(database, timeout=_WAL_WAIT_SECONDS) as reader:
            reader.execute("begin")
            original = _counter_value(reader)
            commit(2)
            result["snapshot_stable"] = original == (1,) and _counter_value(reader) == original
            reader.rollback()
        with native_existing_file(database, timeout=_WAL_WAIT_SECONDS) as reader:
            result["fresh_read_sees_commit"] = _counter_value(reader) == (2,)
            result["integrity"] = _integrity(reader)
    if not result["snapshot_stable"] or not result["fresh_read_sees_commit"] or result["integrity"] != "ok":
        raise ValueError("disposable WAL snapshot mismatch")


def probe_wal_read(temp_dir=None):
    """Compare cold WAL access and a live cross-process read-only snapshot."""
    cold = {"status": "not_checked", "wal_present_before": None, "shm_present_before": None, "failure": None}
    live = {"status": "not_checked", "snapshot_stable": None, "fresh_read_sees_commit": None,
            "integrity": "not_checked", "failure": None}

    def exercise(counter, report):
        cold_db, live_db = counter("cold", 1), counter("live", 1)
        with closing(sqlite3.connect(cold_db, timeout=_WAL_WAIT_SECONDS)) as connection:
            _enable_wal(connection)
        for sidecar in ("wal", "shm"):
            cold[f"{sidecar}_present_before"] = cold_db.with_name(cold_db.name + "-" + sidecar).is_file()
        for phase, check in (("cold_read", lambda: _read_cold_wal(cold_db)),
                             ("live_snapshot", lambda: _probe_live_wal(live_db, live))):
            try:
                check()
                report[phase]["status"] = "passed"
            except Exception as error:
                failure = error.failure if isinstance(error, _WalWriterFailure) else _failure(phase, error)
                report[phase].update(status="failed", failure=failure)
        report["outcome"] = "no_failure_observed" if cold["status"] == live["status"] == "passed" else "error_observed"

    return _disposable_probe(WAL_READ_SCHEMA_VERSION, "s2w-sqlite-wal-probe-temp-", temp_dir, exercise,
                             cold_read=cold, live_snapshot=live)


def _iterations(value):
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("iterations must be an integer") from error
    if not 1 <= result <= MAX_ITERATIONS:
        raise argparse.ArgumentTypeError("iterations must be between 1 and 10000")
    return result


def main(argv=None):
    from skill2workflow.cli import main as run_command
    return run_command(["sqlite-lock-probe", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    sys.exit(main())
