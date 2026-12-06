"""Value-free workflow explanation, preflight and release projections."""
from typing import Annotated, Literal

from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from ..preflight import HTTP_REQUEST_PREFLIGHT_ISSUES, MAX_WORKFLOW_PREFLIGHT_ISSUES

from .api import APIModel, ActiveGate
from .inventory import Count, Digest, Nonempty


Reference = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")]
IssuePath = Annotated[list[str | int], Field(max_length=16)]
PropertyCount = Annotated[int, Field(ge=0, le=128)]


def _require_boolean(value):
    if type(value) is not bool:
        raise ValueError("expected boolean")
    return value


Yes = Annotated[Literal[True], BeforeValidator(_require_boolean)]
No = Annotated[Literal[False], BeforeValidator(_require_boolean)]


class ReviewSafety(APIModel):
    side_effect_free: Yes
    connector_calls: No
    credentials_resolved: No
    raw_values_included: No


class WorkflowRef(APIModel):
    id: Reference
    version: Reference


class WorkflowState(WorkflowRef):
    status: Literal["draft", "published", "deprecated"]


class ExplanationCounts(APIModel):
    node_count: Count
    edge_count: Count
    human_gate_count: Count
    connector_node_count: Count
    side_effecting_node_count: Count
    terminal_node_count: Count
    retrying_node_count: Count
    timed_node_count: Count
    input_property_count: Count
    required_input_count: Count


class Transitions(APIModel):
    success: Reference | None
    failure: Reference | None
    fallback: Reference | None


class RetrySummary(APIModel):
    max_attempts: Count
    backoff_ms: Count


class ConnectorSummary(APIModel):
    id: str
    kind: str
    method: str
    credential_handle_count: Count
    input_mapping_count: Count
    external_side_effect: bool


class ExplanationNode(APIModel):
    id: Reference
    type: Nonempty
    transitions: Transitions
    connector: ConnectorSummary | None
    external_side_effect: bool
    retry: RetrySummary
    timeout_ms: Count | None


class ExplanationEdge(APIModel):
    source: Reference = Field(alias="from")
    to: Reference
    label: Literal["next", "failure", "fallback", "custom"] | None
    conditioned: bool


class PropertyInfo(APIModel):
    name: Nonempty
    type: str
    required: bool
    nested: bool


class InputContract(APIModel):
    present: bool
    type: str
    required: list[Nonempty] = Field(max_length=128)
    properties: list[PropertyInfo] = Field(max_length=128)
    additional_properties: bool


class PolicySummary(APIModel):
    default_retry: RetrySummary
    default_timeout_ms: Count | None
    workflow_timeout_ms: Count | None


class WorkflowExplanation(APIModel):
    schema_version: Literal["skill2workflow-workflow-explanation-0.1.0"]
    workflow: WorkflowState
    entry: Reference
    summary: ExplanationCounts
    nodes: list[ExplanationNode] = Field(max_length=1000)
    edges: list[ExplanationEdge] = Field(max_length=2000)
    input_contract: InputContract
    policies: PolicySummary
    safety: ReviewSafety

    @model_validator(mode="after")
    def check_summary(self):
        if self.summary.node_count != len(self.nodes) or self.summary.edge_count != len(self.edges):
            raise ValueError("inconsistent graph counts")
        if self.input_contract.required != sorted(set(self.input_contract.required)):
            raise ValueError("unordered required properties")
        return self


class PreflightCounts(APIModel):
    node_count: Annotated[int, Field(ge=0, le=1000)]
    connector_node_count: Count
    side_effecting_node_count: Count
    mapping_count: Annotated[int, Field(ge=0, le=2_000_000)]
    blocked_node_count: Count
    issue_count: Count

    @model_validator(mode="after")
    def check_limits(self):
        if not self.side_effecting_node_count <= self.connector_node_count <= self.node_count:
            raise ValueError("inconsistent connector counts")
        if self.blocked_node_count > self.node_count:
            raise ValueError("inconsistent blocked count")
        return self


class PreflightIssue(APIModel):
    code: str
    severity: Literal["error"]
    node_id: Reference | None
    path: IssuePath


class ReleaseIssue(PreflightIssue):
    code: Literal["input_invalid", "required_mapping_input_missing"]


class InputCheck(APIModel):
    provided: bool
    status: Literal["valid", "invalid"]
    provided_property_count: PropertyCount
    declared_property_count: PropertyCount
    required_property_count: PropertyCount
    missing_required_count: PropertyCount
    unknown_property_count: PropertyCount
    error_code: Reference | None
    error_path: IssuePath | None

    @model_validator(mode="after")
    def check_errors(self):
        valid = self.status == "valid"
        if valid != (self.error_code is None) or valid != (self.error_path is None):
            raise ValueError("inconsistent input status")
        return self


class ConnectorCheck(APIModel):
    id: Reference
    kind: str
    external_side_effect: bool
    credential_handle_count: Count
    credentials_resolved: No


class MappingCheck(APIModel):
    status: Literal["not_applicable", "ready", "skipped", "blocked"]
    mapping_count: Annotated[int, Field(ge=0, le=2000)]
    mapped_count: Count
    missing_required_count: Count
    missing_optional_count: Count

    @model_validator(mode="after")
    def check_mapping_counts(self):
        if self.mapping_count != self.mapped_count + self.missing_required_count + self.missing_optional_count:
            raise ValueError("inconsistent mapping counts")
        return self


class PreflightNode(APIModel):
    id: Reference
    type: Nonempty
    connector: ConnectorCheck | None
    input_mapping: MappingCheck

    def is_http_tool(self):
        return self.type == "tool_call" and self.connector is not None and self.connector.id in {"http", "http_assert"}


class Preflight(APIModel):
    schema_version: Literal["skill2workflow-workflow-preflight-0.1.0"]
    workflow: WorkflowState
    ready: bool
    input: InputCheck
    summary: PreflightCounts
    nodes: list[PreflightNode] = Field(max_length=1000)
    issues: list[ReleaseIssue] = Field(max_length=64)
    safety: ReviewSafety

    def _checked_request_failures(self):
        return set()

    @model_validator(mode="after")
    def check_projection(self):
        blocked = self._checked_request_failures()
        connectors = [node.connector for node in self.nodes if node.connector]
        summary = self.summary
        if (summary.node_count != len(self.nodes) or summary.issue_count != len(self.issues)
                or summary.connector_node_count != len(connectors)
                or summary.side_effecting_node_count != sum(c.external_side_effect for c in connectors)
                or summary.mapping_count != sum(n.input_mapping.mapping_count for n in self.nodes)
                or summary.blocked_node_count != sum(n.input_mapping.status == "blocked" or n.id in blocked for n in self.nodes)
                or self.ready != (self.input.status == "valid" and not self.issues)
                or self.ready and summary.blocked_node_count):
            raise ValueError("inconsistent preflight projection")
        return self


class MappingIssue(PreflightIssue):
    code: Literal["input_invalid", "required_mapping_input_missing", "http_query_value_invalid",
                  "http_body_parent_invalid", "http_url_too_large", "http_body_too_large", "http_mapping_invalid"]


class MappingPreflight(Preflight):
    schema_version: Literal["skill2workflow-workflow-preflight-0.2.0"]
    issues: list[MappingIssue] = Field(max_length=64)

    @model_validator(mode="after")
    def check_mappings(self):
        nodes = {node.id: node for node in self.nodes}
        if len(nodes) != len(self.nodes):
            raise ValueError("duplicate preflight node")
        for issue in self.issues:
            if isinstance(issue, MappingIssue) and issue.code.startswith("http_"):
                node = nodes.get(issue.node_id)
                if (not node or not node.is_http_tool() or node.input_mapping.status != "blocked"
                        or issue.path != ["connector", "request", "input_mapping"]):
                    raise ValueError("inconsistent mapping issue")
        return self


_REQUEST_PATHS = dict(HTTP_REQUEST_PREFLIGHT_ISSUES.values())


class RequestCheck(APIModel):
    node_id: Reference
    status: Literal[tuple(["configured", *HTTP_REQUEST_PREFLIGHT_ISSUES])]


class RequestIssue(PreflightIssue):
    model_config = ConfigDict(json_schema_extra={"allOf": [
        {"if": {"properties": {"code": {"const": code}}}, "then": {"properties": {"path": {"const": list(path)}}}}
        for code, path in _REQUEST_PATHS.items()
    ]})
    code: Literal[tuple(_REQUEST_PATHS)]
    node_id: Reference

    @model_validator(mode="after")
    def check_path(self):
        if self.path != list(_REQUEST_PATHS[self.code]):
            raise ValueError("unexpected request issue path")
        return self


class RequestPreflight(MappingPreflight):
    schema_version: Literal["skill2workflow-workflow-preflight-0.3.0"]
    http_requests: list[RequestCheck] = Field(max_length=1000)
    issues: list[MappingIssue | RequestIssue] = Field(max_length=64)

    def _checked_request_failures(self):
        expected = [node.id for node in self.nodes if node.is_http_tool()]
        if [request.node_id for request in self.http_requests] != expected:
            raise ValueError("inconsistent HTTP request coverage")
        failed = {r.node_id: HTTP_REQUEST_PREFLIGHT_ISSUES[r.status][0] for r in self.http_requests if r.status != "configured"}
        issue_prefix = list(failed.items())[:MAX_WORKFLOW_PREFLIGHT_ISSUES]
        if [(i.node_id, i.code) for i in self.issues[:len(issue_prefix)]] != issue_prefix:
            raise ValueError("inconsistent HTTP request findings")
        if any(isinstance(i, RequestIssue) or i.code.startswith("http_") and i.node_id in failed
               for i in self.issues[len(issue_prefix):]):
            raise ValueError("inconsistent HTTP request issue")
        return failed.keys()


class ReleaseProjection(APIModel):
    workflow: WorkflowRef
    empty_trigger_ready: bool
    summary: PreflightCounts
    issues: list[ReleaseIssue] = Field(max_length=64)
    safety: ReviewSafety

    @model_validator(mode="after")
    def check_issue_count(self):
        if self.summary.issue_count != len(self.issues):
            raise ValueError("inconsistent issue count")
        return self


class ReleasePreflight(ReleaseProjection):
    schema_version: Literal["skill2workflow-workflow-release-preflight-0.1.0"]
    document_valid: Yes


class ReleaseTarget(APIModel):
    state: Literal["new", "idempotent", "conflict"]
    published_checksum: Digest | None


class ReleaseTargetReview(ReleaseProjection):
    schema_version: Literal["skill2workflow-workflow-release-target-review-0.1.0"]
    candidate_checksum: Digest
    target: ReleaseTarget
    publication_ready: bool

    @model_validator(mode="after")
    def check_target(self):
        published = self.target.published_checksum
        state = self.target.state
        if (state == "new") != (published is None) or self.publication_ready != (state != "conflict"):
            raise ValueError("inconsistent release target")
        if state != "new" and (state == "idempotent") != (published == self.candidate_checksum):
            raise ValueError("inconsistent target checksum")
        return self


class DraftReference(WorkflowRef):
    status: Literal["draft"]


class DraftRequestPreflight(RequestPreflight):
    workflow: DraftReference


class ReleaseRequestPreflight(APIModel):
    schema_version: Literal["skill2workflow-workflow-release-preflight-0.2.0"]
    candidate_checksum: Digest
    preflight: DraftRequestPreflight


class DraftMappingReview(APIModel):
    report: MappingPreflight | RequestPreflight
    mapping_indices: list[Annotated[int, Field(ge=0, le=1999)] | None] = Field(max_length=64)


class ApprovalRun(APIModel):
    run_id: Annotated[str, Field(pattern=r"^run_[A-Za-z0-9_-]{1,123}$")]
    workflow_id: Annotated[str, Field(max_length=256)]
    workflow_version: Annotated[str, Field(max_length=256)]
    status: Literal["waiting"]
    current_node: Annotated[str, Field(max_length=256)]


CommandArgument = Annotated[str, Field(min_length=1, max_length=4096)]


class GateCommands(APIModel):
    inspect_run: Annotated[list[CommandArgument], Field(min_length=7, max_length=7)]
    approve_run: Annotated[list[CommandArgument], Field(min_length=11, max_length=11)]
    reject_run: Annotated[list[CommandArgument], Field(min_length=12, max_length=12)]


class ServiceGateReview(APIModel):
    schema_version: Literal["skill2workflow-service-approval-review-0.2.0"]
    status: Literal["ready_for_review"]
    service_url: Annotated[str, Field(min_length=1, max_length=4096)]
    run: ApprovalRun
    waiting_event_sequence: Annotated[int, Field(ge=1, le=10**9)]
    operator_commands: GateCommands
    gate: ActiveGate

    @model_validator(mode="after")
    def check_visit(self):
        if self.waiting_event_sequence != self.gate.expected_waiting_sequence or self.gate.node.type != "human_gate":
            raise ValueError("inconsistent approval visit")
        return self


MODELS = (ServiceGateReview, WorkflowExplanation, Preflight, MappingPreflight, RequestPreflight, ReleasePreflight, ReleaseTargetReview, ReleaseRequestPreflight)
