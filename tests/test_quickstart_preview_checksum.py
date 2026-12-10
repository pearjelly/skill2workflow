"""Bind a controlled first run to the source, draft, input and location reviewed together."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import quickstart
from skill2workflow.control_plane import LocalControlPlane
from tests.test_skill_preflight import invoke


SHOW = '--show-preview-checksum'
EXPECT = '--expected-preview-checksum'
SCHEMA = 'skill2workflow-quickstart-preview-0.1.0'


class QuickstartPreviewChecksumTests(TestCase):
    def test_same_read_as_notes_and_json_then_one_matching_waiting_run(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root, skill = parent / 'workspace', parent / 'private-name.md'
            skill.write_text('## Steps\n1. Review order <!-- skill2workflow: human_gate -->\n', encoding='utf-8')
            base = ['quickstart', '--root', root, '--port', '0', '--skill', skill, '--input-stdin']
            raw = b'{"order":"private-value","active":true}'
            plain = invoke(*base, '--dry-run', supplied=raw)
            self.assertEqual(plain[0], 0)
            with patch.object(quickstart, 'read_skill_text', wraps=quickstart.read_skill_text) as read, \
                    patch.object(quickstart, 'compile_checked_ir', wraps=quickstart.compile_checked_ir) as compile_ir:
                code, output, err = invoke(*base, '--dry-run', SHOW, supplied=raw)
                self.assertEqual((code, err), (0, ''))
                read.assert_called_once_with(skill)
                compile_ir.assert_called_once()
            wrapper = json.loads(output)
            self.assertEqual(set(wrapper), {'schema_version', 'preview_checksum', 'preflight'})
            self.assertEqual(wrapper['schema_version'], SCHEMA)
            self.assertEqual(wrapper['preflight'], json.loads(plain[1]))
            pin = wrapper['preview_checksum']
            self.assertRegex(pin, r'^[a-f0-9]{64}$')
            self.assertNotIn("private-", output)
            self.assertNotIn(str(parent), output)
            with patch.object(quickstart, 'read_skill_text', wraps=quickstart.read_skill_text) as read:
                code, text, err = invoke(*base, '--dry-run', SHOW, '--format', 'text', '--execution-notes', supplied=raw)
                self.assertEqual((code, err), (0, ''))
                self.assertIn('replace the preview-only options', text)
                self.assertIn(EXPECT + ' ' + pin, text)
                read.assert_called_once_with(skill)
            self.assertFalse(root.exists())
            with patch.object(quickstart, 'read_skill_text', wraps=quickstart.read_skill_text) as read:
                code, out, err = invoke(*base, EXPECT, pin, supplied=b'{ "active": true, "order": "private-value" }')
                self.assertEqual((code, err), (0, ''))
                read.assert_called_once_with(skill)
            run = json.loads(out)
            self.assertEqual(run['run_status'], 'waiting')
            self.assertNotIn('preview_checksum', run)
            control = LocalControlPlane(Path(run['state_dir']), storage='sqlite')
            saved = control.get_run(run['run_id'])
            self.assertEqual(saved['context']['input'], json.loads(raw))
            self.assertEqual(Path(run['skill_file']).read_bytes(), skill.read_bytes())
            draft = json.loads(Path(run['workflow_file']).read_bytes())
            draft['workflow']['status'] = 'published'
            self.assertEqual(control.get_workflow(run['workflow_id'], run['workflow_version']), draft)

    def test_changed_inputs_source_dsl_or_destination_refuse_before_provisioning(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root, skill = parent / 'original', parent / 'private-source.md'
            original = '## Steps\n1. Review order <!-- skill2workflow: human_gate -->\n'
            skill.write_text(original, encoding='utf-8')
            base = dict(skill_path=skill, trigger_input={'id': 1}, port=0)
            receipt = quickstart.initialize_quickstart_workspace(root, **base, dry_run=True, show_preview_checksum=True)
            pin = receipt['preview_checksum']
            def changed_compiler(ir, **options):
                workflow = compiler(ir, **options)
                workflow['workflow']['version'] = '0.2.0'
                return workflow
            compiler = quickstart.compile_checked_ir
            with patch.object(quickstart, '_provision_service_workspace') as provision:
                for dest, changes in [(parent / 'other', {}), (root, {'trigger_input': {'id': True}}),
                                      (root, {'port': 8081}), (root, {'host': 'localhost'})]:
                    with self.assertRaisesRegex(ValueError, 'does not match the reviewed preview'):
                        quickstart.initialize_quickstart_workspace(dest, **dict(base, **changes), expected_preview_checksum=pin)
                skill.write_text(original + '\nNew source note.\n', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'does not match the reviewed preview'):
                    quickstart.initialize_quickstart_workspace(root, **base, expected_preview_checksum=pin)
                skill.write_text(original, encoding='utf-8')
                with patch.object(quickstart, 'compile_checked_ir', side_effect=changed_compiler):
                    with self.assertRaisesRegex(ValueError, 'does not match the reviewed preview'):
                        quickstart.initialize_quickstart_workspace(root, **base, expected_preview_checksum=pin)
                provision.assert_not_called()
            self.assertEqual(set(parent.iterdir()), {skill})

    def test_blocked_has_no_pin_and_explicit_empty_is_not_an_omitted_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'workspace'
            base = ['quickstart', '--root', root, '--dry-run', SHOW]
            code, raw, err = invoke(*base, '--example', 'http-action-flow')
            self.assertEqual((code, err), (1, ''))
            blocked = json.loads(raw)
            self.assertIsNone(blocked['preview_checksum'])
            self.assertFalse(blocked['preflight']['ready'])
            code, text, err = invoke(*base, '--example', 'http-action-flow', '--format', 'text')
            self.assertEqual((code, err), (1, ''))
            self.assertNotIn(EXPECT, text)
            implicit = json.loads(invoke(*base)[1])['preview_checksum']
            explicit = json.loads(invoke(*base, '--input-stdin', supplied=b'{}')[1])['preview_checksum']
            self.assertNotEqual(implicit, explicit)
            code, out, err = invoke('quickstart', '--root', root, EXPECT, explicit)
            self.assertEqual((code, out), (1, ''))
            self.assertNotIn(explicit, err)
            self.assertFalse(root.exists())

    def test_malformed_pin_and_wrong_modes_refuse_before_input(self):
        with TemporaryDirectory() as tmp, patch('skill2workflow.cli._read_local_input_stdin') as read:
            root = Path(tmp) / 'workspace'
            for args in ([SHOW], [EXPECT, 'x-private'], [EXPECT, 'A' * 64], ['--dry-run', EXPECT, '0' * 64]):
                code, out, err = invoke('quickstart', '--root', root, '--input-stdin', *args)
                self.assertEqual((code, out), (2, ''))
                self.assertNotIn('x-private', err)
            read.assert_not_called()
            self.assertFalse(root.exists())

    def test_an_edit_after_the_guard_cannot_substitute_a_new_skill_or_business_input(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'workspace'
            skill = Path(tmp) / 'SKILL.md'
            original = '## Steps\n1. Original decision <!-- skill2workflow: human_gate -->\n'
            skill.write_text(original, encoding='utf-8')
            value = {'quantity': 1}
            options = dict(skill_path=skill, trigger_input=value)
            receipt = quickstart.initialize_quickstart_workspace(root, **options, dry_run=True, show_preview_checksum=True)
            provision = quickstart._provision_service_workspace
            def after_review(*args, **kwargs):
                skill.write_text(original.replace('Original decision', 'Different decision'), encoding='utf-8')
                value['quantity'] = 2
                return provision(*args, **kwargs)
            with patch.object(quickstart, '_provision_service_workspace', side_effect=after_review):
                run = quickstart.initialize_quickstart_workspace(root, **options, expected_preview_checksum=receipt['preview_checksum'])
            control = LocalControlPlane(root / 'state', storage='sqlite')
            saved = control.get_run(run['run_id'])
            self.assertEqual((saved['status'], saved['context']['input']), ('waiting', {'quantity': 1}))
            self.assertEqual(Path(run['skill_file']).read_text(encoding='utf-8'), original)
            published = control.get_workflow(run['workflow_id'], run['workflow_version'])
            self.assertIn('Original decision', [node.get('title') for node in published['nodes']])
