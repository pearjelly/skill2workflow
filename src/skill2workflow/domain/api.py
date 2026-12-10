"""Typed public requests and receipts for the durable execution API."""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator, with_config
from typing_extensions import TypedDict

from .dsl import Quorum
from ..frontmatter import DiagnosticVersion
from ..models import ExecutionStatus


def _require_boolean(value):
    if type(value) is not bool:
        raise ValueError("expected boolean")
    return value


Yes = Annotated[Literal[True], BeforeValidator(_require_boolean)]
No = Annotated[Literal[False], BeforeValidator(_require_boolean)]


@with_config(ConfigDict(extra="forbid", strict=True))
class RequestFields(TypedDict):
    pass


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


WorkspaceRole = Literal["viewer", "operator", "approver", "admin"]


class WorkspaceAccess(APIModel):
    role: WorkspaceRole


class Health(APIModel):
    service: Literal["skill2workflow"]
    status: Literal["ok"]


class Ready(APIModel):
    service: Literal["skill2workflow"]
    status: Literal["ready"]
    storage: Literal["sqlite", "postgres"]


class NotReady(APIModel):
    service: Literal["skill2workflow"]
    status: Literal["not_ready"]


class Trigger(APIModel):
    input: dict[str, Any] | None = None
    source: str | None = None
    idempotency_key: str | None = None
    trigger_id: str | None = Field(default=None, exclude=True, description="Legacy hint ignored by the service when assigning trigger IDs.")


class Resume(APIModel):
    approved: bool
    form: dict[str, Any] | None = None
    expected_waiting_sequence: Annotated[int, Field(ge=1, le=10**9)] | None = None


class TriggerReceipt(APIModel):
    trigger_id: Annotated[str, Field(pattern=r"^trigger_")]
    workflow_id: str
    workflow_version: str
    run_id: str
    run_status: ExecutionStatus
    source: str
    idempotency_key: str
    input_keys: list[str]

    @model_validator(mode="after")
    def check_keys(self):
        if self.input_keys != sorted(set(self.input_keys)):
            raise ValueError("unexpected trigger input keys")
        return self


class StoredTriggerReceipt(TriggerReceipt):
    """Local archives can contain caller-assigned trigger IDs and historical status names."""
    trigger_id: str
    run_status: str


class ResumeReceipt(APIModel):
    run_id: str
    status: Annotated[str, Field(min_length=1)]
    approved: bool
    votes_recorded: Annotated[int, Field(ge=1, le=128)] | None = None
    decision: bool | None = None


class Signal(APIModel):
    signal: Annotated[str, Field(min_length=1, max_length=128)]
    payload: dict[str, Any]
    expected_waiting_sequence: Annotated[int, Field(ge=1, le=10**9)]


class JobError(APIModel):
    status_code: int
    message: str


class Job(APIModel):
    job_id: str
    run_id: str
    operation: Literal["trigger", "resume", "checkpoint", "signal", "timer"]
    status: Literal["queued", "running", "succeeded", "failed", "uncertain", "cancelled"]
    result: dict[str, Any] | None = None
    error: JobError | None = None


class SkillCompile(APIModel):
    skill_markdown: str
    diagnostics: bool = False
    diagnostic_version: DiagnosticVersion | None = None


class WorkflowReview(APIModel):
    workflow: dict[str, Any]


class ValidationFinding(APIModel):
    code: str
    node_index: int | None = None


class WorkflowValidation(APIModel):
    schema_version: Literal["skill2workflow-local-workflow-validation-0.1.0"]
    valid: bool
    error_count: int
    errors: list[ValidationFinding]
    truncated: bool


class TopologyNode(APIModel):
    id: str
    type: str
    title: str
    on_success: str | None = None
    on_failure: str | None = None
    on_fallback: str | None = None
    form_schema: dict[str, Any] | None = None
    quorum: Quorum | None = None

    @classmethod
    def project(cls, node):
        return cls(**{name: node[name] for name in cls.model_fields if name in node})


class ActiveGate(APIModel):
    node: TopologyNode
    expected_waiting_sequence: Annotated[int, Field(ge=1, le=10**9)]
    votes_recorded: Annotated[int, Field(ge=0)]


class RunApproval(APIModel):
    run_id: str
    gate: ActiveGate | None


class GateVote(APIModel):
    run_id: str
    actor_id: Annotated[str, Field(min_length=1, max_length=128)]
    waiting_event_sequence: Annotated[int, Field(ge=1, le=10**9)]
    vote_event_sequence: Annotated[int, Field(ge=2)] | None
    recorded_approved: bool | None

    @model_validator(mode="after")
    def check_vote(self):
        if (self.vote_event_sequence is None) != (self.recorded_approved is None):
            raise ValueError("incomplete approval vote evidence")
        if self.vote_event_sequence is not None and self.vote_event_sequence <= self.waiting_event_sequence:
            raise ValueError("invalid vote event sequence")
        return self


class TopologyEdge(APIModel):
    id: str
    source: str = Field(alias="from")
    to: str
    label: str | None = None


class PublishedTopology(APIModel):
    workflow: dict[str, str]
    entry: str
    nodes: list[TopologyNode]
    edges: list[TopologyEdge]

    @classmethod
    def project(cls, document):
        def fields(row, keys):
            return {key: row[key] for key in keys if key in row}
        nodes = [TopologyNode.project(node) for node in document["nodes"]]
        edges = [fields(edge, ("from", "to", "id", "label")) for edge in document["edges"]]
        return cls(workflow=fields(document["workflow"], ("id", "name", "version")), entry=document["entry"],
                   nodes=nodes, edges=edges)


class ContinuationReceipt(APIModel):
    run_id: str
    status: Annotated[str, Field(min_length=1)]


class CompiledSkill(APIModel):
    workflow: dict[str, Any]
    review: dict[str, Any]


class GraphDocument(APIModel):
    graph: dict[str, Any]


# A durable POST has two distinct successful response representations.
# Keep the legacy and durable endpoints on the same status-to-model contract.
_TRIGGER_RESPONSES = {200: TriggerReceipt, 202: Job}
_RESUME_RESPONSES = {200: ResumeReceipt, 202: Job}
_CONTINUATION_RESPONSES = {200: ContinuationReceipt, 202: Job}
HTTP_RESPONSES = {
    "job_detail": {200: Job}, "workflow_definition": {200: PublishedTopology}, "workspace_access": {200: WorkspaceAccess},
    "run_approval": {200: RunApproval}, "run_vote": {200: GateVote},
    "health": {200: Health}, "readiness": {200: Ready, 503: NotReady},
    "run_cancel": {200: ContinuationReceipt}, "run_resume": _RESUME_RESPONSES, "workflow_trigger": _TRIGGER_RESPONSES,
    "trigger_receipt": {200: TriggerReceipt}, "submit_trigger": _TRIGGER_RESPONSES, "submit_resume": _RESUME_RESPONSES,
    "submit_signal": _CONTINUATION_RESPONSES, "submit_checkpoint": _CONTINUATION_RESPONSES,
    "skill_compile": {200: CompiledSkill}, "workflow_validation": {200: WorkflowValidation},
    "graph_export": {200: GraphDocument}, "graph_import": {200: WorkflowReview},
}
