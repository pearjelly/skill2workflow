import os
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

    def test_wall_clock_kills_and_reaps_silent_process(self):
        start = time.monotonic()
        with self.assertRaisesRegex(ValueError, "deadline"):
            with RPCProcess([sys.executable, "-I", "-c", "import time; time.sleep(10)"], timeout=.4) as peer:
                peer.exchange({"jsonrpc": "2.0", "id": 1, "method": "test"})
        self.assertLess(time.monotonic() - start, 3)
        self.assertIsNotNone(peer.process.returncode)
