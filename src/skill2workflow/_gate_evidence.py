"""Shared admission and output bounds for local reviews of a saved run's gates."""

from .models import is_local_run_id


MAX_REVIEW_TEXT_BYTES = 64 * 1024
TERMINAL_EVENTS = {f"run_{status}": status for status in ("completed", "failed", "cancelled", "interrupted")}


def saved_events(state, invalid, limit):
    events = state.get("events") if isinstance(state, dict) else None
    if not isinstance(events, list) or not is_local_run_id(state.get("run_id")):
        raise ValueError(invalid)
    if len(events) > 100_000:
        raise ValueError(limit)
    return events


def declared_nodes(state, invalid, limit):
    workflow = state.get("workflow")
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise ValueError(invalid)
    if len(nodes) > 1000:
        raise ValueError(limit)
    result = {}
    for node in nodes:
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key or key in result or not isinstance(node.get("type"), str):
            raise ValueError(invalid)
        result[key] = node
    return result


def bounded_text(text, invalid, limit):
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError:
        raise ValueError(invalid) from None
    if size > MAX_REVIEW_TEXT_BYTES:
        raise ValueError(limit)
    return text
