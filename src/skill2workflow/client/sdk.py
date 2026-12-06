"""Python interface to the same typed job and authoring resources as the browser."""
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from ..service_routes import MAX_WAIT_MS, run_identifier, url_for, workflow_identifier
from ..service_routes.pagination import ExplanationQuery

from ..domain.resources import Discovery, Result, SNAPSHOT
from ..domain.requests import MAX_GRAPH_DOCUMENT_BYTES, REQUESTS
from ..domain import mutations, reviews, run_detail
from ..domain.snapshot import LiveSnapshot
from ..domain.explanation_page import WorkflowExplanationPage
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..explain import MAX_WORKFLOW_EXPLANATION_BYTES
from ..domain.api import (
    CompiledSkill, ContinuationReceipt, GateVote, HTTP_RESPONSES, Job, PublishedTopology, Resume, ResumeReceipt,
    RunApproval, Signal, SkillCompile, Trigger, TriggerReceipt, WorkflowValidation, WorkspaceAccess,
)
from ..control_plane import _WORKFLOW_ALIAS_PATTERN, normalize_expected_waiting_sequence
from ..webhooks import MAX_REQUEST_BODY_BYTES
from .operations import (
    ServiceActionError, _encode_request_body, _request_json, trigger_receipt,
    approval_confirmation, approval_receipt, cancel_run, compare_workflows, deprecate_workflow, explain_workflow, read_run_detail, preflight_workflow, promote_workflow,
    create_schedule, delete_schedule, patch_schedule, publish_workflow, read_schedule, read_schedule_receipt,
    review_publication, service_endpoint, set_schedule_enabled, update_schedule, validated_response,
)


class WorkflowClient:
    """A fixed service origin and an owner-only bearer file, read for each request."""

    def __init__(self, service_url: str, token_file: Path):
        service_endpoint(service_url, url_for("health"))
        self.service_url = service_url
        self.token_file = Path(token_file)

    def _call(self, path, *, body=None, wait_ms=0, limit=MAX_WORKFLOW_ARTIFACT_BYTES, request_limit=MAX_REQUEST_BODY_BYTES, responses=None):
        if type(wait_ms) is not int or not 0 <= wait_ms <= MAX_WAIT_MS:
            raise ValueError(f"wait_ms must be an integer between 0 and {MAX_WAIT_MS}")
        if wait_ms:
            path += f"?wait_ms={wait_ms}"
        reply = _request_json(
            self.service_url, self.token_file, path, method="GET" if body is None else "POST",
            body=_encode_request_body(body, request_limit) if body is not None else None,
            conflict_message="service resource conflict", not_found_message="service resource not found",
            max_response_bytes=limit, reject_duplicate_keys=True,
            accepted_statuses=tuple(responses) if responses else (200,), include_status=responses is not None,
            timeout=5 + wait_ms / 1000,
        )
        if responses is None:
            return reply
        status, payload = reply
        try:
            return validated_response(payload, responses[status])
        except ServiceActionError:
            raise ServiceActionError(status_code=status) from None

    def _submit(self, operation, body, wait_ms, **path_fields):
        return self._call(url_for(operation, **path_fields), body=body, wait_ms=wait_ms,
                          request_limit=REQUESTS[operation].byte_limit, responses=HTTP_RESPONSES[operation])

    def _resource(self, operation, *, body=None, limit=MAX_WORKFLOW_ARTIFACT_BYTES, identity=None, **path_fields):
        request_limit = REQUESTS[operation].byte_limit if body is not None else 0
        payload = self._call(url_for(operation, **path_fields), body=body, limit=limit, request_limit=request_limit)
        return validated_response(payload, HTTP_RESPONSES[operation][200], **(identity or {}))

    def trigger(self, workflow_id: str, version: str, request: Trigger, *, wait_ms: int = 0) -> Job | TriggerReceipt:
        workflow_id = workflow_identifier(workflow_id, "workflow_id")
        version = workflow_identifier(version, "version")
        reply = self._submit("submit_trigger", request.model_dump(exclude_none=True), wait_ms,
                             workflow_id=workflow_id, version=version)
        if isinstance(reply, Job):
            return validated_response(reply, Job, operation="trigger")
        receipt = trigger_receipt(reply, workflow_id=workflow_id, source=request.source or "local-webhook",
                                  idempotency_key=request.idempotency_key or "", input_keys=sorted(request.input or {}))
        if receipt.workflow_version != version and not _WORKFLOW_ALIAS_PATTERN.fullmatch(version):
            raise ServiceActionError("unexpected trigger receipt")
        return receipt

    def resume(self, run_id: str, request: Resume, *, wait_ms: int = 0) -> Job | ResumeReceipt:
        guarded = request.expected_waiting_sequence is not None
        with approval_confirmation(guarded):
            reply = self._submit("submit_resume", request.model_dump(exclude_none=True), wait_ms, run_id=run_identifier(run_id))
            if isinstance(reply, Job):
                return validated_response(reply, Job, run_id=run_id, operation="resume")
            return approval_receipt(reply, run_id, request.approved, guarded=guarded)

    def signal(self, run_id: str, request: Signal, *, wait_ms: int = 0) -> Job | ContinuationReceipt:
        return self._continue(run_id, "signal", request.model_dump(), wait_ms)

    def cancel(self, run_id: str) -> ContinuationReceipt:
        return cancel_run(self.service_url, self.token_file, run_id)

    def approval(self, run_id: str) -> RunApproval:
        run_id = run_identifier(run_id)
        return self._resource("run_approval", run_id=run_id, identity={"run_id": run_id})

    def vote(self, run_id: str, waiting_sequence: int) -> GateVote:
        run_id = run_identifier(run_id)
        sequence = normalize_expected_waiting_sequence(waiting_sequence)
        return self._resource("run_vote", run_id=run_id, waiting_sequence=sequence,
                              identity={"run_id": run_id, "waiting_event_sequence": sequence})

    def resume_from_checkpoint(self, run_id: str, *, wait_ms: int = 0) -> Job | ContinuationReceipt:
        return self._continue(run_id, "checkpoint", {}, wait_ms)

    def _continue(self, run_id, operation, body, wait_ms):
        reply = self._submit("submit_" + operation, body, wait_ms, run_id=run_identifier(run_id))
        if isinstance(reply, Job):
            return validated_response(reply, Job, run_id=run_id, operation=operation)
        return validated_response(reply, ContinuationReceipt, run_id=run_id)

    def compile(self, request: SkillCompile) -> CompiledSkill:
        return self._resource("skill_compile", body=request.model_dump(exclude_none=True))

    def export_graph(self, workflow: dict) -> dict:
        return self._resource("graph_export", body={"workflow": workflow}, limit=MAX_GRAPH_DOCUMENT_BYTES).graph

    def import_graph(self, graph: dict) -> dict:
        return self._resource("graph_import", body={"graph": graph}, limit=MAX_GRAPH_DOCUMENT_BYTES).workflow

    def job(self, job_id: str) -> Job:
        if not isinstance(job_id, str) or not re.fullmatch(r"job_[0-9a-f]{32}", job_id):
            raise ValueError("invalid job ID")
        return self._resource("job_detail", job_id=job_id, identity={"job_id": job_id})

    def topology(self, workflow_id: str, version: str) -> PublishedTopology:
        workflow_id = workflow_identifier(workflow_id, "workflow_id")
        version = workflow_identifier(version, "version")
        document = self._resource("workflow_definition", workflow_id=workflow_id, version=version)
        if document.workflow.get("id") != workflow_id or document.workflow.get("version") != version:
            raise ServiceActionError("unexpected workflow identity")
        return document

    def validate(self, workflow: dict) -> WorkflowValidation:
        return self._resource("workflow_validation", body={"workflow": workflow})

    def read(self, resource: Discovery[Result], **query) -> Result:
        """Fetch a typed discovery projection, including optional cursor parameters."""
        return resource.fetch(self.service_url, self.token_file, query)

    def explain(self, workflow_id: str, version: str) -> reviews.WorkflowExplanation:
        return explain_workflow(self.service_url, self.token_file, workflow_id, version)

    def explanation_page(self, workflow_id: str, version: str, *, node_page: int,
                         expected_checksum: str | None = None) -> WorkflowExplanationPage:
        workflow_id = workflow_identifier(workflow_id, "workflow_id")
        version = workflow_identifier(version, "version")
        query = ExplanationQuery.client_parameters(node_page, expected_checksum)
        identity = {"page": node_page}
        if expected_checksum is not None:
            identity["workflow_checksum"] = expected_checksum
        path = url_for("workflow_explanation", workflow_id=workflow_id, version=version)
        return validated_response(self._call(path + "?" + urlencode(query), limit=MAX_WORKFLOW_EXPLANATION_BYTES),
                                  WorkflowExplanationPage, **identity)

    def preflight(self, workflow_id: str, version: str, *, input: dict | None = None,
                  report_version: Literal["0.1.0", "0.2.0", "0.3.0"] = "0.1.0") -> reviews.Preflight:
        if report_version not in ("0.1.0", "0.2.0", "0.3.0"):
            raise ValueError("unsupported workflow preflight report version")
        return preflight_workflow(self.service_url, self.token_file, workflow_id, version,
                                  input_value=input, input_present=input is not None,
                                  http_mapping_checks=report_version == "0.2.0",
                                  http_request_checks=report_version == "0.3.0")

    def diff(self, workflow_id: str, from_version: str, to_version: str) -> mutations.WorkflowDiff:
        return compare_workflows(self.service_url, self.token_file, workflow_id, from_version, to_version)

    def promote(self, workflow_id: str, version: str, *, alias: str = "production",
                expected_current_version: str = "") -> mutations.WorkflowPromotion:
        return promote_workflow(self.service_url, self.token_file, workflow_id, version, alias=alias,
                                expected_current_version=expected_current_version)

    def deprecate(self, workflow_id: str, version: str, *, expected_checksum: str = "",
                  expected_aliases: list[str] | None = None) -> mutations.WorkflowDeprecation:
        return deprecate_workflow(self.service_url, self.token_file, workflow_id, version,
                                  expected_checksum=expected_checksum, expected_aliases=expected_aliases)

    def schedule(self, schedule_id: str) -> mutations.ScheduleEditState:
        return read_schedule(self.service_url, self.token_file, schedule_id)

    def schedule_receipt(self, operation_id: str) -> mutations.ScheduleUpdateReceipt:
        return read_schedule_receipt(self.service_url, self.token_file, operation_id)

    def create_schedule(self, definition: dict) -> mutations.ScheduleCreate:
        return create_schedule(self.service_url, self.token_file, definition)

    def update_schedule(self, observed: mutations.ScheduleEditState, definition: dict,
                        *, operation_id: str | None = None) -> mutations.ScheduleUpdate:
        return update_schedule(self.service_url, self.token_file, observed.schedule_id, definition,
                               **observed.preconditions(), operation_id=operation_id)

    def patch_schedule(self, observed: mutations.ScheduleEditState, patch: dict,
                       *, operation_id: str | None = None) -> mutations.SchedulePatch:
        return patch_schedule(self.service_url, self.token_file, observed.schedule_id, patch,
                              **observed.preconditions(), operation_id=operation_id)

    def set_schedule_enabled(self, observed: mutations.ScheduleEditState, enabled: bool,
                             *, operation_id: str | None = None) -> mutations.ScheduleAction:
        return set_schedule_enabled(self.service_url, self.token_file, observed.schedule_id, enabled,
                                    **observed.preconditions(), operation_id=operation_id)

    def delete_schedule(self, observed: mutations.ScheduleEditState) -> mutations.ScheduleDelete:
        return delete_schedule(self.service_url, self.token_file, observed.schedule_id, **observed.preconditions())

    def access(self) -> WorkspaceAccess:
        return self._resource("workspace_access")

    def snapshot(self) -> LiveSnapshot:
        return self.read(SNAPSHOT)

    def run(self, run_id: str, *, detail_version: Literal["0.1.0", "0.2.0"] | None = None) -> run_detail.RunDetail:
        return read_run_detail(self.service_url, self.token_file, run_id, detail_version=detail_version)

    def review_publication(self, workflow: dict) -> reviews.ReleaseTargetReview:
        return review_publication(self.service_url, self.token_file, workflow)

    def publish(self, workflow: dict, *, expected_candidate_checksum: str) -> mutations.PublishedRevision:
        return publish_workflow(self.service_url, self.token_file, workflow,
                                expected_candidate_checksum=expected_candidate_checksum)
