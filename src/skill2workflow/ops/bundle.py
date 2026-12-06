"""Common wire representation for authoring directories and portable workflow ZIPs."""
import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field

from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..domain.api import APIModel, Yes
from ..domain.dsl import Name, WorkflowStatus
from ..domain.inventory import Count, Digest, LocalRunId
from ..models import ExecutionStatus

from .._json_values import unique_json_object, reject_constant


BUNDLE_SCHEMA_VERSION = "skill2workflow-workflow-bundle-0.1.0"


class MemberDigest(APIModel):
    bytes: Annotated[int, Field(ge=1, le=MAX_WORKFLOW_ARTIFACT_BYTES)]
    sha256: Digest


class WorkflowFile(MemberDigest):
    path: Literal["workflow.json"]


class BundledWorkflow(MemberDigest):
    id: Name
    version: Name
    schema_version: Literal["0.1.0", "0.2.0", "0.3.0"]
    status: WorkflowStatus


class HygieneCheck(APIModel):
    status: Literal["passed"]
    findings: Annotated[int, Field(ge=0, le=0, json_schema_extra={"const": 0})]


class BundleManifest(APIModel):
    model_config = {"title": "skill2workflow Workflow Bundle Manifest"}
    schema_version: Literal[BUNDLE_SCHEMA_VERSION]
    workflow: BundledWorkflow
    files: Annotated[list[WorkflowFile], Field(min_length=1, max_length=1)]
    connectors: Annotated[list[Name], Field(json_schema_extra={"uniqueItems": True})]
    secret_hygiene: HygieneCheck


BUNDLE_RUN_SUMMARY_SCHEMA_VERSION = "skill2workflow-workflow-bundle-summary-0.1.0"


class BundleEvidence(APIModel):
    bundle_verified: Yes
    side_effects_authorized: bool
    bundle_sha256: Digest


class BundleRunSummary(APIModel):
    model_config = {"title": "skill2workflow value-free Workflow Bundle run summary"}
    schema_version: Literal[BUNDLE_RUN_SUMMARY_SCHEMA_VERSION]
    run_id: LocalRunId
    workflow_id: Name
    workflow_version: Name
    status: ExecutionStatus
    current_node: Name
    event_count: Count
    node_result_count: Count
    bundle_run: BundleEvidence


def bundle_manifest(workflow, member):
    nodes = workflow.get("nodes")
    connector_ids = set()
    if isinstance(nodes, list):
        for node in nodes:
            connector = node.get("connector") if isinstance(node, dict) else None
            if isinstance(connector, dict) and connector.get("id"):
                connector_ids.add(str(connector["id"]))
    return {"schema_version": BUNDLE_SCHEMA_VERSION, "workflow": workflow_manifest(workflow, member), "files": [member],
            "connectors": sorted(connector_ids), "secret_hygiene": {"status": "passed", "findings": 0}}


def parse_member(raw):
    value = json.loads(raw.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_json_object)
    if not isinstance(value, dict):
        raise ValueError("artifact member must be a JSON object")
    return value


def file_manifest(name, raw):
    return {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def workflow_manifest(workflow, member):
    metadata = workflow["workflow"]
    return {"id": str(metadata.get("id") or ""), "version": str(metadata.get("version") or ""),
            "status": str(metadata.get("status") or ""), "schema_version": str(workflow.get("schema_version") or ""),
            "bytes": member["bytes"], "sha256": member["sha256"]}
