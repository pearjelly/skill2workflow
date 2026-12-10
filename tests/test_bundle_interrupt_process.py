"""Interrupt a real standalone Bundle decision after its HTTP request is admitted."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.skill2workflow_testing.service import _timeout_state
from skill2workflow import storage as run_storage
from skill2workflow.bundles import create_workflow_bundle
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.parser import parse_skill_text
from tests.support.http import BlockingConnectorPeer


SKILL = Path(__file__).resolve().parents[1] / "examples/skills/two-stage-http/SKILL.md"


@skipUnless(os.name == "posix", "requires POSIX SIGINT delivery to the test child")
class BundleInterruptProcessTests(TestCase):
    def test_cooperative_and_hard_interrupts_preserve_the_decision_without_replay(self):
        for storage, stop in (("json", signal.SIGINT), ("sqlite", signal.SIGINT), ("sqlite", signal.SIGKILL)):
            with self.subTest(storage=storage, stop=stop), TemporaryDirectory() as tmp:
                root = Path(tmp)
                payload = root / "case.json"
                payload.write_text('{"case_id":"interrupt-test"}', encoding="utf-8")
                base = [sys.executable, "-m", "skill2workflow.cli"]
                env = dict(os.environ, PYTHONPATH=str(Path(run_storage.__file__).resolve().parents[1]))
                state = ["--state-dir", str(root / "state"), "--storage", storage]

                def command(*args, base=base, env=env, root=root, state=state):
                    return subprocess.run([*base, *args, *state], env=env, cwd=root, capture_output=True,
                                          text=True, timeout=8, check=True).stdout

                with BlockingConnectorPeer(b"{}", threaded=True, method="POST",
                                           hold_seconds=15, reply_on_timeout=True) as provider:
                    child = None
                    try:
                        source = SKILL.read_text(encoding="utf-8").replace(
                            "https://example.invalid", provider.url())
                        bundle = root / "test.s2w"
                        create_workflow_bundle(compile_ir_to_workflow(parse_skill_text(source)), bundle)
                        first = command("bundle-run", str(bundle), "--input", str(payload), "--summary", "--allow-side-effects")
                        review = root / "gate.json"
                        review.write_text(first, encoding="utf-8")
                        run_id = json.loads(first)["run_id"]
                        decide = ["resume", run_id, "--reviewed-bundle-summary", str(review)]
                        child = subprocess.Popen([*base, *decide, *state], env=env, cwd=root, text=True,
                                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        self.assertTrue(provider.entered.wait(8), "the first provider request never arrived")
                        self.assertEqual(json.loads(command("show", run_id, "--bundle-summary"))["status"], "running")
                        before = command(*decide, "--outcome-only")
                        self.assertEqual(json.loads(before)["status"], "recorded")
                        child.send_signal(stop)
                        try:
                            out, err = child.communicate(timeout=8)
                        except subprocess.TimeoutExpired as error:
                            hint = b"--outcome-only" in (error.stderr or b"")
                            try:
                                print(f"bundle decision stop timeout: {_timeout_state(child)} outcome_hint_written={hint}",
                                      file=sys.stderr, flush=True)
                            except (OSError, ValueError):
                                pass  # Preserve the original TimeoutExpired if the log sink closed.
                            raise
                        cooperative = stop == signal.SIGINT
                        self.assertEqual((child.returncode, out), (130 if cooperative else -stop, ""))
                        if cooperative:
                            self.assertIn("--outcome-only", err)
                        self.assertEqual(command(*decide, "--outcome-only"), before)
                        raw = run_storage.read_existing_run_state(root / "state", storage, run_id)
                        self.assertEqual(raw["status"], "interrupted" if cooperative else "running")
                        types = [event["type"] for event in raw["events"]]
                        self.assertEqual(types[-1], "run_interrupted" if cooperative else "connector_started")
                        self.assertEqual(types.count("run_interrupted"), int(cooperative))
                        self.assertNotIn("connector_completed", types)
                        self.assertEqual(provider.requests, ["/prepare"])
                    finally:
                        if child is not None and child.poll() is None:
                            child.kill()
                            child.communicate(timeout=5)
