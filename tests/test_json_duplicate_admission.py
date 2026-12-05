"""Ambiguous source JSON must not silently choose the last repeated field."""

import hashlib
import json
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow import cli
from skill2workflow.authoring_artifacts import (
    create_authoring_artifacts, load_verified_authoring_workflow,
    preflight_authoring_repair, repair_authoring_artifacts, verify_authoring_artifacts,
)
from skill2workflow.bundles import create_workflow_bundle, load_verified_workflow_bundle, verify_workflow_bundle
from skill2workflow.visualizer import workflow_to_litegraph


ROOT = Path(__file__).resolve().parents[1]
REFUSAL = 'JSON document contains duplicate object keys'


def workflow():
    return json.loads((ROOT / 'examples/workflows/approval-flow.workflow.json').read_text(encoding='utf-8'))


def duplicated(raw, key=None):
    key = key or next(iter(json.loads(raw)))
    # The original last value is unchanged. A checksum-aware last-wins reader
    # therefore used to accept this deliberately ambiguous representation.
    return b'{' + json.dumps(key).encode() + b':"private-value-canary",' + raw[1:]


def invoke(arguments):
    output, error = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(error):
        status = cli.main(arguments)
    return status, output.getvalue(), error.getvalue()


class JsonDuplicateAdmissionTests(TestCase):
    def test_cli_reader_refuses_nested_escaped_and_equal_duplicate_keys(self):
        cases = ['{"private-key-canary":1,"private-key-canary":2}',
                 '{"a":[{"private-key-canary":1,"private-key-canary":1}]}',
                 '{"name":1,"\\u006eame":2}',
                 '{"国际":1,"\\u56fd际":2}', '{"":1,"":1}']
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'input.json'
            for raw in cases:
                before = raw.encode('utf-8')
                source.write_bytes(before)
                with self.subTest(raw=raw[:8]):
                    with self.assertRaisesRegex(ValueError, '^' + REFUSAL + '$') as refused:
                        cli._load_json(source)
                    self.assertNotIn('private-', str(refused.exception))
                    self.assertEqual(source.read_bytes(), before)

    def test_unique_names_keep_scope_order_decoded_types_and_literal_unicode(self):
        raw = '{"second":{"id":9007199254740993},"first":[{"id":-0.0},{"id":1.5}],"a":"a","__proto__":null,"é":1,"é":2,"跨团队":"🧭"}'
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'input.json'
            source.write_text(raw, encoding='utf-8')
            result = cli._load_json(source)
            self.assertEqual(result, json.loads(raw))
            self.assertEqual(list(result), list(json.loads(raw)))
            self.assertIsInstance(result['second']['id'], int)
            self.assertIsInstance(result['first'][0]['id'], float)
            self.assertEqual(source.read_text(encoding='utf-8'), raw)

    def test_ambiguous_workflow_cli_refuses_before_state_or_report_creation(self):
        raw = duplicated(json.dumps(workflow()).encode(), 'schema_version')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'workflow.json'
            source.write_bytes(raw)
            for command, storage in (('validate', 'json'), ('run', 'json'), ('run', 'sqlite'),
                                     ('publish', 'json'), ('publish', 'sqlite')):
                state = root / (command + '-' + storage)
                arguments = [command, str(source)] + (['--format', 'json'] if command == 'validate' else
                    ['--state-dir', str(state), '--storage', storage])
                with self.subTest(command=command, storage=storage):
                    status, output, error = invoke(arguments)
                    self.assertEqual((status, output, error), (1, '', REFUSAL + '\n'))
                    self.assertFalse(state.exists())
                    self.assertEqual(source.read_bytes(), raw)

    def test_ambiguous_graph_writeback_keeps_source_and_existing_destination(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, graph, output = root / 'workflow.json', root / 'graph.json', root / 'output.json'
            source.write_text(json.dumps(workflow()), encoding='utf-8')
            graph.write_bytes(duplicated(json.dumps(workflow_to_litegraph(workflow())).encode()))
            output.write_text('existing-output-canary', encoding='utf-8')
            before = {path: path.read_bytes() for path in (source, graph, output)}
            status, stdout, stderr = invoke(['write-back', str(source), str(graph), '-o', str(output)])
            self.assertEqual((status, stdout, stderr), (1, '', REFUSAL + '\n'))
            self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_digest_matched_bundle_duplicates_refuse_verification_and_publication(self):
        for member in ('manifest.json', 'workflow.json'):
            with self.subTest(member=member), TemporaryDirectory() as tmp:
                root, bundle = Path(tmp), Path(tmp) / 'workflow.s2w'
                create_workflow_bundle(workflow(), bundle)
                with zipfile.ZipFile(bundle) as archive:
                    members = {name: archive.read(name) for name in archive.namelist()}
                members[member] = duplicated(members[member], 'schema_version')
                if member == 'workflow.json':
                    manifest = json.loads(members['manifest.json'])
                    digest = hashlib.sha256(members[member]).hexdigest()
                    manifest['workflow'].update(bytes=len(members[member]), sha256=digest)
                    manifest['files'][0].update(bytes=len(members[member]), sha256=digest)
                    members['manifest.json'] = json.dumps(manifest).encode()
                with zipfile.ZipFile(bundle, 'w') as archive:
                    for name, raw in members.items():
                        archive.writestr(name, raw)
                before = bundle.read_bytes()
                report = verify_workflow_bundle(bundle)
                self.assertFalse(report['valid'])
                self.assertEqual(report['errors'], [{'code': 'invalid_json', 'path': '$'}])
                self.assertNotIn('private-', json.dumps(report))
                with self.assertRaises(ValueError):
                    load_verified_workflow_bundle(bundle)
                for storage in ('json', 'sqlite'):
                    state = root / storage
                    status, output, error = invoke(['bundle-publish', str(bundle), '--state-dir', str(state), '--storage', storage])
                    self.assertEqual(status, 1)
                    self.assertEqual(output, '')
                    self.assertNotIn('private-', error)
                    self.assertFalse(state.exists())
                self.assertEqual(bundle.read_bytes(), before)

    def test_digest_matched_authoring_member_duplicates_never_publish(self):
        for name in ('workflow.json', 'workflow.litegraph.json', 'compile-review.json', 'manifest.json'):
            with self.subTest(member=name), TemporaryDirectory() as tmp:
                root = Path(tmp)
                skill, target = root / 'SKILL.md', root / 'authoring'
                skill.write_text('## Steps\n1. Review draft\n', encoding='utf-8')
                create_authoring_artifacts(skill, target)
                member = target / name
                member.write_bytes(duplicated(member.read_bytes()))
                if name != 'manifest.json':
                    manifest = json.loads((target / 'manifest.json').read_bytes())
                    entry = next(item for item in manifest['files'] if item['path'] == name)
                    entry.update(bytes=member.stat().st_size, sha256=hashlib.sha256(member.read_bytes()).hexdigest())
                    if name == 'workflow.json':
                        manifest['workflow'].update(bytes=entry['bytes'], sha256=entry['sha256'])
                    (target / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
                before = {path.name: path.read_bytes() for path in target.iterdir()}
                report = verify_authoring_artifacts(target)
                self.assertFalse(report['valid'])
                self.assertEqual(report['errors'], [{'code': 'artifact_json_invalid'}])
                self.assertNotIn('private-', json.dumps(report))
                with self.assertRaisesRegex(ValueError, '^authoring artifact verification failed$'):
                    load_verified_authoring_workflow(target)
                for storage in ('json', 'sqlite'):
                    state = root / storage
                    status, output, error = invoke(['authoring-publish', str(target), '--state-dir', str(state), '--storage', storage])
                    self.assertEqual(status, 1)
                    self.assertEqual(output, '')
                    self.assertNotIn('private-', error)
                    self.assertFalse(state.exists())
                self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)

    def test_explicit_source_repair_keeps_ambiguous_old_bytes_in_backup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill, target, backup = root / 'SKILL.md', root / 'authoring', root / 'backup'
            skill.write_text('## Steps\n1. Review draft\n', encoding='utf-8')
            create_authoring_artifacts(skill, target)
            member = target / 'manifest.json'
            member.write_bytes(duplicated(member.read_bytes()))
            before = {path.name: path.read_bytes() for path in target.iterdir()}
            preview = preflight_authoring_repair(skill, target, backup)
            self.assertFalse(preview['previous_valid'])
            self.assertEqual(preview['previous_errors'], ['artifact_json_invalid'])
            self.assertFalse(backup.exists())
            self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)
            repaired = repair_authoring_artifacts(skill, target, backup)
            self.assertFalse(repaired['previous_valid'])
            self.assertEqual({path.name: path.read_bytes() for path in backup.iterdir()}, before)
            self.assertTrue(verify_authoring_artifacts(target)['valid'])
