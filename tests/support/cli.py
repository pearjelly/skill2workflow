"""Capture a public CLI invocation with the same arguments a process would receive."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from typing import NamedTuple

from skill2workflow.cli import main


class CliResult(NamedTuple):
    status: int
    stdout: str
    stderr: str


def invoke_cli(*arguments):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main([str(arg) for arg in arguments])
    return CliResult(status, out.getvalue(), err.getvalue())
