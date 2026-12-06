"""Bounded run/audit reconciliation reports and cursor ordering."""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .api import APIModel
from .inventory import Count, Identifier
from ..control_plane import MAX_RUN_AUDIT_PAGE_ITEMS, MAX_RUN_AUDIT_REPORT_RUNS, MAX_RUN_AUDIT_REPORT_TYPES, run_audit_page_cursor

AuditStatus = Literal["clean", "attention"]
Kinds = ("missing", "duplicate", "unexpected")


class AuditDifference(APIModel):
    type: Identifier
    count: Annotated[int, Field(ge=1)]


Differences = Annotated[list[AuditDifference], Field(max_length=MAX_RUN_AUDIT_REPORT_TYPES)]


class AuditedRun(APIModel):
    run_id: Annotated[str, Field(pattern=r"^run_[\w-]{1,124}$", max_length=128)]
    workflow_id: Annotated[str, Field(min_length=1, max_length=256)]
    workflow_version: Identifier
    run_status: Annotated[str, Field(min_length=1, max_length=32)]
    status: AuditStatus
    expected_event_count: Count
    observed_event_count: Count
    missing: Differences
    duplicate: Differences
    unexpected: Differences


class AuditTotals(APIModel):
    checked_runs: Annotated[int, Field(ge=0, le=MAX_RUN_AUDIT_REPORT_RUNS)]
    attention_runs: Count
    missing_events: Count
    duplicate_events: Count
    unexpected_events: Count


class FullAuditTotals(AuditTotals):
    run_count: Count
    truncated: bool

    @model_validator(mode="after")
    def bounded_scan(self):
        if self.checked_runs > self.run_count:
            raise ValueError("inconsistent checked count")
        return self


class RunAuditSummary(APIModel):
    schema_version: Literal["skill2workflow-run-audit-summary-0.1.0"]
    status: AuditStatus
    summary: FullAuditTotals

    @model_validator(mode="after")
    def check_totals(self):
        count = self.summary
        differences = count.missing_events + count.duplicate_events + count.unexpected_events
        if (count.checked_runs != min(count.run_count, MAX_RUN_AUDIT_REPORT_RUNS)
                or count.truncated != (count.checked_runs < count.run_count)
                or count.attention_runs > min(count.checked_runs, differences)
                or bool(count.attention_runs) != bool(differences)
                or self.status != ("attention" if count.attention_runs or count.truncated else "clean")):
            raise ValueError("inconsistent audit summary")
        return self


class RunAuditReport(APIModel):
    schema_version: Literal["skill2workflow-run-audit-report-0.1.0"]
    status: AuditStatus
    summary: FullAuditTotals
    runs: list[AuditedRun] = Field(max_length=MAX_RUN_AUDIT_REPORT_RUNS)

    @model_validator(mode="after")
    def count_rows(self):
        if self.summary.checked_runs != len(self.runs):
            raise ValueError("inconsistent audit report")
        return self


class AuditPageWindow(APIModel):
    max_items: Annotated[int, Field(ge=1, le=MAX_RUN_AUDIT_PAGE_ITEMS)]
    has_more: bool
    next_cursor: Annotated[str, Field(pattern=r"^audit1_run_[A-Za-z0-9_-]{1,124}$", max_length=135)] | None


class RunAuditPage(APIModel):
    schema_version: Literal["skill2workflow-run-audit-page-0.1.0"]
    status: AuditStatus
    summary: AuditTotals
    runs: list[AuditedRun] = Field(max_length=MAX_RUN_AUDIT_PAGE_ITEMS)
    window: AuditPageWindow

    @model_validator(mode="after")
    def check_page(self):
        ids = [run.run_id for run in self.runs]
        cursors = [run_audit_page_cursor(run_id) for run_id in ids]
        if (ids != sorted(set(ids)) or len(ids) > self.window.max_items
                or self.window.has_more and not cursors
                or self.window.next_cursor != (cursors[-1] if self.window.has_more and cursors else None)):
            raise ValueError("inconsistent audit page cursor")
        attention = 0
        for run in self.runs:
            differences = bool(run.missing or run.duplicate or run.unexpected)
            if ((run.status == "attention") != differences
                    or (not differences and run.expected_event_count != run.observed_event_count)):
                raise ValueError("inconsistent run audit status")
            attention += differences
        if (self.summary.checked_runs != len(ids) or self.summary.attention_runs != attention
                or (self.status == "attention") != bool(attention)):
            raise ValueError("inconsistent audit page totals")
        for kind in Kinds:
            rows = [getattr(run, kind) for run in self.runs]
            visible = sum(item.count for row in rows for item in row)
            total = getattr(self.summary, kind + "_events")
            if total < visible or (total > visible and all(len(row) < MAX_RUN_AUDIT_REPORT_TYPES for row in rows)):
                raise ValueError("inconsistent audit difference totals")
        return self


MODELS = (RunAuditReport, RunAuditSummary, RunAuditPage)
