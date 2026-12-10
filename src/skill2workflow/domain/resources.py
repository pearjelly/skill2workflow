"""Fixed authenticated discovery resources shared by the SDK, CLI and OpenAPI."""
from dataclasses import dataclass
from typing import Generic, TypeVar

from . import inventory, mutations, operations, run_detail
from .snapshot import LiveSnapshot
from ..dashboard import MAX_LIVE_SNAPSHOT_BYTES, MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES
from ..schedules import MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES
from ..triggers import MAX_TRIGGER_RUN_REVIEW_BYTES
from .api import APIModel
from ..service_routes import ENDPOINTS


Result = TypeVar("Result", bound=APIModel)


@dataclass(frozen=True)
class Discovery(Generic[Result]):
    operation: str
    model: type[Result]
    label: str
    byte_limit: int = 64 * 1024
    reject_duplicate_keys: bool = False
    not_found: str = "run not found"

    @property
    def responses(self):
        return (self.model,)

    @property
    def path(self):
        return ENDPOINTS[self.operation].path

    def document(self, service_url, token_file, query=None):
        from ..client.operations import read_resource
        return read_resource(self, service_url, token_file, query)[0]

    def fetch(self, service_url, token_file, query=None) -> Result:
        from ..client.operations import read_resource
        return read_resource(self, service_url, token_file, query)[1]


RUNS = Discovery("run_list", inventory.RunList, "run list")
RUN_PAGE = Discovery("run_page", inventory.RunPage, "run page")
AUDIT_EVENTS = Discovery("audit_event_list", inventory.AuditEventList, "audit event list")
WORKFLOWS = Discovery("workflow_inventory", inventory.WorkflowInventory, "workflow inventory")
ARTIFACTS = Discovery("workflow_artifact_report", operations.ArtifactReport, "workflow artifact report")
SCHEDULES = Discovery("recurring_schedule_list", inventory.ScheduleList, "recurring schedule list")
BACKUPS = Discovery("backup_inventory", inventory.BackupInventory, "backup inventory")
BACKUP_PAGE = Discovery("backup_inventory_page", inventory.BackupPage, "backup inventory page")
BACKUP_READINESS = Discovery("backup_readiness", operations.BackupReadiness, "backup readiness", 16 * 1024)
AUDIT_INTEGRITY = Discovery("audit_integrity", operations.AuditIntegrity, "audit integrity", 16 * 1024)
RUNTIME_INFO = Discovery("runtime_info", operations.RuntimeInfo, "runtime info", 16 * 1024)
READINESS = Discovery("operational_readiness", operations.OperationalReadiness, "operational readiness", 16 * 1024, True)

SNAPSHOT = Discovery("control_snapshot", LiveSnapshot, "live control snapshot", MAX_LIVE_SNAPSHOT_BYTES, True)
SUPPORT = Discovery("support_bundle", operations.SupportBundle, "support bundle", 128 * 1024)

SCHEDULE = Discovery("recurring_schedule_edit_state", mutations.ScheduleEditState, "recurring schedule edit state",
                     MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, True, "recurring schedule edit state not found")
SCHEDULE_RECEIPT = Discovery("recurring_schedule_update_receipt", mutations.ScheduleUpdateReceipt, "recurring schedule update receipt",
                             MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES, True,
                             "recurring schedule update receipt not found; outcome is not established")
DISPATCHES = Discovery("all_dispatches", inventory.DispatchList, "recurring schedule dispatch list")
SCHEDULE_DISPATCHES = Discovery("recurring_schedule_dispatch_list", inventory.DispatchList, DISPATCHES.label)
DISPATCH_PAGE = Discovery("all_dispatch_pages", inventory.DispatchPage, "recurring schedule dispatch page")
SCHEDULE_DISPATCH_PAGE = Discovery("recurring_schedule_dispatch_page", inventory.DispatchPage, DISPATCH_PAGE.label)
DISPATCH_REVIEW = Discovery("read_dispatch_review", mutations.DispatchReview, "recurring dispatch review",
                            MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES, not_found="recurring dispatch review not found")
DISPATCH_RUN = Discovery("recurring_schedule_dispatch_run_review", run_detail.DispatchRunReview, "recurring dispatch run evidence",
                         MAX_TRIGGER_RUN_REVIEW_BYTES, True, "bound dispatch run not found or lookup unsupported; outcome is not confirmed")

DISCOVERY = (SNAPSHOT, SUPPORT, RUNS, RUN_PAGE, AUDIT_EVENTS, WORKFLOWS, ARTIFACTS, SCHEDULES, BACKUPS, BACKUP_PAGE, READINESS,
             BACKUP_READINESS, AUDIT_INTEGRITY, RUNTIME_INFO, SCHEDULE, SCHEDULE_RECEIPT, DISPATCHES,
             SCHEDULE_DISPATCHES, DISPATCH_PAGE, SCHEDULE_DISPATCH_PAGE, DISPATCH_REVIEW, DISPATCH_RUN)
