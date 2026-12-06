"""Versioned Workflow DSL structure. Semantic admission follows typed shape checks."""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .._deadlines import MAX_ACTIVE_TIMEOUT_MS, MAX_NODE_TIMEOUT_MS, MAX_WORKFLOW_TIMEOUT_MS
from ..retry_policy import MAX_RETRY_BACKOFF_MS


Name = Annotated[str, Field(min_length=1)]
Object = dict[str, Any]
LegacyType = Literal["start", "step", "human_gate", "tool_call", "verification", "instruction", "decision", "failure", "end"]
ExtendedType = Literal["parallel", "for_each", "sub_workflow", "wait_signal", "timer"]
MAX_DAG_CONCURRENCY = 64


class ExtensionModel(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)


WorkflowStatus = Literal["draft", "published", "deprecated"]


class Metadata(ExtensionModel):
    id: Name
    name: Name
    version: Name
    status: WorkflowStatus
    description: str = ""


class InputMapping(ExtensionModel):
    source: Annotated[str, Field(alias="from", pattern=r"^/input/.+")]
    to: Annotated[str, Field(pattern=r"^/(body/.+|query/[^/]+)$")]
    required: bool = True


class Request(ExtensionModel):
    url: str = ""
    method: str = "GET"
    headers: Object = Field(default_factory=dict)
    timeout_ms: int = 5000
    response_mode: Literal["full", "metadata"] = "full"
    allowed_origins: Annotated[list[Annotated[str, Field(min_length=1, max_length=512)]],
                               Field(min_length=1, max_length=32)] = Field(default_factory=list)
    input_mapping: list[InputMapping] = Field(default_factory=list)


class Assertion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: Annotated[str, Field(pattern="^(?:/.*)?$", max_length=1024)]
    equals: str | int | float | bool | None


class Connector(ExtensionModel):
    id: Name
    kind: str = ""
    request: Request = Field(default_factory=Request)
    credentials: list[Any] = Field(default_factory=list)
    assertions: Annotated[list[Assertion], Field(min_length=1, max_length=16)] = Field(default_factory=list)


class Guard(ExtensionModel):
    id: Name
    description: str


class RetryPolicy(ExtensionModel):
    max_attempts: Annotated[int, Field(ge=0)] = 0
    backoff_ms: Annotated[int, Field(ge=0, le=MAX_RETRY_BACKOFF_MS)] = 0


class Policy(ExtensionModel):
    default_retry: RetryPolicy = Field(default_factory=RetryPolicy)
    default_timeout_ms: Annotated[int, Field(ge=0, le=MAX_ACTIVE_TIMEOUT_MS)] = 0
    workflow_timeout_ms: Annotated[int, Field(ge=0, le=MAX_WORKFLOW_TIMEOUT_MS)] = 0


class Node(ExtensionModel):
    id: Name
    type: LegacyType
    title: Name
    description: str = ""
    action: Object | None = None
    metadata: Object = Field(default_factory=dict)
    guard: str | Object | None = None
    requires: list[str] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list)
    connector: Connector = Field(default_factory=lambda: Connector(id="manual"))
    retry: RetryPolicy | None = None
    timeout_ms: Annotated[int, Field(ge=0, le=MAX_NODE_TIMEOUT_MS)] = 0
    # The public grammar permits absence but requires a nonempty string when present.
    on_success: Name = Field(default_factory=str)
    on_failure: Name = Field(default_factory=str)
    on_fallback: Name = Field(default_factory=str)


class WorkflowReference(ExtensionModel):
    workflow_id: Name
    version: Name


class Quorum(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    required: Annotated[int, Field(ge=1, le=128)]
    approvers: Annotated[list[Annotated[str, Field(min_length=1, max_length=128)]], Field(min_length=1, max_length=128)]


class DecisionBranch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    when: Object
    to: Name


class ExtendedNode(Node):
    type: LegacyType | ExtendedType
    side_effect: Literal["none", "idempotent", "unknown"] = "unknown"
    compensation: WorkflowReference | None = None


class SequentialNode(ExtendedNode):
    type: Literal["start", "step", "instruction", "verification"]
    on_success: Name


class EndNode(ExtendedNode):
    type: Literal["end", "failure"]


class ToolNode(ExtendedNode):
    type: Literal["tool_call"]
    connector: Connector
    on_success: Name
    output_schema: Object = Field(default_factory=dict)


class DecisionNode(ExtendedNode):
    type: Literal["decision"]
    branches: Annotated[list[DecisionBranch], Field(min_length=1)]
    default: Name


class ParallelNode(ExtendedNode):
    type: Literal["parallel"]
    branches: Annotated[list[Name], Field(min_length=1, max_length=64)]
    max_concurrency: Annotated[int, Field(ge=1, le=MAX_DAG_CONCURRENCY)] = 16
    on_success: Name


class ForEachNode(ExtendedNode):
    type: Literal["for_each"]
    body: Name
    items: Annotated[str, Field(pattern=r"^(?:/input(?:/.*)?|/nodes/[^/]+/output(?:/.*)?)$", max_length=1024)]
    max_items: Annotated[int, Field(ge=1, le=1024)]
    max_concurrency: Annotated[int, Field(ge=1, le=MAX_DAG_CONCURRENCY)]
    on_success: Name


class SubWorkflowNode(ExtendedNode, WorkflowReference):
    type: Literal["sub_workflow"]
    on_success: Name


class SignalNode(ExtendedNode):
    type: Literal["wait_signal"]
    signal: Annotated[str, Field(min_length=1, max_length=128)]
    on_success: Name


class TimerNode(ExtendedNode):
    type: Literal["timer"]
    delay_ms: Annotated[int, Field(ge=0, le=31536000000)]
    on_success: Name


class HumanGateNode(ExtendedNode):
    type: Literal["human_gate"]
    form_schema: Object = Field(default_factory=dict)
    quorum: Quorum | None = None
    on_success: Name
    on_failure: Name


NodeV3 = Annotated[SequentialNode | EndNode | ToolNode | DecisionNode | ParallelNode | ForEachNode
                   | SubWorkflowNode | SignalNode | TimerNode | HumanGateNode, Field(discriminator="type")]


class Edge(ExtensionModel):
    id: Name
    source: Name = Field(alias="from")
    to: Name
    label: str | None = None
    condition: str | Object | None = None


class WorkflowV1(ExtensionModel):
    schema_version: Literal["0.1.0"]
    workflow: Metadata
    entry: Name
    nodes: Annotated[list[Node], Field(min_length=1)]
    edges: list[Edge]
    input_schema: Object = Field(default_factory=dict)
    state_schema: Object = Field(default_factory=dict)
    policies: Policy = Field(default_factory=Policy)
    guards: list[Guard] = Field(default_factory=list)
    checkpoints: list[Object] = Field(default_factory=list)


class WorkflowV2(WorkflowV1):
    schema_version: Literal["0.2.0"]


class WorkflowV3(WorkflowV2):
    schema_version: Literal["0.3.0"]
    nodes: Annotated[list[NodeV3], Field(min_length=1)]


def model_for(version):
    if not isinstance(version, str):
        return WorkflowV1
    return {"0.1.0": WorkflowV1, "0.2.0": WorkflowV2, "0.3.0": WorkflowV3}.get(version, WorkflowV1)
