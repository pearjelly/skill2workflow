"""Small DSL fixtures shared by the CLI, HTTP ingress and executor journeys."""
from copy import deepcopy
from unittest.mock import patch

from scripts.skill2workflow_testing.service import tool_workflow as tool_workflow


def bearer_header():
    return {"target": "header", "name": "Authorization", "handle": "demo_api_token", "prefix": "Bearer "}


def mapped_customer_workflow(version, workflow_id, name, url, source):
    return tool_workflow(version, workflow_id, name, "call_api", "Call API", {
        "id": "http", "kind": "http",
        "request": {"method": "POST", "url": url, "timeout_ms": 2000, "headers": {"Content-Type": "application/json"},
                    "body": {"source": source},
                    "input_mapping": [{"from": "/input/customer_id", "to": "/body/customer_id", "required": True}]},
    })


def assert_skill_http_target_rules(test, declaration, template, *, title):
    from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
    from skill2workflow.parser import parse_skill_text

    config = deepcopy(template)
    request = config['request']

    def parse(url):
        request['url'] = 'https://example.invalid' + url
        return parse_skill_text(f'## Steps\n1. {title} {declaration(config)}\n')

    paths = ('/private-canary path', '/private-canary/界', '/private-canary\x7f',
             '/private-canary\tpath', '/path?q=private-canary\tvalue', '/path?q=private-canary 界')
    for path in paths:
        with test.subTest(path=repr(path)):
            with test.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$') as error:
                parse(path)
            test.assertNotIn('private-canary', str(error.exception))
    test.assertEqual(validate_workflow(compile_ir_to_workflow(parse('/%E7%95%8C%20path'))), [])
    request['input_mapping'] = [{'from': '/input/q', 'to': '/query/q'}]
    with test.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
        parse('/path?q=private-canary\tvalue')
    test.assertEqual(validate_workflow(compile_ir_to_workflow(parse('/path?q=值 空'))), [])


def assert_skill_http_scheme_rules(test, declaration, template, *, title):
    from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow
    from skill2workflow.connectors import ConnectorExecutionError, ConnectorRuntime
    from skill2workflow.parser import parse_skill_text

    config = deepcopy(template)
    request = config['request']
    for url in ('HTTP://example.invalid/path', 'Https://example.invalid/path'):
        request['url'] = url
        with test.subTest(url=url), patch('skill2workflow.connectors._open_http_request') as transport:
            with test.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
                parse_skill_text(f'## Steps\n1. {title} {declaration(config)}\n')
            transport.assert_not_called()
    ir = parse_skill_text(f'## Steps\n1. {title} {declaration(template)}\n')
    workflow = compile_ir_to_workflow(ir)
    upper = 'HTTPS://example.invalid/path'
    workflow['nodes'][1]['connector']['request']['url'] = upper
    test.assertEqual(validate_workflow(workflow), [])
    with patch('skill2workflow.connectors._open_http_request') as transport:
        with test.assertRaisesRegex(ConnectorExecutionError, 'must be http:// or https://'):
            ConnectorRuntime().execute_connector(workflow['nodes'][1])
        transport.assert_not_called()
    ir['ordered_step_details'][0]['connector']['request']['url'] = upper
    with test.assertRaisesRegex(ValueError, '^Invalid Skill step annotation$'):
        compile_ir_to_workflow(ir)
