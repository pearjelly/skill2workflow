"""Bounded structural preview of the two continuations of one reviewed gate."""

import json

from ._http_target_review import review_http_target
from ._operator_text import operator_text
from ._skill_source import source_field_hint
from .compiler import validate_workflow_structured
from .explain import MAX_WORKFLOW_EXPLANATION_BYTES, MAX_WORKFLOW_EXPLANATION_EDGES, MAX_WORKFLOW_EXPLANATION_NODES
from .preflight import HTTP_ISSUE_GUIDANCE, check_scoped_http_requests
from .retry_policy import effective_retry_policy


GATE_PREVIEW_SCHEMA = "skill2workflow-bundle-gate-preview-0.1.0"
GATE_HTTP_PREVIEW_SCHEMA = "skill2workflow-bundle-gate-preview-0.2.0"
_COMMON_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
_DECISIONS = {"approve": "on_success", "reject": "on_failure"}
_SAVED_GATE_NOTE = ("Editing the Skill or input file does not change this run. "
                    "Review earlier effects before starting a replacement run.")


class GateHttpRequestBlocked(ValueError):
    """A checked branch has a fixed, value-free request finding."""


def _connector(node, policies):
    binding = node["connector"]
    connector_id = binding["id"]
    kind = connector_id if connector_id in ("http", "http_assert", "manual") else "external"
    method = issue = None
    if kind in ("http", "http_assert"):
        request = binding.get("request")
        issue = review_http_target(request)[0]
        if isinstance(request, dict):
            verb = request.get("method") or "GET"
            method = verb.upper() if isinstance(verb, str) and verb.upper() in _COMMON_METHODS else "custom"
    return {"node_id": node["id"], "kind": kind, "http_method": method, "http_target_issue": issue,
            "attempt_limit_per_visit": 1 + effective_retry_policy(node.get("retry"), policies)["max_attempts"]}


def _branch(nodes, entry, policies):
    # Stop at a gate, even if it is another visit to the gate being reviewed.
    # Active ancestors distinguish a cycle from two routes joining at one node.
    seen, active, terminals = set(), set(), set()
    gates, connectors = [], []
    may_repeat = False
    stack = [(entry, False)]
    while stack:
        node_id, leaving = stack.pop()
        if leaving:
            active.remove(node_id)
            continue
        if node_id in active:
            may_repeat = True
        if node_id in seen:
            continue
        seen.add(node_id)
        node = nodes[node_id]
        kind = node["type"]
        if kind == "human_gate":
            gates.append(node_id)
            continue
        if kind in ("end", "failure"):
            terminals.add("completed" if kind == "end" else "failed")
            continue
        active.add(node_id)
        stack.append((node_id, True))
        if kind == "tool_call":
            connectors.append(_connector(node, policies))
            # Exactly the executor's transition after unsuccessful dispatch:
            # fallback takes precedence, not a third independently reachable route.
            failed = node.get("on_fallback") or node.get("on_failure")
            if failed:
                stack.append((failed, False))
            else:
                terminals.add("failed")
        # Ordinary instruction/verification nodes record progress then follow
        # on_success. Visual edges and connector metadata do not dispatch them.
        stack.append((node["on_success"], False))
    return {"starts_at": entry, "connector_nodes": connectors, "next_gates": gates,
            "terminal_states": sorted(terminals), "may_repeat_nodes": may_repeat}


def _bounded(text):
    if len(text.encode("utf-8")) > MAX_WORKFLOW_EXPLANATION_BYTES:
        raise ValueError("Bundle gate preview exceeds the 64 KiB report limit")
    return text


def _decision(approved):
    if type(approved) is not bool:
        raise ValueError("gate preview requires a boolean decision")
    return "approve" if approved else "reject"


def _reviewed_branches(workflow, summary, choices):
    invalid = "stored Workflow DSL cannot establish the reviewed gate's branches"
    if not isinstance(workflow, dict):
        raise ValueError(invalid)
    raw, edges = workflow.get("nodes"), workflow.get("edges", [])
    if not isinstance(raw, list) or not isinstance(edges, list):
        raise ValueError(invalid)
    if len(raw) > MAX_WORKFLOW_EXPLANATION_NODES or len(edges) > MAX_WORKFLOW_EXPLANATION_EDGES:
        raise ValueError("Bundle gate preview exceeds the graph review limit")
    try:
        if validate_workflow_structured(workflow):
            raise ValueError(invalid)
        nodes = {node["id"]: node for node in raw}
        gate = nodes[summary["current_node"]]
        if (gate["type"] != "human_gate" or workflow["workflow"]["id"] != summary["workflow_id"]
                or workflow["workflow"]["version"] != summary["workflow_version"]):
            raise ValueError(invalid)
        branches = {choice: _branch(nodes, gate[_DECISIONS[choice]], workflow.get("policies")) for choice in choices}
    except (KeyError, TypeError, ValueError, RecursionError, AttributeError):
        raise ValueError(invalid) from None
    return nodes, branches


def _check_branch_requests(nodes, branches, saved_input, source_hints=None):
    bindings = {row["node_id"]: nodes[row["node_id"]]["connector"]
                for branch in branches.values() for row in branch["connector_nodes"]
                if row["kind"] in ("http", "http_assert")}
    fields = {} if source_hints is not None else None
    checks = check_scoped_http_requests(bindings, saved_input, issue_fields=fields)
    if fields:
        # _reviewed_branches indexes the saved nodes array in its original order, not traversal order.
        for index, (node_id, node) in enumerate(nodes.items()):
            if node_id in fields:
                source_hints[node_id] = source_field_hint(node, index, *fields[node_id])
    return checks


def gate_effects(workflow, run):
    """Both structural continuations, independent of Bundle provenance or choice."""
    return _reviewed_branches(workflow, run, _DECISIONS)[1]


def gate_effects_with_http_checks(workflow, run, saved_input, *, source_hints=None):
    """Review both branches once, checking each distinct reachable HTTP node once."""
    nodes, branches = _reviewed_branches(workflow, run, _DECISIONS)
    return branches, _check_branch_requests(nodes, branches, saved_input, source_hints)


def require_gate_http_ready(workflow, summary, *, approved, saved_input):
    """Refuse before submission if any HTTP request in the selected continuation is blocked."""
    choice = _decision(approved)
    nodes, branches = _reviewed_branches(workflow, summary, (choice,))
    hints = {}
    for row in _check_branch_requests(nodes, branches, saved_input, hints):
        if row["status"] != "passed":
            node_id = row["node_id"]
            label = operator_text(node_id[:128]) + ("…" if len(node_id) > 128 else "")
            issue = row["issue"]
            raise GateHttpRequestBlocked(f"{choice} branch blocked at {label} ({issue}). {HTTP_ISSUE_GUIDANCE[issue]} "
                                        f"{hints[node_id]} {_SAVED_GATE_NOTE}")


def build_gate_preview(workflow, summary, *, approved, http_request_checks=False, saved_input=None, source_hints=None):
    """Summarize declared paths, not dynamic readiness or provider outcomes."""
    choice = _decision(approved)
    if http_request_checks:
        branches, checks = gate_effects_with_http_checks(workflow, summary, saved_input, source_hints=source_hints)
    else:
        branches = gate_effects(workflow, summary)
    report = {
        "schema_version": GATE_PREVIEW_SCHEMA, "run_id": summary["run_id"],
        "workflow_id": summary["workflow_id"], "workflow_version": summary["workflow_version"],
        "bundle_sha256": summary["bundle_run"]["bundle_sha256"], "gate_node": summary["current_node"],
        "waiting_event_sequence": summary["event_count"], "selected_decision": choice,
        "branches": branches,
    }
    if http_request_checks:
        report["schema_version"] = GATE_HTTP_PREVIEW_SCHEMA
        report["http_request_checks"] = checks
    _bounded(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def render_gate_preview(report, *, source_hints=None):
    lines = [
        f"Gate: {operator_text(report['gate_node'])} (waiting event {report['waiting_event_sequence']})",
        f"Run: {operator_text(report['run_id'])} | {operator_text(report['workflow_id'])}@{operator_text(report['workflow_version'])}",
        f"Bundle SHA-256: {report['bundle_sha256']}",
    ]
    lines.extend(render_gate_effect_lines(report["branches"], selected_decision=report["selected_decision"],
                                          http_checks=report.get("http_request_checks", ()), source_hints=source_hints))
    if "http_request_checks" in report:
        lines.append("\nChecked only local HTTP configuration and mappings. Credentials and provider availability are unverified.")
    lines.append("\nStatic paths only. No decision submitted or connector called. Review destinations and payloads separately.")
    return _bounded("\n".join(lines) + "\n")


def render_gate_effect_lines(branches, *, selected_decision=None, http_checks=(), source_hints=None):
    lines = []
    checks = {row["node_id"]: row for row in http_checks}
    for choice in ("approve", "reject"):
        branch = branches[choice]
        selected = " (selected)" if choice == selected_decision else ""
        lines.extend(["", f"{choice.title()}{selected}: start at {operator_text(branch['starts_at'])}"])
        if not branch["connector_nodes"]:
            lines.append("  No connector nodes on these paths.")
        for connector in branch["connector_nodes"]:
            kind = connector["kind"]
            if kind in ("http", "http_assert"):
                label = "HTTP" + (" " + connector["http_method"] if connector["http_method"] else "")
                if kind == "http_assert":
                    label += " (JSON assertion)"
                if connector["http_target_issue"]:
                    label += " [" + connector["http_target_issue"].replace("_", " ") + "]"
            else:
                label = "manual tool binding (dispatch refused)" if kind == "manual" else "external connector"
            limit = connector["attempt_limit_per_visit"]
            unit = "attempt" if limit == 1 else "attempts"
            lines.append(f"  {operator_text(connector['node_id'])}: {label}; up to {limit} {unit} per visit")
            check = checks.get(connector["node_id"])
            if check:
                result = "passed" if check["issue"] is None else "blocked. " + HTTP_ISSUE_GUIDANCE[check["issue"]]
                lines.append("    HTTP request check (saved input): " + result)
                if check["issue"] and source_hints and connector["node_id"] in source_hints:
                    lines.append("    " + operator_text(source_hints[connector["node_id"]]))
        if branch["next_gates"]:
            lines.append("  Possible next approval: " + ", ".join(map(operator_text, branch["next_gates"])))
        if branch["terminal_states"]:
            lines.append("  Possible terminal status on declared paths: " + ", ".join(branch["terminal_states"]))
        if branch["may_repeat_nodes"]:
            lines.append("  A cycle can revisit nodes; per-visit limits are not branch totals. "
                         "Execution stops if the active segment exhausts its node-visit limit.")
    if any(row["issue"] for row in checks.values()):
        lines.extend(["", _SAVED_GATE_NOTE])
    return lines
