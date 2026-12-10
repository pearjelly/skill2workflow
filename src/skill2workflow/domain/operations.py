"""Operator-facing metadata and redacted readiness contracts."""
from typing import Annotated, Literal, get_args

from pydantic import Field, model_validator

from .api import APIModel
from .inventory import Count, Digest, DispatchCounts, Nonempty, RunCounts, RunList, WorkflowCounts
from ..state_layout import VersionedLayout as Layout


ServiceStatus = Literal["starting", "ready", "draining", "stopped"]
ArtifactIssueType = Literal["missing", "unsafe_reference", "unsafe_artifact", "invalid_json",
                            "oversized", "checksum_mismatch", "orphaned"]


class ArtifactCounts(APIModel):
    registry_records: Count
    referenced_artifacts: Count
    filesystem_artifacts: Count
    healthy: Count
    issue_count: Count
    missing: Count
    unsafe_reference: Count
    unsafe_artifact: Count
    invalid_json: Count
    oversized: Count
    checksum_mismatch: Count
    orphaned: Count
    truncated: bool


class ArtifactIssue(APIModel):
    kind: ArtifactIssueType
    artifact: Annotated[str, Field(max_length=1024)]
    workflow_id: Annotated[str, Field(max_length=256)] | None = None
    version: Annotated[str, Field(max_length=128)] | None = None

    @model_validator(mode="after")
    def check_identity(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("unexpected null artifact identity")
        return self


class ArtifactReport(APIModel):
    schema_version: Literal["skill2workflow-workflow-artifact-report-0.1.0"]
    status: Literal["clean", "attention"]
    summary: ArtifactCounts
    issues: list[ArtifactIssue] = Field(max_length=64)

    @model_validator(mode="after")
    def check_counts(self):
        total = sum(getattr(self.summary, kind) for kind in get_args(ArtifactIssueType))
        if total != self.summary.issue_count or (self.status == "clean") != (total == 0):
            raise ValueError("inconsistent artifact count")
        if self.summary.truncated != (len(self.issues) < total) or len(self.issues) > total:
            raise ValueError("inconsistent artifact window")
        return self


class LeaseReadiness(APIModel):
    status: Literal["ready", "blocked"]
    storage: Literal["sqlite"]
    active_scheduler_lease: bool
    blocking_reasons: list[Literal["active_scheduler_lease"]] = Field(max_length=1)

    @model_validator(mode="after")
    def check_lease(self):
        blocked = self.active_scheduler_lease and self.storage == "sqlite"
        if (self.status == "blocked") != blocked or bool(self.blocking_reasons) != blocked:
            raise ValueError("inconsistent lease status")
        return self


class BackupReadiness(LeaseReadiness):
    schema_version: Literal["skill2workflow-backup-readiness-0.1.0"]
    state_layout_version: Layout | Literal["skill2workflow-sqlite-layout-legacy-unversioned"]
    database_count: Count
    workflow_artifact_count: Count
    scheduler_database_synthesized: bool
    backup_allowed: bool

    @model_validator(mode="after")
    def check_readiness(self):
        from ..state_layout import database_names
        if self.database_count != len(database_names(self.state_layout_version)) or self.backup_allowed == self.active_scheduler_lease:
            raise ValueError("inconsistent backup readiness")
        return self


class EligibleCounts(APIModel):
    terminal_runs: Count | None
    run_events: Count | None
    run_cancellations: Count | None
    run_executions: Count | None
    run_audit_events: Count | None
    terminal_dispatches: Count | None


class PreservedCounts(APIModel):
    nonterminal_runs: Count | None
    claimed_dispatches: Count | None


class RetentionReadiness(LeaseReadiness):
    schema_version: Literal["skill2workflow-retention-readiness-0.1.0"]
    storage: Literal["sqlite", "postgres"]
    state_layout_version: Layout | Literal["skill2workflow-postgres-layout-0.2.0"]
    plan_available: bool
    policy_sha256: Digest
    delete_before: Nonempty
    eligible: EligibleCounts
    preserved: PreservedCounts

    @model_validator(mode="after")
    def check_plan(self):
        counts = self.eligible.model_dump() | self.preserved.model_dump()
        if (self.storage == "postgres") != self.state_layout_version.startswith("skill2workflow-postgres-"):
            raise ValueError("inconsistent retention storage")
        if self.plan_available != (self.status == "ready") or any((v is None) == self.plan_available for v in counts.values()):
            raise ValueError("inconsistent retention readiness")
        return self


class BackupPlanCounts(APIModel):
    valid_backups: Count | None
    invalid_backups: Count | None
    eligible_backups: Count | None
    eligible_bytes: Count | None
    preserved_backups: Count | None
    preserved_bytes: Count | None


class BackupPlanWindow(APIModel):
    max_items: Annotated[int, Field(ge=1, le=1000)]
    returned: Count
    truncated: bool


class BackupRetentionPlan(APIModel):
    schema_version: Literal["skill2workflow-remote-backup-retention-plan-0.1.0"]
    status: Literal["ready", "blocked"]
    storage: Literal["filesystem"]
    policy_sha256: Digest
    expire_before: Nonempty
    minimum_keep: Annotated[int, Field(ge=1, le=1000)]
    inventory: BackupPlanWindow
    summary: BackupPlanCounts
    blocking_reasons: list[Literal["inventory_truncated"]] = Field(max_length=1)

    @model_validator(mode="after")
    def check_plan(self):
        blocked = self.status == "blocked"
        if self.inventory.returned > self.inventory.max_items or self.inventory.truncated != blocked:
            raise ValueError("inconsistent backup window")
        if bool(self.blocking_reasons) != blocked or any((v is None) != blocked for v in self.summary.model_dump().values()):
            raise ValueError("inconsistent backup plan")
        return self


class ServiceStorage(APIModel):
    storage: Literal["sqlite", "postgres"]
    state_layout_version: Layout | Literal["skill2workflow-postgres-layout-0.2.0"]

    @model_validator(mode="after")
    def check_layout(self):
        if (self.storage == "postgres") != (self.state_layout_version == "skill2workflow-postgres-layout-0.2.0"):
            raise ValueError("inconsistent storage layout")
        return self


class RuntimeInfo(ServiceStorage):
    schema_version: Literal["skill2workflow-runtime-info-0.1.0"]
    package_version: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^\S+$")]
    compatibility_line: Literal["0.1.x"]
    service_schema_version: Literal["skill2workflow-service-0.2.0"]
    workflow_dsl_schema_version: Literal["0.1.0"]
    service_status: ServiceStatus
    service_ready: bool
    scheduler_lease_owned: bool

    @model_validator(mode="after")
    def check_ready(self):
        if self.service_ready and self.service_status != "ready":
            raise ValueError("inconsistent service readiness")
        return self


class HealthProbe(APIModel):
    status: Literal["ok", "unavailable"]
    http_status: Annotated[int, Field(ge=0, le=599)]


class ReadinessProbe(HealthProbe):
    status: Literal["ready", "not_ready", "unavailable"]


class ServiceProbe(APIModel):
    schema_version: Literal["skill2workflow-service-probe-0.1.0"]
    status: Literal["ready", "not_ready", "unavailable"]
    health: HealthProbe
    readiness: ReadinessProbe

    @staticmethod
    def probe_status(health, readiness):
        return readiness if health == "ok" else "unavailable"

    @model_validator(mode="after")
    def check_probe(self):
        health = self.health.status == "ok"
        if health and self.health.http_status != 200:
            raise ValueError("inconsistent health status")
        codes = {"ready": 200, "not_ready": 503}
        if self.readiness.status in codes and self.readiness.http_status != codes[self.readiness.status]:
            raise ValueError("inconsistent readiness status")
        if self.status != self.probe_status(self.health.status, self.readiness.status):
            raise ValueError("inconsistent service status")
        return self


class ServiceReadiness(ServiceStorage):
    status: ServiceStatus
    ready: bool
    scheduler_lease_owned: bool


class ArtifactReadiness(APIModel):
    status: Literal["clean", "attention", "unavailable"]
    issue_count: Count | None


class AuditReadiness(APIModel):
    status: Literal["valid", "invalid", "legacy_unsealed", "unavailable"]


class OfflineBackup(APIModel):
    status: Literal["ready", "blocked", "unavailable", "not_applicable"]
    active_scheduler_lease: bool | None


class ReadinessChecks(APIModel):
    workflow_artifacts: ArtifactReadiness
    audit_integrity: AuditReadiness
    offline_backup: OfflineBackup


class OperationalReadiness(APIModel):
    schema_version: Literal["skill2workflow-operational-readiness-0.1.0"]
    status: Literal["ready", "attention"]
    service: ServiceReadiness
    checks: ReadinessChecks
    blocking_reasons: list[str]
    operator_notes: list[Literal["offline_backup_requires_stop", "postgres_backup_requires_external_verification"]] = Field(max_length=1)

    @model_validator(mode="after")
    def check_observations(self):
        from ..operational_readiness import _operational_readiness_blockers
        service, artifacts, backup = self.service, self.checks.workflow_artifacts, self.checks.offline_backup
        if service.ready and (service.status != "ready" or service.storage == "sqlite" and not service.scheduler_lease_owned):
            raise ValueError("inconsistent service status")
        if (artifacts.status == "unavailable") != (artifacts.issue_count is None) or (artifacts.status == "clean") != (artifacts.issue_count == 0):
            raise ValueError("inconsistent artifact readiness")
        if backup.active_scheduler_lease is not {"ready": False, "blocked": True, "unavailable": None, "not_applicable": None}[backup.status]:
            raise ValueError("inconsistent backup lease")
        if (backup.status == "not_applicable") != (service.storage == "postgres"):
            raise ValueError("unexpected backup check for storage backend")
        notes = {"blocked": ["offline_backup_requires_stop"], "not_applicable": ["postgres_backup_requires_external_verification"]}
        if self.operator_notes != notes.get(backup.status, []):
            raise ValueError("inconsistent operator notes")
        reasons = _operational_readiness_blockers(service_ready=service.ready, state_layout=service.state_layout_version,
                                                artifacts=artifacts.status, audit=self.checks.audit_integrity.status, backup=backup.status)
        if sorted(reasons) != sorted(self.blocking_reasons) or (self.status == "ready") != (not reasons):
            raise ValueError("inconsistent readiness reasons")
        return self


class AuditIntegrity(APIModel):
    schema_version: Literal["skill2workflow-audit-integrity-0.1.0"]
    status: Literal["valid", "invalid", "legacy_unsealed"]
    algorithm: Literal["", "sha256-chain-v1"]
    event_count: Count
    head_digest: Digest | Literal[""]
    first_invalid_sequence: Count
    reason: Literal["", "sqlite_storage_required", "integrity_columns_missing", "schema_mismatch", "sequence_invalid",
                    "sequence_out_of_order", "payload_invalid", "column_mismatch", "prev_digest_mismatch", "digest_mismatch"]

    @model_validator(mode="after")
    def check_chain(self):
        if self.status == "valid":
            valid = self.algorithm and not self.reason and self.first_invalid_sequence == 0 and bool(self.head_digest) == bool(self.event_count)
        elif self.status == "legacy_unsealed":
            valid = not self.algorithm and self.reason == "sqlite_storage_required" and not self.first_invalid_sequence and not self.head_digest
        else:
            valid = self.algorithm and self.reason and not self.head_digest
        if not valid:
            raise ValueError("inconsistent audit chain")
        return self


class SupportService(APIModel):
    status: ServiceStatus | Literal["unknown"]
    ready: bool
    scheduler_lease_owned: bool
    storage: Literal["sqlite", "postgres"]


class HTTPCounts(APIModel):
    success: Count = Field(alias="2xx")
    client_error: Count = Field(alias="4xx")
    server_error: Count = Field(alias="5xx")


class SupportRoutes(APIModel):
    health: HTTPCounts
    readiness: HTTPCounts
    metrics: HTTPCounts
    control_snapshot: HTTPCounts
    support_bundle: HTTPCounts
    run_list: HTTPCounts
    run_detail: HTTPCounts
    workflow_trigger: HTTPCounts
    run_cancel: HTTPCounts
    run_resume: HTTPCounts
    unknown: HTTPCounts


class SupportObservability(APIModel):
    service_status: ServiceStatus | Literal["unknown"]
    ready: bool
    scheduler_lease_owned: bool
    uptime_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    workflow_status_counts: WorkflowCounts
    run_status_counts: RunCounts
    dispatch_status_counts: DispatchCounts
    audit_event_count: Count
    recurring_schedule_count: Count
    http_requests: SupportRoutes


class SupportBundle(APIModel):
    schema_version: Literal["skill2workflow-support-bundle-0.1.0"]
    service: SupportService
    run_list: RunList
    observability: SupportObservability

    @model_validator(mode="after")
    def same_service_state(self):
        metrics = self.observability
        if ((metrics.service_status, metrics.ready, metrics.scheduler_lease_owned) !=
                (self.service.status, self.service.ready, self.service.scheduler_lease_owned)):
            raise ValueError("inconsistent service observations")
        return self


class WorkspaceReadiness(APIModel):
    schema_version: Literal["skill2workflow-workspace-readiness-0.1.0"]
    workspace: Literal["matched"]
    challenge: Annotated[str, Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")]
    operational_readiness: OperationalReadiness


class WorkspaceDispatchReadiness(WorkspaceReadiness):
    schema_version: Literal["skill2workflow-workspace-readiness-0.2.0"]
    recurring_dispatch: Literal["held", "enabled"]


class LiveAuditCoverage(APIModel):
    status: Literal["clean", "attention", "incomplete", "not_checked", "unavailable"]
    checked_runs: Count | None
    attention_runs: Count | None

    @model_validator(mode="after")
    def check_counts(self):
        from ..control_plane import MAX_RUN_AUDIT_PAGE_ITEMS
        from ..run_audit_scan import MAX_LIVE_RUN_AUDIT_BATCHES
        maximum = MAX_RUN_AUDIT_PAGE_ITEMS * MAX_LIVE_RUN_AUDIT_BATCHES
        if self.status in ("unavailable", "not_checked"):
            valid = self.checked_runs is None and self.attention_runs is None
        else:
            valid = (self.checked_runs is not None and self.attention_runs is not None
                     and self.attention_runs <= self.checked_runs <= maximum
                     and (self.checked_runs == maximum if self.status == "incomplete"
                          else (self.status == "clean") == (self.attention_runs == 0)))
        if not valid:
            raise ValueError("inconsistent run audit coverage")
        return self


class WorkspaceAuditReadiness(WorkspaceDispatchReadiness):
    schema_version: Literal["skill2workflow-workspace-readiness-0.3.0"]
    run_audit: LiveAuditCoverage

    @model_validator(mode="after")
    def check_workspace(self):
        ready = self.operational_readiness
        if ready.service.storage != "postgres" or ready.status != "ready" and self.run_audit.status != "not_checked":
            raise ValueError("inconsistent workspace run audit")
        return self


MODELS = (WorkspaceReadiness, WorkspaceDispatchReadiness, WorkspaceAuditReadiness, SupportBundle, ArtifactReport, BackupReadiness, RetentionReadiness, BackupRetentionPlan, RuntimeInfo, ServiceProbe,
          OperationalReadiness, AuditIntegrity)
