"""Launch the selected CLI on an OS-assigned port and qualify its actual HTTP responses."""
from contextlib import contextmanager, closing
from http.client import HTTPConnection
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
from threading import Thread


def command_environment(executable=None):
    environment = os.environ.copy()
    if executable is not None:
        environment.pop("PYTHONPATH", None)
        environment["PYTHONNOUSERSITE"] = "1"
        return [str(executable)], environment
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    return [sys.executable, "-m", "skill2workflow.cli"], environment


@contextmanager
def running_workspace(command, environment, directory, *, once=False):
    args = [*command, "ui", "--port", "0", *(["--once"] if once else [])]
    process = subprocess.Popen(args, cwd=directory, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
    replies = Queue()
    def read_endpoint():
        replies.put(process.stdout.readline(128))
    reader = Thread(target=read_endpoint, daemon=True)
    reader.start()
    try:
        try:
            line = replies.get(timeout=5)
        except Empty:
            raise RuntimeError("workspace did not announce a loopback address") from None
        match = re.fullmatch(r"http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})/web/\n", line)
        if match is None or int(match[1]) > 65535:
            raise RuntimeError("workspace did not announce its bound loopback address")
        yield int(match[1])
        if once and process.wait(timeout=5) != 0:
            raise RuntimeError("installed UI did not exit cleanly")
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(2)
        process.stdout.close()


def workspace_response(port, method, path, body=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"} if body is not None else {})
        response = connection.getresponse()
        return response.status, dict(response.headers), response.read()
