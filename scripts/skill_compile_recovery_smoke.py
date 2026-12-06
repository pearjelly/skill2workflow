#!/usr/bin/env python3
"""Qualify safe Skill compile recovery through the selected CLI and owned loopback."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from .workspace_smoke import command_environment, running_workspace, workspace_response
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from workspace_smoke import command_environment, running_workspace, workspace_response


VERSION = 'skill2workflow-skill-compile-diagnostic-0.1.0'
EXTENDED_VERSION = 'skill2workflow-skill-compile-diagnostic-0.2.0'
DUPLICATE = '---\nname: reviewed\ndescription: Synthetic example.\nname: private-value-canary\n---\n## Steps\n1. Review\n'
CORRECTED = '---\nname: reviewed\ndescription: Synthetic example.\n---\n## Steps\n1. Review\n'
UNCLOSED = ('---\nname: reviewed\n---\n## Checklist\n1. Ask for approval\n2. Verify draft\n'
            '    ~~~markdown\n    private-value-canary\n~~~\n3. Deliver output\n')
CLOSED = UNCLOSED.replace('\n~~~\n', '\n    ~~~\n')
INFERRED_ACTION = ('## Steps\n1. Review <!-- skill2workflow: human_gate -->\n'
                   '2. Run private-command-canary\n')
HTTP_SCHEME = ('## Steps\n1. Review <!-- skill2workflow: http '
               '{"request":{"url":"HTTPS://private-value-canary.invalid"}} -->\n')
HTTP_TARGET = ('## Steps\n1. Review <!-- skill2workflow: http '
               '{"request":{"url":"https://example.invalid/private-value-canary path"}} -->\n')
COMMENT = '## Steps\n1. Review <!-- private-canary\n'
NUMERIC_CASES = (
    ('## Steps\n1. private-canary <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/check"},"assertions":[{"path":"/amount","equals":1e-9999}]} -->\n', 2),
    ('## Steps\n1. private-canary <!-- skill2workflow: http {"request":{"url":"https://example.invalid/send","body":{"amount":1e-9999}}} -->\n', 2),
    ('<!-- skill2workflow: input_schema {"type":"object","properties":{"amount":{"type":"number","minimum":1e-9999}}} -->\n## Steps\n1. private-canary\n', 1),
)


def qualify(executable=None, browser_module_tests=False):
    command, environment = command_environment(executable)
    verified = diagnostics = legacy = cli = 0
    with tempfile.TemporaryDirectory(prefix='s2w-compile-recovery-') as temporary, running_workspace(command, environment, temporary) as port:
        directory = Path(temporary)
        cases = [
            (DUPLICATE, True, 'frontmatter_duplicate_key', 4),
            ('---\nname: reviewed\ndescription: "private-value-canary\n---', True, 'frontmatter_invalid', 3),
            ('---\nname: reviewed\ndescription: *private-value-canary\n---', True, 'frontmatter_unsupported', 3),
            ('## Workflow\n1. Review\n## Steps\n1. Deliver\n', True, 'skill_invalid', None),
            (DUPLICATE, None, None, None), (DUPLICATE, False, None, None),
            (DUPLICATE, 1, None, None), (CORRECTED, True, None, None),
        ]
        for index, (source, flag, code, line) in enumerate(cases):
            payload = {'skill_markdown': source}
            if flag is not None:
                payload['diagnostics'] = flag
            status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles', json.dumps(payload).encode())
            reply = json.loads(raw)
            if headers.get('Cache-Control') != 'no-store':
                raise RuntimeError('Skill compile cache boundary failed')
            if index < 7:
                if status != 400 or len(raw) > 1024 or any(value in raw for value in (b'private-value-canary', str(directory).encode(), b'Traceback')):
                    raise RuntimeError('Skill compile refusal boundary failed')
                expected = {'error': 'skill compile rejected'}
                if code:
                    expected['diagnostic'] = {'schema_version': VERSION, 'code': code, 'line': line}
                elif index == 6:
                    expected = {'error': 'skill compile body is malformed'}
                if reply != expected:
                    raise RuntimeError('Skill compile recovery contract failed')
                if code:
                    diagnostics += 1
                elif index in (4, 5):
                    legacy += 1
            elif status != 200 or set(reply) != {'workflow', 'review'} or reply['workflow']['workflow']['id'] != 'workflow_reviewed':
                raise RuntimeError('Skill compile correction failed')
            verified += 1
        for source, version in ((UNCLOSED, None), (UNCLOSED, '0.2.0'), (CLOSED, '0.2.0')):
            payload = {'skill_markdown': source, 'diagnostics': True}
            if version:
                payload['diagnostic_version'] = version
            status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles', json.dumps(payload).encode())
            reply = json.loads(raw)
            if headers.get('Cache-Control') != 'no-store':
                raise RuntimeError('Fence compile cache boundary failed')
            if source == UNCLOSED:
                expected = {'error': 'skill compile rejected', 'diagnostic': {
                    'schema_version': EXTENDED_VERSION if version else VERSION,
                    'code': 'unclosed_fence' if version else 'skill_invalid', 'line': 7 if version else None}}
                if status != 400 or reply != expected or len(raw) > 1024 or any(value in raw for value in
                        (b'private-value-canary', str(directory).encode(), b'Traceback')):
                    raise RuntimeError('Fence compile refusal boundary failed')
                diagnostics += 1
            else:
                if status != 200 or set(reply) != {'workflow', 'review'} or b'private-value-canary' in raw:
                    raise RuntimeError('Fence compile correction failed')
                steps = [node for node in reply['workflow']['nodes'] if node.get('metadata', {}).get('source', {}).get('kind') == 'ordered_step']
                if [node['title'] for node in steps] != ['Ask for approval', 'Verify draft', 'Deliver output'] or [node['metadata']['source']['line'] for node in steps] != [5, 6, 10]:
                    raise RuntimeError('Fence compile correction lost steps')
            verified += 1
        status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                       json.dumps({'skill_markdown': HTTP_SCHEME, 'diagnostics': True,
                                                   'diagnostic_version': '0.3.0'}).encode())
        reply = json.loads(raw)
        if (status != 400 or headers.get('Cache-Control') != 'no-store'
                or reply != {'error': 'skill compile rejected', 'diagnostic': {
                    'schema_version': 'skill2workflow-skill-compile-diagnostic-0.3.0',
                    'code': 'http_scheme_case', 'line': 2}}
                or b'private-value-canary' in raw):
            raise RuntimeError('HTTP scheme diagnostic qualification failed')
        diagnostics += 1
        verified += 1
        status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                       json.dumps({'skill_markdown': HTTP_TARGET, 'diagnostics': True,
                                                   'diagnostic_version': '0.4.0'}).encode())
        reply = json.loads(raw)
        if (status != 400 or headers.get('Cache-Control') != 'no-store'
                or reply != {'error': 'skill compile rejected', 'diagnostic': {
                    'schema_version': 'skill2workflow-skill-compile-diagnostic-0.4.0',
                    'code': 'http_target_unescaped', 'line': 2}}
                or b'private-value-canary' in raw):
            raise RuntimeError('HTTP target diagnostic qualification failed')
        diagnostics += 1
        verified += 1
        status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                       json.dumps({'skill_markdown': COMMENT, 'diagnostics': True,
                                                   'diagnostic_version': '0.5.0'}).encode())
        comment_reply = json.loads(raw)
        if (status != 400 or headers.get('Cache-Control') != 'no-store'
                or comment_reply != {'error': 'skill compile rejected', 'diagnostic': {
                    'schema_version': 'skill2workflow-skill-compile-diagnostic-0.5.0',
                    'code': 'unclosed_html_comment', 'line': 2}}
                or b'private-canary' in raw):
            raise RuntimeError('HTML comment diagnostic qualification failed')
        diagnostics += 1
        verified += 1
        for number_source, line in NUMERIC_CASES:
            status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                           json.dumps({'skill_markdown': number_source, 'diagnostics': True,
                                                       'diagnostic_version': '0.6.0'}).encode())
            if (status != 400 or headers.get('Cache-Control') != 'no-store' or len(raw) > 1024
                    or json.loads(raw) != {'error': 'skill compile rejected', 'diagnostic': {
                        'schema_version': 'skill2workflow-skill-compile-diagnostic-0.6.0',
                        'code': 'number_precision_loss', 'line': line}}
                    or any(value in raw for value in (b'private-canary', b'1e-9999', str(directory).encode()))):
                raise RuntimeError('Numeric precision diagnostic qualification failed')
            diagnostics += 1
            verified += 1
        status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                       json.dumps({'skill_markdown': NUMERIC_CASES[0][0].replace('1e-9999', '0.1'),
                                                   'diagnostics': True, 'diagnostic_version': '0.6.0'}).encode())
        if (status != 200 or headers.get('Cache-Control') != 'no-store'
                or set(json.loads(raw)) != {'workflow', 'review'}
                or json.loads(raw)['workflow']['nodes'][1]['connector']['assertions'][0]['equals'] != 0.1):
            raise RuntimeError('Numeric precision correction qualification failed')
        verified += 1
        status, headers, raw = workspace_response(port, 'POST', '/api/v1/skill-compiles',
                                       json.dumps({'skill_markdown': INFERRED_ACTION, 'diagnostics': True}).encode())
        action_reply = json.loads(raw)
        if status != 200 or headers.get('Cache-Control') != 'no-store' or set(action_reply) != {'workflow', 'review'}:
            raise RuntimeError('Inferred action compile qualification failed')
        nodes = action_reply['workflow']['nodes']
        if (any(node.get('type') == 'tool_call' for node in nodes)
                or 'inferred_node:2:step:' not in action_reply['review']['notices']
                or 'private-command-canary' in json.dumps(action_reply['review'])):
            raise RuntimeError('Inferred action compile contract failed')
        verified += 1
        if list(directory.iterdir()):
            raise RuntimeError('Skill compile requests created unexpected state')
        status, _, bundle = workspace_response(port, 'GET', '/web/assets/workspace.js')
        if status != 200 or b'/api/v1/skill-compiles' not in bundle:
            raise RuntimeError("installed workspace compiler unavailable")
        for name, source, expected_status in [('invalid-SKILL.md', DUPLICATE, 1), ('corrected-SKILL.md', CORRECTED, 0), ('unclosed-SKILL.md', UNCLOSED, 1), ('http-scheme-SKILL.md', HTTP_SCHEME, 1), ('http-target-SKILL.md', HTTP_TARGET, 1)]:
            path = directory / name
            path.write_text(source, encoding='utf-8')
            result = subprocess.run(command + ['compile', str(path)], cwd=str(directory), env=environment, capture_output=True, text=True, timeout=10)
            if result.returncode != expected_status:
                raise RuntimeError('Skill compile CLI recovery failed')
            if expected_status:
                expected_message = (('line 7', 'unclosed') if source == UNCLOSED else
                                    ('line 2', 'lowercase') if source == HTTP_SCHEME else
                                    ('line 2', 'percent-encode') if source == HTTP_TARGET else
                                    ('line 4', 'one declaration'))
                if result.stdout or any(item not in result.stderr for item in expected_message) or 'private-value-canary' in result.stderr or str(directory) in result.stderr:
                    raise RuntimeError('Skill compile CLI refusal boundary failed')
            elif json.loads(result.stdout)['workflow']['id'] != 'workflow_reviewed':
                raise RuntimeError('Skill compile CLI correction failed')
            cli += 1
            verified += 1
        for name, expected_message in [('invalid-SKILL.md', ('line 4', 'one declaration')),
                                       ('http-scheme-SKILL.md', ('line 2', 'lowercase')),
                                       ('http-target-SKILL.md', ('line 2', 'percent-encode'))]:
            for dry_run in (False, True):
                workspace = directory / 'unused-quickstart'
                args = command + ['quickstart', '--root', str(workspace), '--skill', str(directory / name)]
                if dry_run:
                    args.append('--dry-run')
                result = subprocess.run(args, cwd=str(directory), env=environment, capture_output=True, text=True, timeout=10)
                if (result.returncode != 1 or result.stdout or workspace.exists()
                        or any(item not in result.stderr for item in expected_message)
                        or 'private-value-canary' in result.stderr or str(directory) in result.stderr
                        or 'workspace cleanup could not be confirmed' in result.stderr):
                    raise RuntimeError('Quickstart Skill recovery qualification failed')
                cli += 1
                verified += 1
        if browser_module_tests:
            if __package__:
                from .workspace_module_smoke import verify_workspace_bundle
            else:
                from workspace_module_smoke import verify_workspace_bundle
            verify_workspace_bundle(directory, bundle, port)
    result = {'ok': True, 'installed': executable is not None, 'cases_verified': verified,
              'diagnostic_cases_verified': diagnostics, 'legacy_cases_verified': legacy,
              'cli_cases_verified': cli, 'module_served': True}
    if browser_module_tests:
        result['browser_module_verified'] = True
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', type=Path)
    parser.add_argument('--browser-module-tests', action='store_true', help='Require Node tests against served editor/vendor modules and real reports (development only).')
    arguments = parser.parse_args()
    print(json.dumps(qualify(arguments.executable, arguments.browser_module_tests)))
