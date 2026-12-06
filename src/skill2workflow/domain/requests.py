"""Request shapes for publication and guarded schedule mutations."""
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, TypeAdapter, ValidationError, WithJsonSchema
from typing_extensions import NotRequired

from . import audit, explanation_page, mutations, operations, reviews, run_detail
from .api import GraphDocument, HTTP_RESPONSES, RequestFields, Resume, Signal, Trigger
from .inventory import Digest, Nonempty
from .reviews import Yes
from .recurring import ScheduleDefinition, SchedulePatch
from .retention import BackupPolicy, RunRetentionPolicy
from ..webhooks import MAX_REQUEST_BODY_BYTES
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from .._skill_source import MAX_SKILL_FILE_BYTES
from ..frontmatter import DiagnosticVersion
from ..explain import MAX_WORKFLOW_EXPLANATION_BYTES
from ..preflight import MAX_WORKFLOW_PREFLIGHT_BYTES, MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS
from ..triggers import MAX_IDEMPOTENCY_KEY_BYTES, MAX_TRIGGER_INPUT_BYTES, MAX_TRIGGER_RUN_REVIEW_BYTES, _IDEMPOTENCY_KEY_PATTERN
from ..operational_readiness import MAX_WORKSPACE_READINESS_REQUEST_BYTES
from ..control_plane import _WORKFLOW_ALIAS_PATTERN, MAX_EXPECTED_WAITING_SEQUENCE
from ..schedules import (
    DISPATCH_REVIEW_OUTCOMES, _RECURRING_REVISION, _RECURRING_UPDATE_OPERATION,
    validate_recurring_schedule_revision, validate_recurring_schedule_update_operation,
)


class Publication(RequestFields):
    workflow: dict[str, Any]


class PublishRequest(Publication):
    expected_candidate_checksum: NotRequired[Digest]


class ReleaseChecks(Publication):
    report_version: Literal["0.2.0"]
    input: NotRequired[dict[str, Any]]


class WorkflowTarget(RequestFields):
    workflow_id: Nonempty
    version: Nonempty


class PromoteRequest(RequestFields):
    workflow_id: str
    version: str
    alias: str
    expected_current_version: str


def _unique_aliases(aliases):
    if len(aliases) != len(set(aliases)):
        raise ValueError("expected_aliases must be unique")
    return aliases


Alias = Annotated[str, Field(pattern=_WORKFLOW_ALIAS_PATTERN.pattern)]


class GuardedDeprecation(WorkflowTarget):
    expected_checksum: Digest
    expected_aliases: Annotated[list[Alias], Field(max_length=16, json_schema_extra={"uniqueItems": True}), AfterValidator(_unique_aliases)]


class NewSchedule(RequestFields):
    schedule: ScheduleDefinition


# The scheduler checks these optional fields, including their dependencies, under
# each method's existing error vocabulary. Preserve their values until that check.
Revision = Annotated[Any, WithJsonSchema({"type": "string", "pattern": "^" + _RECURRING_REVISION.pattern + "$"})]
OperationId = Annotated[Any, WithJsonSchema({"type": "string", "pattern": "^" + _RECURRING_UPDATE_OPERATION.pattern + "$"})]
Timestamp = Annotated[Any, WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 64})]


class ScheduleRevision(RequestFields):
    expected_revision: NotRequired[Revision]


class ScheduleEdit(ScheduleRevision):
    operation_id: NotRequired[OperationId]


class ScheduleUpdateRequest(ScheduleEdit, NewSchedule):
    expected_next_run_at: Nonempty


class SchedulePatchRequest(ScheduleEdit):
    schedule: SchedulePatch
    expected_next_run_at: Nonempty


class ScheduleRepair(ScheduleEdit):
    expected_next_run_at: Nonempty
    repair_key_prefix: Annotated[Any, WithJsonSchema({"type": "string", "minLength": 1})]


class ScheduleDeleteRequest(ScheduleRevision):
    expected_next_run_at: Nonempty
    confirm: Annotated[bool, Field(json_schema_extra={"const": True})]


class ScheduleActionRequest(ScheduleEdit):
    expected_next_run_at: NotRequired[Timestamp]


class SkillSource(RequestFields):
    skill_markdown: str
    diagnostics: NotRequired[bool]


class SkillDiagnostics(RequestFields):
    skill_markdown: str
    diagnostics: Yes
    diagnostic_version: DiagnosticVersion


class WorkflowToValidate(RequestFields):
    # Every JSON value can be submitted for a structured validation finding.
    workflow: Any


class InputPreflight(RequestFields):
    input: NotRequired[Annotated[dict[str, Any], Field(max_length=MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS)]]
    report_version: NotRequired[Literal["0.2.0", "0.3.0"]]


class DraftInputPreflight(InputPreflight, Publication):
    pass


class TriggerLookup(RequestFields):
    source: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]
    idempotency_key: Annotated[str, Field(min_length=1, max_length=MAX_IDEMPOTENCY_KEY_BYTES, pattern=_IDEMPOTENCY_KEY_PATTERN.pattern)]
    input: dict[str, Any]


class LegacyResume(RequestFields):
    approved: bool
    expected_waiting_sequence: NotRequired[Annotated[int, Field(ge=1, le=MAX_EXPECTED_WAITING_SEQUENCE)]]
    form: NotRequired[dict[str, Any]]


class WorkspaceProof(RequestFields):
    challenge: Annotated[str, Field(min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")]
    workspace_proof: Digest
    include_recurring_dispatch: NotRequired[Yes]
    audit_proof: NotRequired[Digest]


class ReviewDispatch(RequestFields):
    expected_completed_at: str
    # The store checks the value after its lease guard and supplies the established error message.
    outcome: Annotated[str, WithJsonSchema({"type": "string", "enum": sorted(DISPATCH_REVIEW_OUTCOMES)})]


class BackupRetentionRequest(RequestFields):
    policy: BackupPolicy


class RunRetentionRequest(RequestFields):
    policy: RunRetentionPolicy


class RequestContract:
    def __init__(self, shape, *, body_required=True, byte_limit=MAX_REQUEST_BODY_BYTES):
        self.adapter = TypeAdapter(shape)
        self.body_required = body_required
        self.byte_limit = byte_limit

    def parse(self, payload, message, *, context=None):
        try:
            return self.adapter.validate_python(payload, context=context)
        except ValidationError:
            raise ValueError(message) from None


EMPTY_OBJECT = RequestContract(RequestFields)
MAX_GRAPH_DOCUMENT_BYTES = 8 * 1024 * 1024
COMPILE = RequestContract(SkillSource | SkillDiagnostics, byte_limit=MAX_SKILL_FILE_BYTES + 1024)
VALIDATE = RequestContract(WorkflowToValidate, byte_limit=MAX_WORKFLOW_ARTIFACT_BYTES + 1024)
TRIGGER = RequestContract(Trigger, body_required=False)
LOOKUP = RequestContract(TriggerLookup)
LEGACY_RESUME = RequestContract(LegacyResume)
INPUT_PREFLIGHT = RequestContract(InputPreflight, body_required=False)
DRAFT_PREFLIGHT = RequestContract(DraftInputPreflight, byte_limit=MAX_WORKFLOW_ARTIFACT_BYTES + MAX_TRIGGER_INPUT_BYTES + 1024)
WORKSPACE_PROOF = RequestContract(WorkspaceProof, byte_limit=MAX_WORKSPACE_READINESS_REQUEST_BYTES)
DISPATCH_REVIEW = RequestContract(ReviewDispatch)
BACKUP_POLICY = RequestContract(BackupRetentionRequest)
RETENTION_POLICY = RequestContract(RunRetentionRequest, byte_limit=64 * 1024)
PUBLISH = RequestContract(PublishRequest)
RELEASE_REVIEW = RequestContract(Publication)
RELEASE_PREFLIGHT = RequestContract(Publication | ReleaseChecks)
PROMOTION = RequestContract(PromoteRequest)
DEPRECATION = RequestContract(WorkflowTarget | GuardedDeprecation)


def progress_timestamp(value, field="expected_next_run_at"):
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field} must be a non-empty timestamp")
    return value


def schedule_guards(payload):
    """Preserve the difference between omitted preconditions and explicit nulls."""
    fields = {key: payload[key] for key in ("expected_next_run_at", "expected_revision", "operation_id") if key in payload}
    if "expected_revision" in fields:
        validate_recurring_schedule_revision(fields["expected_revision"])
    if "operation_id" in fields:
        validate_recurring_schedule_update_operation(fields["operation_id"], fields.get("expected_revision"), fields.get("expected_next_run_at"))
    return fields


@dataclass(frozen=True)
class OperationContract:
    """Shared request, responses and size limits for one HTTP operation."""
    label: str
    request: RequestContract | None
    responses: tuple[type, ...]
    byte_limit: int
    conflict: str = ""
    not_found: str = "run not found"
    reject_duplicate_keys: bool = False

    @property
    def request_limit(self):
        return self.request.byte_limit if self.request is not None else 0


def _schedule_write(label, request, response, conflict):
    return OperationContract("recurring schedule " + label, RequestContract(request), (response,), 16 * 1024,
                             conflict=conflict, not_found="recurring schedule not found")


SCHEDULE_ACTION = _schedule_write("action", ScheduleActionRequest, mutations.ScheduleAction, "recurring schedule action precondition failed")
PREFLIGHT_REPORTS = (reviews.Preflight, reviews.MappingPreflight, reviews.RequestPreflight)
RUN_DETAIL = OperationContract("run detail", None, (run_detail.ExecutionDetail, run_detail.RunDetail), 64 * 1024, reject_duplicate_keys=True)
RUN_EVENTS = OperationContract("run event page", None, (run_detail.ExplainedEventPage, run_detail.RunEventPage), 64 * 1024, reject_duplicate_keys=True)
APPROVAL_OUTCOME = OperationContract("approval outcome", None, (run_detail.ApprovalOutcome,), 64 * 1024, reject_duplicate_keys=True)


OPERATIONS = {
    "workflow_trigger": OperationContract("workflow trigger", TRIGGER, (HTTP_RESPONSES["workflow_trigger"][200],),
                                          64 * 1024, "trigger idempotency conflict", reject_duplicate_keys=True),
    "trigger_receipt": OperationContract("trigger receipt", LOOKUP, (HTTP_RESPONSES["trigger_receipt"][200],),
                                         64 * 1024, "trigger receipt cannot be confirmed",
                                         "trigger receipt not found or lookup unsupported; outcome is not confirmed",
                                         reject_duplicate_keys=True),
    "run_resume": OperationContract("run resume", LEGACY_RESUME, (HTTP_RESPONSES["run_resume"][200],), 64 * 1024, "run is not waiting"),
    "run_cancel": OperationContract("run cancellation", EMPTY_OBJECT, (HTTP_RESPONSES["run_cancel"][200],), 64 * 1024, "run cannot be cancelled"),
    "run_detail": OperationContract("run detail", None, RUN_DETAIL.responses + RUN_EVENTS.responses + APPROVAL_OUTCOME.responses,
                                   RUN_DETAIL.byte_limit, reject_duplicate_keys=True),
    "workspace_readiness": OperationContract("operational readiness", WORKSPACE_PROOF, (operations.WorkspaceReadiness, operations.WorkspaceDispatchReadiness, operations.WorkspaceAuditReadiness),
                                             16 * 1024, reject_duplicate_keys=True),
    "all_audit_consistency": OperationContract("audit consistency", None, (audit.RunAuditReport, audit.RunAuditPage, audit.RunAuditSummary),
                                               64 * 1024, reject_duplicate_keys=True),
    "audit_consistency": OperationContract("audit consistency", None, (audit.RunAuditReport,), 64 * 1024, reject_duplicate_keys=True),
    "draft_input_preflight": OperationContract("draft input preflight", DRAFT_PREFLIGHT, PREFLIGHT_REPORTS, MAX_WORKFLOW_PREFLIGHT_BYTES),
    "trigger_run_review": OperationContract("trigger run evidence", LOOKUP, (run_detail.TriggerRunReview,), MAX_TRIGGER_RUN_REVIEW_BYTES,
                                           "trigger run evidence cannot be confirmed", "bound run not found or lookup unsupported; outcome is not confirmed",
                                           reject_duplicate_keys=True),
    "recurring_schedule_create": OperationContract("recurring schedule create", RequestContract(NewSchedule), (mutations.ScheduleCreate,),
                                                   16 * 1024, conflict="recurring schedule already exists"),
    "recurring_schedule_update": _schedule_write("update", ScheduleUpdateRequest, mutations.ScheduleUpdate, "recurring schedule update precondition failed"),
    "recurring_schedule_patch": _schedule_write("patch", SchedulePatchRequest | ScheduleRepair, mutations.SchedulePatch, "recurring schedule patch precondition failed"),
    "recurring_schedule_delete": _schedule_write("delete", ScheduleDeleteRequest, mutations.ScheduleDelete, "recurring schedule deletion conflict"),
    "recurring_schedule_enable": SCHEDULE_ACTION,
    "recurring_schedule_disable": SCHEDULE_ACTION,
    "record_dispatch_review": OperationContract("recurring dispatch review", DISPATCH_REVIEW, (mutations.DispatchReview,), 16 * 1024,
                                                "recurring dispatch review conflict", "recurring dispatch review not found"),
    "retention_readiness": OperationContract("retention readiness", RETENTION_POLICY, (operations.RetentionReadiness,), 16 * 1024),
    "backup_retention_plan": OperationContract("backup retention plan", BACKUP_POLICY, (operations.BackupRetentionPlan,), 16 * 1024),
    "workflow_explanation": OperationContract("workflow explanation", None, (reviews.WorkflowExplanation, explanation_page.WorkflowExplanationPage),
                                             MAX_WORKFLOW_EXPLANATION_BYTES, not_found="workflow version not found"),
    "workflow_diff": OperationContract("workflow diff", None, (mutations.WorkflowDiff,), 64 * 1024, not_found="workflow version not found"),
    "workflow_preflight": OperationContract("workflow preflight", INPUT_PREFLIGHT, PREFLIGHT_REPORTS,
                                           MAX_WORKFLOW_PREFLIGHT_BYTES, not_found="workflow version not found", reject_duplicate_keys=True),
    "workflow_release_preflight": OperationContract("workflow release preflight", RELEASE_PREFLIGHT,
                                                   (reviews.ReleasePreflight, reviews.ReleaseRequestPreflight), MAX_WORKFLOW_PREFLIGHT_BYTES),
    "workflow_release_target_review": OperationContract("workflow release target review", RELEASE_REVIEW, (reviews.ReleaseTargetReview,),
                                                       MAX_WORKFLOW_PREFLIGHT_BYTES, reject_duplicate_keys=True),
    "workflow_release": OperationContract("workflow publication", PUBLISH, (mutations.PublishedRevision,), 16 * 1024,
                                         conflict="workflow version is immutable", reject_duplicate_keys=True),
    "workflow_promotion": OperationContract("workflow promotion", PROMOTION, (mutations.WorkflowPromotion,), 16 * 1024,
                                           "workflow alias precondition failed", "workflow version not found"),
    "workflow_deprecation": OperationContract("workflow deprecation", DEPRECATION, (mutations.WorkflowDeprecation,), 16 * 1024,
                                             "workflow deprecation rejected", "workflow version not found"),
}

REQUESTS = {
    **{op: contract.request for op, contract in OPERATIONS.items() if contract.request is not None},
    "submit_trigger": TRIGGER,
    "submit_resume": RequestContract(Resume),
    "submit_signal": RequestContract(Signal),
    "skill_compile": COMPILE,
    "graph_import": RequestContract(GraphDocument, byte_limit=MAX_GRAPH_DOCUMENT_BYTES),
    "graph_export": RequestContract(Publication, byte_limit=MAX_GRAPH_DOCUMENT_BYTES),
    "workflow_validation": VALIDATE,
    "submit_checkpoint": EMPTY_OBJECT,
}
