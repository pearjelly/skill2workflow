"""Fresh Skill explanations must describe the same DSL the compiler emits."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.test_skill_preflight import invoke


NOTES = ('--format', 'text', '--execution-notes')


class SkillExplanationTests(TestCase):
    def test_bundled_and_copied_skills_match_the_saved_plan_and_trace_the_real_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, saved = root / 'private-copy.md', root / 'workflow.json'
            code, markdown, err = invoke('example-skill', 'http-action-flow')
            self.assertEqual((code, err), (0, ''))
            source.write_text(markdown, encoding='utf-8')
            self.assertEqual(invoke('compile', source, '-o', saved)[0], 0)
            for fmt in ([], ['--format', 'text']):
                plan = invoke('explain', saved, *fmt)
                self.assertEqual(plan[0], 0)
                self.assertEqual(invoke('explain', '--skill', source, *fmt), plan)
                self.assertEqual(invoke('explain', '--example', 'http-action-flow', *fmt), plan)
            with patch('socket.getaddrinfo', side_effect=AssertionError('network access')):
                local = invoke('explain', '--skill', source, *NOTES)
                self.assertEqual(local, invoke('explain', '--example', 'http-action-flow', *NOTES))
            code, text, err = local
            self.assertEqual((code, err), (0, ''))
            self.assertIn('4 ordered steps; 3 explicitly annotated', text)
            for line, origin, behavior in ((20, 'explicit annotation', 'waits for'), (21, 'explicit annotation', 'attempts the declared'),
                                           (22, 'explicit annotation', 'checks the declared'), (23, 'inferred from text', 'records progress only')):
                row, = [r for r in text.splitlines() if f'[Skill line {line}; {origin}]' in r]
                self.assertIn(behavior, row)
            for private in (str(source), 'task_api_token', 'example.invalid', 'Authorization'):
                self.assertNotIn(private, text)
            self.assertNotIn('explicit annotation', invoke('explain', saved, *NOTES)[1])
            self.assertEqual(set(root.iterdir()), {source, saved})

    def test_editing_an_inferred_action_updates_the_line_and_dispatch_note_without_a_workflow_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'SKILL.md'
            path.write_text('## Steps\n1. Ask for approval\n2. Run shell command\n', encoding='utf-8')
            code, text, err = invoke('explain', '--skill', path, *NOTES)
            self.assertEqual((code, err), (0, ''))
            row, = [r for r in text.splitlines() if '[Skill line 3; inferred from text]' in r]
            self.assertIn('records progress only', row)
            self.assertEqual(invoke('preflight', '--skill', path, '--http-request-checks')[0], 0)
            legacy = invoke('explain', '--skill', path, '--legacy-inference', *NOTES)
            self.assertEqual((legacy[0], legacy[2]), (0, ''))
            self.assertIn('HTTP request is missing', legacy[1])
            self.assertEqual(invoke('preflight', '--skill', path, '--legacy-inference', '--http-request-checks')[0], 1)
            path.write_text('## Steps\n1. Ask for approval\n\n2. Submit <!-- skill2workflow: http '
                            '{"request":{"url":"https://example.invalid/review"}} -->\n', encoding='utf-8')
            code, text, err = invoke('explain', '--skill', path, *NOTES)
            self.assertEqual((code, err), (0, ''))
            row, = [r for r in text.splitlines() if '[Skill line 4; explicit annotation]' in r]
            self.assertIn('attempts the declared HTTP request', row)
            self.assertNotIn('HTTP request is missing', text)
            self.assertEqual(invoke('preflight', '--skill', path, '--http-request-checks')[0], 0)
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_narrative_only_source_exposes_generated_fallback_without_inventing_a_line(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'SKILL.md'
            path.write_text('# Overview\nA private-only narrative.\n', encoding='utf-8')
            code, text, err = invoke('explain', '--skill', path, *NOTES)
            self.assertEqual((code, err), (0, ''))
            self.assertIn('No supported ordered steps', text)
            self.assertIn('generated review step', text)
            self.assertIn('## Checklist', text)
            self.assertNotIn('[Skill line ', text)
            self.assertNotIn('private-only', text)

    def test_lines_come_from_one_parse_and_not_from_fenced_documentation(self):
        from skill2workflow.parser import read_skill_text

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'manual.md'
            source.write_bytes(('\ufeff# Notes\r\n```markdown\r\n## Checklist\r\n'
                                '1. Decoy <!-- skill2workflow: human_gate -->\r\n```\r\n'
                                '## Steps\r\n1. Ask for approval\r\n2. Validate results\r\n').encode('utf-8'))
            with patch('skill2workflow.parser.read_skill_text', wraps=read_skill_text) as read:
                code, text, err = invoke('explain', '--skill', source, *NOTES)
                read.assert_called_once_with(source)
            self.assertEqual((code, err), (0, ''))
            self.assertIn('2 ordered steps; 0 explicitly annotated', text)
            self.assertIn('[Skill line 7; inferred from text]: waits for', text)
            self.assertIn('[Skill line 8; inferred from text]: records progress only; does not verify', text)
            self.assertNotIn('Decoy', text)

    def test_requires_exactly_one_source_and_does_not_interpret_json_as_markdown(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / 'anything.md'
            file.write_text(json.dumps({'private-canary': 1}), encoding='utf-8')
            for args in ([], [file, '--skill', file], ['--example', 'approval-flow', '--skill', file],
                         ['--example', 'private-canary'], ['--example', 'http-connector']):
                code, out, err = invoke('explain', *args)
                self.assertEqual((code, out), (2, ''))
                self.assertNotIn('private-canary', err)
            code, out, err = invoke('explain', '--skill', file, *NOTES)
            self.assertEqual((code, out), (1, ''))
            self.assertIn('without --skill', err)
            self.assertNotIn('private-canary', err)
