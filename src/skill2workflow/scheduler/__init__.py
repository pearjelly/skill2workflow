"""Calendar scheduling for durable workflow triggers."""


from typing import Literal, get_args

DispatchStatus = Literal["claimed", "completed", "failed", "skipped", "uncertain", "other"]
DISPATCH_STATUSES = get_args(DispatchStatus)
# Both public dispatch views omit the claim owner, lease, binding, and operator notes.
DISPATCH_ID_FIELDS = ("dispatch_id", "schedule_id", "scheduled_for", "status")
DISPATCH_RESULT_FIELDS = ("run_id", "trigger_id", "error_type", "completed_at")


def calendar_fields(schedule):
    return {key: schedule[key] for key in ("cron", "timezone", "jitter_seconds", "concurrency_policy") if key in schedule}


def valid_cadence(report):
    """Validate the redacted interval/calendar variant shared by API consumers."""
    interval = report.get("interval_seconds")
    if type(interval) is not int:
        return False
    fields = calendar_fields(report)
    if not fields:
        return 1 <= interval <= 31536000
    from .cron import validate_calendar

    try:
        validate_calendar(fields.get("cron"), fields.get("timezone"), fields.get("jitter_seconds"), fields.get("concurrency_policy"))
    except ValueError:
        return False
    return interval == 0
