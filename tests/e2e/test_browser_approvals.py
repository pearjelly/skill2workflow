"""Authenticated browsers review, approve and cancel real parent runs."""
import json
import math
import os
import subprocess
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, skipUnless

from skill2workflow.service import RuntimeService
from skill2workflow.schedules import RecurringScheduleDispatcher
from tests.test_recurring_schedules import _recurring_definition
from tests.support.http import workspace_gateway
from tests.test_dag_runner import dag
from tests.test_service import _service_config


class BrowserApprovalTests(TestCase):
    @skipUnless(os.environ.get("SKILL2WORKFLOW_PLAYWRIGHT_MODULE"), "requires the installed Chromium browser suite")
    def test_two_approvers_resolve_nested_gate_through_parent_workspace(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            config = _service_config(root)
            first, next_owner = (RecurringScheduleDispatcher(config.state_dir, owner_id=owner, lease_seconds=5)
                                 for owner in ("former", "replacement"))
            for dispatcher in (first, next_owner):
                stack.callback(dispatcher.store._connections.close)
                stack.callback(dispatcher.control_plane.close)
            store = next_owner.store
            store.add(_recurring_definition())
            self.assertTrue(first.try_acquire(now_epoch=1000))
            claim, = first.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
            self.assertTrue(next_owner.try_acquire(now_epoch=1007))
            self.assertEqual(next_owner.recover_stale_claims(now_epoch=1007), 1)
            store.set_enabled(claim["schedule_id"], False)
            next_owner.release()
            keys = []
            actors = {"alice": "approver", "bob": "approver", "viewer": "viewer", "operator": "operator"}
            for actor, role in actors.items():
                token = root / actor
                token.write_text((actor + "-") * 12)
                token.chmod(0o600)
                keys.append(dict(role=role, actor_id=actor, tenant_id="default", token_file=str(token)))
            access = root / "access.json"
            access.write_text(json.dumps({"keys": keys}))
            access.chmod(0o600)
            runtime = RuntimeService(replace(config, access_file=access))
            ready = Event()
            service = Thread(target=runtime.serve, kwargs={"ready_callback": lambda _: ready.set()}, daemon=True)
            service.start()
            stack.callback(service.join, 5)
            stack.callback(runtime.begin_shutdown)
            self.assertTrue(ready.wait(5))
            fixture = dag()
            for node in fixture["nodes"]:
                if node["id"] in ("left", "right"):
                    node.pop("connector")
                    node["type"] = "step"
                if node["id"] == "left":
                    node.update(type="human_gate", title="Review nested request",
                                quorum={"approvers": ["alice", "bob"], "required": 2},
                                form_schema={"type": "object", "properties": {
                                    "ticket": {"type": "string"}, "amount": {"type": "integer"},
                                    "empty_text": {"type": "string"}, "untouched": {"type": "string"},
                                    "optional": {"type": "null"}, "accepted": {"type": "boolean"},
                                    "items": {"type": "array", "items": {"type": "object", "properties": {
                                        "units": {"type": "integer"}, "meta": {"type": "object"}},
                                        "required": ["units"]}}},
                                    "required": ["ticket", "amount", "items", "accepted", "optional"]})
            # A pinned early event must survive a terminal detail window that no longer contains it.
            join = next(n for n in fixture["nodes"] if n["id"] == "join")
            next_edge = next(e for e in fixture["edges"] if e["from"] == "join")
            join["on_success"] = next_edge["to"] = "tail0"
            for i in range(55):
                node, target = f"tail{i}", f"tail{i+1}" if i < 54 else "end"
                fixture["nodes"].append(dict(id=node, title=node, type="step", on_success=target))
                fixture["edges"].append({"id": node + "_next", "from": node, "to": target})
            runtime.control_plane.publish_workflow(fixture)
            run = runtime.control_plane.run_published_workflow("fan", "1")
            self.assertEqual((run["status"], run["current_node"]), ("waiting", "collect"))
            origin = "http://127.0.0.1:" + str(runtime._server.server_port)
            ports = [stack.enter_context(workspace_gateway(service_url=origin, token_file=root / actor, once=False))
                     for actor in actors]
            ports.append(stack.enter_context(workspace_gateway(service_url=origin, token_file=root / "ingress.token", once=False)))
            other = runtime.control_plane.run_published_workflow("fan", "1")
            subprocess.run(["node", str(Path(__file__).with_suffix(".mjs")), run["run_id"], other["run_id"], *map(str, ports)],
                           cwd=root, check=True, timeout=60)
            reviewed = store.get_dispatch_review(claim["dispatch_id"])
            self.assertEqual((reviewed["outcome"], reviewed["status"]), ("effect_not_observed", "uncertain"))
            state = runtime.control_plane.get_run(run["run_id"])
            self.assertEqual(state["status"], "completed")
            self.assertEqual(runtime.control_plane.get_run(other["run_id"])["status"], "cancelled")
            votes = next(iter(state["execution"]["gate_votes"].values()))["votes"]
            self.assertEqual(set(votes), {"alice", "bob"})
            for vote in votes.values():
                self.assertTrue(vote["approved"])
                form = vote["form"]
                self.assertIs(type(form["amount"]), int)
                self.assertEqual(form["amount"], 9007199254740993)
                self.assertEqual(form["items"], [{"units": 2, "meta": {"confirmed": True}}])
                self.assertIs(form["optional"], None)
                self.assertIs(form["accepted"], False)
                self.assertNotIn("untouched", form)
            self.assertEqual(votes["alice"]["form"]["empty_text"], "")
            self.assertEqual(math.copysign(1, votes["bob"]["form"]["extra"]), -1)
