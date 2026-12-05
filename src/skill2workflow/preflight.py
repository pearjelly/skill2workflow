"""Side-effect-free trigger preflight for Workflow DSL documents.

Preflight answers the operator question “can this input start this workflow?”
without executing a node, resolving a credential, persisting state, or
including trigger values in the result.  The result is deliberately smaller
and stricter than the execution runtime: it is an admission hint, never a
second execution authority.
"""

from __future__ import annotations

import json
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ._array_index import bounded_array_index
from ._http_target_review import local_url_correction, review_http_target
from ._skill_source import recorded_skill_line, source_field_hint
from ._operator_text import operator_text as _operator_text
from .artifact_io import publication_candidate_checksum
from .compiler import validate_workflow_structured
from .connectors import (
    ConnectorExecutionError, _HttpRequestBodyTooLarge,
    _encode_http_request_body, _http_wire_header_error, _json_pointer_tokens, _mapped_http_request,
    _normalize_http_credentials, _plain_unaliased_json_tree, _string_map,
    _validate_http_destination, _validate_http_request_metadata,
)
from .input_schema import InputSchemaValidationError, validate_trigger_input
from .triggers import MAX_TRIGGER_INPUT_BYTES, normalize_trigger_input


WORKFLOW_PREFLIGHT_SCHEMA_VERSION = "skill2workflow-workflow-preflight-0.1.0"
WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION = "skill2workflow-workflow-preflight-0.2.0"
WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION = "skill2workflow-workflow-preflight-0.3.0"
WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION = (
    "skill2workflow-workflow-release-preflight-0.1.0"
)
WORKFLOW_RELEASE_REQUEST_PREFLIGHT_SCHEMA_VERSION = (
    "skill2workflow-workflow-release-preflight-0.2.0"
)
WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION = (
    "skill2workflow-workflow-release-target-review-0.1.0"
)
MAX_WORKFLOW_PREFLIGHT_BYTES = 64 * 1024
MAX_WORKFLOW_PREFLIGHT_NODES = 1000
MAX_WORKFLOW_PREFLIGHT_MAPPINGS = 2000
MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS = 128
MAX_WORKFLOW_PREFLIGHT_ISSUES = 64
MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES = 16 * 1024 * 1024
MappingHints = Dict[Tuple[str, str, Tuple[object, ...]], str]
HTTP_REQUEST_PREFLIGHT_ISSUES = {
    "missing_request": ("http_request_missing", ("connector", "request")),
    "missing_url": ("http_url_missing", ("connector", "request", "url")),
    "invalid_url": ("http_url_invalid", ("connector", "request", "url")),
    "invalid_metadata": ("http_request_metadata_invalid", ("connector", "request")),
    "body_too_large": ("http_request_body_too_large", ("connector", "request", "body")),
    "workflow_origin_blocked": ("http_workflow_origin_blocked", ("connector", "request", "allowed_origins")),
    "service_origin_blocked": ("http_service_origin_blocked", ("connector", "request", "url")),
}
HTTP_ISSUE_GUIDANCE = {
    "http_request_missing": "Configure an explicit HTTP request for this node.",
    "http_url_missing": "Set an explicit HTTP(S) URL with a host.",
    "http_url_invalid": "Review the HTTP(S) URL, host and request target; do not include credentials in the URL.",
    "http_request_metadata_invalid": "Review the declared HTTP method and header names and values.",
    "http_request_body_too_large": "Reduce the serialized HTTP request body to at most 1 MiB.",
    "http_workflow_origin_blocked": "Review the URL against the workflow HTTP origin policy.",
    "http_service_origin_blocked": "Review the URL against the service HTTP origin policy.",
    "http_query_value_invalid": "Use a string, number, or boolean for the HTTP query mapping.",
    "http_body_parent_invalid": "Make each HTTP body mapping parent an object.",
    "http_url_too_large": "Reduce the final mapped HTTP URL to at most 16,384 bytes.",
    "http_body_too_large": "Reduce the final mapped HTTP body to at most 1 MiB.",
    "http_mapping_invalid": "Review the HTTP request and its input mappings.",
    "required_mapping_input_missing": "The saved input is missing a required mapping source.",
}


class HttpMappingPreflightBudgetError(ValueError):
    """An opt-in HTTP mapping assessment exceeds its fixed work budget."""


def normalize_preflight_input(value: object) -> Dict[str, object]:
    """Use trigger admission's canonical copy/bound, with finite JSON only."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
        return normalize_trigger_input(value)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError(
            "preflight input must be a finite JSON object of at most "
            f"{MAX_TRIGGER_INPUT_BYTES} UTF-8 bytes"
        ) from None


def build_workflow_preflight(
    workflow: Dict[str, object],
    input_value: Optional[Dict[str, object]] = None,
    *,
    input_present: bool = False,
    http_mapping_checks: bool = False,
    http_request_checks: bool = False,
    service_http_allowed_origins: Optional[Tuple[str, ...]] = None,
    mapping_hints: Optional[MappingHints] = None,
    mapping_indices: Optional[List[Optional[int]]] = None,
) -> Dict[str, object]:
    """Build a deterministic, value-free trigger admission report.

    ``input_present=False`` uses an empty object for validation while making
    the distinction visible in the report.  This lets operators check a
    workflow contract before they have a trigger payload. Optional mapping_hints
    collect local text locations, and mapping_indices pairs each visible issue
    with its checked HTTP mapping ordinal or None. Neither changes the report.
    """

    if mapping_hints is not None:
        mapping_hints.clear()
    if mapping_indices is not None:
        mapping_indices.clear()
    if not isinstance(http_mapping_checks, bool):
        raise ValueError("http_mapping_checks must be a boolean")
    if not isinstance(http_request_checks, bool):
        raise ValueError("http_request_checks must be a boolean")
    if http_mapping_checks and http_request_checks:
        raise ValueError("select one HTTP preflight report")
    if service_http_allowed_origins is not None and not http_request_checks:
        raise ValueError("service HTTP origin policy requires HTTP request checks")
    return _preflight_for_input(
        workflow, input_value, input_present=input_present, http_mapping_checks=http_mapping_checks,
        request_status=(lambda node: _http_request_status(node["connector"], service_http_allowed_origins))
        if http_request_checks else None, mapping_hints=mapping_hints, mapping_indices=mapping_indices,
    )


def release_preflight_matches_input(
    workflow: Dict[str, object], input_value: Optional[Dict[str, object]], *,
    input_present: bool, report: Dict[str, object], mapping_hints: Optional[MappingHints] = None,
) -> bool:
    """Check the input-dependent findings of an already structurally validated service report.

    The service owns HTTP configuration/policy findings. Use those same
    decisions to select the mapped requests; do not infer a deployment policy.
    """
    if mapping_hints is not None:
        mapping_hints.clear()
    statuses = {row["node_id"]: row["status"] for row in report["http_requests"]}

    def review_status(node):
        local = _http_request_status(node["connector"], None)
        remote = statuses.get(node["id"])
        if remote == "service_origin_blocked" and local in ("configured", "workflow_origin_blocked", "body_too_large"):
            return remote
        return local

    checked_hints = {} if mapping_hints is not None else None
    expected = _preflight_for_input(
        workflow, input_value, input_present=input_present, http_mapping_checks=False,
        request_status=review_status, mapping_hints=checked_hints,
    )
    matches = all(expected[key] == report[key] for key in ("input", "nodes", "http_requests", "issues", "ready"))
    if matches and checked_hints:
        mapping_hints.update(checked_hints)
    return matches


def _http_review_document(workflow: dict) -> dict:
    """Allow the read-only profile to diagnose malformed request fields itself.

    Validate all other DSL fields and graph semantics normally. The report
    inspects the original binding. Publication always validates the original DSL.
    """
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return workflow
    checked = []
    for node in nodes:
        binding = node.get("connector") if isinstance(node, dict) else None
        if (isinstance(binding, dict) and node.get("type") == "tool_call"
                and binding.get("id") in ("http", "http_assert")):
            request = binding.get("request")
            review = request if isinstance(request, dict) else {}
            malformed = [key for key, kind in (("url", str), ("method", str), ("headers", dict))
                         if key in review and not isinstance(review[key], kind)]
            if malformed or review is not request:
                review = {key: value for key, value in review.items() if key not in malformed}
                node = {**node, "connector": {**binding, "request": review}}
        checked.append(node)
    return {**workflow, "nodes": checked}


def _preflight_for_input(
    workflow: Dict[str, object], input_value: Optional[Dict[str, object]], *,
    input_present: bool, http_mapping_checks: bool,
    request_status: Optional[Callable[[dict], str]],
    mapping_hints: Optional[MappingHints] = None,
    mapping_indices: Optional[List[Optional[int]]] = None,
) -> Dict[str, object]:
    http_request_checks = request_status is not None
    detailed_checks = http_mapping_checks or http_request_checks
    if not isinstance(workflow, dict):
        raise ValueError("workflow document must be a JSON object")
    errors = validate_workflow_structured(_http_review_document(workflow) if http_request_checks else workflow)
    if errors:
        raise ValueError(str(errors[0]["message"]))
    raw_nodes = workflow.get("nodes", [])
    if not isinstance(raw_nodes, list):  # validator already reports this.
        raise ValueError("workflow.nodes must be a list")
    if len(raw_nodes) > MAX_WORKFLOW_PREFLIGHT_NODES:
        raise ValueError(
            "workflow preflight supports at most "
            f"{MAX_WORKFLOW_PREFLIGHT_NODES} nodes"
        )
    if input_present and not isinstance(input_value, dict):
        raise ValueError("preflight input must be a JSON object")
    effective_input: Dict[str, object] = input_value if input_present else {}
    if len(effective_input) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
        raise ValueError(
            "preflight input must contain at most "
            f"{MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS} top-level properties"
        )
    effective_input = normalize_preflight_input(effective_input)

    input_report = _input_report(workflow.get("input_schema"), effective_input, input_present,
                                 redact_unknown_property=detailed_checks)
    issues: List[Dict[str, object]] = []
    hints = {} if detailed_checks and mapping_hints is not None else None
    indices = {} if mapping_indices is not None else None

    def add_mapping_issue(node_index, code, path, mapping_index):
        node = raw_nodes[node_index]
        issue = {"code": code, "severity": "error", "node_id": node["id"], "path": path}
        issues.append(issue)
        if indices is not None and _is_http_tool(node):
            indices[_mapping_issue_key(issue)] = mapping_index
        if hints is not None:
            hints[_mapping_issue_key(issue)] = _mapping_issue_hint(
                node, node_index, code, mapping_index, workflow.get("input_schema"),
            )

    if input_report["status"] != "valid":
        issues.append(
            {
                "code": "input_invalid",
                "severity": "error",
                "node_id": None,
                "path": list(input_report["error_path"] or ["input"]),
            }
        )

    nodes: List[Dict[str, object]] = []
    mapping_count = 0
    blocked_node_count = 0
    connector_node_count = 0
    side_effecting_node_count = 0
    request_statuses: Dict[str, str] = {}
    for node_index, raw_node in enumerate(raw_nodes):
        node = _node_preflight(raw_node, effective_input)
        nodes.append(node)
        connector = node["connector"]
        if connector is not None:
            connector_node_count += 1
            if connector["external_side_effect"]:
                side_effecting_node_count += 1
            if request_status is not None and node["type"] == "tool_call" and connector["id"] in ("http", "http_assert"):
                request_statuses[node["id"]] = request_status(raw_node)
        mapping = node["input_mapping"]
        mapping_count += mapping["mapping_count"]
        if mapping["status"] == "blocked":
            blocked_node_count += 1
            for index in mapping["missing_required_indexes"]:
                if len(issues) >= MAX_WORKFLOW_PREFLIGHT_ISSUES:
                    break
                add_mapping_issue(node_index, "required_mapping_input_missing",
                                  ["connector", "request", "input_mapping", index, "from"], index)

    for node in nodes:
        node["input_mapping"].pop("missing_required_indexes", None)
        node["input_mapping"].pop("missing_optional_indexes", None)

    if detailed_checks and not issues:
        candidates = [(i, node) for i, node in enumerate(nodes)
                      if _has_http_mapping(node) and request_statuses.get(node["id"], "configured") == "configured"]
        _check_mapping_budget(effective_input, sum(node['input_mapping']['mapping_count'] for _, node in candidates))
        for node_index, node in candidates:
            issue, mapping_index = _http_mapping_failure(raw_nodes[node_index]["connector"]["request"], effective_input)
            if issue is not None:
                node["input_mapping"]["status"] = "blocked"
                blocked_node_count += 1
                if len(issues) < MAX_WORKFLOW_PREFLIGHT_ISSUES:
                    add_mapping_issue(node_index, issue, ["connector", "request", "input_mapping"], mapping_index)

    if http_request_checks:
        request_blocked = {node_id: status for node_id, status in request_statuses.items() if status != "configured"}
        request_issues = []
        for node_id, status in request_blocked.items():
            if len(request_issues) == MAX_WORKFLOW_PREFLIGHT_ISSUES:
                break
            code, path = HTTP_REQUEST_PREFLIGHT_ISSUES[status]
            request_issues.append({"code": code, "severity": "error", "node_id": node_id, "path": list(path)})
        issues = (request_issues + issues)[:MAX_WORKFLOW_PREFLIGHT_ISSUES]
        blocked_node_count = sum(
            node["input_mapping"]["status"] == "blocked" or node["id"] in request_blocked for node in nodes
        )
    metadata = workflow.get("workflow")
    if not isinstance(metadata, dict):
        raise ValueError("workflow.workflow must be an object")
    result: Dict[str, object] = {
        "schema_version": (WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION if http_request_checks else
                           WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION if http_mapping_checks else WORKFLOW_PREFLIGHT_SCHEMA_VERSION),
        "workflow": {
            "id": str(metadata.get("id", "")),
            "version": str(metadata.get("version", "")),
            "status": str(metadata.get("status", "")),
        },
        "ready": input_report["status"] == "valid" and not issues,
        "input": {
            key: value for key, value in input_report.items()
        },
        "summary": {
            "node_count": len(nodes),
            "connector_node_count": connector_node_count,
            "side_effecting_node_count": side_effecting_node_count,
            "mapping_count": mapping_count,
            "blocked_node_count": blocked_node_count,
            "issue_count": len(issues),
        },
        "nodes": nodes,
        "issues": issues,
        "safety": {
            "side_effect_free": True,
            "connector_calls": False,
            "credentials_resolved": False,
            "raw_values_included": False,
        },
    }
    if http_request_checks:
        result["http_requests"] = [
            {"node_id": node_id, "status": status} for node_id, status in request_statuses.items()
        ]
    _check_size(result)
    if indices is not None:
        # Keep ordinals paired with the final, capped list, after static issues move forward.
        mapping_indices.extend(indices.get(_mapping_issue_key(issue)) for issue in issues)
    if hints:
        # Static request findings can displace mapping findings at the cap.
        for issue in issues:
            key = _mapping_issue_key(issue)
            if key in hints:
                mapping_hints[key] = hints[key]
    return result


def _http_origin_policy_status(
    url: str, request: Dict[str, object], service_http_allowed_origins: Optional[Tuple[str, ...]],
) -> str:
    for origins, status in (
        (service_http_allowed_origins, "service_origin_blocked"),
        (request.get("allowed_origins"), "workflow_origin_blocked"),
    ):
        try:
            _validate_http_destination(url, origins)
        except ConnectorExecutionError:
            return status
    return "configured"


def _http_request_status(
    binding: Dict[str, object], service_http_allowed_origins: Optional[Tuple[str, ...]],
) -> str:
    """Check fixed request metadata without resolving credentials or sending it."""
    request = binding.get("request")
    issue, request_host = review_http_target(request)
    if issue is not None:
        return issue
    if ("method" in request and not isinstance(request["method"], str)
            or "headers" in request and not isinstance(request["headers"], dict)):
        return "invalid_metadata"
    url = request["url"]
    mappings = request.get("input_mapping", [])
    try:
        headers = request.get("headers")
        if isinstance(headers, dict) and not _plain_unaliased_json_tree(headers):
            return "invalid_metadata"
        method = str(request.get("method") or "GET").upper()
        headers = _string_map(headers)
        _validate_http_request_metadata(url, method, headers)
        field = _http_wire_header_error(headers, request_host)
        if field is not None:
            # A syntactically valid credential binding may replace a static
            # value. Inspect descriptors only when needed, never their values.
            credentials = binding.get("credentials")
            if isinstance(credentials, list) and _plain_unaliased_json_tree(credentials):
                try:
                    pending = _normalize_http_credentials(credentials)
                except ConnectorExecutionError:
                    pass  # Cannot rely on a malformed credential replacement.
                else:
                    field = _http_wire_header_error(headers, request_host, (name for name, _, _ in pending))
        if field is not None:
            return "invalid_url" if field == "url" else "invalid_metadata"
    except (ConnectorExecutionError, TypeError, ValueError, RecursionError):
        return "invalid_metadata"
    # Mappings never change the origin. Keep this check independent of input;
    # the detailed mapping pass checks the length of the final URL separately.
    policy_status = _http_origin_policy_status(url, request, service_http_allowed_origins)
    if policy_status != "configured":
        return policy_status
    # A body mapping may overwrite a large draft value. The detailed mapping
    # pass already checks the final body against the same limit in that case.
    if not any(mapping["to"].startswith("/body/") for mapping in mappings):
        try:
            _encode_http_request_body(request.get("body"))
        except _HttpRequestBodyTooLarge:
            return "body_too_large"
        except ConnectorExecutionError:
            raise ValueError("workflow document must be finite UTF-8 JSON") from None
    return "configured"


def _check_mapping_budget(input_value, mapping_count):
    if mapping_count:
        size = len(json.dumps(input_value, ensure_ascii=False, sort_keys=True,
                              separators=(',', ':'), allow_nan=False).encode('utf-8'))
        if size * mapping_count > MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES:
            raise HttpMappingPreflightBudgetError('HTTP mapping preflight exceeds work budget')


def _http_mapping_failure(request, input_value):
    try:
        if not _plain_unaliased_json_tree(request):
            raise ConnectorExecutionError("HTTP mapping cannot be assessed safely")
        _mapped_http_request(request, {"input": input_value})
    except ConnectorExecutionError as error:
        return _http_mapping_error_code(str(error)), error.mapping_index
    return None, None


def _mapping_issue_key(issue):
    return issue["node_id"], issue["code"], tuple(issue["path"])


def _mapping_issue_hint(node, node_index, code, mapping_index, schema):
    hint = source_field_hint(node, node_index, *_mapping_failure_field(code, mapping_index))
    if code == "http_query_value_invalid" and mapping_index is not None:
        pointer = node["connector"]["request"]["input_mapping"][mapping_index]["from"]
        if len(pointer) <= 4096:
            field = _declared_input_field(schema, _json_pointer_tokens(pointer), mapping_pointer=True)
            kind = field[1].get("type") if field else None
            if kind in ("object", "array", "null"):
                hint += (f" The source is declared as {_INPUT_TYPES[kind]}; choose a scalar source "
                         "or a body target if the API accepts that value.")
    return hint


def _mapping_failure_field(issue, index):
    request = ("connector", "request")
    if index is not None:
        entry = (*request, "input_mapping", str(index))
        if issue in ("required_mapping_input_missing", "http_query_value_invalid"):
            return (*entry, "from")
        if issue == "http_body_parent_invalid":
            return (*entry, "to")
        return entry
    if issue == "http_body_parent_invalid":
        return (*request, "body")
    # A final URL/body can combine static configuration and multiple mappings.
    return request


def _http_mapping_error_code(message: str) -> str:
    """Project runtime mapping failures to fixed, value-free report codes."""
    if message.startswith("required input mapping value missing:"):
        return "required_mapping_input_missing"
    if message == "http connector query input mapping value must be a string, number, or boolean":
        return "http_query_value_invalid"
    if (message == "http connector request.body must be an object when body input_mapping is used"
            or message.startswith("input mapping target parent is not an object:")):
        return "http_body_parent_invalid"
    if message.startswith("http connector request URL exceeds "):
        return "http_url_too_large"
    if message.startswith("http connector request body exceeds "):
        return "http_body_too_large"
    return "http_mapping_invalid"


def check_scoped_http_requests(bindings, input_value, *, issue_fields=None):
    """Check validated HTTP bindings once; optional field tokens stay out of the wire report."""
    if not bindings:
        return []
    input_value = normalize_preflight_input(input_value)
    issues, mapped = {}, {}
    count = 0
    for node_id, binding in bindings.items():
        status = _http_request_status(binding, None)  # standalone; no service policy to infer
        issue, fields = (None, ()) if status == "configured" else HTTP_REQUEST_PREFLIGHT_ISSUES[status]
        if issue is not None and issue_fields is not None:
            issue_fields[node_id] = fields
        issues[node_id] = issue
        if issue is None:
            request = binding["request"]
            mappings = request.get("input_mapping", [])
            if len(mappings) > MAX_WORKFLOW_PREFLIGHT_MAPPINGS:
                raise ValueError("gate HTTP request check exceeds the per-node mapping limit")
            if mappings:
                mapped[node_id] = request
                count += len(mappings)
    _check_mapping_budget(input_value, count)
    for node_id, request in mapped.items():
        issue, index = _http_mapping_failure(request, input_value)
        issues[node_id] = issue
        if issue is not None and issue_fields is not None:
            issue_fields[node_id] = _mapping_failure_field(issue, index)
    return [{"node_id": node_id, "status": "blocked" if issue else "passed", "issue": issue}
            for node_id, issue in issues.items()]


def build_workflow_release_preflight(workflow: Dict[str, object]) -> Dict[str, object]:
    """Validate one unpublished Workflow DSL document without storing it.

    The release preflight deliberately reuses the execution preflight's
    structural validation and value-free mapping analysis, but it is not an
    execution admission result: a document with required trigger input remains
    publishable even when its *empty* trigger is blocked.
    """

    report = build_workflow_preflight(workflow)
    metadata = report["workflow"]
    result: Dict[str, object] = {
        "schema_version": WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION,
        "workflow": {
            "id": metadata["id"],
            "version": metadata["version"],
        },
        "document_valid": True,
        "empty_trigger_ready": report["ready"],
        "summary": report["summary"],
        "issues": report["issues"],
        "safety": report["safety"],
    }
    _check_size(result)
    return result


def build_workflow_release_request_preflight(
    workflow: Dict[str, object],
    input_value: Optional[Dict[str, object]] = None,
    *,
    input_present: bool = False,
    service_http_allowed_origins: Optional[Tuple[str, ...]] = None,
) -> Dict[str, object]:
    """Review an unpublished candidate without reading or reserving its registry target."""
    report = build_workflow_preflight(
        workflow, input_value, input_present=input_present, http_request_checks=True,
        service_http_allowed_origins=service_http_allowed_origins,
    )
    # This is caller-supplied DSL, not evidence about a published version.
    report["workflow"]["status"] = "draft"
    result = {
        "schema_version": WORKFLOW_RELEASE_REQUEST_PREFLIGHT_SCHEMA_VERSION,
        "candidate_checksum": publication_candidate_checksum(workflow),
        "preflight": report,
    }
    _check_size(result)
    return result


def build_workflow_release_target_review(
    workflow: Dict[str, object],
    published_record: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Review one candidate against an optional immutable target record.

    The result is a point-in-time, value-free publication hint. It cannot lock
    the target or authorize a later write; immutable publication remains the
    authoritative conflict check.
    """

    release_preflight = build_workflow_release_preflight(workflow)
    metadata = release_preflight["workflow"]
    candidate_checksum = publication_candidate_checksum(workflow)

    target_state = "new"
    published_checksum = None
    if published_record is not None:
        published_checksum = _validate_target_record(
            published_record,
            workflow_id=str(metadata["id"]),
            version=str(metadata["version"]),
        )
        target_state = (
            "idempotent" if published_checksum == candidate_checksum else "conflict"
        )

    result: Dict[str, object] = {
        "schema_version": WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
        "workflow": {
            "id": metadata["id"],
            "version": metadata["version"],
        },
        "candidate_checksum": candidate_checksum,
        "target": {
            "state": target_state,
            "published_checksum": published_checksum,
        },
        "publication_ready": target_state in {"new", "idempotent"},
        "empty_trigger_ready": release_preflight["empty_trigger_ready"],
        "summary": release_preflight["summary"],
        "issues": release_preflight["issues"],
        "safety": release_preflight["safety"],
    }
    _check_size(result)
    return result


def _validate_target_record(
    record: Dict[str, object],
    *,
    workflow_id: str,
    version: str,
) -> str:
    if not isinstance(record, dict):
        raise ValueError("publication target record is invalid")
    checksum = record.get("checksum")
    if (
        record.get("workflow_id") != workflow_id
        or record.get("version") != version
        or not isinstance(checksum, str)
        or len(checksum) != 64
        or any(char not in "0123456789abcdef" for char in checksum)
    ):
        raise ValueError("publication target record is invalid")
    return checksum


def render_workflow_preflight_text(
    preflight: Dict[str, object], *, input_schema: object = None, local_nodes: Sequence[Dict[str, object]] = (),
    local_input: Optional[Dict[str, object]] = None, mapping_hints: Optional[MappingHints] = None,
    generated_skill_step: bool = False,
) -> str:
    """Render a validated report, with optional hints from the exact local draft and input."""

    workflow = preflight["workflow"]
    input_report = preflight["input"]
    summary = preflight["summary"]
    lines = [
        "READY" if preflight["ready"] else "BLOCKED",
        "Workflow {}@{} ({})".format(
            _operator_text(workflow["id"]), _operator_text(workflow["version"]), _operator_text(workflow["status"])
        ),
        "input: {} (provided={}; properties={}; missing_required={}; unknown={})".format(
            input_report["status"],
            str(input_report["provided"]).lower(),
            input_report["provided_property_count"],
            input_report["missing_required_count"],
            input_report["unknown_property_count"],
        ),
    ]
    if generated_skill_step:
        lines.insert(1, "Skill: no authored steps were selected. The only process step is the generated review step. "
                        "Use --require-ordered-steps to reject it and see how to fix the source.")
    if input_report["status"] == "invalid":
        path = input_report.get("error_path")
        if not isinstance(path, list) or not 1 <= len(path) <= 16 or path[0] != "input":
            path = []
        if input_report.get("error_code") == "input_required":
            corrections = _required_input_corrections(path, input_schema, local_input)
        else:
            corrections = [_input_correction(input_report, path, input_schema, preflight.get("schema_version"))]
        lines.extend("input correction: " + correction for correction in corrections)
    lines.append(
        "nodes: {}; connectors: {}; side effects: {}; mappings: {}; blocked nodes: {}".format(
            summary["node_count"],
            summary["connector_node_count"],
            summary["side_effecting_node_count"],
            summary["mapping_count"],
            summary["blocked_node_count"],
        )
    )
    requests = {}
    local_http = {}
    full_dsl = False
    version = preflight["schema_version"]
    if version == WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION:
        requests = {item["node_id"]: item["status"] for item in preflight["http_requests"]}
        configured = sum(status == "configured" for status in requests.values())
        lines.append(f"HTTP requests: {len(requests)} checked; {configured} configured; no connector requests sent")
        # Index the supplied DSL order, not the order of a filtered report.
        # Reused identifiers cannot establish an unambiguous source location.
        seen = set()
        bindings = {n["id"]: n["connector"]["id"] if _is_http_tool(n) else None for n in preflight["nodes"]}
        for index, node in enumerate(local_nodes):
            node_id = node["id"]
            if node_id in requests:
                if node_id in seen:
                    local_http.pop(node_id, None)
                elif (node.get("type") == "tool_call" and isinstance(node.get("connector"), dict)
                      and node["connector"].get("id") == bindings.get(node_id)):
                    local_http[node_id] = (index, node)
            seen.add(node_id)
        full_dsl = len(local_nodes) == len(bindings) and seen == bindings.keys()
    else:
        http_nodes = sum(_is_http_tool(node) for node in preflight["nodes"])
        if http_nodes:
            noun = "node" if http_nodes == 1 else "nodes"
            lines.append(f"HTTP request configuration: not reported for {http_nodes} HTTP {noun}. "
                         "Use --http-request-checks on a preflight command for a per-node review.")
    mapping_counts = {}
    detailed = version in (WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION, WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION)
    if version == WORKFLOW_PREFLIGHT_SCHEMA_VERSION and any(_has_http_mapping(node) for node in preflight["nodes"]):
        lines.append("Basic report: mapping counts show source presence only.")
    # A missing required source anywhere defers the detailed pass for every
    # node. A capped issue list may contain only static request findings.
    missing_source = any(node["input_mapping"]["missing_required_count"] for node in preflight["nodes"])
    for node in preflight["nodes"]:
        mapping = node["input_mapping"]
        if mapping["missing_required_count"]:
            mapping_counts[node["id"]] = mapping["mapping_count"]
        row = "- {} [{}]; mapping={} ({}/{})".format(
            _operator_text(node["id"]), _operator_text(node["type"]),
            mapping["status"], mapping["mapped_count"], mapping["mapping_count"],
        )
        if detailed and _has_http_mapping(node):
            if input_report["status"] != "valid":
                check = "not_run (invalid input)"
            elif missing_source:
                check = "not_run (missing required source)"
            elif requests.get(node["id"], "configured") != "configured":
                check = "not_run (request blocked)"
            else:
                check = "blocked" if mapping["status"] == "blocked" else "passed"
            row += "; http_mapping_check=" + check
        if node["id"] in requests:
            status = requests[node["id"]]
            row += "; http_request=" + status
            local = local_http.get(node["id"])
            line = recorded_skill_line(local[1]) if local else None
            if line is not None:
                row += "; recorded Skill line " + str(line)
            if status != "configured":
                _, field = HTTP_REQUEST_PREFLIGHT_ISSUES[status]
                row += "; review " + ".".join(field)
                if local and full_dsl:
                    row += f" (DSL /nodes/{local[0]}/{'/'.join(field)})"
        lines.append(row)
    issues = [issue for issue in preflight["issues"]
              if issue["code"] != "input_invalid" or input_report["status"] != "invalid"]
    if issues:
        lines.append("issues:")
        mapping_nodes: Dict[str, Optional[Dict[str, object]]] = {}
        if (mapping_counts and input_report["status"] == "valid"
                and isinstance(input_schema, dict) and isinstance(local_input, dict)):
            for node in local_nodes:
                if node["id"] in mapping_counts:
                    # Never guess a binding for an ambiguous local node ID.
                    mapping_nodes[node["id"]] = None if node["id"] in mapping_nodes else node
        for issue in issues:
            hint = mapping_hints.get(_mapping_issue_key(issue)) if mapping_hints else None
            if issue["code"] == "required_mapping_input_missing":
                lines.append(_required_mapping_correction(issue, mapping_counts, mapping_nodes, input_schema, local_input))
            elif detailed and issue["code"] in HTTP_ISSUE_GUIDANCE:
                guidance = HTTP_ISSUE_GUIDANCE[issue["code"]]
                local = local_http.get(issue["node_id"])
                if local and issue["code"] == "http_url_invalid":
                    guidance = local_url_correction(local[1]["connector"].get("request")) or guidance
                elif local and issue["code"] == "http_request_missing":
                    guidance += " Add a request object with a url field for the intended HTTP(S) endpoint."
                lines.append("- {}: {}".format(_operator_text(issue["node_id"]), guidance))
            else:
                lines.append("- {} ({})".format(issue["code"], issue["severity"]))
            if hint:
                lines.append("  " + hint)
    return "\n".join(lines) + "\n"


def _is_http_tool(node: Dict[str, object]) -> bool:
    connector = node["connector"]
    return (node["type"] == "tool_call" and isinstance(connector, dict)
            and connector["id"] in ("http", "http_assert"))


def _has_http_mapping(node: Dict[str, object]) -> bool:
    return _is_http_tool(node) and node["input_mapping"]["status"] != "not_applicable"


_INPUT_TYPES = {
    "string": "a JSON string", "integer": "a whole number", "number": "a number",
    "boolean": "true or false", "object": "a JSON object", "array": "a JSON array", "null": "null",
}
_INPUT_RULES = {
    "input_enum": "Choose a value allowed by the input schema",
    "input_string_too_short": "Use a longer string",
    "input_string_too_long": "Use a shorter string",
    "input_number_too_small": "Use a number at or above the declared minimum",
    "input_number_too_large": "Use a number at or below the declared maximum",
}


def _required_input_corrections(path: Sequence[object], schema: object, local_input: object) -> List[str]:
    parent = _declared_input_schema(schema, path[:-1])
    if not parent or not _declared_input_schema(schema, path) or path[-1] not in parent.get("required", []):
        return ["Add the required field listed in the input schema."]
    fallback = ["Add the required field " + _input_location(path) + "."]
    # The stable report identifies one error, not the missing siblings. Only
    # enumerate those when we also have the input used for the local check.
    obj = local_input
    for part in path[1:-1]:
        if isinstance(obj, dict) and isinstance(part, str):
            obj = obj.get(part)
        elif isinstance(obj, list) and type(part) is int and 0 <= part < len(obj):
            obj = obj[part]
        else:
            return fallback
    if not isinstance(obj, dict):
        return fallback
    missing = [name for name in parent["required"] if name not in obj]
    if not missing or missing[0] != path[-1]:
        return fallback
    limit = 8
    hints = []
    for name in missing[:limit]:
        field = parent["properties"].get(name)
        expected = _INPUT_TYPES.get(field.get("type")) if isinstance(field, dict) else None
        if not expected:
            return fallback
        location = _input_location([*path[:-1], name])
        hints.append(f"Add the required field {location}. Expected: {expected}.")
    remaining = len(missing) - limit
    if remaining > 0:
        suffix = "field is" if remaining == 1 else "fields are"
        hints.append(f"{remaining} more required {suffix} missing from this object.")
    return hints


def _input_correction(report: Dict[str, object], path: Sequence[object], schema: object, version: object) -> str:
    code = report.get("error_code")
    if code == "input_unknown_property":
        # Only the old JSON version retains the submitted property itself.
        if version == WORKFLOW_PREFLIGHT_SCHEMA_VERSION:
            path = path[:-1]
        elif version not in (WORKFLOW_HTTP_PREFLIGHT_SCHEMA_VERSION, WORKFLOW_HTTP_REQUEST_PREFLIGHT_SCHEMA_VERSION):
            path = []
        parent = _declared_input_schema(schema, path)
        if parent and parent.get("type") == "object" and parent.get("additionalProperties") is False and len(path) > 1:
            return "Remove undeclared fields from the object at " + _input_location(path) + "."
        return "Remove undeclared fields from the input."

    declared = _declared_input_schema(schema, path)
    if code == "input_type":
        expected = _INPUT_TYPES.get(declared.get("type")) if declared else None
        if expected:
            return "Use " + expected + " at " + _input_location(path) + "."
        return "Use the JSON type declared in the input schema."
    guidance = _INPUT_RULES.get(code) if isinstance(code, str) else None
    if guidance:
        return guidance + (" at " + _input_location(path) if declared else "") + "."
    return "Review the declared input schema."


def _declared_input_schema(schema: object, path: Sequence[object]) -> Optional[Dict[str, object]]:
    field = _declared_input_field(schema, path)
    return field[1] if field else None


def _declared_input_field(
    schema: object, path: Sequence[object], *, mapping_pointer: bool = False,
) -> Optional[Tuple[List[object], Dict[str, object]]]:
    if not path or path[0] != "input":
        return None
    resolved: List[object] = ["input"]
    for part in path[1:]:
        if not isinstance(schema, dict):
            return None
        if schema.get("type") == "object" and isinstance(part, str):
            properties = schema.get("properties")
            schema = properties.get(part) if isinstance(properties, dict) else None
        elif schema.get("type") == "array":
            if mapping_pointer and isinstance(part, str):
                part = bounded_array_index(part, 1_000_001)
            if type(part) is not int or not 0 <= part <= 1000000:
                return None
            schema = schema.get("items")
        else:
            return None
        resolved.append(part)
    return (resolved, schema) if isinstance(schema, dict) else None


def _input_location(path: Sequence[object]) -> str:
    if len(path) == 1:
        return "the input object"
    pointer = "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in path[1:])
    return _operator_text(json.dumps(pointer, ensure_ascii=False))


def _required_mapping_correction(
    issue: Dict[str, object], mapping_counts: Dict[str, int],
    local_nodes: Dict[str, Optional[Dict[str, object]]], schema: object, local_input: object,
) -> str:
    node_id, path = issue["node_id"], issue["path"]
    count = mapping_counts.get(node_id, 0) if isinstance(node_id, str) else 0
    prefix = "- " + _operator_text(node_id) + ": " if count else "- "
    if (isinstance(path, list) and len(path) == 5
            and path[:3] == ["connector", "request", "input_mapping"] and path[4] == "from"):
        index = path[3]
        if type(index) is int and 0 <= index < count:
            detail = _local_mapping_correction(local_nodes.get(node_id), index, count, schema, local_input)
            if detail:
                return prefix + detail
            return prefix + f"Provide the input required by mapping #{index + 1} (its 'from' path)."
    return prefix + "Review the required input mapping and provide its source value."


def _local_mapping_correction(
    node: Optional[Dict[str, object]], index: int, count: int, schema: object, local_input: object,
) -> Optional[str]:
    if not node or node.get("type") != "tool_call":
        return None
    connector = node.get("connector")
    if not isinstance(connector, dict) or connector.get("id") not in ("http", "http_assert"):
        return None
    request = connector.get("request")
    entries = request.get("input_mapping") if isinstance(request, dict) else None
    if not isinstance(entries, list) or len(entries) != count:
        return None
    entry = entries[index]
    if not isinstance(entry, dict) or entry.get("required", True) is not True or not isinstance(entry.get("to"), str):
        return None
    source = entry.get("from")
    # Bound presentation work even for an unusually long array-index token.
    # Neither a raw mapping pointer nor a submitted key is terminal evidence.
    if not isinstance(source, str) or not source.startswith("/input/") or len(source) > 4096:
        return None
    field = _declared_input_field(schema, _json_pointer_tokens(source), mapping_pointer=True)
    if not field or _json_pointer_get({"input": local_input}, source) is not _MISSING:
        return None
    path, declaration = field
    field_type = declaration.get("type")
    expected = _INPUT_TYPES.get(field_type) if isinstance(field_type, str) else None
    location = _input_location(path)
    if not expected or len(location) > 512:
        return None
    if field_type in ("object", "array", "null") and entry["to"].startswith("/query/"):
        return (f"Review mapping #{index + 1}: {location} is declared as {expected}. "
                "HTTP query mappings require a string, number, or boolean; change the source or target.")
    return f"Provide the input required by mapping #{index + 1} at {location}. Expected: {expected}."


def _input_report(schema: object, value: Dict[str, object], provided: bool, *,
                  redact_unknown_property: bool = False) -> Dict[str, object]:
    properties: Dict[str, object] = {}
    required: List[str] = []
    additional_properties = True
    if isinstance(schema, dict):
        raw_properties = schema.get("properties")
        if isinstance(raw_properties, dict):
            properties = raw_properties
        raw_required = schema.get("required")
        if isinstance(raw_required, list):
            required = [name for name in raw_required if isinstance(name, str)]
        if isinstance(schema.get("additionalProperties"), bool):
            additional_properties = bool(schema["additionalProperties"])
    missing = sorted(name for name in required if name not in value)
    unknown = sorted(set(value) - set(properties)) if not additional_properties else []
    status = "valid"
    error_code = None
    error_path = None
    if schema is not None:
        try:
            validate_trigger_input(schema, value)
        except InputSchemaValidationError as error:
            status = "invalid"
            error_code = str(error.code)
            path = error.path
            if redact_unknown_property and error_code == "input_unknown_property":
                path = path[:-1]
            error_path = _safe_path(path)
    return {
        "provided": bool(provided),
        "status": status,
        "provided_property_count": len(value),
        "declared_property_count": len(properties),
        "required_property_count": len(required),
        "missing_required_count": len(missing),
        "unknown_property_count": len(unknown),
        "error_code": error_code,
        "error_path": error_path,
    }


def _node_preflight(node: Dict[str, object], input_value: Dict[str, object]) -> Dict[str, object]:
    connector_value = node.get("connector")
    connector = None
    if isinstance(connector_value, dict):
        credentials = connector_value.get("credentials")
        credential_count = len(credentials) if isinstance(credentials, list) else 0
        connector = {
            "id": str(connector_value.get("id", "")),
            "kind": str(connector_value.get("kind", "")),
            "external_side_effect": bool(node.get("type") == "tool_call"),
            "credential_handle_count": credential_count,
            "credentials_resolved": False,
        }
    mapping = _mapping_report(connector_value, input_value)
    return {
        "id": str(node.get("id", "")),
        "type": str(node.get("type", "")),
        "connector": connector,
        "input_mapping": mapping,
    }


def _mapping_report(connector: object, input_value: Dict[str, object]) -> Dict[str, object]:
    if not isinstance(connector, dict):
        return {
            "status": "not_applicable",
            "mapping_count": 0,
            "mapped_count": 0,
            "missing_required_count": 0,
            "missing_optional_count": 0,
            "missing_required_indexes": [],
            "missing_optional_indexes": [],
        }
    request = connector.get("request")
    mappings = request.get("input_mapping") if isinstance(request, dict) else None
    if not mappings:
        return {
            "status": "not_applicable",
            "mapping_count": 0,
            "mapped_count": 0,
            "missing_required_count": 0,
            "missing_optional_count": 0,
            "missing_required_indexes": [],
            "missing_optional_indexes": [],
        }
    if not isinstance(mappings, list):
        raise ValueError("workflow preflight input mappings must be a list")
    if len(mappings) > MAX_WORKFLOW_PREFLIGHT_MAPPINGS:
        raise ValueError(
            "workflow preflight supports at most "
            f"{MAX_WORKFLOW_PREFLIGHT_MAPPINGS} input mappings per node"
        )
    root = {"input": input_value}
    missing_required: List[int] = []
    missing_optional: List[int] = []
    mapped = 0
    for index, mapping in enumerate(mappings):
        if not isinstance(mapping, dict):
            continue
        present = _json_pointer_get(root, mapping.get("from", ""))
        if present is _MISSING:
            (missing_required if mapping.get("required", True) else missing_optional).append(index)
        else:
            mapped += 1
    status = "blocked" if missing_required else ("skipped" if missing_optional else "ready")
    return {
        "status": status,
        "mapping_count": len(mappings),
        "mapped_count": mapped,
        "missing_required_count": len(missing_required),
        "missing_optional_count": len(missing_optional),
        "missing_required_indexes": missing_required,
        "missing_optional_indexes": missing_optional,
    }


_MISSING = object()


def _json_pointer_get(root: object, pointer: object) -> object:
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return _MISSING
    current = root
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if token not in current:
                return _MISSING
            current = current[token]
        elif isinstance(current, list):
            index = bounded_array_index(token, len(current))
            if index is None:
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


def _safe_path(path: Sequence[object]) -> List[object]:
    safe: List[object] = []
    for part in list(path)[:16]:
        if isinstance(part, bool):
            safe.append(int(part))
        elif isinstance(part, int):
            safe.append(max(0, min(part, 1000000)))
        else:
            text = str(part)
            safe.append(text[:128])
    return safe or ["input"]


def _check_size(result: Dict[str, object]) -> None:
    compact = json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    pretty = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    if len(compact) > MAX_WORKFLOW_PREFLIGHT_BYTES or len(pretty) > MAX_WORKFLOW_PREFLIGHT_BYTES:
        raise ValueError(
            "workflow preflight exceeds " f"{MAX_WORKFLOW_PREFLIGHT_BYTES} bytes"
        )
