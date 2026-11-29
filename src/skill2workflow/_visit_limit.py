"""The fixed run-level marker for exhausting one execution segment's node visits."""

VISIT_LIMIT_CODE = "execution_visit_limit"


def recorded_visit_limit(event):
    if isinstance(event, dict) and event.get("type") == "run_failed" and event.get("error_code") == VISIT_LIMIT_CODE:
        limit = event.get("visit_limit")
        if type(limit) is int and limit > 0:
            return limit
    return None
