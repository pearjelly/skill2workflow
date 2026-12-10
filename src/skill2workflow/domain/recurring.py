"""Authoring fields and versioned input contracts for durable recurring schedules."""
from functools import lru_cache
from typing import Annotated, Any, Literal, get_type_hints

from pydantic import AfterValidator, BeforeValidator, ConfigDict, Field, TypeAdapter, ValidationError, WrapValidator, with_config
from typing_extensions import NotRequired, TypedDict

from .api import RequestFields
from ..triggers import MAX_IDEMPOTENCY_KEY_BYTES

INTERVAL_VERSION = "skill2workflow-schedule-0.2.0"
CALENDAR_VERSION = "skill2workflow-schedule-0.3.0"
MAX_PREFIX = MAX_IDEMPOTENCY_KEY_BYTES - len(":2000-01-01T00:00:00+00:00")
# A one-shot's 1 MiB input limit leaves room for definition metadata and JSON encoding.
MAX_SCHEDULE_FILE_BYTES = 2 * 1024 * 1024
KEY_PATTERN = "^[A-Za-z0-9_.:-]+$"
DEFAULT_KEY = [{"if": {"properties": {"trigger": {"not": {"required": ["idempotency_key_prefix"]}}}},
                "then": {"properties": {"schedule": {"properties": {"id": {"maxLength": MAX_PREFIX,
                                                                           "pattern": "^[A-Za-z0-9_.-]+$"}}}}}}]

def _required_text(value):
    if value is None or not str(value).strip():
        raise ValueError("text is required")
    return str(value)


def _schedule_identifier(value):
    if any(not (char.isalnum() or char in "-_.") for char in value):
        raise ValueError("invalid schedule ID")
    return value


Text = Annotated[str, Field(min_length=1), BeforeValidator(_required_text)]
Identifier = Annotated[str, Field(min_length=1, pattern=r"^(?:[A-Za-z0-9_.-]|[^\x00-\x7f])+$"), AfterValidator(_schedule_identifier)]
Interval = Annotated[int, Field(ge=1, le=31536000)]
MissedRunPolicy = Literal["latest", "skip"]
Jitter = Annotated[int, Field(ge=0, le=59)]
Concurrency = Literal["allow", "forbid", "replace"]
Expression = Annotated[str, Field(min_length=1, max_length=256)]
Timezone = Annotated[str, Field(min_length=1, max_length=128)]
KeyPrefix = Annotated[str, Field(pattern=KEY_PATTERN, min_length=1, max_length=MAX_PREFIX)]


class ScheduleFields(RequestFields):
    # Non-ASCII alphanumeric identifiers are admitted with an explicit ASCII trigger prefix.
    id: Identifier
    workflow_id: Text
    version: Text
    starts_at: Annotated[Text, Field(json_schema_extra={"format": "date-time"})]
    missed_run_policy: MissedRunPolicy
    enabled: NotRequired[bool]


class IntervalFields(ScheduleFields):
    interval_seconds: Interval


class CalendarFields(ScheduleFields):
    cron: Expression
    timezone: Timezone
    jitter_seconds: NotRequired[Jitter]
    concurrency_policy: NotRequired[Concurrency]


class ScheduleTrigger(RequestFields):
    idempotency_key_prefix: NotRequired[KeyPrefix]
    input: NotRequired[dict[str, Any]]


@with_config(ConfigDict(strict=True, extra="forbid", json_schema_extra={"allOf": DEFAULT_KEY}))
class IntervalDefinition(RequestFields):
    schema_version: Literal[INTERVAL_VERSION]
    schedule: IntervalFields
    trigger: ScheduleTrigger


@with_config(ConfigDict(strict=True, extra="forbid", json_schema_extra={"allOf": DEFAULT_KEY}))
class CalendarDefinition(RequestFields):
    schema_version: Literal[CALENDAR_VERSION]
    schedule: CalendarFields
    trigger: ScheduleTrigger


def _author_definition(raw, _handler, info):
    if not isinstance(raw, dict):
        raise ValueError("schedule definition must be a JSON object")
    if not (info.context or {}).get("schedule_envelope"):
        from ..schedules import normalize_recurring_schedule_definition
        normalize_recurring_schedule_definition(raw)
    return raw


def _patch_fields(raw, handler, info):
    if not isinstance(raw, dict):
        raise ValueError("schedule patch must be an object")
    if (info.context or {}).get("schedule_envelope"):
        return raw
    if not raw:
        raise ValueError("schedule patch requires a field")
    return handler(raw)


# PUT and POST carry full author definitions. PATCH cannot supply a new ID or trigger.
ScheduleDefinition = Annotated[IntervalDefinition | CalendarDefinition,
                               Field(discriminator="schema_version"), WrapValidator(_author_definition)]
EDITABLE = {**get_type_hints(IntervalFields, include_extras=True), **get_type_hints(CalendarFields, include_extras=True)}
del EDITABLE["id"]
PatchFields = with_config(ConfigDict(strict=True, extra="forbid", json_schema_extra={"minProperties": 1}))(
    TypedDict("PatchFields", EDITABLE, total=False)
)
SchedulePatch = Annotated[PatchFields, WrapValidator(_patch_fields)]


@lru_cache(maxsize=None)
def _field_adapter(field):
    return TypeAdapter(field)


def checked_field(field, value, message):
    try:
        return _field_adapter(field).validate_python(value, strict=True)
    except ValidationError:
        raise ValueError(message) from None


def valid_field(field, value):
    try:
        _field_adapter(field).validate_python(value, strict=True)
    except ValidationError:
        return False
    return True
