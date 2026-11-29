"""Bounded, side-effect-free workflow execution explanations.

The explanation is an operator view, not another execution authority.  It
contains topology and policy metadata only; connector request values,
instructions, headers, URLs, credentials, and trigger values are deliberately
not copied into the result.
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional

from ._http_target_review import review_http_target
from ._operator_text import operator_text as _operator_text
from ._skill_source import source_field_hint
from .compiler import validate_workflow_structured
from .retry_policy import effective_retry_policy


WORKFLOW_EXPLANATION_SCHEMA_VERSION = "skill2workflow-workflow-explanation-0.1.0"
MAX_WORKFLOW_EXPLANATION_BYTES = 64 * 1024
MAX_WORKFLOW_EXPLANATION_NODES = 1000
MAX_WORKFLOW_EXPLANATION_EDGES = 2000
MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES = 128


def _validated_explanation_graph(workflow: Dict[str, object]) -> tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    """Share DSL and graph-work bounds without constructing an unused report."""
    if not isinstance(workflow, dict):
        raise ValueError("workflow document must be a JSON object")
    errors = validate_workflow_structured(workflow)
    if errors:
        raise ValueError(str(errors[0]["message"]))

    raw_nodes = workflow.get("nodes", [])
    raw_edges = workflow.get("edges", [])
    if len(raw_nodes) > MAX_WORKFLOW_EXPLANATION_NODES:
        raise ValueError(
            "workflow explanation supports at most "
            f"{MAX_WORKFLOW_EXPLANATION_NODES} nodes"
        )
    if len(raw_edges) > MAX_WORKFLOW_EXPLANATION_EDGES:
        raise ValueError(
            "workflow explanation supports at most "
            f"{MAX_WORKFLOW_EXPLANATION_EDGES} edges"
        )
    return raw_nodes, raw_edges


def build_workflow_explanation(workflow: Dict[str, object]) -> Dict[str, object]:
    """Build a deterministic redacted plan for a valid Workflow DSL document."""

    raw_nodes, raw_edges = _validated_explanation_graph(workflow)

    metadata = workflow.get("workflow")
    if not isinstance(metadata, dict):  # validator already reports this; keep typing narrow.
        raise ValueError("workflow.workflow must be an object")
    policies = workflow.get("policies")
    if not isinstance(policies, dict):
        policies = {}

    nodes = [_node_explanation(node, policies) for node in raw_nodes]
    edges = [_edge_explanation(edge) for edge in raw_edges]
    input_contract = _input_contract(workflow.get("input_schema"))
    connector_count = sum(1 for node in nodes if node["connector"] is not None)
    side_effect_count = sum(
        1 for node in nodes if node["external_side_effect"]
    )
    summary = {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "human_gate_count": sum(1 for node in nodes if node["type"] == "human_gate"),
        "connector_node_count": connector_count,
        "side_effecting_node_count": side_effect_count,
        "terminal_node_count": sum(
            1 for node in nodes if node["type"] in {"end", "failure"}
        ),
        "retrying_node_count": sum(
            1 for node in nodes if node["retry"]["max_attempts"] > 0
        ),
        "timed_node_count": sum(
            1
            for node in nodes
            if node["timeout_ms"] is not None and node["timeout_ms"] > 0
        ),
        "input_property_count": len(input_contract["properties"]),
        "required_input_count": len(input_contract["required"]),
    }
    result: Dict[str, object] = {
        "schema_version": WORKFLOW_EXPLANATION_SCHEMA_VERSION,
        "workflow": {
            "id": str(metadata.get("id", "")),
            "version": str(metadata.get("version", "")),
            "status": str(metadata.get("status", "")),
        },
        "entry": str(workflow.get("entry", "")),
        "summary": summary,
        "nodes": nodes,
        "edges": edges,
        "input_contract": input_contract,
        "policies": _policy_explanation(policies),
        "safety": {
            "side_effect_free": True,
            "connector_calls": False,
            "credentials_resolved": False,
            "raw_values_included": False,
        },
    }
    encoded = json.dumps(
        result,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > MAX_WORKFLOW_EXPLANATION_BYTES:
        raise ValueError(
            "workflow explanation exceeds "
            f"{MAX_WORKFLOW_EXPLANATION_BYTES} bytes"
        )
    pretty_encoded = json.dumps(
        result,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    ).encode("utf-8")
    if len(pretty_encoded) > MAX_WORKFLOW_EXPLANATION_BYTES:
        raise ValueError(
            "workflow explanation exceeds "
            f"{MAX_WORKFLOW_EXPLANATION_BYTES} bytes"
        )
    return result


def render_workflow_explanation_text(explanation: Dict[str, object]) -> str:
    """Render the fixed explanation contract as a compact operator summary."""

    workflow = explanation["workflow"]
    summary = explanation["summary"]
    lines = [
        "Workflow {}@{} ({})".format(
            _operator_text(workflow["id"]),
            _operator_text(workflow["version"]),
            _operator_text(workflow["status"]),
        ),
        "entry: {}".format(_operator_text(explanation["entry"])),
        "nodes: {}; edges: {}; human gates: {}; external side effects: {}".format(
            summary["node_count"],
            summary["edge_count"],
            summary["human_gate_count"],
            summary["side_effecting_node_count"],
        ),
        "inputs: {} properties ({} required)".format(
            summary["input_property_count"], summary["required_input_count"]
        ),
        "nodes:",
    ]
    for node in explanation["nodes"]:
        transitions = node["transitions"]
        transition_text = ", ".join(
            "{}={}".format(key, _operator_text(value))
            for key, value in transitions.items()
            if value is not None
        ) or "terminal"
        connector = node["connector"]
        connector_text = ""
        if connector is not None:
            connector_text = " connector={}".format(_operator_text(connector["id"]))
        lines.append(
            "- {} [{}]{}; {}".format(
                _operator_text(node["id"]), _operator_text(node["type"]),
                connector_text, transition_text
            )
        )
    return "\n".join(lines) + "\n"


def render_workflow_execution_notes(workflow: Dict[str, object], *, include_plan: bool = True) -> str:
    """Explain built-in dispatch semantics without changing the JSON contract."""
    if include_plan:
        explanation = build_workflow_explanation(workflow)
        nodes = workflow['nodes']
        lines = [render_workflow_explanation_text(explanation).rstrip('\n'), '']
    else:
        nodes, _ = _validated_explanation_graph(workflow)
        lines = []
    lines.append('Execution notes (static; built-in runtime):')
    tool_calls = retrying_tool_calls = 0
    for index, node in enumerate(nodes):
        node_type = node.get('type')
        connector = node.get('connector')
        if node_type == 'human_gate':
            note = 'waits for an explicit approve/reject decision.'
        elif node_type == 'tool_call':
            connector_id = connector.get('id')
            target_issue = review_http_target(connector.get('request'))[0] if connector_id in ('http', 'http_assert') else None
            if target_issue == 'missing_request':
                note = ('HTTP request is missing; built-in dispatch refuses it before credentials or network access. '
                        'Configure an explicit HTTP action; it does not execute shell/code text.')
            elif target_issue == 'missing_url':
                note = 'HTTP URL is missing; built-in dispatch refuses it before credentials or network access. '
                note += ('Set the assertion endpoint in the Skill or source DSL.' if connector_id == 'http_assert'
                         else 'Configure an explicit HTTP action; it does not execute shell/code text.')
            elif target_issue == 'invalid_url':
                note = ('HTTP URL is invalid for this request. Review the HTTP(S) scheme, host, port and '
                        'request target before running it.')
            elif connector_id == 'http_assert':
                note = 'attempts an HTTP request and checks the declared JSON assertions.'
            elif connector_id == 'http':
                note = 'attempts the declared HTTP request; it does not execute shell/code text.'
            elif connector_id == 'manual':
                note = 'manual connector requires a human_gate; tool-call dispatch refuses this binding.'
            else:
                note = ('requires an explicitly registered connector; its behavior depends on that implementation, '
                        'not the instruction text.')
            if target_issue:
                fields = ('connector', 'request') if target_issue == 'missing_request' else ('connector', 'request', 'url')
                note += ' ' + source_field_hint(node, index, *fields)
            policy = effective_retry_policy(node.get('retry'), workflow.get('policies'))
            retries = policy['max_attempts']
            tool_calls += 1
            if retries:
                retrying_tool_calls += 1
                unit = 'retry' if retries == 1 else 'retries'
                note += (f' Dispatch limit per visit: 1 initial attempt + up to {retries} {unit} '
                         f'({policy["backoff_ms"]} ms before each retry).')
            else:
                note += ' Dispatch limit per visit: 1 attempt; no retries.'
        elif node_type == 'end':
            note = 'completes run tracking.'
        elif node_type == 'failure':
            note = 'marks the run failed.'
        elif node_type == 'start':
            note = 'advances control flow only.'
        elif node_type == 'verification':
            note = 'records progress only; does not verify business results.'
        else:
            note = 'records progress only; does not execute the instruction.'
        if connector is not None and node_type != 'tool_call':
            note += ' Connector metadata on this node type is not dispatched.'
        lines.append('- {}: {}'.format(_operator_text(node.get('id', '')), note))
    lines.append(f'Tool calls with retries enabled: {retrying_tool_calls} of {tool_calls}.'
                 if tool_calls else 'No tool calls; connector retries do not apply.')
    if retrying_tool_calls:
        lines.append('Retries can repeat external effects. A dispatch attempt need not send a network request.')
    lines.extend([
        'A hard-gate declaration alone does not create an approval wait.',
        'Completion does not prove the described business work was done.',
        'Full request validity and service policy are not checked.',
        'No nodes were executed; availability, credentials and provider results are not checked.',
    ])
    text = '\n'.join(lines) + '\n'
    if len(text.encode('utf-8')) > MAX_WORKFLOW_EXPLANATION_BYTES:
        raise ValueError(f'workflow execution notes exceed {MAX_WORKFLOW_EXPLANATION_BYTES} bytes')
    return text


def _node_explanation(node: Dict[str, object], policies: Dict[str, object]) -> Dict[str, object]:
    connector = _connector_explanation(node.get("connector"))
    timeout = node.get("timeout_ms")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int)):
        timeout = None
    return {
        "id": str(node.get("id", "")),
        "type": str(node.get("type", "")),
        "transitions": {
            "success": _optional_string(node.get("on_success")),
            "failure": _optional_string(node.get("on_failure")),
            "fallback": _optional_string(node.get("on_fallback")),
        },
        "connector": connector,
        "external_side_effect": bool(
            node.get("type") == "tool_call" and connector is not None
        ),
        "retry": effective_retry_policy(node.get("retry"), policies),
        "timeout_ms": timeout,
    }


def _connector_explanation(value: object) -> Optional[Dict[str, object]]:
    if value is None:
        return None
    if not isinstance(value, dict):
        return {"id": "", "kind": "", "method": "", "credential_handle_count": 0, "input_mapping_count": 0, "external_side_effect": False}
    request = value.get("request")
    if not isinstance(request, dict):
        request = {}
    credentials = value.get("credentials")
    if not isinstance(credentials, list):
        credentials = []
    mappings = request.get("input_mapping")
    if not isinstance(mappings, list):
        mappings = []
    method = request.get("method", "")
    if not isinstance(method, str):
        method = ""
    return {
        "id": str(value.get("id", "")),
        "kind": str(value.get("kind", "")),
        "method": method.upper() if method else "",
        "credential_handle_count": len(credentials),
        "input_mapping_count": len(mappings),
        "external_side_effect": True,
    }


def _edge_explanation(edge: Dict[str, object]) -> Dict[str, object]:
    label = edge.get("label")
    if label not in {"next", "failure", "fallback"}:
        label = "custom" if label is not None else None
    return {
        "from": str(edge.get("from", "")),
        "to": str(edge.get("to", "")),
        "label": label,
        "conditioned": edge.get("condition") is not None,
    }


def _input_contract(schema: object) -> Dict[str, object]:
    if not isinstance(schema, dict):
        return {
            "present": False,
            "type": "object",
            "required": [],
            "properties": [],
            "additional_properties": True,
        }
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        properties = {}
    if len(properties) > MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES:
        raise ValueError(
            "workflow explanation supports at most "
            f"{MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES} input properties"
        )
    required = schema.get("required")
    if not isinstance(required, list):
        required = []
    required_set = {str(name) for name in required}
    summarized = []
    for name in sorted(properties):
        child = properties[name]
        child_type = child.get("type", "") if isinstance(child, dict) else ""
        nested = bool(
            isinstance(child, dict)
            and (
                isinstance(child.get("properties"), dict)
                or isinstance(child.get("items"), dict)
            )
        )
        summarized.append({
            "name": str(name),
            "type": str(child_type),
            "required": str(name) in required_set,
            "nested": nested,
        })
    return {
        "present": True,
        "type": str(schema.get("type", "object")),
        "required": sorted(required_set),
        "properties": summarized,
        "additional_properties": bool(schema.get("additionalProperties", True)),
    }


def _policy_explanation(policies: Dict[str, object]) -> Dict[str, object]:
    retry = policies.get("default_retry")
    if not isinstance(retry, dict):
        retry = {}
    workflow_timeout = policies.get("workflow_timeout_ms")
    if isinstance(workflow_timeout, bool) or not isinstance(workflow_timeout, int):
        workflow_timeout = None
    default_timeout = policies.get("default_timeout_ms")
    if isinstance(default_timeout, bool) or not isinstance(default_timeout, int):
        default_timeout = None
    return {
        "default_retry": {
            "max_attempts": _nonnegative_int(retry.get("max_attempts"), 0),
            "backoff_ms": _nonnegative_int(retry.get("backoff_ms"), 0),
        },
        "default_timeout_ms": default_timeout,
        "workflow_timeout_ms": workflow_timeout,
    }


def _optional_string(value: object) -> Optional[str]:
    return str(value) if isinstance(value, str) else None


def _nonnegative_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return default
