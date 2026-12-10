"""Bind outbound I/O to the current node deadline and durable cancellation signal."""
import threading
import time
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
from contextlib import contextmanager
from contextvars import ContextVar

_binding = ContextVar("workflow_io_window", default=None)
_lock = threading.Lock()
_waiters = {}


@contextmanager
def bind(keys, remaining, cancelled):
    deadline = None if remaining is None else time.monotonic() + remaining
    token = _binding.set((keys, deadline, cancelled))
    try:
        yield
    finally:
        _binding.reset(token)


def cancel(key):
    with _lock:
        futures = tuple(_waiters.get(key, ()))
    for future in futures:
        future.cancel()


def request(portal, action, method, url, headers, body, timeout, limit, sse_id):
    from ..connectors import ConnectorCancelled
    binding = _binding.get()
    if binding is None:
        return portal.call(action, method, url, headers, body, timeout, limit, sse_id)
    keys, deadline, cancelled = binding
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("workflow deadline elapsed")
    if cancelled():
        raise ConnectorCancelled("workflow cancelled")
    future = portal.start_task_soon(action, method, url, headers, body, timeout, limit, sse_id)
    with _lock:
        for key in keys:
            _waiters.setdefault(key, set()).add(future)
    try:
        while not future.done():
            if cancelled():
                future.cancel()
            try:
                return future.result(timeout=0.5)
            except FutureTimeout:
                # Remote workers persist cancellation without a process-local wakeup.
                continue
        return future.result()
    except CancelledError:
        raise ConnectorCancelled("workflow cancelled") from None
    finally:
        # An interrupted caller can leave the provider response outstanding.
        if not future.done():
            future.cancel()
        with _lock:
            for key in keys:
                _waiters[key].discard(future)
                if not _waiters[key]:
                    del _waiters[key]
