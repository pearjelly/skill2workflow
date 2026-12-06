"""Persisted deadline fields and fixed run-failure reasons, in post-attempt priority order."""

from datetime import datetime, timezone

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

# Historical waiting gates preserve their recorded node window when swept.
ACTIVE_CLOCK = {"started_at": "", "deadline_at": ""}
NODE_CLOCK = {"node_timeout_ms": 0, "node_id": "", "node_started_at": "", "node_deadline_at": ""}
WORKFLOW_CLOCK = {"workflow_started_at": "", "workflow_deadline_at": ""}


def clear_clocks(state, *windows):
    execution = state.get("execution")
    if isinstance(execution, dict):
        for window in windows:
            execution.update(window)


def parse_timestamp(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def positive_milliseconds(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def expired_deadline(execution, codes, clock, *, suspended=False):
    """Select the first expired persisted clock and its original evidence budget."""
    if not isinstance(execution, dict):
        return None
    for code in codes:
        deadline_key, budget_key, reason = DEADLINES[code]
        deadline = str(execution.get(deadline_key, ""))
        if not suspended and code == "workflow_timeout" and execution.get("parent_deadline_at"):
            deadline = min(filter(None, (deadline, execution["parent_deadline_at"])), key=parse_timestamp)
        if not deadline:
            continue
        try:
            if parse_timestamp(clock()) < parse_timestamp(deadline):
                continue
        except (TypeError, OverflowError):
            if not suspended:
                raise
        except ValueError:
            pass  # Persisted malformed deadlines fail closed.
        return code, positive_milliseconds(execution.get(budget_key)), reason
    return None
