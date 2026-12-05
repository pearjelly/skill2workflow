#!/usr/bin/env python3
"""Run an advisory mixed-read/write SQLite probe using only disposable data."""

import argparse
import json
import re
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path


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


def probe(iterations=1000, temp_dir=None):
    """Return bounded observations, not a guarantee of SQLite safety."""

    if type(iterations) is not int or not 1 <= iterations <= MAX_ITERATIONS:
        raise ValueError("iterations must be between 1 and 10000")
    report = {
        "schema_version": SCHEMA_VERSION,
        "outcome": "probe_unavailable",
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_source_id": None,
        "iterations_per_worker": iterations,
        "readers": WORKERS_PER_MODE,
        "writers": WORKERS_PER_MODE,
        "reads_completed": 0,
        "writes_completed": 0,
        "integrity": "not_checked",
        "committed_writes_match": None,
        "failure": None,
    }
    stop = threading.Event()
    start = threading.Event()
    guard = threading.Lock()
    counts = {"read": 0, "write": 0}

    def record(operation, error):
        with guard:
            if report["failure"] is None:
                report["failure"] = _failure(operation, error)
        stop.set()

    def worker(database, operation):
        start.wait()
        for _ in range(iterations):
            if stop.is_set():
                return
            try:
                if operation == "read":
                    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
                        connection.execute("select value from counter").fetchone()
                else:
                    with closing(sqlite3.connect(database, timeout=5)) as connection:
                        with connection:
                            connection.execute("begin immediate")
                            connection.execute("update counter set value = value + 1")
                with guard:
                    counts[operation] += 1
            except Exception as error:
                record(operation, error)
                return

    try:
        with tempfile.TemporaryDirectory(prefix="s2w-sqlite-lock-probe-temp-", dir=temp_dir) as directory:
            database = Path(directory).absolute() / "probe.sqlite3"
            with closing(sqlite3.connect(database, timeout=5)) as connection:
                with connection:
                    connection.execute("create table counter (value integer not null)")
                    connection.execute("insert into counter values (0)")
                report["sqlite_source_id"] = _source_id(connection)
            threads = []
            try:
                for operation in ("read", "read", "write", "write"):
                    thread = threading.Thread(target=worker, args=(database, operation))
                    thread.start()
                    threads.append(thread)
            except Exception as error:
                record("start", error)
            finally:
                start.set()
                for thread in threads:
                    thread.join()
            report["reads_completed"] = counts["read"]
            report["writes_completed"] = counts["write"]
            try:
                with closing(sqlite3.connect(database, timeout=5)) as connection:
                    integrity = connection.execute("pragma integrity_check").fetchone()
                    actual = connection.execute("select value from counter").fetchone()
                report["integrity"] = "ok" if integrity and integrity[0] == "ok" else "failed"
                report["committed_writes_match"] = bool(actual and actual[0] == counts["write"])
                if report["integrity"] != "ok" or not report["committed_writes_match"]:
                    record("verify", ValueError("synthetic state mismatch"))
            except Exception as error:
                record("verify", error)
            expected = WORKERS_PER_MODE * iterations
            if report["failure"] is not None:
                report["outcome"] = "error_observed"
            elif counts["read"] == expected and counts["write"] == expected:
                report["outcome"] = "no_failure_observed"
            else:
                record("verify", ValueError("incomplete probe"))
                report["outcome"] = "probe_unavailable"
    except Exception as error:
        record("setup", error)
        report["outcome"] = "probe_unavailable"
    return report


class _WalWriterFailure(RuntimeError):
    def __init__(self, failure):
        super().__init__("disposable WAL writer failed")
        self.failure = failure


def _enable_wal(connection):
    if connection.execute("pragma journal_mode=wal").fetchone() != ("wal",):
        raise ValueError("disposable database does not support WAL")


def _wal_writer_process(database, operation, pipe):
    phase = "writer_setup"
    try:
        with closing(sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)) as connection:
            _enable_wal(connection)
            # Materialize the native WAL/index by ordinary SQLite access,
            # not by creating files or altering locking flags ourselves.
            connection.execute("select name from sqlite_master limit 1").fetchone()
            pipe.send(("ready", None))
            phase = "writer_commit"
            if pipe.poll(3 * _WAL_WAIT_SECONDS):
                args = pipe.recv()
                with connection:
                    payload = operation(connection, *args)
                pipe.send(("committed", payload))
                # Keep sidecars alive until the read process is finished.
                pipe.poll(3 * _WAL_WAIT_SECONDS)
    except (EOFError, BrokenPipeError):
        pass
    except Exception as error:
        try:
            pipe.send(("failed", _failure(phase, error)))
        except (EOFError, OSError):
            pass
    finally:
        pipe.close()


def _receive_wal_writer(pipe, expected):
    if not pipe.poll(_WAL_WAIT_SECONDS):
        raise TimeoutError("disposable WAL writer timed out")
    phase, payload = pipe.recv()
    if phase == "failed":
        raise _WalWriterFailure(payload)
    if phase != expected:
        raise ValueError("unexpected disposable WAL writer response")
    return payload


@contextmanager
def _wal_writer(database, operation):
    """Run one controlled write in a separate process on a disposable fixture."""
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_wal_writer_process, args=(database, operation, child), daemon=True)
    try:
        process.start()
        child.close()
        _receive_wal_writer(parent, "ready")

        def commit(*args):
            parent.send(args)
            return _receive_wal_writer(parent, "committed")

        yield commit
    finally:
        parent.close()
        child.close()
        if process.pid is not None:
            process.join(1)
            if process.is_alive():
                process.terminate()
                process.join(1)
            if process.is_alive():
                process.kill()
                process.join(1)
            if process.is_alive():
                raise RuntimeError("disposable WAL writer did not stop")
        process.close()


def _read_wal_counter(connection):
    return connection.execute("select value from counter").fetchone()


def _set_wal_counter(connection, value):
    connection.execute("update counter set value = ?", (value,))


def _open_wal_read_only(database):
    return closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=_WAL_WAIT_SECONDS))


def _read_cold_wal(database):
    with _open_wal_read_only(database) as reader:
        if _read_wal_counter(reader) != (1,):
            raise ValueError("unexpected cold WAL counter")


def _probe_live_wal(database, result):
    with _wal_writer(database, _set_wal_counter) as commit:
        with _open_wal_read_only(database) as reader:
            reader.execute("begin")
            original = _read_wal_counter(reader)
            commit(2)
            result["snapshot_stable"] = original == (1,) and _read_wal_counter(reader) == original
            reader.rollback()
        with _open_wal_read_only(database) as reader:
            result["fresh_read_sees_commit"] = _read_wal_counter(reader) == (2,)
            result["integrity"] = "ok" if reader.execute("pragma integrity_check").fetchone() == ("ok",) else "failed"
    if not result["snapshot_stable"] or not result["fresh_read_sees_commit"] or result["integrity"] != "ok":
        raise ValueError("disposable WAL snapshot mismatch")


def probe_wal_read(temp_dir=None):
    """Compare cold WAL access and a live cross-process read-only snapshot."""
    cold = {"status": "not_checked", "wal_present_before": None, "shm_present_before": None, "failure": None}
    live = {"status": "not_checked", "snapshot_stable": None, "fresh_read_sees_commit": None,
            "integrity": "not_checked", "failure": None}
    report = {"schema_version": WAL_READ_SCHEMA_VERSION, "outcome": "probe_unavailable",
              "python_version": ".".join(map(str, sys.version_info[:3])), "sqlite_version": sqlite3.sqlite_version,
              "sqlite_source_id": None, "cold_read": cold, "live_snapshot": live, "failure": None}
    try:
        with tempfile.TemporaryDirectory(prefix="s2w-sqlite-wal-probe-temp-", dir=temp_dir) as directory:
            root = Path(directory).absolute()
            cold_db, live_db = root / "cold.sqlite3", root / "live.sqlite3"
            for database in (cold_db, live_db):
                with closing(sqlite3.connect(database, timeout=_WAL_WAIT_SECONDS)) as connection, connection:
                    connection.execute("create table counter (value integer not null)")
                    connection.execute("insert into counter values (1)")
                    report["sqlite_source_id"] = _source_id(connection)
            with closing(sqlite3.connect(cold_db, timeout=_WAL_WAIT_SECONDS)) as connection:
                _enable_wal(connection)
            cold["wal_present_before"] = cold_db.with_name(cold_db.name + "-wal").is_file()
            cold["shm_present_before"] = cold_db.with_name(cold_db.name + "-shm").is_file()
            try:
                _read_cold_wal(cold_db)
                cold["status"] = "passed"
            except Exception as error:
                cold.update(status="failed", failure=_failure("cold_read", error))
            try:
                _probe_live_wal(live_db, live)
                live["status"] = "passed"
            except Exception as error:
                failure = error.failure if isinstance(error, _WalWriterFailure) else _failure("live_snapshot", error)
                live.update(status="failed", failure=failure)
        report["outcome"] = ("no_failure_observed" if cold["status"] == live["status"] == "passed"
                             else "error_observed")
    except Exception as error:
        report["failure"] = _failure("setup", error)
    return report


def _iterations(value):
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("iterations must be an integer") from error
    if not 1 <= result <= MAX_ITERATIONS:
        raise argparse.ArgumentTypeError("iterations must be between 1 and 10000")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe mixed SQLite read-only and write connections using temporary synthetic data.")
    parser.add_argument("--iterations", type=_iterations, help="Iterations per worker for the mixed-mode probe (default: 1000)")
    parser.add_argument("--wal-read", action="store_true", help="Compare cold WAL access and a live read-only snapshot")
    parser.add_argument("--temp-dir", help="existing writable parent directory for the disposable probe database")
    args = parser.parse_args(argv)
    if args.wal_read and args.iterations is not None:
        parser.error("--iterations cannot be used with --wal-read")
    report = (probe_wal_read(temp_dir=args.temp_dir) if args.wal_read
              else probe(args.iterations or 1000, temp_dir=args.temp_dir))
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if report["outcome"] == "no_failure_observed" else 1


if __name__ == "__main__":
    sys.exit(main())
