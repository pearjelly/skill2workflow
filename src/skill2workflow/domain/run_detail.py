"""Versioned redacted run overlays and finite event tails."""
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator, with_config
from typing_extensions import NotRequired, TypeAliasType, TypedDict

from .api import APIModel
from .inventory import Count, RunRow
from .._deadlines import MAX_NODE_TIMEOUT_MS, MAX_WORKFLOW_TIMEOUT_MS

Execution = Literal["", "descriptive", "enforced"]


class Overlay(APIModel):
    node_id: str
    status: str
    current: bool
    event_count: Count
    latest_event_type: str
    result_status: str
    attempts: Count
    max_attempts: Count
    retry_count: Count
    recovered: bool
    connector_id: str
    connector_kind: str
    connector_status: str
    audit_event_count: Count
    has_error: bool


class ExecutionOverlay(Overlay):
    execution: Execution


class DetailedRun(RunRow):
    status: str
    created_at: str
    updated_at: str
    node_overlays: dict[str, Overlay]

    @model_validator(mode="after")
    def matching_node_ids(self):
        if any(key != overlay.node_id for key, overlay in self.node_overlays.items()):
            raise ValueError("inconsistent overlay identity")
        return self


class ExecutionRun(DetailedRun):
    approval_waiting_sequence: Annotated[int, Field(ge=1, le=10**9)] | None = None
    node_overlays: dict[str, ExecutionOverlay]


@with_config(ConfigDict(strict=True, extra="forbid"))
class DetailEvent(TypedDict):
    sequence: Count
    type: str
    has_error: bool
    node_id: NotRequired[str]
    timestamp: NotRequired[str]
    approved: NotRequired[bool]
    attempt: NotRequired[Count]
    max_attempts: NotRequired[Count]
    connector_id: NotRequired[str]
    connector_kind: NotRequired[str]
    connector_status: NotRequired[str]


class ExecutionEvent(DetailEvent):
    execution: NotRequired[Execution]
    branch_index: NotRequired[Count | None]


class EventWindow(APIModel):
    max_events: Annotated[int, Field(ge=1, le=50)]
    total: Count
    returned: Count
    truncated: bool


class RunDetail(APIModel):
    schema_version: Literal["skill2workflow-run-detail-0.1.0"]
    run: DetailedRun
    events: list[DetailEvent] = Field(max_length=50)
    window: EventWindow

    @model_validator(mode="after")
    def actual_event_window(self):
        size = len(self.events)
        window = self.window
        if (window.returned != size or size > min(window.max_events, window.total)
                or window.truncated != (size < window.total)):
            raise ValueError("inconsistent event window")
        return self


class ExecutionDetail(RunDetail):
    schema_version: Literal["skill2workflow-run-detail-0.2.0"]
    run: ExecutionRun
    events: list[ExecutionEvent] = Field(max_length=50)


EventSequence = TypeAliasType("EventSequence", Annotated[int, Field(ge=1, le=10**9)])
EventCursor = TypeAliasType("EventCursor", EventSequence | None)
ExecutionStatus = Literal["created", "running", "waiting", "completed", "failed", "cancelled", "interrupted"]


class EventHistoryWindow(APIModel):
    limit: Annotated[int, Field(ge=1, le=50)]
    before_sequence: EventCursor
    total: Annotated[int, Field(ge=0, le=10**9)]
    next_before_sequence: EventCursor


class RunEventPage(APIModel):
    schema_version: Literal["skill2workflow-run-event-page-0.1.0"]
    run_id: Annotated[str, Field(max_length=128)]
    run_status: ExecutionStatus
    events: list[DetailEvent] = Field(max_length=50)
    window: EventHistoryWindow

    @model_validator(mode="after")
    def check_sequences(self):
        window = self.window
        upper = window.total if window.before_sequence is None else window.before_sequence - 1
        size = min(upper, window.limit)
        first = upper - size + 1
        if (upper > window.total or len(self.events) != size
                or window.next_before_sequence != (first if first > 1 else None)):
            raise ValueError("inconsistent event window")
        for sequence, event in enumerate(self.events, first):
            if (event["sequence"] != sequence or not event["type"]
                    or any(isinstance(value, str) and len(value) > 256 for value in event.values())
                    or any(event.get(key, 0) > 10**9 for key in ("attempt", "max_attempts"))):
                raise ValueError("invalid event summary")
        return self


class WorkflowStop(APIModel):
    sequence: EventSequence
    code: Literal["workflow_timeout"]
    timeout_ms: Annotated[int, Field(ge=1, le=MAX_WORKFLOW_TIMEOUT_MS)]


class NodeStop(APIModel):
    sequence: EventSequence
    code: Literal["node_timeout", "execution_timeout"]
    timeout_ms: Annotated[int, Field(ge=1, le=MAX_NODE_TIMEOUT_MS)]


class VisitStop(APIModel):
    sequence: EventSequence
    code: Literal["execution_visit_limit"]
    visit_limit: EventSequence


class ExplainedEventPage(RunEventPage):
    model_config = ConfigDict(json_schema_extra={"if": {"properties": {"runtime_limit": {"type": "object"}}},
        "then": {"properties": {"run_status": {"const": "failed"}, "events": {"minItems": 1}}}})
    schema_version: Literal["skill2workflow-run-event-page-0.2.0"]
    runtime_limit: WorkflowStop | NodeStop | VisitStop | None

    @model_validator(mode="after")
    def check_stop(self):
        reason = self.runtime_limit
        if reason is not None:
            last = self.events[-1] if self.events else {}
            if (self.run_status != "failed" or reason.sequence != self.window.total or last.get("sequence") != reason.sequence
                    or last.get("type") != "run_failed" or not last.get("has_error")
                    or isinstance(reason, VisitStop) and reason.visit_limit >= reason.sequence):
                raise ValueError("inconsistent runtime stop")
        return self


class ApprovalOutcome(APIModel):
    model_config = ConfigDict(json_schema_extra={"if": {"properties": {"status": {"const": "unconfirmed"}}},
        "then": {"properties": {"decision_event_sequence": {"type": "null"}, "recorded_approved": {"type": "null"}}},
        "else": {"properties": {"decision_event_sequence": {"type": "integer"}, "recorded_approved": {"type": "boolean"}}}})
    schema_version: Literal["skill2workflow-approval-outcome-0.1.0"]
    status: Literal["recorded", "different_decision", "unconfirmed"]
    run_id: Annotated[str, Field(pattern=r"^run_[A-Za-z0-9_-]{1,123}$")]
    waiting_event_sequence: EventSequence
    decision_event_sequence: Annotated[int, Field(ge=2, le=10**9 + 1)] | None
    recorded_approved: bool | None

    @model_validator(mode="after")
    def check_decision(self):
        recorded = self.status != "unconfirmed"
        if recorded != (self.recorded_approved is not None) or self.decision_event_sequence != (
                self.waiting_event_sequence + 1 if recorded else None):
            raise ValueError("inconsistent approval evidence")
        return self


ReviewReference = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]


class TriggerRunReview(APIModel):
    schema_version: Literal["skill2workflow-trigger-run-review-0.1.0"]
    run_id: Annotated[str, Field(pattern=r"^run_[A-Za-z0-9_-]{1,124}$")]
    workflow_id: ReviewReference
    workflow_version: ReviewReference
    run_status: ExecutionStatus


class DispatchRunReview(APIModel):
    schema_version: Literal["skill2workflow-recurring-dispatch-run-review-0.1.0"]
    dispatch_id: Annotated[str, Field(min_length=1, max_length=128)]
    run: TriggerRunReview


MODELS = (RunDetail, ExecutionDetail, RunEventPage, ExplainedEventPage, ApprovalOutcome, TriggerRunReview, DispatchRunReview)
