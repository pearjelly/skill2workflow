"""A received archive can use the existing authenticated DSL release protocol."""
import hashlib
import json
from unittest.mock import patch

from tests.support.bundles import BundleCase
from skill2workflow import bundles, cli, service_client
from skill2workflow.control_plane import LocalControlPlane
from tests.test_approval_review import _invoke
from tests.test_draft_release_preflight import _candidate_checksum
from tests.test_http_json_admission import _runtime
from tests.test_http_request_preflight import _call, _example
from tests.test_service import _service_config


CHECK = "bundle-service-release-preflight"
TARGET = "bundle-service-release-target-review"
PUBLISH = "bundle-service-publish"
OFFLINE_FLAGS = ["--service-url", "https://service.invalid", "--auth-token-file", "unused"]


class BundleServiceReleaseTests(BundleCase):
    def test_fast_console_parser_and_reusable_parser_select_the_same_release_source(self):
        for prefix, source in (("service-workflow", "workflow"), ("authoring-service", "output_dir"),
                               ("bundle-service", "bundle")):
            for action in ("publish", "release-preflight", "release-target-review"):
                name = f"{prefix}-{action}"
                args = [name, "document", *OFFLINE_FLAGS]
                with self.subTest(command=name):
                    full = cli._command_parser().parse_args(args)
                    fast = cli._build_command_parser(name).parse_args(args)
                    self.assertEqual(vars(fast), vars(full))
                    self.assertEqual((fast.release_source, fast.release_action), (source, action))

    def test_review_then_publish_the_same_bundle_using_the_existing_service_contract(self):
        config = _service_config(self.root, http_allowed_origins=["https://allowed.invalid"])
        control = LocalControlPlane(config.state_dir, storage="sqlite")
        workflow = _example()
        _call(workflow)["connector"]["request"] = {"url": "https://allowed.invalid/check"}
        bundle = self.bundle(workflow, "review.s2w")
        archive_sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
        candidate_sha = _candidate_checksum(workflow)
        self.assertNotEqual(archive_sha, candidate_sha)
        input_file = self.root / "input.json"
        input_file.write_text('{"example":"private-value-canary"}', encoding="utf-8")
        with _runtime(config) as (host, port), patch.object(
            service_client, "_post_json", wraps=service_client._post_json,
        ) as post, patch("skill2workflow.connectors._open_http_request") as connector:
            args = [str(bundle), "--expected-bundle-sha256", archive_sha, "--service-url",
                    f"http://{host}:{port}", "--auth-token-file", str(config.auth_token_file)]

            def run(command, more=()):
                out = _invoke([command, *args, *more]).checked_stdout(self)
                self.assertNotIn("private-value-canary", out)
                return json.loads(out)

            self.assertTrue(run(CHECK)["document_valid"])
            self.assertEqual(post.call_args.args[3], {"workflow": workflow})
            report = run(CHECK, ["--http-request-checks", "--input", str(input_file)])
            self.assertTrue(report["preflight"]["ready"])
            self.assertEqual(report["candidate_checksum"], candidate_sha)
            self.assertEqual(post.call_args.args[3], {"workflow": workflow, "report_version": "0.2.0",
                                                     "input": {"example": "private-value-canary"}})
            self.assertEqual(run(TARGET)["target"]["state"], "new")
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(control.list_audit_events(), [])
            receipt = run(PUBLISH, ["--expected-candidate-checksum", candidate_sha])
            self.assertEqual(receipt["checksum"], candidate_sha)
            self.assertEqual(post.call_args.args[3], {"workflow": workflow, "expected_candidate_checksum": candidate_sha})
            self.assertEqual(run(TARGET)["target"], {"state": "idempotent", "published_checksum": candidate_sha})
            self.assertEqual(run(PUBLISH), receipt)
            self.assertEqual(post.call_args.args[3], {"workflow": workflow})
            self.assertEqual(len(control.list_workflows()), 1)
            events = [e for e in control.list_audit_events() if e["type"] == "workflow_published"]
            self.assertEqual(len(events), 1)
            self.assertEqual(control.list_runs(), [])
            connector.assert_not_called()

    def test_service_policy_can_block_a_locally_ready_bundle_without_writing_state(self):
        config = _service_config(self.root, http_allowed_origins=["https://allowed.invalid"])
        control = LocalControlPlane(config.state_dir, storage="sqlite")
        workflow = _example()
        _call(workflow)["connector"]["request"] = {"url": "https://other.invalid/check"}
        bundle = self.bundle(workflow, "review.s2w")
        opts = [str(bundle), "--http-request-checks", "--format", "text"]
        self.assertEqual(_invoke(["bundle-preflight", *opts])[0], 0)
        with _runtime(config) as (host, port):
            before = control.list_audit_events()
            text = _invoke([CHECK, *opts, "--service-url", f"http://{host}:{port}",
                                        "--auth-token-file", str(config.auth_token_file)]).checked_stdout(self, status=1)
            self.assertIn("BLOCKED", text)
            self.assertIn("service HTTP origin policy", text)
            self.assertNotIn("other.invalid", text)
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(control.list_audit_events(), before)

    def test_bad_archives_or_pins_stop_before_input_token_or_network(self):
        bundle = self.bundle(_example(), "private-name.s2w")
        with patch("skill2workflow.cli._load_json") as input_reader, \
                patch.object(service_client, "_post_json") as post, \
                patch.object(service_client, "read_service_bearer_token") as token:
            for corrupt in (False, True):
                if corrupt:
                    bundle.write_bytes(b"not a bundle")
                pin = hashlib.sha256(bundle.read_bytes()).hexdigest() if corrupt else "0" * 64
                for command in (CHECK, TARGET, PUBLISH):
                    options = ["--http-request-checks", "--input", "private-input"] if command == CHECK else []
                    with self.subTest(command=command, corrupt=corrupt):
                        err = _invoke([command, str(bundle), "--expected-bundle-sha256", pin,
                                                   *options, *OFFLINE_FLAGS]).refusal(self)
                        self.assertIn("verification failed" if corrupt else "does not match the reviewed archive", err)
                        self.assertNotIn("private-", err)
            bundles.create_workflow_bundle(_example(), bundle, overwrite=True)
            err = _invoke([PUBLISH, str(bundle), "--expected-candidate-checksum", "0" * 64, *OFFLINE_FLAGS]).refusal(self)
            self.assertIn("checksum does not match the reviewed draft", err)
            input_reader.assert_not_called()
            token.assert_not_called()
            post.assert_not_called()

    def test_review_uses_the_verified_read_even_if_the_path_is_replaced(self):
        bundle = self.root / "review.s2w"
        original = _example()
        changed = {**original, "workflow": {**original["workflow"], "description": "changed"}}
        bundles.create_workflow_bundle(original, bundle)
        pin = hashlib.sha256(bundle.read_bytes()).hexdigest()
        read = bundles._read_bundle_bytes

        def replace_after_read(path):
            raw = read(path)
            bundles.create_workflow_bundle(changed, bundle, overwrite=True)
            return raw

        with patch.object(bundles, "_read_bundle_bytes", side_effect=replace_after_read) as reader, \
                patch("skill2workflow.cli.post_workflow_release_target_review", return_value={}) as target:
            self.assertEqual(_invoke([TARGET, str(bundle), "--expected-bundle-sha256", pin, *OFFLINE_FLAGS])[0], 0)
            reader.assert_called_once_with(bundle)
            self.assertEqual(target.call_args.args[2], original)
        self.assertNotEqual(hashlib.sha256(bundle.read_bytes()).hexdigest(), pin)

    def test_valid_bundle_cannot_raise_the_existing_dsl_transport_limit(self):
        bundle = self.root / "large.s2w"
        workflow = _example()
        workflow["workflow"]["description"] = " " * service_client.MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES
        bundles.create_workflow_bundle(workflow, bundle)
        self.assertTrue(bundles.verify_workflow_bundle(bundle)["valid"])
        with patch.object(service_client, "_request_json", side_effect=AssertionError("unexpected transport")) as transport:
            for command in (CHECK, TARGET, PUBLISH):
                with self.subTest(command=command):
                    err = _invoke([command, str(bundle), *OFFLINE_FLAGS]).refusal(self)
                    self.assertIn("body is too large", err)
            transport.assert_not_called()
