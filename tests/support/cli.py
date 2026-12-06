"""Capture a public CLI invocation with the same arguments a process would receive."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

from skill2workflow.cli import main


class CliResult(NamedTuple):
    status: int
    stdout: str
    stderr: str

    def checked_stdout(self, case, status=0):
        case.assertEqual((self.status, self.stderr), (status, ""))
        return self.stdout

    def refusal(self, case, status=1):
        case.assertEqual((self.status, self.stdout), (status, ""))
        return self.stderr


def invoke_cli(*arguments, capture_usage=False):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            status = main([str(arg) for arg in arguments])
        except SystemExit as usage:
            if not capture_usage:
                raise
            status = usage.code
    return CliResult(status, out.getvalue(), err.getvalue())


def piped_cli(*arguments, raw=b"", tty=False, stream=None, capture_usage=False):
    """Supply a binary pipe with observable reads, including a simulated terminal."""
    stdin = SimpleNamespace(buffer=BytesIO(raw) if stream is None else stream, isatty=lambda: tty)
    with patch("sys.stdin", stdin):
        return invoke_cli(*arguments, capture_usage=capture_usage)
