"""Calendar scheduling for durable workflow triggers."""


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
