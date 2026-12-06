"""Archive identity and structural changes are distinct review evidence."""
import copy
import hashlib
import json
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from skill2workflow import bundles
from tests.support.schemas import load_schema
from tests.test_approval_review import _invoke


ROOT = Path(__file__).resolve().parents[1]
FROM = '--expected-from-bundle-sha256'
TO = '--expected-to-bundle-sha256'
ARCHIVES = '--include-archive-digests'


class ReviewedBundleDiffTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.b = self.root / 'first.s2w', self.root / 'second.s2w'
        self.workflow = json.loads((ROOT / 'examples/workflows/sales-follow-up.workflow.json').read_bytes())
        bundles.create_workflow_bundle(self.workflow, self.a)
        self.b.write_bytes(self.a.read_bytes())
        self.first = bundles.verify_workflow_bundle(self.a)

    def invoke(self, *options):
        return _invoke(['bundle-diff', str(self.a), str(self.b), *options])

    def test_repackaging_without_dsl_changes_and_optional_independent_pins(self):
        with zipfile.ZipFile(self.b, 'a') as archive:
            archive.comment = b'private-delivery-note'
        second = bundles.verify_workflow_bundle(self.b)
        a, b = self.first['bundle_sha256'], second['bundle_sha256']
        self.assertNotEqual(a, b)
        self.assertEqual(self.first["workflow"], second["workflow"])
        self.assertEqual(self.invoke(ARCHIVES, FROM, a, TO, a),
                         (1, '', 'to: workflow bundle does not match the reviewed archive SHA-256\n'))
        legacy = self.invoke()
        self.assertEqual((legacy[0], legacy[2]), (0, ''))
        for pins in ([], [FROM, a], [TO, b], [FROM, a, TO, b]):
            with self.subTest(pins=pins):
                self.assertEqual(self.invoke(*pins), legacy)
                code, out, err = self.invoke(ARCHIVES, *pins)
                self.assertEqual((code, err), (0, ""))
                self.assertNotIn("private-delivery-note", out)
                report = json.loads(out)
                self.assertFalse(report["changed"])
                self.assertTrue(report.pop("archive_changed"))
                self.assertEqual(report['from'].pop('bundle_sha256'), a)
                self.assertEqual(report['to'].pop('bundle_sha256'), b)
                self.assertEqual(report['schema_version'], 'skill2workflow-workflow-bundle-diff-0.2.0')
                report['schema_version'] = 'skill2workflow-workflow-bundle-diff-0.1.0'
                self.assertEqual(report, json.loads(legacy[1]))
        code, text, err = self.invoke(ARCHIVES, '--format', 'text')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('No structural changes\n', text)
        self.assertIn('Archive bytes: different\n', text)
        self.assertNotIn("HTTP request", text)
        self.assertNotIn("private-delivery-note", text)
        self.b.write_bytes(self.a.read_bytes())
        self.assertFalse(json.loads(self.invoke(ARCHIVES)[1])['archive_changed'])

    def test_archive_report_schema_requires_both_digests_without_changing_the_diff_vocabulary(self):
        def schema(version):
            return load_schema(f'workflow-bundle-diff-{version}.schema.json')
        old, new = schema('0.1.0'), schema('0.2.0')
        result = json.loads(self.invoke(ARCHIVES)[1])
        self.assertEqual(new['properties']['schema_version']['const'], result['schema_version'])
        self.assertEqual(set(new['required']), set(result))
        self.assertEqual(set(old['required']) | {'archive_changed'}, set(result))
        record = new['$defs']['bundle_record']
        self.assertFalse(record['additionalProperties'])
        for side in ('from', 'to'):
            self.assertEqual(set(record['required']), set(result[side]))
            self.assertRegex(result[side]['bundle_sha256'], record['properties']['bundle_sha256']['pattern'])
        for key in ('changes', 'named_changes'):
            self.assertEqual(old['$defs'][key], new['$defs'][key])

    def test_rejections_identify_the_side_without_emitting_a_partial_diff_or_opening_extra_files(self):
        with patch.object(bundles, '_read_bundle_bytes') as reader:
            with self.assertRaisesRegex(ValueError, 'include_archive_digests must be a boolean'):
                bundles.diff_workflow_bundles(self.a, self.b, include_archive_digests='false')
            reader.assert_not_called()
        for args, reads, label, reason in (
            ([FROM, 'private-bad-pin'], [], 'from', '64 lowercase'),
            ([TO, 'private-bad-pin'], [], 'to', '64 lowercase'),
            ([FROM, '0' * 64], [self.a], 'from', 'reviewed archive'),
            ([TO, self.first['workflow']['sha256']], [self.a, self.b], 'to', 'reviewed archive'),
        ):
            with self.subTest(label=label, reason=reason), \
                    patch.object(bundles, '_read_bundle_bytes', wraps=bundles._read_bundle_bytes) as reader:
                code, out, err = self.invoke(*args)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith(label + ": "), err)
                self.assertIn(reason, err)
                self.assertNotIn("private-", err)
                self.assertNotIn(str(self.root), err)
                self.assertEqual(reader.call_args_list, [call(path) for path in reads])

    def test_each_pin_digest_and_change_set_use_the_same_verified_read(self):
        action = next(n for n in self.workflow['nodes'] if (n.get('connector') or {}).get('id') == 'http')
        action['connector']['request'] = {'url': 'https://example.invalid/private-diff-target'}
        bundles.create_workflow_bundle(self.workflow, self.b, overwrite=True)
        second = bundles.verify_workflow_bundle(self.b)
        read = bundles._read_bundle_bytes

        def receive_then_replace(path):
            raw = read(path)
            path.write_bytes(b'new delivery')
            return raw

        with patch.object(bundles, '_read_bundle_bytes', side_effect=receive_then_replace) as reader:
            code, out, err = self.invoke(ARCHIVES, FROM, self.first['bundle_sha256'], TO, second['bundle_sha256'])
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("private-diff-target", out)
        self.assertEqual(reader.call_args_list, [call(self.a), call(self.b)])
        report = json.loads(out)
        self.assertTrue(report["changed"])
        self.assertTrue(report["archive_changed"])
        self.assertEqual(report['changes']['nodes']['changed'], [action['id']])
        for side, verified in [('from', self.first), ('to', second)]:
            self.assertEqual(report[side]['bundle_sha256'], verified['bundle_sha256'])
            self.assertEqual(report[side]['sha256'], verified['workflow']['sha256'])
        self.assertEqual(set(self.root.iterdir()), {self.a, self.b})

    def test_matching_pin_does_not_bypass_verification_or_workflow_identity(self):
        self.b.write_bytes(b'private-not-a-bundle')
        pin = hashlib.sha256(self.b.read_bytes()).hexdigest()
        self.assertEqual(self.invoke(ARCHIVES, TO, pin), (1, '', 'to: workflow bundle verification failed\n'))
        self.workflow['workflow']['id'] = 'another_workflow'
        bundles.create_workflow_bundle(self.workflow, self.b, overwrite=True)
        pin = bundles.verify_workflow_bundle(self.b)['bundle_sha256']
        self.assertEqual(self.invoke(ARCHIVES, TO, pin), (1, '', 'workflow bundle IDs must match\n'))

    def test_text_request_notes_are_value_free_and_keep_the_archive_review_bound(self):
        node = next(n for n in self.workflow['nodes'] if (n.get('connector') or {}).get('id') == 'http')
        node['connector']['request'] = {
            'url': 'https://example.invalid/private-base', 'body': {'private-body': True},
            'headers': {'X-Private-Header': 'old'}, 'private-extension': False,
        }
        bundles.create_workflow_bundle(self.workflow, self.a, overwrite=True)
        baseline = bundles.verify_workflow_bundle(self.a)
        node['title'] = 'private title'
        node['connector']['request'].update({
            'method': 'POST', 'url': 'https://example.invalid/private-new', 'body': {'private-body': 1},
            'headers': {'X-Private-Header': 'new'}, 'input_mapping': [], 'allowed_origins': ['https://example.invalid'],
            'timeout_ms': 1500, 'response_mode': 'metadata', 'private-extension': 0,
        })
        bundles.create_workflow_bundle(self.workflow, self.b, overwrite=True)
        candidate = bundles.verify_workflow_bundle(self.b)
        with patch.object(bundles, '_read_bundle_bytes', wraps=bundles._read_bundle_bytes) as reader:
            code, text, err = self.invoke('--format', 'text', ARCHIVES, FROM, baseline['bundle_sha256'], TO, candidate['bundle_sha256'])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(reader.call_args_list, [call(self.a), call(self.b)])
        self.assertIn(f'Changed node "{node["id"]}": title, connector.request\n', text)
        self.assertIn('  HTTP request changed: method, url, headers, body, input_mapping, allowed_origins, timeout_ms, response_mode, other\n', text)
        self.assertIn('Archive bytes: different', text)
        for record in (baseline, candidate):
            self.assertIn('Workflow SHA-256: ' + record['workflow']['sha256'], text)
            self.assertIn('Archive SHA-256: ' + record['bundle_sha256'], text)
        for marker in ('private', 'example.invalid', str(self.root)):
            self.assertNotIn(marker, text.lower())
        code, out, err = self.invoke('--format', 'text', TO, baseline['bundle_sha256'])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("to:", err)

    def test_added_removed_and_unchanged_request_in_text(self):
        node = next(n for n in self.workflow['nodes'] if (n.get('connector') or {}).get('id') == 'http')
        node['connector']['request'] = {'url': 'https://example.invalid/private', 'body': None}
        bundles.create_workflow_bundle(self.workflow, self.b, overwrite=True)
        from skill2workflow.workflow_diff import _http_request_note
        placeholder = copy.deepcopy(node)
        del placeholder['connector']['request']
        self.assertEqual(_http_request_note(placeholder, node), '  HTTP request added: url, body')
        self.assertEqual(_http_request_note(node, placeholder), '  HTTP request removed: url, body')
        for old, new in ((self.a, self.b), (self.b, self.a)):
            code, text, err = _invoke(['bundle-diff', str(old), str(new), '--format', 'text'])
            self.assertEqual((code, err), (0, ''))
            self.assertIn('  HTTP request changed: method, url, body, response_mode\n', text)
            self.assertNotIn("Archive SHA-256:", text)
            self.assertNotIn("example.invalid", text)
        before = copy.deepcopy(self.workflow)
        node['description'] = 'private prose only'
        bundles.create_workflow_bundle(before, self.a, overwrite=True)
        bundles.create_workflow_bundle(self.workflow, self.b, overwrite=True)
        code, text, err = self.invoke('--format', 'text')
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("HTTP request", text)
        self.assertIn("description\n", text)
        self.assertNotIn("private prose", text)

    def test_text_escapes_ids_and_rejects_oversize_without_changing_json_admission(self):
        for identity in ('审阅\n\u202e', '界' * 22000):
            self.workflow['workflow']['id'] = identity
            bundles.create_workflow_bundle(self.workflow, self.a, overwrite=True)
            self.b.write_bytes(self.a.read_bytes())
            self.assertEqual(json.loads(self.invoke()[1])['workflow_id'], identity)
            code, text, err = self.invoke('--format', 'text')
            if len(identity) < 100:
                self.assertEqual((code, err), (0, ''))
                self.assertIn(r'审阅\n\u202e', text)
                self.assertNotIn('\u202e', text)
            else:
                self.assertEqual((code, text, err), (1, '', 'bundle diff text exceeds 65536 bytes\n'))
