"""Value-free explanations of fixed runtime limit markers, not provider outcomes."""

from ._deadlines import MAX_ACTIVE_TIMEOUT_MS, MAX_NODE_TIMEOUT_MS, MAX_WORKFLOW_TIMEOUT_MS
from ._visit_limit import VISIT_LIMIT_CODE


_LIMITS = {
    "workflow_timeout": ("timeout_ms", MAX_WORKFLOW_TIMEOUT_MS, "workflow wall-clock deadline (policies.workflow_timeout_ms)"),
    "execution_timeout": ("timeout_ms", MAX_ACTIVE_TIMEOUT_MS, "active execution deadline (policies.default_timeout_ms)"),
    "node_timeout": ("timeout_ms", MAX_NODE_TIMEOUT_MS, "node execution deadline (node.timeout_ms)"),
    VISIT_LIMIT_CODE: ("visit_limit", 10**9, "node-visit limit for this execution segment"),
}


def recorded_runtime_limit(event, sequence):
    code = event.get("error_code")
    if event.get("type") != "run_failed" or not isinstance(code, str) or code not in _LIMITS:
        return None
    field, maximum, _ = _LIMITS[code]
    value = event.get(field)
    if type(value) is not int or not 1 <= value <= maximum or ({"timeout_ms", "visit_limit"} & event.keys()) != {field}:
        return None
    if field == "visit_limit" and value >= sequence:  # At least one saved node start per visit before the stop.
        return None
    return {"sequence": sequence, "code": code, field: value}


def describe_runtime_limit(limit):
    field, _, label = _LIMITS[limit["code"]]
    unit = "ms" if field == "timeout_ms" else "visits"
    return f"Recorded runtime limit at #{limit['sequence']}: {label}, {limit[field]} {unit}."
