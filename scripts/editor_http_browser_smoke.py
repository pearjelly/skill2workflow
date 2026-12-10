#!/usr/bin/env python3
"""Exercise live HTTP draft feedback in a real browser against an installed wheel."""
import argparse
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import uuid


if __package__:
    from .skill_compile_recovery_smoke import NUMERIC_CASES
    from .workspace_smoke import command_environment, running_workspace
else:
    # Qualification is also invoked as an isolated Python script (-I).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from skill_compile_recovery_smoke import NUMERIC_CASES
    from workspace_smoke import command_environment, running_workspace


EXAMPLE = 'sales-follow-up.workflow.json'
URL = 'https://example.invalid/read#review section'
JOURNEY = Path(__file__).resolve().with_suffix('.js')


@contextmanager
def installed_ui(directory):
    executable = Path(sysconfig.get_path("scripts")) / ("skill2workflow.exe" if sys.platform=="win32" else "skill2workflow")
    command, environment = command_environment(executable)
    with running_workspace(command, environment, directory) as port:
        yield f"http://127.0.0.1:{port}"


def unfinished_http_draft(workflow):
    draft = copy.deepcopy(workflow)
    actions = [node for node in draft['nodes'] if (node.get('connector') or {}).get('id') == 'http']
    if len(actions) != 1:
        raise RuntimeError('expected one HTTP action in the Sales Follow-Up example')
    del actions[0]['connector']['request']['url']
    return draft


def verify_downloads(directory, original):
    from skill2workflow.visualizer import apply_litegraph_edits_to_workflow

    corrected = copy.deepcopy(original)
    actions = [n for n in corrected['nodes'] if n.get('connector', {}).get('id') == 'http']
    if len(actions) != 1 or 'url' in actions[0]['connector']['request']:
        raise RuntimeError('expected one unconfigured HTTP action in the installed Sales Follow-Up example')
    actions[0]['connector']['request']['url'] = URL
    for phase, expected in [('original', original), ('corrected', corrected)]:
        dsl = json.loads((directory / (phase + '.dsl.json')).read_text(encoding='utf-8'))
        graph = json.loads((directory / (phase + '.graph.json')).read_text(encoding='utf-8'))
        # Python equality alone equates true with 1. Compare JSON types as well.
        expected_json = json.dumps(expected, sort_keys=True)

        def matches(label, value, expected_json=expected_json, phase=phase):
            if json.dumps(value, sort_keys=True) != expected_json:
                raise RuntimeError(f'{phase} {label} differs from the expected workflow')

        matches('Save DSL', dsl)
        extra = graph.get('extra') if isinstance(graph, dict) else None
        matches('embedded DSL', extra.get('source_workflow') if isinstance(extra, dict) else None)
        matches('graph write-back', apply_litegraph_edits_to_workflow(original, graph))


def installed_call(directory, *args, input_text=None):
    return subprocess.run([sys.executable, '-I', '-m', 'skill2workflow.cli', *map(str, args)],
                          cwd=directory, input=input_text, capture_output=True, text=True, timeout=30)


def installed_command(directory, *args):
    result = installed_call(directory, *args)
    result.check_returncode()
    return result.stdout


def bundle_command(directory, *args):
    return json.loads(installed_command(directory, *args))


def qualify(cli, headed=False, bundle_handoff=False):
    from skill2workflow.ui import find_ui_root
    from skill2workflow.visualizer import workflow_to_litegraph

    root = find_ui_root().resolve()
    if root != (Path(sysconfig.get_path('data')) / 'share' / 'skill2workflow').resolve():
        raise RuntimeError('run this script with a wheel-installed Python, not a source or editable installation')
    executable = shutil.which(cli)
    if not executable:
        raise RuntimeError('Playwright CLI is missing; provision it or pass --playwright-cli PATH')
    program = str(Path(executable).absolute())  # Child commands run outside the checkout.
    example = root / 'examples' / 'workflows' / EXAMPLE
    original = unfinished_http_draft(json.loads(example.read_text(encoding='utf-8')))
    session = 's2w-http-' + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix='s2w-http-browser-') as tmp, installed_ui(Path(tmp)) as origin:
        directory = Path(tmp)
        sample = directory / 'unfinished.workflow.json'
        sample.write_text(json.dumps(original), encoding='utf-8')
        numeric_skill, _line = NUMERIC_CASES[0]
        for name, source in [('numeric-bad', numeric_skill), ('SKILL', numeric_skill.replace('1e-9999', '0.1'))]:
            (directory / (name + '.md')).write_text(source, encoding='utf-8')
        damaged = workflow_to_litegraph(original)
        origin_node = next(node for node in damaged["nodes"] if node["id"] == damaged["links"][0][1])
        origin_node["outputs"][damaged["links"][0][2]]["links"].clear()
        (directory / "damaged.graph.json").write_text(json.dumps(damaged), encoding="utf-8")
        def run(*args):
            result = subprocess.run([program, '-s=' + session, *args], cwd=tmp,
                                    text=True, capture_output=True, timeout=60)
            if result.returncode:
                raise RuntimeError('Playwright ' + args[0] + ' failed: ' + (result.stderr or result.stdout).strip()[:500])
            return result.stdout.strip()

        args = {'origin': origin, 'directory': tmp, 'url': URL, 'bundleDsl': str(sample)}
        if bundle_handoff:
            bundle_command(directory, 'bundle-create', sample, '-o', 'received.s2w')
            reviewed = bundle_command(directory, 'bundle-verify', 'received.s2w')
            draft = directory / 'received.workflow.json'
            exported = bundle_command(directory, 'bundle-export-dsl', 'received.s2w', '-o', draft,
                                      '--expected-bundle-sha256', reviewed['bundle_sha256'])
            if exported != reviewed or hashlib.sha256(draft.read_bytes()).hexdigest() != reviewed['workflow']['sha256']:
                raise RuntimeError('export did not match the reviewed Bundle')
            args['bundleDsl'] = str(draft)
        script = directory / 'journey.js'

        def journey(**mode):
            script.write_text('page => (' + JOURNEY.read_text(encoding='utf-8') + ')(page,'
                              + json.dumps(dict(args, **mode)) + ')', encoding='utf-8')
            phase = 'workspace export and correction'
            try:
                output = run('run-code', '--raw', '--filename', str(script))
            except RuntimeError as error:
                raise RuntimeError(f'Playwright journey {phase}: {error}') from error
            try:
                return json.loads(output)
            except ValueError:
                raise RuntimeError(f'Playwright journey {phase} did not return evidence: {output[:400]}') from None

        completed = False
        try:
            run('open', 'about:blank', '--idle-timeout=60000', *(['--headed'] if headed else []))
            observed = journey()
            expected = {"export_pairs": 4, "preflights": 2, "roundtrip": True, "topology": True, "recovered": True,
                        "expression_export": True, "raw_input": True, "stale_preflights": 2, "skill_correction": True}
            if json.dumps(observed, sort_keys=True) != json.dumps(expected, sort_keys=True):
                raise RuntimeError("the workspace journey returned incomplete evidence")
            verify_downloads(directory, original)
            expression = json.loads((directory / "expression.dsl.json").read_bytes())["edges"][0]["condition"]
            expected_expression = {"and": [{"path": "/input/amount", "gt": 0},
                                           {"not": {"path": "/input/blocked", "equals": True}}]}
            if json.dumps(expression, sort_keys=True) != json.dumps(expected_expression, sort_keys=True):
                raise RuntimeError("export changed the reviewed edge expression")
            installed_command(directory, "validate", "expression.dsl.json", "--format", "json")
            installed_command(directory, "compile", "SKILL.md", "-o", "numeric-cli.json")
            def canonical_download(name):
                return json.dumps(json.loads((directory / name).read_bytes()), sort_keys=True)
            if canonical_download("numeric.dsl.json") != canonical_download("numeric-cli.json"):
                raise RuntimeError("corrected Skill download differs from installed CLI compilation")
            if json.loads((directory / "recovered.dsl.json").read_bytes()) != original:
                raise RuntimeError("recovery did not preserve the original embedded DSL")
            for phase in ("original", "corrected", "recovered"):
                checked = installed_command(directory, "write-back", args["bundleDsl"], phase + ".graph.json",
                                            "--check-export", phase + ".dsl.json")
                if checked != "Editor exports match.\n":
                    raise RuntimeError("installed CLI refused the browser downloads")
            expanded = json.loads((directory / "topology.dsl.json").read_bytes())
            ids = {node["id"] for node in expanded["nodes"]}
            if ids - {node["id"] for node in original["nodes"]} != {"step"}:
                raise RuntimeError("the reviewed new topology did not contain the inserted node")
            installed_command(directory, "write-back", "topology.dsl.json", "topology.graph.json",
                              "--check-export", "topology.dsl.json")
            if bundle_handoff:
                bundle_command(directory, 'bundle-create', 'corrected.dsl.json', '-o', 'corrected.s2w')
                comparison = bundle_command(directory, 'bundle-diff', 'received.s2w', 'corrected.s2w',
                                            '--expected-from-bundle-sha256', reviewed['bundle_sha256'],
                                            '--include-archive-digests')
                updated = bundle_command(directory, 'bundle-verify', 'corrected.s2w')
                action = next(n for n in original['nodes'] if n.get('connector', {}).get('id') == 'http')
                if (comparison['schema_version'] != 'skill2workflow-workflow-bundle-diff-0.2.0'
                        or not comparison['archive_changed'] or comparison['changes']['sections'] != ['nodes']
                        or comparison['changes']['nodes'] != {'added': [], 'removed': [], 'changed': [action['id']]}
                        or comparison['from']['bundle_sha256'] != reviewed['bundle_sha256']
                        or comparison['to']['bundle_sha256'] != updated['bundle_sha256']):
                    raise RuntimeError('review did not identify exactly the corrected HTTP node and its archives')
                ready = bundle_command(directory, 'bundle-preflight', 'corrected.s2w', '--http-request-checks',
                                       '--expected-bundle-sha256', comparison['to']['bundle_sha256'])
                if (reviewed['bundle_sha256'] == updated['bundle_sha256'] or not ready['ready']
                        or [r['status'] for r in ready['http_requests']] != ['configured']):
                    raise RuntimeError('corrected Bundle did not pass its own pinned HTTP check')
            completed = True
        finally:
            try:
                run('close')
            except (OSError, RuntimeError, subprocess.SubprocessError):
                if completed:
                    raise  # Don't mask an earlier browser/verification failure.
    result = {"ok": True, "installed": True, "real_browser": True, **observed}
    if bundle_handoff:
        result['verified_bundle_handoff'] = True
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--playwright-cli', default='playwright-cli', help='Already-provisioned Playwright CLI executable')
    parser.add_argument('--headed', action='store_true', help='Show the disposable browser during the check')
    parser.add_argument('--bundle-handoff', action='store_true', help='Load an exported Bundle DSL and repack the correction')
    options = parser.parse_args()
    try:
        print(json.dumps(qualify(options.playwright_cli, options.headed, options.bundle_handoff)))
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, 'HTTP editor browser smoke failed: ' + str(error) + '\n')
