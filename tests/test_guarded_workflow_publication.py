import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service_client
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.preflight import build_workflow_release_target_review
from skill2workflow.service_client import (
    ServiceActionError, post_workflow_release, post_workflow_release_preflight, post_workflow_release_target_review,
)
from tests.test_approval_review import _invoke
from tests.test_draft_release_preflight import _candidate_checksum
from tests.test_http_json_admission import _runtime
from tests.test_http_request_preflight import _example
from tests.test_service import AUTH_TOKEN, _post_json, _service_config


def _publication_events(control):
    return [event for event in control.list_audit_events() if event.get('type') == 'workflow_published']


def check_existing_publication(test, control, replace_body, address):
    from skill2workflow.artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES

    workflow = _example()
    endpoint = f"http://{address[0]}:{address[1]}/api/v1/workflow-releases"
    first = control.publish_workflow(workflow)
    expected = control.get_workflow(first["workflow_id"], first["version"])
    events = _publication_events(control)
    # Older publications can use another JSON layout for exactly the same DSL.
    replace_body(first, json.dumps(expected, sort_keys=True))
    test.assertEqual(control.publish_workflow(workflow), first)
    for kind, body, error in (
        ("invalid_json", '{"secret-value"', "unavailable"),
        ("invalid_json", '{"workflow":"secret-value",' + json.dumps(expected)[1:], "unavailable"),
        ("oversized", " " * (MAX_WORKFLOW_ARTIFACT_BYTES + 1), "unavailable"),
        ("checksum_mismatch", '{"private":"secret-value"}', "immutable"),
    ):
        with test.subTest(issue=kind):
            replace_body(first, body)
            test.assertEqual(control.inspect_workflow_artifacts()["summary"][kind], 1)
            with test.assertRaisesRegex(ValueError, "published workflow artifact"):
                control.get_workflow(first["workflow_id"], first["version"])
            with test.assertRaisesRegex(ValueError, error) as refused:
                control.publish_workflow(workflow)
            test.assertNotIn("secret-value", str(refused.exception))
            status, response = _post_json(endpoint, {"workflow": workflow}, token=AUTH_TOKEN)
            test.assertEqual(status, 409 if error == "immutable" else 400)
            test.assertNotIn("secret-value", str(response))
            test.assertEqual(control.inspect_workflow_artifacts()["summary"][kind], 1)
            test.assertEqual(_publication_events(control), events)
    replace_body(first, None)
    test.assertEqual(control.publish_workflow(workflow), first)
    test.assertEqual(control.get_workflow(first["workflow_id"], first["version"]), expected)
    test.assertEqual(_publication_events(control), events)


class GuardedWorkflowPublicationTests(TestCase):
    def test_republication_verifies_existing_sqlite_artifact(self):
        from contextlib import closing

        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            with closing(LocalControlPlane(config.state_dir)) as control, _runtime(config) as address:
                def replace_body(record, body):
                    path = control.state_dir / record["artifact"]
                    if body is None:
                        path.unlink()
                    else:
                        path.write_text(body, encoding="utf-8")
                check_existing_publication(self, control, replace_body, address)

    def test_ordinary_publication_cannot_confirm_a_receipt_for_another_candidate(self):
        doc = _example()
        receipt = {"schema_version": "skill2workflow-workflow-release-0.1.0", "status": "published",
                   "workflow_id": doc["workflow"]["id"], "version": doc["workflow"]["version"],
                   "checksum": _candidate_checksum(doc)}
        for field, value in (("version", "wrong"), ("workflow_id", "wrong"), ("checksum", "0" * 64)):
            with self.subTest(field=field), patch("skill2workflow.service_client._post_json",
                                                  return_value={**receipt, field: value}) as post:
                with self.assertRaisesRegex(ServiceActionError, "publication outcome unconfirmed"):
                    post_workflow_release("http://service.invalid", Path("unused"), doc)
                post.assert_called_once()
                self.assertEqual(post.call_args.args[3], {"workflow": doc})
                self.assertTrue(post.call_args.kwargs["reject_duplicate_keys"])

    def test_target_review_must_describe_the_submitted_content_not_just_its_id_and_version(self):
        doc = _example()
        different = copy.deepcopy(doc)
        different["workflow"]["description"] = "Different draft, same identity"
        digest = _candidate_checksum(different)
        for state, stored in (("new", None), ("idempotent", digest), ("conflict", _candidate_checksum(doc))):
            record = {"workflow_id": doc["workflow"]["id"], "version": doc["workflow"]["version"],
                      "checksum": stored} if stored else None
            report = build_workflow_release_target_review(different, record)
            self.assertEqual(report["target"]["state"], state)
            with self.subTest(state=state), patch("skill2workflow.service_client._post_json", return_value=report) as post:
                with self.assertRaises(ServiceActionError):
                    post_workflow_release_target_review("http://service.invalid", Path("unused"), doc)
                post.assert_called_once()
                self.assertEqual(post.call_args.args[3], {"workflow": doc})
                self.assertTrue(post.call_args.kwargs["reject_duplicate_keys"])

    def test_unconfirmed_receipt_after_commit_can_be_reconciled_without_another_publication(self):
        doc = _example()
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            post_json = service_client._post_json

            def substitute_receipt(*args, **kwargs):
                return {**post_json(*args, **kwargs), "checksum": "0" * 64}

            with _runtime(config) as (host, port):
                url = f"http://{host}:{port}"
                self.assertEqual(post_workflow_release_target_review(url, config.auth_token_file, doc)["target"]["state"], "new")
                with patch.object(service_client, "_post_json", side_effect=substitute_receipt) as publish:
                    with self.assertRaisesRegex(ServiceActionError, "publication outcome unconfirmed"):
                        post_workflow_release(url, config.auth_token_file, doc)
                    publish.assert_called_once()
                review = post_workflow_release_target_review(url, config.auth_token_file, doc)
                self.assertEqual(review["target"], {"state": "idempotent", "published_checksum": _candidate_checksum(doc)})
                self.assertEqual(len(control.list_workflows()), 1)
                self.assertEqual(len(_publication_events(control)), 1)
                self.assertEqual(control.list_runs(), [])

    def test_two_reviewed_candidates_still_compete_for_one_immutable_version(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            first = _example()
            second = copy.deepcopy(first)
            second['workflow']['name'] = 'A different reviewed candidate'
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'

                def submit(candidate):
                    try:
                        return post_workflow_release(url, config.auth_token_file, candidate,
                                                     expected_candidate_checksum=_candidate_checksum(candidate))
                    except ServiceActionError as error:
                        return error.status_code

                with ThreadPoolExecutor(max_workers=2) as workers:
                    results = list(workers.map(submit, (first, second)))
                self.assertEqual(results.count(409), 1)
                receipt = next(result for result in results if isinstance(result, dict))
                self.assertIn(receipt['checksum'], {_candidate_checksum(first), _candidate_checksum(second)})
                self.assertEqual(control.list_workflows()[0]['checksum'], receipt['checksum'])
                self.assertEqual(len(control.list_workflows()), 1)
                self.assertEqual(len(_publication_events(control)), 1)
                self.assertEqual(control.list_runs(), [])

    def test_authenticated_guard_refuses_changed_candidate_before_artifact_or_registry_write(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            workflow = _example()
            changed = copy.deepcopy(workflow)
            changed['workflow']['name'] = 'private-changed-draft'
            workflow_id = workflow['workflow']['id']
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                endpoint = url + '/api/v1/workflow-releases'
                checksum = post_workflow_release_preflight(
                    url, config.auth_token_file, workflow, http_request_checks=True,
                )['candidate_checksum']
                guarded = {'workflow': changed, 'expected_candidate_checksum': checksum}
                self.assertEqual(_post_json(endpoint, guarded)[0], 401)
                for invalid in (None, True, 'A' * 64, '\u0661' * 64, 'a' * 63):
                    with self.subTest(checksum_type=type(invalid).__name__):
                        self.assertEqual(_post_json(endpoint, {**guarded, 'expected_candidate_checksum': invalid},
                                                    token=AUTH_TOKEN),
                                         (400, {'error': 'workflow publication rejected'}))
                self.assertEqual(_post_json(endpoint, guarded, token=AUTH_TOKEN),
                                 (412, {'error': 'workflow candidate checksum does not match the reviewed draft'}))
                self.assertFalse((control.workflows_dir / workflow_id).exists())
                self.assertEqual(control.list_workflows(), [])
                self.assertEqual(_publication_events(control), [])
                self.assertEqual(control.list_runs(), [])

                receipt = post_workflow_release(url, config.auth_token_file, workflow,
                                                expected_candidate_checksum=checksum)
                self.assertEqual(receipt['checksum'], checksum)
                same = copy.deepcopy(workflow)
                same['workflow']['status'] = 'published'
                self.assertEqual(post_workflow_release(url, config.auth_token_file, same,
                                                       expected_candidate_checksum=checksum), receipt)
                with self.assertRaises(ServiceActionError) as conflict:
                    post_workflow_release(url, config.auth_token_file, changed,
                                          expected_candidate_checksum=_candidate_checksum(changed))
                self.assertEqual(conflict.exception.status_code, 409)
                self.assertEqual(len(control.list_workflows()), 1)
                self.assertEqual(len(_publication_events(control)), 1)
                self.assertEqual(control.get_workflow(workflow_id, workflow['workflow']['version'])['workflow']['name'],
                                 workflow['workflow']['name'])
                self.assertEqual(control.list_runs(), [])

    def test_local_control_rejects_wrong_checksum_without_creating_a_target_directory(self):
        workflow = _example()
        for storage in ('json', 'sqlite'):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                before = control.list_audit_events()
                with self.assertRaisesRegex(ValueError, 'checksum does not match'):
                    control.publish_workflow(workflow, expected_candidate_checksum='a' * 64)
                self.assertFalse((control.workflows_dir / workflow['workflow']['id']).exists())
                self.assertEqual(control.list_workflows(), [])
                self.assertEqual(control.list_audit_events(), before)

    def test_cli_refuses_unreviewed_file_and_verified_set_before_contacting_service(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            source = root / 'SKILL.md'
            reviewed, changed = root / 'reviewed', root / 'changed'
            for directory, step in ((reviewed, 'Review checklist'), (changed, 'Confirm a different checklist')):
                source.write_text(f'# Authoring release\n\n## Steps\n1. {step}\n', encoding='utf-8')
                self.assertEqual(_invoke(['authoring-export', str(source), '--output-dir', str(directory)])[0], 0)
            original = json.loads((reviewed / 'workflow.json').read_text(encoding='utf-8'))
            checksum = _candidate_checksum(original)
            with _runtime(config) as (host, port):
                flags = ['--service-url', f'http://{host}:{port}', '--auth-token-file', str(config.auth_token_file),
                         '--expected-candidate-checksum', checksum]
                with patch('skill2workflow.service_client._post_json') as network:
                    for command, path in (('authoring-service-publish', changed),
                                          ('service-workflow-publish', changed / 'workflow.json')):
                        code, out, errors = _invoke([command, str(path), *flags])
                        self.assertEqual((code, out), (1, ''))
                        self.assertIn('checksum does not match the reviewed draft', errors)
                        self.assertNotIn(checksum, errors)
                    network.assert_not_called()
                code, out, errors = _invoke(['authoring-service-publish', str(reviewed), *flags])
                self.assertEqual((code, errors), (0, ''))
                self.assertEqual(json.loads(out)['checksum'], checksum)

    def test_guarded_client_checks_receipt_identity_and_never_falls_back(self):
        workflow = _example()
        metadata = workflow['workflow']
        checksum = _candidate_checksum(workflow)
        arguments = ('https://service.invalid', Path('unused-token'), workflow)
        for malformed in (True, 'A' * 64, '\u0661' * 64):
            with self.subTest(checksum_type=type(malformed).__name__), \
                    patch('skill2workflow.service_client._post_json') as network:
                with self.assertRaisesRegex(ValueError, 'lowercase SHA-256 hex digest'):
                    post_workflow_release(*arguments, expected_candidate_checksum=malformed)
                network.assert_not_called()
        valid = {'schema_version': 'skill2workflow-workflow-release-0.1.0',
                 'workflow_id': metadata['id'], 'version': metadata['version'],
                 'status': 'published', 'checksum': checksum}
        for field, value in (('workflow_id', 'wrong_id'), ('version', '0.9.0'), ('checksum', 'b' * 64)):
            with self.subTest(field=field), patch('skill2workflow.service_client._post_json',
                                                  return_value={**valid, field: value}) as network:
                with self.assertRaises(ServiceActionError):
                    post_workflow_release(*arguments, expected_candidate_checksum=checksum)
                network.assert_called_once()
                self.assertEqual(network.call_args.args[3],
                                 {'workflow': workflow, 'expected_candidate_checksum': checksum})
                self.assertTrue(network.call_args.kwargs['reject_duplicate_keys'])
        for status in (400, 412):
            with self.subTest(status=status), patch('skill2workflow.service_client._post_json',
                                                   side_effect=ServiceActionError('fixed refusal', status_code=status)) as network:
                with self.assertRaises(ServiceActionError) as refused:
                    post_workflow_release(*arguments, expected_candidate_checksum=checksum)
                self.assertEqual(refused.exception.status_code, status)
                if status == 412:
                    self.assertIn('checksum does not match the reviewed draft', str(refused.exception))
                network.assert_called_once()
