"""Exercise installed-style clients against the native service and loopback gateway."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from skill2workflow.client import WorkflowClient
from skill2workflow.domain.resources import RUNS, SUPPORT
from skill2workflow.domain.api import Job, SkillCompile, Trigger, TriggerReceipt
from skill2workflow.service import RuntimeService
from tests.support.http import workspace_gateway
from tests.test_service import _approval_workflow, _service_config


class WorkspaceClientTests(TestCase):
    def test_gateway_uses_fixed_workspace_resources_and_bounded_identifiers(self):
        from skill2workflow.api.ui_gateway import gateway_operation
        votes = "/api/v1/runs/run_one/approval-votes/"
        self.assertEqual(gateway_operation("GET", votes + "1000000000"), "run_vote")
        for invalid in ("0", "01", "1000000001", "10000000000", "%31", "1/more"):
            self.assertIsNone(gateway_operation("GET", votes + invalid))
        self.assertEqual(gateway_operation("GET", "/api/v1/jobs/job_" + "a" * 32), "job_detail")
        for method, path in (("POST", "/api/v1/recurring-schedules/schedule_a/enable"),
                             ("POST", "/api/v1/triggers/workflow%2Fother/v1"),
                             ("PUT", "/api/v1/workflow-releases"), ("GET", "/api/v1/jobs/job_bad"),
                             ("POST", "/api/v1/runs/run_one/resume-from-checkpoint")):
            self.assertIsNone(gateway_operation(method, path))

    def test_sdk_to_gateway_approval_stream_and_job_lookup(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            runtime = RuntimeService(_service_config(root))
            ready = Event()
            service = Thread(target=runtime.serve, kwargs={"ready_callback": lambda _: ready.set()},
                             daemon=True)
            service.start()
            stack.callback(service.join, 5)
            stack.callback(runtime.begin_shutdown)
            self.assertTrue(ready.wait(5))
            origin = "http://127.0.0.1:" + str(runtime.server_address[1])
            token = root / "ingress.token"
            sdk = WorkflowClient(origin, token)
            self.assertEqual(sdk.access().role, "admin")
            self.assertEqual(sdk.read(RUNS).summary.total, 0)
            self.assertEqual(sdk.read(SUPPORT).service.storage, "sqlite")
            workflow = _approval_workflow()
            self.assertTrue(sdk.validate(workflow).valid)
            example = Path(__file__).resolve().parents[1] / "examples/skills/approval-flow/SKILL.md"
            compiled = sdk.compile(SkillCompile(skill_markdown=example.read_text()))
            self.assertTrue(sdk.validate(compiled.workflow).valid)
            graph = sdk.export_graph(workflow)
            graph["nodes"][0]["title"] = "Changed start"
            restored = sdk.import_graph(graph)
            self.assertEqual(restored["nodes"][0]["title"], "Changed start")
            self.assertEqual(restored["edges"], workflow["edges"])
            review = sdk.review_publication(workflow)
            self.assertEqual(sdk.publish(workflow, expected_candidate_checksum=review.candidate_checksum).checksum,
                             review.candidate_checksum)
            identity = workflow["workflow"]
            definition = sdk.topology(identity["id"], identity["version"])
            self.assertEqual(definition.entry, workflow["entry"])
            trigger = Trigger(input={}, idempotency_key="workspace_qualification")
            job = sdk.trigger(identity["id"], identity["version"], trigger)
            self.assertIsInstance(job, Job)
            self.assertEqual(sdk.job(job.job_id).run_id, job.run_id)
            receipt = sdk.trigger(identity["id"], identity["version"], trigger, wait_ms=3000)
            self.assertIsInstance(receipt, TriggerReceipt)
            detail = sdk.run(receipt.run_id)
            last = detail.events[-1]["sequence"]

            port = stack.enter_context(workspace_gateway(service_url=origin, token_file=token, once=False))
            proxy_origin = f"http://127.0.0.1:{port}"
            start = Request(proxy_origin + "/api/v1/triggers/" + identity["id"] + "/" + identity["version"],
                            b"{}", {"Content-Type": "application/json", "Idempotency-Key": "gateway-header"})
            job_ids = []
            for _ in range(2):
                with urlopen(start, timeout=5) as accepted:
                    self.assertEqual(accepted.status, 202)
                    queued = json.load(accepted)
                    self.assertEqual(accepted.headers["Location"], "/api/v1/jobs/" + queued["job_id"])
                with urlopen(proxy_origin + accepted.headers["Location"], timeout=5) as status:
                    self.assertEqual(json.load(status)["run_id"], queued["run_id"])
                job_ids.append(queued["job_id"])
            self.assertEqual(job_ids[0], job_ids[1])
            endpoint = proxy_origin + "/api/v1/runs/" + receipt.run_id
            headers = {"Content-Type": "application/json", "Origin": proxy_origin}
            body = json.dumps({"approved": True, "expected_waiting_sequence": last}).encode()
            with urlopen(Request(endpoint + "/resume?wait_ms=3000", body, headers), timeout=5) as response:
                self.assertEqual(json.load(response)["status"], "completed")
            with urlopen(Request(endpoint + "/events/stream", headers={"Last-Event-ID": str(last)}), timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                text = response.read().decode()
            entries = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
            self.assertEqual(entries[0]["sequence"], last + 1)
            self.assertEqual(entries[-1]["event"]["type"], "run_completed")
            self.assertNotIn(token.read_text().strip(), text)
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(endpoint + "/events/stream", headers={"Origin": "https://unrelated.invalid"}), timeout=3)
            denied.exception.close()
            self.assertEqual(denied.exception.code, 403)
            waiting = sdk.trigger(identity["id"], identity["version"], Trigger(), wait_ms=3000)
            cancelled = sdk.cancel(waiting.run_id)
            self.assertEqual(cancelled.run_id, waiting.run_id)
            self.assertEqual(cancelled.status, "cancelled")
