import os
import selectors
import signal
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow.adapters.process import RPCProcess
from skill2workflow.external_connectors import load_external_connector


class ProcessTests(TestCase):
    def test_clean_environment_and_authorized_lazy_credentials_only(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "fixture.py"
            target.write_text('''
import os
MANIFEST = {"id":"probe", "credential_contract":{"supports_handles":True, "targets":["header"]}}
def preflight(binding, context=None):
    return {"status":"valid","pid":os.getpid()}
def execute(binding, credential_provider=None, context=None):
    if context.get("read"):
        credential_provider.resolve(context["read"])
    return {"pid":os.getpid(),"has_secret":bool(os.getenv("PARENT_ONLY_PROBE"))}
''')
            with patch.dict(os.environ, {"PARENT_ONLY_PROBE": "hidden"}):
                fixture = load_external_connector(target)
                self.assertNotEqual(fixture.preflight({})["pid"], os.getpid())
                provider = Mock()
                provider.resolve.return_value = "per_call_value"
                args = {"credentials": [{"handle": "allowed", "target": "header"}]}
                out = fixture.executor(args, context={}, credential_provider=provider)
                self.assertFalse(out["has_secret"])
                self.assertNotEqual(out["pid"], os.getpid())
                provider.resolve.assert_not_called()
                fixture.executor(args, context={"read": "allowed"}, credential_provider=provider)
                provider.resolve.assert_called_once_with("allowed")
                with self.assertRaises(ValueError):
                    fixture.executor(args, context={"read": "other"}, credential_provider=provider)
                provider.resolve.assert_called_once_with("allowed")

    def test_close_reaps_a_child_that_has_already_closed_its_channel(self):
        with RPCProcess([sys.executable, "-I", "-c", "import os; os._exit(0)"]) as peer:
            peer._ready(peer.process.stdout, selectors.EVENT_READ)
            self.assertEqual(os.read(peer.process.stdout.fileno(), 1), b"")
        self.assertEqual(peer.process.returncode, 0)
        self.assertTrue(peer.process.stdout.closed)
        self.assertIsNone(peer.directory)

    def test_denied_live_leader_or_surviving_descendant_is_not_treated_as_gone(self):
        # Both peers close stdout. Only the second leader exits, leaving a
        # descendant in its session. The kernel can still see that group.
        killpg = os.killpg
        denied = PermissionError("group termination denied")

        def refuse_termination(pid, sig):
            if sig == signal.SIGKILL:
                raise denied
            return killpg(pid, sig)

        for fork in (False, True):
            script = "import os,time\n" + ("if os.fork(): os._exit(0)\n" if fork else "") + "os.close(1)\ntime.sleep(15)"
            with self.subTest(fork=fork), RPCProcess([sys.executable, "-I", "-c", script]) as peer:
                group = peer.process.pid
                peer._ready(peer.process.stdout, selectors.EVENT_READ)
                self.assertEqual(os.read(peer.process.stdout.fileno(), 1), b"")
                try:
                    with patch("os.killpg", side_effect=refuse_termination) as signals, self.assertRaises(PermissionError) as failed:
                        peer.close()
                    self.assertIs(failed.exception, denied)
                    expected = [(group, signal.SIGKILL)] + ([(group, 0)] if fork else [])
                    self.assertEqual([c.args for c in signals.call_args_list], expected)
                finally:
                    killpg(group, signal.SIGKILL)
                    peer.process.wait(timeout=2)
                    peer.process.stdin.close()
                    peer.process.stdout.close()
                    peer.directory.cleanup()

    def test_wall_clock_kills_and_reaps_silent_process(self):
        start = time.monotonic()
        with self.assertRaisesRegex(ValueError, "deadline"):
            with RPCProcess([sys.executable, "-I", "-c", "import time; time.sleep(10)"], timeout=.4) as peer:
                peer.exchange({"jsonrpc": "2.0", "id": 1, "method": "test"})
        self.assertLess(time.monotonic() - start, 3)
        self.assertIsNotNone(peer.process.returncode)
