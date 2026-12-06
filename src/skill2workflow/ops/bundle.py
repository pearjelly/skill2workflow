"""Common wire representation for authoring directories and portable workflow ZIPs."""
import hashlib
import json

from .._json_values import unique_json_object, reject_constant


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
