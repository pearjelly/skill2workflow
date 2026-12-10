"""Export versioned JSON Schemas and the installed runtime's OpenAPI document."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from skill2workflow.api.__main__ import openapi_bytes
from scripts.diff_schemas import workflow_diff_files
from scripts.response_schemas import responses
from skill2workflow.domain.schema import workflow_schema
from skill2workflow.domain.config import ServiceDocument
from skill2workflow.domain.recurring import IntervalDefinition, CalendarDefinition
from skill2workflow.domain.backup import BackupManifest, WorkspaceBackupManifest
from scripts.workspace_catalog import workspace_catalog
from skill2workflow.frontmatter import MAX_DIAGNOSTIC_LINE, compile_diagnostic_profiles
from skill2workflow.state_layout import MARKER
from skill2workflow.domain.retention import BackupPolicy, LegacyPolicy, CancellationPolicy, CurrentPolicy
from pydantic import TypeAdapter

SCHEMA_DIRECTORY = ROOT / "schemas"
# Retain the stable repository path used by offline snapshot consumers.
SNAPSHOT_SCHEMA = "control-snapshot-0.1.0.schema.json"
SERVICE_CONFIG_SCHEMA = "service-config-0.2.0.schema.json"
WORKFLOW_SCHEMAS = {
    "0.1.0": "workflow.schema.json",
    "0.2.0": "workflow-0.2.0.schema.json",
    "0.3.0": "workflow-0.3.0.schema.json",
}
CHECKOUT_PROJECTIONS = (SNAPSHOT_SCHEMA, SERVICE_CONFIG_SCHEMA, WORKFLOW_SCHEMAS["0.1.0"])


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


def backup_schemas():
    result = {}
    for version, model in (("0.1.0", BackupManifest), ("0.2.0", WorkspaceBackupManifest)):
        schema = model.model_json_schema()
        items = schema["properties"]["files"]["items"]
        schema["properties"]["files"]["items"] = schema.pop("$defs")[items["$ref"].rsplit("/", 1)[-1]]
        filename = f"state-backup-manifest-{version}.schema.json"
        result[filename] = standalone(schema, filename, "skill2workflow self-hosted state backup manifest")
    return result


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


def contract_projections(response_schemas):
    schemas = {SNAPSHOT_SCHEMA: response_schemas[SNAPSHOT_SCHEMA]}
    schemas.update(retention_schemas())
    schemas.update(recurring_schedule_schemas())
    schemas.update(backup_schemas())
    marker_name = "state-layout-marker-0.1.0.schema.json"
    schemas[marker_name] = standalone(MARKER.json_schema(), marker_name, "skill2workflow SQLite state layout marker")
    schemas[SERVICE_CONFIG_SCHEMA] = service_config_schema()
    for version, name in WORKFLOW_SCHEMAS.items():
        schemas[name] = workflow_schema(version)
    return schemas


def schema_bytes(document):
    return (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def diagnostic_files():
    """Extend the original diagnostic template without changing its published byte format."""
    stem = "skill-compile-diagnostic-"
    template = (SCHEMA_DIRECTORY / (stem + "0.1.0.schema.json")).read_bytes().decode("utf-8")
    base = json.loads(template)
    fields = base["properties"]
    titles = (
        base["title"],
        "Extended source-free Skill compile failure diagnostic",
        *(base["title"] + f" with {kind} guidance" for kind in ("HTTP scheme", "HTTP target", "HTML comment", "numeric precision")),
    )
    for (schema, reasons), title in zip(compile_diagnostic_profiles(), titles, strict=True):
        version = schema.rsplit("-", 1)[1]
        payload = (template.replace(stem + "0.1.0", stem + version)
                   .replace(json.dumps(base["title"]), json.dumps(title), 1)
                   .replace(json.dumps(fields["code"]["enum"]), json.dumps(reasons), 1)
                   .replace(f'"maximum": {fields["line"]["maximum"]}', f'"maximum": {MAX_DIAGNOSTIC_LINE}', 1))
        yield stem + version + ".schema.json", payload.encode("utf-8")


def standalone_files():
    response_schemas = responses()
    files = {path.name: path.read_bytes() for path in SCHEMA_DIRECTORY.glob("*.schema.json")}
    files.update({name: schema_bytes(schema) for name, schema in response_schemas.items()})
    files.update(diagnostic_files())
    files.update(workflow_diff_files())
    files.update({name: schema_bytes(schema) for name, schema in contract_projections(response_schemas).items()})
    return files


def digest(payload):
    return (hashlib.sha256(payload).hexdigest() + "\n").encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--openapi", metavar="PATH", type=Path, help="Write just the current OpenAPI document")
    parser.add_argument("--workspace-catalog", action="store_true", help="Print the browser's versioned node types and examples")
    parser.add_argument("--output-directory", type=Path, help="Export all standalone contracts and OpenAPI to this directory")
    parser.add_argument("--verify-before-export", action="store_true",
                        help="Require current checkout projections and digests before writing --output-directory")
    args = parser.parse_args()
    if args.verify_before_export and (args.output_directory is None or args.check or args.openapi or args.workspace_catalog):
        parser.error("--verify-before-export requires --output-directory alone")
    if args.workspace_catalog:
        print(json.dumps(workspace_catalog()))
        return 0
    if args.openapi is not None:
        args.openapi.write_bytes(openapi_bytes())
        return 0
    files = standalone_files()
    checkout = {name: files[name] for name in CHECKOUT_PROJECTIONS}
    inventory = "".join(f"{hashlib.sha256(payload).hexdigest()}  {name}\n" for name, payload in sorted(files.items()))
    wire = openapi_bytes()
    metadata = {"openapi.sha256": digest(wire), "standalone.sha256": digest(inventory.encode("utf-8"))}
    if args.check or args.verify_before_export:
        for name, payload in sorted((checkout | metadata).items()):
            path = SCHEMA_DIRECTORY / name
            if not path.is_file() or path.read_bytes() != payload:
                print(f"contract export is out of date: {path.relative_to(ROOT)}", file=sys.stderr)
                return 1
        if args.check:
            return 0
    directory = args.output_directory or SCHEMA_DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    selected = (files if args.output_directory is not None else
                checkout | {name: files[name] for name in WORKFLOW_SCHEMAS.values()})
    for name, payload in (selected | metadata | {"openapi.json": wire}).items():
        (directory / name).write_bytes(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
