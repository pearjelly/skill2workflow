"""Value-free structural Workflow DSL diff helpers.

Local drafts, portable bundles and published versions use the same structural
comparison so that a change has the same meaning in all three reviews.
"""

from __future__ import annotations

import json
from typing import Collection, Dict, List

from ._json_values import encode_finite_json
from ._skill_source import recorded_skill_line


Workflow = Dict[str, object]
DRAFT_DIFF_SCHEMA_VERSION = "skill2workflow-draft-diff-0.1.0"
MAX_DRAFT_DIFF_BYTES = 64 * 1024
_NODE_FIELDS = ("type", "title", "description", "on_success", "on_failure", "on_fallback",
                "guard", "requires", "produces", "action", "retry", "timeout_ms", "metadata")
_CONNECTOR_FIELDS = ("id", "kind", "request", "credentials", "assertions")
_HTTP_REQUEST_FIELDS = ("method", "url", "headers", "body", "input_mapping", "allowed_origins",
                        "timeout_ms", "response_mode")


def workflow_diff_changes(
    from_workflow: Workflow, to_workflow: Workflow
) -> Dict[str, object]:
    """Return bounded structural changes without copying workflow values."""

    from_meta = from_workflow.get("workflow", {})
    to_meta = to_workflow.get("workflow", {})
    workflow_changed = _canonical_without(
        from_meta, {"id", "version", "status"}
    ) != _canonical_without(to_meta, {"id", "version", "status"})
    entry_changed = from_workflow.get("entry") != to_workflow.get("entry")
    input_schema_changed = _field_changed(from_workflow, to_workflow, "input_schema")
    policies_changed = _field_changed(from_workflow, to_workflow, "policies")
    excluded = {
        "schema_version",
        "workflow",
        "entry",
        "nodes",
        "edges",
        "input_schema",
        "policies",
    }
    other_changed = _canonical_without(from_workflow, excluded) != _canonical_without(
        to_workflow, excluded
    )
    node_changes = _named_item_changes(from_workflow.get("nodes"), to_workflow.get("nodes"))
    edge_changes = _named_item_changes(from_workflow.get("edges"), to_workflow.get("edges"))
    sections = []
    for name, changed in (
        ("workflow", workflow_changed),
        ("entry", entry_changed),
        ("input_schema", input_schema_changed),
        ("policies", policies_changed),
        ("nodes", bool(node_changes["added"] or node_changes["removed"] or node_changes["changed"])),
        ("edges", bool(edge_changes["added"] or edge_changes["removed"] or edge_changes["changed"])),
        ("other", other_changed),
    ):
        if changed:
            sections.append(name)
    return {
        "sections": sections,
        "workflow_changed": workflow_changed,
        "entry_changed": entry_changed,
        "input_schema_changed": input_schema_changed,
        "policies_changed": policies_changed,
        "other_changed": other_changed,
        "nodes": node_changes,
        "edges": edge_changes,
    }


def _named_item_changes(from_value: object, to_value: object) -> Dict[str, List[str]]:
    from_items = _named_item_map(from_value)
    to_items = _named_item_map(to_value)
    added = sorted(set(to_items) - set(from_items))
    removed = sorted(set(from_items) - set(to_items))
    changed = sorted(
        key
        for key in set(from_items) & set(to_items)
        if _canonical_without(from_items[key], {"id"})
        != _canonical_without(to_items[key], {"id"})
    )
    return {"added": added, "removed": removed, "changed": changed}


def _changed_node_fields(before: dict, after: dict) -> List[str]:
    """Name only fixed DSL fields, never an arbitrary extension key or nested value."""
    fields = [key for key in _NODE_FIELDS if _field_changed(before, after, key)]
    a, b = before.get("connector"), after.get("connector")
    if isinstance(a, dict) and isinstance(b, dict):
        fields.extend("connector." + key for key in _CONNECTOR_FIELDS if _field_changed(a, b, key))
        if _canonical_without(a, _CONNECTOR_FIELDS) != _canonical_without(b, _CONNECTOR_FIELDS):
            fields.append("connector.other")
    elif _field_changed(before, after, "connector"):
        fields.append("connector")
    known = {"id", "connector", *_NODE_FIELDS}
    if _canonical_without(before, known) != _canonical_without(after, known):
        fields.append("other")
    return fields


def build_draft_diff(before: Workflow, after: Workflow) -> dict:
    """Compare two decoded local DSL artifacts without reading or publishing registry state."""
    from .artifact_io import publication_candidate_checksum
    from .compiler import validate_workflow_structured

    for side, draft in (("from", before), ("to", after)):
        if validate_workflow_structured(draft):
            raise ValueError(f"{side} draft is not valid Workflow DSL; use validate for details")
    workflow_id = before["workflow"]["id"]
    if workflow_id != after["workflow"]["id"]:
        raise ValueError("draft workflow IDs must match")
    changes = workflow_diff_changes(before, after)
    old, new = _named_item_map(before["nodes"]), _named_item_map(after["nodes"])

    def record(draft):
        return {"version": draft["workflow"]["version"], "status": draft["workflow"]["status"],
                "candidate_checksum": publication_candidate_checksum(draft)}

    report = {
        "schema_version": DRAFT_DIFF_SCHEMA_VERSION, "workflow_id": workflow_id,
        "from": record(before), "to": record(after), "changed": bool(changes["sections"]), "changes": changes,
        "changed_node_fields": [{"id": key, "fields": _changed_node_fields(old[key], new[key])}
                                for key in changes["nodes"]["changed"]],
    }
    _bounded_diff(_draft_diff_json(report))
    return report


def _draft_diff_json(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, indent=2) + "\n"


def _bounded_diff(text: str, label: str = "draft diff") -> str:
    if len(text.encode("utf-8")) > MAX_DRAFT_DIFF_BYTES:
        raise ValueError(f"{label} exceeds {MAX_DRAFT_DIFF_BYTES} bytes")
    return text


def render_draft_diff(report: dict, output_format: str, *, operands=None, skill_step_counts=None) -> str:
    if output_format == "json":
        return _bounded_diff(_draft_diff_json(report))
    if output_format != "text":
        raise ValueError("unknown draft diff format")
    return _render_diff_text(report, operands, bundle=False, skill_step_counts=skill_step_counts)


def _http_request_note(old: dict, new: dict) -> str:
    """Called only for a changed connector.request; don't interpret extensions as HTTP."""
    a, b = old["connector"], new["connector"]
    if (old.get("type") != "tool_call" or new.get("type") != "tool_call"
            or a.get("id") not in ("http", "http_assert") or a.get("id") != b.get("id")
            or a.get("kind") != b.get("kind")):
        return ""
    action = "added" if "request" not in a else "removed" if "request" not in b else "changed"
    before, after = a.get("request", {}), b.get("request", {})
    fields = []
    if isinstance(before, dict) and isinstance(after, dict):
        fields = [key for key in _HTTP_REQUEST_FIELDS if _field_changed(before, after, key)]
        if _canonical_without(before, _HTTP_REQUEST_FIELDS) != _canonical_without(after, _HTTP_REQUEST_FIELDS):
            fields.append("other")
    return "  HTTP request " + action + (": " + ", ".join(fields) if fields else "")


def render_bundle_diff_text(report: dict, before: Workflow, after: Workflow) -> str:
    return _render_diff_text(report, (before, after), bundle=True)


def _only_source_location_changed(old: dict, new: dict) -> bool:
    """Both nodes are freshly compiled. Do not hide other metadata changes."""
    a, b = old.get("metadata"), new.get("metadata")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    x, y = a.get("source"), b.get("source")
    location = {"file", "line", "section", "index"}
    return (isinstance(x, dict) and isinstance(y, dict) and x.get("kind") == y.get("kind") == "ordered_step"
            # A generated fallback and an authored step can have the same ID.
            and (recorded_skill_line(old) is None) == (recorded_skill_line(new) is None)
            and _canonical_without(a, {"source"}) == _canonical_without(b, {"source"})
            and _canonical_without(x, location) == _canonical_without(y, location))


def _skill_line_note(node, workflow, side):
    from ._http_target_review import review_http_target
    from .retry_policy import effective_retry_policy

    line = recorded_skill_line(node)
    if line is None:
        return ""
    kind = node["type"]
    if kind == "human_gate":
        behavior = "waits for approval"
    elif kind == "tool_call":
        connector = node["connector"]
        behavior = {"http": "HTTP action", "http_assert": "HTTP JSON assertion"}.get(connector["id"], "tool call")
        if connector["id"] in {"http", "http_assert"}:
            issue, _ = review_http_target(connector.get("request"))
            if issue:
                behavior += "; " + {"missing_request": "request missing", "missing_url": "URL missing",
                                    "invalid_url": "URL invalid"}.get(issue, "request needs review")
        retry = effective_retry_policy(node.get("retry"), workflow.get("policies"))
        attempts = 1 + retry["max_attempts"]
        behavior += f"; at most {attempts} dispatch attempt{'s' if attempts != 1 else ''} per visit"
        if attempts > 1:
            behavior += f"; {retry['backoff_ms']} ms before each retry"
    elif kind in {"step", "verification", "instruction"}:
        behavior = "records progress only"
    else:
        behavior = "control flow"
    return f"  {side} line {line}: {behavior}"


def _render_diff_text(report: dict, operands, *, bundle: bool, skill_step_counts=None) -> str:
    from ._operator_text import operator_text

    def quote(value):
        return operator_text(json.dumps(value, ensure_ascii=False))

    changes = report["changes"]
    summary = "Structural changes: " + ", ".join(changes["sections"]) if report["changed"] else "No structural changes"
    lines = [summary, "Workflow: " + quote(report["workflow_id"])]
    for side in ("from", "to"):
        record = report[side]
        lines.append(f"{side.title()}: {quote(record['version'])} ({record['status']})")
        if bundle:
            lines.append(f"  Workflow SHA-256: {record['sha256']}")
            if "bundle_sha256" in record:
                lines.append(f"  Archive SHA-256: {record['bundle_sha256']}")
        else:
            lines.append(f"  Candidate checksum: {record['candidate_checksum']}")
    if "archive_changed" in report:
        lines.append("Archive bytes: " + ("different" if report["archive_changed"] else "identical"))
    if not bundle and not report["changed"] and report["from"]["candidate_checksum"] != report["to"]["candidate_checksum"]:
        lines.append("Candidate checksums differ: version and node/edge order also count toward publication.")
    old, new = {}, {}
    if operands is not None:
        old, new = (_named_item_map(doc["nodes"]) for doc in operands)
    source_review = skill_step_counts is not None
    if source_review:
        for side, count in zip(("Before", "After"), skill_step_counts, strict=False):
            if count == 0:
                lines.append(f"{side}: no supported ordered steps; compared the generated review step.")
    if bundle:
        rows = ((node, _changed_node_fields(old[node], new[node])) for node in changes["nodes"]["changed"])
    else:
        rows = ((row["id"], row["fields"]) for row in report["changed_node_fields"])
    location_only = 0
    for key, label in (("nodes", "node"), ("edges", "edge")):
        for kind in ("added", "removed", "changed"):
            if key == "nodes" and kind == "changed":
                for node, fields in rows:
                    if source_review and "metadata" in fields and _only_source_location_changed(old[node], new[node]):
                        if fields == ["metadata"]:
                            location_only += 1
                            continue
                        fields = ["source location" if field == "metadata" else field for field in fields]
                    lines.append(f"Changed node {quote(node)}: {', '.join(fields)}")
                    if source_review:
                        lines.extend(filter(None, (_skill_line_note(old[node], operands[0], "Before"),
                                                   _skill_line_note(new[node], operands[1], "After"))))
                    if operands is not None and "connector.request" in fields:
                        note = _http_request_note(old[node], new[node])
                        if note:
                            lines.append(note)
            elif source_review and key == "nodes":
                for node in changes[key][kind]:
                    lines.append(f"{kind.title()} node {quote(node)}")
                    note = (_skill_line_note(new[node], operands[1], "After") if kind == "added"
                            else _skill_line_note(old[node], operands[0], "Before"))
                    if note:
                        lines.append(note)
            else:
                lines.extend(f"{kind.title()} {label} {quote(item)}" for item in changes[key][kind])
    if location_only:
        lines.append(f"Source-location-only nodes: {location_only} (included in the JSON diff and candidate checksums).")
        if (changes["sections"] == ["nodes"] and not changes["nodes"]["added"] and not changes["nodes"]["removed"]
                and location_only == len(changes["nodes"]["changed"])):
            lines.append("No other structural changes.")
    return _bounded_diff("\n".join(lines) + "\n", "bundle diff text" if bundle else "draft diff")


def _named_item_map(value: object) -> Dict[str, Dict[str, object]]:
    if not isinstance(value, list):
        return {}
    result: Dict[str, Dict[str, object]] = {}
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        result[str(item["id"])] = item
    return result


def _field_changed(
    from_value: Dict[str, object], to_value: Dict[str, object], key: str
) -> bool:
    if key not in from_value or key not in to_value:
        return (key in from_value) != (key in to_value)
    return _canonical(from_value[key]) != _canonical(to_value[key])


def _canonical_without(value: object, excluded: Collection[str]) -> bytes:
    if isinstance(value, dict):
        value = {key: item for key, item in value.items() if key not in excluded}
    return _canonical(value)


def _canonical(value: object) -> bytes:
    # Python container equality merges true, 1 and 1.0 even when deeply nested.
    # Compare the canonical JSON representations, never return them in reports.
    return encode_finite_json(value, label="workflow diff value")
