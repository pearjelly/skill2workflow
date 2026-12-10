"""Project the local draft and bundle contracts from the published diff model."""
import json
from typing import get_args

from skill2workflow.bundles import BUNDLE_ARCHIVE_DIFF_SCHEMA_VERSION, BUNDLE_DIFF_SCHEMA_VERSION
from skill2workflow.domain.dsl import WorkflowStatus
from skill2workflow.domain.mutations import WorkflowDiff
from skill2workflow.workflow_diff import DRAFT_DIFF_SCHEMA_VERSION, DRAFT_NODE_DIFF_FIELDS


def _ref(name):
    return {"$ref": "#/$defs/" + name}


def _field(model):
    # The pre-API schemas omit inferred titles and start with the JSON type.
    field = {key: model[key] for key in ("type", "minLength", "pattern", "enum", "$ref", "items", "uniqueItems")
             if key in model}
    if isinstance(field.get("items"), dict):
        field["items"] = _field(field["items"])
    return field


def _object(properties, order=("type", "additionalProperties", "required", "properties"), *, required=None):
    values = {"type": "object", "additionalProperties": False,
              "required": list(properties) if required is None else required, "properties": properties}
    return {name: values[name] for name in order}


def _local_diff_schema(version, title):
    model = WorkflowDiff.model_json_schema()
    revisions = model["$defs"]["ComparedRevision"]["properties"]
    record = {"version": _field(revisions["version"]), "status": {"type": "string", "enum": list(get_args(WorkflowStatus))}}
    digest = _field(revisions["checksum"])
    draft = version == DRAFT_DIFF_SCHEMA_VERSION
    archive = version == BUNDLE_ARCHIVE_DIFF_SCHEMA_VERSION
    record_name = "draft_record" if draft else "bundle_record"
    record["candidate_checksum" if draft else "sha256"] = digest
    if archive:
        record["sha256"] = {**digest, "description": "SHA-256 of the workflow.json member bytes."}
        record["bundle_sha256"] = {**digest, "description": "SHA-256 of the complete archive bytes."}

    model_fields = model["properties"]
    fields = {"schema_version": {"const": version}, "workflow_id": _field(model_fields["workflow_id"]),
              "from": _ref(record_name), "to": _ref(record_name), "changed": _field(model_fields["changed"])}
    if archive:
        fields["archive_changed"] = {"type": "boolean", "description": "Whether the complete verified archives have different SHA-256 digests."}
    fields["changes"] = _ref("changes")
    required = model["required"] + (["archive_changed"] if archive else [])

    definitions = {record_name: _object(record)}
    if draft:
        field_names = {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"enum": list(DRAFT_NODE_DIFF_FIELDS)}}
        definitions["node_detail"] = _object({"id": _field(revisions["version"]), "fields": field_names},
                                             ("type", "required", "additionalProperties", "properties"))
        fields["changed_node_fields"] = {"type": "array", "items": _ref("node_detail")}
        required.append("changed_node_fields")
    items = model["$defs"]["ItemChanges"]["properties"]
    # The older schemas accept empty names. The API requires nonempty identifiers.
    definitions["named_changes"] = _object({name: {**_field(field), "items": {"type": "string"}} for name, field in items.items()})
    changes = {name: _field(field) for name, field in model["$defs"]["StructuralChanges"]["properties"].items()}
    changes["sections"]["uniqueItems"] = True
    changes.update(nodes=_ref("named_changes"), edges=_ref("named_changes"))
    definitions["changes"] = _object(changes)
    name = version.removeprefix("skill2workflow-")
    return name + ".schema.json", {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://skill2workflow.dev/schemas/{name}.json",
        "title": title,
        **_object(fields, required=required),
        "$defs": definitions,
    }


def _legacy_format(value, key="", indent=0, *, block=False):
    """Keep the original compact leaf and wrapped structural schema bytes."""
    padding, inner = " " * indent, " " * (indent + 2)
    if key == "required" and block:
        return "[\n" + ",\n".join(inner + json.dumps(item) for item in value) + "\n" + padding + "]"
    if isinstance(value, dict) and (not indent or "properties" in value or key in ("$defs", "properties", "sections", "fields")):
        lines = [f"{json.dumps(name)}: {_legacy_format(field, name, indent + 2, block=key == 'changes')}"
                 for name, field in value.items()]
        if key == "fields":
            lines = [", ".join(lines[:-1]), lines[-1]]
        return "{\n" + ",\n".join(inner + line for line in lines) + "\n" + padding + "}"
    return json.dumps(value)


def workflow_diff_files():
    for version, title in (
        (DRAFT_DIFF_SCHEMA_VERSION, "Local Workflow Draft Diff"),
        (BUNDLE_DIFF_SCHEMA_VERSION, "Workflow Bundle Diff"),
        (BUNDLE_ARCHIVE_DIFF_SCHEMA_VERSION, "Workflow Bundle Diff with Archive Digests"),
    ):
        name, schema = _local_diff_schema(version, f"skill2workflow {title}")
        yield name, (_legacy_format(schema) + "\n").encode("utf-8")
