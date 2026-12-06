"""Keep portable review and local consumption bound to one archive digest."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundles
from tests.test_approval_review import _invoke


FIXTURES = Path(__file__).resolve().parents[1] / "examples/workflows"
FLAG = "--expected-bundle-sha256"


def bundle_summary_state():
    return {"run_id": "run_demo", "workflow_id": "example", "workflow_version": "1", "status": "waiting",
            "current_node": "gate", "events": [], "node_results": {}, "context": {"bundle_run": {
                "bundle_verified": True, "side_effects_authorized": False, "bundle_sha256": "a" * 64,
                "private": "private-value",
            }}}


class ReviewedBundleTests(TestCase):
    def test_show_bundle_summary_tracks_the_same_run_without_exposing_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "approval.s2w"
            source = FIXTURES / "approval-flow.workflow.json"
            input_path = root / "input.json"
            input_path.write_text('{"request": "handoff-input-canary"}', encoding="utf-8")
            for storage, consent in (("json", []), ("sqlite", ["--allow-side-effects"])):
                with self.subTest(storage=storage):
                    bundles.create_workflow_bundle(json.loads(source.read_bytes()), bundle)
                    args = ["--storage", storage, "--state-dir", str(root / storage)]
                    code, out, err = _invoke(["bundle-run", str(bundle), *args, *consent,
                                              "--input", str(input_path), "--summary"])
                    self.assertEqual((code, err), (0, ""))
                    initial = json.loads(out)
                    self.assertEqual(initial["status"], "waiting")
                    bundle.unlink()  # Review uses the saved run, not a second archive read.
                    run_id = initial["run_id"]
                    show = ["show", run_id, *args]
                    review = [*show, "--bundle-summary"]
                    with patch("skill2workflow.cli.LocalExecutor", side_effect=AssertionError("not a read")):
                        self.assertEqual(_invoke(review), (0, out, ""))
                    self.assertIn("handoff-input-canary", _invoke(show)[1])
                    self.assertNotIn("handoff-input-canary", out)

                    self.assertEqual(_invoke(["resume", run_id, *args])[0], 0)
                    code, out, err = _invoke(review)
                    self.assertEqual((code, err), (0, ""))
                    latest = json.loads(out)
                    self.assertEqual((latest["run_id"], latest["bundle_run"]), (run_id, initial["bundle_run"]))
                    self.assertEqual(latest["status"], "completed")
                    self.assertGreater(latest["event_count"], initial["event_count"])
                    raw_state = json.loads(_invoke(show)[1])
                    self.assertEqual(latest["current_node"], raw_state["current_node"])
                    self.assertEqual(latest["node_result_count"], len(raw_state["node_results"]))
                    self.assertNotIn("handoff-input-canary", out)

    def test_bundle_summary_limits_saved_identity_and_does_not_copy_private_input(self):
        from skill2workflow.bundle_runs import bundle_run_summary
        state = bundle_summary_state()
        self.assertNotIn("private-value", json.dumps(bundle_run_summary(state)))
        for key, wrong in (("run_id", "bad/id"), ("status", "other"), ("workflow_version", "")):
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "^bundle run summary metadata is unavailable$"):
                bundle_run_summary({**state, key: wrong})

    def test_show_bundle_summary_refuses_missing_workspace_and_non_bundle_runs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for storage in ("json", "sqlite"):
                with self.subTest(storage=storage):
                    state_dir = root / storage
                    args = ["--state-dir", str(state_dir), "--storage", storage]
                    for selector in ("run_missing", "not-a-run"):
                        code, out, err = _invoke(["show", selector, "--bundle-summary", *args])
                        self.assertEqual((code, out), (1, ""))
                        self.assertNotIn(str(root), err)
                        self.assertFalse(state_dir.exists())
                    code, out, err = _invoke(["run", str(FIXTURES / "approval-flow.workflow.json"), *args])
                    self.assertEqual((code, err), (0, ""))
                    selector = json.loads(out)["run_id"]
                    self.assertEqual(_invoke(["show", selector, "--bundle-summary", *args]),
                                     (1, "", "bundle run summary metadata is unavailable\n"))

    def test_show_bundle_summary_rejects_invalid_stored_evidence_without_echo(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "approval.s2w"
            bundles.create_workflow_bundle(json.loads((FIXTURES / "approval-flow.workflow.json").read_bytes()), bundle)
            for storage in ("json", "sqlite"):
                directory = root / storage
                args = ["--state-dir", str(directory), "--storage", storage]
                state = json.loads(_invoke(["bundle-run", str(bundle), *args])[1])
                selector = state["run_id"]
                evidence = state["context"]["bundle_run"]
                for section, key, value in (
                    (state, "run_id", "run_someone_else"),
                    (state, "workflow_version", {"private-metadata-canary": True}),
                    (state, "status", "private-status-canary"), (state, "events", {}),
                    (evidence, "bundle_sha256", "private-digest-canary"),
                    (evidence, "side_effects_authorized", "false"), (evidence, "bundle_verified", 1),
                ):
                    with self.subTest(storage=storage, key=key):
                        previous, section[key] = section[key], value
                        raw = json.dumps(state)
                        with closing(sqlite3.connect(directory / "state.sqlite3")) as db, db:
                            # Install a pre-journal document to exercise its own bundle metadata admission.
                            db.execute("delete from run_checkpoint_changes where run_id=?", (selector,))
                            db.execute("update runs set state_json = ? where run_id = ?", (raw, selector))
                        error = ("local run state is unavailable" if key == "run_id"
                                 else "bundle run summary metadata is unavailable")
                        self.assertEqual(_invoke(["show", selector, "--bundle-summary", *args]), (1, "", error + "\n"))
                        section[key] = previous

    def test_show_bundle_summary_enforces_the_store_read_limit_before_decoding(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "approval.s2w"
            bundles.create_workflow_bundle(json.loads((FIXTURES / "approval-flow.workflow.json").read_bytes()), bundle)
            for storage in ("json", "sqlite"):
                with self.subTest(storage=storage):
                    args = ["--state-dir", str(root / storage), "--storage", storage]
                    selector = json.loads(_invoke(["bundle-run", str(bundle), *args, "--summary"])[1])["run_id"]
                    with patch("skill2workflow.storage.MAX_SQLITE_RUN_STATE_BYTES", 16), \
                            patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=AssertionError("unexpected decode")):
                        self.assertEqual(_invoke(["show", selector, "--bundle-summary", *args]),
                                         (1, "", "local run state is unavailable\n"))

    def test_reviewed_archive_can_be_preflighted_published_and_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "approval.s2w"
            workflow = json.loads((FIXTURES / "approval-flow.workflow.json").read_bytes())
            bundles.create_workflow_bundle(workflow, bundle)
            digest = json.loads(_invoke(["bundle-verify", str(bundle)])[1])["bundle_sha256"]
            pin = [FLAG, digest]
            command = ["bundle-preflight", str(bundle), "--http-request-checks"]
            self.assertEqual(_invoke(command + pin), _invoke(command))
            for action, extra in (("bundle-publish", []), ("bundle-run", ["--summary"])):
                code, out, err = _invoke([action, str(bundle), *pin, "--state-dir", str(root / action), *extra])
                self.assertEqual((code, err), (0, ""))
                if action == "bundle-run":
                    self.assertEqual(json.loads(out)["bundle_run"]["bundle_sha256"], digest)
                    self.assertEqual(json.loads(out)["status"], "waiting")

    def test_other_valid_revision_is_refused_before_input_state_or_execution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "review.s2w"
            workflow = json.loads((FIXTURES / "approval-flow.workflow.json").read_bytes())
            bundles.create_workflow_bundle(workflow, bundle)
            reviewed = bundles.verify_workflow_bundle(bundle)["bundle_sha256"]
            workflow["workflow"]["description"] = "Revised wording"
            bundles.create_workflow_bundle(workflow, bundle, overwrite=True)
            current = bundles.verify_workflow_bundle(bundle)
            self.assertTrue(current["valid"])
            self.assertNotEqual(current["bundle_sha256"], reviewed)
            for expected in (reviewed, current["workflow"]["sha256"]):
                for action, args in (
                    ("bundle-preflight", ["--http-request-checks", "--input-stdin"]),
                    ("bundle-publish", ["--state-dir", str(root / "publish")]),
                    ("bundle-run", ["--allow-side-effects", "--input", str(root / "absent"), "--state-dir", str(root / "run")]),
                ):
                    with self.subTest(action=action), patch("skill2workflow.cli._read_local_input_stdin") as stream:
                        code, out, err = _invoke([action, str(bundle), FLAG, expected, *args])
                        self.assertEqual((code, out, err.strip()), (1, "", "workflow bundle does not match the reviewed archive SHA-256"))
                        stream.assert_not_called()
            self.assertEqual(list(root.iterdir()), [bundle])

    def test_invalid_pin_is_refused_without_opening_the_archive_or_echoing_the_value(self):
        for value in ("", "a"*63, "A"*64, "a"*64+"\n", "private-value"):
            with self.subTest(value=value), patch.object(bundles, "_read_bundle_bytes") as reader:
                code, out, err = _invoke(["bundle-preflight", "unused.s2w", FLAG, value])
                self.assertEqual((code, out, err.strip()), (1, "", "expected bundle SHA-256 must be 64 lowercase hexadecimal characters"))
                reader.assert_not_called()

    def test_matching_digest_does_not_bypass_verification_or_side_effect_consent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "review.s2w"
            bundle.write_bytes(b"not a workflow bundle")
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
            self.assertEqual(_invoke(["bundle-publish", str(bundle), FLAG, digest, "--state-dir", str(root / "publish")]),
                             (1, "", "workflow bundle verification failed\n"))
            workflow = json.loads((FIXTURES / "operations-analysis.workflow.json").read_bytes())
            bundles.create_workflow_bundle(workflow, bundle, overwrite=True)
            digest = bundles.verify_workflow_bundle(bundle)["bundle_sha256"]
            code, out, err = _invoke(["bundle-preflight", str(bundle), FLAG, digest, "--http-request-checks"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["http_requests"][0]["status"], "configured")
            with patch.object(bundles, "_read_bundle_bytes", wraps=bundles._read_bundle_bytes) as reader:
                code, out, err = _invoke(["bundle-run", str(bundle), FLAG, digest,
                                         "--format", "json", "--state-dir", str(root / "run")])
                reader.assert_called_once_with(bundle)
            self.assertEqual((code, err), (1, ""))
            self.assertEqual(json.loads(out)["reason"]["code"], "side_effect_consent_required")
            self.assertEqual(list(root.iterdir()), [bundle])
