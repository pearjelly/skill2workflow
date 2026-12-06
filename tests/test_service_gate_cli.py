"""Exercise authenticated form votes and signals through the installed CLI surfaces."""
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.client import WorkflowClient
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.domain.api import Trigger
from tests.support.runtime import serving_address
from tests.test_approval_review import _invoke
from tests.test_dag_runner import dag
from tests.test_gate_forms import with_second_approver
from tests.test_service import _service_config


class ServiceGateCLITests(TestCase):
    def test_reopen_interrupted_checkpoint_and_poll_cli_job(self):
        from tests.test_engine_checkpoints import chain
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage="sqlite", execution_owner="previous")
            workflow = chain([{"id": "history", "type": "step", "title": "History"}])
            control.publish_workflow(workflow)
            with patch.object(control.executor, "_drive", side_effect=RuntimeError("worker stopped")), self.assertRaises(RuntimeError):
                control.executor.run(workflow, assigned_run_id="run_checkpoint")
            with serving_address(config) as (host, port):
                args = ["--service-url", f"http://{host}:{port}", "--auth-token-file", str(config.auth_token_file)]
                code, output, error = _invoke(["remote", "resume-from-checkpoint", "run_checkpoint", *args, "--wait-ms", "0"])
                self.assertEqual((code, error), (0, ""))
                job_id = json.loads(output)["job_id"]
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    code, output, error = _invoke(["remote", "job", job_id, *args])
                    self.assertEqual((code, error), (0, ""))
                    job = json.loads(output)
                    if job["status"] not in ("queued", "running"):
                        break
                    time.sleep(.01)
                self.assertEqual((job["operation"], job["result"]["status"]), ("checkpoint", "completed"))
                self.assertIn("run_checkpoint", {e["route"] for e in control.list_audit_events(event_type="ingress_authenticated")})

    def test_reviewed_form_votes_rejection_and_signal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = with_second_approver(_service_config(root), root)
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            workflow = dag()
            workflow["nodes"][2].update(type="human_gate", connector={"id": "manual", "kind": "manual"},
                                        form_schema={"type": "object", "properties": {"memo": {"type": "string"}},
                                                     "required": ["memo"]},
                                        quorum={"required": 2, "approvers": ["local-admin", "second"]})
            workflow["nodes"][3].update(type="step")
            workflow["nodes"][3].pop("connector")
            workflow["nodes"][4].update(type="wait_signal", signal="ready")
            control.publish_workflow(workflow)
            form = root / "memo.json"
            form.write_text('{"memo":"private-vote-answer"}')
            with serving_address(config) as (host, port):
                url = f"http://{host}:{port}"
                sdk = WorkflowClient(url, config.auth_token_file)
                def review(run_id, token, *, form_file=True):
                    args = ["remote", "approval-review", run_id, "--service-url", url, "--auth-token-file", str(token),
                            "--format", "json"]
                    if form_file:
                        args.extend(["--form-file", str(form)])
                    code, output, error = _invoke(args)
                    self.assertEqual((code, error), (0, ""))
                    self.assertNotIn("private-vote-answer", output)
                    return json.loads(output)

                for consent in (True, False):
                    rid = sdk.trigger("fan", "1", Trigger(), wait_ms=3000).run_id
                    default = review(rid, config.auth_token_file, form_file=False)
                    self.assertEqual(default["run"]["current_node"], "collect")
                    self.assertEqual(default["gate"]["node"]["id"], "left")
                    self.assertIn("approval-form.json", default["operator_commands"]["approve_run"])
                    first = review(rid, config.auth_token_file)
                    self.assertEqual(first["gate"]["votes_recorded"], 0)
                    self.assertEqual(first["gate"]["node"]["form_schema"]["required"], ["memo"])
                    approve = first["operator_commands"]["approve_run"][1:]
                    def outcome(args, status):
                        code, output, error = _invoke([*args, "--outcome-only"])
                        self.assertEqual((code, error), (0 if status == "recorded" else 1, ""))
                        result = json.loads(output)
                        self.assertEqual(result["status"], status)
                        self.assertNotIn("private-vote-answer", output)
                        return result
                    outcome(approve, "unconfirmed")
                    stale = approve.copy()
                    stale[stale.index("--expected-waiting-sequence")+1] = "999"
                    with control.store._connection() as db:
                        job_count = db.execute("select count(*) from worker_jobs").fetchone()[0]
                    self.assertEqual(_invoke(stale)[0], 1)
                    with control.store._connection() as db:
                        self.assertEqual(db.execute("select count(*) from worker_jobs").fetchone()[0], job_count)
                    code, output, error = _invoke(approve)
                    self.assertEqual((code, error), (0, ""))
                    self.assertEqual(json.loads(output)["votes_recorded"], 1)
                    outcome(approve, "recorded")
                    outcome([*approve, "--reject"], "different_decision")
                    next_review = review(rid, root / "second.token")
                    self.assertEqual(next_review["gate"]["votes_recorded"], 1)
                    op = "approve_run" if consent else "reject_run"
                    second = next_review["operator_commands"][op][1:]
                    outcome(second, "unconfirmed")
                    code, output, error = _invoke(second)
                    self.assertEqual((code, error), (0, ""))
                    self.assertIs(json.loads(output)["decision"], consent)
                    own = outcome(second, "recorded")
                    self.assertEqual(own["actor_id"], "second")
                    self.assertIs(own["recorded_approved"], consent)
                    self.assertGreater(own["vote_event_sequence"], outcome(approve, "recorded")["vote_event_sequence"])
                    ballots = control.list_audit_events(run_id=rid, event_type="gate_vote_recorded")
                    self.assertEqual([(e["actor_id"], e["approved"]) for e in ballots],
                                     [("local-admin", True), ("second", consent)])
                    self.assertNotIn("private-vote-answer", json.dumps(ballots))
                    if consent:
                        sequence = next(e["sequence"] for e in sdk.run(rid).events if e["type"] == "signal_waiting")
                        args = ["remote", "signal", rid, "--signal", "ready", "--payload-file", str(form),
                                "--service-url", url, "--auth-token-file", str(config.auth_token_file),
                                "--expected-waiting-sequence", str(sequence), "--wait-ms", "3000"]
                        code, output, error = _invoke(args)
                        self.assertEqual((code, error), (0, ""))
                        self.assertEqual(json.loads(output)["status"], "completed")
                        self.assertIn("run_signal", {e["route"] for e in control.list_audit_events(event_type="ingress_authenticated")})
                    else:
                        self.assertEqual(sdk.run(rid).run.status, "failed")
