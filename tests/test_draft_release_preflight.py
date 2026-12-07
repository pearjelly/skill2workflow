import copy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundles
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.preflight import build_workflow_preflight, build_workflow_release_request_preflight
from skill2workflow.service_client import (
    ServiceActionError, post_workflow_release, post_workflow_release_preflight, post_workflow_release_target_review,
)
from tests.test_http_request_preflight import _call, _example
from tests.support.runtime import serving_address as _runtime
from tests.test_service import AUTH_TOKEN, _post_json, _service_config
from tests.support.cli import invoke_cli


def _invoke(arguments):
    status, output, errors = invoke_cli(*arguments)
    return status, output, errors





REPORT_VERSION = 'skill2workflow-workflow-release-preflight-0.2.0'


def _candidate_checksum(workflow):
    candidate = {**workflow, 'workflow': {**workflow['workflow'], 'status': 'published'}}
    wire = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(wire).hexdigest()


class DraftReleasePreflightTests(TestCase):
    def test_request_preflight_bounds_the_complete_response_once(self):
        workflow = _example()
        for status in ("draft", "published", "deprecated"):
            workflow["workflow"]["status"] = status
            with self.subTest(status=status), patch("skill2workflow.review_ir.json.dumps", wraps=json.dumps) as encode:
                response = build_workflow_release_request_preflight(workflow)
                self.assertEqual(response["preflight"]["workflow"]["status"], "draft")
                self.assertEqual(response["candidate_checksum"], _candidate_checksum(workflow))
                measured = [call for call in encode.call_args_list if call.kwargs.get("indent") == 2]
                self.assertEqual(len(measured), 1)

    def test_request_preflight_preserves_byte_limits_and_checksum_error_priority(self):
        workflow = _example()
        workflow["workflow"]["id"] = "café"
        limit = "skill2workflow.preflight.MAX_WORKFLOW_PREFLIGHT_BYTES"
        for status in ("draft", "published", "deprecated"):
            workflow["workflow"]["status"] = status
            response = build_workflow_release_request_preflight(workflow)
            size = len(json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8"))
            with self.subTest(status=status), patch(limit, size):
                self.assertEqual(build_workflow_release_request_preflight(workflow), response)
            with (self.subTest(status=status), patch(limit, size - 1),
                  self.assertRaisesRegex(ValueError, f"workflow preflight exceeds {size - 1} bytes")):
                build_workflow_release_request_preflight(workflow)
        _call(workflow)["connector"]["request"]["url"] = {"unsupported": float("nan")}
        report = build_workflow_preflight(workflow, http_request_checks=True)
        inner_size = len(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
        with patch(limit, inner_size), self.assertRaisesRegex(ValueError, "workflow document must be JSON serializable"):
            build_workflow_release_request_preflight(workflow)
        with (patch(limit, inner_size - 1),
              self.assertRaisesRegex(ValueError, f"workflow preflight exceeds {inner_size - 1} bytes")):
            build_workflow_release_request_preflight(workflow)

    def test_each_party_admits_the_supplied_input_once_for_published_and_draft_preflights(self):
        from threading import get_ident
        from skill2workflow.client import WorkflowClient
        from skill2workflow.preflight import normalize_trigger_input_with_size

        caller = get_ident()
        admissions = []

        def observe(value):
            admissions.append("client" if get_ident() == caller else "server")
            return normalize_trigger_input_with_size(value)

        workflow = _example()
        value = {"term": "private-value"}
        with TemporaryDirectory() as root:
            config = _service_config(Path(root))
            LocalControlPlane(config.state_dir, storage="sqlite").publish_workflow(workflow)
            with _runtime(config) as (host, port):
                origin = f"http://{host}:{port}"
                client = WorkflowClient(origin, config.auth_token_file)
                for draft in (False, True):
                    admissions.clear()
                    with self.subTest(draft=draft), patch(
                        "skill2workflow.preflight.normalize_trigger_input_with_size", side_effect=observe
                    ):
                        if draft:
                            report = post_workflow_release_preflight(origin, config.auth_token_file, workflow,
                                http_request_checks=True, input_value=value, input_present=True)["preflight"]
                        else:
                            report = client.preflight(workflow["workflow"]["id"], workflow["workflow"]["version"],
                                input=value, report_version="0.3.0").model_dump()
                        self.assertTrue(report["input"]["provided"])
                        self.assertNotIn("private-value", json.dumps(report))
                        self.assertEqual(admissions, ["client", "server"])

    def test_candidate_text_names_input_fields_from_the_submitted_candidate_without_publishing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'SKILL.md'
            source.write_text(
                '# Review draft\n\n<!-- skill2workflow: input_schema '
                '{"type":"object","properties":{"record_id":{"type":"string"},"count":{"type":"integer"}},'
                '"required":["record_id","count"],"additionalProperties":false} -->\n\n## Steps\n1. Review\n'
                '2. Send note <!-- skill2workflow: http {"request":{"method":"GET","url":"https://example.invalid/check"}} -->\n',
                encoding='utf-8',
            )
            artifacts = root / 'artifacts'
            self.assertEqual(_invoke(['authoring-export', str(source), '--output-dir', str(artifacts)])[0], 0)
            bundle = root / 'review.s2w'
            self.assertEqual(_invoke(['authoring-bundle', str(artifacts), '-o', str(bundle)])[0], 0)
            input_path = root / 'input.json'
            input_path.write_text('{"private-key-canary":"private-value-canary"}', encoding='utf-8')
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            with _runtime(config) as (host, port):
                flags = ['--service-url', f'http://{host}:{port}', '--auth-token-file', str(config.auth_token_file),
                         '--http-request-checks', '--input', str(input_path)]
                for command, artifact in (('service-workflow-release-preflight', artifacts / 'workflow.json'),
                                          ('authoring-service-release-preflight', artifacts),
                                          ('bundle-service-release-preflight', bundle)):
                    args = [command, str(artifact), *flags]
                    status, raw, errors = _invoke(args)
                    self.assertEqual((status, errors), (1, ''))
                    status, text, errors = _invoke(args + ['--format', 'text'])
                    self.assertEqual((status, errors), (1, ''))
                    self.assertEqual([line for line in text.splitlines() if line.startswith("input correction:")], [
                        'input correction: Add the required field "/record_id". Expected: a JSON string.',
                        'input correction: Add the required field "/count". Expected: a whole number.',
                    ])
                    self.assertIn('; http_request=configured; recorded Skill line 7', text)
                    self.assertIn('Candidate SHA-256: ' + json.loads(raw)['candidate_checksum'], text)
                    self.assertNotIn('private-', text + raw)
                self.assertEqual(control.list_workflows(), [])
                self.assertEqual(control.list_runs(), [])

    def test_same_candidate_and_input_key_count_cannot_confirm_another_inputs_findings(self):
        workflow = _example()
        workflow['input_schema'] = {'type': 'object', 'properties': {'customer_id': {'type': 'string'}}}
        good = {'customer_id': 'private-value-canary'}
        for supplied in ({'customer_id': 42}, {'other': 'private-value-canary'}):
            for sent, other in ((supplied, good), (good, supplied)):
                reply = build_workflow_release_request_preflight(workflow, other, input_present=True)
                self.assertEqual(reply['preflight']['ready'], other == good)
                with self.subTest(ready=other == good, keys=list(supplied)), \
                        patch('skill2workflow.service_client._post_json', return_value=reply) as network:
                    with self.assertRaises(ServiceActionError) as error:
                        post_workflow_release_preflight('https://service.invalid', Path('unused'), workflow,
                                                        http_request_checks=True, input_value=sent, input_present=True)
                    network.assert_called_once()
                    self.assertNotIn('private-', str(error.exception))

    def test_declared_mapping_correction_uses_the_input_read_before_the_request(self):
        workflow = _example()
        workflow['input_schema'] = {'type': 'object', 'properties': {'customer_id': {'type': 'string'}}}
        with TemporaryDirectory() as tmp:
            root, supplied = Path(tmp), {'other': 'private-value-canary'}
            bundle, inputs = root / 'review.s2w', root / 'input.json'
            bundles.create_workflow_bundle(workflow, bundle)
            inputs.write_text(json.dumps(supplied), encoding='utf-8')

            def respond(_url, _token, _route, body, **options):
                self.assertEqual(body['input'], supplied)
                inputs.write_text('{"customer_id":"private-replacement"}', encoding='utf-8')
                return build_workflow_release_request_preflight(workflow, body['input'], input_present=True)

            with patch('skill2workflow.service_client._post_json', side_effect=respond) as network:
                status, text, err = _invoke(['bundle-service-release-preflight', str(bundle), '--http-request-checks',
                                              '--input', str(inputs), '--format', 'text',
                                              '--service-url', 'https://service.invalid', '--auth-token-file', 'unused'])
            self.assertEqual((status, err), (1, ''))
            self.assertIn('Provide the input required by mapping #1 at "/customer_id". Expected: a JSON string.', text)
            self.assertIn(f'Source field: /nodes/{workflow["nodes"].index(_call(workflow))}/connector/request/input_mapping/0/from', text)
            self.assertNotIn('private-', text)
            self.assertNotIn('other', text)
            network.assert_called_once()

    def test_present_mapping_values_must_agree_but_service_origin_refusals_still_take_precedence(self):
        workflow = _example()
        request = _call(workflow)['connector']['request']
        request['input_mapping'] = [{'from': '/input/id', 'to': '/query/id', 'required': True}]
        scalar, nested = {'id': 'private-value-canary'}, {'id': {'private-key': 'private-value'}}
        valid = build_workflow_release_request_preflight(workflow, scalar, input_present=True)
        blocked = build_workflow_release_request_preflight(workflow, nested, input_present=True)
        self.assertTrue(valid['preflight']['ready'])
        self.assertEqual(blocked['preflight']['issues'][0]['code'], 'http_query_value_invalid')
        self.assertEqual(valid['preflight']['input'], blocked['preflight']['input'])
        for supplied, stale in ((scalar, blocked), (nested, valid)):
            hints = {'previous': 'obsolete'}
            with patch('skill2workflow.service_client._post_json', return_value=stale) as network:
                with self.assertRaisesRegex(ServiceActionError, 'do not match the submitted draft and input'):
                    post_workflow_release_preflight('https://service.invalid', Path('unused'), workflow,
                                                    http_request_checks=True, input_value=supplied, input_present=True,
                                                    mapping_hints=hints)
                self.assertEqual(hints, {})
                network.assert_called_once()
        with patch('skill2workflow.service_client._post_json', return_value=blocked) as network:
            result = post_workflow_release_preflight('https://service.invalid', Path('unused'), workflow,
                                                     http_request_checks=True, input_value=nested, input_present=True,
                                                     mapping_hints=hints)
            self.assertEqual(result, blocked)
            self.assertEqual(len(hints), 1)
            self.assertIn('/connector/request/input_mapping/0/from', next(iter(hints.values())))
            self.assertNotIn('declared as', next(iter(hints.values())))  # No declared source type.
            self.assertEqual(set(network.call_args.args[3]), {'workflow', 'report_version', 'input'})
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp), http_allowed_origins=['https://elsewhere.invalid'])
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            with _runtime(config) as (host, port), patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                report = post_workflow_release_preflight(f'http://{host}:{port}', config.auth_token_file, workflow,
                                                         http_request_checks=True, input_value=nested, input_present=True,
                                                         mapping_hints=hints)
                self.assertEqual(hints, {})  # A blocked origin did not run the mapping.
                self.assertEqual([i['code'] for i in report['preflight']['issues']], ['http_service_origin_blocked'])
                self.assertNotIn('private-', json.dumps(report))
                self.assertEqual(control.list_workflows(), [])
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), [])
                transport.assert_not_called()
                credentials.assert_not_called()

    def test_target_review_validates_once_and_reads_only_the_exact_revision(self):
        from skill2workflow.storage import SqliteControlStore
        from tests.support.runtime import service_sdk

        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            workflow = _example()
            with service_sdk(config) as (_, call), patch(
                "skill2workflow.preflight.build_workflow_preflight", wraps=build_workflow_preflight
            ) as validate, patch.object(
                SqliteControlStore, "iter_workflow_records", autospec=True, side_effect=SqliteControlStore.iter_workflow_records
            ) as scan:
                new = call(post_workflow_release_target_review, workflow)
                control.publish_workflow(workflow)
                same = call(post_workflow_release_target_review, workflow)
            self.assertEqual((new["target"]["state"], same["target"]["state"]), ("new", "idempotent"))
            self.assertEqual((validate.call_count, scan.call_count), (2, 0))

    def test_real_service_reviews_the_unpublished_candidate_against_its_active_policy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root, http_allowed_origins=['https://private-approved.invalid'])
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _example()
            workflow['workflow']['status'] = 'published'  # Supplied status is not registry evidence.
            request = {'url': 'https://private-draft.invalid/check'}
            _call(workflow)['connector']['request'] = request
            supplied = {'private-input-key': 'private-input-value'}
            original = copy.deepcopy(workflow)
            with _runtime(config) as (host, port), \
                    patch('skill2workflow.connectors._open_http_request') as transport, \
                    patch('skill2workflow.connectors._apply_http_credentials') as credentials:
                url = f'http://{host}:{port}'
                endpoint = url + '/api/v1/workflow-release-preflights'
                before = control.list_audit_events()
                self.assertEqual(_post_json(endpoint, {'workflow': workflow, 'report_version': '0.2.0'})[0], 401)
                for envelope in (
                    {'workflow': workflow, 'input': supplied},
                    {'workflow': workflow, 'report_version': '0.3.0'},
                    {'workflow': workflow, 'report_version': '0.2.0', 'input': []},
                    {'workflow': workflow, 'report_version': '0.2.0', 'http_allowed_origins': []},
                ):
                    self.assertEqual(_post_json(endpoint, envelope, token=AUTH_TOKEN),
                                     (400, {'error': 'workflow release preflight rejected'}))
                self.assertTrue(post_workflow_release_preflight(url, config.auth_token_file, workflow)['empty_trigger_ready'])
                review = post_workflow_release_preflight(url, config.auth_token_file, workflow, http_request_checks=True,
                                                         input_value=supplied, input_present=True)
                self.assertEqual(set(review), {'schema_version', 'candidate_checksum', 'preflight'})
                self.assertEqual(review['schema_version'], REPORT_VERSION)
                self.assertEqual(review['candidate_checksum'], _candidate_checksum(workflow))
                target = post_workflow_release_target_review(url, config.auth_token_file, workflow)
                self.assertEqual(review['candidate_checksum'], target['candidate_checksum'])
                self.assertEqual(target['target']['state'], 'new')
                report = review['preflight']
                self.assertEqual(report['workflow']['status'], 'draft')
                self.assertFalse(report['ready'])
                self.assertEqual(report['issues'][0]['code'], 'http_service_origin_blocked')
                self.assertNotIn('private-', json.dumps(review))
                self.assertEqual(workflow, original)

                request['url'] = 'https://private-approved.invalid/check'
                ready = post_workflow_release_preflight(url, config.auth_token_file, workflow, http_request_checks=True)
                self.assertTrue(ready['preflight']['ready'])
                self.assertFalse(ready['preflight']['input']['provided'])
                self.assertNotEqual(ready['candidate_checksum'], review['candidate_checksum'])
                self.assertEqual(control.list_workflows(), [])
                self.assertEqual(list(control.workflows_dir.rglob('*.json')), [])
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), before)
                receipt = post_workflow_release(url, config.auth_token_file, workflow)
                self.assertEqual(receipt['checksum'], ready['candidate_checksum'])
                self.assertEqual(control.list_runs(), [])
                transport.assert_not_called()
                credentials.assert_not_called()

    def test_cli_checks_raw_draft_and_reuses_verified_authoring_artifact(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            source = root / 'SKILL.md'
            source.write_text('# Authoring review\n\n## Steps\n1. Review checklist\n', encoding='utf-8')
            authoring = root / 'authoring'
            self.assertEqual(_invoke(['authoring-export', str(source), '--output-dir', str(authoring)])[0], 0)
            workflow_path = authoring / 'workflow.json'
            workflow = json.loads(workflow_path.read_text(encoding='utf-8'))
            with _runtime(config) as (host, port):
                options = ['--service-url', f'http://{host}:{port}', '--auth-token-file', str(config.auth_token_file),
                           '--http-request-checks']
                code, out, errors = _invoke(['authoring-service-release-preflight', str(authoring), *options])
                self.assertEqual((code, errors), (0, ''))
                self.assertEqual(json.loads(out)['candidate_checksum'], _candidate_checksum(workflow))
                code, text, errors = _invoke(['service-workflow-release-preflight', str(workflow_path), *options,
                                              '--format', 'text'])
                self.assertEqual((code, errors), (0, ''))
                self.assertIn('READY', text)
                self.assertIn(_candidate_checksum(workflow), text)
                blocked_path = root / 'draft.json'
                blocked = _example()
                _call(blocked)['connector'].pop('request')
                blocked_path.write_text(json.dumps(blocked), encoding='utf-8')
                code, text, errors = _invoke(['service-workflow-release-preflight', str(blocked_path), *options,
                                              '--format', 'text'])
                self.assertEqual((code, errors), (1, ''))
                self.assertIn('BLOCKED', text)
                self.assertIn('Configure an explicit HTTP request', text)
                index = blocked['nodes'].index(_call(blocked))
                self.assertIn(f'(DSL /nodes/{index}/connector/request)', text)
                (authoring / 'workflow.json').write_text('{}', encoding='utf-8')
                with patch('skill2workflow.service_client._post_json') as network:
                    code, out, _ = _invoke(['authoring-service-release-preflight', str(authoring), *options])
                    self.assertEqual((code, out), (1, ''))
                    network.assert_not_called()

    def test_client_rejects_legacy_or_unbound_draft_responses_without_fallback(self):
        workflow = _example()
        preflight = build_workflow_preflight(workflow, http_request_checks=True)
        preflight['workflow']['status'] = 'draft'
        valid = {'schema_version': REPORT_VERSION, 'candidate_checksum': _candidate_checksum(workflow),
                 'preflight': preflight}
        replies = (
            {'schema_version': 'skill2workflow-workflow-release-preflight-0.1.0', 'empty_trigger_ready': True},
            {**valid, 'candidate_checksum': 'a' * 64},
            {**valid, 'preflight': {**preflight, 'workflow': {**preflight['workflow'], 'status': 'published'}}},
            {**valid, 'preflight': {**preflight, 'input': {**preflight['input'], 'provided': True}}},
            {**valid, 'preflight': {**preflight, 'raw_input': 'private-canary'}},
        )
        for reply in replies:
            with self.subTest(fields=tuple(reply)), patch('skill2workflow.service_client._post_json', return_value=reply) as network:
                with self.assertRaises(ServiceActionError):
                    post_workflow_release_preflight('https://service.invalid', Path('unused-token'), workflow,
                                                    http_request_checks=True)
                network.assert_called_once()
                self.assertEqual(network.call_args.args[2], '/api/v1/workflow-release-preflights')
                self.assertEqual(network.call_args.args[3], {'workflow': workflow, 'report_version': '0.2.0'})
                self.assertTrue(network.call_args.kwargs['reject_duplicate_keys'])

    def test_service_cannot_mark_a_missing_request_as_configured_for_the_submitted_candidate(self):
        workflow = _example()
        ready = build_workflow_release_request_preflight(workflow)
        del _call(workflow)['connector']['request']
        ready['candidate_checksum'] = _candidate_checksum(workflow)
        with patch('skill2workflow.service_client._post_json', return_value=ready), self.assertRaises(ServiceActionError):
            post_workflow_release_preflight('https://service.invalid', Path('unused'), workflow, http_request_checks=True)
