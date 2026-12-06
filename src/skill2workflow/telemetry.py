"""Low-cardinality service metrics and allowlisted operational events."""

from __future__ import annotations

import json
import math
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Optional, TextIO

from .domain.inventory import DispatchCounts, RunCounts, WorkflowCounts
from .persistence.windows import read_snapshot, status_counts
from .state_layout import database_names, inspect_state_layout
from ._sqlite_access import sqlite_connection
from .storage import count_due_workflow_deadlines
from .service_routes import HTTP_ROUTE_LABELS as _ROUTES


TELEMETRY_EVENT_SCHEMA_VERSION = "skill2workflow-operational-event-0.1.0"
_SERVICE = "skill2workflow"
_LATENCY_BOUNDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 5)
_STATUS_CLASSES = ("2xx", "4xx", "5xx")
_LIFECYCLE_STATUSES = {"starting", "ready", "draining", "stopped"}
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


class RuntimeTelemetry:
    """Render aggregate runtime state in Prometheus text exposition format."""

    def __init__(
        self, state_dir: Path, monotonic: Callable[[], float] = time.monotonic, *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), backend=None,
    ):
        self.state_dir = Path(state_dir)
        self.backend = backend
        self._monotonic = monotonic
        self._now = now
        self._started_at = monotonic()
        self._last_deadline_sweep_at = self._started_at
        self._http_counts = Counter()
        self._latencies = {}
        # This is deliberately process-local and route-free.  The metrics
        # handler itself is excluded so a scrape reports the workload that was
        # already in flight when the scrape began rather than counting itself.
        self._inflight_requests = 0
        self._inflight_scheduler_dispatches = 0
        self._lock = threading.Lock()

    def observe_http(self, route: str, status_code: int) -> None:
        normalized_route = route if route in _ROUTES else "unknown"
        status_class = _status_class(status_code)
        with self._lock:
            self._http_counts[(normalized_route, status_class)] += 1

    def observe_latency(self, route: str, seconds: float):
        label = route if route in _ROUTES else "unknown"
        with self._lock:
            row = self._latencies.setdefault(label, [0] * (len(_LATENCY_BOUNDS) + 2))
            for index, threshold in enumerate(_LATENCY_BOUNDS):
                if seconds <= threshold:
                    row[index] += 1
            row[-2] += 1
            row[-1] += seconds

    def _histogram(self):
        name = "skill2workflow_http_request_duration_seconds"
        lines = [f"# HELP {name} HTTP latency by bounded route.", f"# TYPE {name} histogram"]
        with self._lock:
            rows = [(label, list(row)) for label, row in self._latencies.items()]
        for label, row in sorted(rows):
            for index, bound in enumerate((*_LATENCY_BOUNDS, "+Inf")):
                lines.append(f'{name}_bucket{{route="{label}",le="{bound}"}} {row[index]}')
            lines.append(f'{name}_count{{route="{label}"}} {row[-2]}')
            lines.append(f'{name}_sum{{route="{label}"}} {row[-1]:.9f}')
        return lines

    def begin_request(self, route: str) -> bool:
        """Track one admitted non-metrics request for live pressure telemetry."""

        if route == "metrics":
            return False
        with self._lock:
            self._inflight_requests += 1
        return True

    def end_request(self, tracked: bool) -> None:
        """Release one request previously admitted through :meth:`begin_request`."""

        if not tracked:
            return
        with self._lock:
            # A boolean token from begin_request prevents normal double
            # release.  Keep the guard fail-safe for embedding callers.
            if self._inflight_requests > 0:
                self._inflight_requests -= 1

    def inflight_requests(self) -> int:
        """Return the current fixed-cardinality in-flight request gauge."""

        with self._lock:
            return int(self._inflight_requests)

    def begin_scheduler_dispatch(self) -> bool:
        """Track one scheduler dispatch admitted before graceful shutdown."""

        with self._lock:
            self._inflight_scheduler_dispatches += 1
        return True

    def end_scheduler_dispatch(self, tracked: bool) -> None:
        """Release one scheduler dispatch previously admitted for telemetry."""

        if not tracked:
            return
        with self._lock:
            if self._inflight_scheduler_dispatches > 0:
                self._inflight_scheduler_dispatches -= 1

    def inflight_scheduler_dispatches(self) -> int:
        """Return the current in-process scheduler dispatch gauge."""

        with self._lock:
            return int(self._inflight_scheduler_dispatches)

    def observe_workflow_deadline_sweep_completed(self) -> None:
        """Record completion only after expiry and terminal audit repair succeed."""

        with self._lock:
            self._last_deadline_sweep_at = self._monotonic()

    def workflow_deadline_sweep_age_seconds(self) -> float:
        """Time since the last successful local sweep, or process startup."""

        with self._lock:
            return max(0.0, self._monotonic() - self._last_deadline_sweep_at)

    def aggregate(self, *, service_status: str, ready: bool, scheduler_lease_owned: bool) -> Dict[str, object]:
        """Return the fixed, value-free persisted aggregates used by snapshots.

        The live in-flight gauges are intentionally rendered separately so the
        versioned support-bundle aggregate contract remains stable.
        """

        return self._collect(service_status, ready, scheduler_lease_owned, deadlines=False)

    def _collect(self, service_status, ready, scheduler_lease_owned, *, deadlines):
        # A unified workspace has one read transaction for the whole scrape.
        # Old split workspaces have independent files, opened one at a time.
        files = (None,) if self.backend is not None else database_names(inspect_state_layout(self.state_dir))
        unified = len(files) == 1
        due = None
        for name in files:
            if name is None:
                source = self.backend.connection()
            else:
                source = sqlite_connection((self.state_dir / name).resolve(), mode="ro")
            with source as db, read_snapshot(db):
                if unified or name == "control.sqlite3":
                    workflows = status_counts(db, "workflow_versions", buckets=WorkflowCounts.model_fields)
                    audits = db.execute("select count(*) from audit_events").fetchone()[0]
                if unified or name == "runs.sqlite3":
                    runs = status_counts(db, "runs", buckets=RunCounts.model_fields)
                    if deadlines:
                        due = count_due_workflow_deadlines(db, self._now().isoformat())
                if unified or name == "scheduler.sqlite3":
                    dispatches = status_counts(db, "schedule_dispatches", buckets=DispatchCounts.model_fields)
                    schedules = db.execute("select count(*) from recurring_schedules").fetchone()[0]
        with self._lock:
            http_counts = dict(self._http_counts)

        lifecycle = service_status if service_status in _LIFECYCLE_STATUSES else "unknown"
        http_requests = {
            route: {
                status_class: int(http_counts.get((route, status_class), 0))
                for status_class in _STATUS_CLASSES
            }
            for route in _ROUTES
        }
        return {
            "service_status": lifecycle,
            "ready": bool(ready),
            "scheduler_lease_owned": bool(scheduler_lease_owned),
            "uptime_seconds": round(
                max(0.0, float(self._monotonic()) - float(self._started_at)), 3
            ),
            "workflow_status_counts": workflows,
            "run_status_counts": runs,
            "dispatch_status_counts": dispatches,
            "audit_event_count": int(audits),
            "recurring_schedule_count": int(schedules),
            "http_requests": http_requests,
            **({"due_deadlines": due} if deadlines else {}),
        }

    def render(self, *, service_status: str, ready: bool, scheduler_lease_owned: bool,
               recurring_dispatch_enabled: bool = True) -> str:
        counts = self._collect(service_status, ready, scheduler_lease_owned, deadlines=True)
        lines = []

        def gauge(key, description, value):
            name = "skill2workflow_" + key
            lines.extend((f"# HELP {name} {description}", f"# TYPE {name} gauge", f"{name} {value}"))

        gauge("service_ready", "Whether the service is ready to accept workflow traffic.", int(bool(ready)))
        gauge("scheduler_lease_owned", "Whether this process owns the scheduler lease.", int(bool(scheduler_lease_owned)))
        gauge("recurring_dispatch_enabled", "Whether this process is configured to dispatch recurring schedules.",
              int(bool(recurring_dispatch_enabled)))
        gauge("service_uptime_seconds", "Monotonic process uptime in seconds.", f"{counts['uptime_seconds']:.3f}")
        gauge("service_inflight_requests", "Number of admitted non-metrics requests currently in flight.",
              self.inflight_requests())
        gauge("scheduler_dispatch_inflight", "Number of admitted recurring scheduler dispatches currently in flight.",
              self.inflight_scheduler_dispatches())
        gauge("workflow_deadline_sweep_age_seconds", "Seconds since the last successful local deadline sweep or startup.",
              f"{self.workflow_deadline_sweep_age_seconds():.3f}")
        lines.extend(("# HELP skill2workflow_service_state Current service lifecycle state.",
                      "# TYPE skill2workflow_service_state gauge"))
        lines.extend(self._histogram())
        for status in ("starting", "ready", "draining", "stopped", "unknown"):
            lines.append(f'skill2workflow_service_state{{status="{status}"}} {int(status == counts["service_status"])}')
        if counts["due_deadlines"] is not None:
            gauge("workflow_deadline_due_runs", "Due waiting runs, capped at one sweep batch plus one.",
                  counts["due_deadlines"])
        lines.extend(self._status_metric("skill2workflow_workflows", counts["workflow_status_counts"]))
        lines.extend(self._status_metric("skill2workflow_runs", counts["run_status_counts"]))
        gauge("audit_events", "Persisted audit event count.", counts["audit_event_count"])
        gauge("recurring_schedules", "Persisted recurring schedule count.", counts["recurring_schedule_count"])
        lines.extend(self._status_metric("skill2workflow_schedule_dispatches", counts["dispatch_status_counts"]))
        lines.extend(("# HELP skill2workflow_http_requests_total HTTP requests by fixed route and status class.",
                      "# TYPE skill2workflow_http_requests_total counter"))
        http_requests = counts["http_requests"]
        for route in _ROUTES:
            for status_class in _STATUS_CLASSES:
                lines.append(
                    "skill2workflow_http_requests_total"
                    f'{{route="{route}",status_class="{status_class}"}} '
                    f"{http_requests[route][status_class]}"
                )
        return "\n".join(lines) + "\n"

    @staticmethod
    def _status_metric(name: str, counts):
        help_text = name.removeprefix("skill2workflow_").replace("_", " ").capitalize()
        lines = [f"# HELP {name} {help_text} by fixed status.", f"# TYPE {name} gauge"]
        lines.extend(f'{name}{{status="{status}"}} {count}' for status, count in counts.items())
        return lines


class OperationalEventLogger:
    """Write only fixed-shape, non-user-controlled operational NDJSON events."""

    def __init__(
        self,
        stream: Optional[TextIO] = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), backend=None,
    ):
        self.stream = stream if stream is not None else sys.stdout
        self._now = now
        self._lock = threading.Lock()

    def lifecycle(self, status: str) -> None:
        normalized = status if status in _LIFECYCLE_STATUSES else "unknown"
        self._write(
            {
                "schema_version": TELEMETRY_EVENT_SCHEMA_VERSION,
                "timestamp": self._timestamp(),
                "event_type": "service_lifecycle",
                "service": _SERVICE,
                "status": normalized,
            }
        )

    def request_completed(
        self, *, method: str, route: str, status_code: int, duration_ms: float
    ) -> None:
        normalized_method = method if method in _METHODS else "OTHER"
        normalized_route = route if route in _ROUTES else "unknown"
        normalized_status = (
            status_code
            if isinstance(status_code, int) and not isinstance(status_code, bool) and 100 <= status_code <= 599
            else 500
        )
        duration = float(duration_ms)
        normalized_duration = max(0, round(duration)) if math.isfinite(duration) else 0
        self._write(
            {
                "schema_version": TELEMETRY_EVENT_SCHEMA_VERSION,
                "timestamp": self._timestamp(),
                "event_type": "http_request_completed",
                "service": _SERVICE,
                "method": normalized_method,
                "route": normalized_route,
                "status_code": normalized_status,
                "status_class": _status_class(normalized_status),
                "duration_ms": normalized_duration,
            }
        )

    def _timestamp(self) -> str:
        value = self._now()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    def _write(self, event) -> None:
        line = json.dumps(event, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        with self._lock:
            self.stream.write(line + "\n")
            self.stream.flush()


def _status_class(status_code: int) -> str:
    try:
        value = int(status_code)
    except (TypeError, ValueError):
        return "5xx"
    if 200 <= value <= 299:
        return "2xx"
    if 400 <= value <= 499:
        return "4xx"
    return "5xx"
