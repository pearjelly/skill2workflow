"""Map the versioned Pydantic DSL model's error locations to public diagnostics."""

from pydantic import ValidationError

from .domain.dsl import model_for


def _finding(path, code, message=None):
    if message is None:
        field = ".".join(map(str, path))
        message = f"workflow.{field} does not match the documented JSON shape"
    return {"code": code, "message": message, "path": list(path), "severity": "error"}


def _source_path(workflow, error):
    """Drop discriminated-union tags and internal type names from wire locations."""
    path = list(error["loc"])
    if path[:1] == ["nodes"] and workflow.get("schema_version") == "0.3.0" and len(path) >= 2:
        if error["type"] in ("union_tag_invalid", "union_tag_not_found"):
            return path[:2] + ["type"]
        if len(path) > 2:
            del path[2]
    if error["type"] == "extra_forbidden":
        path.pop()  # User-defined property names are outside the diagnostic vocabulary.
    if path[:1] == ["edges"] and len(path) > 3:
        return path[:3]
    if path[:1] == ["nodes"] and len(path) > 3:
        if path[2] in ("guard", "requires", "produces"):
            return path[:3]
        if path[2:4] == ["connector", "assertions"]:
            return path[:5]
    return path


def _shape_code(workflow, path):
    """Semantic checks own errors that require the node or its graph context."""
    root = path[0]
    if root == "entry":
        return "entry_missing" if "entry" in workflow else None
    if root == "edges":
        return "edges_not_list" if len(path) == 1 and "edges" not in workflow else (
            "workflow_field_invalid" if len(path) > 2 else None)
    if root in ("state_schema", "guards", "checkpoints") or root == "workflow" and len(path) > 1:
        return "workflow_field_invalid"
    if root == "policies" and (len(path) == 1 or path[1:] == ["default_retry"]):
        return "workflow_field_invalid"
    if root != "nodes" or len(path) < 3:
        return None
    key = path[2]
    if key in ("id", "type", "title"):
        return f"node_{key}_invalid"
    if key in ("description", "metadata", "action", "guard", "on_success", "on_failure",
               "on_fallback", "requires", "produces"):
        # Absent transitions have a distinct graph-level error.
        return "workflow_field_invalid" if key in workflow["nodes"][path[1]] else None
    if key != "connector" or len(path) < 4:
        return None
    binding = workflow["nodes"][path[1]]["connector"]
    field = path[3]
    if field == "id":
        return "connector_binding_invalid" if binding.get("id") else None
    if field == "kind":
        return "connector_binding_invalid"
    if field == "credentials":
        return "workflow_field_invalid"
    http = binding.get("id") in ("http", "http_assert")
    if field == "request" and (len(path) == 4 and not http or
                               len(path) == 5 and path[4] in ("url", "method", "headers", "timeout_ms")):
        return "workflow_field_invalid"
    if field == "assertions" and binding.get("id") != "http_assert":
        return "workflow_field_invalid"
    return None


def validate_workflow_shapes(workflow):
    try:
        model_for(workflow.get("schema_version")).model_validate(workflow)
    except ValidationError as error:
        immediate, deferred = {}, {}
        for issue in error.errors(include_url=False, include_input=False, include_context=False):
            path = _source_path(workflow, issue)
            code = _shape_code(workflow, path)
            target = immediate if code else deferred
            target[tuple(path)] = _finding(path, code or "workflow_field_invalid")
        findings = list(immediate.values())
        # The original wire profile checks transitions before the connector on each node.
        node_order = ("id", "type", "title", "description", "metadata", "action", "guard",
                      "on_success", "on_failure", "on_fallback", "requires", "produces", "connector")
        node_positions = [i for i, finding in enumerate(findings) if finding["path"][0] == "nodes"]
        nodes = sorted((findings[i] for i in node_positions),
                       key=lambda row: (row["path"][1], node_order.index(row["path"][2])))
        for i, node in zip(node_positions, nodes, strict=True):
            findings[i] = node
        status = immediate.get(("workflow", "status"))
        if status and workflow["workflow"].get("status") == "":
            # Historical consumers see separate required-string and lifecycle diagnostics.
            findings.insert(findings.index(status), status.copy())
        return findings, list(deferred.values())
    return [], []


def legacy_shape_diagnostics(workflow, findings):
    """Translate published legacy messages using only the paths that failed."""
    translated, other = [], []
    for issue in findings:
        path = issue["path"]
        field = path[-1] if path else None
        value = workflow
        for key in path:
            if isinstance(value, dict):
                value = value.get(key)
            elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
                value = value[key]
            else:
                value = None
                break
        code, message = None, None
        if path[:1] == ["workflow"] and len(path) == 2:
            code = "workflow_metadata_invalid"
            message = {"status": "workflow.status must be draft, published, or deprecated",
                       "description": "workflow.description must be a string"}.get(field, f"workflow.{field} must be a non-empty string")
        elif path == ["entry"]:
            code, message = "entry_missing", "workflow.entry must reference an existing node"
        elif path[:1] == ["edges"] and len(path) == 3 and field in ("id", "from", "to"):
            code = {"id": "edge_id_invalid", "from": "edge_source_invalid", "to": "edge_target_invalid"}[field]
            message = f"edge{'.' if field != 'id' else ' '}{field} must be a non-empty string"
        elif path[:1] == ["nodes"] and len(path) == 3:
            if field in ("id", "type") and (not isinstance(value, str) or not value):
                code, message = f"node_{field}_invalid", f"node {field} must be a non-empty string"
            if field in ("on_success", "on_failure", "on_fallback") and value is not None and not isinstance(value, str):
                code, message = "node_transition_target_invalid", f"{field} must be a string or null"
        elif path[:1] == ["nodes"] and path[2:] == ["connector", "id"] and value is not None and not isinstance(value, str):
            code, message = "connector_id_invalid", "connector.id must be a string"
        if code:
            translated.append(_finding(path, code, message))
        else:
            other.append(issue)
    return translated + other
