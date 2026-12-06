"""Published revision and recurring schedule receipts."""
from typing import Annotated, Literal

from typing_extensions import TypeAliasType

from pydantic import AfterValidator, ConfigDict, Field, model_validator

from .api import APIModel
from .inventory import Calendar, Digest, Identifier, Nonempty
from ..scheduler import valid_cadence
from ..schedules import _RECURRING_REVISION, _RECURRING_UPDATE_OPERATION, _safe_schedule_id, _normalize_aware_timestamp


def ordered_unique(items):
    if items != sorted(set(items)):
        raise ValueError("expected sorted unique values")
    return items


OrderedNames = Annotated[list[Nonempty], AfterValidator(ordered_unique), Field(json_schema_extra={"uniqueItems": True})]


class PublishedRevision(APIModel):
    schema_version: Literal["skill2workflow-workflow-release-0.1.0"]
    workflow_id: Nonempty
    version: Nonempty
    status: Literal["published"]
    checksum: Digest


class WorkflowPromotion(PublishedRevision):
    schema_version: Literal["skill2workflow-workflow-promotion-0.1.0"]
    alias: Nonempty
    status: Literal["promoted"]


class WorkflowDeprecation(PublishedRevision):
    schema_version: Literal["skill2workflow-workflow-deprecation-0.1.0"]
    status: Literal["deprecated"]


class ComparedRevision(APIModel):
    version: Nonempty
    status: Literal["published", "deprecated"]
    checksum: Digest
    aliases: OrderedNames


class ItemChanges(APIModel):
    added: OrderedNames
    removed: OrderedNames
    changed: OrderedNames


class StructuralChanges(APIModel):
    sections: list[Literal["workflow", "entry", "input_schema", "policies", "nodes", "edges", "other"]]
    workflow_changed: bool
    entry_changed: bool
    input_schema_changed: bool
    policies_changed: bool
    other_changed: bool
    nodes: ItemChanges
    edges: ItemChanges

    @model_validator(mode="after")
    def check_sections(self):
        if len(self.sections) != len(set(self.sections)):
            raise ValueError("duplicate section")
        return self


class WorkflowDiff(APIModel):
    schema_version: Literal["skill2workflow-workflow-diff-0.1.0"]
    workflow_id: Nonempty
    before: ComparedRevision = Field(alias="from")
    to: ComparedRevision
    changed: bool
    changes: StructuralChanges


class ScheduleAction(APIModel):
    schema_version: Literal["skill2workflow-recurring-schedule-action-0.1.0"]
    schedule_id: Identifier
    status: Literal["active", "disabled"]
    enabled: bool
    changed: bool


class ScheduleDelete(APIModel):
    schema_version: Literal["skill2workflow-recurring-schedule-delete-0.1.0"]
    schedule_id: Identifier
    deleted: bool


class DispatchReview(APIModel):
    schema_version: Literal["skill2workflow-recurring-schedule-dispatch-review-0.1.0"]
    dispatch_id: Identifier
    schedule_id: Identifier
    scheduled_for: Nonempty
    status: Literal["uncertain"]
    expected_completed_at: Nonempty
    outcome: Literal["effect_confirmed", "effect_not_observed", "no_conclusion"]
    reviewed_at: Nonempty
    changed: bool


_calendar = Calendar.model_json_schema()["properties"]


class ScheduleMutation(APIModel):
    model_config = ConfigDict(json_schema_extra={
        "dependentRequired": {key: sorted(_calendar.keys() - {key}) for key in _calendar},
        "allOf": [{"if": {"required": ["cron"]},
                   "then": {"properties": {"interval_seconds": {"const": 0}, **_calendar}},
                   "else": {"properties": {"interval_seconds": {"minimum": 1}}}}],
    })
    schedule_id: Identifier
    workflow_id: Nonempty
    workflow_version: Nonempty
    status: Literal["active", "disabled"]
    enabled: bool
    starts_at: Nonempty
    next_run_at: Nonempty
    interval_seconds: Annotated[int, Field(ge=0, le=31536000)]
    missed_run_policy: Literal["latest", "skip"]
    cron: str | None = None
    timezone: str | None = None
    jitter_seconds: int | None = None
    concurrency_policy: Literal["allow", "forbid", "replace"] | None = None

    @model_validator(mode="after")
    def check_cadence(self):
        if (self.status == "active") != self.enabled or not valid_cadence(self.model_dump(exclude_unset=True)):
            raise ValueError("unexpected schedule status or cadence")
        return self


class ScheduleCreate(ScheduleMutation):
    schema_version: Literal["skill2workflow-recurring-schedule-create-0.1.0"]
    created: bool


class ScheduleUpdate(ScheduleMutation):
    schema_version: Literal["skill2workflow-recurring-schedule-update-0.1.0"]
    changed: bool


class SchedulePatch(ScheduleUpdate):
    schema_version: Literal["skill2workflow-recurring-schedule-patch-0.1.0"]


def _canonical_timestamp(value):
    try:
        if _normalize_aware_timestamp(value, "timestamp") == value:
            return value
    except OverflowError:
        pass
    raise ValueError("expected a UTC timestamp with second precision")


ScheduleRevisionToken = TypeAliasType("ScheduleRevisionToken", Annotated[str, Field(min_length=41, max_length=41,
    pattern="^" + _RECURRING_REVISION.pattern + "$")])
ScheduleOperationToken = Annotated[str, Field(min_length=40, max_length=40, pattern="^" + _RECURRING_UPDATE_OPERATION.pattern + "$")]
ScheduleIdentifier = Annotated[Identifier, AfterValidator(_safe_schedule_id)]
ScheduleTimestamp = Annotated[str, Field(min_length=25, max_length=25, json_schema_extra={"format": "date-time"}),
                              AfterValidator(_canonical_timestamp)]
WorkflowLabel = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f\x7f]+$")]


class ScheduleEditState(ScheduleMutation):
    schema_version: Literal["skill2workflow-recurring-schedule-edit-state-0.1.0"]
    schedule_id: ScheduleIdentifier
    workflow_id: WorkflowLabel
    workflow_version: WorkflowLabel
    starts_at: ScheduleTimestamp
    next_run_at: ScheduleTimestamp
    revision: ScheduleRevisionToken

    def preconditions(self):
        return {"expected_next_run_at": self.next_run_at, "expected_revision": self.revision}


class ScheduleUpdateReceipt(APIModel):
    schema_version: Literal["skill2workflow-recurring-schedule-update-receipt-0.1.0"]
    operation_id: ScheduleOperationToken
    schedule_id: ScheduleIdentifier
    previous_revision: ScheduleRevisionToken
    revision: ScheduleRevisionToken
    changed: bool
    committed_at: ScheduleTimestamp

    @model_validator(mode="after")
    def check_change(self):
        if self.changed != (self.previous_revision != self.revision):
            raise ValueError("inconsistent schedule revisions")
        return self


MODELS = (PublishedRevision, WorkflowPromotion, WorkflowDeprecation, WorkflowDiff, ScheduleAction, ScheduleDelete,
          ScheduleCreate, ScheduleUpdate, SchedulePatch, DispatchReview, ScheduleEditState, ScheduleUpdateReceipt)
