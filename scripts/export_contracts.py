"""Export the same OpenAPI document served by the installed runtime."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from skill2workflow.api.__main__ import openapi_bytes
from scripts.response_schemas import responses
from skill2workflow.domain.schema import workflow_schema
from skill2workflow.domain.config import ServiceDocument
from skill2workflow.domain.recurring import IntervalDefinition, CalendarDefinition
from skill2workflow.domain.backup import BackupManifest
from skill2workflow.example_skills import EXAMPLE_WORKFLOW_NAMES
from skill2workflow.state_layout import MARKER
from skill2workflow.domain.retention import BackupPolicy, LegacyPolicy, CancellationPolicy, CurrentPolicy
from pydantic import TypeAdapter

WORKFLOW_VERSIONS = ("0.1.0", "0.2.0", "0.3.0")


def standalone(schema, filename, title):
    return {**schema, "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"https://skill2workflow.dev/schemas/{filename}", "title": title}


def retention_schemas():
    """Preserve the published standalone schemas' inline policy paths."""
    schemas = {}
    for policy in (BackupPolicy, LegacyPolicy, CancellationPolicy, CurrentPolicy):
        schema = TypeAdapter(policy).json_schema()
        properties = schema["properties"]
        key = properties["retention"]["$ref"].rsplit("/", 1)[-1]
        properties["retention"] = schema.pop("$defs")[key]
        name = properties["schema_version"]["const"].removeprefix("skill2workflow-")
        filename = f"{name}.schema.json"
        title = name.replace("-", " ")
        if policy is BackupPolicy:
            title = "local " + title
        schemas[filename] = standalone(schema, filename, f"skill2workflow {title}")
    return schemas


def recurring_schedule_schemas():
    """Keep the published inline schedule and trigger fragments and their version-specific fields."""
    schemas = {}
    for shape, title in ((IntervalDefinition, "recurring"), (CalendarDefinition, "calendar")):
        schema = TypeAdapter(shape).json_schema()
        definitions = schema.pop("$defs")
        fields = schema["properties"]
        for name in ("schedule", "trigger"):
            fields[name] = definitions[fields[name]["$ref"].rsplit("/", 1)[1]]
        version = fields["schema_version"]["const"].removeprefix("skill2workflow-schedule-")
        filename = f"recurring-schedule-{version}.schema.json"
        schemas[filename] = standalone(schema, filename, f"skill2workflow durable {title} schedule")
    return schemas


def backup_schema():
    schema = BackupManifest.model_json_schema()
    schema["properties"]["files"]["items"] = schema.pop("$defs")["BackupMember"]
    return standalone(schema, "state-backup-manifest-0.1.0.schema.json", "skill2workflow self-hosted state backup manifest")


def service_config_schema():
    """Keep the config's published local fragment and inline section paths."""
    schema = ServiceDocument.model_json_schema()
    definitions = schema.pop("$defs")
    for section, field in schema["properties"].items():
        if "$ref" in field:
            schema["properties"][section] = definitions.pop(field["$ref"].split("/")[-1])
    descriptor = definitions.pop("LarkTenantToken")
    descriptor["type"] = ["object", "null"]
    schema["properties"]["credentials"]["properties"]["lark_tenant_access_token"] = descriptor
    schema["properties"]["runtime"]["properties"]["recurring_dispatch_enabled"].pop("title", None)
    return standalone({**schema, "$defs": definitions}, "service-config-0.2.0.schema.json",
                      "skill2workflow self-hosted service configuration")


def workspace_catalog():
    node_types = {}
    for version in WORKFLOW_VERSIONS:
        node = workflow_schema(version)["$defs"]["node"]
        if "discriminator" in node:
            node_types[version] = list(node["discriminator"]["mapping"])
        else:
            node_types[version] = node["properties"]["type"]["enum"]
    return {"examples": EXAMPLE_WORKFLOW_NAMES, "nodeTypes": node_types}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--openapi", metavar="PATH", type=Path, help="Write just the current OpenAPI document")
    parser.add_argument("--workspace-catalog", action="store_true", help="Print the browser's versioned node types and examples")
    args = parser.parse_args()
    if args.workspace_catalog:
        print(json.dumps(workspace_catalog()))
        return 0
    if args.openapi is not None:
        args.openapi.write_bytes(openapi_bytes())
        return 0
    schemas = responses()
    schemas.update(retention_schemas())
    schemas.update(recurring_schedule_schemas())
    schemas["state-backup-manifest-0.1.0.schema.json"] = backup_schema()
    marker_name = "state-layout-marker-0.1.0.schema.json"
    schemas[marker_name] = standalone(MARKER.json_schema(), marker_name, "skill2workflow SQLite state layout marker")
    schemas["service-config-0.2.0.schema.json"] = service_config_schema()
    for version in WORKFLOW_VERSIONS:
        name = "workflow.schema.json" if version == "0.1.0" else f"workflow-{version}.schema.json"
        schemas[name] = workflow_schema(version)
    def write_or_check(filename, schema):
        path = ROOT / "schemas" / filename
        content = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.check:
            return path.is_file() and path.read_text(encoding="utf-8") == content
        path.write_text(content, encoding="utf-8")
        return True

    if not all(write_or_check(name, value) for name, value in schemas.items()):
        return 1
    wire = openapi_bytes()
    digest = hashlib.sha256(wire).hexdigest() + "\n"
    fingerprint = ROOT / "schemas/openapi.sha256"
    if args.check:
        return 0 if fingerprint.is_file() and fingerprint.read_text(encoding="ascii") == digest else 1
    fingerprint.write_text(digest, encoding="ascii")
    (ROOT / "schemas/openapi.json").write_bytes(wire)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
