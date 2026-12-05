"""Read-only preflight from the same Skill authors edit; DSL remains authoritative."""
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from unittest.mock import patch

from skill2workflow.cli import main


def invoke(*args, supplied=b''):
    out, err = StringIO(), StringIO()
    with TextIOWrapper(BytesIO(supplied), encoding='utf-8') as stream, \
            patch('sys.stdin', stream), redirect_stdout(out), redirect_stderr(err):
        try:
            code = main(list(map(str, args)))
        except SystemExit as usage:
            code = usage.code
    return code, out.getvalue(), err.getvalue()


class SkillPreflightTests(unittest.TestCase):
    def test_shadowed_steps_are_disclosed_in_text_or_refused_before_input_or_compilation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / 'private-name.md'
            skill.write_text('## Steps\n1. Ask for approval\n2. Run private CRM command\n\n'
                            '## Verification Checklist\nNot a list.\n', encoding='utf-8')
            flags = ['--http-request-checks']
            code, text, err = invoke('preflight', '--skill', skill, *flags, '--format', 'text')
            self.assertEqual((code, err), (0, ''))
            self.assertEqual(text.splitlines()[0], 'READY')
            self.assertIn('no authored steps', text.splitlines()[1])
            self.assertIn('--require-ordered-steps', text)
            self.assertNotIn('private', text)
            code, plain, err = invoke('preflight', '--skill', skill, *flags)
            self.assertEqual((code, err), (0, ''))
            self.assertTrue(json.loads(plain)['ready'])
            dsl = root / 'draft.json'
            self.assertEqual(invoke('compile', skill, '-o', dsl), (0, '', ''))
            self.assertEqual(invoke('preflight', dsl, *flags), (0, plain, ''))
            self.assertNotIn('no authored steps', invoke('preflight', dsl, '--format', 'text')[1])

            expected = invoke('compile', skill, '--require-ordered-steps')
            self.assertEqual(expected[:2], (1, ''))
            self.assertIn('Checklist heading at line 5', expected[2])
            with patch('skill2workflow.compiler.compile_ir_to_workflow') as compile_ir, \
                    patch('skill2workflow.cli._read_local_input_stdin') as stdin, \
                    patch('skill2workflow.cli._load_json') as load_file:
                for source in (['--input-stdin'], ['--input', root / 'absent.json']):
                    self.assertEqual(invoke('preflight', '--skill', skill, '--require-ordered-steps', *flags, *source),
                                     expected)
                compile_ir.assert_not_called()
                stdin.assert_not_called()
                load_file.assert_not_called()
            self.assertEqual(set(root.iterdir()), {skill, dsl})

    def test_fallback_notice_does_not_hide_a_blocked_input_or_change_any_json_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill, dsl = root / 'SKILL.md', root / 'draft.json'
            skill.write_text('<!-- skill2workflow: input_schema {"type":"object","properties":{"id":{"type":"string"}},'
                             '"required":["id"]} -->\n\nNarrative only.\n', encoding='utf-8')
            self.assertEqual(invoke('compile', skill, '-o', dsl), (0, '', ''))
            for profile in ([], ['--http-mapping-checks'], ['--http-request-checks']):
                args = [*profile, '--input-stdin']
                plain = invoke('preflight', dsl, *args, supplied=b'{}')
                self.assertEqual(invoke('preflight', '--skill', skill, *args, supplied=b'{}'), plain)
                self.assertEqual(plain[0], 1)
                code, text, err = invoke('preflight', '--skill', skill, *args, '--format', 'text', supplied=b'{}')
                self.assertEqual((code, err), (1, ''))
                self.assertEqual(text.splitlines()[0], 'BLOCKED')
                self.assertIn('no authored steps', text.splitlines()[1])
                self.assertIn('input: invalid', text)

    def test_strict_preflight_checks_the_corrected_source_once_and_keeps_normal_report_and_http_exit(self):
        from skill2workflow import parser
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / 'SKILL.md'
            for step, ready in (
                    ('Review skill guidance', True),  # Same title as the generated fallback.
                    ('Run CRM update command', True),
                    ('Update CRM <!-- skill2workflow: http {"request":{"url":"https://example.invalid/changes"}} -->', True)):
                skill.write_text('## Checklist\n1. ' + step + '\n', encoding='utf-8')
                for fmt in ('text', 'json'):
                    args = ['preflight', '--skill', skill, '--http-request-checks', '--input-stdin', '--format', fmt]
                    normal = invoke(*args, supplied=b'{}')
                    with patch.object(parser, 'read_skill_text', wraps=parser.read_skill_text) as read, \
                            patch.object(parser, 'parse_skill_text', wraps=parser.parse_skill_text) as parse:
                        self.assertEqual(invoke(*args, '--require-ordered-steps', supplied=b'{}'), normal)
                        read.assert_called_once_with(skill)
                        parse.assert_called_once()
                    self.assertEqual(normal[0], 0 if ready else 1)
                    self.assertNotIn('no authored steps', normal[1])
            self.assertEqual(list(Path(tmp).iterdir()), [skill])

    def test_strict_mode_needs_markdown_source_and_preserves_bundled_example_reports(self):
        from skill2workflow.example_skills import EXAMPLE_SKILL_NAMES
        with patch('skill2workflow.cli._load_json', side_effect=AssertionError('file read')):
            code, out, err = invoke('preflight', 'missing.workflow.json', '--require-ordered-steps')
            self.assertEqual((code, out), (2, ''))
            self.assertIn('--require-ordered-steps requires --skill or --example', err)
        for name in EXAMPLE_SKILL_NAMES:
            args = ['preflight', '--example', name, '--http-request-checks']
            self.assertEqual(invoke(*args, '--require-ordered-steps'), invoke(*args))
        for args in (['bundle-preflight', 'unused.s2w'], ['service-workflow-preflight', 'unused', '--version', '1',
                     '--service-url', 'http://127.0.0.1:1', '--auth-token-file', 'unused']):
            code, out, err = invoke(*args, '--require-ordered-steps')
            self.assertEqual((code, out), (2, ''))
            self.assertIn('unrecognized arguments: --require-ordered-steps', err)

    def test_legacy_placeholder_and_shipped_source_use_the_same_report_as_compile_then_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill, dsl = root / 'SKILL.md', root / 'compiled.json'
            code, source, err = invoke('example-skill', 'sales-follow-up')
            self.assertEqual((code, err), (0, ''))
            line = next(line for line in source.splitlines() if 'Run CRM update command' in line)
            legacy_source = source.replace(line, line.split(' <!-- skill2workflow:', 1)[0])
            skill.write_text(legacy_source, encoding='utf-8')
            args = ['--http-request-checks']
            for fixed in (False, True):
                if fixed:
                    skill.write_text(source, encoding='utf-8')
                self.assertEqual(invoke('compile', skill, '--legacy-inference', '-o', dsl), (0, '', ''))
                code, result, err = invoke('preflight', dsl, *args)
                self.assertEqual((code, err), (0 if fixed else 1, ''))
                self.assertEqual(invoke('preflight', '--skill', skill, '--legacy-inference', *args), (code, result, err))
                report = json.loads(result)
                self.assertIs(report['ready'], fixed)
                self.assertEqual([r['status'] for r in report['http_requests']], ['configured' if fixed else 'missing_request'])
                _, guidance, _ = invoke('preflight', '--skill', skill, '--legacy-inference', *args, '--format', 'text')
                if fixed:
                    self.assertNotIn('Skill correction:', guidance)
                    self.assertEqual(invoke('preflight', '--example', 'sales-follow-up', '--legacy-inference', *args), (code, result, err))
                else:
                    self.assertIn('recorded Skill line 19', guidance)
                    self.assertIn('DSL /nodes/4/connector/request', guidance)
                    self.assertIn('Skill correction:', guidance)
                    self.assertIn('example-skill http-action-flow', guidance)
            self.assertEqual(set(root.iterdir()), {skill, dsl})

    def test_all_profiles_and_piped_input_match_the_compiled_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill, dsl = root / 'SKILL.md', root / 'workflow.json'
            skill.write_text(invoke('example-skill', 'http-action-flow')[1], encoding='utf-8')
            self.assertEqual(invoke('compile', skill, '-o', dsl)[0], 0)
            supplied = b'{"title":"private-sample","record_id":"demo"}'
            with patch('socket.getaddrinfo') as dns, patch('urllib.request.urlopen') as http:
                for profile in ([], ['--http-mapping-checks'], ['--http-request-checks']):
                    for args in (profile, [*profile, '--input-stdin']):
                        expected = invoke('preflight', dsl, *args, supplied=supplied)
                        self.assertEqual(expected[0], int('--input-stdin' not in args))
                        self.assertNotIn('private-sample', expected[1])
                        self.assertEqual(invoke('preflight', '--example', 'http-action-flow', *args, supplied=supplied), expected)
                        self.assertEqual(invoke('preflight', '--skill', skill, *args, supplied=supplied), expected)
                dns.assert_not_called()
                http.assert_not_called()
            self.assertEqual(set(root.iterdir()), {skill, dsl})

    def test_requires_exactly_one_source_and_refuses_invalid_skill_before_reading_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.md'
            bad.write_text('---\nname: one\nname: private-canary\n---\n', encoding='utf-8')
            for sources in ([], [bad, '--skill', bad], ['--skill', bad, '--example', 'approval-flow'],
                            ['--example', 'approval-flow', bad], ['--example', 'not-bundled']):
                code, out, err = invoke('preflight', *sources)
                self.assertEqual((code, out), (2, ''), sources)
            with patch('skill2workflow.cli._read_local_input_stdin', side_effect=AssertionError('input read')):
                code, out, err = invoke('preflight', '--skill', bad, '--input-stdin')
            self.assertEqual((code, out), (1, ''))
            self.assertNotIn('private-canary', err)
            self.assertIn('frontmatter', err.lower())
            self.assertEqual(list(Path(tmp).iterdir()), [bad])

    def test_fix_the_indicated_assertion_mapping_without_changing_valid_input(self):
        schema = {'type': 'object', 'properties': {'customer': {'type': 'object',
                  'properties': {'id': {'type': 'string'}}}}}
        declaration = {'request': {'url': 'https://example.invalid/status', 'input_mapping': [
            {'from': '/input/customer/id', 'to': '/query/first'},
            {'from': '/input/customer', 'to': '/query/private-key'},
        ]}, 'assertions': [{'path': '/done', 'equals': True}]}
        raw = b'{"customer":{"id":"private-value"}}'
        with tempfile.TemporaryDirectory() as tmp, patch('skill2workflow.connectors._open_http_request') as transport:
            skill = Path(tmp) / 'SKILL.md'
            for fixed in (False, True):
                if fixed:
                    declaration['request']['input_mapping'][1]['from'] = '/input/customer/id'
                skill.write_text('# Review\n<!-- skill2workflow: input_schema ' + json.dumps(schema)
                                 + ' -->\n## Steps\n1. Approve <!-- skill2workflow: human_gate -->\n'
                                 + '2. Verify <!-- skill2workflow: http_assert ' + json.dumps(declaration) + ' -->\n',
                                 encoding='utf-8')
                code, text, err = invoke('preflight', '--skill', skill, '--http-request-checks', '--input-stdin',
                                         '--format', 'text', supplied=raw)
                self.assertEqual((code, err), (0 if fixed else 1, ''))
                self.assertIn('input: valid', text)
                self.assertNotIn('private-', text)
                if fixed:
                    self.assertTrue(text.startswith('READY\n'))
                    self.assertNotIn('Source field:', text)
                else:
                    self.assertIn('Source field: /nodes/2/connector/request/input_mapping/1/from (recorded Skill line 5).', text)
                    self.assertIn('declared as a JSON object; choose a scalar source', text)
            transport.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [skill])

    def test_a_json_download_is_not_reported_ready_as_an_empty_markdown_skill(self):
        fixtures = Path(__file__).resolve().parents[1] / 'examples' / 'workflows'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'renamed.md'
            for suffix in ('workflow.json', 'litegraph.json'):
                path.write_bytes(b'\xef\xbb\xbf  ' + (fixtures / ('sales-follow-up.' + suffix)).read_bytes())
                for strict in ([], ['--require-ordered-steps']):
                    with patch('skill2workflow.cli._read_local_input_stdin', side_effect=AssertionError('input read')):
                        code, out, err = invoke('preflight', '--skill', path, '--input-stdin', '--http-request-checks', *strict)
                    self.assertEqual((code, out), (1, ''))
                    self.assertIn('without --skill', err)
                    self.assertIn('Save DSL', err)
                    self.assertNotIn('sales-follow-up', err)
            # Brackets and JSON snippets can still be Markdown, regardless of the filename.
            path.write_text('[Checklist](#steps)\n\n## Steps\n1. Review the request\n\n```json\n{}\n```\n', encoding='utf-8')
            self.assertEqual(invoke('preflight', '--skill', path)[0], 0)
