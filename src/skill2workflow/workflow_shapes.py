"""Map the versioned Pydantic DSL model's error locations to public diagnostics."""

from pydantic import ValidationError

from .domain.dsl import Quorum, model_for
from .domain.expr import valid_data_pointer
from .domain.graph import branch_findings
from .input_schema import validate_input_schema_contract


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


_NODE_FIELDS = ("id", "type", "title", "description", "metadata", "action", "guard",
                "on_success", "on_failure", "on_fallback", "requires", "produces", "connector")
_LEGACY_ROOTS = ("entry", "missing_edges", "workflow", "state_schema", "policies", "guards", "checkpoints", "nodes", "edges")
_LEGACY_BINDING = ("id", "kind", "credentials", "request", "assertions")


def _ordered_shapes(findings, legacy):
    roots = _LEGACY_ROOTS if legacy else tuple(dict.fromkeys(row["path"][0] for row in findings))
    def position(row):
        path = row["path"]
        root = "missing_edges" if legacy and path == ["edges"] else path[0]
        if root != "nodes":
            return (roots.index(root),)
        binding = _LEGACY_BINDING.index(path[3]) if legacy and path[2] == "connector" else 0
        return roots.index(root), path[1], _NODE_FIELDS.index(path[2]), binding
    return sorted(findings, key=position)


def validate_workflow_shapes(workflow, *, legacy_diagnostics=False):
    try:
        model_for(workflow.get("schema_version")).model_validate(workflow)
    except ValidationError as error:
        immediate, deferred = {}, {}
        for issue in error.errors(include_url=False, include_input=False, include_context=False):
            path = _source_path(workflow, issue)
            code = _shape_code(workflow, path)
            target = immediate if code else deferred
            target[tuple(path)] = _finding(path, code or "workflow_field_invalid")
        legacy = legacy_diagnostics and workflow.get("schema_version") in ("0.1.0", "0.2.0")
        findings = _ordered_shapes(immediate.values(), legacy)
        status = immediate.get(("workflow", "status"))
        if status and workflow["workflow"].get("status") == "":
            # Historical consumers see separate required-string and lifecycle diagnostics.
            findings.insert(findings.index(status), status.copy())
        return findings, list(deferred.values())
    return [], []


_DAG_FIELD_CODES = {
    "signal": "invalid_signal", "delay_ms": "invalid_timer", "side_effect": "invalid_side_effect",
    "workflow_id": "workflow_reference_invalid", "compensation": "workflow_reference_invalid",
    "max_concurrency": "dag_concurrency_invalid", "items": "for_each_pointer_invalid", "max_items": "for_each_limit_invalid",
}


def dag_diagnostics(workflow, nodes, successors, edges, typed_errors):
    """Give typed field failures their established DSL codes, then check graph semantics."""
    invalid = {}
    for finding in typed_errors:
        path = finding["path"]
        if path[:1] == ["nodes"] and len(path) >= 3:
            invalid.setdefault(path[1], set()).add(path[2])

    errors = []
    def issue(index, field, code):
        errors.append({"code": code, "message": "invalid DAG " + field, "severity": "error", "path": ["nodes", index, field]})

    for index, node in enumerate(workflow["nodes"]):
        kind = node["type"]
        fields = invalid.get(index, set())

        if "form_schema" in node or "quorum" in node:
            if kind != "human_gate":
                issue(index, "type", "form_gate_required")
            if "form_schema" in node:
                errors.extend(validate_input_schema_contract(node["form_schema"], ["nodes", index, "form_schema"]))
            if "quorum" in node:
                rule = node["quorum"]
                if kind != "human_gate":
                    # Such extras are outside the discriminated model. Retain their own diagnostics.
                    try:
                        Quorum.model_validate(rule)
                    except ValidationError:
                        fields = fields | {"quorum"}
                if ("quorum" in fields or rule is None or len(set(rule["approvers"])) != len(rule["approvers"])
                        or rule["required"] > len(rule["approvers"])):
                    issue(index, "quorum", "gate_quorum_invalid")
        # The two members form one reference. The pointer also has RFC 6901,
        # UTF-8 byte and nesting constraints beyond its structural JSON shape.
        if kind == "sub_workflow" and "version" in fields:
            fields.add("workflow_id")
        if kind == "for_each":
            if valid_data_pointer(node.get("items")):
                fields.discard("items")
            else:
                fields.add("items")
        for field, code in _DAG_FIELD_CODES.items():
            if field in fields:
                issue(index, field, code)
        if kind in ("parallel", "for_each"):
            for field, code in branch_findings(node, nodes, successors, edges):
                issue(index, field, code)
    return errors


def legacy_shape_diagnostics(workflow, findings):
    """Translate published legacy messages using only the paths that failed."""
    translated, other = {}, []
    graph = isinstance(workflow.get("nodes"), list) and isinstance(workflow.get("edges"), list)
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
        elif not graph:
            other.append(issue)
            continue
        elif path == ["entry"] and (not isinstance(value, str) or not value):
            code, message = "entry_missing", "workflow.entry must reference an existing node"
        elif (path[:1] == ["edges"] and len(path) == 3 and field in ("id", "from", "to")
              and (not isinstance(value, str) or not value)):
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
            translated[tuple(path)] = _finding(path, code, message)
        else:
            other.append(issue)
    # Metadata precedes graph diagnostics even when a malformed entry was checked first.
    rank = {"workflow": 0, "entry": 1, "nodes": 2, "edges": 3}
    return sorted(translated.values(), key=lambda issue: rank[issue["path"][0]]) + other
