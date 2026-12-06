"""Deterministic decisions over persisted JSON data; never evaluate source."""

import copy

from .domain.expr import condition_matches, expression_atoms
from .domain.graph import TRANSITION_FIELDS
from .domain.pointers import MISSING, tokens
from .http_assertions import load_assertion_json

def data_context(state, dependencies=None, *, detached=True):
    """Project requested durable outputs. Connector handoffs own their copy."""
    results = state.get("node_results", {})
    upstream = state.get("execution", {}).get("upstream", {})
    selected = results.keys() | upstream.keys() if dependencies is None else dependencies
    nodes = {}
    for key in selected:
        result = results.get(key, {})
        output = result.get("output", MISSING)
        if result.get("status") != "completed" or output is MISSING:
            if key in upstream:
                nodes[key] = upstream[key]
            continue
        if (isinstance(output, dict) and result.get("connector", {}).get("id") == "http"
                and isinstance(output.get("body"), str)):
            try:
                output = {**output, "body": load_assertion_json(output["body"])}
            except (ValueError, TypeError, RecursionError, OverflowError):
                pass
        nodes[key] = {"output": output}
    context = {"input": state.get("context", {}).get("input", {}), "nodes": nodes}
    return copy.deepcopy(context) if detached else context


def predicate_context(state, conditions):
    dependencies = {tokens(atom["path"])[1] for condition in conditions for atom in expression_atoms(condition)
                    if atom["path"].startswith("/nodes/")}
    return data_context(state, dependencies, detached=False)


def evaluate_decision(node, context):
    for index, branch in enumerate(node["branches"]):
        if condition_matches(branch["when"], context):
            return branch["to"], index
    return node["default"], None


def decision_errors(node, index, node_ids, schema_version):
    errors = []
    def error(code, message, path):
        errors.append({"code": code, "message": message, "path": ["nodes", index] + path, "severity": "error"})
    if schema_version not in ("0.2.0", "0.3.0"):
        error("decision_schema_version", "decision requires Workflow DSL 0.2.0", ["type"])
    if any(key in node for key in (*TRANSITION_FIELDS, "connector")):
        error("decision_transition_invalid", "decision uses branches/default only", [])
    branches = node.get("branches")
    if not isinstance(branches, list) or not branches:
        error("decision_branches_invalid", "decision requires nonempty ordered branches", ["branches"])
        branches = []
    for branch_index, branch in enumerate(branches):
        path = ["branches", branch_index]
        if not isinstance(branch, dict) or set(branch) != {"when", "to"}:
            error("decision_branch_invalid", "decision branch requires when and to", path)
            continue
        try:
            atoms = list(expression_atoms(branch["when"], extended=schema_version == "0.3.0"))
        except ValueError:
            error("decision_condition_invalid", "decision condition is invalid", path + ["when"])
        else:
            for atom in atoms:
                if atom["path"].startswith("/nodes/"):
                    dependency = tokens(atom["path"])[1]
                    if dependency not in node_ids:
                        error("decision_source_missing", "decision source node does not exist", path + ["when", "path"])
        if not isinstance(branch.get("to"), str) or branch["to"] not in node_ids:
            error("decision_target_missing", "decision branch target does not exist", path + ["to"])
    if not isinstance(node.get("default"), str) or node["default"] not in node_ids:
        error("decision_default_missing", "decision requires an existing default target", ["default"])
    return errors
