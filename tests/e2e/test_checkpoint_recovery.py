"""Kill an actual worker after external work starts, then reopen the same database."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic, sleep
from unittest import IsolatedAsyncioTestCase

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.engine.worker_pool import WorkerPool
from tests.test_engine_checkpoints import Effects, chain, effect

CHILD = """
import asyncio, sys, sqlite3, time
from pathlib import Path
from threading import Event
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.engine.worker_pool import WorkerPool
from tests.test_engine_checkpoints import Effects
class KillAtEffect(Effects):
    def execute_connector(self, node, **kwargs):
        with (Path(sys.argv[1]) / "effects").open("a") as log:
            log.write(node["id"] + chr(10))
        if node["id"] == "crash":
            if sys.argv[2] == "group":
                with sqlite3.connect(Path(sys.argv[1]) / "state.sqlite3") as db:
                    for _ in range(400):
                        if db.execute("select 1 from runs where status='completed'").fetchone():
                            break
                        time.sleep(.01)
            (Path(sys.argv[1]) / "effect-in-flight").touch()
            Event().wait()
        return super().execute_connector(node, **kwargs)
async def work():
    control = LocalControlPlane(Path(sys.argv[1]), storage="sqlite", execution_owner="old", connector_runtime=KillAtEffect())
    pool = WorkerPool(control, lease_seconds=1)
    await pool.start()
    await asyncio.sleep(8)
asyncio.run(work())
"""


def crash_at_effect(root, group):
    marker = root / "effect-in-flight"
    command = [sys.executable, "-c", CHILD, str(root), "group" if group else "chain"]
    with subprocess.Popen(command, env=os.environ.copy()) as child:
        try:
            deadline = monotonic() + 12
            while not marker.is_file():
                if child.poll() is not None or monotonic() >= deadline:
                    raise AssertionError("the child did not reach the blocked connector")
                sleep(0.01)
        finally:
            # A worker thread sending SIGKILL to its own process may briefly
            # continue running. Keep the effect blocked until the parent kills it.
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)
        return child.returncode


class WorkerCrashRecovery(IsolatedAsyncioTestCase):
    async def test_hard_exit_then_replay_idempotent_node_under_new_fence(self):
        await self.check_modes(group=False)

    async def test_hard_exit_in_parallel_child_reuses_successful_sibling(self):
        await self.check_modes(group=True)

    async def check_modes(self, group):
        from tests.test_dag_runner import dag
        for mode in ("idempotent", "unknown"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                runtime = Effects()
                control = LocalControlPlane(root, storage="sqlite", execution_owner="next", connector_runtime=runtime)
                if group:
                    flow = dag()
                    for n in flow["nodes"]:
                        if n["id"] == "right":
                            n["side_effect"] = mode
                    # Keep public DAG identities and map only the test runtime's effect labels.
                    flow = json.loads(json.dumps(flow).replace("left", "once").replace("right", "crash"))
                    flow["workflow"]["id"] = "flow"
                else:
                    flow = chain([effect("once"), effect("crash", side_effect=mode)])
                control.publish_workflow(flow)
                pool = WorkerPool(control, workers=1, lease_seconds=1)
                try:
                    request = {"workflow_id": "flow", "version": "1", "idempotency_key": "k"}
                    job = await pool.submit_trigger(request)
                    self.assertEqual(await asyncio.to_thread(crash_at_effect, root, group), -signal.SIGKILL)
                    self.assertCountEqual((root / "effects").read_text().splitlines(), ["once", "crash"])
                    checkpoint = control.get_run(job["run_id"])
                    if group:
                        children = [control.get_run(run_id) for run_id in checkpoint["execution"]["group"]["children"]]
                        checkpoint, = [child for child in children if child["current_node"] == "crash"]
                    self.assertEqual((checkpoint["status"], checkpoint["current_node"]), ("running", "crash"))
                    event = checkpoint["events"][-1]
                    self.assertEqual((event["type"], event["node_id"]), ("connector_started", "crash"))
                    await pool.start()
                    for _ in range(130):
                        settled = await pool.get(job["job_id"])
                        if settled["status"] in ("succeeded", "uncertain", "failed"):
                            break
                        await asyncio.sleep(0.02)
                    if mode == "idempotent":
                        self.assertEqual(settled["status"], "succeeded", settled)
                        self.assertEqual(runtime.calls, ["crash"])
                        self.assertEqual(control.lookup_trigger_receipt(request), settled["result"])
                    else:
                        self.assertEqual(settled["status"], "uncertain", settled)
                        self.assertEqual(runtime.calls, [])
                finally:
                    await pool.close()
