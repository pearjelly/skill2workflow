"""Live control snapshot totals and their bounded row windows."""
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .api import APIModel
from .inventory import Count


class SnapshotSummary(APIModel):
    workflow_count: Count
    run_count: Count
    audit_event_count: Count
    connector_count: Count
    status_counts: dict[str, Count]
    run_status_counts: dict[str, Count]

    @model_validator(mode="after")
    def status_totals(self):
        if sum(self.status_counts.values()) != self.workflow_count or sum(self.run_status_counts.values()) != self.run_count:
            raise ValueError("inconsistent snapshot totals")
        return self


class WindowStats(APIModel):
    total: Count
    returned: Count
    truncated: bool


class SnapshotWindow(APIModel):
    max_items: Annotated[int, Field(ge=1)]
    workflows: WindowStats
    runs: WindowStats
    audit_events: WindowStats
    connectors: WindowStats
    version_comparisons: WindowStats


class LiveSnapshot(APIModel):
    schema_version: Literal["skill2workflow-control-snapshot-0.1.0"]
    summary: SnapshotSummary
    workflows: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    audit_events: list[dict[str, Any]]
    connectors: list[dict[str, Any]]
    version_comparisons: list[dict[str, Any]]
    operator_insights: dict[str, Any]
    window: SnapshotWindow

    @model_validator(mode="after")
    def visible_rows(self):
        totals = {"workflows": self.summary.workflow_count, "runs": self.summary.run_count,
                  "audit_events": self.summary.audit_event_count, "connectors": self.summary.connector_count}
        for name in (*totals, "version_comparisons"):
            window = getattr(self.window, name)
            size = len(getattr(self, name))
            if (window.returned != size or size > min(window.total, self.window.max_items)
                    or window.truncated != (size < window.total) or window.total != totals.get(name, window.total)):
                raise ValueError("inconsistent snapshot window")
        return self
