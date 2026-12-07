"""Evaluate deterministic five-field cron expressions on an IANA civil clock."""

from bisect import bisect_left
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
import hashlib
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from . import interval_window
from ..domain import recurring


@lru_cache(maxsize=128)
def _calendar(expr, zone):
    try:
        tz = ZoneInfo(zone)
    except (ValueError, OSError, ZoneInfoNotFoundError) as exc:
        raise ValueError("schedule.timezone must be an IANA time zone") from exc
    fields = expr.split()
    if len(fields) != 5 or any(
        not re.fullmatch(r"[0-9A-Za-z*,/\-]+", field) for field in fields
    ):
        raise ValueError("schedule.cron must be a five-field cron expression")
    # Croniter also supports random/hash placeholders. An occurrence must be
    # reproducible across processes and independent of any hidden random seed.
    if any(word.lower() not in {
        "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
        "mon", "tue", "wed", "thu", "fri", "sat", "sun",
    } for word in re.findall(r"[a-zA-Z]+", expr)):
        raise ValueError("schedule.cron contains an unsupported name")
    minutes, hours, *_ = croniter.expand(expr)[0]
    slots = tuple(hour * 60 + minute for hour in (range(24) if hours == ["*"] else hours)
                  for minute in (range(60) if minutes == ["*"] else minutes))
    # A daily UTC rule is a fixed cadence only when the slots also line up across midnight.
    interval = 0
    if zone in ("UTC", "Etc/UTC") and fields[2:] == ["*", "*", "*"]:
        stride = 1440 // len(slots)
        if slots == tuple(range(slots[0], slots[0] + 1440, stride)):
            interval = stride * 60
    return tz, slots, interval


def validate_calendar(expr, zone, jitter=0, policy="allow"):
    recurring.checked_field(recurring.Jitter, jitter, "schedule.jitter_seconds must be an integer between 0 and 59")
    recurring.checked_field(recurring.Concurrency, policy, "schedule.concurrency_policy must be allow, forbid, or replace")
    recurring.checked_field(recurring.Expression, expr, "schedule.cron must be a bounded string")
    recurring.checked_field(recurring.Timezone, zone, "schedule.timezone must be an IANA time zone")
    _calendar(expr, zone)


def jitter_offset(schedule):
    jitter = schedule.get("jitter_seconds", 0)
    if not jitter:
        return timedelta(0)
    digest = hashlib.sha256(schedule["id"].encode()).digest()
    return timedelta(seconds=int.from_bytes(digest[:8], "big") % (jitter + 1))


def first_occurrence(expr, zone, starts_at):
    tz, _, _ = _calendar(expr, zone)
    before = starts_at - timedelta(seconds=1)
    return croniter(expr, before.astimezone(tz)).get_next(datetime).astimezone(timezone.utc)


def due_window(expr, zone, first, cutoff):
    """Return latest due UTC instant, next cursor, and exact coalescing count."""
    tz, slots, interval = _calendar(expr, zone)
    iterator = croniter(expr, first.astimezone(tz))
    latest = first
    count = 1
    while True:
        local = iterator.get_next(datetime)
        instant = local.astimezone(timezone.utc)
        if instant > cutoff:
            return latest, instant, count
        # Preserve croniter's out-of-range errors at the datetime ceiling.
        if interval and cutoff.year < datetime.max.year:
            # A stored cursor can predate a cadence edit. Anchor on the first actual match.
            latest, future, matches = interval_window(instant, cutoff, interval)
            return latest, future, count + matches
        latest = instant
        count += 1
        if (cutoff - instant).days < 1 or len(slots) == 1:
            continue
        # On ordinary full days the hours x minutes expansion is exact. Skip
        # a day of slots in one step even after a multi-year outage. Traverse
        # clock-transition days normally, preserving both folds and gap rules.
        midnight = datetime.combine(local.date(), time(), tzinfo=tz)
        tomorrow = midnight + timedelta(days=1)
        if midnight.utcoffset() != tomorrow.utcoffset():
            continue
        slot = local.hour * 60 + local.minute
        count += len(slots) - bisect_left(slots, slot) - 1
        last = midnight + timedelta(minutes=slots[-1])
        latest = last.astimezone(timezone.utc)
        iterator = croniter(expr, last)
