#!/usr/bin/env python3
"""Qualify actual CLI HTTP assertions, optionally using an installed wheel."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from http.server import BaseHTTPRequestHandler

try:
    from .smoke_http_fixture import HTTPServer
except ImportError:
    from smoke_http_fixture import HTTPServer


CASES = (
    ('ready', 'ready', True, 'true', True),
    ('unready', 'ready', True, 'false', False),
    ('decimal', 'number', 0.1, '0.1', True),
    ('integer-decimal', 'number', 1, '1e0', True),
    ('rounded-integer', 'number', 9007199254740992, '9007199254740993.0', False),
    ('underflow', 'number', 0, '1e-9999', False),
    ('rounded-fraction', 'number', 0.1, '0.10000000000000001', False),
    ('tiny-equal', 'number', 5e-324, '5e-324', True),
    ('source-integer', 'number', 9007199254740993, '9007199254740993.0', True),
    ('source-negative-integer', 'number', -9007199254740993, '-9007199254740993.0', True),
)
SOURCE_NUMBER_LITERALS = {
    'source-integer': '9007199254740993.0',
    'source-negative-integer': '-9007199254740993.0',
}
PRECISION_REFUSALS = (
    '## Steps\n1. private-source-canary <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/check"},"assertions":[{"path":"/amount","equals":1e-9999}]} -->\n',
    '## Steps\n1. private-source-canary <!-- skill2workflow: http {"request":{"url":"https://example.invalid/send","body":{"amount":1e-9999}}} -->\n',
    '<!-- skill2workflow: input_schema {"type":"object","properties":{"amount":{"type":"number","minimum":1e-9999}}} -->\n## Steps\n1. private-source-canary\n',
)


CASES = (
    ('ready', 'ready', True, 'true', True),
    ('unready', 'ready', True, 'false', False),
    ('decimal', 'number', 0.1, '0.1', True),
    ('integer-decimal', 'number', 1, '1e0', True),
    ('rounded-integer', 'number', 9007199254740992, '9007199254740993.0', False),
    ('underflow', 'number', 0, '1e-9999', False),
    ('rounded-fraction', 'number', 0.1, '0.10000000000000001', False),
    ('tiny-equal', 'number', 5e-324, '5e-324', True),
    ('source-integer', 'number', 9007199254740993, '9007199254740993.0', True),
    ('source-negative-integer', 'number', -9007199254740993, '-9007199254740993.0', True),
)
SOURCE_NUMBER_LITERALS = {
    'source-integer': '9007199254740993.0',
    'source-negative-integer': '-9007199254740993.0',
}
PRECISION_REFUSALS = (
    '## Steps\n1. private-source-canary <!-- skill2workflow: http_assert {"request":{"url":"https://example.invalid/check"},"assertions":[{"path":"/amount","equals":1e-9999}]} -->\n',
    '## Steps\n1. private-source-canary <!-- skill2workflow: http {"request":{"url":"https://example.invalid/send","body":{"amount":1e-9999}}} -->\n',
    '<!-- skill2workflow: input_schema {"type":"object","properties":{"amount":{"type":"number","minimum":1e-9999}}} -->\n## Steps\n1. private-source-canary\n',
)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.request_count += 1
        payload = self.server.responses.get(self.path, b'{}')
        self.send_response(200)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('X-Private', 'header-canary')
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    environment = os.environ.copy()
    environment['PYTHONNOUSERSITE'] = '1'
    if args.executable:
        command = [str(args.executable.resolve())]
        environment.pop('PYTHONPATH', None)
    else:
        command = [sys.executable, '-m', 'skill2workflow.cli']
        environment['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src')
    server = HTTPServer(('127.0.0.1', 0), Handler)
    server.request_count = 0
    # Literal response tokens must reach the client without server-side rounding.
    server.responses = {
        '/' + name: ('{"' + field + '":' + literal + ',"private":"response-canary"}').encode()
        for name, field, expected, literal, matches in CASES
    }
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, field, expected, _literal, matches in CASES:
                initial_requests = server.request_count
                request = {'url': f'http://127.0.0.1:{server.server_port}/' + name}
                expectation = SOURCE_NUMBER_LITERALS.get(name, json.dumps(expected))
                config = ('{"request":' + json.dumps(request) + ',"assertions":[{"path":'
                          + json.dumps('/' + field) + ',"equals":' + expectation + '}]}')
                skill = root / 'SKILL.md'
                skill.write_text('## Steps\n1. 校验结果 <!-- skill2workflow: http_assert ' + config + ' -->\n2. Deliver\n', encoding='utf-8')
                source = root / 'workflow.json'
                for arguments in (['compile', str(skill), '--review', '-o', str(source)],
                                  ['validate', str(source), '--format', 'json'],
                                  ['run', str(source), '--state-dir', str(root / name), '--storage', 'sqlite']):
                    result = subprocess.run(command + arguments, cwd=str(root), env=environment,
                                            capture_output=True, text=True, timeout=30)
                    if result.returncode:
                        raise RuntimeError('HTTP assertion CLI qualification failed')
                    if arguments[0] != 'run' and server.request_count != initial_requests:
                        raise RuntimeError('Skill compilation or validation made an HTTP request')
                    if arguments[0] == 'compile' and json.loads(result.stdout).get('verification_node_count') != 1:
                        raise RuntimeError('Skill HTTP assertion review count is invalid')
                state = json.loads(result.stdout)
                workflow = json.loads(source.read_text(encoding='utf-8'))
                check = workflow['nodes'][1]
                if (check['type'] != 'tool_call' or check['connector']['id'] != 'http_assert'
                        or check['title'] != '校验结果' or check['metadata']['source']['line'] != 2):
                    raise RuntimeError('Skill HTTP assertion compilation qualification failed')
                compiled_expected = check['connector']['assertions'][0]['equals']
                if compiled_expected != expected or type(compiled_expected) is not type(expected):
                    raise RuntimeError('Skill numeric expectation qualification failed')
                if state['status'] != ('completed' if matches else 'failed') or ('node_002_deliver' in state['node_results']) != matches:
                    raise RuntimeError('HTTP assertion transition qualification failed')
                check_result = state['node_results'][check['id']]
                if check_result['output']['matched'] != matches or (not matches and check_result['error'] != 'http assertion did not match'):
                    raise RuntimeError('HTTP assertion comparison qualification failed')
                saved = subprocess.run(command + ['show', state['run_id'], '--state-dir', str(root / name), '--storage', 'sqlite'],
                                       cwd=str(root), env=environment, capture_output=True, text=True, timeout=30)
                if saved.returncode or json.loads(saved.stdout) != state:
                    raise RuntimeError('HTTP assertion persisted result qualification failed')
                if server.request_count != initial_requests + 1:
                    raise RuntimeError('HTTP assertion request count is invalid')
                if any(marker in json.dumps(state) for marker in ('response-canary', 'header-canary')):
                    raise RuntimeError('HTTP assertion retained response values')
            for rejected_source in PRECISION_REFUSALS:
                initial_requests = server.request_count
                skill.write_text(rejected_source, encoding='utf-8')
                source.write_bytes(b'existing-output-canary')
                refused = subprocess.run(command + ['compile', str(skill), '-o', str(source)],
                                         cwd=str(root), env=environment, capture_output=True, text=True, timeout=30)
                if (refused.returncode != 1 or refused.stdout
                        or 'JSON number near line' not in refused.stderr
                        or any(marker in refused.stderr for marker in ('private-', '1e-9999'))
                        or source.read_bytes() != b'existing-output-canary'
                        or server.request_count != initial_requests):
                    raise RuntimeError('Skill numeric precision refusal qualification failed')
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    print(json.dumps({'ok': True, 'installed': bool(args.executable), 'cases_verified': len(CASES),
                      'precision_refusals_verified': len(PRECISION_REFUSALS)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
