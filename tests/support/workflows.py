"""Small DSL fixtures shared by the CLI, HTTP ingress and executor journeys."""
import json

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
