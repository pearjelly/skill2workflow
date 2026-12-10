"""Local, bounded review of the behavior and transitions of a DSL node slice."""

import json

from ._http_target_review import http_review_document
from ._skill_source import recorded_skill_line
from .artifact_io import workflow_content_checksum
from .compiler import validate_workflow_structured
from .domain.explanation_page import MAX_PAGE_GRAPH_EDGES, MAX_PAGE_GRAPH_NODES, PAGE_SIZE, WorkflowExplanationPage
from .explain import MAX_WORKFLOW_EXPLANATION_BYTES, describe_node_execution, node_execution_facts


_INDEX_LABELS = {
    "approval_waits": "Approval waits",
    "http_target_issues": "HTTP targets to repair",
    "retrying_tool_calls": "Tool calls with retries enabled",
}


class ExplanationPageRangeError(ValueError):
    """The requested page lies outside the saved graph."""


class ExplanationChecksumMismatch(ValueError):
    """The request pins a different workflow document."""


def build_explanation_page(workflow, page, *, expected_checksum=None, fresh_step_annotations=None):
    if type(page) is not int or page < 1:
        raise ExplanationPageRangeError("node page must be a positive integer")
    if isinstance(workflow, dict):
        for key, limit in (("nodes", MAX_PAGE_GRAPH_NODES), ("edges", MAX_PAGE_GRAPH_EDGES)):
            items = workflow.get(key)
            if isinstance(items, list) and len(items) > limit:
                raise ValueError(f"node-page review supports at most {limit} {key}")
    errors = validate_workflow_structured(http_review_document(workflow))
    if errors:
        # Validator messages and paths can contain arbitrary node or property names.
        raise ValueError(f"invalid Workflow DSL ({errors[0]['code']}); use validate for details")
    checksum = workflow_content_checksum(workflow)  # Exact DSL, including draft status and recorded locations.
    if expected_checksum is not None and expected_checksum != checksum:
        raise ExplanationChecksumMismatch("workflow checksum changed; restart the review at --node-page 1")
    nodes = workflow["nodes"]
    pages = (len(nodes) + PAGE_SIZE - 1) // PAGE_SIZE
    if page > pages:
        raise ExplanationPageRangeError(f"workflow has {pages} page{'s' if pages != 1 else ''}; choose a page from 1 to {pages}")
    indices = {node["id"]: index for index, node in enumerate(nodes)}
    start = (page - 1) * PAGE_SIZE
    rows = []
    review_index = {key: {"count": 0, "first_index": None, "next_index": None} for key in _INDEX_LABELS}

    def mark(key, index):
        match = review_index[key]
        match["count"] += 1
        if match["first_index"] is None:
            match["first_index"] = index
        if index >= start + PAGE_SIZE and match["next_index"] is None:
            match["next_index"] = index

    for index, node in enumerate(nodes):
        in_page = start <= index < start + PAGE_SIZE
        if node["type"] == "human_gate":
            mark("approval_waits", index)
        if not in_page and node["type"] != "tool_call":
            continue
        facts = node_execution_facts(node, index, workflow.get("policies"))
        if facts["http_target_issue"] is not None:
            mark("http_target_issues", index)
        if facts["retry"] and facts["retry"]["max_attempts"]:
            mark("retrying_tool_calls", index)
        if not in_page:
            continue
        line = recorded_skill_line(node)
        source = None
        if line is not None:
            origin = "recorded"
            if fresh_step_annotations is not None and line in fresh_step_annotations:
                origin = "explicit" if fresh_step_annotations[line] else "inferred"
            source = {"line": line, "origin": origin}
        elif fresh_step_annotations == {} and node["type"] == "step":
            # Only a fresh parse establishes that the compiler supplied its fallback.
            source = {"line": None, "origin": "generated_review"}
        rows.append({
            "index": index,
            **facts,
            "source": source,
            "transitions": {key: indices.get(node.get("on_" + key)) for key in ("success", "failure", "fallback")},
        })
    return WorkflowExplanationPage.model_validate({
        "schema_version": "skill2workflow-workflow-explanation-page-0.1.0",
        "workflow_checksum": checksum,
        "node_count": len(nodes), "edge_count": len(workflow.get("edges", [])),
        "entry_index": indices[workflow["entry"]],
        "page": page, "page_size": PAGE_SIZE, "page_count": pages, "next_page": page + 1 if page < pages else None,
        "review_index": review_index, "nodes": rows,
    }).model_dump()


def render_explanation_page(report, fmt):
    if fmt == "json":
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    elif fmt == "text":
        lines = [
            f'Node page {report["page"]}/{report["page_count"]} (DSL array order, not execution order).',
            f'{report["node_count"]} nodes; {report["edge_count"]} edges; entry: /nodes/{report["entry_index"]}.',
            f'Workflow checksum: {report["workflow_checksum"]}',
        ]
        for key, label in _INDEX_LABELS.items():
            match = report["review_index"][key]
            locations = []
            for field, prefix in (("first_index", "first"), ("next_index", "next after this page")):
                i = match[field]
                if i is not None and not (field == "next_index" and i == match["first_index"]):
                    locations.append(f"{prefix}: /nodes/{i} (page {i // PAGE_SIZE + 1})")
            detail = "; " + "; ".join(locations) if locations else ""
            lines.append(f'{label} in workflow: {match["count"]}{detail}.')
        for node in report["nodes"]:
            source = node["source"]
            location = ""
            if source:
                origin, line = source["origin"], source["line"]
                if origin == "generated_review":
                    location = " [generated review step; no supported ordered steps]"
                elif origin == "recorded":
                    location = f" [recorded Skill line {line}]"
                else:
                    location = f" [Skill line {line}; {origin}]"
            targets = ", ".join(f"{key}=/nodes/{i}" for key, i in node["transitions"].items() if i is not None)
            lines.extend([f'/nodes/{node["index"]}{location}: {describe_node_execution(node)}',
                          "  " + (targets or "terminal")])
        lines.append("Static review only; no node ran. Request readiness, credentials and availability are not checked.")
        if report["next_page"] is not None:
            lines.append(f'Next (same source): --node-page {report["next_page"]} '
                         f'--expected-workflow-checksum {report["workflow_checksum"]}')
        text = "\n".join(lines) + "\n"
    else:
        raise ValueError("unknown node-page format")
    if len(text.encode("utf-8")) > MAX_WORKFLOW_EXPLANATION_BYTES:
        raise ValueError(f"node page exceeds {MAX_WORKFLOW_EXPLANATION_BYTES} bytes")
    return text
