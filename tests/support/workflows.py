"""Small DSL fixtures shared by the CLI, HTTP ingress and executor journeys."""
from scripts.skill2workflow_testing.service import linear_workflow


def tool_workflow(version, workflow_id, name, node_id, title, connector):
    flow = linear_workflow(workflow_id, name, version)
    flow["nodes"][0]["on_success"] = node_id
    flow["nodes"][1:1] = [
        {"id": node_id, "type": "tool_call", "title": title, "connector": connector,
         "on_success": "end", "on_failure": "failure"},
        {"id": "failure", "type": "failure", "title": "Failure"},
    ]
    flow["edges"] = [
        {"id": "edge_start_call", "from": "start", "to": node_id, "label": "next"},
        {"id": "edge_call_end", "from": node_id, "to": "end", "label": "next"},
        {"id": "edge_call_failure", "from": node_id, "to": "failure", "label": "failure"},
    ]
    return flow


def bearer_header():
    return {"target": "header", "name": "Authorization", "handle": "demo_api_token", "prefix": "Bearer "}


def mapped_customer_workflow(version, workflow_id, name, url, source):
    return tool_workflow(version, workflow_id, name, "call_api", "Call API", {
        "id": "http", "kind": "http",
        "request": {"method": "POST", "url": url, "timeout_ms": 2000, "headers": {"Content-Type": "application/json"},
                    "body": {"source": source},
                    "input_mapping": [{"from": "/input/customer_id", "to": "/body/customer_id", "required": True}]},
    })
