"""Capture a public CLI invocation with the same arguments a process would receive."""
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import json
import signal
import subprocess
import sys
from io import BytesIO, StringIO
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

import skill2workflow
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


def checked_cli(case, *arguments, status=0):
    reply = invoke_cli(*arguments)
    case.assertEqual(reply.status, status, reply.stderr)
    return reply


def assert_service_report(case, operation, command, expected, *sdk_args, token=Path("/private/ingress.token"), **sdk_options):
    origin = "https://service.example"
    with patch("skill2workflow.cli." + operation, return_value=expected) as action:
        reply = invoke_cli(*command, "--service-url", origin, "--auth-token-file", token)
    case.assertEqual(json.loads(reply.checked_stdout(case)), expected)
    action.assert_called_once_with(origin, token, *sdk_args, **sdk_options)


class StateCommands:
    """Run real CLI commands against one workspace, with its selected storage option."""
    def __init__(self, case, directory, storage=None):
        self.case = case
        self.options = ["--state-dir", directory]
        if storage is not None:
            self.options.extend(["--storage", storage])

    def __call__(self, *arguments, status=0):
        return checked_cli(self.case, *arguments, *self.options, status=status)

    def document(self, *arguments):
        return json.loads(self(*arguments).stdout)


def piped_cli(*arguments, raw=b"", tty=False, stream=None, capture_usage=False):
    """Supply a binary pipe with observable reads, including a simulated terminal."""
    stdin = SimpleNamespace(buffer=BytesIO(raw) if stream is None else stream, isatty=lambda: tty)
    with patch("sys.stdin", stdin):
        return invoke_cli(*arguments, capture_usage=capture_usage)


def interrupted_write(case, cwd, argv, reached, message):
    """Interrupt the real CLI once its peer reaches the test's chosen commit boundary."""
    command = [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); "
               "from skill2workflow.cli import main; raise SystemExit(main())",
               str(Path(skill2workflow.__file__).resolve().parents[1]), *argv]
    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as client:
        try:
            case.assertTrue(reached.wait(6), message)
            client.send_signal(signal.SIGINT)
            stdout, stderr = client.communicate(timeout=6)
        finally:
            if client.poll() is None:
                client.kill()
    case.assertEqual((client.returncode, stdout), (130, ""), stderr)
    return stderr
