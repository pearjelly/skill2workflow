"""Value-free structural Workflow DSL diff helpers.

Local drafts, portable bundles and published versions use the same structural
comparison so that a change has the same meaning in all three reviews.
"""

from __future__ import annotations

import json
from typing import Collection, Dict, List

from ._json_values import encode_finite_json
from ._skill_source import node_source, recorded_skill_line


Workflow = Dict[str, object]
DRAFT_DIFF_SCHEMA_VERSION = "skill2workflow-draft-diff-0.1.0"
MAX_DRAFT_DIFF_BYTES = 64 * 1024
_NODE_FIELDS = ("type", "title", "description", "on_success", "on_failure", "on_fallback",
                "guard", "requires", "produces", "action", "retry", "timeout_ms", "metadata")
_CONNECTOR_FIELDS = ("id", "kind", "request", "credentials", "assertions")
DRAFT_NODE_DIFF_FIELDS = (*_NODE_FIELDS, "connector",
                          *(f"connector.{key}" for key in (*_CONNECTOR_FIELDS, "other")), "other")
_HTTP_REQUEST_FIELDS = ("method", "url", "headers", "body", "input_mapping", "allowed_origins",
                        "timeout_ms", "response_mode")


def workflow_diff_changes(
    from_workflow: Workflow, to_workflow: Workflow
) -> Dict[str, object]:
    """Return bounded structural changes without copying workflow values."""

    return WorkflowComparison(from_workflow, to_workflow).changes


class WorkflowComparison:
    """Compare structure once, then attach the evidence for each kind of revision."""

    def __init__(self, before: Workflow, after: Workflow):
        flags = {
            "workflow": _other_changed(before.get("workflow", {}), after.get("workflow", {}), {"id", "version", "status"}),
            "entry": before.get("entry") != after.get("entry"),
            "input_schema": _field_changed(before, after, "input_schema"),
            "policies": _field_changed(before, after, "policies"),
        }
        other = _other_changed(before, after, {"schema_version", "nodes", "edges", *flags})
        self.nodes = _item_indexes(before, after, "nodes")
        items = {"nodes": _named_item_changes(*self.nodes),
                 "edges": _named_item_changes(*_item_indexes(before, after, "edges"))}
        sections = [section for section, changed in flags.items() if changed]
        sections.extend(section for section, changes in items.items() if any(changes.values()))
        if other:
            sections.append("other")
        self.changes = {"sections": sections, **{f"{key}_changed": value for key, value in flags.items()},
                        "other_changed": other, **items}

    def report(self, schema_version, workflow_id, from_record, to_record):
        return {"schema_version": schema_version, "workflow_id": workflow_id, "from": from_record, "to": to_record,
                "changed": bool(self.changes["sections"]), "changes": self.changes}


def _item_indexes(before, after, field):
    return _named_item_map(before.get(field)), _named_item_map(after.get(field))


def _named_item_changes(before, after):
    common = before.keys() & after.keys()
    return {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(key for key in common if _other_changed(before[key], after[key], {"id"})),
    }


def _changed_field_names(before, after, known):
    fields = [key for key in known if _field_changed(before, after, key)]
    if _other_changed(before, after, known):
        fields.append("other")
    return fields


def _changed_node_fields(before: dict, after: dict) -> List[str]:
    """Name only fixed DSL fields, never an arbitrary extension key or nested value."""
    fields = [key for key in _NODE_FIELDS if _field_changed(before, after, key)]
    a, b = before.get("connector"), after.get("connector")
    if isinstance(a, dict) and isinstance(b, dict):
        fields.extend("connector." + key for key in _changed_field_names(a, b, _CONNECTOR_FIELDS))
    elif _field_changed(before, after, "connector"):
        fields.append("connector")
    if _other_changed(before, after, {"id", "connector", *_NODE_FIELDS}):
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
    comparison = WorkflowComparison(before, after)

    def record(draft):
        return {"version": draft["workflow"]["version"], "status": draft["workflow"]["status"],
                "candidate_checksum": publication_candidate_checksum(draft)}

    report = comparison.report(DRAFT_DIFF_SCHEMA_VERSION, workflow_id, record(before), record(after))
    report["changed_node_fields"] = [{"id": key, "fields": fields}
                                     for key, fields in _node_field_rows(comparison.changes, *comparison.nodes)]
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
        fields = _changed_field_names(before, after, _HTTP_REQUEST_FIELDS)
    return "  HTTP request " + action + (": " + ", ".join(fields) if fields else "")


def render_bundle_diff_text(report: dict, before: Workflow, after: Workflow) -> str:
    return _render_diff_text(report, (before, after), bundle=True)


def _only_source_location_changed(old: dict, new: dict) -> bool:
    """Both nodes are freshly compiled. Do not hide other metadata changes."""
    x, y = node_source(old), node_source(new)
    location = {"file", "line", "section", "index"}
    return (x.get("kind") == y.get("kind") == "ordered_step"
            # A generated fallback and an authored step can have the same ID.
            and (recorded_skill_line(old) is None) == (recorded_skill_line(new) is None)
            and not _other_changed(old["metadata"], new["metadata"], {"source"})
            and not _other_changed(x, y, location))


def _skill_line_note(node, workflow, side):
    from .review_ir import NodeReview

    line = recorded_skill_line(node)
    if line is None:
        return ""
    kind = node["type"]
    if kind == "human_gate":
        behavior = "waits for approval"
    elif kind == "tool_call":
        review = NodeReview(node, workflow.get("policies"))
        behavior = {"http": "HTTP action", "http_assert": "HTTP JSON assertion"}.get(review.connector_id, "tool call")
        if issue := review.http_target_issue():
            behavior += "; " + {"missing_request": "request missing", "missing_url": "URL missing",
                                "invalid_url": "URL invalid"}[issue]
        retry = review.retry()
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
    old, new = (_named_item_map(doc["nodes"]) for doc in operands) if operands is not None else ({}, {})
    source_review = skill_step_counts is not None
    if source_review:
        for side, count in zip(("Before", "After"), skill_step_counts, strict=False):
            if count == 0:
                lines.append(f"{side}: no supported ordered steps; compared the generated review step.")
    rows = (_node_field_rows(changes, old, new) if bundle else
            ((row["id"], row["fields"]) for row in report["changed_node_fields"]))
    for kind, index, side, nodes in (("added", 1, "After", new), ("removed", 0, "Before", old)):
        for node in changes["nodes"][kind]:
            lines.append(f"{kind.title()} node {quote(node)}")
            if source_review and (note := _skill_line_note(nodes[node], operands[index], side)):
                lines.append(note)

    location_only = 0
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
        if operands is not None and "connector.request" in fields and (note := _http_request_note(old[node], new[node])):
            lines.append(note)
    for kind in ("added", "removed", "changed"):
        lines.extend(f"{kind.title()} edge {quote(edge)}" for edge in changes["edges"][kind])
    if location_only:
        lines.append(f"Source-location-only nodes: {location_only} (included in the JSON diff and candidate checksums).")
        if (changes["sections"] == ["nodes"] and not changes["nodes"]["added"] and not changes["nodes"]["removed"]
                and location_only == len(changes["nodes"]["changed"])):
            lines.append("No other structural changes.")
    return _bounded_diff("\n".join(lines) + "\n", "bundle diff text" if bundle else "draft diff")


def _node_field_rows(changes, old, new):
    return ((key, _changed_node_fields(old[key], new[key])) for key in changes["nodes"]["changed"])


def _named_item_map(value: object) -> Dict[str, Dict[str, object]]:
    if not isinstance(value, list):
        return {}
    return {item["id"]: item for item in value if isinstance(item, dict) and isinstance(item.get("id"), str)}


def _field_changed(
    from_value: Dict[str, object], to_value: Dict[str, object], key: str
) -> bool:
    if key not in from_value or key not in to_value:
        return (key in from_value) != (key in to_value)
    return _canonical(from_value[key]) != _canonical(to_value[key])


def _other_changed(before, after, excluded: Collection[str]) -> bool:
    def remainder(value):
        return {key: item for key, item in value.items() if key not in excluded} if isinstance(value, dict) else value

    return _canonical(remainder(before)) != _canonical(remainder(after))


def _canonical(value: object) -> bytes:
    # Python container equality merges true, 1 and 1.0 even when deeply nested.
    # Compare the canonical JSON representations, never return them in reports.
    return encode_finite_json(value, label="workflow diff value")
