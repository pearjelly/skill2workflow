"""Convert between Workflow DSL documents and LiteGraph-compatible graph JSON."""

from __future__ import annotations

import copy
import re
from typing import Dict, Iterable, List, Optional, Tuple

from .domain.graph import declared_routes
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
    node_id_map = {str(node["id"]): index for index, node in enumerate(nodes, start=1)}
    overlay_by_node = {}
    if isinstance(run_state, dict):
        overlay_by_node = run_overlay_for_nodes((str(node["id"]) for node in nodes), run_state, audit_events)
    node_ports = [_output_ports(node) for node in nodes]
    graph_nodes = [
        _litegraph_node(node, node_id_map[str(node["id"])], ports, overlay_by_node.get(str(node["id"])))
        for node, ports in zip(nodes, node_ports, strict=True)
    ]

    links = []
    incoming_counts = [0] * len(nodes)
    for source, target, source_slot, _branch in _projected_connections(workflow, nodes, node_ports):
        if source not in node_id_map or target not in node_id_map:
            continue
        link_id = len(links) + 1
        source_id, target_id = node_id_map[source], node_id_map[target]
        target_slot = incoming_counts[target_id - 1]
        incoming_counts[target_id - 1] += 1
        links.append([link_id, source_id, source_slot, target_id, target_slot, "flow"])
        outputs = graph_nodes[source_id - 1]["outputs"]
        if source_slot < len(outputs):
            outputs[source_slot]["links"].append(link_id)
        inputs = graph_nodes[target_id - 1]["inputs"]
        if target_slot == len(inputs):
            inputs.append({"name": f"in_{target_slot + 1}", "type": "flow", "link": None})
        inputs[target_slot]["link"] = link_id

    extra = {
        "source_schema_version": workflow.get("schema_version"),
        "truth_source": "workflow_dsl",
        "source_workflow": copy.deepcopy(workflow),
    }
    if isinstance(run_state, dict):
        # The exported nodes hold their own copies. The summary owns this fresh projection.
        extra["run_overlay"] = {
            "run_id": str(run_state.get("run_id", "")),
            "status": str(run_state.get("status", "")),
            "current_node": str(run_state.get("current_node", "")),
            "trigger": _compact_trigger(run_state),
            "node_count": len(overlay_by_node),
            "nodes": overlay_by_node,
        }

    return {
        "version": LITEGRAPH_FORMAT_VERSION,
        "workflow": litegraph_workflow_header(workflow),
        "last_node_id": len(graph_nodes),
        "last_link_id": len(links),
        "nodes": graph_nodes,
        "links": links,
        "groups": [],
        "config": {},
        "extra": extra,
    }


_LIFECYCLE_EVENT_KEYS = frozenset({"type", "node_id", "execution", "timestamp"})
_BASIC_RESULT_KEYS = frozenset({"status", "title", "execution", "timestamp"})
OVERLAY_DEFAULTS = {
    "status": "not_started", "current": False, "event_count": 0, "latest_event_type": "",
    "result_status": "", "execution": "", "retry_count": 0, "recovered": False, "audit_event_count": 0,
    "attempts": 0, "max_attempts": 0, "backoff_ms": 0, "connector_id": "",
    "connector_kind": "", "connector_status": "", "error": "",
}


def run_overlay_for_nodes(
    node_ids: Iterable[str],
    run_state: Optional[RunState],
    audit_events: Optional[List[Dict[str, object]]] = None,
    *, compact: bool = False,
) -> Dict[str, Dict[str, object]]:
    """Return compact read-only run evidence keyed by workflow node id."""

    run_state = run_state if isinstance(run_state, dict) else {}
    results = run_state.get("node_results", {})
    results = results if isinstance(results, dict) else {}
    current = run_state.get("current_node")
    events = run_state.get("events", [])
    if compact and not events and not results and not audit_events:
        overlays = {str(node_id): {} for node_id in node_ids}
        if isinstance(current, str) and current in overlays:
            overlays[current] = {"current": True, "status": _node_status({}, True, run_state)}
            if overlays[current]["status"] == "not_started":
                del overlays[current]["status"]
        return overlays
    events_by_node = _events_by_node(events)
    audit_by_node = _events_by_node(audit_events or [])
    overlays: Dict[str, Dict[str, object]] = {}
    for node_id in map(str, node_ids):
        node_events = events_by_node.get(node_id, [])
        node_audit_events = audit_by_node.get(node_id, [])
        result = results.get(node_id)
        result = result if isinstance(result, dict) else {}
        overlay = {}
        if current == node_id:
            overlay["current"] = True
        status = _node_status(result, current == node_id, run_state)
        if status != "not_started":
            overlay["status"] = status
        if result and (result_status := str(result.get("status", ""))):
            overlay["result_status"] = result_status
        if execution := _overlay_text(result, node_events, "execution"):
            overlay["execution"] = execution
        if node_audit_events:
            overlay["audit_event_count"] = len(node_audit_events)
        basic = result.keys() <= _BASIC_RESULT_KEYS
        if node_events:
            overlay["event_count"] = len(node_events)
            if latest := _overlay_string(node_events[-1].get("type")):
                overlay["latest_event_type"] = latest
            for event in node_events:
                kind = event.get("type")
                if kind == "node_retrying":
                    overlay["retry_count"] = overlay.get("retry_count", 0) + 1
                elif kind == "node_recovered":
                    overlay["recovered"] = True
                if basic and not event.keys() <= _LIFECYCLE_EVENT_KEYS:
                    basic = False
        if not basic:
            evidence = {
                "attempts": _overlay_int(result.get("attempts"), node_events, "attempt"),
                "max_attempts": _overlay_int(result.get("max_attempts"), node_events, "max_attempts"),
                "backoff_ms": _overlay_int(result.get("backoff_ms"), node_events, "backoff_ms"),
                "connector_id": _overlay_text(result, node_events, "connector_id"),
                "connector_kind": _overlay_text(result, node_events, "connector_kind"),
                "connector_status": _overlay_text(result, node_events, "connector_status"),
                "error": _overlay_error(result, node_events),
            }
            overlay.update((key, value) for key, value in evidence.items() if value)
        overlays[node_id] = overlay if compact else {"node_id": node_id, **OVERLAY_DEFAULTS, **overlay}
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
    return _replay_graph_edits(workflow, graph, _assert_matching_topology, preserve_http_draft)


def _replay_graph_edits(workflow, graph, check_wiring, preserve_http_draft):
    graph_by_workflow_id = _index_graph_nodes(_workflow_nodes(workflow), _graph_nodes(graph))
    check_wiring(graph, workflow)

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
        properties = graph_node["properties"]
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


def _index_graph_nodes(workflow_nodes, graph_nodes):
    source_types = {str(node["id"]): str(node.get("type") or "step") for node in workflow_nodes}
    indexed = {}
    for node in graph_nodes:
        properties = node.get("properties")
        if not isinstance(properties, dict) or not properties.get("workflow_node_id"):
            raise ValueError("LiteGraph node is missing properties.workflow_node_id")
        indexed[str(properties["workflow_node_id"])] = node

    if len(indexed) != len(graph_nodes) or indexed.keys() != source_types.keys():
        raise ValueError("graph node set does not match workflow DSL")
    for node_id, node in indexed.items():
        properties = node["properties"]
        expected = source_types[node_id]
        graph_type = node.get("type")
        property_type = properties.get("node_type")
        # Older graphs may omit these view fields. Explicit contradictions are
        # not safe to present as the source node's execution identity.
        if (graph_type is not None and graph_type != f"skill2workflow/{expected}") or (
            property_type is not None and property_type != expected
        ):
            raise ValueError("graph node type does not match workflow DSL")
    return indexed


def _projected_connections(workflow, nodes, node_ports=None):
    if node_ports is None:
        node_ports = [_output_ports(node) for node in nodes]
    ports_by_node, fanout_slots = {}, {}
    for node, ports in zip(nodes, node_ports, strict=True):
        # Old unvalidated graphs use the first literal source ID for port selection.
        if isinstance(node["id"], str) and node["id"] not in ports_by_node:
            ports_by_node[node["id"]] = ports
            if len(ports) > 3:
                labels = {name: index for index, (name, _) in enumerate(ports)}
                targets = ({target: index for index, (_, target) in enumerate(ports)}
                           if all(type(target) is str for _, target in ports) else None)
                fanout_slots[node["id"]] = labels, targets
    edges = workflow.get("edges")
    if not isinstance(edges, list) or not edges:
        edges = ({"from": node["id"], "to": target, "label": name}
                 for node, ports in zip(nodes, node_ports, strict=True) for name, target in ports if target)
    v3 = workflow.get("schema_version") == "0.3.0"
    for edge in edges:
        if not isinstance(edge, dict) or edge.get("from") is None or edge.get("to") is None:
            continue
        source, target = str(edge["from"]), str(edge["to"])
        ports = ports_by_node.get(source, ())
        label = str(edge.get("label") or "").lower()
        if label == "next" and v3:
            label = "success"
        slots = fanout_slots.get(source)
        slot = slots[0].get(label) if slots else next((i for i, (name, _) in enumerate(ports) if name == label), None)
        if slot is None:
            # Historical links are resolved by target, preferring the last matching port.
            if slots and slots[1] is not None and type(edge["to"]) is str:
                slot = slots[1].get(edge["to"], 0)
            else:
                slot = next((i for i in reversed(range(len(ports))) if ports[i][1] == edge["to"]), 0)
        yield source, target, slot, ports[slot][0] if ports else "success"


def workflow_branch_connections(workflow: Workflow) -> Iterable[Tuple[str, str, str]]:
    """Yield one (source, target, branch) per DSL edge in its visual projection."""
    for source, target, _slot, branch in _projected_connections(workflow, _workflow_nodes(workflow)):
        yield source, target, branch


def _assert_matching_topology(graph: LiteGraph, workflow: Workflow) -> None:
    if set(workflow_branch_connections(workflow)) != _graph_edge_set(graph):
        raise ValueError("graph topology does not match workflow DSL")


def _graph_edge_set(graph: LiteGraph) -> set:
    graph_nodes_by_id = {node.get("id"): node for node in _graph_nodes(graph)}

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
        if output_name not in {"failure", "fallback", "default", "body"} and not re.fullmatch(r"(?:branch|parallel)_[0-9]+", output_name):
            output_name = "success"
        target = graph_nodes_by_id.get(target_graph_id)
        if target is not None:
            edges.add((str(source_node["properties"]["workflow_node_id"]),
                       str(target["properties"]["workflow_node_id"]), output_name))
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
    ports: List[Tuple[str, str]],
    run_overlay: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    node_id = str(node["id"])
    node_type = str(node.get("type") or "step")
    source = _source_metadata(node)

    properties = {
        "workflow_node_id": node_id,
        "node_type": node_type,
        "description": str(node.get("description") or ""),
        **({"timeout_ms": node["timeout_ms"]} if "timeout_ms" in node else {}),
        "run_status": run_overlay["status"] if run_overlay else "not_started",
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
        "outputs": [{"name": name, "type": "flow", "links": []} for name, _ in ports],
        "properties": properties,
    }


def _output_ports(node):
    return [("success" if label == "next" else label, target) for label, target in declared_routes(node)]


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


def _node_status(result, current, run_state):
    if result.get("status"):
        return _overlay_string(result["status"])
    if current:
        return _overlay_string(run_state.get("status")) or "active"
    return "not_started"
