"""Read and reap owned subprocesses against one monotonic budget."""

import os
import selectors
import signal
import subprocess
import time


def process_groups_available():
    return os.name == "posix" and callable(getattr(os, "killpg", None))


def stop_owned_group(process, reap_timeout, cleanup_error):
    """Only signal the group while its direct child still owns the PID."""
    try:
        pid = process.pid
        if type(pid) is not int or pid <= 1 or process.returncode is not None:
            raise cleanup_error()
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=reap_timeout)
    except BaseException:
        raise cleanup_error() from None


def remaining_budget(deadline, command, limit):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(command, limit)
    return remaining


def pipe_chunks(selector, streams, command, deadline, limit, *, chunk_size):
    """Yield (label, bytes) in readiness order until all supplied pipes close."""
    for label, stream in streams.items():
        selector.register(stream, selectors.EVENT_READ, label)
    open_streams = len(streams)
    while open_streams:
        ready = selector.select(remaining_budget(deadline, command, limit))
        if not ready:
            raise subprocess.TimeoutExpired(command, limit)
        for key, _ in ready:
            data = os.read(key.fileobj.fileno(), chunk_size)
            if data:
                yield key.data, data
            else:
                selector.unregister(key.fileobj)
                open_streams -= 1
