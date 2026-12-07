"""Compile Skill IR into executable Workflow DSL."""

from __future__ import annotations

import re
import copy
from graphlib import CycleError, TopologicalSorter
from itertools import chain
from typing import Any, Dict, List, Set

from ._deadlines import MAX_ACTIVE_TIMEOUT_MS, MAX_NODE_TIMEOUT_MS, MAX_WORKFLOW_TIMEOUT_MS
from .retry_policy import MAX_RETRY_BACKOFF_MS
from .review_ir import NodeReview
from ._skill_source import source_field_hint
from ._json_values import encode_finite_json
from .connectors import (ConnectorExecutionError, MAX_HTTP_ALLOWED_ORIGINS, _normalize_http_origin,
                         default_connector_binding, http_mapping_issues)
from .input_schema import validate_input_schema_contract
from .http_assertions import validate_http_assertion_binding
from .skill_http import skill_http_binding, skill_http_retry
from .skill_input import skill_input_schema_contract
from .skill_version import skill_workflow_version
from .inference import infer_legacy_step, infer_step
from .decisions import decision_errors
from .domain.graph import TRANSITION_FIELDS, child_entries, decision_routes as _decision_targets, declared_routes
from .domain.pointers import from_tokens, tokens
from .domain.expr import expression_atoms, guard_errors, OPERATORS
from .agent_protocol import agent_node_errors, compile_agent_binding, skill_agent_config
from .workflow_shapes import dag_diagnostics, legacy_shape_diagnostics, validate_workflow_shapes

from .models import SkillIR, Workflow
ValidationError = Dict[str, Any]
SKILL_COMPILE_REVIEW_SCHEMA_VERSION = "skill2workflow-skill-compile-review-0.1.0"
_SKILL_COMPILE_REVIEW_NOTICE_CODES = (
    "checklist_not_found",
    "human_gate_not_inferred",
    "verification_not_inferred",
)


def compile_ir_to_workflow(ir: SkillIR, *, legacy_inference: bool = False) -> Workflow:
    """Compile Skill IR into the initial skill2workflow DSL."""
    return _compile_workflow(ir, legacy_inference=legacy_inference)


def compile_checked_ir(ir: SkillIR, *, invalid: str = "compiled workflow is invalid") -> Workflow:
    """Compile a candidate for an authoring boundary that requires a valid DSL."""
    return _compile_workflow(ir, invalid=invalid)


def _compile_workflow(ir, *, legacy_inference=False, invalid=None):
    workflow_version = skill_workflow_version(ir['workflow_version']) if 'workflow_version' in ir else '0.1.0'
    input_schema = skill_input_schema_contract(ir['input_schema']) if 'input_schema' in ir else None
    metadata = ir.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}

    name = str(metadata.get("name") or "skill-workflow")
    description = str(metadata.get("description") or ir.get("description") or "")
    steps = _step_records_from_ir(ir)
    if not steps:
        steps = [{"title": "Review skill guidance", "detail": ""}]

    workflow_id = f"workflow_{_slugify(name)}"
    nodes: List[Dict[str, Any]] = [
        {
            "id": "start",
            "type": "start",
            "title": "Start",
            "description": "Workflow entry point.",
        }
    ]

    classify_step = infer_legacy_step if legacy_inference else infer_step
    for index, step in enumerate(steps, start=1):
        title = str(step["title"])
        detail = str(step.get("detail") or "")
        node_id = f"node_{index:03d}_{_slugify(title)}"
        explicit_type = step.get("node_type")
        explicit_connector = step.get("connector")
        retry = {"max_attempts": 0}
        if "http_retry" in step:
            if not isinstance(explicit_connector, dict) or explicit_connector.get("kind") not in {"http", "http_assert"}:
                raise ValueError("Invalid Skill step annotation")
            retry = skill_http_retry(step["http_retry"])
        agent = skill_agent_config(step["agent"]) if step.get("agent") is not None else None
        if agent is not None:
            if explicit_type != "tool_call" or explicit_connector != {"id": agent["connector"], "kind": "agent"}:
                raise ValueError("Invalid Skill step annotation")
        elif explicit_connector is not None:
            if (explicit_type != "tool_call" or not isinstance(explicit_connector, dict)
                    or not isinstance(explicit_connector.get("id"), str)
                    or explicit_connector.get("id") not in {"http", "http_assert"}
                    or explicit_connector.get("kind") != explicit_connector.get("id")):
                raise ValueError("Invalid Skill step annotation")
            config = {k: v for k, v in explicit_connector.items() if k not in {"id", "kind"}}
            explicit_connector = skill_http_binding(explicit_connector["id"], config)
            # HTTP actions already admitted the complete binding. The narrower
            # assertion syntax admits query targets before checking DSL sources and origins.
            if explicit_connector["id"] == "http_assert":
                findings = _request_findings(explicit_connector["request"], index, node_id)
                if next(findings, None) is not None:
                    raise ValueError("Invalid Skill step annotation")
        elif explicit_type is not None and explicit_type not in {"human_gate", "step", "decision", "parallel", "for_each", "sub_workflow", "wait_signal", "timer"}:
            raise ValueError("Unsupported explicit Skill step type")
        inferred_type, term = classify_step(f"{title} {detail}")
        node_type = explicit_type or inferred_type
        source = {
            "file": ir.get("source_path", "SKILL.md"),
            "kind": "ordered_step",
            "index": index,
        }
        if step.get("line") is not None:
            source["line"] = step["line"]
        if step.get("section"):
            source["section"] = step["section"]
        if explicit_type is None:
            source.update(inferred_type=inferred_type, matched_term=term)
        node: Dict[str, Any] = {
            "id": node_id,
            "type": node_type,
            "title": title,
            "description": detail or title,
            "requires": [],
            "produces": [f"{node_id}_result"],
            "guard": None,
            "action": _action_for_node(node_type, _format_instruction(title, detail)),
            "retry": retry,
            "metadata": {"source": source},
        }
        connector = copy.deepcopy(explicit_connector) if explicit_connector is not None else default_connector_binding(node_type)
        if legacy_inference and explicit_type is None and node_type == "tool_call":
            connector = {"id": "http", "kind": "http"}
        if connector:
            node["connector"] = connector
        if agent is not None:
            node["action"] = {"kind": "agent_instruction", "instruction": agent["instruction"]}
            node["output_schema"] = copy.deepcopy(agent["output_schema"])
        nodes.append(node)

    # An advanced Skill replaces the ordered routes before emitting its edges.
    advanced = any("extension" in step or step.get("node_type") == "decision" or step.get("next") is not None
                   or step.get("agent") is not None for step in steps)
    for index, node in enumerate(nodes, start=1):
        node["on_success"] = nodes[index]["id"] if index < len(nodes) else "end"
        if node["type"] in {"step", "human_gate", "tool_call", "verification", "instruction"}:
            node["on_failure"] = "failure"
    nodes.extend([
        {"id": "failure", "type": "failure", "title": "Failure", "description": "Terminal failure node."},
        {"id": "end", "type": "end", "title": "End", "description": "Workflow completed."},
    ])

    workflow: Workflow = {
        "schema_version": "0.1.0",
        "workflow": {
            "id": workflow_id,
            "name": name,
            "description": description,
            "version": workflow_version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": nodes,
        "edges": [],
        "state_schema": {},
        "guards": [
            {"id": f"guard_{index:03d}", "description": gate}
            for index, gate in enumerate(ir.get("hard_gates") or [], start=1)
        ],
        "checkpoints": [],
        "policies": {
            "default_retry": {"max_attempts": 0},
            "default_timeout_ms": 300000,
        },
    }
    if input_schema is not None:
        workflow['input_schema'] = input_schema
    if advanced:
        _apply_step_routes(workflow, steps)
        invalid = "Invalid Skill step annotation"
    workflow["edges"] = _compile_edges(nodes, legacy=not advanced)
    if advanced and not any(edge["to"] == "failure" for edge in workflow["edges"]):
        # Only the implicit terminal is optional. Authored steps still need to be reachable.
        del nodes[-2]
    if invalid is not None and validate_workflow_structured(workflow):
        raise ValueError(invalid)
    return workflow


def summarize_skill_compile(ir: SkillIR, workflow: Workflow) -> Dict[str, Any]:
    """Return a compact, source-free review of one compiled Skill draft.

    This is authoring guidance only. It describes what the conservative compiler
    inferred; it does not validate business intent or alter runtime behavior.
    """

    ordered_step_details = ir.get("ordered_step_details") if isinstance(ir, dict) else None
    ordered_steps = ir.get("ordered_steps") if isinstance(ir, dict) else None
    if isinstance(ordered_step_details, list):
        ordered_step_count = len(ordered_step_details)
    elif isinstance(ordered_steps, list):
        ordered_step_count = len(ordered_steps)
    else:
        ordered_step_count = 0
    hard_gates = ir.get("hard_gates") if isinstance(ir, dict) else None
    hard_gate_count = len(hard_gates) if isinstance(hard_gates, list) else 0
    return compile_review(workflow, ordered_step_count, hard_gate_count)


def compile_review(workflow, ordered_step_count, hard_gate_count):
    """Derive the value-free review used by compilation and offline verification."""
    raw_nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    nodes = [NodeReview(node) for node in raw_nodes if isinstance(node, dict)] if isinstance(raw_nodes, list) else []
    human_gate_count = sum(node.kind == "human_gate" for node in nodes)
    verification_node_count = sum(node.kind == "verification" or node.http and node.connector_id == "http_assert" for node in nodes)
    executable_node_count = sum(node.kind in {"step", "human_gate", "tool_call", "verification", "instruction", "decision",
                                              "parallel", "for_each", "sub_workflow", "wait_signal", "timer"} for node in nodes)
    notices = []
    if ordered_step_count == 0:
        notices.append("checklist_not_found")
    if human_gate_count == 0:
        notices.append("human_gate_not_inferred")
    if verification_node_count == 0:
        notices.append("verification_not_inferred")
    notices.extend(inference_notices(workflow))
    return {
        "schema_version": SKILL_COMPILE_REVIEW_SCHEMA_VERSION,
        "ordered_step_count": ordered_step_count,
        "executable_node_count": executable_node_count,
        "human_gate_count": human_gate_count,
        "verification_node_count": verification_node_count,
        "hard_gate_count": hard_gate_count,
        "notices": notices,
    }


def validate_workflow(workflow: object) -> List[str]:
    """Return human-readable validation errors for a Workflow DSL document."""
    return [str(error["message"]) for error in validate_workflow_structured(workflow)]


def validate_workflow_notices(workflow: Workflow) -> List[ValidationError]:
    """Report descriptive/reserved declarations separately from validity."""
    notices = []
    def notice(path):
        notices.append({"code": "descriptive_field", "message": "Reserved/descriptive field is ignored at runtime", "path": path, "severity": "notice"})
    if not isinstance(workflow, dict):
        return notices
    for key in ("guards", "state_schema", "checkpoints"):
        if key == "guards" and workflow.get("schema_version") == "0.3.0":
            for index, guard in enumerate(workflow.get("guards") or []):
                if not isinstance(guard, dict) or "when" not in guard:
                    notice([key, index])
        elif workflow.get(key):
            notice([key])
    nodes = workflow.get("nodes")
    for index, node in enumerate(nodes if isinstance(nodes, list) else []):
        if isinstance(node, dict):
            for key in ("guard", "requires", "produces"):
                if (key == "requires" and workflow.get("schema_version") in ("0.2.0", "0.3.0")
                        and isinstance(node.get("connector"), dict) and node["connector"].get("kind") == "agent"):
                    continue
                if key == "guard" and workflow.get("schema_version") == "0.3.0":
                    continue
                if node.get(key):
                    notice(["nodes", index, key])
    edges = workflow.get("edges")
    for index, edge in enumerate(edges if isinstance(edges, list) else []):
        if workflow.get("schema_version") != "0.3.0" and isinstance(edge, dict) and edge.get("condition"):
            notice(["edges", index, "condition"])
    return notices


def validate_workflow_structured(workflow: object, *, legacy_diagnostics: bool = False) -> List[ValidationError]:
    """Validate first, then optionally translate field diagnostics for older clients."""
    errors = _validate_workflow_document(workflow, legacy_diagnostics)
    if legacy_diagnostics and errors and isinstance(workflow, dict):
        return legacy_shape_diagnostics(workflow, errors)
    return errors


def _validate_workflow_document(workflow: object, legacy_diagnostics: bool) -> List[ValidationError]:
    errors: List[ValidationError] = []
    if not isinstance(workflow, dict):
        return [
            _validation_error(
                "workflow_not_object",
                "workflow document must be a JSON object",
                [],
            )
        ]
    if not isinstance(workflow.get("schema_version"), str) or workflow.get("schema_version") not in {"0.1.0", "0.2.0", "0.3.0"}:
        errors.append(
            _validation_error(
                "unsupported_schema_version",
                "workflow.schema_version must be 0.1.0, 0.2.0 or 0.3.0",
                ["schema_version"],
            )
        )

    if "input_schema" in workflow:
        errors.extend(validate_input_schema_contract(workflow.get("input_schema"), ["input_schema"]))

    try:
        encode_finite_json(workflow, label="workflow document")
    except ValueError:
        # Preserve already-specific schema diagnostics without continuing into
        # graph checks or echoing arbitrary invalid values and extension keys.
        return errors or [_validation_error(
            "workflow_invalid", "workflow document must be finite UTF-8 JSON", [],
        )]

    workflow_meta = workflow.get("workflow")
    if not isinstance(workflow_meta, dict):
        errors.append(
            _validation_error(
                "workflow_metadata_invalid",
                "workflow.workflow must be an object",
                ["workflow"],
            )
        )

    shape_errors, typed_errors = validate_workflow_shapes(workflow, legacy_diagnostics=legacy_diagnostics)
    if shape_errors:
        return errors + shape_errors

    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        errors.append(_validation_error("nodes_not_list", "workflow.nodes must be a list", ["nodes"]))
        return errors
    edges = workflow.get("edges", [])
    if not isinstance(edges, list):
        errors.append(_validation_error("edges_not_list", "workflow.edges must be a list", ["edges"]))
        return errors

    invalid_fields = {tuple(issue["path"]) for issue in typed_errors}
    # A successful Request shape already established all mapping fields. Revisit a
    # rejected shape for the older DSL's field order and narrower diagnostics.
    invalid_requests = {p[1] for p in invalid_fields if p[:1] == ("nodes",) and p[2:4] == ("connector", "request")}
    node_ids = [node.get("id") for node in nodes if isinstance(node, dict)]
    if len(node_ids) != len(set(node_ids)):
        errors.append(_validation_error("duplicate_node_id", "node ids must be unique", ["nodes"]))

    node_map: Dict[Any, Dict[str, Any]] = {node.get("id"): node for node in nodes if isinstance(node, dict)}
    node_index_map = {node.get("id"): index for index, node in enumerate(nodes) if isinstance(node, dict)}
    edge_ids = [edge.get("id") for edge in edges if isinstance(edge, dict)]
    if len(edge_ids) != len(set(edge_ids)):
        errors.append(_validation_error("duplicate_edge_id", "edge ids must be unique", ["edges"]))

    entry = workflow.get("entry")
    if entry not in node_map:
        errors.append(
            _validation_error(
                "entry_missing",
                "workflow.entry must reference an existing node",
                ["entry"],
            )
        )

    end_nodes = [node for node in nodes if isinstance(node, dict) and node.get("type") == "end"]
    if not end_nodes:
        errors.append(_validation_error("end_node_missing", "workflow must contain at least one end node", ["nodes"]))

    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(_validation_error("node_not_object", "all nodes must be objects", ["nodes", index]))
            continue
        node_id = node.get("id")
        node_type = node.get("type")
        if "timeout_ms" in node:
            _policy_number(node, "timeout_ms", ("nodes", index), invalid_fields, errors, node_id)
        if node_type == "decision":
            errors.extend(decision_errors(node, index, node_map, workflow.get("schema_version")))
            continue
        if node_type in {"end", "failure"}:
            for key in TRANSITION_FIELDS:
                if node.get(key):
                    errors.append(
                        _validation_error(
                            "terminal_transition_declared",
                            f"{node_id} {node_type} must not define {key}",
                            ["nodes", index, key],
                        )
                    )
            continue
        if node_type not in {"end", "failure"} and not node.get("on_success"):
            errors.append(
                _validation_error(
                    "node_success_missing",
                    f"{node_id} must define on_success",
                    ["nodes", index, "on_success"],
                )
            )
        if node_type == "human_gate" and not node.get("on_failure"):
            errors.append(
                _validation_error(
                    "human_gate_failure_missing",
                    f"{node_id} human_gate must define on_failure",
                    ["nodes", index, "on_failure"],
                )
            )
        if node.get("on_fallback") and node_type != "tool_call":
            errors.append(
                _validation_error(
                    "fallback_transition_unsupported",
                    f"{node_id} on_fallback is supported only for tool_call nodes",
                    ["nodes", index, "on_fallback"],
                )
            )
        if node.get("retry") is not None:
            _retry_diagnostics(node["retry"], ("nodes", index, "retry"), invalid_fields, errors)
        errors.extend(_connector_findings(node, index, request_shape_checked=index not in invalid_requests))
        if isinstance(node.get("connector"), dict) and node["connector"].get("kind") == "agent":
            errors.extend(agent_node_errors(node, index, workflow.get("schema_version")))
        elif node_type == "tool_call" and workflow.get("schema_version") == "0.3.0" and "output_schema" in node:
            errors.extend(validate_input_schema_contract(node["output_schema"], ["nodes", index, "output_schema"]))
        for key in TRANSITION_FIELDS:
            target = node.get(key)
            if target is not None and target not in node_map:
                errors.append(
                    _validation_error(
                        "node_transition_target_missing",
                        f"{node_id}.{key} references missing node {target}",
                        ["nodes", index, key],
                    )
                )

    decisions = {key: dict(_decision_targets(node)) for key, node in node_map.items() if node.get("type") == "decision"}
    successors = {
        key: {node[field] for field in TRANSITION_FIELDS if node.get(field) is not None}.union(
            decisions.get(key, {}).values(), child_entries(node))
        for key, node in node_map.items()
    }
    matched = _validate_edges(edges, node_map, successors, decisions, errors)
    _validate_transition_edges(node_map, matched, decisions, node_index_map, errors)
    if workflow.get("schema_version") == "0.3.0" and not errors:
        errors.extend(guard_errors(workflow, node_map, decision_routes=decisions))
        errors.extend(dag_diagnostics(workflow, node_map, successors, matched, typed_errors))
    single_entry_dag = (workflow.get("schema_version") in ("0.2.0", "0.3.0")
                        and _validate_dag_dependencies(node_map, successors, entry, node_index_map, errors))

    if entry in node_map and not single_entry_dag:
        reachable = _reachable_nodes(successors, str(entry))
        unreachable = sorted(set(node_map) - reachable)
        if unreachable:
            errors.append(
                _validation_error(
                    "unreachable_nodes",
                    f"unreachable nodes: {', '.join(unreachable)}",
                    ["nodes"],
                )
            )

    policies = workflow.get("policies", {})
    if policies:
        if "default_retry" in policies:
            _retry_diagnostics(policies["default_retry"], ("policies", "default_retry"), invalid_fields, errors)
        for field in ("default_timeout_ms", "workflow_timeout_ms"):
            if field in policies:
                _policy_number(policies, field, ("policies",), invalid_fields, errors)

    if workflow.get("schema_version") == "0.3.0" and not errors:
        return typed_errors
    return errors


def _validate_edges(
    edges: List[Dict[str, Any]],
    node_map: Dict[object, Dict[str, Any]],
    successors, decisions,
    errors: List[ValidationError],
):
    matched: set[tuple[object, ...]] = set()
    for index, edge in enumerate(edges):
        if not isinstance(edge, dict):
            errors.append(_validation_error("edge_not_object", "all edges must be objects", ["edges", index]))
            continue

        edge_id = str(edge.get("id") or "<missing edge id>")
        source, target = edge.get("from"), edge.get("to")
        if source not in node_map:
            errors.append(_validation_error("edge_source_missing", f"{edge_id}.from references missing node {source}",
                                            ["edges", index, "from"]))
        if target not in node_map:
            errors.append(_validation_error("edge_target_missing", f"{edge_id}.to references missing node {target}",
                                            ["edges", index, "to"]))
        if source not in node_map:
            continue
        if node_map[source].get("type") in {"end", "failure"}:
            errors.append(_validation_error("terminal_edge_source", f"{edge_id} must not originate from terminal node {source}",
                                            ["edges", index, "from"]))
        if target not in node_map:
            continue

        # Ordinary transitions bind a pair. Each decision port needs its own
        # evidence even when several ports point to the same destination.
        matched.add((source, target))
        if source in decisions:
            label = edge.get("label")
            if isinstance(label, str) and decisions[source].get(label) == target:
                matched.add((source, target, label))
            else:
                errors.append(_validation_error(
                    "decision_edge_invalid", "decision edge label must identify its branch/default destination", ["edges", index],
                ))
        if target not in successors[source]:
            errors.append(_validation_error("edge_not_declared_by_transition",
                                            f"{edge_id} from {source} to {target} is not declared by node transitions",
                                            ["edges", index]))
    return matched


def _validate_transition_edges(node_map, matched, decisions, indexes, errors):
    required: tuple[object, ...]
    for source, node in node_map.items():
        if node.get("type") in {"end", "failure"}:
            continue
        ports = decisions.get(source, {})
        for field in chain(TRANSITION_FIELDS, ports):
            if field in ports:
                target = ports[field]
                required = (source, target, field)
            else:
                target = node.get(field)
                required = (source, target)
            if target is not None and target in node_map and required not in matched:
                errors.append(_validation_error("transition_edge_missing", f"{source}.{field} must have matching edge to {target}",
                                                ["nodes", indexes[source], field]))


_POLICY_NUMBERS = {
    "max_attempts": ("retry_max_attempts_invalid", "retry.max_attempts must be a non-negative integer"),
    "backoff_ms": ("retry_backoff_invalid", f"retry.backoff_ms must be an integer between 0 and {MAX_RETRY_BACKOFF_MS}"),
    "timeout_ms": ("node_timeout_invalid", f"timeout_ms must be an integer between 0 and {MAX_NODE_TIMEOUT_MS}"),
    "default_timeout_ms": ("policy_timeout_invalid", f"policies.default_timeout_ms must be an integer between 0 and {MAX_ACTIVE_TIMEOUT_MS}"),
    "workflow_timeout_ms": ("policy_workflow_timeout_invalid", f"policies.workflow_timeout_ms must be an integer between 0 and {MAX_WORKFLOW_TIMEOUT_MS}"),
}


def _policy_number(source, key, path, invalid_fields, errors, node_id=None):
    # The model owns numeric bounds. The Python API historically also rejects int subclasses.
    if type(source[key]) is int and (not invalid_fields or (*path, key) not in invalid_fields):
        return
    code, message = _POLICY_NUMBERS[key]
    if node_id is not None:
        message = f"{node_id} {message}"
    errors.append(_validation_error(code, message, [*path, key]))


def _retry_diagnostics(retry, path, invalid_fields, errors):
    if not isinstance(retry, dict):
        errors.append(_validation_error("retry_invalid", "retry policy must be an object", list(path)))
        return
    for key in ("max_attempts", "backoff_ms"):
        # Older versions inherit absent and null retry fields.
        if retry.get(key) is not None:
            _policy_number(retry, key, path, invalid_fields, errors)


def _connector_findings(node, index, *, request_shape_checked):
    """Translate connector findings into this node's ordered DSL diagnostics."""
    connector = node.get("connector")
    node_id, tool = node.get("id"), node.get("type") == "tool_call"
    if not tool and connector is None:
        return
    path = ["nodes", index, "connector"]
    if tool and not connector:
        yield _validation_error("connector_binding_missing", f"{node_id} tool_call must define connector.id", path)
        return
    if not isinstance(connector, dict):
        yield _validation_error("connector_binding_invalid", f"{node_id} connector must be an object", path)
        return
    kind = connector.get("id")
    if not kind:
        yield _validation_error("connector_binding_missing", f"{node_id} connector.id is required", [*path, "id"])
    if kind in ("http", "http_assert"):
        request = connector.get("request")
        if not isinstance(request, dict):
            yield _validation_error(
                "connector_request_missing", f"{node_id} {kind} connector requires connector.request. "
                f"{source_field_hint(node, index, 'connector', 'request')} "
                "Set request to an object with a url for the intended HTTP(S) endpoint.", [*path, "request"],
            )
        else:
            yield from _request_findings(request, index, node_id, shape_checked=request_shape_checked)
    if kind == "http_assert":
        message = validate_http_assertion_binding(connector)
        if message or not tool:
            yield _validation_error("http_assertion_invalid", message or "http assertion requires a tool_call node", path)


def _request_findings(request, index, node_id, *, shape_checked=False):
    path = ["nodes", index, "connector", "request"]
    label = f"{node_id} connector.request"
    if "allowed_origins" in request:
        yield from _origin_findings(request["allowed_origins"], [*path, "allowed_origins"], label + ".allowed_origins")
    if shape_checked:
        return
    mode = request.get("response_mode", "full")
    if mode not in ("full", "metadata"):
        yield _validation_error("response_mode_invalid", f"{label}.response_mode must be full or metadata", [*path, "response_mode"])
    mappings = request.get("input_mapping", [])
    path = [*path, "input_mapping"]
    label += ".input_mapping"
    if not isinstance(mappings, list):
        yield _validation_error("input_mapping_invalid", f"{label} must be a list", path)
        return
    for index, mapping in enumerate(mappings):
        for code, field, reason in http_mapping_issues(mapping):
            location = f"{label}[{index}]" + ("." + field if field else "")
            target = [*path, index, field] if field else [*path, index]
            yield _validation_error(code, f"{location} {reason}", target)


def _origin_findings(origins, path, label):
    if not isinstance(origins, list) or not origins:
        yield _validation_error("allowed_origins_invalid", f"{label} must be a non-empty list", path)
        return
    if len(origins) > MAX_HTTP_ALLOWED_ORIGINS:
        yield _validation_error("allowed_origins_too_many", f"{label} must contain at most {MAX_HTTP_ALLOWED_ORIGINS} entries", path)
    for position, origin in enumerate(origins[:MAX_HTTP_ALLOWED_ORIGINS]):
        if isinstance(origin, str):
            try:
                _normalize_http_origin(origin, label, require_origin=True)
                continue
            except ConnectorExecutionError:
                reason = "must be an http/https origin without userinfo, query, or fragment"
        else:
            reason = "must be an origin string"
        yield _validation_error("allowed_origin_entry_invalid", f"{label}[{position}] {reason}", [*path, position])


def _validation_error(code: str, message: str, path: List[object]) -> ValidationError:
    return {
        "code": code,
        "message": message,
        "path": path,
        "severity": "error",
    }


def _step_resolver(steps, step_ids):
    # A title is usable only when it identifies one step. Reserved destinations
    # and generated IDs retain precedence over titles with the same spelling.
    named = {}
    for step, step_id in zip(steps, step_ids, strict=True):
        title = step["title"]
        named[title] = None if title in named else step_id
    named.update(zip(step_ids, step_ids, strict=True))
    named.update(end="end", failure="failure")

    def resolve(reference):
        if type(reference) is int or (isinstance(reference, str) and reference.isascii() and reference.isdigit()):
            index = int(reference)
            if 1 <= index <= len(step_ids):
                return step_ids[index - 1]
        elif isinstance(reference, str) and (target := named.get(reference)):
            return target
        raise ValueError("Invalid Skill step reference")

    return resolve


def _validate_dag_dependencies(node_map, successors, entry, indexes, errors):
    """Check dependencies and report whether the DAG itself proves full reachability."""
    parents: dict[str, set[str]] = {key: set() for key in node_map}
    for source, destinations in successors.items():
        for target in destinations:
            if target in parents:
                parents[target].add(source)
    topology = TopologicalSorter(parents)
    try:
        topology.prepare()
    except CycleError:
        errors.append(_validation_error("workflow_cycle", "Workflow DSL 0.2.0 requires a DAG", ["nodes"]))
        return False
    roots = topology.get_ready()
    # Every node in a finite DAG is reachable from a root.
    single_entry = type(entry) is str and roots == (entry,)

    agents = {key: node["requires"] for key, node in node_map.items()
              if isinstance(node.get("connector"), dict) and node["connector"].get("kind") == "agent"
              and isinstance(node.get("requires"), list) and node["requires"]}
    if not agents or entry not in node_map:
        return single_entry
    dominates = _index_dag_dominators(topology, parents, roots)
    for node_id, requires in agents.items():
        for dependency_index, dependency in enumerate(requires):
            if not isinstance(dependency, str) or dependency not in node_map:
                code = "agent_dependency_missing"
            elif not dominates(dependency, node_id):
                code = "agent_dependency_not_dominating"
            else:
                continue
            errors.append(_validation_error(
                code, "agent requires an existing output dependency on every incoming path",
                ["nodes", indexes[node_id], "requires", dependency_index],
            ))
    return single_entry


def _index_dag_dominators(topology, parents, ready):
    """Index strict dominators with logarithmic ancestor lookups."""
    root = object()
    depths = {root: 0}
    ancestors: dict[object, list[object]] = {root: []}

    def ascend(node, distance):
        while distance:
            level = distance.bit_length() - 1
            node = ancestors[node][level]
            distance -= 1 << level
        return node

    def shared_ancestor(left, right):
        if depths[left] < depths[right]:
            left, right = right, left
        left = ascend(left, depths[left] - depths[right])
        if left == right:
            return left
        for level in range(depths[left].bit_length() - 1, -1, -1):
            if level < len(ancestors[left]) and ancestors[left][level] != ancestors[right][level]:
                left, right = ancestors[left][level], ancestors[right][level]
        return ancestors[left][0]

    while ready:
        for node in ready:
            incoming = iter(parents[node])
            parent = next(incoming, root)
            for predecessor in incoming:
                parent = shared_ancestor(parent, predecessor)
                if parent is root:
                    break
            depths[node] = depths[parent] + 1
            levels = ancestors[node] = [parent]
            for level in range(depths[node].bit_length() - 1):
                levels.append(ancestors[levels[-1]][level])
        topology.done(*ready)
        ready = topology.get_ready()

    def dominates(source, target):
        distance = depths[target] - depths[source]
        return distance > 0 and ascend(target, distance) == source

    return dominates


def _apply_step_routes(workflow, steps):
    resolve = _step_resolver(steps, [node["id"] for node in workflow["nodes"][1:-2]])
    gates = {node["id"] for node in workflow["nodes"] if node["type"] == "human_gate"}
    workflow["schema_version"] = "0.2.0"
    # Resolve all agent inputs first to retain the original admission error order.
    for node, step in zip(workflow["nodes"][1:-2], steps, strict=True):
        if step.get("agent") is not None and compile_agent_binding(node, step["agent"], resolve, gates):
            workflow["schema_version"] = "0.3.0"
    for index, step in enumerate(steps, start=1):
        node = workflow["nodes"][index]
        if "extension" in step:
            workflow["schema_version"] = "0.3.0"
            node.update(copy.deepcopy(step["extension"]))
            if node["type"] == "parallel":
                if not isinstance(node.get("branches"), list):
                    raise ValueError("Invalid Skill step annotation")
                node["branches"] = [resolve(ref) for ref in node["branches"]]
            if node["type"] == "for_each":
                node["body"] = resolve(node.get("body"))
        if node["type"] == "decision":
            config = step.get("decision")
            if not isinstance(config, dict) or set(config) != {"branches", "default"}:
                raise ValueError("Invalid Skill step annotation")
            node.pop("on_success", None)
            node.pop("action", None)
            node["branches"] = copy.deepcopy(config["branches"])
            node["default"] = resolve(config["default"])
            if not isinstance(node["branches"], list):
                raise ValueError("Invalid Skill step annotation")
            for branch in node["branches"]:
                if not isinstance(branch, dict) or set(branch) != {"when", "to"}:
                    raise ValueError("Invalid Skill step annotation")
                branch["to"] = resolve(branch["to"])
                condition = branch["when"]
                try:
                    atoms = list(expression_atoms(condition))
                except ValueError:
                    raise ValueError("Invalid Skill step annotation") from None
                if not set(condition).issubset(OPERATORS | {"path"}):
                    workflow["schema_version"] = "0.3.0"
                for atom in atoms:
                    if atom["path"].startswith("/nodes/"):
                        parts = tokens(atom["path"])
                        parts[1] = resolve(parts[1])
                        atom["path"] = from_tokens(parts)
        elif step.get("next") is not None:
            node["on_success"] = resolve(step["next"])


def _compile_edges(nodes, *, legacy):
    edges: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for index, node in enumerate(nodes, 1):
        source = node["id"]
        for label, target in declared_routes(node):
            legacy_next = legacy and label == "next"
            edge_id = f"edge_{index:03d}_{source}_to_{target}" if legacy_next else f"edge_{source}_{label}"
            edge = {"id": edge_id, "from": source, "to": target}
            if legacy:
                edge["condition"] = None if legacy_next else {"expr": "node.status == 'failed'"}
                edge["label"] = label
                (edges if legacy_next else failures).append(edge)
            else:
                edge["label"], edge["condition"] = label, None
                edges.append(edge)
    edges.extend(failures)
    return edges


def inference_notices(workflow: Workflow) -> List[str]:
    """List inferred source indexes, types and fixed terms without source text."""
    notices = []
    for node in workflow.get("nodes", []):
        source = node.get("metadata", {}).get("source", {})
        if "inferred_type" in source:
            notices.append(
                f"inferred_node:{source['index']}:{source['inferred_type']}:{source.get('matched_term') or ''}"
            )
    return notices


def _step_records_from_ir(ir: SkillIR) -> List[Dict[str, Any]]:
    details = ir.get("ordered_step_details")
    if not isinstance(details, list) or not details:
        details = [{"title": str(value)} for value in ir.get("ordered_steps") or []]
    records = []
    for item in details:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if title:
            records.append({**item, "title": title, "detail": str(item.get("detail") or "").strip()})
    return records


def _format_instruction(title: str, detail: str) -> str:
    if detail:
        return f"{title} — {detail}"
    return title


def _action_for_node(node_type: str, title: str) -> Dict[str, str]:
    if node_type == "human_gate":
        return {"kind": "human_approval", "prompt": title}
    if node_type == "tool_call":
        return {"kind": "tool_call", "instruction": title}
    if node_type == "verification":
        return {"kind": "verification", "instruction": title}
    return {"kind": "agent_instruction", "instruction": title}


def _reachable_nodes(successors, entry: str) -> Set[str]:
    seen: Set[str] = set()
    stack = [entry]
    while stack:
        node_id = stack.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        stack.extend(target for target in successors[node_id] if target in successors)
    return seen


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return slug or "node"
