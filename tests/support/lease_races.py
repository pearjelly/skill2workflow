"""Coordinate real HTTP writes, scheduler lease changes and SQLite writer waits."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from threading import Event, get_ident
from time import time
from unittest.mock import patch

from skill2workflow import service


@contextmanager
def paused_request(send, url, body, token, *, before=None, writer=None):
    """Pause at body admission or a named store call on this request's server thread."""
    owner, name = before or (service, "read_request_body")
    original = getattr(owner, name)
    entered, release, attempting = Event(), Event(), Event()
    thread = None

    def pause(*args, **kwargs):
        nonlocal thread
        thread = get_ident()
        entered.set()
        if not release.wait(4):
            raise AssertionError(f"{name} barrier was not released")
        return original(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool, ExitStack() as stack:
        if writer is not None:
            stack.enter_context(trace_writer(writer, "_connection", lambda: thread, attempting))
        stack.enter_context(patch.object(owner, name, new=pause))
        pending = pool.submit(send, url, body, token=token)
        try:
            if not entered.wait(3):
                raise AssertionError(f"request did not reach {name}")
            yield pending, release, attempting
        finally:
            release.set()
        pending.result(timeout=5)


def trace_writer(store, method, worker_id, attempted, *, renewal=False):
    """Observe real lock acquisition only on the specified worker's connections."""
    connect = getattr(store, method)

    def trace(sql):
        statement = sql.strip().lower()
        if statement == "begin immediate" or (renewal and statement.startswith("update scheduler_leases")):
            attempted.set()

    @contextmanager
    def observed(*args, **kwargs):
        with connect(*args, **kwargs) as db:
            if get_ident() != worker_id():
                yield db
                return
            db.set_trace_callback(trace)
            try:
                yield db
            finally:
                db.set_trace_callback(None)

    return patch.object(store, method, new=observed)


def recover_generation(case, runtime):
    scheduler = runtime.scheduler
    scheduler.dispatcher.release()
    case.assertTrue(scheduler.dispatcher.try_acquire(now_epoch=time()))
    scheduler._recover_after_acquire()
    scheduler._mark_recovery_complete()


def request_behind_takeover(case, store, method, replacement, send, url, body, token):
    """Let the admitted writer reach BEGIN IMMEDIATE while the replacement owns the transaction."""
    connect = replacement.store._connection
    with paused_request(send, url, body, token, before=(store, method), writer=store) as (pending, release, attempted):
        @contextmanager
        def before_commit():
            with connect() as db:
                yield db
                release.set()
                case.assertTrue(attempted.wait(3), "request did not reach the contended writer")

        with patch.object(replacement.store, "_connection", new=before_commit):
            case.assertTrue(replacement.try_acquire(now_epoch=time() + 20))
    return pending.result()
