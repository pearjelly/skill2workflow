"""Bounded newline-delimited JSON-RPC over a supervised local stdio process."""
import json
import math
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .._json_values import load_bounded_json


MAX_FRAME = 4 * 1024 * 1024


def _reaped_group_is_gone(process):
    # Darwin can deny signals while the group is in exit processing, before
    # the leader is waitable. Never wait indefinitely after a denied kill.
    try:
        process.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        return False
    # Reaping the leader does not establish that its descendants have exited.
    # Only probe the number after reaping: it can now be reused.
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


class RPCProcess:
    def __init__(self, command, timeout=10, *, live_fixture=False):
        if (not isinstance(command, (tuple, list)) or not command
                or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in command)):
            raise ValueError("RPC process requires a local command and arguments")
        if type(timeout) not in (int, float) or not .001 <= timeout <= 300:
            raise ValueError("invalid RPC process deadline")
        self.command = list(command)
        self.timeout = timeout
        self.live_fixture = live_fixture
        self.process = None
        self.directory = None
        self.buffer = bytearray()
        self.closed = False

    def __enter__(self):
        if os.name != "posix":
            raise ValueError("isolated local process transport requires POSIX resource and process-group controls")
        self.deadline = time.monotonic() + self.timeout
        self.directory = TemporaryDirectory(prefix="skill2workflow-rpc-")
        environment = {"PATH": os.defpath, "LANG": "C", "HOME": self.directory.name, "TMPDIR": self.directory.name}
        if self.live_fixture and os.environ.get("SKILL2WORKFLOW_LARK_TASK_LIVE") == "1":
            environment["SKILL2WORKFLOW_LARK_TASK_LIVE"] = "1"
        try:
            launch = [sys.executable, "-I", str(Path(__file__).with_name("_launch.py")),
                      str(max(1, math.ceil(self.timeout))), *self.command]
            self.process = subprocess.Popen(launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, close_fds=True, cwd=self.directory.name,
                                            env=environment, start_new_session=True, bufsize=0)
            for pipe in (self.process.stdin, self.process.stdout):
                os.set_blocking(pipe.fileno(), False)
        except BaseException:
            self.close()
            raise
        return self

    def _ready(self, pipe, event):
        remaining = self.deadline - time.monotonic()
        if remaining > 0:
            with selectors.DefaultSelector() as selector:
                selector.register(pipe, event)
                if selector.select(remaining):
                    return
        raise ValueError("RPC process exceeded its deadline")

    def _write(self, message):
        raw = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
        if len(raw) > MAX_FRAME:
            raise ValueError("RPC request exceeds the frame limit")
        data = memoryview(raw)
        pipe = self.process.stdin
        while data:
            self._ready(pipe, selectors.EVENT_WRITE)
            data = data[os.write(pipe.fileno(), data):]

    def _read(self):
        while True:
            index = self.buffer.find(b"\n")
            if index >= 0:
                line = bytes(self.buffer[:index])
                del self.buffer[:index + 1]
                value = load_bounded_json(line)
                if not isinstance(value, dict) or value.get("jsonrpc") != "2.0":
                    raise ValueError("invalid RPC envelope")
                return value
            if len(self.buffer) >= MAX_FRAME:
                raise ValueError("RPC response exceeds the frame limit")
            pipe = self.process.stdout
            self._ready(pipe, selectors.EVENT_READ)
            data = os.read(pipe.fileno(), min(MAX_FRAME - len(self.buffer), 65536))
            if not data:
                raise ValueError("RPC process closed the channel")
            self.buffer.extend(data)

    def exchange(self, message, expect_reply=True, *, callback=None):
        try:
            self._write(message)
            if not expect_reply:
                return None
            for _ in range(128):
                reply = self._read()
                if "method" in reply:
                    if "id" not in reply:  # MCP progress/log notices carry no authority.
                        continue
                    if callback is None:
                        raise ValueError("unexpected RPC callback")
                    self._write(callback(reply))
                    continue
                if (type(reply.get("id")) is not type(message.get("id")) or reply.get("id") != message.get("id")
                        or ("error" in reply) == ("result" in reply)):
                    raise ValueError("invalid RPC response")
                return reply
            raise ValueError("too many RPC messages")
        except (OSError, UnicodeError, RecursionError, json.JSONDecodeError):
            raise ValueError("RPC process returned an invalid response") from None

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.process is not None:
            # A child that exits before the response can still leave descendants.
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                if not _reaped_group_is_gone(self.process):
                    raise
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None

    def __exit__(self, *_):
        self.close()
