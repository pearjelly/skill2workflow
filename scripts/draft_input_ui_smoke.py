#!/usr/bin/env python3
"""Qualify the draft-input UI using only the selected CLI and owned loopback."""

import argparse
import copy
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


def qualify(executable=None, browser_module_tests=False):
    command, environment = command_environment(executable)
    with tempfile.TemporaryDirectory(prefix="s2w-draft-input-") as temporary, running_workspace(command, environment, temporary) as port:
        directory = Path(temporary)
        skill = directory / "SKILL.md"
        schema = {
            "type": "object",
            "properties": {"id": {"type": "string", "minLength": 1}},
            "required": ["id"],
            "additionalProperties": False,
        }
        action = {
            "request": {
                "url": "https://example.invalid/tasks",
                "method": "POST",
                "input_mapping": [{"from": "/input/id", "to": "/body/id"}],
            }
        }
        skill.write_text(
            "---\nname: input-review-smoke\n---\n<!-- skill2workflow: input_schema "
            + json.dumps(schema)
            + " -->\n## Steps\n"
            "1. Review <!-- skill2workflow: human_gate -->\n"
            "2. Submit <!-- skill2workflow: http " + json.dumps(action) + " -->\n3. Deliver\n",
            encoding="utf-8",
        )
        compiled = subprocess.run(
            command + ["compile", str(skill)], env=environment, capture_output=True, text=True, check=True, timeout=10
        )
        workflow = json.loads(compiled.stdout)
        cases = [
            ({"workflow": workflow}, False),
            ({"workflow": workflow, "input": {"id": 12}}, False),
            ({"workflow": workflow, "input": {"id": "private-smoke-input-canary"}}, True),
        ]
        untyped = dict(workflow)
        untyped.pop("input_schema")
        cases.append(({"workflow": untyped, "input": {}}, False))
        for payload, ready in cases:
            status, headers, raw = workspace_response(port, "POST",
                "/api/v1/draft-input-preflights",
                json.dumps(payload).encode("utf-8"),
            )
            report = json.loads(raw)
            if status != 200 or report.get("ready") is not ready or headers.get("Cache-Control") != "no-store":
                raise RuntimeError("draft input UI qualification failed")
            if (
                b"private-smoke-input-canary" in raw
                or b"https://" in raw
                or report.get("safety")
                != {
                    "side_effect_free": True,
                    "connector_calls": False,
                    "credentials_resolved": False,
                    "raw_values_included": False,
                }
            ):
                raise RuntimeError("draft input UI response boundary failed")
        reason_cases = [
            ("input_required", {}, {}),
            ("input_type", {}, {"id": 12}),
            ("input_enum", {"enum": ["allowed"]}, {"id": "private-smoke-input-canary"}),
            ("input_string_too_short", {}, {"id": ""}),
            ("input_string_too_long", {"maxLength": 2}, {"id": "private-smoke-input-canary"}),
            ("input_number_too_small", {"type": "number", "minimum": 2}, {"id": 1}),
            ("input_number_too_large", {"type": "number", "maximum": 2}, {"id": 3}),
            ("input_unknown_property", {}, {"id": "valid", "private-key-canary": True}),
        ]
        for code, constraints, supplied in reason_cases:
            candidate = copy.deepcopy(workflow)
            candidate["input_schema"]["properties"]["id"] = dict({"type": "string", "minLength": 1}, **constraints)
            if constraints.get("type") == "number":
                candidate["input_schema"]["properties"]["id"].pop("minLength")
            status, _, raw = workspace_response(port, "POST",
                "/api/v1/draft-input-preflights",
                json.dumps({"workflow": candidate, "input": supplied}).encode(),
            )
            result = json.loads(raw)
            expected_path = ['input', 'private-key-canary' if code == 'input_unknown_property' else 'id']
            if status != 200 or result.get('ready') is not False or result['input']['error_code'] != code or result['input']['error_path'] != expected_path:
                raise RuntimeError('draft input diagnostic qualification failed')
            if b'private-smoke-input-canary' in raw:
                raise RuntimeError('draft input diagnostic value boundary failed')
        for token, required, ready in (('²', True, False), ('9' * 5000, True, False),
                                       ('0' * 5000, True, True), ('²', False, True)):
            candidate = copy.deepcopy(untyped)
            action_node = next(node for node in candidate['nodes'] if node.get('connector', {}).get('id') == 'http')
            action_node['connector']['request']['input_mapping'] = [
                {'from': '/input/items/' + token, 'to': '/body/item', 'required': required}]
            supplied = {'items': ['private-array-input-canary']}
            status, headers, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
                                           json.dumps({'workflow': candidate, 'input': supplied}).encode('utf-8'))
            result = json.loads(raw)
            if (status != 200 or headers.get('Cache-Control') != 'no-store' or result.get('ready') is not ready
                    or b'private-array-input-canary' in raw
                    or (not ready and not any(issue.get('code') == 'required_mapping_input_missing'
                                             for issue in result.get('issues', [])))):
                raise RuntimeError('draft array mapping qualification failed')
        detailed_requests = [
            ({'url': 'https://example.invalid/tasks', 'input_mapping': [{'from': '/input/value', 'to': '/query/id'}]},
             {'value': ['private-value-canary']}, 'http_query_value_invalid'),
            ({'url': 'https://example.invalid/tasks', 'body': {'parent': 7},
              'input_mapping': [{'from': '/input/value', 'to': '/body/parent/id'}]},
             {'value': 'private-value-canary'}, 'http_body_parent_invalid'),
            ({'url': 'https://example.invalid/tasks', 'input_mapping': [{'from': '/input/value', 'to': '/query/id'}]},
             {'value': 'private-value-canary' * 1000}, 'http_url_too_large'),
            ({'url': 'https://example.invalid/tasks', 'body': {'base': 'x' * 600000},
              'input_mapping': [{'from': '/input/value', 'to': '/body/id'}]},
             {'value': 'private-value-canary' * 30000}, 'http_body_too_large'),
            ({'url': 'https://example.invalid/tasks', 'input_mapping': [{'from': '/input/value', 'to': '/query/id'}]},
             {'value': 'synthetic-record'}, None),
        ]
        for request_spec, supplied, code in detailed_requests:
            candidate = copy.deepcopy(untyped)
            for node in candidate['nodes']:
                if node.get('connector', {}).get('id') == 'http':
                    node['connector']['request'] = request_spec
                elif node.get('connector', {}).get('id') == 'http_assert':
                    node['connector'] = {'id': 'manual', 'kind': 'manual'}
            status, headers, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
                json.dumps({'workflow': candidate, 'input': supplied, 'report_version': '0.2.0'}).encode('utf-8'))
            result = json.loads(raw)
            if (status != 200 or headers.get('Cache-Control') != 'no-store'
                    or result.get('schema_version') != 'skill2workflow-workflow-preflight-0.2.0'
                    or result.get('ready') is not (code is None) or b'private-value-canary' in raw
                    or (code and {issue['code'] for issue in result.get('issues', [])} != {code})):
                raise RuntimeError('draft detailed HTTP mapping qualification failed')
        supplied = {'id': 'synthetic-record', 'private-key-canary': 'private-value-canary'}
        status, _, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
            json.dumps({'workflow': workflow, 'input': supplied, 'report_version': '0.2.0'}).encode('utf-8'))
        result = json.loads(raw)
        if (status != 200 or result.get('ready') is not False or result['input']['error_path'] != ['input']
                or b'private-' in raw):
            raise RuntimeError('draft detailed input privacy qualification failed')
        status, _, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
            json.dumps({'workflow': workflow, 'report_version': '0.4.0'}).encode('utf-8'))
        if status != 400 or json.loads(raw) != {'error': 'draft input preflight rejected'}:
            raise RuntimeError('draft detailed report version qualification failed')
        for configured in (False, True):
            candidate = copy.deepcopy(workflow)
            node = next(n for n in candidate['nodes'] if n.get('connector', {}).get('id') == 'http')
            if not configured:
                del node['connector']['request']
            supplied = {'id': 'private-smoke-input-canary'}
            status, _, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
                json.dumps({'workflow': candidate, 'input': supplied, 'report_version': '0.3.0'}).encode())
            report = json.loads(raw)
            if (status != 200 or report.get('schema_version') != 'skill2workflow-workflow-preflight-0.3.0'
                    or report.get('ready') is not configured or b'private-' in raw or b'https://' in raw
                    or {'node_id': node['id'], 'status': 'configured' if configured else 'missing_request'}
                    not in report['http_requests']):
                raise RuntimeError('draft HTTP request review qualification failed')
        status, _, raw = workspace_response(port, 'POST', '/api/v1/draft-input-preflights',
                                  b'{"workflow":{},"workflow":{}}')
        if status != 400 or json.loads(raw) != {'error': 'draft input preflight rejected'}:
            raise RuntimeError('draft input UI refusal failed')
        status, _, bundle = workspace_response(port, 'GET', '/web/assets/workspace.js')
        if status != 200 or b'/api/v1/draft-input-preflights' not in bundle:
            raise RuntimeError("installed workspace input review unavailable")
        if set(directory.iterdir()) != {skill}:
            raise RuntimeError("draft input checks changed runtime state")
        if browser_module_tests:
            if __package__:
                from .workspace_module_smoke import verify_workspace_bundle
            else:
                from workspace_module_smoke import verify_workspace_bundle
            verify_workspace_bundle(directory, bundle, port)
    result = {'ok': True, 'installed': executable is not None, 'cases_verified': 26, 'module_served': True,
              'diagnostics_verified': 8, 'http_mapping_cases_verified': 7, 'http_request_cases_verified': 2}
    if browser_module_tests:
        result["browser_module_verified"] = True
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path)
    parser.add_argument(
        "--browser-module-tests",
        action="store_true",
        help="Require Node tests against the served module and real reports (development qualification only).",
    )
    arguments = parser.parse_args()
    print(json.dumps(qualify(arguments.executable, arguments.browser_module_tests)))
