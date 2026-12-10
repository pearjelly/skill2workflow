#!/usr/bin/env python3
"""Exercise live HTTP draft feedback in a real browser against an installed wheel."""
import argparse
from contextlib import contextmanager
import copy
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from threading import Thread
import time
import uuid


EXAMPLE = 'sales-follow-up.workflow.json'
URL = 'https://example.invalid/read#review section'
JOURNEY = Path(__file__).resolve().with_suffix('.js')


@contextmanager
def installed_ui(directory):
    # Let the OS assign the port. An atomic handoff in our private tempdir
    # avoids guessing a free port or accidentally testing someone else's UI.
    bootstrap = """from pathlib import Path
from skill2workflow.ui import serve_ui
def ready(server):
    Path('port.tmp').write_text(str(server.server_port), encoding='ascii')
    Path('port.tmp').replace('port')
serve_ui(port=0, ready_callback=ready)
"""
    process = subprocess.Popen([sys.executable, '-I', '-c', bootstrap], cwd=directory)
    try:
        deadline = time.monotonic() + 10
        port = directory / 'port'
        while not port.is_file():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError('installed UI did not become ready')
            time.sleep(0.05)
        yield 'http://127.0.0.1:' + str(int(port.read_text(encoding='ascii')))
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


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


def check_static_handoff(directory, root, example, original, journey):
    """Serve only public assets; no editor action should submit a private body."""
    public, downloads = directory / 'static-site', directory / 'static-downloads'
    shutil.copytree(root / 'web', public / 'web')
    samples = public / 'examples/workflows'
    samples.mkdir(parents=True)
    shutil.copyfile(root / 'examples/workflows/approval-flow.workflow.json', samples / 'approval-flow.workflow.json')
    (samples / EXAMPLE).write_text(json.dumps(original), encoding='utf-8')
    downloads.mkdir()
    (downloads / 'static.input.json').write_text('{"example":"browser-only-input"}', encoding='utf-8')
    shutil.copyfile(directory / 'browser-example.md', downloads / 'browser-example.md')

    class Static(SimpleHTTPRequestHandler):
        posts = 0

        def do_POST(self):
            Static.posts += 1
            self.send_error(501)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), partial(Static, directory=str(public))) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            observed = journey(origin=f'http://127.0.0.1:{server.server_port}', directory=str(downloads),
                               bundleDsl=None, staticHandoff=True)
        finally:
            server.shutdown()
            thread.join()
    if Static.posts or observed != {'missing_corrected_missing': True, 'request_preflights': 0}:
        raise RuntimeError('static editor did not complete the local-only handoff')
    verify_downloads(downloads, original)
    for phase, ready in [('original', False), ('corrected', True)]:
        dsl = phase + '.dsl.json'
        if not json.loads(installed_command(downloads, 'validate', dsl, '--format', 'json'))['valid']:
            raise RuntimeError('static export was not valid DSL')
        result = installed_call(downloads, 'preflight', dsl, '--http-request-checks', '--format', 'json')
        if result.returncode != (0 if ready else 1) or json.loads(result.stdout)['ready'] is not ready:
            raise RuntimeError('static export did not preserve the reviewed HTTP configuration: ' + phase)
        installed_command(downloads, 'write-back', example, phase + '.graph.json', '--check-export', dsl)
    return Static.posts


def graph_focused_on_node(source, node):
    from skill2workflow.visualizer import workflow_to_litegraph

    graph = workflow_to_litegraph(source)
    for visual in graph['nodes']:
        visual['pos'] = [0 if visual['properties']['workflow_node_id'] == node['id'] else 10000 + 300 * visual['id'], 0]
    return graph


def check_first_approval_prompt(directory, workflow, journey):
    source = copy.deepcopy(workflow)
    gate = next(n for n in source['nodes'] if n['type'] == 'human_gate')
    gate['action'] = {'kind': 'human_approval', 'instruction': 'Legacy\r\nnote', 'x-review': [False, 1]}
    graph = graph_focused_on_node(source, gate)
    (directory / 'legacy-action.dsl.json').write_text(json.dumps(source), encoding='utf-8')
    (directory / 'legacy-action.graph.json').write_text(json.dumps(graph), encoding='utf-8')
    expected = {'id': gate['id'], 'name': graph['workflow']['name'], 'revised': 'Approve the revised amount?'}
    if journey(firstPrompt=expected) != {'first_prompt': True}:
        raise RuntimeError('browser did not complete the first approval prompt handoff')
    for phase in ('untouched', 'edited', 'ready'):
        if phase == 'edited':
            gate['action']['prompt'] = expected['revised']
        if phase == 'ready':
            http = next(n['connector'] for n in source['nodes'] if n.get('connector', {}).get('id') == 'http')
            http['request']['url'] = URL
        actual = json.loads((directory / f'first-{phase}.dsl.json').read_bytes())
        if json.dumps(actual, sort_keys=True) != json.dumps(source, sort_keys=True):
            raise RuntimeError('first approval prompt handoff changed an unexpected field: ' + phase)
        if phase != 'untouched':
            installed_command(directory, 'write-back', 'legacy-action.dsl.json', f'first-{phase}.graph.json',
                              '--check-export', f'first-{phase}.dsl.json')


def check_mapping_review(directory, example, journey):
    workflow = json.loads(example.read_bytes())
    workflow['input_schema']['properties']['customer'] = {'type': 'object', 'properties': {'id': {'type': 'string'}}}
    node = next(n for n in workflow['nodes'] if (n.get('connector') or {}).get('id') == 'http_assert')
    entries = node['connector']['request']['input_mapping']
    entries[:] = [{'from': '/input/customer/id', 'to': '/query/first'},
                  {'from': '/input/customer', 'to': '/query/id'}]
    (directory / 'mapping-draft.json').write_text(json.dumps(workflow), encoding='utf-8')
    entries[1]['from'] = '/input/customer/id'
    (directory / 'mapping-fixed.json').write_text(json.dumps(workflow), encoding='utf-8')
    expected = {'id': node['id'], 'line': node['metadata']['source']['line'],
                'pointer': f'/nodes/{workflow["nodes"].index(node)}/connector/request/input_mapping/1/from',
                'input': json.dumps({'record_id': 'demo', 'title': 'review', 'customer': {'id': 'demo'}})}
    if journey(mappingReview=expected) != {'mapping_review': True}:
        raise RuntimeError('browser did not locate and recheck the mapping')


def check_fallback_review(directory, journey, browser, captures=None):
    case = directory / 'fallback-review'
    case.mkdir()
    (case / 'SKILL.md').write_text('## Steps\n1. Ask for approval\n\n## Verification Checklist\nNarrative only.\n',
                                   encoding='utf-8')
    (case / 'corrected.md').write_text('## Checklist\n1. Review the order <!-- skill2workflow: human_gate -->\n',
                                      encoding='utf-8')
    if journey(directory=str(case), fallbackReview='clean', captures=captures) != {'explicit_fallback': True}:
        raise RuntimeError('browser did not complete the fallback choice')
    installed_command(case, 'compile', 'SKILL.md', '-o', 'expected.json')
    if json.loads((case / 'fallback.workflow.json').read_bytes()) != json.loads((case / 'expected.json').read_bytes()):
        raise RuntimeError('accepted browser fallback differs from ordinary CLI compilation')
    installed_command(case, 'validate', 'fallback.workflow.json', '--format', 'json')
    installed_command(case, 'write-back', 'expected.json', 'fallback.graph.json', '--check-export', 'fallback.workflow.json')
    if journey(directory=str(case), fallbackReview='dirty') != {'staged_unfinished': True}:
        raise RuntimeError('could not stage the Skill alongside unfinished HTTP fields')
    attempted = browser('run-code', "page => page.locator('#compile-skill').press('Enter')")
    if 'confirm' not in attempted.lower():
        raise RuntimeError('dirty draft compilation did not request its normal discard confirmation')
    browser('dialog-accept')
    if journey(directory=str(case), fallbackReview='retained') != {'kept_unfinished': True}:
        raise RuntimeError('browser did not retain the unfinished HTTP fields')


def check_checklist_capacity(directory, journey):
    case = directory / 'checklist-capacity'
    case.mkdir()
    skill = case / 'SKILL.md'
    # The compiler adds start/failure/end to the ordered steps.
    source = "## Steps\n" + "".join(f"{i}. Record item {i}\n" for i in range(1, 998))
    skill.write_text(source + "998. Run synthetic command\n", encoding='utf-8')
    installed_command(case, 'compile', 'SKILL.md', '--legacy-inference', '-o', 'over-limit.workflow.json')
    skill.write_text(source, encoding='utf-8')
    installed_command(case, 'compile', 'SKILL.md', '-o', 'expected.workflow.json')
    if journey(directory=str(case), checklistCapacity=True) != {'canvas_limit_checked': True}:
        raise RuntimeError('browser did not exercise both sides of the canvas capacity boundary')
    expected = json.loads((case / 'expected.workflow.json').read_bytes())
    graph = json.loads((case / 'full.graph.json').read_bytes())
    if (len(graph['nodes']) != 1000 or len(graph['links']) != 1995
            or any(json.loads((case / name).read_bytes()) != expected for name in ('full.dsl.json', 'retained.dsl.json'))):
        raise RuntimeError('large checklist lost nodes, links or its retained DSL')
    installed_command(case, 'write-back', 'expected.workflow.json', 'full.graph.json', '--check-export', 'full.dsl.json')
    validation = installed_call(case, 'validate', 'over-limit.workflow.json', '--format', 'json')
    errors = json.loads(validation.stdout)['errors']
    if validation.returncode != 1 or [(e['code'], e['path']) for e in errors] != [
        ('connector_request_missing', ['nodes', 998, 'connector', 'request'])
    ]:
        raise RuntimeError('strict validation did not identify the missing HTTP request')
    first = json.loads(installed_command(case, 'explain', 'over-limit.workflow.json', '--node-page', 1))
    issue = first['review_index']['http_target_issues']
    if first['node_count'] != 1001 or issue != {'count': 1, 'first_index': 998, 'next_index': 998}:
        raise RuntimeError('CLI review did not locate the missing HTTP request outside the canvas')
    page = issue['first_index'] // first['page_size'] + 1
    notes = installed_command(case, 'explain', 'over-limit.workflow.json', '--format', 'text', '--node-page', page,
                              '--expected-workflow-checksum', first['workflow_checksum'])
    if 'HTTP request is missing' not in notes or 'Source field: /nodes/998/connector/request.' not in notes:
        raise RuntimeError('pinned CLI page did not identify the repair field')


def check_input_parity(directory, example, journey, browser):
    sample = installed_command(directory, 'example-input', 'http-action-flow')
    (directory / 'example.input.json').write_bytes(sample.encode('utf-8'))
    expected = json.loads(installed_command(directory, 'preflight', example, '--input', 'example.input.json', '--http-request-checks'))
    if journey(exampleInput=sample) != expected:
        raise RuntimeError('bundled sample produced different CLI and editor preflight reports')
    workflow = json.loads(example.read_bytes())
    workflow['input_schema']['properties']['record_id'] = {'type': 'integer', 'minimum': 0}
    (directory / 'integer-input.workflow.json').write_text(json.dumps(workflow), encoding='utf-8')
    raw = '{\n"record_id":1' + '0' * 309 + ',"title":"Synthetic review"}\n'
    inputs = [raw, raw, raw, raw.replace(':1', ':-1', 1)]
    for name, payload in [('positive.input.json', raw), ('negative.input.json', inputs[3]),
                          ('ambiguous.input.json', '{"test":1,\n"test":2}')]:
        (directory / name).write_bytes(payload.replace('\n', '\r\n').encode('utf-8'))
    reports = journey(inputParity=inputs)
    # Playwright CLI yields at a native picker. Handle it in the next command.
    picker = browser('run-code', """page => page.getByRole('button', {name:'Load input file'}).press('Enter')""")
    if '[File chooser]' not in picker:
        raise RuntimeError('keyboard activation did not open the native input file chooser')
    browser('upload', str(directory / 'positive.input.json'))
    staged = browser('run-code', '--raw', """async page => {
        await page.getByText('Input file loaded. Not checked yet.', {exact:true}).waitFor();
        return {text:await page.locator('#draft-input-json').inputValue()};
    }""")
    if json.loads(staged) != {'text': raw}:
        raise RuntimeError('keyboard file selection did not load the reviewed input')
    if json.loads((directory / 'integer-input.saved.json').read_bytes()) != workflow:
        raise RuntimeError('test input changed the downloaded DSL')
    profiles = [[], ['--http-mapping-checks'], ['--http-request-checks'], ['--http-request-checks']]
    if not isinstance(reports, list) or len(reports) != len(profiles):
        raise RuntimeError('missing raw input browser reports')
    for i, (report, options) in enumerate(zip(reports, profiles, strict=True)):
        result = installed_call(directory, 'preflight', 'integer-input.saved.json', '--input-stdin',
                                '--format', 'json', *options, input_text=inputs[i])
        from_file = installed_call(directory, 'preflight', 'integer-input.saved.json', '--input',
                                   'negative.input.json' if i == 3 else 'positive.input.json', '--format', 'json', *options)
        if (result.returncode != int(i == 3) or from_file.returncode != result.returncode
                or json.loads(result.stdout) != report or json.loads(from_file.stdout) != report
                or report['ready'] is not (i != 3)
                or (i == 3 and report['input']['error_code'] != 'input_number_too_small')):
            raise RuntimeError('browser and installed CLI disagreed on the same test input')


def check_graph_mapping_handoff(directory, example, journey):
    from skill2workflow.visualizer import workflow_to_litegraph

    source = json.loads(example.read_bytes())
    action = next(n for n in source['nodes'] if (n.get('connector') or {}).get('id') == 'http')
    graph = workflow_to_litegraph(source)
    visual = next(n for n in graph['nodes'] if n['properties']['workflow_node_id'] == action['id'])
    request = visual['properties']['connector']['request']
    request['url'] = 'https://example.invalid/reviewed'
    request['input_mapping'] = [{'from': '/input/title', 'to': '/body/graph-only'}]
    (directory / 'mapping-conflict.graph.json').write_text(json.dumps(graph), encoding='utf-8')
    if journey(mappingHandoff=action['id']) != {'mapping_handoff': True}:
        raise RuntimeError('browser did not complete the graph mapping repair')
    recovery = json.loads((directory / 'mapping-recovery.graph.json').read_bytes())
    row = next(n for n in recovery['nodes'] if n['properties']['workflow_node_id'] == action['id'])
    if row['properties']['connector']['request'] != request:
        raise RuntimeError('recovery download discarded the visual request')
    saved = json.loads((directory / 'mapping-pair.dsl.json').read_bytes())
    action['connector']['request']['url'] = request['url']
    if json.dumps(saved, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('mapping repair changed the executable workflow')
    args = ('--check-export', 'mapping-pair.dsl.json')
    rejected = installed_call(directory, 'write-back', example, 'mapping-recovery.graph.json', *args)
    if (rejected.returncode, rejected.stdout, rejected.stderr) != (
            1, '', 'graph connector configuration differs from the saved DSL\n'):
        raise RuntimeError('the installed verifier did not distinguish the recovery graph')
    reason = installed_call(directory, 'write-back', example, 'mapping-recovery.graph.json', *args, '--explain-mismatch')
    graph_index = recovery['nodes'].index(row)
    dsl_index = next(i for i, n in enumerate(saved['nodes']) if n['id'] == action['id'])
    if (reason.returncode != 1 or reason.stdout or
            f'Graph: /nodes/{graph_index}/properties/connector/request/input_mapping/0/from\n' not in reason.stderr or
            f'Saved DSL: /nodes/{dsl_index}/connector/request/input_mapping/0/from\n' not in reason.stderr or
            'Use DSL mappings in graph' not in reason.stderr or '/input/title' in reason.stderr):
        raise RuntimeError('installed explanation did not locate the changed mapping in both downloads')
    installed_command(directory, 'write-back', example, 'mapping-pair.graph.json', *args, '--explain-mismatch')


def check_connector_handoff(directory, example, journey):
    from skill2workflow.visualizer import workflow_to_litegraph

    source = json.loads(example.read_bytes())
    graph = workflow_to_litegraph(source)
    action, assertion = [row for row in graph['nodes'] if row['properties'].get('node_type') == 'tool_call']
    action_id, assertion_id = [row['properties']['workflow_node_id'] for row in (action, assertion)]
    url = 'https://example.invalid/reviewed'
    action['properties']['connector']['request']['url'] = url
    action['properties']['connector']['credentials'][0]['handle'] = 'private-recovery-handle'
    assertion['properties']['connector']['assertions'][0]['equals'] = False
    (directory / 'connector-conflict.graph.json').write_text(json.dumps(graph), encoding='utf-8')
    if journey(connectorHandoff=[action_id, assertion_id]) != {'connector_handoff': True}:
        raise RuntimeError('browser did not reconcile both graph connectors')
    next(n for n in source['nodes'] if n['id'] == action_id)['connector']['request']['url'] = url
    saved = json.loads((directory / 'connector-pair.dsl.json').read_bytes())
    if json.dumps(saved, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('connector repair changed execution or lost the reviewed URL')
    for phase, field in [('recovery', '/credentials/0/handle'), ('partial', '/assertions/0/equals')]:
        path = 'connector-' + phase + '.graph.json'
        value = json.loads((directory / path).read_bytes())
        rows = {n['properties']['workflow_node_id']: n['properties']['connector'] for n in value['nodes']
                if n['properties'].get('node_type') == 'tool_call'}
        if (rows[assertion_id]['assertions'][0]['equals'] is not False or
                (rows[action_id]['credentials'][0]['handle'] == 'private-recovery-handle') != (phase == 'recovery')):
            raise RuntimeError('recovery or partial graph lost its unreviewed connector')
        verdict = installed_call(directory, 'write-back', example, path, '--check-export', 'connector-pair.dsl.json',
                                 '--explain-mismatch')
        if (verdict.returncode != 1 or verdict.stdout or field + '\n' not in verdict.stderr or
                'Match graph connector to DSL' not in verdict.stderr or 'private-' in verdict.stderr):
            raise RuntimeError('export verifier did not distinguish both graph connector repairs')
    installed_command(directory, 'write-back', example, 'connector-pair.graph.json', '--check-export', 'connector-pair.dsl.json')


def check_retry_handoff(directory, example, journey):
    from skill2workflow.visualizer import workflow_to_litegraph

    source = json.loads(example.read_bytes())
    action = next(n for n in source['nodes'] if (n.get('connector') or {}).get('id') == 'http')
    action.pop('retry', None)
    source['policies']['default_retry'] = {'max_attempts': 2, 'backoff_ms': 125}
    graph = workflow_to_litegraph(source)
    i = next(i for i, n in enumerate(graph['nodes']) if n['properties']['workflow_node_id'] == action['id'])
    graph['nodes'][i]['properties']['retry'] = {'max_attempts': 0, 'backoff_ms': None, 'x-view': 'keep'}
    (directory / 'retry-source.json').write_text(json.dumps(source), encoding='utf-8')
    (directory / 'retry-conflict.graph.json').write_text(json.dumps(graph), encoding='utf-8')
    numeric = graph_focused_on_node(source, action)
    props = next(v['properties'] for v in numeric['nodes'] if v['properties']['workflow_node_id'] == action['id'])
    props.update(timeout_ms=[1], declare_retry=True, retry={'max_attempts': '2.0', 'backoff_ms': '1250e-1'})
    (directory / 'numeric.graph.json').write_text(json.dumps(numeric), encoding='utf-8')
    observed = journey(retryHandoff=action['id'])
    if observed.get('retry_handoff') is not True:
        raise RuntimeError('browser did not qualify the retry handoff')
    saved = json.loads((directory / 'retry-pair.dsl.json').read_bytes())
    if json.dumps(saved, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('cleaning an unused retry changed the executable DSL')
    recovery = json.loads((directory / 'retry-recovery.graph.json').read_bytes())
    row = next(n for n in recovery['nodes'] if n['properties']['workflow_node_id'] == action['id'])
    if row['properties']['retry'] != graph['nodes'][i]['properties']['retry']:
        raise RuntimeError('recovery download dropped unused retry fields')
    del row['properties']['retry']['max_attempts']
    cleaned = json.loads((directory / 'retry-pair.graph.json').read_bytes())
    if json.dumps(recovery, sort_keys=True) != json.dumps(cleaned, sort_keys=True):
        raise RuntimeError('clean copy changed fields beyond the unused retry')
    for phase in ('recovery', 'again', 'pair', 'reopened'):
        result = installed_call(directory, 'write-back', 'retry-source.json', 'retry-' + phase + '.graph.json',
                                '--check-export', 'retry-pair.dsl.json')
        expected = ((1, '', 'graph shows an unused node retry override\n') if phase in ('recovery', 'again')
                    else (0, 'Editor exports match.\n', ''))
        if (result.returncode, result.stdout, result.stderr) != expected:
            raise RuntimeError('installed verifier misidentified the retry download: ' + phase)
    action.update(timeout_ms=2500, retry={'max_attempts': 2, 'backoff_ms': 125})
    edited = json.loads((directory / 'numeric.dsl.json').read_bytes())
    if json.dumps(edited, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('numeric repair changed the wrong field, value or type')
    installed_command(directory, 'write-back', 'retry-source.json', 'numeric-pair.graph.json', '--check-export', 'numeric.dsl.json')
    action['retry'] = {'max_attempts': 1}
    mixed = json.loads((directory / 'retry-mixed.dsl.json').read_bytes())
    if json.dumps(mixed, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('viewing the inherited delay wrote it into the DSL or changed unrelated fields')
    plan = json.loads(installed_command(directory, 'explain', 'retry-mixed.dsl.json', '--format', 'json'))
    policy = next(n['retry'] for n in plan['nodes'] if n['id'] == action['id'])
    preview = observed['mixed_preview']
    if (policy != {'max_attempts': 1, 'backoff_ms': 125}
            or f"up to {policy['max_attempts']} retry (node override)" not in preview
            or f"{policy['backoff_ms']} ms (workflow default)" not in preview):
        raise RuntimeError('visible retry limit or delay differs from the installed explanation of the saved DSL')
    del action['retry']
    inherited = json.loads((directory / 'retry-inherited.graph.json').read_bytes())['extra']['source_workflow']
    if json.dumps(inherited, sort_keys=True) != json.dumps(source, sort_keys=True):
        raise RuntimeError('clearing both retry overrides did not restore DSL inheritance')


def check_approval_handoff(directory, workflow, journey, browser):
    """A legacy graph may inherit its approval to send HTTP; both reviewed downloads must show it."""
    from skill2workflow.visualizer import workflow_to_litegraph

    source = copy.deepcopy(workflow)
    gate = next(n for n in source['nodes'] if n['type'] == 'human_gate')
    gate['timeout_ms'] = 4200
    graph = graph_focused_on_node(source, gate)
    props = next(n['properties'] for n in graph['nodes'] if n['properties']['workflow_node_id'] == gate['id'])
    del props['action']['prompt'], props['timeout_ms']
    (directory / 'approval-source.json').write_text(json.dumps(source), encoding='utf-8')
    (directory / 'sparse-gate.json').write_text(json.dumps(graph), encoding='utf-8')
    check = ('write-back', 'approval-source.json')
    refused = installed_call(directory, *check, 'sparse-gate.json', '--check-export', 'approval-source.json')
    if refused.returncode != 1 or refused.stdout or refused.stderr != 'graph action differs from the saved DSL\n':
        raise RuntimeError('the installed verifier accepted a hidden approval or gave the wrong reason')
    conflict = workflow_to_litegraph(source)
    conflict['workflow']['version'] = 'wrong-version-canary'
    (directory / 'conflicting-header.json').write_text(json.dumps(conflict), encoding='utf-8')
    refused = installed_call(directory, *check, 'conflicting-header.json', '--check-export', 'approval-source.json')
    if refused.returncode != 1 or refused.stdout or 'graph workflow.version' not in refused.stderr or 'canary' in refused.stderr:
        raise RuntimeError('the installed verifier did not refuse a mislabeled workflow version safely')
    expected_header = {**graph['workflow'], 'x-review': 'retain'}
    unsupported = dict(graph, version='unknown-format-canary')
    (directory / 'unsupported-format.json').write_text(json.dumps(unsupported), encoding='utf-8')
    refused = installed_call(directory, *check, 'unsupported-format.json', '--check-export', 'approval-source.json')
    if refused.returncode != 1 or refused.stdout or 'graph format version' not in refused.stderr or 'canary' in refused.stderr:
        raise RuntimeError('the installed verifier did not distinguish an unsupported graph format')
    graph['workflow'] = {'id': source['workflow']['id'], 'x-review': 'retain'}
    (directory / 'partial-header.json').write_text(json.dumps(graph), encoding='utf-8')
    revised = 'Wait for the revised amount to be approved.'
    expected = {'id': gate['id'], 'prompt': gate['action']['prompt'], 'revised': revised,
                'name': source['workflow']['name']}
    if journey(sparseGate=expected) != {'approval_visible': True}:
        raise RuntimeError('browser did not complete the approval handoff')
    # A native confirm suspends a Playwright CLI command. Accept it explicitly
    # before checking the still-live editor; never stub the browser's dialog.
    path = json.dumps(str(directory / 'conflicting-header.json'))
    attempted = browser('run-code', "page => page.getByLabel('Load JSON').setInputFiles(" + path + ")")
    if 'confirm' not in attempted.lower():
        raise RuntimeError('the dirty editor did not ask to replace the current draft: ' + attempted[:300])
    browser('dialog-accept')
    if journey(retainedGate=expected) != {'header_checked': True}:
        raise RuntimeError('the mislabeled graph import lost the original approval')
    if json.loads((directory / 'approval.dsl.json').read_bytes()) != source:
        raise RuntimeError('viewing a sparse approval changed the saved DSL')
    for name in ('approval.graph.json', 'approval-selected.graph.json'):
        installed_command(directory, *check, name, '--check-export', 'approval.dsl.json')
    retained = json.loads((directory / 'retained.graph.json').read_bytes())
    if retained['workflow'] != expected_header:
        raise RuntimeError('reopening the partial header lost a source field or graph extension')
    gate['action']['prompt'] = revised
    if json.loads((directory / 'retained.dsl.json').read_bytes()) != source:
        raise RuntimeError('refused header import replaced the active workflow or lost its approval edit')
    installed_command(directory, *check, 'retained.graph.json', '--check-export', 'retained.dsl.json')


def qualify(cli, headed=False, bundle_handoff=False):
    from skill2workflow.ui import find_ui_root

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
        (directory / 'browser-example.md').write_text(
            '---\nname: reviewed\ndescription: Browser-only synthetic example.\n---\n## Steps\n1. Review\n',
            encoding='utf-8')

        def run(*args):
            result = subprocess.run([program, '--session', session, *args], cwd=tmp,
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
            phase = (('fallback-' + mode['fallbackReview']) if 'fallbackReview' in mode else
                     next((key for key in mode if key not in ('directory', 'origin', 'bundleDsl')), 'httpCorrection'))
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
            if journey() != {'missing_corrected_missing': True, 'request_preflights': 2}:
                raise RuntimeError('browser journey did not return its complete evidence')
            verify_downloads(directory, original)
            check_approval_handoff(directory, original, journey, run)
            check_first_approval_prompt(directory, original, journey)
            check_mapping_review(directory, example.parent / 'http-action-flow.workflow.json', journey)
            check_input_parity(directory, example.parent / 'http-action-flow.workflow.json', journey, run)
            check_fallback_review(directory, journey, run)
            check_checklist_capacity(directory, journey)
            check_graph_mapping_handoff(directory, example.parent / 'http-action-flow.workflow.json', journey)
            check_connector_handoff(directory, example.parent / 'http-action-flow.workflow.json', journey)
            check_retry_handoff(directory, example.parent / 'http-action-flow.workflow.json', journey)
            static_posts = check_static_handoff(directory, root, sample, original, journey)
            for phase in ('original', 'corrected'):
                message = installed_command(directory, 'write-back', args.get('bundleDsl', example),
                                            phase + '.graph.json', '--check-export', phase + '.dsl.json')
                if message != 'Editor exports match.\n':
                    raise RuntimeError('installed CLI did not confirm the ' + phase + ' export pair')
            stale = installed_call(directory, 'write-back', args.get('bundleDsl', example),
                                   'corrected.graph.json', '--check-export', 'original.dsl.json')
            if (stale.returncode, stale.stdout, stale.stderr) != (
                    1, '', 'embedded Workflow DSL differs from the saved DSL\n'):
                raise RuntimeError('installed CLI did not refuse the stale browser download')
            # Keep the verified download intact. A separate copy still embeds
            # the right DSL, but a severed input no longer depicts its wiring.
            graph_copy = json.loads((directory / 'corrected.graph.json').read_bytes())
            link = graph_copy['links'][0]
            target = next(node for node in graph_copy['nodes'] if node['id'] == link[3])
            target['inputs'][link[4]]['link'] = None
            (directory / 'disconnected.json').write_text(json.dumps(graph_copy), encoding='utf-8')
            disconnected = installed_call(directory, 'write-back', args.get('bundleDsl', example),
                                          'disconnected.json', '--check-export', 'corrected.dsl.json')
            if (disconnected.returncode, disconnected.stdout, disconnected.stderr) != (
                    1, '', 'graph wiring is inconsistent; check link IDs, endpoints and ports\n'):
                raise RuntimeError('installed CLI did not refuse a disconnected port')
            if journey(wiringRecovery=True) != {'wiring_recovery': True}:
                raise RuntimeError('browser did not complete the wiring recovery')
            recovery = json.loads((directory / 'recovery.graph.json').read_bytes())
            recovered_input = next(n for n in recovery['nodes'] if n['id'] == link[3])['inputs'][link[4]]
            embedded = json.dumps(recovery['extra']['source_workflow'], sort_keys=True)
            if recovered_input['link'] is not None or embedded != json.dumps(graph_copy['extra']['source_workflow'], sort_keys=True):
                raise RuntimeError('Save Graph did not preserve the disconnected draft and its embedded DSL')
            repaired = json.loads((directory / 'reconnected.dsl.json').read_bytes())
            if json.dumps(repaired, sort_keys=True) != embedded:
                raise RuntimeError('port repair changed the reviewed Workflow DSL')
            checked = installed_command(directory, 'write-back', args.get('bundleDsl', example),
                                        'reconnected.graph.json', '--check-export', 'reconnected.dsl.json')
            if checked != 'Editor exports match.\n':
                raise RuntimeError('reconnected browser downloads do not agree')
            mixed = json.loads((example.parent / 'http-action-flow.workflow.json').read_bytes())
            targets = {}
            for i, node in enumerate(mixed['nodes']):
                connector = node.get('connector') or {}
                if connector.get('id') in ('http', 'http_assert'):
                    kind = connector['id']
                    connector['request']['url'] = '' if kind == 'http' else 'HTTPS://example.invalid/ready'
                    targets[kind] = {'id': node['id'], 'pointer': f'/nodes/{i}/connector/request/url',
                                     'line': node['metadata']['source']['line']}
            (directory / 'mixed-requests.json').write_text(json.dumps(mixed), encoding='utf-8')
            if journey(choiceReview=targets) != {'choice_preview': True}:
                raise RuntimeError('browser did not confirm the chosen request preview')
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
    result = {'ok': True, 'installed': True, 'real_browser': True, 'request_preflights': 2, 'verified_export_pairs': 2,
              'verified_port_repair': True, 'verified_choice_preview': True, 'verified_approval_handoff': True,
              'verified_workflow_header': True, 'verified_first_approval_prompt': True, 'verified_mapping_review': True,
              'verified_mapping_handoff': True, 'verified_connector_handoff': True, 'verified_retry_handoff': True,
              'verified_retry_preview': True, 'verified_static_handoff': True, 'static_helper_posts': static_posts,
              'verified_input_parity': True, 'verified_example_input': True, 'verified_canvas_capacity': True,
              'verified_canvas_review_handoff': True, 'verified_fallback_review': True}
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
