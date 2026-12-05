"""Local draft preflight accepts a one-off input stream without changing other commands."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json
import subprocess
import sys

from skill2workflow import cli
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES


WORKFLOW = Path(__file__).resolve().parents[1] / "examples/workflows/two-stage-http.workflow.json"


def invoke(args, raw=b"", *, tty=False, stream=None):
    stdout, stderr = StringIO(), StringIO()
    stdin = SimpleNamespace(buffer=BytesIO(raw) if stream is None else stream, isatty=lambda: tty)
    with patch.object(cli.sys, "stdin", stdin), redirect_stdout(stdout), redirect_stderr(stderr):
        code = cli.main(["preflight", str(WORKFLOW), *args])
    return code, stdout.getvalue(), stderr.getvalue()


class PreflightStdinTests(TestCase):
    def test_all_local_profiles_match_file_input_byte_for_byte(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "inputs.json"
            for raw in ('{"case_id":"演示-001"}'.encode(), b'{}'):
                source.write_bytes(raw)
                for profile in ([], ["--http-mapping-checks"], ["--http-request-checks"]):
                    for fmt in ("json", "text"):
                        args = [*profile, "--format", fmt]
                        expected = invoke(["--input", str(source), *args])
                        self.assertEqual(expected[0], int(raw == b'{}'))
                        self.assertEqual(expected[2], "")
                        self.assertEqual(invoke(["--input-stdin", *args], raw), expected)
            self.assertEqual(list(Path(directory).iterdir()), [source])

    def test_real_pipe_is_distinct_from_a_regular_file_named_dash(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            dash = root / "-"
            dash.write_bytes(b"{}")
            # Pin the child to the same source/installed module as this test,
            # then run in a clean operator directory using an actual OS pipe.
            command = [sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0,sys.argv.pop(1)); "
                       "from skill2workflow.cli import main; sys.exit(main())",
                       str(Path(cli.__file__).resolve().parents[1]), "preflight", str(WORKFLOW), "--http-request-checks"]
            raw = b'{"case_id":"synthetic-001"}'
            for args, ready in ((["--input", "-"], False), (["--input-stdin"], True), ([], False)):
                result = subprocess.run(command + args, input=raw, capture_output=True, cwd=root, timeout=10)
                self.assertEqual(result.returncode, 0 if ready else 1)
                self.assertEqual(result.stderr, b"")
                self.assertIs(json.loads(result.stdout)["ready"], ready)
                self.assertNotIn(b"synthetic-001", result.stdout)
            self.assertEqual(list(root.iterdir()), [dash])
            self.assertEqual(dash.read_bytes(), b"{}")

    def test_an_explicit_empty_object_is_provided_but_no_input_is_not(self):
        class NeverRead:
            def read(self, size): raise AssertionError("stdin read without opt-in")
        self.assertFalse(json.loads(invoke([], stream=NeverRead())[1])["input"]["provided"])
        self.assertTrue(json.loads(invoke(["--input-stdin"], b'{}')[1])["input"]["provided"])
        with self.assertRaises(SystemExit) as conflict:
            invoke(["--input", "unused", "--input-stdin"], stream=NeverRead())
        self.assertEqual(conflict.exception.code, 2)
        code, out, err = invoke(["--input-stdin"], tty=True, stream=NeverRead())
        self.assertEqual((code, out), (1, ""))
        self.assertIn("pipe or redirect", err)

    def test_stdin_refuses_invalid_sources_without_an_input_value_or_report(self):
        for raw in (b"", b"   ", b'null', b'[]', b'{"x":"private-canary"', b'{"x":1,"x":2}',
                    b'{"x":NaN}', b'{"x":1e1000}', b'{"x":"\xff"}', b'{}{}'):
            with self.subTest(raw=raw):
                code, out, err = invoke(["--input-stdin"], raw)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.strip())
                self.assertNotIn("private-canary", err)
                self.assertNotIn("Traceback", err)

    def test_short_reads_preserve_utf8_and_raw_size_is_byte_bounded(self):
        class ShortReads(BytesIO):
            def read(self, size):
                if not 0 < size <= 65536:
                    raise AssertionError("unbounded read")
                return super().read(min(size, 16383))
        # Split a multibyte character across two reads.
        prefix = b'{"case_id":"'
        raw = b' ' * (16382 - len(prefix)) + prefix + '客'.encode() + b'"}'
        exact = raw.ljust(MAX_TRIGGER_INPUT_BYTES)
        self.assertEqual(invoke(["--input-stdin"], stream=ShortReads(exact))[0], 0)
        stream = ShortReads(exact + b' surplus')
        code, out, err = invoke(["--input-stdin"], stream=stream)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(str(MAX_TRIGGER_INPUT_BYTES), err)
        self.assertEqual(stream.tell(), MAX_TRIGGER_INPUT_BYTES + 1)

    def test_interrupt_while_reading_produces_no_report(self):
        class Interrupted:
            def read(self, size): raise KeyboardInterrupt()
        code, out, err = invoke(["--input-stdin"], stream=Interrupted())
        self.assertEqual((code, out), (130, ""))
        self.assertIn("interrupted", err)
