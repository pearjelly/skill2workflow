#!/usr/bin/env python3
"""Qualify safe Skill compile recovery through the selected CLI and owned loopback."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

if __package__:
    from .skill2workflow_testing.service import SmokeCLI
    from .workspace_smoke import command_environment, running_workspace, WorkspaceReview
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from skill2workflow_testing.service import SmokeCLI
    from workspace_smoke import command_environment, running_workspace, WorkspaceReview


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
    diagnostics = legacy = cli = 0
    with tempfile.TemporaryDirectory(prefix='s2w-compile-recovery-') as temporary, running_workspace(command, environment, temporary) as port:
        directory = Path(temporary)
        console = SmokeCLI(command, directory, environment)
        review = WorkspaceReview(port, '/api/v1/skill-compiles')

        def refusal(source, flag=True, version=None, *, code=None, line=None):
            nonlocal diagnostics, legacy
            payload = {'skill_markdown': source}
            if flag is not None:
                payload['diagnostics'] = flag
            if version:
                payload['diagnostic_version'] = version
            expected = {'error': 'skill compile rejected'}
            if code:
                expected['diagnostic'] = {'schema_version': 'skill2workflow-skill-compile-diagnostic-' + (version or '0.1.0'),
                                          'code': code, 'line': line}
                diagnostics += 1
            elif flag is None or flag is False:
                legacy += 1
            else:
                expected = {'error': 'skill compile body is malformed'}
            reply = review.post(payload, status=400, max_bytes=1024,
                                private=(b'private-', b'1e-9999', str(directory).encode(), b'Traceback'))
            if reply != expected:
                raise RuntimeError('Skill compile recovery contract failed')

        def compiled(source, version=None):
            payload = {'skill_markdown': source, 'diagnostics': True}
            if version:
                payload['diagnostic_version'] = version
            reply = review.post(payload, private=(b'private-value-canary',))
            if set(reply) != {'workflow', 'review'}:
                raise RuntimeError('Skill compile correction failed')
            return reply

        refusal(DUPLICATE, code='frontmatter_duplicate_key', line=4)
        refusal('---\nname: reviewed\ndescription: "private-value-canary\n---', code='frontmatter_invalid', line=3)
        refusal('---\nname: reviewed\ndescription: *private-value-canary\n---', code='frontmatter_unsupported', line=3)
        refusal('## Workflow\n1. Review\n## Steps\n1. Deliver\n', code='skill_invalid')
        for flag in (None, False, 1):
            refusal(DUPLICATE, flag)
        if compiled(CORRECTED)['workflow']['workflow']['id'] != 'workflow_reviewed':
            raise RuntimeError('Skill compile correction failed')
        refusal(UNCLOSED, code='skill_invalid')
        refusal(UNCLOSED, version='0.2.0', code='unclosed_fence', line=7)
        nodes = compiled(CLOSED, '0.2.0')['workflow']['nodes']
        steps = [(node['title'], node['metadata']['source']['line']) for node in nodes
                 if node.get('metadata', {}).get('source', {}).get('kind') == 'ordered_step']
        if steps != [('Ask for approval', 5), ('Verify draft', 6), ('Deliver output', 10)]:
            raise RuntimeError('Fence compile correction lost steps')
        for source, version, code in ((HTTP_SCHEME, '0.3.0', 'http_scheme_case'),
                                      (HTTP_TARGET, '0.4.0', 'http_target_unescaped'),
                                      (COMMENT, '0.5.0', 'unclosed_html_comment')):
            refusal(source, version=version, code=code, line=2)
        for source, line in NUMERIC_CASES:
            refusal(source, version='0.6.0', code='number_precision_loss', line=line)
        corrected = compiled(NUMERIC_CASES[0][0].replace('1e-9999', '0.1'), '0.6.0')
        if corrected['workflow']['nodes'][1]['connector']['assertions'][0]['equals'] != 0.1:
            raise RuntimeError('Numeric precision correction qualification failed')
        action_reply = compiled(INFERRED_ACTION)
        if (any(node.get('type') == 'tool_call' for node in action_reply['workflow']['nodes'])
                or 'inferred_node:2:step:' not in action_reply['review']['notices']
                or 'private-command-canary' in json.dumps(action_reply['review'])):
            raise RuntimeError('Inferred action compile contract failed')
        if list(directory.iterdir()):
            raise RuntimeError('Skill compile requests created unexpected state')
        bundle = review.bundle()
        cases = (
            ('invalid-SKILL.md', DUPLICATE, ('line 4', 'one declaration')),
            ('corrected-SKILL.md', CORRECTED, ()),
            ('unclosed-SKILL.md', UNCLOSED, ('line 7', 'unclosed')),
            ('http-scheme-SKILL.md', HTTP_SCHEME, ('line 2', 'lowercase')),
            ('http-target-SKILL.md', HTTP_TARGET, ('line 2', 'percent-encode')),
        )

        def check_command(arguments, expected):
            nonlocal cli
            result = console.run(*arguments)
            if expected:
                if (result.returncode != 1 or result.stdout or any(item not in result.stderr for item in expected)
                        or any(item in result.stderr for item in ('private-value-canary', str(directory),
                                                                  'workspace cleanup could not be confirmed'))):
                    raise RuntimeError(f'{arguments[0]} CLI refusal boundary failed')
            elif result.returncode or json.loads(result.stdout)['workflow']['id'] != 'workflow_reviewed':
                raise RuntimeError('Skill compile CLI correction failed')
            cli += 1

        for name, source, expected in cases:
            path = directory / name
            path.write_text(source, encoding='utf-8')
            check_command(['compile', str(path)], expected)
        workspace = directory / 'unused-quickstart'
        for name, source, expected in cases:
            if source in (DUPLICATE, HTTP_SCHEME, HTTP_TARGET):
                for flags in ([], ['--dry-run']):
                    check_command(['quickstart', '--root', str(workspace), '--skill', str(directory / name), *flags], expected)
                    if workspace.exists():
                        raise RuntimeError('Quickstart refusal created a workspace')
        review.check_module(directory, bundle, browser_module_tests)
    result = {'ok': True, 'installed': executable is not None, 'cases_verified': review.checked + cli,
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
