"""Command line interface for skill2workflow."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .authoring_artifacts import (
    create_authoring_artifacts,
    load_verified_authoring_workflow,
    preflight_authoring_repair,
    repair_authoring_artifacts,
    verify_authoring_artifacts,
)
from .audit_evidence import export_audit_evidence, verify_audit_evidence_file
from .backup import (
    build_backup_retention_plan,
    create_state_backup,
    list_state_backups,
    restore_state_backup,
    verify_state_backup,
)
from .bundles import (
    diff_workflow_bundles,
    create_workflow_bundle,
    load_verified_workflow_bundle,
    load_verified_workflow_bundle_with_report,
    verify_workflow_bundle,
)
from .compiler import compile_ir_to_workflow, summarize_skill_compile, validate_workflow, validate_workflow_structured, validate_workflow_notices
from .connectors import ConnectorRuntime
from .control_plane import LocalControlPlane
from .credentials import load_credential_file
from .dashboard import build_control_snapshot, build_workflow_inventory_from_control
from .explain import build_workflow_explanation, render_workflow_explanation_text
from .preflight import build_workflow_preflight, render_workflow_preflight_text
from .executor import LocalExecutor
from .live_snapshot import fetch_live_control_snapshot, write_private_snapshot
from .migration import inspect_state_upgrade, upgrade_state
from .parser import parse_skill_file
from .quickstart import initialize_quickstart_workspace
from .retention import apply_state_retention, inspect_state_retention
from .schedules import LocalScheduleRunner
from .service import load_service_config, serve_runtime_service
from .service_bootstrap import initialize_service_workspace, rotate_service_token
from .service_doctor import diagnose_service
from .go_live import assess_go_live
from .tenant_credentials import check_lark_tenant_credential
from .service_client import (
    fetch_audit_consistency,
    fetch_audit_events,
    fetch_recurring_schedule_list,
    fetch_recurring_schedule_dispatches,
    fetch_recurring_schedule_dispatch_page,
    fetch_recurring_schedule_dispatch_review,
    fetch_workflow_artifact_report,
    fetch_workflow_inventory,
    fetch_backup_readiness,
    fetch_backup_inventory,
    fetch_backup_inventory_page,
    fetch_backup_retention_plan,
    fetch_retention_readiness,
    fetch_operational_readiness,
    fetch_service_probe,
    wait_for_service_ready,
    fetch_audit_integrity,
    fetch_runtime_info,
    fetch_workflow_diff,
    fetch_workflow_explanation,
    fetch_workflow_preflight,
    fetch_run_detail,
    fetch_run_list,
    fetch_run_page,
    fetch_support_bundle,
    post_recurring_schedule_state,
    post_recurring_schedule_create,
    post_recurring_schedule_dispatch_review,
    put_recurring_schedule_update,
    patch_recurring_schedule,
    delete_recurring_schedule,
    post_run_cancel,
    post_run_resume,
    post_workflow_release,
    post_workflow_release_preflight,
    post_workflow_release_target_review,
    post_workflow_promotion,
    post_workflow_deprecation,
    post_workflow_trigger,
)
from .systemd_service import write_systemd_service_unit
from .telemetry import OperationalEventLogger
from .triggers import normalize_trigger_input
from .visualizer import apply_litegraph_edits_to_workflow, workflow_to_litegraph
from .webhooks import serve_webhook_requests
from .external_connectors import load_external_connector
from .ui import serve_ui
from .frontmatter import (
    FrontmatterError, SkillHttpUrlError, SkillNumberPrecisionError,
    format_frontmatter_error, format_skill_http_url_error, format_number_precision_error,
)


MAX_CLI_JSON_DOCUMENT_BYTES = 8 * 1024 * 1024
BUNDLE_RUN_ADMISSION_SCHEMA_VERSION = "skill2workflow-workflow-bundle-run-0.1.0"
BUNDLE_RUN_SUMMARY_SCHEMA_VERSION = "skill2workflow-workflow-bundle-summary-0.1.0"


def _skill_error_message(error):
    if isinstance(error, SkillHttpUrlError):
        return format_skill_http_url_error(error)
    if isinstance(error, SkillNumberPrecisionError):
        return format_number_precision_error(error)
    return str(error)


def main(argv=None) -> int:
    """Run the CLI and turn operator-input failures into stable exit codes."""

    try:
        return _main(argv)
    except (OSError, UnicodeError, ValueError) as error:
        print(format_frontmatter_error(error) if isinstance(error, FrontmatterError) else _skill_error_message(error), file=sys.stderr)
        return 1


def _http_preflight_options(command):
    profile = command.add_mutually_exclusive_group()
    profile.add_argument("--http-request-checks", action="store_true",
                         help="Check HTTP endpoints, request metadata, origin policies, bodies and input mappings offline")
    profile.add_argument("--http-mapping-checks", action="store_true",
                         help="Check HTTP input mappings without the static request review")


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="skill2workflow")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Print the installed package version and exit",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse_cmd = subparsers.add_parser("parse", help="Parse SKILL.md into Skill IR")
    parse_cmd.add_argument("skill", type=Path)

    compile_cmd = subparsers.add_parser("compile", help="Compile SKILL.md into Workflow DSL")
    compile_cmd.add_argument("skill", type=Path)
    compile_cmd.add_argument("--legacy-inference", action="store_true",
                             help="Use original substring rules for unannotated steps in this draft")
    compile_cmd.add_argument("-o", "--output", type=Path)
    compile_cmd.add_argument(
        "--review",
        action="store_true",
        help="Emit a source-free compiler-inference review (with -o, print only the review)",
    )

    authoring_export_cmd = subparsers.add_parser(
        "authoring-export",
        help="Compile SKILL.md into a private workflow, review, and LiteGraph artifact set",
    )
    authoring_export_cmd.add_argument("skill", type=Path)
    authoring_export_cmd.add_argument("--output-dir", type=Path, required=True)

    authoring_verify_cmd = subparsers.add_parser(
        "authoring-verify",
        help="Verify a private local workflow, review, and LiteGraph artifact set",
    )
    authoring_verify_cmd.add_argument("output_dir", type=Path)

    authoring_repair_cmd = subparsers.add_parser(
        "authoring-repair",
        help="Rebuild a local authoring set from SKILL.md after making an explicit sibling backup",
    )
    authoring_repair_cmd.add_argument("skill", type=Path)
    authoring_repair_cmd.add_argument("output_dir", type=Path)
    authoring_repair_cmd.add_argument("--backup-dir", type=Path, required=True)
    authoring_repair_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="Compile and verify a replacement without changing either directory",
    )

    authoring_bundle_cmd = subparsers.add_parser(
        "authoring-bundle",
        help="Verify a private local authoring set, then create a portable Workflow Bundle",
    )
    authoring_bundle_cmd.add_argument("output_dir", type=Path)
    authoring_bundle_cmd.add_argument("-o", "--output", type=Path, required=True)
    authoring_bundle_cmd.add_argument(
        "--force",
        action="store_true",
        help="Atomically replace an existing regular output bundle",
    )

    authoring_publish_cmd = subparsers.add_parser(
        "authoring-publish",
        help="Verify a private local authoring set, then publish it to a local control plane",
    )
    authoring_publish_cmd.add_argument("output_dir", type=Path)
    authoring_publish_cmd.add_argument(
        "--state-dir", type=Path, default=Path(".skill2workflow")
    )
    authoring_publish_cmd.add_argument(
        "--storage", choices=["json", "sqlite"], default="sqlite"
    )

    validate_cmd = subparsers.add_parser("validate", help="Validate a Workflow DSL JSON file")
    validate_cmd.add_argument("workflow", type=Path)
    validate_cmd.add_argument("--format", choices=["text", "json"], default="text")

    explain_cmd = subparsers.add_parser(
        "explain",
        help="Show a bounded, side-effect-free execution plan for a Workflow DSL file",
    )
    explain_cmd.add_argument("workflow", type=Path)
    explain_cmd.add_argument("--draft-review", action="store_true",
                             help="Read a legacy draft with an omitted HTTP request")
    explain_cmd.add_argument("--format", choices=["json", "text"], default="json")

    preflight_cmd = subparsers.add_parser(
        "preflight",
        help="Check trigger input and connector mappings without executing a workflow",
    )
    _http_preflight_options(preflight_cmd)
    preflight_cmd.add_argument("workflow", type=Path)
    preflight_cmd.add_argument("--input", type=Path)
    preflight_cmd.add_argument("--format", choices=["json", "text"], default="json")

    bundle_create_cmd = subparsers.add_parser(
        "bundle-create",
        help="Create a deterministic, secret-checked Workflow DSL bundle",
    )
    bundle_create_cmd.add_argument("workflow", type=Path)
    bundle_create_cmd.add_argument("-o", "--output", type=Path, required=True)
    bundle_create_cmd.add_argument(
        "--force",
        action="store_true",
        help="Atomically replace an existing regular output file",
    )

    bundle_verify_cmd = subparsers.add_parser(
        "bundle-verify",
        help="Verify a Workflow DSL bundle without extracting or executing it",
    )
    bundle_verify_cmd.add_argument("bundle", type=Path)

    bundle_publish_cmd = subparsers.add_parser(
        "bundle-publish",
        help="Verify a Workflow DSL bundle, then publish it to a local control plane",
    )
    bundle_publish_cmd.add_argument("bundle", type=Path)
    bundle_publish_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    bundle_publish_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    bundle_diff_cmd = subparsers.add_parser(
        "bundle-diff",
        help="Compare two verified Workflow DSL bundles without printing values",
    )
    bundle_diff_cmd.add_argument("from_bundle", type=Path)
    bundle_diff_cmd.add_argument("to_bundle", type=Path)

    bundle_preflight_cmd = subparsers.add_parser(
        "bundle-preflight",
        help="Verify a Workflow DSL bundle and check trigger input without side effects",
    )
    _http_preflight_options(bundle_preflight_cmd)
    bundle_preflight_cmd.add_argument("bundle", type=Path)
    bundle_preflight_cmd.add_argument("--input", type=Path)
    bundle_preflight_cmd.add_argument("--format", choices=["json", "text"], default="json")

    bundle_run_cmd = subparsers.add_parser(
        "bundle-run",
        help="Verify a Workflow DSL bundle, then run it through the local executor",
    )
    bundle_run_cmd.add_argument("bundle", type=Path)
    bundle_run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    bundle_run_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    bundle_run_cmd.add_argument("--input", type=Path)
    bundle_run_cmd.add_argument(
        "--allow-side-effects",
        action="store_true",
        help="Explicitly authorize connector side effects for this local run",
    )
    bundle_run_cmd.add_argument(
        "--format",
        choices=["json", "text"],
        default=None,
        help="Format admission failures (JSON is stable for automation)",
    )
    bundle_run_cmd.add_argument(
        "--summary",
        action="store_true",
        help="Print a value-free run summary instead of the complete run state",
    )
    bundle_run_cmd.add_argument("--credential-file", type=Path)
    bundle_run_cmd.add_argument(
        "--connector-fixture",
        type=Path,
        help="Explicitly load one local connector fixture for this process",
    )

    visualize_cmd = subparsers.add_parser("visualize", help="Convert Workflow DSL JSON into LiteGraph JSON")
    visualize_cmd.add_argument("workflow", type=Path)
    visualize_cmd.add_argument("--run-state", type=Path)
    visualize_cmd.add_argument("-o", "--output", type=Path)

    write_back_cmd = subparsers.add_parser("write-back", help="Apply safe LiteGraph edits back to Workflow DSL")
    write_back_cmd.add_argument("workflow", type=Path)
    write_back_cmd.add_argument("litegraph", type=Path)
    write_back_cmd.add_argument("-o", "--output", type=Path)
    write_back_cmd.add_argument("--export-draft", action="store_true",
                                help="Export a recovery draft preserving existing ill-typed HTTP fields. Use a new output file.")

    run_cmd = subparsers.add_parser("run", help="Run a Workflow DSL JSON file")
    run_cmd.add_argument("workflow", type=Path)
    run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    run_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    run_cmd.add_argument("--credential-file", type=Path)
    run_cmd.add_argument(
        "--connector-fixture",
        type=Path,
        help="Explicitly load one local connector fixture for this process",
    )

    resume_cmd = subparsers.add_parser("resume", help="Resume a waiting run")
    resume_cmd.add_argument("run_id")
    resume_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    resume_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    resume_cmd.add_argument("--credential-file", type=Path)
    resume_cmd.add_argument("--reject", action="store_true")
    resume_cmd.add_argument(
        "--connector-fixture",
        type=Path,
        help="Explicitly load one local connector fixture for this process",
    )

    runs_cmd = subparsers.add_parser("runs", help="List local runs")
    runs_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    runs_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    runs_cmd.add_argument("--limit", type=int, help="Return the newest bounded run window (1-1000)")

    show_cmd = subparsers.add_parser("show", help="Show a local run detail")
    show_cmd.add_argument("run_id")
    show_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    show_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    publish_cmd = subparsers.add_parser("publish", help="Publish an immutable Workflow DSL version")
    publish_cmd.add_argument("workflow", type=Path)
    publish_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    publish_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    deprecate_cmd = subparsers.add_parser("deprecate", help="Deprecate a published workflow version")
    deprecate_cmd.add_argument("workflow_id")
    deprecate_cmd.add_argument("--version", required=True)
    deprecate_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    deprecate_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    promote_cmd = subparsers.add_parser(
        "promote", help="Point a stable alias at a published workflow version"
    )
    promote_cmd.add_argument("workflow_id")
    promote_cmd.add_argument("--version", required=True)
    promote_cmd.add_argument("--alias", default="production")
    promote_cmd.add_argument(
        "--expected-current-version",
        default="",
        help="Require the alias to still point at this version before promotion",
    )
    promote_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    promote_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    workflows_cmd = subparsers.add_parser("workflows", help="List published workflow versions")
    workflows_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    workflows_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    workflows_cmd.add_argument(
        "--limit",
        type=int,
        help="Return a compact redacted inventory window (1-100)",
    )

    workflow_artifacts_cmd = subparsers.add_parser(
        "workflow-artifacts",
        help="Inspect published workflow registry and artifact consistency",
    )
    workflow_artifacts_cmd.add_argument(
        "--state-dir", type=Path, default=Path(".skill2workflow")
    )
    workflow_artifacts_cmd.add_argument(
        "--storage", choices=["json", "sqlite"], default="sqlite"
    )

    workflow_cmd = subparsers.add_parser("workflow", help="Show a published workflow version")
    workflow_cmd.add_argument("workflow_id")
    workflow_cmd.add_argument("--version", required=True)
    workflow_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    workflow_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    workflow_diff_cmd = subparsers.add_parser(
        "workflow-diff", help="Compare two published workflow versions without printing values"
    )
    workflow_diff_cmd.add_argument("workflow_id")
    workflow_diff_cmd.add_argument("--from-version", required=True)
    workflow_diff_cmd.add_argument("--to-version", required=True)
    workflow_diff_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    workflow_diff_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    run_published_cmd = subparsers.add_parser("run-published", help="Run a published workflow version")
    run_published_cmd.add_argument("workflow_id")
    run_published_cmd.add_argument("--version", required=True)
    run_published_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    run_published_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    run_published_cmd.add_argument("--credential-file", type=Path)

    trigger_cmd = subparsers.add_parser("trigger", help="Trigger a published workflow through the local API")
    trigger_cmd.add_argument("workflow_id")
    trigger_cmd.add_argument("--version", required=True)
    trigger_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    trigger_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    trigger_cmd.add_argument("--source", default="local-cli")
    trigger_cmd.add_argument("--idempotency-key", default="")
    trigger_cmd.add_argument("--input", type=Path, help="JSON object with trigger input metadata")
    trigger_cmd.add_argument("--credential-file", type=Path)

    schedule_add_cmd = subparsers.add_parser("schedule-add", help="Add or replace a local schedule definition")
    schedule_add_cmd.add_argument("schedule", type=Path)
    schedule_add_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedule_add_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    schedules_cmd = subparsers.add_parser("schedules", help="List local schedule definitions")
    schedules_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedules_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    schedules_cmd.add_argument("--limit", type=int, help="Return a compact newest window (1-1000)")

    schedule_dispatches_cmd = subparsers.add_parser(
        "schedule-dispatches",
        help="List durable recurring-schedule dispatch records",
    )
    schedule_dispatches_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedule_dispatches_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    schedule_dispatches_cmd.add_argument("--schedule-id", default="")
    schedule_dispatches_cmd.add_argument("--limit", type=int, help="Return a compact newest window (1-1000)")

    schedule_dispatch_review_cmd = subparsers.add_parser(
        "schedule-dispatch-review",
        help="Record an explicit review of one uncertain recurring dispatch",
    )
    schedule_dispatch_review_cmd.add_argument("dispatch_id")
    schedule_dispatch_review_cmd.add_argument("--expected-completed-at", required=True)
    schedule_dispatch_review_cmd.add_argument(
        "--outcome",
        required=True,
        choices=["effect_confirmed", "effect_not_observed", "no_conclusion"],
    )
    schedule_dispatch_review_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedule_dispatch_review_cmd.add_argument("--storage", choices=["sqlite"], default="sqlite")

    schedule_dispatch_review_get_cmd = subparsers.add_parser(
        "schedule-dispatch-review-get",
        help="Read one persisted uncertain recurring dispatch review",
    )
    schedule_dispatch_review_get_cmd.add_argument("dispatch_id")
    schedule_dispatch_review_get_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedule_dispatch_review_get_cmd.add_argument("--storage", choices=["sqlite"], default="sqlite")

    for command, help_text in (
        ("schedule-enable", "Enable a durable recurring schedule"),
        ("schedule-disable", "Disable a durable recurring schedule"),
    ):
        schedule_state_cmd = subparsers.add_parser(command, help=help_text)
        schedule_state_cmd.add_argument("schedule_id")
        schedule_state_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
        schedule_state_cmd.add_argument("--storage", choices=["sqlite"], default="sqlite")

    schedule_run_due_cmd = subparsers.add_parser(
        "schedule-run-due",
        help="Run due local schedules through the trigger boundary",
    )
    schedule_run_due_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    schedule_run_due_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    schedule_run_due_cmd.add_argument("--now", required=True, help="ISO-8601 timestamp used for deterministic due checks")
    schedule_run_due_cmd.add_argument(
        "--max-items",
        type=int,
        help="Process at most this many due schedules (1-100)",
    )
    schedule_run_due_cmd.add_argument("--credential-file", type=Path)

    webhook_server_cmd = subparsers.add_parser(
        "webhook-server",
        help="Serve local webhook requests for published workflow triggers",
    )
    webhook_server_cmd.add_argument("--host", default="127.0.0.1")
    webhook_server_cmd.add_argument("--port", type=int, default=8080)
    webhook_server_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    webhook_server_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    webhook_server_cmd.add_argument("--credential-file", type=Path)
    webhook_server_cmd.add_argument("--once", action="store_true", help="Handle one request and then exit")

    ui_cmd = subparsers.add_parser(
        "ui",
        help="Serve the static authoring and control-plane UI on loopback",
    )
    ui_cmd.add_argument("--host", default="127.0.0.1")
    ui_cmd.add_argument("--port", type=int, default=4173)
    ui_cmd.add_argument("--once", action="store_true", help="Handle one request and then exit")
    ui_cmd.add_argument(
        "--service-url",
        help="Optional service origin for the read-only live control snapshot proxy",
    )
    ui_cmd.add_argument(
        "--auth-token-file",
        type=Path,
        help="Owner-only service Bearer token file used only by the live snapshot proxy",
    )

    service_cmd = subparsers.add_parser(
        "service",
        help="Run the validated self-hosted single-tenant service boundary",
    )
    service_cmd.add_argument("--config", type=Path, required=True)

    service_doctor_cmd = subparsers.add_parser(
        "service-doctor",
        help="Check self-hosted service readiness without starting it",
    )
    service_doctor_cmd.add_argument("--config", type=Path, required=True)

    service_go_live_cmd = subparsers.add_parser(
        "service-go-live-check",
        help="Compose local Doctor, service probe, and protected operational readiness",
    )
    service_go_live_cmd.add_argument("--config", type=Path, required=True)
    service_go_live_cmd.add_argument("--service-url", required=True)
    service_go_live_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_go_live_cmd.add_argument(
        "--verify-lark-tenant-credential",
        action="store_true",
        help="Explicitly perform one value-free Feishu China credential preflight after local Doctor passes",
    )

    lark_credential_check_cmd = subparsers.add_parser(
        "service-lark-tenant-credential-check",
        help="Explicitly validate configured Feishu China tenant credentials",
    )
    lark_credential_check_cmd.add_argument("--config", type=Path, required=True)

    service_init_cmd = subparsers.add_parser(
        "service-init",
        help="Create a secure non-overwriting self-hosted service workspace",
    )
    service_init_cmd.add_argument("--root", type=Path, required=True)
    service_init_cmd.add_argument("--host", default="127.0.0.1")
    service_init_cmd.add_argument("--port", type=int, default=8080)
    service_init_cmd.add_argument(
        "--lark-app-id",
        help="Optional Feishu China App ID; requires --lark-app-secret-handle",
    )
    service_init_cmd.add_argument(
        "--lark-app-secret-handle",
        help="Private credential filename containing the Feishu App Secret; never accepts its value",
    )
    service_init_cmd.add_argument(
        "--http-allowed-origin",
        dest="http_allowed_origins",
        action="append",
        metavar="ORIGIN",
        help="Allow one exact built-in HTTP origin; repeat for multiple origins",
    )

    service_token_rotate_cmd = subparsers.add_parser(
        "service-token-rotate",
        help="Atomically rotate the local self-hosted service ingress token",
    )
    service_token_rotate_cmd.add_argument("--config", type=Path, required=True)

    systemd_unit_cmd = subparsers.add_parser(
        "systemd-unit",
        help="Write a hardened non-overwriting Linux systemd service unit",
    )
    systemd_unit_cmd.add_argument("--config", type=Path, required=True)
    systemd_unit_cmd.add_argument("--output", type=Path, required=True)
    systemd_unit_cmd.add_argument("--service-user", required=True)
    systemd_unit_cmd.add_argument("--service-group")
    systemd_unit_cmd.add_argument("--executable", type=Path, required=True)

    quickstart_cmd = subparsers.add_parser(
        "quickstart",
        help="Create a secure service workspace with one waiting example workflow",
    )
    quickstart_cmd.add_argument("--root", type=Path, required=True)
    quickstart_cmd.add_argument("--host", default="127.0.0.1")
    quickstart_cmd.add_argument("--port", type=int, default=8080)
    quickstart_cmd.add_argument(
        "--skill",
        type=Path,
        help="Optional local SKILL.md to compile into the new controlled workspace",
    )
    quickstart_cmd.add_argument("--input", type=Path, help="Non-secret JSON object for the initial controlled run")
    quickstart_cmd.add_argument("--dry-run", action="store_true", help="Preview input and mapping readiness without creating a workspace")

    backup_cmd = subparsers.add_parser(
        "backup",
        help="Create a verified offline backup of self-hosted SQLite state",
    )
    backup_cmd.add_argument("--state-dir", type=Path, required=True)
    backup_cmd.add_argument("--output-dir", type=Path, required=True)

    backup_verify_cmd = subparsers.add_parser(
        "backup-verify",
        help="Verify a self-hosted SQLite state backup",
    )
    backup_verify_cmd.add_argument("--backup-dir", type=Path, required=True)

    backup_list_cmd = subparsers.add_parser(
        "backup-list",
        help="List bounded local SQLite backup integrity summaries",
    )
    backup_list_cmd.add_argument("--parent-dir", type=Path, required=True)
    backup_list_cmd.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Return the newest backup summaries (1-1000; default 100)",
    )

    backup_retention_plan_cmd = subparsers.add_parser(
        "backup-retention-plan",
        help="Plan bounded local backup expiration without deleting backups",
    )
    backup_retention_plan_cmd.add_argument("policy", type=Path)
    backup_retention_plan_cmd.add_argument("--parent-dir", type=Path, required=True)
    backup_retention_plan_cmd.add_argument(
        "--limit",
        type=int,
        default=1000,
        help="Inspect up to 1000 backup sets; truncation blocks the plan",
    )

    restore_cmd = subparsers.add_parser(
        "restore",
        help="Restore a verified backup into a new state directory",
    )
    restore_cmd.add_argument("--backup-dir", type=Path, required=True)
    restore_cmd.add_argument("--state-dir", type=Path, required=True)

    state_upgrade_plan_cmd = subparsers.add_parser(
        "state-upgrade-plan",
        help="Inspect whether self-hosted SQLite state requires an upgrade",
    )
    state_upgrade_plan_cmd.add_argument("--state-dir", type=Path, required=True)

    state_upgrade_cmd = subparsers.add_parser(
        "state-upgrade",
        help="Back up and copy legacy SQLite state into the current layout",
    )
    state_upgrade_cmd.add_argument("--state-dir", type=Path, required=True)
    state_upgrade_cmd.add_argument("--output-dir", type=Path, required=True)
    state_upgrade_cmd.add_argument("--backup-dir", type=Path, required=True)

    retention_plan_cmd = subparsers.add_parser(
        "state-retention-plan",
        help="Inspect aggregate data eligible for copy-on-write retention",
    )
    retention_plan_cmd.add_argument("policy", type=Path)
    retention_plan_cmd.add_argument("--state-dir", type=Path, required=True)

    retention_apply_cmd = subparsers.add_parser(
        "state-retention-apply",
        help="Publish a verified retained copy of stopped SQLite state",
    )
    retention_apply_cmd.add_argument("policy", type=Path)
    retention_apply_cmd.add_argument("--state-dir", type=Path, required=True)
    retention_apply_cmd.add_argument("--output-dir", type=Path, required=True)

    resume_published_cmd = subparsers.add_parser("resume-published", help="Resume a waiting published run")
    resume_published_cmd.add_argument("run_id")
    resume_published_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    resume_published_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    resume_published_cmd.add_argument("--credential-file", type=Path)
    resume_published_cmd.add_argument("--reject", action="store_true")

    cancel_run_cmd = subparsers.add_parser(
        "cancel-run",
        help="Request idempotent cancellation of a published run",
    )
    cancel_run_cmd.add_argument("run_id")
    cancel_run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    cancel_run_cmd.add_argument("--storage", choices=["sqlite"], default="sqlite")

    service_resume_cmd = subparsers.add_parser(
        "service-resume",
        help="Approve or reject one waiting run through the authenticated service",
    )
    service_resume_cmd.add_argument("run_id")
    service_resume_cmd.add_argument("--service-url", required=True)
    service_resume_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_resume_cmd.add_argument("--reject", action="store_true")

    service_cancel_cmd = subparsers.add_parser(
        "service-cancel",
        help="Request cooperative cancellation through the authenticated service",
    )
    service_cancel_cmd.add_argument("run_id")
    service_cancel_cmd.add_argument("--service-url", required=True)
    service_cancel_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_show_cmd = subparsers.add_parser(
        "service-show",
        help="Show one redacted run detail through the authenticated service",
    )
    service_show_cmd.add_argument("run_id")
    service_show_cmd.add_argument("--detail-version", choices=("0.1.0", "0.2.0"),
                                  help="Require this version of the run detail report")
    service_show_cmd.add_argument("--service-url", required=True)
    service_show_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_runs_cmd = subparsers.add_parser(
        "service-runs",
        help="List bounded redacted run summaries through the authenticated service",
    )
    service_runs_cmd.add_argument("--service-url", required=True)
    service_runs_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_run_page_cmd = subparsers.add_parser(
        "service-run-page",
        help="List filtered cursor-paged redacted runs through the authenticated service",
    )
    service_run_page_cmd.add_argument("--service-url", required=True)
    service_run_page_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_run_page_cmd.add_argument("--status", default="")
    service_run_page_cmd.add_argument("--workflow-id", default="")
    service_run_page_cmd.add_argument("--cursor", default="")
    service_run_page_cmd.add_argument("--max-items", type=int, default=100)

    service_schedules_cmd = subparsers.add_parser(
        "service-recurring-schedules",
        help="List bounded recurring schedules through the authenticated service",
    )
    service_schedules_cmd.add_argument("--service-url", required=True)
    service_schedules_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_dispatches_cmd = subparsers.add_parser(
        "service-recurring-dispatches",
        help="List bounded recurring dispatch evidence through the authenticated service",
    )
    service_dispatches_cmd.add_argument("--service-url", required=True)
    service_dispatches_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_dispatches_cmd.add_argument("--schedule-id", default="")

    service_dispatch_page_cmd = subparsers.add_parser(
        "service-recurring-dispatch-page",
        help="Page recurring dispatch evidence through the authenticated service",
    )
    service_dispatch_page_cmd.add_argument("--service-url", required=True)
    service_dispatch_page_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_dispatch_page_cmd.add_argument("--schedule-id", default="")
    service_dispatch_page_cmd.add_argument("--cursor", default="")
    service_dispatch_page_cmd.add_argument("--max-items", type=int, default=100)

    service_dispatch_review_cmd = subparsers.add_parser(
        "service-recurring-dispatch-review",
        help="Record an explicit review of one uncertain recurring dispatch through the authenticated service",
    )
    service_dispatch_review_cmd.add_argument("dispatch_id")
    service_dispatch_review_cmd.add_argument("--expected-completed-at", required=True)
    service_dispatch_review_cmd.add_argument(
        "--outcome",
        required=True,
        choices=["effect_confirmed", "effect_not_observed", "no_conclusion"],
    )
    service_dispatch_review_cmd.add_argument("--service-url", required=True)
    service_dispatch_review_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_dispatch_review_get_cmd = subparsers.add_parser(
        "service-recurring-dispatch-review-get",
        help="Read one persisted uncertain recurring dispatch review through the authenticated service",
    )
    service_dispatch_review_get_cmd.add_argument("dispatch_id")
    service_dispatch_review_get_cmd.add_argument("--service-url", required=True)
    service_dispatch_review_get_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_artifacts_cmd = subparsers.add_parser(
        "service-workflow-artifacts",
        help="Inspect bounded workflow artifact consistency through the authenticated service",
    )
    service_artifacts_cmd.add_argument("--service-url", required=True)
    service_artifacts_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_backup_cmd = subparsers.add_parser(
        "service-backup-readiness",
        help="Check offline SQLite backup readiness through the authenticated service",
    )
    service_backup_cmd.add_argument("--service-url", required=True)
    service_backup_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_backup_inventory_cmd = subparsers.add_parser(
        "service-backup-inventory",
        help="List bounded redacted offline backups through the authenticated service",
    )
    service_backup_inventory_cmd.add_argument("--service-url", required=True)
    service_backup_inventory_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_backup_inventory_cmd.add_argument("--max-items", type=int, default=100)

    service_backup_inventory_page_cmd = subparsers.add_parser(
        "service-backup-inventory-page",
        help="Page redacted offline backups through the authenticated service",
    )
    service_backup_inventory_page_cmd.add_argument("--service-url", required=True)
    service_backup_inventory_page_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_backup_inventory_page_cmd.add_argument("--cursor", default="")
    service_backup_inventory_page_cmd.add_argument("--max-items", type=int, default=100)

    service_retention_cmd = subparsers.add_parser(
        "service-retention-readiness",
        help="Check retention policy readiness through the authenticated service",
    )
    service_retention_cmd.add_argument("policy", type=Path)
    service_retention_cmd.add_argument("--service-url", required=True)
    service_retention_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_backup_retention_cmd = subparsers.add_parser(
        "service-backup-retention-plan",
        help="Plan bounded remote backup expiration without deleting backups",
    )
    service_backup_retention_cmd.add_argument("policy", type=Path)
    service_backup_retention_cmd.add_argument("--service-url", required=True)
    service_backup_retention_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_operational_cmd = subparsers.add_parser(
        "service-operational-readiness",
        help="Show aggregate operational readiness through the authenticated service",
    )
    service_operational_cmd.add_argument("--service-url", required=True)
    service_operational_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_probe_cmd = subparsers.add_parser(
        "service-probe",
        help="Probe service health and readiness for deployment automation",
    )
    service_probe_cmd.add_argument("--service-url", required=True)

    service_wait_cmd = subparsers.add_parser(
        "service-wait",
        help="Wait for service readiness for deployment cutover",
    )
    service_wait_cmd.add_argument("--service-url", required=True)
    service_wait_cmd.add_argument(
        "--timeout-seconds",
        type=float,
        default=60.0,
        help="Maximum wait time (0 through 300 seconds; default: 60)",
    )
    service_wait_cmd.add_argument(
        "--poll-interval-seconds",
        type=float,
        default=1.0,
        help="Delay between probes (greater than 0 through 10 seconds; default: 1)",
    )

    service_integrity_cmd = subparsers.add_parser(
        "service-audit-integrity",
        help="Verify the SQLite audit chain through the authenticated service",
    )
    service_integrity_cmd.add_argument("--service-url", required=True)
    service_integrity_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_runtime_cmd = subparsers.add_parser(
        "service-runtime-info",
        help="Show runtime version and compatibility metadata through the authenticated service",
    )
    service_runtime_cmd.add_argument("--service-url", required=True)
    service_runtime_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_workflows_cmd = subparsers.add_parser(
        "service-workflows",
        help="List bounded published Workflow DSL versions through the authenticated service",
    )
    service_workflows_cmd.add_argument("--service-url", required=True)
    service_workflows_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_diff_cmd = subparsers.add_parser(
        "service-workflow-diff",
        help="Compare two published Workflow DSL versions through the authenticated service",
    )
    service_diff_cmd.add_argument("workflow_id")
    service_diff_cmd.add_argument("--from-version", required=True)
    service_diff_cmd.add_argument("--to-version", required=True)
    service_diff_cmd.add_argument("--service-url", required=True)
    service_diff_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_explain_cmd = subparsers.add_parser(
        "service-workflow-explain",
        help="Show a bounded, value-free execution plan through the authenticated service",
    )
    service_explain_cmd.add_argument("workflow_id")
    service_explain_cmd.add_argument("--version", required=True)
    service_explain_cmd.add_argument("--service-url", required=True)
    service_explain_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_preflight_cmd = subparsers.add_parser(
        "service-workflow-preflight",
        help="Check trigger input and mappings through the authenticated service",
    )
    _http_preflight_options(service_preflight_cmd)
    service_preflight_cmd.add_argument("--format", choices=["json", "text"], default="json")
    service_preflight_cmd.add_argument("workflow_id")
    service_preflight_cmd.add_argument("--version", required=True)
    service_preflight_cmd.add_argument("--input", type=Path)
    service_preflight_cmd.add_argument("--service-url", required=True)
    service_preflight_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_release_cmd = subparsers.add_parser(
        "service-workflow-publish",
        help="Publish one Workflow DSL document through the authenticated service",
    )
    service_release_cmd.add_argument("workflow", type=Path)
    service_release_cmd.add_argument("--service-url", required=True)
    service_release_cmd.add_argument("--auth-token-file", type=Path, required=True)

    bundle_release_preflight_cmd = subparsers.add_parser(
        "bundle-service-release-preflight", help="Review a verified bundle under the service HTTP policy"
    )
    bundle_release_preflight_cmd.add_argument("bundle", type=Path)
    bundle_release_preflight_cmd.add_argument("--service-url", required=True)
    bundle_release_preflight_cmd.add_argument("--auth-token-file", type=Path, required=True)
    bundle_release_preflight_cmd.set_defaults(func=cmd_bundle_service_release_preflight)

    service_release_preflight_cmd = subparsers.add_parser(
        "service-workflow-release-preflight",
        help="Validate one unpublished Workflow DSL document through the authenticated service",
    )
    service_release_preflight_cmd.add_argument("workflow", type=Path)
    service_release_preflight_cmd.add_argument("--service-url", required=True)
    service_release_preflight_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_release_target_review_cmd = subparsers.add_parser(
        "service-workflow-release-target-review",
        help="Review a Workflow DSL publication target through the authenticated service",
    )
    service_release_target_review_cmd.add_argument("workflow", type=Path)
    service_release_target_review_cmd.add_argument("--service-url", required=True)
    service_release_target_review_cmd.add_argument(
        "--auth-token-file", type=Path, required=True
    )

    authoring_service_release_preflight_cmd = subparsers.add_parser(
        "authoring-service-release-preflight",
        help="Verify a private authoring set, then preflight it through the authenticated service",
    )
    for command in (service_release_preflight_cmd, authoring_service_release_preflight_cmd, bundle_release_preflight_cmd):
        command.add_argument("--http-request-checks", action="store_true", help="Review requests under the service HTTP policy")
        command.add_argument("--input", type=Path)
        command.add_argument("--format", choices=["json", "text"], default="json")
    authoring_service_release_preflight_cmd.add_argument("output_dir", type=Path)
    authoring_service_release_preflight_cmd.add_argument("--service-url", required=True)
    authoring_service_release_preflight_cmd.add_argument(
        "--auth-token-file", type=Path, required=True
    )

    authoring_service_release_target_review_cmd = subparsers.add_parser(
        "authoring-service-release-target-review",
        help="Verify an authoring set, then review its publication target through the authenticated service",
    )
    authoring_service_release_target_review_cmd.add_argument("output_dir", type=Path)
    authoring_service_release_target_review_cmd.add_argument("--service-url", required=True)
    authoring_service_release_target_review_cmd.add_argument(
        "--auth-token-file", type=Path, required=True
    )

    authoring_service_publish_cmd = subparsers.add_parser(
        "authoring-service-publish",
        help="Verify a private authoring set, then publish it through the authenticated service",
    )
    authoring_service_publish_cmd.add_argument("output_dir", type=Path)
    authoring_service_publish_cmd.add_argument("--service-url", required=True)
    authoring_service_publish_cmd.add_argument(
        "--auth-token-file", type=Path, required=True
    )

    service_promotion_cmd = subparsers.add_parser(
        "service-workflow-promote",
        help="Promote one published Workflow DSL version through the authenticated service",
    )
    service_promotion_cmd.add_argument("workflow_id")
    service_promotion_cmd.add_argument("--version", required=True)
    service_promotion_cmd.add_argument("--alias", default="production")
    service_promotion_cmd.add_argument(
        "--expected-current-version",
        default="",
        help="Require the alias to still point at this version before promotion",
    )
    service_promotion_cmd.add_argument("--service-url", required=True)
    service_promotion_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_deprecation_cmd = subparsers.add_parser(
        "service-workflow-deprecate",
        help="Deprecate one published Workflow DSL version through the authenticated service",
    )
    service_deprecation_cmd.add_argument("workflow_id")
    service_deprecation_cmd.add_argument("--version", required=True)
    service_deprecation_cmd.add_argument(
        "--expected-checksum",
        default="",
        help="Require the observed published artifact checksum before deprecation",
    )
    service_deprecation_cmd.add_argument(
        "--expected-alias",
        dest="expected_aliases",
        action="append",
        help="Require the observed alias set before deprecation; repeat for multiple aliases",
    )
    service_deprecation_cmd.add_argument("--service-url", required=True)
    service_deprecation_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_trigger_cmd = subparsers.add_parser(
        "service-trigger",
        help="Trigger one published workflow through the authenticated service",
    )
    service_trigger_cmd.add_argument("workflow_id")
    service_trigger_cmd.add_argument("--version", required=True)
    service_trigger_cmd.add_argument("--service-url", required=True)
    service_trigger_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_trigger_cmd.add_argument(
        "--idempotency-key",
        required=True,
        help="Stable retry key; required to prevent duplicate remote runs",
    )
    service_trigger_cmd.add_argument("--source", default="service-cli")
    service_trigger_cmd.add_argument(
        "--input",
        type=Path,
        help="JSON object with bounded non-secret trigger input metadata",
    )

    for command, help_text in (
        ("service-schedule-enable", "Enable one recurring schedule through the authenticated service"),
        ("service-schedule-disable", "Disable one recurring schedule through the authenticated service"),
    ):
        service_schedule_state_cmd = subparsers.add_parser(command, help=help_text)
        service_schedule_state_cmd.add_argument("schedule_id")
        service_schedule_state_cmd.add_argument(
            "--expected-next-run-at",
            help="Last observed next_run_at; rejects stale enable/disable requests",
        )
        service_schedule_state_cmd.add_argument("--service-url", required=True)
        service_schedule_state_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_create_cmd = subparsers.add_parser(
        "service-recurring-schedule-add",
        help="Create or replay one recurring schedule through the authenticated service",
    )
    service_schedule_create_cmd.add_argument("schedule", type=Path)
    service_schedule_create_cmd.add_argument("--service-url", required=True)
    service_schedule_create_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_update_cmd = subparsers.add_parser(
        "service-recurring-schedule-update",
        help="Update one recurring schedule without resetting dispatch progress",
    )
    service_schedule_update_cmd.add_argument("schedule_id")
    service_schedule_update_cmd.add_argument("schedule", type=Path)
    service_schedule_update_cmd.add_argument(
        "--expected-next-run-at",
        required=True,
        help="Last observed next_run_at; prevents stale updates from overwriting progress",
    )
    service_schedule_update_cmd.add_argument("--service-url", required=True)
    service_schedule_update_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_patch_cmd = subparsers.add_parser(
        "service-recurring-schedule-patch",
        help="Patch safe recurring schedule fields without replacing trigger input",
    )
    service_schedule_patch_cmd.add_argument("schedule_id")
    service_schedule_patch_cmd.add_argument(
        "schedule",
        type=Path,
        help="JSON object containing only safe fields: workflow_id, version, starts_at, interval_seconds, missed_run_policy, enabled",
    )
    service_schedule_patch_cmd.add_argument(
        "--expected-next-run-at",
        required=True,
        help="Last observed next_run_at; prevents stale patches from overwriting progress",
    )
    service_schedule_patch_cmd.add_argument("--service-url", required=True)
    service_schedule_patch_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_delete_cmd = subparsers.add_parser(
        "service-recurring-schedule-delete",
        help="Retire one disabled recurring schedule through the authenticated service",
    )
    service_schedule_delete_cmd.add_argument("schedule_id")
    service_schedule_delete_cmd.add_argument(
        "--expected-next-run-at",
        required=True,
        help="Last observed next_run_at; prevents stale deletion from removing a changed schedule",
    )
    service_schedule_delete_cmd.add_argument("--service-url", required=True)
    service_schedule_delete_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_support_cmd = subparsers.add_parser(
        "service-support-bundle",
        help="Write a bounded redacted support bundle through the authenticated service",
    )
    service_support_cmd.add_argument("--service-url", required=True)
    service_support_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_support_cmd.add_argument("--output", type=Path, required=True)

    service_audit_cmd = subparsers.add_parser(
        "service-audit-consistency",
        help="Inspect run/audit consistency through the authenticated service",
    )
    service_audit_cmd.add_argument("--service-url", required=True)
    service_audit_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_audit_cmd.add_argument(
        "--run-id",
        default="",
        help="Inspect one run when the global bounded report is truncated",
    )

    service_audit_events_cmd = subparsers.add_parser(
        "service-audit-events",
        help="List bounded redacted audit events through the authenticated service",
    )
    service_audit_events_cmd.add_argument("--service-url", required=True)
    service_audit_events_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_audit_events_cmd.add_argument("--max-items", type=int, default=100)
    service_audit_events_cmd.add_argument("--cursor", default="")
    service_audit_events_cmd.add_argument("--workflow-id", default="")
    service_audit_events_cmd.add_argument("--workflow-version", default="")
    service_audit_events_cmd.add_argument("--run-id", default="")
    service_audit_events_cmd.add_argument("--event-type", default="")

    control_runs_cmd = subparsers.add_parser("control-runs", help="List control-plane run summaries")
    control_runs_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    control_runs_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    control_runs_cmd.add_argument("--limit", type=int, help="Return the newest bounded run window (1-1000)")

    control_run_cmd = subparsers.add_parser("control-run", help="Show a control-plane run detail")
    control_run_cmd.add_argument("run_id")
    control_run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    control_run_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    audit_cmd = subparsers.add_parser("audit", help="List control plane audit events")
    audit_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    audit_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    audit_cmd.add_argument("--workflow-id", default="")
    audit_cmd.add_argument("--version", default="")
    audit_cmd.add_argument("--run-id", default="")
    audit_cmd.add_argument("--event-type", default="")
    audit_cmd.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Return only the newest matching events (1-1000)",
    )

    audit_consistency_cmd = subparsers.add_parser(
        "audit-consistency",
        help="Compare durable run state with control-plane audit evidence",
    )
    audit_consistency_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    audit_consistency_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    audit_consistency_cmd.add_argument("--run-id", default="")

    audit_verify_cmd = subparsers.add_parser(
        "audit-verify",
        help="Verify the SQLite audit evidence chain without printing events",
    )
    audit_verify_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    audit_verify_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")

    audit_evidence_cmd = subparsers.add_parser(
        "audit-evidence",
        help="Export one bounded redacted audit page after SQLite chain verification",
    )
    audit_evidence_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    audit_evidence_cmd.add_argument("--output", type=Path, required=True)
    audit_evidence_cmd.add_argument("--max-items", type=int, default=100)
    audit_evidence_cmd.add_argument("--workflow-id", default="")
    audit_evidence_cmd.add_argument("--workflow-version", default="")
    audit_evidence_cmd.add_argument("--run-id", default="")
    audit_evidence_cmd.add_argument("--event-type", default="")

    audit_evidence_verify_cmd = subparsers.add_parser(
        "audit-evidence-verify",
        help="Validate one private bounded audit-evidence envelope without printing events",
    )
    audit_evidence_verify_cmd.add_argument("path", type=Path)

    connectors_cmd = subparsers.add_parser("connectors", help="List connector manifests")
    connectors_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    connectors_cmd.add_argument(
        "--connector-fixture",
        type=Path,
        help="Explicitly load one local connector fixture for manifest inspection",
    )

    control_snapshot_cmd = subparsers.add_parser(
        "control-snapshot",
        help="Export a read-only control-plane snapshot for the local UI",
    )
    control_snapshot_cmd.add_argument("--state-dir", type=Path)
    control_snapshot_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    control_snapshot_cmd.add_argument("--service-url")
    control_snapshot_cmd.add_argument("--auth-token-file", type=Path)
    control_snapshot_cmd.add_argument(
        "--max-items",
        type=int,
        default=None,
        help="Bound an offline snapshot to the newest items (1-1000)",
    )
    control_snapshot_cmd.add_argument("-o", "--output", type=Path)


    # Bind command handlers without changing argument construction.
    subparsers.choices['parse'].set_defaults(func=cmd_parse)
    subparsers.choices['compile'].set_defaults(func=cmd_compile)
    subparsers.choices['authoring-export'].set_defaults(func=cmd_authoring_export)
    subparsers.choices['authoring-verify'].set_defaults(func=cmd_authoring_verify)
    subparsers.choices['authoring-repair'].set_defaults(func=cmd_authoring_repair)
    subparsers.choices['authoring-bundle'].set_defaults(func=cmd_authoring_bundle)
    subparsers.choices['authoring-publish'].set_defaults(func=cmd_authoring_publish)
    subparsers.choices['validate'].set_defaults(func=cmd_validate)
    subparsers.choices['explain'].set_defaults(func=cmd_explain)
    subparsers.choices['preflight'].set_defaults(func=cmd_preflight)
    subparsers.choices['bundle-create'].set_defaults(func=cmd_bundle_create)
    subparsers.choices['bundle-verify'].set_defaults(func=cmd_bundle_verify)
    subparsers.choices['bundle-publish'].set_defaults(func=cmd_bundle_publish)
    subparsers.choices['bundle-diff'].set_defaults(func=cmd_bundle_diff)
    subparsers.choices['bundle-preflight'].set_defaults(func=cmd_bundle_preflight)
    subparsers.choices['bundle-run'].set_defaults(func=cmd_bundle_run)
    subparsers.choices['visualize'].set_defaults(func=cmd_visualize)
    subparsers.choices['write-back'].set_defaults(func=cmd_write_back)
    subparsers.choices['run'].set_defaults(func=cmd_run)
    subparsers.choices['resume'].set_defaults(func=cmd_resume)
    subparsers.choices['runs'].set_defaults(func=cmd_runs)
    subparsers.choices['show'].set_defaults(func=cmd_show)
    subparsers.choices['publish'].set_defaults(func=cmd_publish)
    subparsers.choices['deprecate'].set_defaults(func=cmd_deprecate)
    subparsers.choices['promote'].set_defaults(func=cmd_promote)
    subparsers.choices['workflows'].set_defaults(func=cmd_workflows)
    subparsers.choices['workflow-artifacts'].set_defaults(func=cmd_workflow_artifacts)
    subparsers.choices['workflow'].set_defaults(func=cmd_workflow)
    subparsers.choices['workflow-diff'].set_defaults(func=cmd_workflow_diff)
    subparsers.choices['run-published'].set_defaults(func=cmd_run_published)
    subparsers.choices['trigger'].set_defaults(func=cmd_trigger)
    subparsers.choices['schedule-add'].set_defaults(func=cmd_schedule_add)
    subparsers.choices['schedules'].set_defaults(func=cmd_schedules)
    subparsers.choices['schedule-dispatches'].set_defaults(func=cmd_schedule_dispatches)
    subparsers.choices['schedule-dispatch-review'].set_defaults(func=cmd_schedule_dispatch_review)
    subparsers.choices['schedule-dispatch-review-get'].set_defaults(func=cmd_schedule_dispatch_review_get)
    subparsers.choices['schedule-enable'].set_defaults(func=cmd_schedule_enable)
    subparsers.choices['schedule-disable'].set_defaults(func=cmd_schedule_disable)
    subparsers.choices['schedule-run-due'].set_defaults(func=cmd_schedule_run_due)
    subparsers.choices['webhook-server'].set_defaults(func=cmd_webhook_server)
    subparsers.choices['ui'].set_defaults(func=cmd_ui)
    subparsers.choices['service'].set_defaults(func=cmd_service)
    subparsers.choices['service-doctor'].set_defaults(func=cmd_service_doctor)
    subparsers.choices['service-go-live-check'].set_defaults(func=cmd_service_go_live_check)
    subparsers.choices['service-lark-tenant-credential-check'].set_defaults(func=cmd_service_lark_tenant_credential_check)
    subparsers.choices['service-init'].set_defaults(func=cmd_service_init)
    subparsers.choices['service-token-rotate'].set_defaults(func=cmd_service_token_rotate)
    subparsers.choices['systemd-unit'].set_defaults(func=cmd_systemd_unit)
    subparsers.choices['quickstart'].set_defaults(func=cmd_quickstart)
    subparsers.choices['backup'].set_defaults(func=cmd_backup)
    subparsers.choices['backup-verify'].set_defaults(func=cmd_backup_verify)
    subparsers.choices['backup-list'].set_defaults(func=cmd_backup_list)
    subparsers.choices['backup-retention-plan'].set_defaults(func=cmd_backup_retention_plan)
    subparsers.choices['restore'].set_defaults(func=cmd_restore)
    subparsers.choices['state-upgrade-plan'].set_defaults(func=cmd_state_upgrade_plan)
    subparsers.choices['state-upgrade'].set_defaults(func=cmd_state_upgrade)
    subparsers.choices['state-retention-plan'].set_defaults(func=cmd_state_retention_plan)
    subparsers.choices['state-retention-apply'].set_defaults(func=cmd_state_retention_apply)
    subparsers.choices['resume-published'].set_defaults(func=cmd_resume_published)
    subparsers.choices['cancel-run'].set_defaults(func=cmd_cancel_run)
    subparsers.choices['service-resume'].set_defaults(func=cmd_service_resume)
    subparsers.choices['service-cancel'].set_defaults(func=cmd_service_cancel)
    subparsers.choices['service-show'].set_defaults(func=cmd_service_show)
    subparsers.choices['service-runs'].set_defaults(func=cmd_service_runs)
    subparsers.choices['service-run-page'].set_defaults(func=cmd_service_run_page)
    subparsers.choices['service-recurring-schedules'].set_defaults(func=cmd_service_recurring_schedules)
    subparsers.choices['service-recurring-dispatches'].set_defaults(func=cmd_service_recurring_dispatches)
    subparsers.choices['service-recurring-dispatch-page'].set_defaults(func=cmd_service_recurring_dispatch_page)
    subparsers.choices['service-recurring-dispatch-review'].set_defaults(func=cmd_service_recurring_dispatch_review)
    subparsers.choices['service-recurring-dispatch-review-get'].set_defaults(func=cmd_service_recurring_dispatch_review_get)
    subparsers.choices['service-workflow-artifacts'].set_defaults(func=cmd_service_workflow_artifacts)
    subparsers.choices['service-backup-readiness'].set_defaults(func=cmd_service_backup_readiness)
    subparsers.choices['service-backup-inventory'].set_defaults(func=cmd_service_backup_inventory)
    subparsers.choices['service-backup-inventory-page'].set_defaults(func=cmd_service_backup_inventory_page)
    subparsers.choices['service-retention-readiness'].set_defaults(func=cmd_service_retention_readiness)
    subparsers.choices['service-backup-retention-plan'].set_defaults(func=cmd_service_backup_retention_plan)
    subparsers.choices['service-operational-readiness'].set_defaults(func=cmd_service_operational_readiness)
    subparsers.choices['service-probe'].set_defaults(func=cmd_service_probe)
    subparsers.choices['service-wait'].set_defaults(func=cmd_service_wait)
    subparsers.choices['service-audit-integrity'].set_defaults(func=cmd_service_audit_integrity)
    subparsers.choices['service-runtime-info'].set_defaults(func=cmd_service_runtime_info)
    subparsers.choices['service-workflows'].set_defaults(func=cmd_service_workflows)
    subparsers.choices['service-workflow-diff'].set_defaults(func=cmd_service_workflow_diff)
    subparsers.choices['service-workflow-explain'].set_defaults(func=cmd_service_workflow_explain)
    subparsers.choices['service-workflow-preflight'].set_defaults(func=cmd_service_workflow_preflight)
    subparsers.choices['service-workflow-publish'].set_defaults(func=cmd_service_workflow_publish)
    subparsers.choices['service-workflow-release-preflight'].set_defaults(func=cmd_service_workflow_release_preflight)
    subparsers.choices['service-workflow-release-target-review'].set_defaults(func=cmd_service_workflow_release_target_review)
    subparsers.choices['authoring-service-release-preflight'].set_defaults(func=cmd_authoring_service_release_preflight)
    subparsers.choices['authoring-service-release-target-review'].set_defaults(func=cmd_authoring_service_release_target_review)
    subparsers.choices['authoring-service-publish'].set_defaults(func=cmd_authoring_service_publish)
    subparsers.choices['service-workflow-promote'].set_defaults(func=cmd_service_workflow_promote)
    subparsers.choices['service-workflow-deprecate'].set_defaults(func=cmd_service_workflow_deprecate)
    subparsers.choices['service-trigger'].set_defaults(func=cmd_service_trigger)
    subparsers.choices['service-schedule-enable'].set_defaults(func=cmd_service_schedule_enable)
    subparsers.choices['service-schedule-disable'].set_defaults(func=cmd_service_schedule_disable)
    subparsers.choices['service-recurring-schedule-add'].set_defaults(func=cmd_service_recurring_schedule_add)
    subparsers.choices['service-recurring-schedule-update'].set_defaults(func=cmd_service_recurring_schedule_update)
    subparsers.choices['service-recurring-schedule-patch'].set_defaults(func=cmd_service_recurring_schedule_patch)
    subparsers.choices['service-recurring-schedule-delete'].set_defaults(func=cmd_service_recurring_schedule_delete)
    subparsers.choices['service-support-bundle'].set_defaults(func=cmd_service_support_bundle)
    subparsers.choices['service-audit-consistency'].set_defaults(func=cmd_service_audit_consistency)
    subparsers.choices['service-audit-events'].set_defaults(func=cmd_service_audit_events)
    subparsers.choices['control-runs'].set_defaults(func=cmd_control_runs)
    subparsers.choices['control-run'].set_defaults(func=cmd_control_run)
    subparsers.choices['audit'].set_defaults(func=cmd_audit)
    subparsers.choices['audit-consistency'].set_defaults(func=cmd_audit_consistency)
    subparsers.choices['audit-verify'].set_defaults(func=cmd_audit_verify)
    subparsers.choices['audit-evidence'].set_defaults(func=cmd_audit_evidence)
    subparsers.choices['audit-evidence-verify'].set_defaults(func=cmd_audit_evidence_verify)
    subparsers.choices['connectors'].set_defaults(func=cmd_connectors)
    subparsers.choices['control-snapshot'].set_defaults(func=cmd_control_snapshot)

    args = parser.parse_args(argv)
    return args.func(args)


def cmd_parse(args: argparse.Namespace) -> int:
    _print_json(parse_skill_file(args.skill))
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    ir = parse_skill_file(args.skill)
    workflow = compile_ir_to_workflow(ir, legacy_inference=args.legacy_inference)
    review = summarize_skill_compile(ir, workflow)
    if args.output:
        args.output.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.review:
        _print_json(review if args.output else {"workflow": workflow, "review": review})
    elif not args.output:
        _print_json(workflow)
    return 0


def cmd_authoring_export(args: argparse.Namespace) -> int:
    _print_json(create_authoring_artifacts(args.skill, args.output_dir))
    return 0


def cmd_authoring_verify(args: argparse.Namespace) -> int:
    report = verify_authoring_artifacts(args.output_dir)
    _print_json(report)
    return 0 if report["valid"] else 1


def cmd_authoring_repair(args: argparse.Namespace) -> int:
    operation = (
        preflight_authoring_repair
        if args.dry_run
        else repair_authoring_artifacts
    )
    _print_json(
        operation(
            args.skill,
            args.output_dir,
            args.backup_dir,
        )
    )
    return 0


def cmd_authoring_bundle(args: argparse.Namespace) -> int:
    _print_json(
        create_workflow_bundle(
            load_verified_authoring_workflow(args.output_dir),
            args.output,
            overwrite=args.force,
        )
    )
    return 0


def cmd_authoring_publish(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir,
            storage=args.storage,
        ).publish_workflow(load_verified_authoring_workflow(args.output_dir))
    )


def cmd_validate(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    structured_errors = validate_workflow_structured(workflow)
    if args.format == "json":
        _print_json(
            {
                "valid": not structured_errors,
                "schema_version": workflow.get("schema_version"),
                "errors": structured_errors,
                "notices": validate_workflow_notices(workflow),
            }
        )
        return 1 if structured_errors else 0
    errors = [str(error["message"]) for error in structured_errors]
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("valid")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    if getattr(args, "draft_review", False):
        from .explain import build_draft_explanation
        explanation = build_draft_explanation(workflow)
    else:
        explanation = build_workflow_explanation(workflow)
    if args.format == "text":
        print(render_workflow_explanation_text(explanation), end="")
    else:
        _print_json(explanation)
    return 0


def _local_preflight(args, workflow, supplied):
    hints = {} if args.format == "text" else None
    report = build_workflow_preflight(
        workflow, supplied, input_present=args.input is not None, http_request_checks=args.http_request_checks,
        http_mapping_checks=args.http_mapping_checks, mapping_hints=hints,
    )
    return _print_preflight(args, report, workflow, supplied, hints)


def _print_preflight(args, report, workflow=None, supplied=None, hints=None):
    if args.format == "text":
        draft = workflow or {}
        print(render_workflow_preflight_text(report, local_nodes=draft.get("nodes", ()),
                                             input_schema=draft.get("input_schema"), local_input=supplied,
                                             mapping_hints=hints), end="")
    else:
        _print_json(report)
    return 0 if report["ready"] else 1


def cmd_preflight(args: argparse.Namespace) -> int:
    return _local_preflight(args, _load_json(args.workflow), _load_json(args.input) if args.input else None)


def cmd_bundle_create(args: argparse.Namespace) -> int:
    result = create_workflow_bundle(
        _load_json(args.workflow),
        args.output,
        overwrite=args.force,
    )
    _print_json(result)
    return 0


def cmd_bundle_verify(args: argparse.Namespace) -> int:
    report = verify_workflow_bundle(args.bundle)
    _print_json(report)
    return 0 if report["valid"] else 1


def cmd_bundle_publish(args: argparse.Namespace) -> int:
    workflow = load_verified_workflow_bundle(args.bundle)
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir,
            storage=args.storage,
        ).publish_workflow(workflow)
    )


def cmd_bundle_diff(args: argparse.Namespace) -> int:
    _print_json(diff_workflow_bundles(args.from_bundle, args.to_bundle))
    return 0


def cmd_bundle_preflight(args: argparse.Namespace) -> int:
    return _local_preflight(args, load_verified_workflow_bundle(args.bundle), _load_bundle_input(args.input))


def cmd_bundle_run(args: argparse.Namespace) -> int:
    workflow, bundle_report = load_verified_workflow_bundle_with_report(args.bundle)
    input_value = _load_bundle_input(args.input)
    preflight = build_workflow_preflight(
        workflow,
        input_value=input_value,
        input_present=args.input is not None,
    )
    if not preflight["ready"]:
        if args.format == "text":
            print(render_workflow_preflight_text(preflight), end="")
        else:
            _print_json(preflight)
        return 1
    if (
        preflight["summary"]["side_effecting_node_count"] > 0
        and not args.allow_side_effects
    ):
        if args.format == "json":
            _print_json(_bundle_run_consent_report(preflight, bundle_report))
        else:
            print(
                "bundle-run requires --allow-side-effects for workflows with connector side effects",
                file=sys.stderr,
            )
        return 1
    context = {
        "bundle_run": {
            "bundle_verified": True,
            "side_effects_authorized": bool(args.allow_side_effects),
            "bundle_sha256": str(bundle_report["bundle_sha256"]),
        }
    }
    if args.input is not None:
        context["input"] = input_value
    result = LocalExecutor(
        args.state_dir,
        storage=args.storage,
        credential_provider=_credential_provider(args),
        connector_runtime=_connector_runtime(args),
    ).run(workflow, context=context)
    _print_json(_bundle_run_summary(result) if args.summary else result)
    return 0


def cmd_visualize(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    errors = validate_workflow(workflow)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    run_state = _load_json(args.run_state) if args.run_state else None
    graph = workflow_to_litegraph(workflow, run_state=run_state)
    if args.output:
        args.output.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        _print_json(graph)
    return 0


def cmd_write_back(args: argparse.Namespace) -> int:
    try:
        updated = _write_back_workflow(_load_json(args.workflow), _load_json(args.litegraph), export_draft=args.export_draft)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.output:
        document = json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False)
        with args.output.open("x" if args.export_draft else "w", encoding="utf-8") as stream:
            stream.write(document)
    else:
        _print_json(updated)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    errors = validate_workflow(workflow)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    _print_json(
        LocalExecutor(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
            connector_runtime=_connector_runtime(args),
        ).run(workflow)
    )
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    state = LocalExecutor(
        args.state_dir,
        storage=args.storage,
        credential_provider=_credential_provider(args),
        connector_runtime=_connector_runtime(args),
    ).resume(args.run_id, approved=not args.reject)
    _print_json(state)
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalExecutor(args.state_dir, storage=args.storage).list_runs(
            limit=args.limit
        )
    )


def cmd_show(args: argparse.Namespace) -> int:
    _print_json(LocalExecutor(args.state_dir, storage=args.storage).get_run(args.run_id))
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).publish_workflow(
            _load_json(args.workflow)
        )
    )


def cmd_deprecate(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).deprecate_workflow(
            args.workflow_id, args.version
        )
    )


def cmd_promote(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).promote_workflow(
            args.workflow_id,
            args.version,
            alias=args.alias,
            expected_current_version=args.expected_current_version,
        )
    )


def cmd_workflows(args: argparse.Namespace) -> int:
    control = LocalControlPlane(args.state_dir, storage=args.storage)
    if args.limit is None:
        _print_json(control.list_workflows())
        return 0
    return _control_action(
        lambda: build_workflow_inventory_from_control(
            control, max_items=args.limit
        )
    )


def cmd_workflow_artifacts(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir, storage=args.storage
        ).inspect_workflow_artifacts()
    )


def cmd_workflow(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).get_workflow(
            args.workflow_id, args.version
        )
    )


def cmd_workflow_diff(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).diff_workflow_versions(
            args.workflow_id, args.from_version, args.to_version
        )
    )


def cmd_run_published(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
        ).run_published_workflow(
            args.workflow_id, args.version
        )
    )


def cmd_trigger(args: argparse.Namespace) -> int:
    return _control_action(lambda: _trigger_workflow(args))


def cmd_schedule_add(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(args.state_dir, storage=args.storage).add_schedule(
            _load_json(args.schedule)
        )
    )


def cmd_schedules(args: argparse.Namespace) -> int:
    runner = LocalScheduleRunner(args.state_dir, storage=args.storage)
    if args.limit is None:
        _print_json(runner.list_schedules())
        return 0
    return _control_action(lambda: runner.list_schedules_bounded(args.limit))


def cmd_schedule_dispatches(args: argparse.Namespace) -> int:
    runner = LocalScheduleRunner(args.state_dir, storage=args.storage)
    if args.limit is None:
        return _control_action(
            lambda: runner.list_dispatches(schedule_id=args.schedule_id)
        )
    return _control_action(
        lambda: runner.list_dispatches_bounded(
            args.limit, schedule_id=args.schedule_id
        )
    )


def cmd_schedule_dispatch_review(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(
            args.state_dir,
            storage=args.storage,
        ).review_uncertain_dispatch(
            args.dispatch_id,
            expected_completed_at=args.expected_completed_at,
            outcome=args.outcome,
        )
    )


def cmd_schedule_dispatch_review_get(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(
            args.state_dir,
            storage=args.storage,
        ).get_dispatch_review(args.dispatch_id)
    )


def cmd_schedule_enable(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(
            args.state_dir,
            storage=args.storage,
        ).set_recurring_enabled(
            args.schedule_id,
            enabled=args.command == "schedule-enable",
        )
    )


def cmd_schedule_disable(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(
            args.state_dir,
            storage=args.storage,
        ).set_recurring_enabled(
            args.schedule_id,
            enabled=args.command == "schedule-enable",
        )
    )


def cmd_schedule_run_due(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalScheduleRunner(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
        ).run_due(args.now, max_items=args.max_items)
    )


def cmd_webhook_server(args: argparse.Namespace) -> int:
    return _serve_webhook_server(args)


def cmd_ui(args: argparse.Namespace) -> int:
    return _serve_ui(args)


def cmd_service(args: argparse.Namespace) -> int:
    return _serve_runtime_service(args)


def cmd_service_doctor(args: argparse.Namespace) -> int:
    result = diagnose_service(args.config)
    _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_service_go_live_check(args: argparse.Namespace) -> int:
    result = assess_go_live(
        args.config,
        args.service_url,
        args.auth_token_file,
        verify_lark_tenant_credential=args.verify_lark_tenant_credential,
    )
    _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_service_lark_tenant_credential_check(args: argparse.Namespace) -> int:
    result = check_lark_tenant_credential(args.config)
    _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_service_init(args: argparse.Namespace) -> int:
    return _service_bootstrap_action(
        lambda: initialize_service_workspace(
            args.root,
            host=args.host,
            port=args.port,
            http_allowed_origins=args.http_allowed_origins,
            lark_app_id=args.lark_app_id,
            lark_app_secret_handle=args.lark_app_secret_handle,
        )
    )


def cmd_service_token_rotate(args: argparse.Namespace) -> int:
    return _service_bootstrap_action(
        lambda: rotate_service_token(load_service_config(args.config).auth_token_file)
    )


def cmd_systemd_unit(args: argparse.Namespace) -> int:
    return _systemd_unit_action(
        lambda: write_systemd_service_unit(
            args.config,
            args.output,
            service_user=args.service_user,
            service_group=args.service_group,
            executable=args.executable,
        )
    )


def cmd_quickstart(args: argparse.Namespace) -> int:
    return _quickstart_action(
        lambda: initialize_quickstart_workspace(
            args.root,
            host=args.host,
            port=args.port,
            skill_path=args.skill,
            trigger_input=_load_trigger_input(args.input) if args.input is not None else None,
            dry_run=args.dry_run,
        ),
        readiness=args.dry_run,
    )


def cmd_backup(args: argparse.Namespace) -> int:
    return _backup_action(
        lambda: create_state_backup(args.state_dir, args.output_dir)
    )


def cmd_backup_verify(args: argparse.Namespace) -> int:
    return _backup_action(lambda: verify_state_backup(args.backup_dir))


def cmd_backup_list(args: argparse.Namespace) -> int:
    return _backup_action(
        lambda: list_state_backups(args.parent_dir, limit=args.limit)
    )


def cmd_backup_retention_plan(args: argparse.Namespace) -> int:
    return _backup_action(
        lambda: build_backup_retention_plan(
            args.parent_dir,
            _load_json(args.policy),
            limit=args.limit,
        )
    )


def cmd_restore(args: argparse.Namespace) -> int:
    return _backup_action(
        lambda: restore_state_backup(args.backup_dir, args.state_dir)
    )


def cmd_state_upgrade_plan(args: argparse.Namespace) -> int:
    return _migration_action(lambda: inspect_state_upgrade(args.state_dir))


def cmd_state_upgrade(args: argparse.Namespace) -> int:
    return _migration_action(
        lambda: upgrade_state(
            args.state_dir,
            args.output_dir,
            args.backup_dir,
        )
    )


def cmd_state_retention_plan(args: argparse.Namespace) -> int:
    return _retention_action(
        lambda: inspect_state_retention(
            args.state_dir,
            _load_json(args.policy),
        )
    )


def cmd_state_retention_apply(args: argparse.Namespace) -> int:
    return _retention_action(
        lambda: apply_state_retention(
            args.state_dir,
            args.output_dir,
            _load_json(args.policy),
        )
    )


def cmd_resume_published(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
        ).resume_published_run(
            args.run_id, approved=not args.reject
        )
    )


def cmd_cancel_run(args: argparse.Namespace) -> int:
    return _control_action(lambda: _cancel_run(args))


def cmd_service_resume(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_run_resume(
            args.service_url,
            args.auth_token_file,
            args.run_id,
            approved=not args.reject,
        )
    )


def cmd_service_cancel(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_run_cancel(
            args.service_url,
            args.auth_token_file,
            args.run_id,
        )
    )


def cmd_service_show(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_run_detail(
            args.service_url,
            args.auth_token_file,
            args.run_id,
            detail_version=args.detail_version,
        )
    )


def cmd_service_runs(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_run_list(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_run_page(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_run_page(
            args.service_url,
            args.auth_token_file,
            max_items=args.max_items,
            cursor=args.cursor,
            status=args.status,
            workflow_id=args.workflow_id,
        )
    )


def cmd_service_recurring_schedules(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_recurring_schedule_list(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_recurring_dispatches(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_recurring_schedule_dispatches(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
        )
    )


def cmd_service_recurring_dispatch_page(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_recurring_schedule_dispatch_page(
            args.service_url,
            args.auth_token_file,
            schedule_id=args.schedule_id,
            max_items=args.max_items,
            cursor=args.cursor,
        )
    )


def cmd_service_recurring_dispatch_review(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_recurring_schedule_dispatch_review(
            args.service_url,
            args.auth_token_file,
            args.dispatch_id,
            expected_completed_at=args.expected_completed_at,
            outcome=args.outcome,
        )
    )


def cmd_service_recurring_dispatch_review_get(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_recurring_schedule_dispatch_review(
            args.service_url,
            args.auth_token_file,
            args.dispatch_id,
        )
    )


def cmd_service_workflow_artifacts(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_workflow_artifact_report(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_backup_readiness(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_backup_readiness(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_backup_inventory(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_backup_inventory(
            args.service_url,
            args.auth_token_file,
            max_items=args.max_items,
        )
    )


def cmd_service_backup_inventory_page(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_backup_inventory_page(
            args.service_url,
            args.auth_token_file,
            max_items=args.max_items,
            cursor=args.cursor,
        )
    )


def cmd_service_retention_readiness(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_retention_readiness(
            args.service_url,
            args.auth_token_file,
            _load_json(args.policy),
        )
    )


def cmd_service_backup_retention_plan(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_backup_retention_plan(
            args.service_url,
            args.auth_token_file,
            _load_json(args.policy),
        )
    )


def cmd_service_operational_readiness(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_operational_readiness(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_probe(args: argparse.Namespace) -> int:
    return _service_probe_action(args.service_url)


def cmd_service_wait(args: argparse.Namespace) -> int:
    return _service_wait_action(
        args.service_url,
        args.timeout_seconds,
        args.poll_interval_seconds,
    )


def cmd_service_audit_integrity(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_audit_integrity(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_runtime_info(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_runtime_info(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_workflows(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_workflow_inventory(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_workflow_diff(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_workflow_diff(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.from_version,
            args.to_version,
        )
    )


def cmd_service_workflow_explain(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_workflow_explanation(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
        )
    )


def cmd_service_workflow_preflight(args: argparse.Namespace) -> int:
    profile = {}
    if args.http_request_checks:
        profile["http_request_checks"] = True
    elif args.http_mapping_checks:
        profile["http_mapping_checks"] = True
    try:
        report = fetch_workflow_preflight(
            args.service_url, args.auth_token_file, args.workflow_id, args.version,
            input_value=_load_json(args.input) if args.input else None, input_present=args.input is not None,
            **profile,
        )
    except OSError:
        print("service action failed", file=sys.stderr)
        return 1
    return _print_preflight(args, report)


def cmd_service_workflow_publish(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_release(
            args.service_url,
            args.auth_token_file,
            _load_json(args.workflow),
        )
    )


def cmd_service_workflow_release_preflight(args: argparse.Namespace) -> int:
    return _candidate_preflight(args, _load_json(args.workflow))


def cmd_service_workflow_release_target_review(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_release_target_review(
            args.service_url,
            args.auth_token_file,
            _load_json(args.workflow),
        )
    )


def cmd_bundle_service_release_preflight(args: argparse.Namespace) -> int:
    return _candidate_preflight(args, load_verified_workflow_bundle(args.bundle))


def cmd_authoring_service_release_preflight(args: argparse.Namespace) -> int:
    return _candidate_preflight(args, load_verified_authoring_workflow(args.output_dir))


def cmd_authoring_service_release_target_review(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_release_target_review(
            args.service_url,
            args.auth_token_file,
            load_verified_authoring_workflow(args.output_dir),
        )
    )


def cmd_authoring_service_publish(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_release(
            args.service_url,
            args.auth_token_file,
            load_verified_authoring_workflow(args.output_dir),
        )
    )


def cmd_service_workflow_promote(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_promotion(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
            alias=args.alias,
            expected_current_version=args.expected_current_version,
        )
    )


def cmd_service_workflow_deprecate(args: argparse.Namespace) -> int:
    deprecation_kwargs = {}
    if args.expected_checksum or args.expected_aliases is not None:
        deprecation_kwargs = {
            "expected_checksum": args.expected_checksum,
            "expected_aliases": args.expected_aliases,
        }
    return _service_action(
        lambda: post_workflow_deprecation(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
            **deprecation_kwargs,
        )
    )


def cmd_service_trigger(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_trigger(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
            idempotency_key=args.idempotency_key,
            source=args.source,
            trigger_input=_load_trigger_input(args.input),
        )
    )


def cmd_service_schedule_enable(args: argparse.Namespace) -> int:
    state_kwargs = {}
    if args.expected_next_run_at is not None:
        state_kwargs["expected_next_run_at"] = args.expected_next_run_at
    return _service_action(
        lambda: post_recurring_schedule_state(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            enabled=args.command == "service-schedule-enable",
            **state_kwargs,
        )
    )


def cmd_service_schedule_disable(args: argparse.Namespace) -> int:
    state_kwargs = {}
    if args.expected_next_run_at is not None:
        state_kwargs["expected_next_run_at"] = args.expected_next_run_at
    return _service_action(
        lambda: post_recurring_schedule_state(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            enabled=args.command == "service-schedule-enable",
            **state_kwargs,
        )
    )


def cmd_service_recurring_schedule_add(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_recurring_schedule_create(
            args.service_url,
            args.auth_token_file,
            _load_json(args.schedule),
        )
    )


def cmd_service_recurring_schedule_update(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: put_recurring_schedule_update(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            _load_json(args.schedule),
            expected_next_run_at=args.expected_next_run_at,
        )
    )


def cmd_service_recurring_schedule_patch(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: patch_recurring_schedule(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            _load_json(args.schedule),
            expected_next_run_at=args.expected_next_run_at,
        )
    )


def cmd_service_recurring_schedule_delete(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: delete_recurring_schedule(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            expected_next_run_at=args.expected_next_run_at,
        )
    )


def cmd_service_support_bundle(args: argparse.Namespace) -> int:
    try:
        bundle = fetch_support_bundle(args.service_url, args.auth_token_file)
        write_private_snapshot(args.output, bundle)
        _print_json(
            {
                "schema_version": bundle["schema_version"],
                "output": str(args.output),
            }
        )
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("support bundle operation failed", file=sys.stderr)
        return 1


def cmd_service_audit_consistency(args: argparse.Namespace) -> int:
    if args.run_id:
        return _service_action(
            lambda: fetch_audit_consistency(
                args.service_url,
                args.auth_token_file,
                args.run_id,
            )
        )
    return _service_action(
        lambda: fetch_audit_consistency(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_service_audit_events(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: fetch_audit_events(
            args.service_url,
            args.auth_token_file,
            max_items=args.max_items,
            cursor=args.cursor,
            workflow_id=args.workflow_id,
            workflow_version=args.workflow_version,
            run_id=args.run_id,
            event_type=args.event_type,
        )
    )


def cmd_control_runs(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir, storage=args.storage
        ).list_runs(limit=args.limit)
    )


def cmd_control_run(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).get_run(args.run_id)
    )


def cmd_audit(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir, storage=args.storage
        ).list_audit_events(
            workflow_id=args.workflow_id,
            version=args.version,
            run_id=args.run_id,
            event_type=args.event_type,
            limit=args.limit,
        )
    )


def cmd_audit_consistency(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: LocalControlPlane(
            args.state_dir, storage=args.storage
        ).inspect_run_audit(run_id=args.run_id)
    )


def cmd_audit_verify(args: argparse.Namespace) -> int:
    result = LocalControlPlane(args.state_dir, storage=args.storage).verify_audit_integrity()
    _print_json(result)
    return 0 if result.get("status") == "valid" else 1


def cmd_audit_evidence(args: argparse.Namespace) -> int:
    result = export_audit_evidence(
        args.state_dir,
        args.output,
        max_items=args.max_items,
        workflow_id=args.workflow_id,
        workflow_version=args.workflow_version,
        run_id=args.run_id,
        event_type=args.event_type,
    )
    _print_json(result)
    return 0


def cmd_audit_evidence_verify(args: argparse.Namespace) -> int:
    _print_json(verify_audit_evidence_file(args.path))
    return 0


def cmd_connectors(args: argparse.Namespace) -> int:
    runtime = _connector_runtime(args)
    if runtime is not None:
        _print_json(runtime.list_connectors())
    else:
        _print_json(LocalControlPlane(args.state_dir).list_connectors())
    return 0


def cmd_control_snapshot(args: argparse.Namespace) -> int:
    try:
        if args.service_url:
            if args.auth_token_file is None or args.state_dir is not None:
                raise ValueError(
                    "live control snapshot requires --auth-token-file and excludes --state-dir"
                )
            if args.max_items is not None:
                raise ValueError("--max-items is only valid for offline snapshots")
            snapshot = fetch_live_control_snapshot(
                args.service_url,
                args.auth_token_file,
            )
        else:
            if args.auth_token_file is not None:
                raise ValueError("--auth-token-file requires --service-url")
            snapshot = build_control_snapshot(
                args.state_dir or Path(".skill2workflow"),
                storage=args.storage,
                max_items=args.max_items,
            )
        if args.output:
            write_private_snapshot(args.output, snapshot)
        else:
            _print_json(snapshot)
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("control snapshot operation failed", file=sys.stderr)
        return 1



def _load_json(path: Path):
    try:
        if path.stat().st_size > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(
                f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes"
            )
        with path.open("rb") as handle:
            raw = handle.read(MAX_CLI_JSON_DOCUMENT_BYTES + 1)
    except OSError:
        raise
    if len(raw) > MAX_CLI_JSON_DOCUMENT_BYTES:
        raise ValueError(
            f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("JSON document must be UTF-8") from error
    try:
        return json.loads(text)
    except RecursionError as error:
        raise ValueError("JSON document nesting is too deep") from error


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _control_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("run not found", file=sys.stderr)
        return 1


def _service_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("service action failed", file=sys.stderr)
        return 1


def _candidate_preflight(args, workflow):
    if not args.http_request_checks:
        if args.input or args.format == "text":
            raise ValueError("--input and --format text require --http-request-checks for release preflight")
        return _service_action(lambda: post_workflow_release_preflight(args.service_url, args.auth_token_file, workflow))
    supplied = _load_json(args.input) if args.input else None
    hints = {} if args.format == "text" else None
    result = post_workflow_release_preflight(
        args.service_url, args.auth_token_file, workflow, http_request_checks=True,
        input_value=supplied, input_present=args.input is not None, mapping_hints=hints,
    )
    if args.format == "json":
        _print_json(result)
        return 0 if result["preflight"]["ready"] else 1
    print("Candidate SHA-256:", result["candidate_checksum"])
    return _print_preflight(args, result["preflight"], workflow, supplied, hints)


def _service_probe_action(service_url: str) -> int:
    try:
        result = fetch_service_probe(service_url)
        _print_json(result)
        return {"ready": 0, "not_ready": 1, "unavailable": 2}[result["status"]]
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1


def _service_wait_action(
    service_url: str,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> int:
    try:
        result = wait_for_service_ready(
            service_url,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        _print_json(result)
        return {"ready": 0, "not_ready": 1, "unavailable": 2}[result["status"]]
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1


def _backup_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print("state backup operation failed", file=sys.stderr)
        return 1


def _migration_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print("state upgrade operation failed", file=sys.stderr)
        return 1


def _retention_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print("state retention operation failed", file=sys.stderr)
        return 1


def _service_bootstrap_action(callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1
    except OSError as error:
        print("service bootstrap operation failed", file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1


def _quickstart_action(callback, *, readiness: bool = False) -> int:
    try:
        result = callback()
        _print_json(result)
        return 0 if not readiness or result['ready'] else 1
    except ValueError as error:
        print(_skill_error_message(error), file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1
    except OSError as error:
        print("quickstart operation failed", file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1


def _warn_unconfirmed_workspace_cleanup(error: Exception) -> None:
    if getattr(error, 'workspace_cleanup_unconfirmed', False) is True:
        print(
            'Warning: workspace cleanup could not be confirmed; a partial or moved '
            'workspace may contain an ingress secret. Check ownership and secure '
            'it before retrying.',
            file=sys.stderr,
        )


def _trigger_workflow(args):
    trigger_input = _load_trigger_input(args.input)
    return LocalControlPlane(
        args.state_dir,
        storage=args.storage,
        credential_provider=_credential_provider(args),
    ).trigger_workflow(
        {
            "workflow_id": args.workflow_id,
            "version": args.version,
            "source": args.source,
            "idempotency_key": args.idempotency_key,
            "input": trigger_input,
        }
    )


def _cancel_run(args):
    state = LocalControlPlane(
        args.state_dir,
        storage=args.storage,
    ).cancel_published_run(args.run_id)
    return {
        "run_id": str(state["run_id"]),
        "status": str(state["status"]),
    }


def _serve_webhook_server(args) -> int:
    try:
        serve_webhook_requests(
            host=args.host,
            port=args.port,
            control_plane=LocalControlPlane(
                args.state_dir,
                storage=args.storage,
                credential_provider=_credential_provider(args),
            ),
            once=args.once,
        )
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _serve_ui(args) -> int:
    try:
        serve_ui(
            host=args.host,
            port=args.port,
            once=args.once,
            service_url=args.service_url,
            auth_token_file=args.auth_token_file,
        )
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _serve_runtime_service(args) -> int:
    try:
        serve_runtime_service(
            load_service_config(args.config),
            event_logger=OperationalEventLogger(),
        )
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _systemd_unit_action(action) -> int:
    try:
        _print_json(action())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1


def _credential_provider(args):
    path = getattr(args, "credential_file", None)
    if path is None:
        return None
    return load_credential_file(path)


def _connector_runtime(args):
    """Load explicitly requested local connector code for this CLI process."""

    path = getattr(args, "connector_fixture", None)
    if path is None:
        return None
    connector = load_external_connector(path)
    return ConnectorRuntime([connector])


def _load_trigger_input(path: Path):
    if path is None:
        return {}
    value = _load_json(path)
    if not isinstance(value, dict):
        raise ValueError("trigger input must be a JSON object")
    return value


def _load_bundle_input(path: Path):
    if path is None:
        return None
    return normalize_trigger_input(_load_json(path), label="bundle input")


def _bundle_run_consent_report(
    preflight: dict, bundle_report: dict
) -> dict:
    """Return a value-free machine-readable side-effect admission refusal."""

    workflow = preflight.get("workflow", {})
    summary = preflight.get("summary", {})
    return {
        "schema_version": BUNDLE_RUN_ADMISSION_SCHEMA_VERSION,
        "status": "blocked",
        "workflow": {
            "id": str(workflow.get("id", "")),
            "version": str(workflow.get("version", "")),
            "status": str(workflow.get("status", "")),
        },
        "bundle_sha256": str(bundle_report.get("bundle_sha256", "")),
        "reason": {
            "code": "side_effect_consent_required",
            "required_flag": "--allow-side-effects",
        },
        "summary": {
            "side_effecting_node_count": int(
                summary.get("side_effecting_node_count", 0)
            )
        },
        "safety": {
            "state_created": False,
            "credentials_resolved": False,
            "connector_calls": False,
            "raw_values_included": False,
        },
    }


def _bundle_run_summary(state: dict) -> dict:
    """Project a value-free result for automation and operator handoff."""

    context = state.get("context")
    bundle_run = context.get("bundle_run") if isinstance(context, dict) else None
    if not isinstance(bundle_run, dict):
        raise ValueError("bundle run summary metadata is unavailable")
    events = state.get("events")
    node_results = state.get("node_results")
    return {
        "schema_version": BUNDLE_RUN_SUMMARY_SCHEMA_VERSION,
        "run_id": str(state.get("run_id", "")),
        "workflow_id": str(state.get("workflow_id", "")),
        "workflow_version": str(state.get("workflow_version", "")),
        "status": str(state.get("status", "")),
        "current_node": str(state.get("current_node", "")),
        "event_count": len(events) if isinstance(events, list) else 0,
        "node_result_count": len(node_results) if isinstance(node_results, dict) else 0,
        "bundle_run": {
            "bundle_verified": bool(bundle_run.get("bundle_verified")),
            "side_effects_authorized": bool(
                bundle_run.get("side_effects_authorized")
            ),
            "bundle_sha256": str(bundle_run.get("bundle_sha256", "")),
        },
    }


def _write_back_workflow(workflow, graph, *, export_draft=False):
    updated = apply_litegraph_edits_to_workflow(workflow, graph, preserve_http_draft=export_draft)
    errors = []
    for error in validate_workflow_structured(updated):
        path = error["path"]
        if (export_draft and error["code"] == "workflow_field_invalid" and len(path) == 5
                and path[0] == "nodes" and path[2:4] == ["connector", "request"]
                and path[4] in ("method", "url", "headers")
                and updated["nodes"][path[1]]["connector"].get("id") == "http"):
            # The projector accepts an ill-typed value only when it is identical
            # to the source. All other DSL diagnostics still apply to a draft.
            continue
        errors.append(str(error["message"]))
    if errors:
        raise ValueError("; ".join(errors))
    return updated


if __name__ == "__main__":
    raise SystemExit(main())
