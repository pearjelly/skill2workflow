"""Persisted deadline fields and fixed run-failure reasons, in post-attempt priority order."""

MAX_ACTIVE_TIMEOUT_MS = 86_400_000
MAX_NODE_TIMEOUT_MS = 86_400_000
MAX_WORKFLOW_TIMEOUT_MS = 2_592_000_000

DEADLINES = {
    "workflow_timeout": ("workflow_deadline_at", "workflow_timeout_ms", "workflow wall-clock deadline exceeded"),
    "node_timeout": ("node_deadline_at", "node_timeout_ms", "workflow node active execution exceeded timeout_ms"),
    "execution_timeout": ("deadline_at", "timeout_ms", "workflow active execution exceeded default_timeout_ms"),
}


def milliseconds(value, maximum, label):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{label} must be an integer between 0 and {maximum}")
    return value


def policy_timeout(workflow, key, maximum):
    policies = workflow.get("policies") if isinstance(workflow, dict) else None
    if policies is None:
        return 0
    if not isinstance(policies, dict):
        raise ValueError("workflow.policies must be an object")
    return milliseconds(policies.get(key, 0), maximum, f"policies.{key}")
