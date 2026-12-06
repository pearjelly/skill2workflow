import ast
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.parser import parse_skill_text
from tests import test_ui as ui_tests


VERSION = 'skill2workflow-skill-compile-diagnostic-0.1.0'
EXTENDED_VERSION = 'skill2workflow-skill-compile-diagnostic-0.2.0'
HTTP_VERSION = 'skill2workflow-skill-compile-diagnostic-0.3.0'
DUPLICATE = '---\nname: reviewed\ndescription: Synthetic example.\nname: private-value-canary\n---\n## Steps\n1. Review\n'


class SkillCompileDiagnosticTests(TestCase):
    def test_local_compile_checks_the_emitted_dsl_once_for_each_schema_version(self):
        from skill2workflow.compiler import validate_workflow_structured

        sources = (
            ('## Steps\n1. Review the report\n', '0.1.0'),
            ('## Steps\n1. Wait <!-- skill2workflow: timer {"delay_ms":1} -->\n', '0.3.0'),
        )
        for source, version in sources:
            with self.subTest(version=version), patch('skill2workflow.compiler.validate_workflow_structured',
                                                      wraps=validate_workflow_structured) as checked, \
                    patch('skill2workflow.api.authoring.validate_workflow_structured', checked):
                status, raw = self.post(source)
                self.assertEqual(status, 200)
                result = json.loads(raw)
                self.assertEqual(result['workflow']['schema_version'], version)
                checked.assert_called_once_with(result['workflow'])

    def test_wire_and_legacy_python_profiles_select_the_same_diagnostic(self):
        from skill2workflow.frontmatter import (
            FrontmatterError, SkillCommentError, SkillFenceError, SkillHttpSchemeError,
            SkillHttpTargetError, SkillNumberPrecisionError, skill_compile_diagnostic,
        )

        reasons = (
            (FrontmatterError('frontmatter_invalid', 2), 'frontmatter_invalid'),
            (SkillFenceError(2), 'unclosed_fence'),
            (SkillHttpSchemeError(2), 'http_scheme_case'),
            (SkillHttpTargetError(2), 'http_target_unescaped'),
            (SkillCommentError('private detail', 'ambiguous_html_comment', 2), 'ambiguous_html_comment'),
            (SkillNumberPrecisionError(2), 'number_precision_loss'),
        )
        flags = ('extended', 'http_extended', 'target_extended', 'comment_extended', 'number_extended')
        for level in range(6):
            for introduced, (error, code) in enumerate(reasons):
                with self.subTest(level=level, code=code):
                    existing = skill_compile_diagnostic(error, **dict.fromkeys(flags[:level], True))
                    self.assertEqual(existing, {
                        'schema_version': f'skill2workflow-skill-compile-diagnostic-0.{level + 1}.0',
                        'code': code if introduced <= level else 'skill_invalid',
                        'line': 2 if introduced <= level else None,
                    })
                    self.assertEqual(skill_compile_diagnostic(error, version=f'0.{level + 1}.0'), existing)

    def test_number_precision_diagnostic_is_opt_in_and_source_free(self):
        from tests.test_skill_number_precision import source
        for kind in ('http_assert', 'http', 'input_schema'):
            for version in (None, '0.2.0', '0.3.0', '0.4.0', '0.5.0', '0.6.0'):
                with self.subTest(kind=kind, version=version):
                    status, raw = self.post(source(kind, '0.10000000000000001'), True, version)
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(raw), {'error': 'skill compile rejected', 'diagnostic': {
                        'schema_version': 'skill2workflow-skill-compile-diagnostic-' + (version or '0.1.0'),
                        'code': 'number_precision_loss' if version == '0.6.0' else 'skill_invalid',
                        'line': (4 if kind == 'input_schema' else 5) if version == '0.6.0' else None}})
                    self.assertNotIn(b'private-', raw)
                    self.assertNotIn(b'0.10000000000000001', raw)
        self.assertEqual(self.post(source('http_assert', '0.1'), True, '0.6.0'),
                         self.post(source('http_assert', '0.1')))

    def test_number_diagnostic_schema_adds_only_one_reason(self):
        root = Path(__file__).resolve().parent.parent / 'schemas'
        old = json.loads((root / 'skill-compile-diagnostic-0.5.0.schema.json').read_text())
        new = json.loads((root / 'skill-compile-diagnostic-0.6.0.schema.json').read_text())
        self.assertEqual(set(new['properties']['code']['enum']) - set(old['properties']['code']['enum']), {'number_precision_loss'})
        self.assertEqual(new['properties']['line'], old['properties']['line'])
        self.assertEqual(new['required'], old['required'])
        self.assertFalse(new['additionalProperties'])

    def test_number_diagnostic_preserves_prior_reasons_and_checks_evidence(self):
        from skill2workflow.frontmatter import (SkillNumberPrecisionError, SkillCommentError, SkillFenceError,
                                               SkillHttpSchemeError, SkillHttpTargetError, skill_compile_diagnostic)
        version = 'skill2workflow-skill-compile-diagnostic-0.6.0'
        for error, code in ((SkillNumberPrecisionError(2), 'number_precision_loss'),
                            (SkillCommentError('private-canary', 'unclosed_html_comment', 2), 'unclosed_html_comment'),
                            (SkillFenceError(2), 'unclosed_fence'), (SkillHttpSchemeError(2), 'http_scheme_case'),
                            (SkillHttpTargetError(2), 'http_target_unescaped')):
            self.assertEqual(skill_compile_diagnostic(error, number_extended=True),
                             {'schema_version': version, 'code': code, 'line': 2})
        for line in (None, True, 0, -1, 2097154, 'private-canary', []):
            error = SkillNumberPrecisionError(line)
            error.args = ('private-exception-canary',)
            self.assertEqual(skill_compile_diagnostic(error, number_extended=True),
                             {'schema_version': version, 'code': 'skill_invalid', 'line': None})

    def test_comment_diagnostics_are_opt_in_bounded_and_source_free(self):
        cases = (
            ('## Steps\n1. Prepare\n<!-- private-canary\n', 'unclosed_html_comment', 3),
            ('## Steps\n1. Prepare <!-- private-canary\n', 'unclosed_html_comment', 2),
            ('## Steps\n1. Prepare\n<!-- one\n--> <!-- private-canary\n', 'unclosed_html_comment', 4),
            ('## Steps\n1. Prepare\n<!-- private-canary --> visible\n', 'ambiguous_html_comment', 3),
            ('## Steps\n1. <!-- private-canary\n--> visible\n', 'ambiguous_html_comment', 3),
            ('## Steps\n1. Prepare <!-- private-canary\n--> visible\n', 'ambiguous_html_comment', 3),
        )
        for source, code, line in cases:
            for version in (None, '0.2.0', '0.3.0', '0.4.0', '0.5.0'):
                with self.subTest(code=code, version=version, line=line):
                    status, raw = self.post(source, True, version)
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(raw)['diagnostic'], {
                        'schema_version': 'skill2workflow-skill-compile-diagnostic-' + (version or '0.1.0'),
                        'code': code if version == '0.5.0' else 'skill_invalid',
                        'line': line if version == '0.5.0' else None})
                    self.assertNotIn(b'private-canary', raw)
        source = '## Steps\n1. Review\n'
        self.assertEqual(self.post(source, True, '0.5.0'), self.post(source))

    def test_comment_diagnostic_schema_is_an_additive_extension(self):
        root = Path(__file__).resolve().parent.parent / 'schemas'
        old = json.loads((root / 'skill-compile-diagnostic-0.4.0.schema.json').read_text())
        new = json.loads((root / 'skill-compile-diagnostic-0.5.0.schema.json').read_text())
        self.assertEqual(new['properties']['schema_version']['const'], 'skill2workflow-skill-compile-diagnostic-0.5.0')
        self.assertEqual(set(new['properties']['code']['enum']) - set(old['properties']['code']['enum']),
                         {'unclosed_html_comment', 'ambiguous_html_comment'})
        self.assertEqual(new['properties']['line'], old['properties']['line'])
        self.assertEqual(new['required'], old['required'])
        self.assertFalse(new['additionalProperties'])

    def test_comment_diagnostic_keeps_prior_reasons_and_rejects_invalid_evidence(self):
        from skill2workflow.frontmatter import SkillCommentError, SkillFenceError, SkillHttpSchemeError, SkillHttpTargetError, skill_compile_diagnostic
        version = 'skill2workflow-skill-compile-diagnostic-0.5.0'
        for error, code in ((SkillFenceError(2), 'unclosed_fence'),
                            (SkillHttpSchemeError(2), 'http_scheme_case'),
                            (SkillHttpTargetError(2), 'http_target_unescaped')):
            self.assertEqual(skill_compile_diagnostic(error, comment_extended=True),
                             {'schema_version': version, 'code': code, 'line': 2})
        for code, line in (('unclosed_html_comment', True), ('unclosed_html_comment', 0),
                           ('unclosed_html_comment', 2097154), ('private-canary', 2),
                           (None, 2)):
            result = skill_compile_diagnostic(SkillCommentError('private-message', code, line), comment_extended=True)
            self.assertEqual(result, {'schema_version': version, 'code': 'skill_invalid', 'line': None})

    def test_inline_comment_compile_boundary_is_value_free(self):
        text = ('---\nname: reviewed\n---\n## Steps\n1. Prepare <!-- private-hidden\n'
                '2. private-canary approve\n-->\n2. Deliver\n')
        status, raw = self.post(text, True)
        self.assertEqual(status, 200)
        workflow = json.loads(raw)['workflow']
        self.assertEqual([node['title'] for node in workflow['nodes'] if node['type'] == 'step'],
                         ['Prepare', 'Deliver'])
        self.assertNotIn(b'private-', raw)
        for suffix in ('', '--> private-visible-canary\n'):
            invalid = '## Steps\n1. Prepare <!-- private-hidden-canary\n' + suffix
            for diagnostic in (None, True):
                status, raw = self.post(invalid, diagnostic)
                self.assertEqual(status, 400)
                result = json.loads(raw)
                self.assertEqual(result['error'], 'skill compile rejected')
                if diagnostic:
                    self.assertEqual(result['diagnostic'], {'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
                self.assertNotIn(b'private-', raw)
        with TemporaryDirectory(prefix='private-path-canary-') as tmp:
            source, output = Path(tmp) / 'SKILL.md', Path(tmp) / 'workflow.json'
            source.write_text(text, encoding='utf-8')
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 0)
            compiled = output.read_text(encoding='utf-8')
            self.assertNotIn('private-hidden', compiled)
            self.assertNotIn('private-canary', compiled)
            output.unlink()
            source.write_text('## Steps\n1. Prepare <!-- private-hidden\n--> private-visible\n', encoding='utf-8')
            stderr = StringIO()
            with redirect_stdout(StringIO()), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 1)
            self.assertEqual(stderr.getvalue().strip(),
                             'SKILL.md inline comment closing line must not contain visible text or declarations')
            self.assertFalse(output.exists())
            self.assertNotIn('private-', stderr.getvalue())

    def test_standalone_comment_trailing_text_is_refused_without_disclosure(self):
        text = ('---\nname: reviewed\n---\n## Steps\n1. Prepare\n'
                '<!-- private-hidden-canary --> <!-- skill2workflow: workflow_version 1.0.0 -->\n')
        for version in (None, '0.2.0', '0.3.0', '0.4.0'):
            status, raw = self.post(text, True, version)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw)['diagnostic'], {
                'schema_version': 'skill2workflow-skill-compile-diagnostic-' + (version or '0.1.0'),
                'code': 'skill_invalid', 'line': None})
            self.assertNotIn(b'private-hidden-canary', raw)
        with TemporaryDirectory(prefix='private-path-canary-') as tmp:
            source, output = Path(tmp) / 'SKILL.md', Path(tmp) / 'workflow.json'
            source.write_text(text, encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertEqual(stderr.getvalue().strip(),
                             'SKILL.md standalone comment must not share a line with visible text or declarations')
            self.assertNotIn('private-', stderr.getvalue())
            self.assertFalse(output.exists())

    def test_list_comment_compile_boundary_is_value_free_and_compatible(self):
        text = ('---\nname: reviewed\n---\n## Steps\n1. Prepare\n'
                '2. <!-- private-hidden-canary\n3. approve\n-->\n'
                '2. <!-- note --> Deliver <!-- skill2workflow: human_gate -->\n')
        status, raw = self.post(text, True)
        self.assertEqual(status, 200)
        nodes = json.loads(raw)['workflow']['nodes']
        self.assertEqual([(node['title'], node['type']) for node in nodes if node['title'] in ('Prepare', 'Deliver')],
                         [('Prepare', 'step'), ('Deliver', 'human_gate')])
        self.assertNotIn(b'private-hidden-canary', raw)
        for suffix in ('', '--> private-visible-canary\n'):
            invalid = '## Steps\n1. <!-- private-hidden-canary\n' + suffix
            for diagnostic in (None, True):
                status, raw = self.post(invalid, diagnostic)
                self.assertEqual(status, 400)
                result = json.loads(raw)
                self.assertEqual(result['error'], 'skill compile rejected')
                if diagnostic:
                    self.assertEqual(result['diagnostic'], {'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
                else:
                    self.assertEqual(set(result), {'error'})
                self.assertNotIn(b'private-', raw)
        with TemporaryDirectory(prefix='private-path-canary-') as tmp:
            source, output = Path(tmp) / 'SKILL.md', Path(tmp) / 'workflow.json'
            source.write_text(text, encoding='utf-8')
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 0)
            compiled = output.read_text(encoding='utf-8')
            self.assertNotIn('private-hidden-canary', compiled)
            self.assertTrue(any(node['title'] == 'Deliver' and node['type'] == 'human_gate'
                                for node in json.loads(compiled)['nodes']))
            output.unlink()
            source.write_text('## Steps\n1. <!-- private-hidden-canary\n--> private-visible-canary\n', encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertEqual(stderr.getvalue().strip(), 'SKILL.md list comment closing line must not contain visible text')
            self.assertFalse(output.exists())
            self.assertNotIn('private-', stderr.getvalue())

    def test_html_comment_compile_boundary_is_value_free_and_compatible(self):
        hidden = ('---\nname: reviewed\n---\n## Steps\n1. Prepare\n'
                  '<!--\n2. private-hidden-canary approve\n-->\n2. Deliver\n')
        status, raw = self.post(hidden)
        self.assertEqual(status, 200)
        response = json.loads(raw)
        self.assertEqual([node['title'] for node in response['workflow']['nodes'] if node['type'] == 'step'],
                         ['Prepare', 'Deliver'])
        self.assertNotIn(b'private-hidden-canary', raw)
        unclosed = hidden.replace('-->\n2. Deliver\n', '')
        for diagnostic in (None, True):
            status, raw = self.post(unclosed, diagnostic)
            self.assertEqual(status, 400)
            result = json.loads(raw)
            self.assertEqual(result['error'], 'skill compile rejected')
            if diagnostic:
                self.assertEqual(result['diagnostic'], {'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
            else:
                self.assertEqual(set(result), {'error'})
            self.assertNotIn(b'private-hidden-canary', raw)
        with TemporaryDirectory(prefix='private-path-canary-') as tmp:
            source, output = Path(tmp) / 'SKILL.md', Path(tmp) / 'workflow.json'
            source.write_text(unclosed, encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertEqual(stderr.getvalue().strip(), 'Unclosed SKILL.md HTML comment')
            self.assertFalse(output.exists())
            self.assertNotIn('private-', stderr.getvalue())

    def test_http_target_diagnostic_reports_raw_tabs_even_with_query_mapping(self):
        for kind in ('http', 'http_assert'):
            config = {'request': {'url': 'https://example.invalid/path?q=private-canary\tvalue',
                                  'input_mapping': [{'from': '/input/q', 'to': '/query/q'}]}}
            if kind == 'http_assert':
                config['assertions'] = [{'path': '/ok', 'equals': True}]
            text = '## Steps\n1. Check <!-- skill2workflow: ' + kind + ' ' + json.dumps(config) + ' -->\n'
            with self.subTest(kind=kind):
                status, raw = self.post(text, True, '0.4.0')
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw)['diagnostic'], {
                    'schema_version': 'skill2workflow-skill-compile-diagnostic-0.4.0',
                    'code': 'http_target_unescaped', 'line': 2})
                self.assertNotIn(b'private-canary', raw)

    def test_http_target_diagnostic_is_opt_in_and_preserves_older_responses(self):
        for kind in ('http', 'http_assert'):
            config = {'request': {'url': 'https://example.invalid/private-path-canary space'}}
            if kind == 'http_assert':
                config['assertions'] = [{'path': '/ok', 'equals': True}]
            text = '---\nname: example\n---\n## Steps\n1. Check <!-- skill2workflow: ' + kind + ' ' + json.dumps(config) + ' -->\n'
            for version in (None, '0.2.0', '0.3.0', '0.4.0'):
                with self.subTest(kind=kind, version=version):
                    status, raw = self.post(text, True, version)
                    self.assertEqual(status, 400)
                    diagnostic = json.loads(raw)['diagnostic']
                    self.assertEqual(diagnostic, {
                        'schema_version': 'skill2workflow-skill-compile-diagnostic-' + (version or '0.1.0'),
                        'code': 'http_target_unescaped' if version == '0.4.0' else 'skill_invalid',
                        'line': 5 if version == '0.4.0' else None})
                    self.assertNotIn(b'private-path-canary', raw)

    def test_http_target_cli_recovery_is_source_free(self):
        with TemporaryDirectory(prefix='private-path-canary-') as temporary:
            root = Path(temporary)
            source = root / 'SKILL.md'
            source.write_text('## Steps\n1. Send <!-- skill2workflow: http '
                              '{"request":{"url":"https://example.invalid/private-value-canary space"}} -->\n')
            for arguments in (['compile', str(source)],
                              ['quickstart', '--skill', str(source), '--root', str(root / 'workspace'), '--dry-run']):
                stdout, stderr = StringIO(), StringIO()
                with self.subTest(command=arguments[0]), redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(arguments), 1)
                self.assertEqual(stdout.getvalue(), '')
                self.assertIn('line 2', stderr.getvalue())
                self.assertIn('percent-encode', stderr.getvalue().lower())
                self.assertIn('remove literal tabs', stderr.getvalue().lower())
                self.assertNotIn('private-value-canary', stderr.getvalue())
                self.assertNotIn(temporary, stderr.getvalue())
                self.assertFalse((root / 'workspace').exists())

    def test_target_diagnostic_schema_preserves_previous_codes_and_bounds(self):
        from skill2workflow.frontmatter import SkillHttpTargetError, skill_compile_diagnostic
        root = Path(__file__).resolve().parents[1] / 'schemas'
        previous = json.loads((root / 'skill-compile-diagnostic-0.3.0.schema.json').read_text())
        current = json.loads((root / 'skill-compile-diagnostic-0.4.0.schema.json').read_text())
        self.assertEqual(current['properties']['schema_version']['const'],
                         'skill2workflow-skill-compile-diagnostic-0.4.0')
        self.assertEqual(set(current['properties']['code']['enum']),
                         set(previous['properties']['code']['enum']) | {'http_target_unescaped'})
        self.assertEqual(current['required'], previous['required'])
        self.assertEqual(current['properties']['line'], previous['properties']['line'])
        self.assertFalse(current['additionalProperties'])
        for line in (None, True, -1, 2097154, 'private-canary'):
            self.assertEqual(skill_compile_diagnostic(SkillHttpTargetError(line), target_extended=True),
                             {'schema_version': 'skill2workflow-skill-compile-diagnostic-0.4.0',
                              'code': 'skill_invalid', 'line': None})
        status, raw = self.post(DUPLICATE, True, '0.4.0')
        self.assertEqual(json.loads(raw)['diagnostic']['code'], 'frontmatter_duplicate_key')
        status, raw = self.post('## Steps\n1. Review\n~~~\nprivate-source-canary\n', True, '0.4.0')
        self.assertEqual(json.loads(raw)['diagnostic']['code'], 'unclosed_fence')
        text = '## Steps\n1. Check <!-- skill2workflow: http {"request":{"url":"HTTPS://example.invalid"}} -->\n'
        status, raw = self.post(text, True, '0.4.0')
        self.assertEqual(json.loads(raw)['diagnostic']['code'], 'http_scheme_case')

    def test_http_scheme_diagnostic_is_opt_in_source_free_and_actionable(self):
        for kind in ('http', 'http_assert'):
            config = {'request': {'url': 'HTTPS://private-url-canary.invalid'}}
            if kind == 'http_assert':
                config['assertions'] = [{'path': '/ok', 'equals': True}]
            text = '---\r\nname: example\r\n---\r\n## Steps\r\n1. Check <!-- skill2workflow: ' + kind + ' ' + json.dumps(config) + ' -->\r\n'
            for version in (None, '0.2.0', '0.3.0'):
                with self.subTest(kind=kind, version=version):
                    status, raw = self.post(text, True, version)
                    self.assertEqual(status, 400)
                    diagnostic = json.loads(raw)['diagnostic']
                    expected = ({'schema_version': HTTP_VERSION, 'code': 'http_scheme_case', 'line': 5}
                                if version == '0.3.0' else
                                {'schema_version': EXTENDED_VERSION if version else VERSION,
                                 'code': 'skill_invalid', 'line': None})
                    self.assertEqual(diagnostic, expected)
                    self.assertNotIn(b'private-url-canary', raw)
            with TemporaryDirectory() as temporary:
                source = Path(temporary) / 'SKILL.md'
                source.write_text(text, encoding='utf-8')
                stderr = StringIO()
                with redirect_stdout(StringIO()), redirect_stderr(stderr):
                    self.assertEqual(main(['compile', str(source)]), 1)
                self.assertIn('line 5', stderr.getvalue())
                self.assertIn('lowercase', stderr.getvalue())
                self.assertNotIn('private-url-canary', stderr.getvalue())

    def test_http_scheme_diagnostic_schema_extends_without_changing_earlier_versions(self):
        root = Path(__file__).resolve().parents[1] / 'schemas'
        old = json.loads((root / 'skill-compile-diagnostic-0.2.0.schema.json').read_text())
        new = json.loads((root / 'skill-compile-diagnostic-0.3.0.schema.json').read_text())
        self.assertEqual(new['properties']['schema_version']['const'], HTTP_VERSION)
        self.assertEqual(set(new['properties']['code']['enum']), set(old['properties']['code']['enum']) | {'http_scheme_case'})
        self.assertEqual(new['required'], old['required'])
        self.assertFalse(new['additionalProperties'])

    def test_http_diagnostic_version_preserves_prior_reasons_and_bounds_lines(self):
        status, raw = self.post(DUPLICATE, True, '0.3.0')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['diagnostic'], {
            'schema_version': HTTP_VERSION, 'code': 'frontmatter_duplicate_key', 'line': 4})
        status, raw = self.post('## Steps\n1. Review\n~~~\nsecret\n', True, '0.3.0')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['diagnostic'], {
            'schema_version': HTTP_VERSION, 'code': 'unclosed_fence', 'line': 3})
        from skill2workflow.frontmatter import SkillHttpSchemeError, skill_compile_diagnostic
        for line in (None, True, -1, 2097154, 'private-canary'):
            error = SkillHttpSchemeError(line)
            self.assertEqual(skill_compile_diagnostic(error, http_extended=True), {
                'schema_version': HTTP_VERSION, 'code': 'skill_invalid', 'line': None})

    def test_all_compiler_codes_are_projected_without_source_values(self):
        from skill2workflow.api.authoring import _local_workflow_validation_error
        root = Path(__file__).resolve().parents[1]
        codes = {'workflow_invalid', 'workflow_field_invalid', 'node_title_invalid',
                 'agent_dependency_missing', 'agent_dependency_not_dominating'}
        for filename, function in [('compiler.py', '_validation_error'), ('input_schema.py', '_error'),
                                   ('decisions.py', 'error'), ('agent_protocol.py', 'error')]:
            tree = ast.parse((root / 'src' / 'skill2workflow' / filename).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == function:
                    if filename == "compiler.py" and isinstance(node.args[0], ast.Name):
                        self.assertEqual(node.args[0].id, "code")  # Closed dependency codes above.
                        continue
                    self.assertTrue(node.args and isinstance(node.args[0], ast.Constant), filename)
                    code = node.args[0].value
                    if filename != 'input_schema.py' or code.startswith('input_schema_'):
                        codes.add(code)
        for code in codes:
            with self.subTest(code=code):
                projected = _local_workflow_validation_error(
                    {"code": code, "path": ["nodes", 2, "private-key"], "message": "private-source"})
                self.assertEqual(projected, {"code": code, "node_index": 2})

    def test_extended_schema_keeps_legacy_codes_and_adds_only_the_fence_reason(self):
        root = Path(__file__).resolve().parents[1] / 'schemas'
        old = json.loads((root / 'skill-compile-diagnostic-0.1.0.schema.json').read_text())
        new = json.loads((root / 'skill-compile-diagnostic-0.2.0.schema.json').read_text())
        self.assertEqual(new['properties']['schema_version']['const'], EXTENDED_VERSION)
        self.assertEqual(set(new['properties']['code']['enum']),
                         set(old['properties']['code']['enum']) | {'unclosed_fence'})
        self.assertFalse(new['additionalProperties'])
        self.assertEqual(new['required'], old['required'])

    def test_unclosed_fence_refuses_instead_of_silently_dropping_steps(self):
        source = ('---\nname: reviewed\n---\n## Checklist\n1. Ask for approval\n'
                  '2. Verify draft\n    ~~~markdown\n    private-source-canary\n'
                  '~~~\n3. Deliver output\n')
        with self.assertRaises(ValueError) as failure:
            parse_skill_text(source)
        self.assertIn('unclosed', str(failure.exception).lower())
        self.assertIn('line 7', str(failure.exception))
        self.assertNotIn('private-source-canary', str(failure.exception))

    def test_extended_fence_diagnostic_is_opt_in_and_legacy_stays_generic(self):
        source = '## Checklist\n1. Review\n~~~markdown\nprivate-source-canary\n'
        status, raw = self.post(source, True)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['diagnostic'],
                         {'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
        status, raw = self.post(source, True, '0.2.0')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['diagnostic'],
                         {'schema_version': EXTENDED_VERSION, 'code': 'unclosed_fence', 'line': 3})
        self.assertNotIn(b'private-source-canary', raw)

    def test_unclosed_fence_cli_reports_line_without_replacing_existing_output(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'SKILL.md'
            output = Path(directory) / 'workflow.json'
            source.write_text('## Checklist\n1. Review\n~~~markdown\nprivate-source-canary\n', encoding='utf-8')
            output.write_text('existing artifact', encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source), '-o', str(output)]), 1)
            self.assertEqual(output.read_text(encoding='utf-8'), 'existing artifact')
            self.assertEqual(stdout.getvalue(), '')
            self.assertIn('unclosed', stderr.getvalue().lower())
            self.assertIn('line 3', stderr.getvalue())
            self.assertNotIn('private-source-canary', stderr.getvalue())
            self.assertNotIn(directory, stderr.getvalue())

    def test_extended_diagnostic_request_is_strict_and_success_is_unchanged(self):
        source = '## Steps\n1. Review\n'
        baseline = self.post(source)
        self.assertEqual(self.post(source, True, '0.2.0'), baseline)
        self.assertEqual(self.post(source, True, '0.3.0'), baseline)
        self.assertEqual(self.post(source, True, '0.4.0'), baseline)
        self.assertEqual(self.post(source, True, '0.5.0'), baseline)
        self.assertEqual(self.post(source, True, '0.6.0'), baseline)
        for flag, version in ((False, '0.2.0'), (None, '0.2.0'), (False, '0.3.0'),
                              (False, '0.4.0'), (None, '0.4.0'), (True, '0.7.0'),
                              (False, '0.5.0'), (None, '0.5.0'),
                              (False, '0.6.0'), (None, '0.6.0'),
                              (True, ['private-version-canary']), (True, True)):
            with self.subTest(flag=flag, version=version):
                status, raw = self.post(source, flag, version)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw), {'error': 'skill compile body is malformed'})
                self.assertNotIn(b'private-version-canary', raw)

    def test_correcting_the_fence_preserves_later_steps_and_original_lines(self):
        source = ('---\nname: reviewed\n---\n## Checklist\n1. Ask for approval\n'
                  '2. Verify draft\n    ~~~markdown\n    private-source-canary\n'
                  '    ~~~\n3. Deliver output\n')
        ir = parse_skill_text(source)
        self.assertEqual(ir['ordered_steps'], ['Ask for approval', 'Verify draft', 'Deliver output'])
        self.assertEqual([step['line'] for step in ir['ordered_step_details']], [5, 6, 10])

    def test_installed_browser_module_flag_checks_the_served_workspace(self):
        from scripts.skill_compile_recovery_smoke import qualify

        def verify(directory, bundle, port):
            self.assertGreater(port, 0)
            self.assertTrue(directory.is_dir())
            self.assertIn(b"/api/v1/skill-compiles", bundle)
            self.assertIn(b"/api/v1/workflow-validations", bundle)

        with patch("scripts.workspace_module_smoke.verify_workspace_bundle", side_effect=verify) as checked:
            self.assertTrue(qualify(browser_module_tests=True)["browser_module_verified"])
            checked.assert_called_once()

    def test_installed_gate_requires_complete_diagnostic_legacy_cli_and_module_evidence(self):
        from scripts import package_smoke
        complete = {'ok': True, 'installed': True, 'cases_verified': 30,
                    'diagnostic_cases_verified': 12, 'legacy_cases_verified': 2,
                    'cli_cases_verified': 11, 'module_served': True}
        for result in (complete, {}, dict(complete, cases_verified=29), dict(complete, diagnostic_cases_verified=11),
                       dict(complete, cases_verified=26, diagnostic_cases_verified=9),
                       dict(complete, legacy_cases_verified=0), dict(complete, cli_cases_verified=0), dict(complete, module_served=False),
                       dict(complete, module_served=1), dict(complete, installed=1), dict(complete, ok=1)):
            with patch('scripts.package_smoke._run', return_value=json.dumps(result)):
                if result is complete:
                    self.assertTrue(package_smoke._qualify_installed_skill_compile_recovery(Path('/repo'), Path('/cli'), Path('/isolated')))
                else:
                    with self.assertRaises(RuntimeError):
                        package_smoke._qualify_installed_skill_compile_recovery(Path('/repo'), Path('/cli'), Path('/isolated'))
    def test_diagnostics_do_not_change_comment_only_frontmatter_acceptance(self):
        for header in ('', '\t# ignored', '  # ignored\n\t# ignored'):
            self.assertEqual(parse_skill_text('---\n' + header + '\n---\n## Steps\n1. Review')['metadata'], {})
    def test_frontmatter_error_has_safe_reason_and_original_line_without_changing_valueerror_text(self):
        for text, code, line in [
            (DUPLICATE, 'frontmatter_duplicate_key', 4),
            (DUPLICATE.replace('\n', '\r\n'), 'frontmatter_duplicate_key', 4),
            ('---\nmetadata:\n  name: a\n  name: private-value-canary\n---', 'frontmatter_duplicate_key', 4),
            ('---\nname: reviewed\ndescription: "private-value-canary\n---', 'frontmatter_invalid', 3),
            ('---\nname: reviewed\ndescription: *private-value-canary\n---', 'frontmatter_unsupported', 3),
            ('---\nmetadata: {name: private-value-canary}\n---', 'frontmatter_unsupported', 2),
        ]:
            with self.subTest(code=code, line=line):
                with self.assertRaises(ValueError) as caught:
                    parse_skill_text(text)
                self.assertEqual(str(caught.exception), 'Invalid SKILL.md frontmatter')
                self.assertEqual(getattr(caught.exception, 'code', None), code)
                self.assertEqual(getattr(caught.exception, 'line', None), line)
                self.assertNotIn('private-value-canary', str(caught.exception))

    def test_cli_names_the_location_and_next_edit_without_echoing_source(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'SKILL.md'
            source.write_text(DUPLICATE, encoding='utf-8')
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(['compile', str(source)]), 1)
            self.assertEqual(stdout.getvalue(), '')
            self.assertIn('line 4', stderr.getvalue())
            self.assertIn('one declaration', stderr.getvalue())
            self.assertNotIn('private-value-canary', stderr.getvalue())
            self.assertNotIn(directory, stderr.getvalue())

    def post(self, text, diagnostics=None, diagnostic_version=None):
        return ui_tests.UiTests._post_local_skill_compile(self, text, diagnostics, diagnostic_version)

    def test_api_diagnostic_is_explicit_opt_in_and_legacy_error_is_unchanged(self):
        for flag in (None, False):
            status, raw = self.post(DUPLICATE, flag)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw), {'error': 'skill compile rejected'})
        status, raw = self.post(DUPLICATE, True)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {'error': 'skill compile rejected', 'diagnostic': {
            'schema_version': VERSION, 'code': 'frontmatter_duplicate_key', 'line': 4}})
        self.assertLess(len(raw), 1024)
        self.assertNotIn(b'private-value-canary', raw)

    def test_api_rejects_non_boolean_opt_in_and_never_classifies_invalid_envelopes(self):
        for flag in (1, 'private-value-canary', [], {}):
            status, raw = self.post(DUPLICATE, flag)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw), {'error': 'skill compile body is malformed'})

    def test_opt_in_success_is_identical_and_generic_errors_do_not_invent_a_cause(self):
        text = '---\nname: reviewed\n---\n## Steps\n1. Review\n'
        legacy = self.post(text)
        opted = self.post(text, True)
        self.assertEqual(legacy, opted)
        with patch('skill2workflow.api.authoring.parse_skill_text', side_effect=ValueError('private-message-canary')):
            status, raw = self.post(text, True)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)['diagnostic'], {'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
        self.assertNotIn(b'private-message-canary', raw)

    def test_malformed_internal_evidence_cannot_escape_the_finite_diagnostic_contract(self):
        from skill2workflow.frontmatter import FrontmatterError, skill_compile_diagnostic
        error = FrontmatterError('frontmatter_invalid', 3)
        for code, line in [('private-code-canary', 3), (['private-code-canary'], 3), ('frontmatter_invalid', True), ('frontmatter_invalid', 'private-line-canary'), ('frontmatter_invalid', -2)]:
            error.code, error.line = code, line
            result = skill_compile_diagnostic(error)
            self.assertNotIn('private-', json.dumps(result))
            self.assertTrue(result['line'] is None or type(result['line']) is int)
        self.assertEqual(skill_compile_diagnostic(ValueError('private-message-canary')), {
            'schema_version': VERSION, 'code': 'skill_invalid', 'line': None})
