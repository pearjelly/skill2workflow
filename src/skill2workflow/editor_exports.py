"""Read-only verification of a Save DSL / Save Graph pair against its source."""

from collections import Counter
from decimal import Decimal
from math import isfinite

from ._json_values import encode_finite_json
from .compiler import validate_workflow
from .visualizer import (
    LITEGRAPH_FORMAT_VERSION, apply_litegraph_edits_to_workflow, editor_integer_text, litegraph_workflow_header,
    workflow_branch_connections,
)


_WIRING_ERROR = "graph wiring is inconsistent; check link IDs, endpoints and ports"
_BRANCH_ERROR = "graph branch connections differ from the saved DSL"
_ABSENT = object()

# Vocabulary for locations, not another DSL validator. Stop at opaque data
# (including headers, bodies, assertion values, schemas and extension keys).
_MAPPING = dict.fromkeys(("from", "to", "required"))
_REQUEST = {**dict.fromkeys(("url", "method", "headers", "body", "timeout_ms", "response_mode", "allowed_origins")),
            "input_mapping": [_MAPPING]}
_CONNECTOR = {"id": None, "kind": None, "request": _REQUEST,
              "assertions": [dict.fromkeys(("path", "equals"))],
              "credentials": [dict.fromkeys(("target", "name", "handle", "prefix"))]}
_ACTION = dict.fromkeys(("kind", "prompt", "instruction"))
_RETRY = dict.fromkeys(("max_attempts", "backoff_ms"))
_NODE = {**dict.fromkeys(("id", "type", "title", "description", "timeout_ms", "on_success",
                          "on_failure", "on_fallback", "metadata")), "connector": _CONNECTOR,
         "action": _ACTION, "retry": _RETRY}
_DSL = {"schema_version": None, "workflow": dict.fromkeys(("id", "name", "version", "status", "description")),
        "entry": None, "nodes": [_NODE], "edges": [dict.fromkeys(("id", "from", "to", "label"))],
        "input_schema": None, "policies": None}


def _encoded(document):
    # Preserve array order and JSON types (Python equality equates True and 1).
    return encode_finite_json(document, label="editor export")


def _difference_location(left, right, shape):
    """Find one supported location inside an already-proven difference."""
    path = []
    while True:
        if isinstance(shape, dict) and isinstance(left, dict) and isinstance(right, dict):
            children = ((key, left.get(key, _ABSENT), right.get(key, _ABSENT), child)
                        for key, child in shape.items())
        elif isinstance(shape, list) and isinstance(left, list) and isinstance(right, list):
            # A diagnostic must not turn a huge array into millions of encodes.
            children = ((i, left[i] if i < len(left) else _ABSENT, right[i] if i < len(right) else _ABSENT, shape[0])
                        for i in range(min(max(len(left), len(right)), 2048)))
        else:
            break
        for key, a, b, child in children:
            if a is not b and (a is _ABSENT or b is _ABSENT or _encoded(a) != _encoded(b)):
                path.append(key)
                left, right, shape = a, b, child
                break
        else:
            break
    return path, left is _ABSENT, right is _ABSENT


def _comparison_error(message, explain, left, right, shape, left_label, left_path, saved_path, advice):
    if not explain:
        return ValueError(message)
    path, left_absent, saved_absent = _difference_location(left, right, shape)
    suffix = ''.join('/' + str(part) for part in path)  # fixed field names and numeric positions only

    def location(base, absent):
        return ((base + suffix) or '(document root)') + (' (absent)' if absent else '')

    tip = advice(path) if callable(advice) else advice
    return ValueError(f"{message}\n{left_label}: {location(left_path, left_absent)}\n"
                      f"Saved DSL: {location(saved_path, saved_absent)}\n{tip}")


def _connector_tip(path, props, node):
    old = node.get("connector") or {}
    visual = props.get("connector") or {}
    if (isinstance(visual, dict) and node["type"] == "tool_call" and old.get("id") in ("http", "http_assert")
            and old.get("id") == visual.get("id") and old.get("kind") == visual.get("kind")):
        source_request = old.get("request")
        request = visual.get("request", _ABSENT)
        if old["id"] == "http" and isinstance(source_request, dict) and path[:1] == ["request"] and (
                request is _ABSENT or isinstance(request, dict) and len(path) > 1 and path[1] not in request):
            return "In the editor, select this HTTP action and choose Restore missing fields from DSL."
        if path[:2] == ["request", "input_mapping"] and isinstance(request, dict):
            action = ("Use DSL mappings in graph" if isinstance(source_request, dict) and "input_mapping" in source_request
                      else "Remove graph-only mappings")
            return f"In the editor, review this node's request and choose {action} after restoring any missing fields."
    return ("Review the intended connector in the source DSL. Keep the recovery graph; use Match graph connector to DSL "
            "if offered, then save a new matching pair.")


def _inspector_action(action):
    if not isinstance(action, dict):
        return action
    return {key: action[key] for key in ("kind", "prompt", "instruction") if key in action} or None


def verify_editor_exports(original: dict, graph: dict, saved: dict, *, explain_mismatch: bool = False) -> None:
    """Check execution data, not layout, provenance, or runtime readiness."""
    for label, document in (("original Workflow DSL", original), ("saved DSL", saved)):
        try:
            invalid = validate_workflow(document)
        except (TypeError, ValueError, RecursionError):
            invalid = True
        if invalid:
            raise ValueError(f"{label} is not valid; use validate for details")

    extra = graph.get("extra")
    if not isinstance(extra, dict) or not isinstance(extra.get("source_workflow"), dict):
        raise ValueError("graph has no embedded Workflow DSL; use a Save Graph export")
    expected = _encoded(saved)
    if _encoded(extra["source_workflow"]) != expected:
        raise _comparison_error("embedded Workflow DSL differs from the saved DSL", explain_mismatch,
                                extra["source_workflow"], saved, _DSL, "Graph", "/extra/source_workflow", "",
                                "Reopen the intended draft and save both files from that same revision.")
    if graph.get("version") != LITEGRAPH_FORMAT_VERSION:
        raise ValueError("graph format version is missing or unsupported; use a compatible Save Graph export")
    header = graph.get("workflow")
    if not isinstance(header, dict):
        raise ValueError("graph has no reviewable workflow header; reopen the correct graph and save it again")
    for field, value in litegraph_workflow_header(saved).items():
        if field not in header and field == "description" and value == "":
            continue
        if field not in header or header[field] != value:
            reason = ("is missing; reopen the correct graph and save it again" if field not in header
                      else "differs from the saved DSL; check the intended source")
            meta = saved if field == "entry" else saved.get("workflow", {})
            raise _comparison_error(f"graph workflow.{field} {reason}", explain_mismatch, header.get(field, _ABSENT),
                                    meta.get(field, _ABSENT), None, "Graph", "/workflow/" + field,
                                    "/entry" if field == "entry" else "/workflow/" + field,
                                    "Use the intended workflow's graph and DSL; do not relabel a different release.")

    try:
        replay = apply_litegraph_edits_to_workflow(original, graph)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        # Ordinary write-back diagnostics can contain node IDs or request data.
        message = "graph cannot be written back to the original Workflow DSL"
        if explain_mismatch:
            message += "\nCheck that the original is the DSL you opened; verify node identities, connectors and wiring before comparing fields."
        raise ValueError(message) from None
    if _encoded(replay) != expected:
        raise _comparison_error("graph write-back differs from the saved DSL", explain_mismatch, replay, saved,
                                _DSL, "Replayed DSL", "", "",
                                "Check the original DSL used for write-back and save both exports from the intended draft.")

    # Legacy write-back inherits absent bindings/fields and ignores edits to
    # read-only configuration. That's appropriate for applying a patch, but a
    # reviewer should not be shown a different request than the DSL contains.
    nodes = {node["id"]: (i, node) for i, node in enumerate(saved["nodes"])}
    for i, visual in enumerate(graph["nodes"]):
        props = visual.get("properties") if isinstance(visual, dict) else None
        key = props.get("workflow_node_id") if isinstance(props, dict) else None
        if not isinstance(key, str) or key not in nodes:
            raise ValueError("graph cannot be written back to the original Workflow DSL")
        j, node = nodes[key]
        if _encoded(props.get("connector")) != _encoded(node.get("connector")):
            raise _comparison_error("graph connector configuration differs from the saved DSL", explain_mismatch,
                                    props.get("connector", _ABSENT), node.get("connector", _ABSENT), _CONNECTOR,
                                    "Graph", f"/nodes/{i}/properties/connector", f"/nodes/{j}/connector",
                                    lambda path, props=props, node=node: _connector_tip(path, props, node))
        if _encoded(_inspector_action(props.get("action"))) != _encoded(_inspector_action(node.get("action"))):
            raise _comparison_error("graph action differs from the saved DSL", explain_mismatch,
                                    props.get("action", _ABSENT), node.get("action", _ABSENT), _ACTION,
                                    "Graph", f"/nodes/{i}/properties/action", f"/nodes/{j}/action",
                                    "Review the prompt or instruction in the intended draft and save both exports again.")
        # A represented value already went through the timeout parser in replay.
        # An omitted value inherits silently there, but looks blank on the canvas.
        if "timeout_ms" not in props and node.get("timeout_ms") is not None:
            raise _comparison_error("graph node timeout differs from the saved DSL", explain_mismatch,
                                    _ABSENT, node["timeout_ms"], None, "Graph", f"/nodes/{i}/properties/timeout_ms",
                                    f"/nodes/{j}/timeout_ms", "Reopen the graph with its embedded DSL and save both exports again.")
        # Replay has already applied every active retry edit. If the saved node
        # still inherits its whole policy, a concrete visual override is dormant.
        if node.get("retry") is None and isinstance(props.get("retry"), dict):
            for field in _RETRY:
                if props["retry"].get(field) is not None:
                    raise _comparison_error("graph shows an unused node retry override", explain_mismatch,
                                            props["retry"][field], node.get("retry", _ABSENT), None,
                                            "Graph", f"/nodes/{i}/properties/retry/{field}", f"/nodes/{j}/retry",
                                            "This node uses workflow defaults. Choose Save Graph, then Download graph without unused retries.")
        # Ordinary write-back still accepts historical Python integer strings.
        # Don't certify those spellings as an editable browser handoff.
        numeric = [("timeout_ms", props.get("timeout_ms"), node.get("timeout_ms"))]
        if isinstance(node.get("retry"), dict) and isinstance(props.get("retry"), dict):
            numeric.extend(("retry/" + key, props["retry"].get(key), node["retry"].get(key)) for key in _RETRY)
        for path, shown, actual in numeric:
            if isinstance(shown, str) and editor_integer_text(shown) is None:
                raise _comparison_error("graph numeric field is not a portable editor integer", explain_mismatch,
                                        shown, actual, None, "Graph", f"/nodes/{i}/properties/{path}", f"/nodes/{j}/{path}",
                                        "Use the saved DSL integer if the browser can preserve it exactly. Otherwise keep this graph in a CLI-only workflow.")
    where = [] if explain_mismatch else None
    try:
        verify_graph_wiring(graph, saved, where)
    except ValueError as error:
        if where is None or str(error) not in (_WIRING_ERROR, _BRANCH_ERROR):
            raise
        pointer = '/' + '/'.join(map(str, where))
        if str(error) == _BRANCH_ERROR:
            tip = "Compare the complete set of graph connections with the saved DSL's branches; no single link is proven wrong."
        else:
            tip = "Check the link table and both endpoint ports. Use Reconnect missing ports only if offered by the editor."
        raise ValueError(f"{error}\nGraph: {pointer}\n{tip}") from None


def _wire_id(value):
    # Canvas IDs are independent of the DSL's string node IDs. Do not let
    # False stand in for 0 or treat a string reference as a numeric one.
    if type(value) in (int, float) or (isinstance(value, str) and value):
        return value
    raise ValueError(_WIRING_ERROR)


def _canvas_key(value):
    """LiteGraph stores IDs as JavaScript object keys, including numeric IDs."""
    if isinstance(value, str) or (type(value) is int and abs(value) < 2**53):
        return str(value)
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(_WIRING_ERROR) from None
    if not isfinite(number):
        raise ValueError(_WIRING_ERROR)
    if number == 0:
        return "0"
    # Binary64's shortest decimal, with JavaScript's fixed/exponent cutoffs.
    digits, sep, exponent = repr(number).partition("e")
    if not sep:
        return digits.removesuffix(".0")
    power = int(exponent)
    if -6 <= power < 21:
        return format(Decimal(repr(number)), "f")
    return f"{digits}e{power:+d}"


def _list_or_empty(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(_WIRING_ERROR)
    return value


def verify_graph_wiring(graph, saved, where=None):
    """Join each link row to one output and one input, without relying on row order."""
    sources, targets, node_ids = {}, {}, {}
    expected = Counter(workflow_branch_connections(saved))
    accepted_ports = {(source, name) for source, _, name in expected}
    for i, node in enumerate(graph["nodes"]):
        if where is not None:
            where[:] = ("nodes", i, "id")
        node_id = _wire_id(node.get("id"))
        # LiteGraph indexes IDs as object keys: 1 and "1" cannot name two nodes.
        canvas_id = _canvas_key(node_id)
        if canvas_id in node_ids:
            raise ValueError(_WIRING_ERROR)
        node_ids[canvas_id] = node["properties"]["workflow_node_id"]
        if where is not None:
            where[:] = ("nodes", i, "outputs")
        for slot, port in enumerate(_list_or_empty(node.get("outputs"))):
            if where is not None:
                where[:] = ("nodes", i, "outputs", slot)
            if not isinstance(port, dict):
                raise ValueError(_WIRING_ERROR)
            for key in _list_or_empty(port.get("links")):
                key = _wire_id(key)
                branch = port.get("name")
                if key in sources or not isinstance(branch, str) or (node_ids[canvas_id], branch) not in accepted_ports:
                    raise ValueError(_WIRING_ERROR)
                sources[key] = (node_id, slot, branch)
        if where is not None:
            where[:] = ("nodes", i, "inputs")
        for slot, port in enumerate(_list_or_empty(node.get("inputs"))):
            if where is not None:
                where[:] = ("nodes", i, "inputs", slot)
            if not isinstance(port, dict):
                raise ValueError(_WIRING_ERROR)
            if port.get("link") is not None:
                key = _wire_id(port["link"])
                if key in targets:
                    raise ValueError(_WIRING_ERROR)
                targets[key] = (node_id, slot)

    if where is not None:
        where[:] = ("links",)
    rows = graph.get("links")
    if not isinstance(rows, list):
        raise ValueError(_WIRING_ERROR)
    branches, link_ids = Counter(), set()
    for i, row in enumerate(rows):
        if where is not None:
            where[:] = ("links", i)
        if isinstance(row, dict):
            row = [row.get(key) for key in ("id", "origin_id", "origin_slot", "target_id", "target_slot")]
        if not isinstance(row, list) or len(row) < 5:
            raise ValueError(_WIRING_ERROR)
        key, origin, out_slot, target, in_slot = row[:5]
        key, origin, target = _wire_id(key), _wire_id(origin), _wire_id(target)
        canvas_id = _canvas_key(key)
        if canvas_id in link_ids or type(out_slot) not in (int, float) or type(in_slot) not in (int, float):
            raise ValueError(_WIRING_ERROR)
        link_ids.add(canvas_id)
        output = sources.pop(key, None)
        if not output or output[:2] != (origin, out_slot) or targets.pop(key, None) != (target, in_slot):
            raise ValueError(_WIRING_ERROR)
        branches[node_ids[_canvas_key(origin)], node_ids[_canvas_key(target)], output[2]] += 1
    if sources or targets:
        if where is not None:
            owner, slot = next(iter((sources or targets).values()))[:2]
            i = next(i for i, node in enumerate(graph["nodes"]) if node["id"] == owner)
            where[:] = ("nodes", i, "outputs", slot, "links") if sources else ("nodes", i, "inputs", slot, "link")
        raise ValueError(_WIRING_ERROR)
    if branches != expected:
        if where is not None:
            where[:] = ("links",)
        raise ValueError(_BRANCH_ERROR)
