"""Small DSL fixtures shared by the CLI, HTTP ingress and executor journeys."""
import json
from copy import deepcopy
from unittest.mock import patch

from scripts.skill2workflow_testing.service import approval_workflow, linear_workflow, tool_workflow as tool_workflow


def approval_then_http(workflow_id, name, title, connector, *, edge_ids):
    """A review and HTTP call share the failure exit in this two-action fixture."""
    flow = approval_workflow(workflow_id, name)
    flow["nodes"][1]["on_success"] = "call_api"
    flow["nodes"].insert(2, {"id": "call_api", "type": "tool_call", "title": title,
                             "on_success": "end", "on_failure": "failure", "connector": connector})
    flow["edges"][1]["to"] = "call_api"
    flow["edges"].extend([
        {"from": "call_api", "to": "end", "label": "next"},
        {"from": "call_api", "to": "failure", "label": "failure"},
    ])
    for edge, edge_id in zip(flow["edges"], edge_ids, strict=True):
        edge["id"] = edge_id
    return flow


def invalid_step_edges():
    """The two edges share an ID; the first targets an undeclared node."""
    flow = linear_workflow("workflow_invalid", "invalid")
    flow["nodes"][0]["on_success"] = "step"
    flow["nodes"][1:1] = [
        {"id": "step", "type": "step", "title": "Step", "on_success": "end", "on_failure": "failure"},
        {"id": "failure", "type": "failure", "title": "Failure"},
    ]
    flow["edges"] = [
        {"id": "edge_1", "from": "start", "to": "missing", "condition": None, "label": "next"},
        {"id": "edge_1", "from": "step", "to": "end", "condition": None, "label": "next"},
    ]
    return flow


def bearer_header(handle="demo_api_token"):
    return {"target": "header", "name": "Authorization", "handle": handle, "prefix": "Bearer "}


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


def numbered_skill_source(section, name):
    return (
        f"---\nname: {name}\n---\n\n## {section}\n\n"
        "1. Prepare output\n"
        "2. Ask user for approval\n"
        "3. Verify completion\n"
    )


def assert_numbered_skill_review(test, compiled, section, source_path):
    from skill2workflow.compiler import validate_workflow

    workflow = compiled["workflow"]
    test.assertEqual(validate_workflow(workflow), [])
    test.assertEqual(
        compiled["review"],
        {
            "schema_version": "skill2workflow-skill-compile-review-0.1.0",
            "ordered_step_count": 3,
            "executable_node_count": 3,
            "human_gate_count": 1,
            "verification_node_count": 1,
            "hard_gate_count": 0,
            "notices": ["inferred_node:1:step:", "inferred_node:2:human_gate:approval", "inferred_node:3:verification:verify"],
        },
    )
    nodes = workflow["nodes"][1:-2]
    test.assertEqual(
        [node["title"] for node in nodes],
        ["Prepare output", "Ask user for approval", "Verify completion"],
    )
    test.assertEqual(
        [node["type"] for node in nodes],
        ["step", "human_gate", "verification"],
    )
    test.assertEqual(
        [node["metadata"]["source"] for node in nodes],
        [
            {
                "file": source_path,
                "kind": "ordered_step",
                "index": index,
                "line": index + 6,
                "section": section,
                "inferred_type": ["step", "human_gate", "verification"][index - 1],
                "matched_term": [None, "approval", "verify"][index - 1],
            }
            for index in range(1, 4)
        ],
    )
    test.assertNotIn("Review skill guidance", json.dumps(workflow))
