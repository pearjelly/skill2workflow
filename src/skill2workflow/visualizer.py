"""Convert between Workflow DSL documents and LiteGraph-compatible graph JSON."""

from __future__ import annotations

import copy
import re
from typing import Dict, Iterable, List, Optional, Tuple

from ._json_values import encode_finite_json


LiteGraph = Dict[str, object]
Workflow = Dict[str, object]
RunState = Dict[str, object]
LITEGRAPH_FORMAT_VERSION = "skill2workflow-litegraph-0.1.0"
_EDITOR_NUMBER = re.compile(r"(-?)([0-9]*)(?:\.([0-9]*))?(?:[eE]([+-]?[0-9]+))?")


def litegraph_workflow_header(workflow: Workflow) -> Dict[str, object]:
    """The reviewable workflow label carried alongside the graph's embedded DSL."""
    meta = workflow.get("workflow", {})
    if not isinstance(meta, dict):
        meta = {}
    return {
        "id": meta.get("id", "workflow"),
        "name": meta.get("name", "workflow"),
        "version": meta.get("version", "0.1.0"),
        "status": meta.get("status", "draft"),
        "description": meta.get("description", ""),
        "entry": workflow.get("entry", "start"),
    }


def workflow_to_litegraph(
    workflow: Workflow,
    run_state: Optional[RunState] = None,
    audit_events: Optional[List[Dict[str, object]]] = None,
) -> LiteGraph:
    """Return a LiteGraph graph representation for a Workflow DSL document.

    The Workflow DSL remains the execution source of truth. This function only
    creates a view model that LiteGraph can render and annotate.
    """
    nodes = _workflow_nodes(workflow)
    edges = _workflow_edges(workflow, nodes)
    node_id_map = {}
    source_nodes = {}
    for index, node in enumerate(nodes, start=1):
        node_id = node["id"]
        node_id_map[str(node_id)] = index
        # Duplicate IDs in unvalidated drafts use the first literal source for port selection.
        if isinstance(node_id, str):
            source_nodes.setdefault(node_id, node)
    overlay_by_node = {}
    if isinstance(run_state, dict):
        overlay_by_node = run_overlay_for_nodes((str(node["id"]) for node in nodes), run_state, audit_events)
    graph_nodes = [
        _litegraph_node(node, node_id_map[str(node["id"])], run_state, overlay_by_node.get(str(node["id"])))
        for node in nodes
    ]

    links = []
    incoming_counts = [0] * len(nodes)
    last_link_id = 0
    for edge in edges:
        source = str(edge["from"])
        target = str(edge["to"])
        if source not in node_id_map or target not in node_id_map:
            continue

        last_link_id += 1
        source_graph_id = node_id_map[source]
        target_graph_id = node_id_map[target]
        source_slot = _source_slot(edge, source_nodes.get(source, {}))
        target_slot = incoming_counts[target_graph_id - 1]
        incoming_counts[target_graph_id - 1] += 1
        links.append([last_link_id, source_graph_id, source_slot, target_graph_id, target_slot, "flow"])
        _attach_output_link(graph_nodes[source_graph_id - 1], source_slot, last_link_id)
        _attach_input_link(graph_nodes[target_graph_id - 1], target_slot, last_link_id)

    extra = {
        "source_schema_version": workflow.get("schema_version"),
        "truth_source": "workflow_dsl",
        "source_workflow": copy.deepcopy(workflow),
    }
    if isinstance(run_state, dict):
        extra["run_overlay"] = _run_overlay_summary(run_state, overlay_by_node)

    return {
        "version": LITEGRAPH_FORMAT_VERSION,
        "workflow": litegraph_workflow_header(workflow),
        "last_node_id": len(graph_nodes),
        "last_link_id": last_link_id,
        "nodes": graph_nodes,
        "links": links,
        "groups": [],
        "config": {},
        "extra": extra,
    }


def run_overlay_for_nodes(
    node_ids: Iterable[str],
    run_state: Optional[RunState],
    audit_events: Optional[List[Dict[str, object]]] = None,
) -> Dict[str, Dict[str, object]]:
    """Return compact read-only run evidence keyed by workflow node id."""

    normalized_node_ids = [str(node_id) for node_id in node_ids]
    events_by_node = _events_by_node(run_state.get("events", []) if isinstance(run_state, dict) else [])
    audit_by_node = _events_by_node(audit_events or [])
    overlays: Dict[str, Dict[str, object]] = {}
    for node_id in normalized_node_ids:
        node_events = events_by_node.get(node_id, [])
        node_audit_events = audit_by_node.get(node_id, [])
        result = _node_result(run_state, node_id)
        latest_event = node_events[-1] if node_events else {}
        overlay = {
            "node_id": node_id,
            "status": _run_status(node_id, run_state),
            "current": bool(isinstance(run_state, dict) and run_state.get("current_node") == node_id),
            "event_count": len(node_events),
            "latest_event_type": _overlay_string(latest_event.get("type", "")) if isinstance(latest_event, dict) else "",
            "result_status": str(result.get("status", "")) if result else "",
            "execution": _overlay_text(result, node_events, "execution"),
            "attempts": _overlay_int(result.get("attempts") if result else None, node_events, "attempt"),
            "max_attempts": _overlay_int(result.get("max_attempts") if result else None, node_events, "max_attempts"),
            "backoff_ms": _overlay_int(result.get("backoff_ms") if result else None, node_events, "backoff_ms"),
            "retry_count": sum(1 for event in node_events if event.get("type") == "node_retrying"),
            "recovered": any(event.get("type") == "node_recovered" for event in node_events),
            "connector_id": _overlay_text(result, node_events, "connector_id"),
            "connector_kind": _overlay_text(result, node_events, "connector_kind"),
            "connector_status": _overlay_text(result, node_events, "connector_status"),
            "error": _overlay_error(result, node_events),
            "audit_event_count": len(node_audit_events),
        }
        overlays[node_id] = overlay
    return overlays


def _events_by_node(events: object) -> Dict[str, List[Dict[str, object]]]:
    grouped: Dict[str, List[Dict[str, object]]] = {}
    if not isinstance(events, list):
        return grouped
    for event in events:
        if not isinstance(event, dict):
            continue
        node_id = str(event.get("node_id", ""))
        if not node_id:
            continue
        grouped.setdefault(node_id, []).append(event)
    return grouped


def _node_result(run_state: Optional[RunState], node_id: str) -> Dict[str, object]:
    if not isinstance(run_state, dict):
        return {}
    node_results = run_state.get("node_results", {})
    if not isinstance(node_results, dict):
        return {}
    result = node_results.get(node_id)
    return result if isinstance(result, dict) else {}


def _overlay_int(explicit: object, events: List[Dict[str, object]], key: str) -> int:
    if explicit not in (None, ""):
        try:
            return int(explicit)
        except (TypeError, ValueError):
            return 0
    for event in reversed(events):
        if event.get(key) not in (None, ""):
            try:
                return int(event.get(key))
            except (TypeError, ValueError):
                return 0
    return 0


def _overlay_text(result: Dict[str, object], events: List[Dict[str, object]], key: str) -> str:
    if key == "execution" and result.get(key) in {"descriptive", "enforced"}:
        return result[key]
    if key in {"connector_id", "connector_kind"}:
        connector = result.get("connector", {})
        if isinstance(connector, dict) and connector.get(key.replace("connector_", "")):
            return _overlay_string(connector.get(key.replace("connector_", "")))
    for event in reversed(events):
        if event.get(key) not in (None, ""):
            return _overlay_string(event.get(key))
    return ""


def _overlay_error(result: Dict[str, object], events: List[Dict[str, object]]) -> str:
    for key in ("last_error", "error"):
        if isinstance(result.get(key), str) and result.get(key):
            return result[key]
    for event in reversed(events):
        if isinstance(event.get("error"), str) and event.get("error"):
            return event["error"]
    return ""


def _overlay_string(value: object, limit: int = 256) -> str:
    if not isinstance(value, str):
        return ""
    return value[:limit]


def _run_overlay_summary(
    run_state: Optional[RunState],
    overlay_by_node: Dict[str, Dict[str, object]],
) -> Dict[str, object]:
    if not isinstance(run_state, dict):
        return {}
    return {
        "run_id": str(run_state.get("run_id", "")),
        "status": str(run_state.get("status", "")),
        "current_node": str(run_state.get("current_node", "")),
        "trigger": _compact_trigger(run_state),
        "node_count": len(overlay_by_node),
        "nodes": copy.deepcopy(overlay_by_node),
    }


def _compact_trigger(run_state: RunState) -> Dict[str, object]:
    context = run_state.get("context", {})
    if not isinstance(context, dict):
        return {}
    trigger = context.get("trigger", {})
    if not isinstance(trigger, dict):
        return {}
    input_keys = trigger.get("input_keys", [])
    if not isinstance(input_keys, list):
        input_keys = []
    return {
        "trigger_id": str(trigger.get("trigger_id", "")),
        "source": str(trigger.get("source", "")),
        "idempotency_key": str(trigger.get("idempotency_key", "")),
        "input_keys": [str(key) for key in input_keys],
    }


def apply_litegraph_edits_to_workflow(workflow: Workflow, graph: LiteGraph, *, preserve_http_draft=False) -> Workflow:
    """Apply safe LiteGraph parameter edits back to Workflow DSL.

    This write-back intentionally preserves workflow topology. Node ids, edges,
    transitions, source metadata, guards, policies, and connector identities
    stay in the Workflow DSL. The LiteGraph view may update only allowlisted
    authoring parameters.
    """
    workflow_nodes = _workflow_nodes(workflow)
    graph_nodes = _graph_nodes(graph)
    _assert_matching_node_ids(workflow_nodes, graph_nodes)
    _assert_matching_node_types(workflow_nodes, graph_nodes)
    _assert_matching_topology(workflow, graph)

    graph_by_workflow_id = {
        str(node["properties"]["workflow_node_id"]): node
        for node in graph_nodes
        if isinstance(node.get("properties"), dict)
    }
    updated = copy.deepcopy(workflow)
    for node in updated.get("nodes", []):
        if not isinstance(node, dict) or not node.get("id"):
            continue
        graph_node = graph_by_workflow_id[str(node["id"])]
        title = str(graph_node.get("title") or "")
        if not title.strip():
            raise ValueError(f"graph node {node['id']} title must not be empty")
        if title != node.get("title"):
            node["title"] = title.strip()
        properties = graph_node.get("properties", {})
        if isinstance(properties, dict):
            description = str(properties.get("description") or "")
            if description or "description" in node:
                node["description"] = description
            if "timeout_ms" in properties:
                _apply_node_timeout_edit(node, properties.get("timeout_ms"))
            _apply_action_edits(node, properties.get("action"))
            _apply_retry_edits(node, properties.get("retry"), declare=properties.get("declare_retry") is True)
            _apply_connector_edits(node, properties.get("connector"), preserve_http_draft)
    return updated


def _apply_action_edits(node: Dict[str, object], graph_action: object) -> None:
    action = node.get("action")
    if action is None or graph_action is None:
        return
    if not isinstance(action, dict) or not isinstance(graph_action, dict):
        raise ValueError(f"{node['id']} action must remain an object")
    if graph_action.get("kind", action.get("kind")) != action.get("kind"):
        raise ValueError(f"{node['id']} action kind cannot be changed")
    for key in ("prompt", "instruction"):
        if key in graph_action and (key in action or _action_kind_supports_key(action.get("kind"), key)):
            value = graph_action[key]
            if key in action and not isinstance(value, str) and type(value) is type(action[key]):
                if encode_finite_json(value, label=key) == encode_finite_json(action[key], label=key):
                    continue
            action[key] = str(value or "")


def _apply_node_timeout_edit(node: Dict[str, object], graph_timeout: object) -> None:
    """Apply only an explicitly represented node timeout from the graph."""

    if graph_timeout is None:
        node.pop("timeout_ms", None)
        return
    timeout_ms = _non_negative_int(graph_timeout, f"{node['id']} timeout_ms")
    if timeout_ms > 86_400_000:
        raise ValueError(f"{node['id']} timeout_ms must be at most 86400000")
    node["timeout_ms"] = timeout_ms


def _action_kind_supports_key(kind: object, key: str) -> bool:
    return (kind == "human_approval" and key == "prompt") or (
        kind in {"tool_call", "verification", "agent_instruction"} and key == "instruction"
    )


def _apply_retry_edits(node: Dict[str, object], graph_retry: object, *, declare: bool = False) -> None:
    retry = node.get("retry")
    creating = retry is None
    if graph_retry is None:
        return
    if creating:
        # Values in older visual graphs never introduced a source retry policy.
        if not declare or node.get("type") != "tool_call":
            return
        retry = {}
    if not isinstance(retry, dict) or not isinstance(graph_retry, dict):
        raise ValueError(f"{node['id']} retry must remain an object")
    for key in ("max_attempts", "backoff_ms"):
        if key not in graph_retry:
            continue
        if graph_retry[key] is None:
            # Keep an existing legacy null, but encode a new inheritance choice
            # as omission, as required by the published Workflow DSL schema.
            if retry.get(key) is not None:
                del retry[key]
            continue
        value = _non_negative_int(graph_retry[key], f"{node['id']} retry.{key}")
        if key == "backoff_ms" and value > 60000:
            raise ValueError(f"{node['id']} retry.backoff_ms must be at most 60000")
        retry[key] = value
    if creating and retry:
        node["retry"] = retry


def _apply_connector_edits(node: Dict[str, object], graph_connector: object, preserve_http_draft=False) -> None:
    connector = node.get("connector")
    if connector is None or graph_connector is None:
        return
    if not isinstance(connector, dict) or not isinstance(graph_connector, dict):
        raise ValueError(f"{node['id']} connector must remain an object")
    if graph_connector.get("id") != connector.get("id") or graph_connector.get("kind") != connector.get("kind"):
        raise ValueError(f"{node['id']} connector identity cannot be changed")
    if connector.get("id") != "http" or "request" not in graph_connector:
        return
    graph_request = graph_connector.get("request")
    if graph_request is None:
        return
    if not isinstance(graph_request, dict):
        raise ValueError(f"{node['id']} connector.request must remain an object")
    request = connector.setdefault("request", {})
    if not isinstance(request, dict):
        raise ValueError(f"{node['id']} connector.request must remain an object")
    for key in ("method", "url", "headers"):
        if key not in graph_request:
            continue
        value = graph_request[key]
        if not isinstance(value, dict if key == "headers" else str):
            # Ordinary Python equality equates True and 1, even inside lists.
            # An unchanged legacy value can pass through, but not a new one.
            if (preserve_http_draft and key in request and type(request[key]) is type(value)
                    and encode_finite_json(request[key], label="source HTTP field")
                    == encode_finite_json(value, label="graph HTTP field")):
                continue
            expected = "an object" if key == "headers" else "a string"
            raise ValueError(f"{node['id']} connector.request.{key} must be {expected} when changed")
        request[key] = copy.deepcopy(value)
    if "body" in graph_request:
        request["body"] = copy.deepcopy(graph_request["body"])
    if "timeout_ms" in graph_request:
        _apply_http_timeout_edit(request, graph_request["timeout_ms"], f"{node['id']} connector.request.timeout_ms")
    if "response_mode" in graph_request:
        response_mode = graph_request.get("response_mode")
        if not isinstance(response_mode, str) or response_mode not in {"full", "metadata"}:
            raise ValueError(
                f"{node['id']} connector.request.response_mode must be full or metadata"
            )
        request["response_mode"] = response_mode
    if "allowed_origins" in graph_request:
        allowed_origins = graph_request.get("allowed_origins")
        if not isinstance(allowed_origins, list):
            raise ValueError(f"{node['id']} connector.request.allowed_origins must be a list")
        request["allowed_origins"] = copy.deepcopy(allowed_origins)


def _apply_http_timeout_edit(request: dict, value: object, label: str) -> None:
    # DSL 0.1 accepts legacy scalar request timeouts. The graph also carries
    # them on layout-only edits; do not reinterpret the runtime's source value.
    previous = request.get("timeout_ms")
    if ("timeout_ms" in request and type(previous) is type(value)
            and type(value) in (type(None), bool, str, int, float)
            and (previous.hex() == value.hex() if type(value) is float else previous == value)):
        return
    request["timeout_ms"] = _non_negative_int(value, label)


def editor_integer_text(text: str) -> Optional[int]:
    """Exact integer text accepted by the browser inspector's exactIntegerInput."""
    if len(text) > 256:
        return None
    match = _EDITOR_NUMBER.fullmatch(text)
    if not match:
        return None
    sign, whole, fraction, exponent = match.groups()
    fraction = fraction or ""
    if not (whole or fraction):
        return None
    digits = (whole + fraction).lstrip("0")
    if not digits:
        return 0  # Includes negative zero, regardless of exponent.
    significant = digits.rstrip("0")
    scale = int(exponent or "0") - len(fraction) + len(digits) - len(significant)
    # Bound the result before expanding any exponent, without using a float.
    if sign or scale < 0 or len(significant) + scale > 16:
        return None
    number = int(significant + "0" * scale)
    return number if number <= 2**53 - 1 else None


def _non_negative_int(value: object, label: str) -> int:
    if type(value) not in (int, str, float) or (type(value) is float and not value.is_integer()):
        raise ValueError(f"{label} must be a non-negative integer")
    try:
        integer = int(value)
    except (TypeError, ValueError):
        # Keep established integer spellings and the DSL's native int range.
        # Portable decimal/exponent text is an additional *graph edit* syntax.
        integer = editor_integer_text(value) if isinstance(value, str) else None
        if integer is None:
            raise ValueError(f"{label} must be a non-negative integer") from None
    if integer < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return integer


def _workflow_nodes(workflow: Workflow) -> List[Dict[str, object]]:
    nodes = workflow.get("nodes", [])
    if not isinstance(nodes, list):
        return []
    return [node for node in nodes if isinstance(node, dict) and node.get("id")]


def _graph_nodes(graph: LiteGraph) -> List[Dict[str, object]]:
    nodes = graph.get("nodes", [])
    if not isinstance(nodes, list):
        raise ValueError("LiteGraph graph.nodes must be a list")
    return [node for node in nodes if isinstance(node, dict)]


def _workflow_edges(workflow: Workflow, nodes: List[Dict[str, object]]) -> List[Dict[str, object]]:
    edges = workflow.get("edges", [])
    if isinstance(edges, list) and edges:
        return [
            edge
            for edge in edges
            if isinstance(edge, dict) and edge.get("from") is not None and edge.get("to") is not None
        ]

    derived_edges = []
    for node in nodes:
        node_id = node.get("id")
        if node.get("type") == "decision":
            for index, branch in enumerate(node.get("branches", [])):
                derived_edges.append({"id": f"derived_{node_id}_branch_{index}", "from": node_id, "to": branch["to"], "label": f"branch_{index}"})
            derived_edges.append({"id": f"derived_{node_id}_default", "from": node_id, "to": node.get("default"), "label": "default"})
            continue
        for transition, label in (
            ("on_success", "success"),
            ("on_failure", "failure"),
            ("on_fallback", "fallback"),
        ):
            target = node.get(transition)
            if target:
                derived_edges.append(
                    {
                        "id": f"derived_{node_id}_{label}",
                        "from": node_id,
                        "to": target,
                        "label": label,
                    }
                )
    return derived_edges


def _assert_matching_node_ids(
    workflow_nodes: List[Dict[str, object]],
    graph_nodes: List[Dict[str, object]],
) -> None:
    workflow_ids = {str(node["id"]) for node in workflow_nodes}
    graph_ids = []
    for node in graph_nodes:
        properties = node.get("properties", {})
        if not isinstance(properties, dict) or not properties.get("workflow_node_id"):
            raise ValueError("LiteGraph node is missing properties.workflow_node_id")
        graph_ids.append(str(properties["workflow_node_id"]))

    if len(graph_ids) != len(set(graph_ids)) or workflow_ids != set(graph_ids):
        raise ValueError("graph node set does not match workflow DSL")


def _assert_matching_node_types(
    workflow_nodes: List[Dict[str, object]], graph_nodes: List[Dict[str, object]]
) -> None:
    source = {str(node["id"]): str(node.get("type") or "step") for node in workflow_nodes}
    for node in graph_nodes:
        properties = node["properties"]
        expected = source[str(properties["workflow_node_id"])]
        graph_type = node.get("type")
        property_type = properties.get("node_type")
        # Older graphs may omit these view fields. Explicit contradictions are
        # not safe to present as the source node's execution identity.
        if (graph_type is not None and graph_type != f"skill2workflow/{expected}") or (
            property_type is not None and property_type != expected
        ):
            raise ValueError("graph node type does not match workflow DSL")


def workflow_branch_connections(workflow: Workflow) -> Iterable[Tuple[str, str, str]]:
    """Yield one (source, target, branch) per DSL edge in its visual projection."""
    workflow_nodes = _workflow_nodes(workflow)
    node_by_id = {str(node["id"]): node for node in workflow_nodes}
    for edge in _workflow_edges(workflow, workflow_nodes):
        source = str(edge["from"])
        yield source, str(edge["to"]), _edge_label(edge, node_by_id.get(source, {}))


def _assert_matching_topology(workflow: Workflow, graph: LiteGraph) -> None:
    if set(workflow_branch_connections(workflow)) != _graph_edge_set(graph):
        raise ValueError("graph topology does not match workflow DSL")


def _graph_edge_set(graph: LiteGraph) -> set:
    graph_nodes = _graph_nodes(graph)
    graph_nodes_by_id = {node.get("id"): node for node in graph_nodes}
    graph_workflow_ids = {
        node.get("id"): str(node.get("properties", {}).get("workflow_node_id"))
        for node in graph_nodes
        if isinstance(node.get("properties"), dict)
    }

    edges = set()
    for link in _graph_links(graph):
        normalized = _normalize_graph_link(link)
        if normalized is None:
            continue
        source_graph_id, source_slot, target_graph_id = normalized
        source_node = graph_nodes_by_id.get(source_graph_id)
        if not isinstance(source_node, dict):
            continue
        source_outputs = source_node.get("outputs", [])
        output_name = "success"
        if isinstance(source_outputs, list) and 0 <= source_slot < len(source_outputs):
            output = source_outputs[source_slot]
            if isinstance(output, dict):
                output_name = str(output.get("name") or "success")
        if output_name not in {"failure", "fallback", "default"} and not re.fullmatch(r"branch_[0-9]+", output_name):
            output_name = "success"
        if source_graph_id in graph_workflow_ids and target_graph_id in graph_workflow_ids:
            edges.add((graph_workflow_ids[source_graph_id], graph_workflow_ids[target_graph_id], output_name))
    return edges


def _graph_links(graph: LiteGraph) -> List[object]:
    links = graph.get("links", [])
    if isinstance(links, list):
        return [link for link in links if isinstance(link, (list, dict))]
    if isinstance(links, dict):
        return [link for link in links.values() if isinstance(link, (list, dict))]
    return []


def _normalize_graph_link(link: object) -> Optional[Tuple[object, int, object]]:
    try:
        if isinstance(link, list) and len(link) >= 5:
            return link[1], int(link[2]), link[3]
        if isinstance(link, dict):
            return link.get("origin_id"), int(link.get("origin_slot", 0)), link.get("target_id")
    except (TypeError, ValueError):
        return None
    return None


def _litegraph_node(
    node: Dict[str, object],
    graph_id: int,
    run_state: Optional[RunState],
    run_overlay: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    node_id = str(node["id"])
    node_type = str(node.get("type") or "step")
    has_success = bool(node.get("on_success"))
    has_failure = bool(node.get("on_failure"))
    has_fallback = bool(node.get("on_fallback"))
    source = _source_metadata(node)

    properties = {
        "workflow_node_id": node_id,
        "node_type": node_type,
        "description": str(node.get("description") or ""),
        **({"timeout_ms": node["timeout_ms"]} if "timeout_ms" in node else {}),
        "run_status": _run_status(node_id, run_state),
        "source": source,
        "requires": copy.deepcopy(node.get("requires", [])),
        "produces": copy.deepcopy(node.get("produces", [])),
        "guard": copy.deepcopy(node.get("guard")),
        "action": copy.deepcopy(node.get("action")),
        "retry": copy.deepcopy(node.get("retry")),
        "connector": copy.deepcopy(node.get("connector")),
    }
    if node_type == "decision":
        properties.update(branches=copy.deepcopy(node.get("branches")), default=node.get("default"))
    if "output_schema" in node:
        properties["output_schema"] = copy.deepcopy(node["output_schema"])
    if run_overlay:
        properties["run_overlay"] = copy.deepcopy(run_overlay)

    return {
        "id": graph_id,
        "type": f"skill2workflow/{node_type}",
        "pos": _node_position(graph_id, node_type),
        "size": [260, 110],
        "flags": {},
        "order": graph_id,
        "mode": 0,
        "title": str(node.get("title") or node_id),
        "inputs": [] if node_type == "start" else [{"name": "in", "type": "flow", "link": None}],
        "outputs": ([{"name": name, "type": "flow", "links": []} for name in _decision_output_names(node)]
                    if node_type == "decision" else _outputs(has_success, has_failure, has_fallback)),
        "properties": properties,
    }


def _outputs(has_success: bool, has_failure: bool, has_fallback: bool) -> List[Dict[str, object]]:
    return [
        {"name": name, "type": "flow", "links": []}
        for name in _output_names(has_success, has_failure, has_fallback)
    ]


def _decision_output_names(node):
    return [f"branch_{index}" for index, _ in enumerate(node.get("branches", []))] + ["default"]


def _output_names(has_success: bool, has_failure: bool, has_fallback: bool) -> List[str]:
    names = []
    if has_success:
        names.append("success")
    if has_failure:
        names.append("failure")
    if has_fallback:
        names.append("fallback")
    return names


def _source_metadata(node: Dict[str, object]) -> Dict[str, object]:
    metadata = node.get("metadata", {})
    if not isinstance(metadata, dict):
        return {}
    source = metadata.get("source", {})
    if not isinstance(source, dict):
        return {}
    return source


def _node_position(graph_id: int, node_type: str) -> List[int]:
    if node_type == "failure":
        return [260 * max(graph_id - 2, 0) + 80, 260]
    if node_type == "end":
        return [260 * max(graph_id - 1, 0) + 80, 80]
    return [260 * (graph_id - 1) + 80, 80]


def _run_status(node_id: str, run_state: Optional[RunState]) -> str:
    if not run_state:
        return "not_started"

    node_results = run_state.get("node_results", {})
    if isinstance(node_results, dict):
        result = node_results.get(node_id)
        if isinstance(result, dict) and result.get("status"):
            return _overlay_string(result["status"])

    if run_state.get("current_node") == node_id:
        return _overlay_string(run_state.get("status")) or "active"

    return "not_started"


def _source_slot(edge: Dict[str, object], source_node: Dict[str, object]) -> int:
    label = str(edge.get("label") or "").lower()
    if source_node.get("type") == "decision":
        names = _decision_output_names(source_node)
        return names.index(label) if label in names else 0
    if label not in {"success", "failure", "fallback"}:
        if edge.get("to") == source_node.get("on_fallback"):
            label = "fallback"
        elif edge.get("to") == source_node.get("on_failure"):
            label = "failure"
        else:
            label = "success"
    output_names = _output_names(
        bool(source_node.get("on_success")),
        bool(source_node.get("on_failure")),
        bool(source_node.get("on_fallback")),
    )
    return output_names.index(label) if label in output_names else 0


def _edge_label(edge: Dict[str, object], source_node: Dict[str, object]) -> str:
    """Use the same branch slot for topology checks as for visualization."""
    if source_node.get("type") == "decision":
        names = _decision_output_names(source_node)
        return names[_source_slot(edge, source_node)] if names else "default"
    names = _output_names(
        bool(source_node.get("on_success")),
        bool(source_node.get("on_failure")),
        bool(source_node.get("on_fallback")),
    )
    return names[_source_slot(edge, source_node)] if names else "success"


def _attach_output_link(node: Dict[str, object], source_slot: int, link_id: int) -> None:
    outputs = node.get("outputs", [])
    if not isinstance(outputs, list) or source_slot >= len(outputs):
        return
    output = outputs[source_slot]
    if isinstance(output, dict):
        links = output.setdefault("links", [])
        if isinstance(links, list):
            links.append(link_id)


def _attach_input_link(node: Dict[str, object], target_slot: int, link_id: int) -> None:
    inputs = node.get("inputs", [])
    if not isinstance(inputs, list):
        return
    while target_slot >= len(inputs):
        inputs.append({"name": f"in_{target_slot + 1}", "type": "flow", "link": None})
    input_slot = inputs[target_slot]
    if isinstance(input_slot, dict):
        input_slot["link"] = link_id
