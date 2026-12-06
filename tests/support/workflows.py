"""Small DSL fixtures shared by the CLI, HTTP ingress and executor journeys."""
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
