"""Bounded, value-free node review returned by the local explain command."""
from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypeAliasType

from .._skill_source import MAX_SKILL_FILE_BYTES
from ..retry_policy import MAX_RETRY_BACKOFF_MS
from .api import APIModel
from .inventory import Count, Digest

PAGE_SIZE = 20
MAX_PAGE_GRAPH_NODES = 10_000
MAX_PAGE_GRAPH_EDGES = 20_000
PageNumber = TypeAliasType("PageNumber", Annotated[int, Field(ge=1, le=MAX_PAGE_GRAPH_NODES // PAGE_SIZE)])
NodeIndex = TypeAliasType("NodeIndex", Annotated[int, Field(ge=0, le=MAX_PAGE_GRAPH_NODES - 1)])
OptionalNodeIndex = TypeAliasType("OptionalNodeIndex", NodeIndex | None)

Behavior = Literal["advance", "complete", "fail", "wait_for_approval", "http_action", "http_assertion",
                   "manual_binding_refused", "registered_connector", "record_verification", "record_only",
                   "parallel", "for_each", "sub_workflow", "wait_signal", "timer", "decision"]


class ReviewMatches(APIModel):
    count: Annotated[int, Field(ge=0, le=MAX_PAGE_GRAPH_NODES)]
    first_index: OptionalNodeIndex
    next_index: OptionalNodeIndex


class ReviewIndex(APIModel):
    approval_waits: ReviewMatches
    http_target_issues: ReviewMatches
    retrying_tool_calls: ReviewMatches


class GeneratedSource(APIModel):
    origin: Literal["generated_review"]
    line: None


class RecordedSource(APIModel):
    origin: Literal["recorded", "explicit", "inferred"]
    line: Annotated[int, Field(ge=1, le=MAX_SKILL_FILE_BYTES)]


class PageRetry(APIModel):
    max_attempts: Count
    backoff_ms: Annotated[int, Field(ge=0, le=MAX_RETRY_BACKOFF_MS)]


class PageTransitions(APIModel):
    success: OptionalNodeIndex
    failure: OptionalNodeIndex
    fallback: OptionalNodeIndex


class ReviewNode(APIModel):
    index: NodeIndex
    behavior: Behavior
    http_target_issue: Literal["missing_request", "missing_url", "invalid_url"] | None
    repair_pointer: Annotated[str, Field(pattern=r"^/nodes/[0-9]{1,4}/connector/request(/url)?$")] | None
    retry: PageRetry | None
    connector_metadata_only: bool
    source: GeneratedSource | RecordedSource | None
    transitions: PageTransitions


class WorkflowExplanationPage(APIModel):
    schema_version: Literal["skill2workflow-workflow-explanation-page-0.1.0"]
    workflow_checksum: Digest
    node_count: Annotated[int, Field(ge=1, le=MAX_PAGE_GRAPH_NODES)]
    edge_count: Annotated[int, Field(ge=0, le=MAX_PAGE_GRAPH_EDGES)]
    entry_index: NodeIndex
    page: PageNumber
    page_size: Literal[20]
    page_count: PageNumber
    next_page: PageNumber | None
    review_index: ReviewIndex
    nodes: list[ReviewNode] = Field(min_length=1, max_length=PAGE_SIZE)


MODELS = (WorkflowExplanationPage,)
