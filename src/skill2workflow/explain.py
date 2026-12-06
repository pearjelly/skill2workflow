"""Bounded, side-effect-free workflow execution explanations.

The explanation is an operator view, not another execution authority.  It
contains topology and policy metadata only; connector request values,
instructions, headers, URLs, credentials, and trigger values are deliberately
not copied into the result.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ._http_target_review import http_review_document
from ._operator_text import operator_text as _operator_text
from ._skill_source import recorded_skill_line
from .compiler import validate_workflow_structured
from .review_ir import NodeReview, bound_report, connector_counts, review_safety, workflow_identity
from .retry_policy import effective_retry_policy


WORKFLOW_EXPLANATION_SCHEMA_VERSION = "skill2workflow-workflow-explanation-0.1.0"
MAX_WORKFLOW_EXPLANATION_BYTES = 64 * 1024
MAX_WORKFLOW_EXPLANATION_NODES = 1000
MAX_WORKFLOW_EXPLANATION_EDGES = 2000
MAX_WORKFLOW_EXPLANATION_INPUT_PROPERTIES = 128


class ExplanationGraphLimitExceeded(ValueError):
    """A valid graph is too large for the full-plan view."""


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
        raise ExplanationGraphLimitExceeded(
            "workflow explanation supports at most "
            f"{MAX_WORKFLOW_EXPLANATION_NODES} nodes"
        )
    if len(raw_edges) > MAX_WORKFLOW_EXPLANATION_EDGES:
        raise ExplanationGraphLimitExceeded(
            "workflow explanation supports at most "
            f"{MAX_WORKFLOW_EXPLANATION_EDGES} edges"
        )
    return raw_nodes, raw_edges


def draft_review_document(workflow: Dict[str, object]) -> Dict[str, object]:
    """Represent omitted legacy HTTP requests as empty objects for read-only review."""
    return http_review_document(workflow, omitted_only=True)


def build_draft_explanation(workflow: Dict[str, object]) -> Dict[str, object]:
    return build_workflow_explanation(draft_review_document(workflow))


def build_workflow_explanation(workflow: Dict[str, object]) -> Dict[str, object]:
    """Build a deterministic redacted plan for a valid Workflow DSL document."""

    raw_nodes, raw_edges = _validated_explanation_graph(workflow)

    policies = workflow.get("policies") or {}
    nodes = [_node_explanation(node, policies) for node in raw_nodes]
    edges = [_edge_explanation(edge) for edge in raw_edges]
    input_contract = _input_contract(workflow.get("input_schema"))
    summary = {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "human_gate_count": sum(1 for node in nodes if node["type"] == "human_gate"),
        **connector_counts(nodes),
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
        "workflow": workflow_identity(workflow),
        "entry": str(workflow.get("entry", "")),
        "summary": summary,
        "nodes": nodes,
        "edges": edges,
        "input_contract": input_contract,
        "policies": _policy_explanation(policies),
        "safety": review_safety(),
    }
    return bound_report(result, "workflow explanation", MAX_WORKFLOW_EXPLANATION_BYTES)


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


def render_workflow_execution_notes(workflow: Dict[str, object], *, include_plan: bool = True,
                                    fresh_step_annotations: Optional[Dict[int, bool]] = None) -> str:
    """Explain built-in dispatch semantics without changing the JSON contract."""
    review = http_review_document(workflow)
    if include_plan:
        explanation = build_workflow_explanation(review)
        nodes = workflow['nodes']
        lines = [render_workflow_explanation_text(explanation).rstrip('\n'), '']
    else:
        _validated_explanation_graph(review)
        nodes = workflow['nodes']
        lines = []
    lines.append('Execution notes (static; built-in runtime):')
    if fresh_step_annotations is not None:
        if fresh_step_annotations:
            count = len(fresh_step_annotations)
            lines.append(f'Skill source: {count} ordered step{"s" if count != 1 else ""}; '
                         f'{sum(fresh_step_annotations.values())} explicitly annotated.')
        else:
            lines.append('No supported ordered steps were found. The generated review step only records progress. '
                         'Add a numbered list under ## Checklist to describe the intended steps.')
    tool_calls = retrying_tool_calls = 0
    for index, node in enumerate(nodes):
        facts = node_execution_facts(node, index, workflow.get('policies'))
        line = recorded_skill_line(node)
        origin = ''
        if fresh_step_annotations is not None and line in fresh_step_annotations:
            kind = 'explicit annotation' if fresh_step_annotations[line] else 'inferred from text'
            origin = f' [Skill line {line}; {kind}]'
        if facts['retry'] is not None:
            tool_calls += 1
            retrying_tool_calls += facts['retry']['max_attempts'] > 0
        note = describe_node_execution(facts, recorded_line=None if origin else line)
        lines.append('- {}{}: {}'.format(_operator_text(node.get('id', '')), origin, note))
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


_BEHAVIOR_NOTES = {
    'parallel': 'starts the declared child branches concurrently and waits for their join.',
    'for_each': 'runs the bounded body for each selected item and waits for the children.',
    'sub_workflow': 'runs a pinned published workflow as a child and waits for its result.',
    'wait_signal': 'waits for a matching authenticated signal.',
    'timer': 'persists a deadline and resumes when the timer is due.',
    'decision': 'evaluates the ordered predicates and follows the first match or the default route.',
    'wait_for_approval': 'waits for an explicit approve/reject decision.',
    'http_action': 'attempts the declared HTTP request; it does not execute shell/code text.',
    'http_assertion': 'attempts an HTTP request and checks the declared JSON assertions.',
    'manual_binding_refused': 'manual connector requires a human_gate; tool-call dispatch refuses this binding.',
    'registered_connector': ('requires an explicitly registered connector; its behavior depends on that implementation, '
                             'not the instruction text.'),
    'complete': 'completes run tracking.',
    'fail': 'marks the run failed.',
    'advance': 'advances control flow only.',
    'record_verification': 'records progress only; does not verify business results.',
    'record_only': 'records progress only; does not execute the instruction.',
}


def node_execution_facts(node, index, policies):
    """Classify a validated node without copying text, custom IDs or request values."""
    review = NodeReview(node, policies)
    issue = review.http_target_issue()
    pointer = None
    if issue:
        pointer = f'/nodes/{index}/connector/request' + ('' if issue == 'missing_request' else '/url')
    if review.dispatched:
        behavior = {'http': 'http_action', 'http_assert': 'http_assertion', 'manual': 'manual_binding_refused'
                    }.get(review.connector_id, 'registered_connector')
    else:
        behavior = {'start': 'advance', 'end': 'complete', 'failure': 'fail', 'human_gate': 'wait_for_approval',
                    'verification': 'record_verification'}.get(review.kind, review.kind if review.kind in _BEHAVIOR_NOTES else 'record_only')
    return {'behavior': behavior, 'http_target_issue': issue, 'repair_pointer': pointer,
            'retry': review.retry() if review.dispatched else None,
            'connector_metadata_only': review.binding is not None and not review.dispatched}


def describe_node_execution(facts, *, recorded_line=None):
    behavior, issue = facts['behavior'], facts['http_target_issue']
    note = _BEHAVIOR_NOTES[behavior]
    if issue == 'missing_request':
        note = ('HTTP request is missing; built-in dispatch refuses it before credentials or network access. '
                'Configure an explicit HTTP action; it does not execute shell/code text.')
    elif issue == 'missing_url':
        note = 'HTTP URL is missing; built-in dispatch refuses it before credentials or network access. '
        note += ('Set the assertion endpoint in the Skill or source DSL.' if behavior == 'http_assertion'
                 else 'Configure an explicit HTTP action; it does not execute shell/code text.')
    elif issue == 'invalid_url':
        note = ('HTTP URL is invalid for this request. Review the HTTP(S) scheme, host, port and '
                'request target before running it.')
    if issue:
        location = f' (recorded Skill line {recorded_line})' if recorded_line is not None else ''
        note += f' Source field: {facts["repair_pointer"]}{location}.'
    policy = facts['retry']
    if policy is not None:
        retries = policy['max_attempts']
        if retries:
            unit = 'retry' if retries == 1 else 'retries'
            note += (f' Dispatch limit per visit: 1 initial attempt + up to {retries} {unit} '
                     f'({policy["backoff_ms"]} ms before each retry).')
        else:
            note += ' Dispatch limit per visit: 1 attempt; no retries.'
    if facts['connector_metadata_only']:
        note += ' Connector metadata on this node type is not dispatched.'
    return note


def _node_explanation(node: Dict[str, object], policies: Dict[str, object]) -> Dict[str, object]:
    review = NodeReview(node, policies)
    method = review.request.get("method")
    connector = review.connector_metadata(method=method.upper() if isinstance(method, str) else "")
    if connector is not None:
        connector.update(input_mapping_count=len(review.mappings) if isinstance(review.mappings, list) else 0,
                         external_side_effect=True)
    timeout = node.get("timeout_ms")
    return {
        "id": node["id"],
        "type": review.kind,
        "transitions": {key: node.get("on_" + key) for key in ("success", "failure", "fallback")},
        "connector": connector,
        "external_side_effect": review.dispatched,
        "retry": review.retry(),
        "timeout_ms": timeout if type(timeout) is int else None,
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
    return {
        "default_retry": effective_retry_policy(None, policies),
        "default_timeout_ms": policies.get("default_timeout_ms"),
        "workflow_timeout_ms": policies.get("workflow_timeout_ms"),
    }
