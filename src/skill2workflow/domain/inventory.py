"""Redacted discovery responses shared by the Python client and OpenAPI."""
from typing import Annotated, ClassVar, Generic, Literal, TypeVar

from pydantic import Field, model_validator

from .api import APIModel
from ..scheduler import DispatchStatus as DispatchStatus, valid_cadence
from .._json_values import SHA256_PATTERN
from ..models import ExecutionStatus, LOCAL_RUN_ID_PATTERN


Count = Annotated[int, Field(ge=0)]
PageSize = Annotated[int, Field(ge=1, le=100)]
Returned = Annotated[int, Field(ge=0, le=100)]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Nonempty = Annotated[str, Field(min_length=1)]
Text128 = Annotated[str, Field(max_length=128)]
Digest = Annotated[str, Field(pattern=SHA256_PATTERN)]
LocalRunId = Annotated[str, Field(pattern=LOCAL_RUN_ID_PATTERN)]
RunStatus = Literal[ExecutionStatus, "other"]


class CountWindow(APIModel):
    max_items: PageSize
    returned: Returned

    def check(self, size, total):
        if self.returned != size or size > min(self.max_items, total):
            raise ValueError("inconsistent returned count")


class TruncatedWindow(CountWindow):
    truncated: bool

    def check(self, size, total):
        super().check(size, total)
        if self.truncated != (size < total):
            raise ValueError("inconsistent truncation")


class ListWindow(TruncatedWindow):
    total: Count


class CursorWindow(CountWindow):
    total: Count
    has_more: bool
    next_cursor: Annotated[str, Field(max_length=512)]

    def check(self, size, total):
        super().check(size, total)
        if self.has_more != bool(self.next_cursor):
            raise ValueError("inconsistent cursor")


class BackupCursorWindow(CursorWindow):
    next_cursor: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]*$", max_length=512)]


class RunCursorWindow(CountWindow):
    total: Count
    has_more: bool
    next_cursor: Annotated[str, Field(max_length=512)] | None

    def check(self, size, total):
        super().check(size, total)
        # The total covers every match, including rows before the request cursor.
        if (self.has_more and size >= total) or self.has_more != (self.next_cursor is not None):
            raise ValueError("inconsistent run pagination")


class AuditWindow(CountWindow):
    total: Count
    truncated: bool
    next_cursor: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]*$", max_length=128)]

    def check(self, size, total):
        super().check(size, total)
        if self.truncated != bool(self.next_cursor):
            raise ValueError("inconsistent audit cursor")


class RunCounts(APIModel):
    created: Count
    running: Count
    waiting: Count
    completed: Count
    failed: Count
    cancelled: Count
    interrupted: Count
    other: Count


class ScheduleCounts(APIModel):
    active: Count
    disabled: Count
    other: Count


class DispatchCounts(APIModel):
    claimed: Count
    completed: Count
    failed: Count
    skipped: Count
    uncertain: Count
    other: Count


class WorkflowCounts(APIModel):
    published: Count
    deprecated: Count
    other: Count


Counts = TypeVar("Counts", bound=APIModel)


class StatusSummary(APIModel, Generic[Counts]):
    total: Count
    status_counts: Counts

    @model_validator(mode="after")
    def check_total(self):
        if sum(self.status_counts.model_dump().values()) != self.total:
            raise ValueError("inconsistent status counts")
        return self


class Inventory(APIModel):
    collection: ClassVar[str]

    @model_validator(mode="after")
    def check_window(self):
        total = self.window.total if hasattr(self.window, "total") else self.total
        expected = self.summary.total if hasattr(self, "summary") else getattr(self, "total", total)
        if total != expected:
            raise ValueError("inconsistent window total")
        rows = getattr(self, self.collection)
        self.window.check(len(rows), total)
        filters = getattr(self, "filters", None)
        if filters is not None:
            expected = {("type" if field == "event_type" else field): value
                        for field, value in filters.model_dump().items() if value}
            if any(getattr(row, field) != value for row in rows for field, value in expected.items()):
                raise ValueError("record does not match the page filters")
        return self


class RunRow(APIModel):
    run_id: Annotated[str, Field(pattern=r"^run_[A-Za-z0-9_-]{1,124}$", max_length=128)]
    workflow_id: str
    workflow_version: str
    status: RunStatus
    current_node: str
    event_count: Count
    node_result_count: Count


class RunFilters(APIModel):
    status: str
    workflow_id: str


class RunList(Inventory):
    schema_version: Literal["skill2workflow-run-list-0.1.0"]
    summary: StatusSummary[RunCounts]
    collection = "runs"
    runs: list[RunRow] = Field(max_length=100)
    window: ListWindow


class RunPage(RunList):
    schema_version: Literal["skill2workflow-run-list-0.2.0"]
    filters: RunFilters
    window: RunCursorWindow


class AuditFilters(APIModel):
    workflow_id: Text128
    workflow_version: Text128
    run_id: Text128
    event_type: Annotated[str, Field(max_length=64)]


class AuditEvent(APIModel):
    sequence: Annotated[int, Field(ge=1)]
    type: Annotated[str, Field(min_length=1, max_length=64)]
    run_id: Text128
    workflow_id: Text128
    workflow_version: Text128
    timestamp: Annotated[str, Field(max_length=256)]
    node_id: Text128
    connector_id: Text128
    connector_kind: Text128
    connector_status: Text128
    attempt: Count
    max_attempts: Count
    next_attempt: Count
    backoff_ms: Count
    approved: bool
    has_error: bool


class AuditEventList(Inventory):
    schema_version: Literal["skill2workflow-audit-event-list-0.1.0"]
    filters: AuditFilters
    collection = "events"
    events: list[AuditEvent] = Field(max_length=100)
    window: AuditWindow


class WorkflowVersion(APIModel):
    workflow_id: Nonempty
    version: Nonempty
    status: Literal["published", "deprecated", "other"]
    aliases: list[Nonempty] = Field(max_length=16)
    checksum: Digest


class WorkflowInventory(Inventory):
    schema_version: Literal["skill2workflow-workflow-inventory-0.1.0"]
    summary: StatusSummary[WorkflowCounts]
    collection = "versions"
    versions: list[WorkflowVersion] = Field(max_length=100)
    window: ListWindow


class Backup(APIModel):
    status: Literal["valid", "invalid"]
    created_at: str
    state_layout_version: Literal["", "skill2workflow-sqlite-layout-legacy-unversioned",
                                  "skill2workflow-sqlite-layout-0.1.0", "skill2workflow-sqlite-layout-0.2.0"]
    workflow_artifact_count: Count
    file_count: Count
    total_bytes: Count


MAX_REMOTE_BACKUP_INVENTORY_ITEMS = 100
MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS = MAX_REMOTE_BACKUP_INVENTORY_ITEMS


class BackupInventory(Inventory):
    schema_version: Literal["skill2workflow-remote-backup-inventory-0.1.0"]
    status: Literal["ok"]
    total: Count
    collection = "backups"
    backups: list[Backup] = Field(max_length=MAX_REMOTE_BACKUP_INVENTORY_ITEMS)
    window: TruncatedWindow


class BackupPage(BackupInventory):
    schema_version: Literal["skill2workflow-remote-backup-inventory-page-0.1.0"]
    window: BackupCursorWindow


class ScheduleRow(APIModel):
    schedule_id: Nonempty
    workflow_id: str
    workflow_version: str
    status: Literal["active", "disabled", "other"]
    enabled: bool
    starts_at: str
    next_run_at: str
    interval_seconds: Annotated[int, Field(ge=0, le=31536000)]
    missed_run_policy: Literal["latest", "skip"]
    last_scheduled_for: str
    last_run_id: str
    last_trigger_id: str


class Calendar(APIModel):
    cron: Annotated[str, Field(min_length=1, max_length=256)]
    timezone: Identifier
    jitter_seconds: Annotated[int, Field(ge=0, le=59)]
    concurrency_policy: Literal["allow", "forbid", "replace"]

    @model_validator(mode="after")
    def check_calendar(self):
        if not valid_cadence(self.model_dump()):
            raise ValueError("invalid calendar")
        return self


class CalendarSchedule(ScheduleRow, Calendar):
    interval_seconds: Annotated[int, Field(ge=0, le=0)]


class IntervalSchedule(ScheduleRow):
    interval_seconds: Annotated[int, Field(ge=1, le=31536000)]


class ScheduleList(Inventory):
    schema_version: Literal["skill2workflow-recurring-schedule-list-0.1.0"]
    summary: StatusSummary[ScheduleCounts]
    collection = "schedules"
    schedules: list[CalendarSchedule | IntervalSchedule] = Field(max_length=100)
    window: ListWindow


class Dispatch(APIModel):
    dispatch_id: Identifier
    schedule_id: Identifier
    scheduled_for: str
    status: DispatchStatus
    coalesced_occurrences: Count
    run_id: str
    trigger_id: str
    error_type: Annotated[str, Field(max_length=64)]
    completed_at: str


class DispatchList(Inventory):
    schema_version: Literal["skill2workflow-recurring-schedule-dispatch-list-0.1.0"]
    schedule_id: str
    summary: StatusSummary[DispatchCounts]
    collection = "dispatches"
    dispatches: list[Dispatch] = Field(max_length=100)
    window: ListWindow

    @model_validator(mode="after")
    def check_schedule(self):
        if self.schedule_id and any(row.schedule_id != self.schedule_id for row in self.dispatches):
            raise ValueError("unexpected dispatch schedule")
        return self


class DispatchPage(DispatchList):
    schema_version: Literal["skill2workflow-recurring-schedule-dispatch-page-0.1.0"]
    window: CursorWindow


MODELS = (RunList, RunPage, AuditEventList, WorkflowInventory, BackupInventory, BackupPage,
          ScheduleList, DispatchList, DispatchPage)
