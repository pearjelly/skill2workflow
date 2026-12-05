"""Quickstart's explicit input pipe must not change preview or admission semantics."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES


def invoke(root, *args, raw=b"", tty=False, stream=None):
    out, err = StringIO(), StringIO()
    stdin = SimpleNamespace(buffer=BytesIO(raw) if stream is None else stream, isatty=lambda: tty)
    with patch.object(cli.sys, "stdin", stdin), redirect_stdout(out), redirect_stderr(err):
        try:
            code = cli.main(["quickstart", "--root", str(root), *args])
        except SystemExit as exit_error:  # argparse usage refusal
            code = exit_error.code
    return code, out.getvalue(), err.getvalue()


class QuickstartStdinTests(TestCase):
    def test_pipe_and_file_previews_match_for_blocked_and_ready_input(self):
        with TemporaryDirectory() as tmp:
            root, source = Path(tmp) / "unused", Path(tmp) / "input.json"
            for raw, status in ((b"{}", 1), ('{"case_id":"非敏感示例"}'.encode(), 0)):
                source.write_bytes(raw)
                for fmt in ([], ["--format", "text"], ["--format", "text", "--execution-notes"]):
                    args = ["--example", "two-stage-http", "--dry-run", *fmt]
                    expected = invoke(root, *args, "--input", str(source))
                    self.assertEqual(expected[0], status)
                    self.assertEqual(expected[2], "")
                    self.assertEqual(invoke(root, *args, "--input-stdin", raw=raw), expected)
            self.assertFalse(root.exists())

    def test_only_an_explicit_stream_is_read_and_empty_object_counts_as_provided(self):
        class NeverRead:
            def read(self, size): raise AssertionError("unexpected read")
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "unused"
            self.assertFalse(json.loads(invoke(root, "--dry-run", stream=NeverRead())[1])["input"]["provided"])
            result = invoke(root, "--dry-run", "--input-stdin", raw=b"{}".ljust(MAX_TRIGGER_INPUT_BYTES))
            self.assertEqual(result[0], 0, result[2])
            self.assertTrue(json.loads(result[1])["input"]["provided"])
            self.assertEqual(invoke(root, "--input-stdin", "--input", "absent", stream=NeverRead())[0], 2)
            code, out, err = invoke(root, "--input-stdin", tty=True, stream=NeverRead())
            self.assertEqual((code, out), (1, ""))
            self.assertIn("quickstart --input-stdin", err)
            self.assertFalse(root.exists())

    def test_invalid_streams_never_initialize_or_echo_payload(self):
        expansion = b'{"x":[' + b'1e9,' * 100000 + b'0]}'
        for raw in (b"", b"null", b"[]", b'{"private-canary"', b'{"x":1,"x":2}',
                    b'{"x":NaN}', b'{"x":"\xff"}', b"{}".ljust(MAX_TRIGGER_INPUT_BYTES + 1), expansion):
            with self.subTest(length=len(raw), prefix=raw[:20]), TemporaryDirectory() as tmp:
                root = Path(tmp) / "unused"
                code, out, err = invoke(root, "--input-stdin", raw=raw)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.strip())
                self.assertNotIn("private-canary", err)
                self.assertFalse(root.exists())

    def test_interrupted_stream_returns_130_before_setup(self):
        class Interrupted:
            def read(self, size): raise KeyboardInterrupt()
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "unused"
            code, out, err = invoke(root, "--input-stdin", stream=Interrupted())
            self.assertEqual((code, out), (130, ""))
            self.assertIn("quickstart interrupted", err)
            self.assertFalse(root.exists())

    def test_initialization_persists_exact_input_and_stops_at_the_first_gate(self):
        with TemporaryDirectory() as tmp, patch("skill2workflow.connectors._open_http_request") as transport:
            root = Path(tmp) / "workspace"
            value = {"case_id": "private-canary"}
            code, out, err = invoke(root, "--example", "two-stage-http", "--port", "0", "--input-stdin",
                                    raw=json.dumps(value).encode())
            self.assertEqual((code, err), (0, ""))
            result = json.loads(out)
            self.assertEqual(result["run_status"], "waiting")
            self.assertNotIn("private-canary", out)
            state = LocalControlPlane(root / "state", storage="sqlite").get_run(result["run_id"])
            self.assertEqual(state["context"]["input"], value)
            transport.assert_not_called()
