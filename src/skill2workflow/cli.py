"""Command line interface for skill2workflow."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path
from threading import local

from . import __version__
from .example_skills import EXAMPLE_INPUTS, EXAMPLE_SKILL_NAMES
from .frontmatter import (FrontmatterError, SkillHttpSchemeError, SkillHttpTargetError, SkillNumberPrecisionError,
                          format_frontmatter_error, format_http_scheme_error, format_http_target_error, format_number_precision_error)


MAX_CLI_JSON_DOCUMENT_BYTES = 8 * 1024 * 1024
BUNDLE_RUN_ADMISSION_SCHEMA_VERSION = "skill2workflow-workflow-bundle-run-0.1.0"


_command_runtime_loaded = False
_parser_cache = local()


def _load_command_runtime() -> None:
    """Keep help/parser exits light; bind the existing runtime only for execution."""

    global _command_runtime_loaded
    if _command_runtime_loaded:
        return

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
        diff_workflow_bundles_text,
        create_workflow_bundle,
        export_bundle_dsl,
        load_verified_workflow_bundle,
        load_verified_workflow_bundle_with_report,
        verify_workflow_bundle,
    )
    from .compiler import compile_ir_to_workflow, summarize_skill_compile, validate_workflow, validate_workflow_notices, validate_workflow_structured
    from .bundle_runs import BUNDLE_RUN_SUMMARY_SCHEMA_VERSION, bundle_run_summary as _bundle_run_summary, resume_reviewed_bundle
    from .connectors import ConnectorRuntime
    from .control_plane import LocalControlPlane
    from .credentials import load_credential_file
    from .dashboard import (
        build_control_snapshot, build_local_run_page, build_local_run_review, build_workflow_inventory_from_control,
    )
    from .explain import build_workflow_explanation, render_workflow_explanation_text, render_workflow_execution_notes
    from .preflight import build_workflow_preflight, render_workflow_preflight_text
    from .executor import LocalExecutor
    from .live_snapshot import fetch_live_control_snapshot, write_private_snapshot
    from .migration import inspect_state_upgrade, upgrade_state
    from .parser import parse_skill_file
    from .quickstart import initialize_quickstart_workspace, preview_quickstart_text, render_quickstart_text
    from .retention import apply_state_retention, inspect_state_retention
    from .schedules import LocalScheduleRunner
    from .service import load_service_config, serve_runtime_service
    from .service_bootstrap import initialize_service_workspace, rotate_service_token
    from .service_doctor import diagnose_service, render_service_doctor_text
    from .sqlite_lock_probe import probe as probe_sqlite_locks, probe_wal_read
    from .go_live import assess_go_live, render_go_live_text
    from .tenant_credentials import check_lark_tenant_credential
    from .service_client import (
        ApprovalOutcomeUnconfirmed,
        TriggerOutcomeUnconfirmed,
        TriggerPreparationInterrupted,
        TriggerPreflightError,
        fetch_audit_consistency,
        fetch_run_audit_page,
        scan_run_audit,
        fetch_audit_events,
        fetch_recurring_schedule_list,
        fetch_recurring_schedule_edit_state,
        fetch_recurring_schedule_update_receipt,
        fetch_recurring_schedule_dispatches,
        fetch_recurring_schedule_dispatch_page,
        fetch_recurring_schedule_dispatch_review,
        fetch_recurring_dispatch_run_review,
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
    from .workflow_diff import build_draft_diff, render_draft_diff
    from .ui import serve_ui

    # Keep CLI-level bindings available to existing callers and scoped patches.
    # All names come from the fixed imports above, never from command input.
    for name, value in list(locals().items()):
        globals().setdefault(name, value)
    _command_runtime_loaded = True


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    _load_command_runtime()
    try:
        return globals()[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None


def _load_command_dependencies(command: str) -> None:
    """Bind only fixed authoring dependencies; keep other command paths intact."""
    if _command_runtime_loaded:
        return
    if command == 'parse':
        from .parser import parse_skill_file
        bindings = {'parse_skill_file': parse_skill_file}
    elif command == 'compile':
        from .parser import parse_skill_file
        from .compiler import compile_ir_to_workflow, summarize_skill_compile
        bindings = {'parse_skill_file': parse_skill_file,
                    'compile_ir_to_workflow': compile_ir_to_workflow,
                    'summarize_skill_compile': summarize_skill_compile}
    elif command == 'validate':
        from .compiler import validate_workflow_notices, validate_workflow_structured
        bindings = {'validate_workflow_structured': validate_workflow_structured, 'validate_workflow_notices': validate_workflow_notices}
    elif command == 'diff':
        from .workflow_diff import build_draft_diff, render_draft_diff
        bindings = {'build_draft_diff': build_draft_diff, 'render_draft_diff': render_draft_diff}
    elif command == 'visualize':
        from .compiler import validate_workflow
        from .visualizer import workflow_to_litegraph
        bindings = {'validate_workflow': validate_workflow, 'workflow_to_litegraph': workflow_to_litegraph}
    elif command == 'write-back':
        from .compiler import validate_workflow_structured
        from .visualizer import apply_litegraph_edits_to_workflow
        bindings = {'validate_workflow_structured': validate_workflow_structured,
                    'apply_litegraph_edits_to_workflow': apply_litegraph_edits_to_workflow}
    elif command == 'bundle-export-dsl':
        from .bundles import export_bundle_dsl
        bindings = {'export_bundle_dsl': export_bundle_dsl}
    elif command in {'explain', 'bundle-explain'}:
        from .explain import build_workflow_explanation, render_workflow_explanation_text, render_workflow_execution_notes
        bindings = {'build_workflow_explanation': build_workflow_explanation,
                    'render_workflow_explanation_text': render_workflow_explanation_text,
                    'render_workflow_execution_notes': render_workflow_execution_notes}
        if command == 'bundle-explain':
            from .bundles import load_verified_workflow_bundle
            bindings['load_verified_workflow_bundle'] = load_verified_workflow_bundle
    elif command == 'preflight':
        from .preflight import build_workflow_preflight, render_workflow_preflight_text
        bindings = {'build_workflow_preflight': build_workflow_preflight,
                    'render_workflow_preflight_text': render_workflow_preflight_text}
    else:
        _load_command_runtime()
        return
    # Retain scoped CLI patches, including ones installed before any command.
    # Unlike the full loader, this does not mark unrelated runtime names loaded.
    for name, value in bindings.items():
        globals().setdefault(name, value)


def sqlite_probe_iterations(value):
    # argparse invokes a type only when parsing that option, not for --help.
    from .sqlite_lock_probe import _iterations
    return _iterations(value)


def _bundled_example_name(value):
    if value not in EXAMPLE_SKILL_NAMES:
        raise argparse.ArgumentTypeError("unknown bundled example; run example-skill to list available names")
    return value


def _example_input_name(value):
    if value not in EXAMPLE_INPUTS:
        raise argparse.ArgumentTypeError("no bundled input sample for this name; run example-input to list available names")
    return value


def _expected_waiting_sequence_arg(value):
    message = 'expected waiting sequence must be an integer from 1 through 1000000000'
    if (not isinstance(value, str) or not value.isascii() or not value.isdigit()
            or not 1 <= len(value) <= 10):
        raise argparse.ArgumentTypeError(message)
    from .control_plane import normalize_expected_waiting_sequence
    try:
        return normalize_expected_waiting_sequence(int(value))
    except ValueError:
        raise argparse.ArgumentTypeError(message) from None


def _positive_page_decimal(value):
    if not (1 <= len(value) <= 10 and value.isascii() and value.isdigit() and value[0] != "0"):
        raise argparse.ArgumentTypeError("expected a positive decimal integer")
    return int(value)


def _workflow_checksum_arg(value):
    if len(value) != 64 or any(ch not in '0123456789abcdef' for ch in value):
        raise argparse.ArgumentTypeError("expected workflow checksum must be a lowercase SHA-256 hex digest")
    return value


def _preview_checksum_arg(value):
    from ._quickstart_preview import validate_preview_checksum
    try:
        return validate_preview_checksum(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _add_authoring_output(group, help_text):
    group.add_argument("-o", "--output", type=Path, help=help_text)
    group.add_argument("--atomic-output", type=Path, metavar="FILE",
                       help="Stage then atomically install a private artifact in an existing single-writer directory")


def _add_local_review_source(parser) -> None:
    parser.add_argument("--legacy-inference", action="store_true",
                        help="Compile the selected Skill with the original substring-based inference rules")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("workflow", type=Path, nargs="?", help="Saved Workflow DSL JSON")
    source.add_argument("--skill", type=Path, metavar="SKILL.md", help="Compile a local Skill in memory for review")
    source.add_argument("--example", type=_bundled_example_name, metavar="NAME",
                        help="Review a bundled Skill; list Skills with example-skill and sample inputs with example-input")


def _add_explanation_options(parser) -> None:
    parser.add_argument("--format", choices=["json", "text"], default="json")
    parser.add_argument(
        "--execution-notes", action="store_true",
        help="Explain recording-only steps and connector dispatch (requires --format text)",
    )


def _add_bundle_pin(parser) -> None:
    parser.add_argument(
        "--expected-bundle-sha256", metavar="HEX",
        help="Require the reviewed archive's bundle_sha256 (64 lowercase hex characters)",
    )


def _add_service_release_commands(subparsers) -> None:
    # All three local source formats use the same DSL-only service protocol.
    for prefix, source, description in (
        ("service-workflow", "workflow", "a Workflow DSL document"),
        ("authoring-service", "output_dir", "a verified local authoring set"),
        ("bundle-service", "bundle", "a locally verified Workflow DSL bundle"),
    ):
        for action, verb in (("release-preflight", "Check"), ("release-target-review", "Review the publication target for"),
                             ("publish", "Publish")):
            cmd = subparsers.add_parser(f"{prefix}-{action}", help=f"{verb} {description} through the authenticated service")
            cmd.set_defaults(release_source=source, release_action=action)
            cmd.add_argument(source, type=Path)
            cmd.add_argument("--service-url", required=True)
            cmd.add_argument("--auth-token-file", type=Path, required=True)
            if source == "bundle":
                _add_bundle_pin(cmd)
            if action == "release-preflight":
                cmd.add_argument("--http-request-checks", action="store_true",
                                 help="Review HTTP request readiness under the service policy without publishing")
                cmd.add_argument("--input", type=Path, help="Non-secret trigger JSON for HTTP request checks")
                cmd.add_argument("--format", choices=["json", "text"], default="json")
            elif action == "publish":
                _add_candidate_pin(cmd)


def _add_candidate_pin(parser) -> None:
    parser.add_argument(
        "--expected-candidate-checksum",
        help="Publish only the candidate matching this reviewed SHA-256 checksum",
    )


def _add_local_input_options(parser, *, file_help: str) -> None:
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--input", type=Path, help=file_help)
    inputs.add_argument("--input-stdin", action="store_true",
                        help="Read one non-secret UTF-8 JSON object from a pipe or redirection (at most 1 MiB)")


def _add_local_preflight_options(parser) -> None:
    _add_local_input_options(parser, file_help="Read test input from a JSON file")
    parser.add_argument("--format", choices=["json", "text"], default="json")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--http-mapping-checks", action="store_true",
                         help="Opt into detailed HTTP mapping readiness checks")
    profile.add_argument("--http-request-checks", action="store_true",
                         help="Check HTTP request configuration as well as input mappings")


def main(argv=None) -> int:
    """Run the CLI and turn operator-input failures into stable exit codes."""

    try:
        return _main(argv)
    except (OSError, UnicodeError, ValueError) as error:
        print(_format_skill_error(error), file=sys.stderr)
        return 1


def _format_skill_error(error: Exception) -> str:
    if isinstance(error, SkillNumberPrecisionError):
        return format_number_precision_error(error)
    if isinstance(error, FrontmatterError):
        return format_frontmatter_error(error)
    if isinstance(error, SkillHttpSchemeError):
        return format_http_scheme_error(error)
    if isinstance(error, SkillHttpTargetError):
        return format_http_target_error(error)
    return str(error)


def _command_parser() -> argparse.ArgumentParser:
    """Reuse the grammar within a thread, never a Namespace or command result."""
    # argparse translates group titles when constructing the parser. Keep at
    # most one grammar per thread, replacing it if the message locale changes.
    language = tuple(os.environ.get(key) for key in ('LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LANG'))
    cached = getattr(_parser_cache, 'entry', None)
    if cached is None or language != cached[0]:
        cached = _parser_cache.entry = (language, _build_command_parser())
    return cached[1]


class _UnselectedOptions:
    """Discard option declarations for a command that cannot consume this argv."""
    def add_argument(self, *args, **kwargs):
        pass

    def set_defaults(self, **kwargs):
        pass

    def add_mutually_exclusive_group(self, **kwargs):
        return self


class _OneCommand:
    def __init__(self, subparsers, command):
        self.subparsers = subparsers
        self.command = command
        self.matched = False
        self.unselected = _UnselectedOptions()

    def add_parser(self, name, **kwargs):
        if name == self.command or self.command in kwargs.get('aliases', ()):
            self.matched = True
            return self.subparsers.add_parser(name, **kwargs)
        return self.unselected


class _ConsoleRoot(argparse.ArgumentParser):
    def format_usage(self):
        # Unknown options and cross-option errors still name every command.
        return _command_parser().format_usage()


def _build_command_parser(command_hint=None) -> argparse.ArgumentParser:
    root_type = argparse.ArgumentParser if command_hint is None else _ConsoleRoot
    parser = root_type(prog="skill2workflow")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Print the installed package version and exit",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, parser_class=argparse.ArgumentParser)
    registered_commands = subparsers.choices
    if command_hint is not None:
        subparsers = _OneCommand(subparsers, command_hint)

    example_cmd = subparsers.add_parser("example-skill", help="List bundled example Skills, or print one SKILL.md")
    example_cmd.add_argument("name", nargs="?", choices=EXAMPLE_SKILL_NAMES,
                             help="Example to print as UTF-8 Markdown (omit to list names)")

    input_cmd = subparsers.add_parser("example-input", help="List sample inputs, or print one synthetic JSON object",
                                      description="Print synthetic input for offline preflight or the editor's Load input file. "
                                                  "This does not run a workflow or send a request.")
    input_cmd.add_argument("name", nargs="?", type=_example_input_name, metavar="NAME",
                           help="Example to print as UTF-8 JSON (omit to list names)")

    rehearse_cmd = subparsers.add_parser("rehearse", help="Try an interactive example with real loopback HTTP and disposable state")
    rehearse_cmd.add_argument("example", choices=["two-stage-http", "http-action-flow", "http-operation-retry"],
                              help="The fixed bundled rehearsal")
    rehearse_cmd.add_argument("--provider-result", choices=["ready", "not-ready"],
                              help="Synthetic GET result for http-action-flow only (default: ready)")

    parse_cmd = subparsers.add_parser("parse", help="Parse SKILL.md into Skill IR")
    parse_cmd.add_argument("skill", type=Path)

    compile_cmd = subparsers.add_parser("compile", help="Compile SKILL.md into Workflow DSL")
    compile_cmd.add_argument("skill", type=Path)
    compile_cmd.add_argument("--legacy-inference", action="store_true", help="Use the original substring-based step inference rules")
    _add_authoring_output(compile_cmd.add_mutually_exclusive_group(), "Write Workflow DSL to a file distinct from the Skill")
    compile_cmd.add_argument(
        "--require-ordered-steps", action="store_true",
        help="Refuse a Skill with no selected list items before emitting DSL or touching the output file",
    )
    compile_cmd.add_argument(
        "--review",
        action="store_true",
        help="Emit a source-free compiler-inference review (with a file output, print only the review)",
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
    validate_cmd.add_argument("--legacy-diagnostics", action="store_true",
                              help="Use legacy metadata and graph field diagnostics for the same validation result")
    validate_cmd.add_argument("--format", choices=["text", "json"], default="text")

    diff_cmd = subparsers.add_parser("diff", help="Compare two local Workflow DSL drafts or Skill revisions without publishing")
    diff_cmd.add_argument("from_workflow", metavar="BEFORE", type=Path)
    diff_cmd.add_argument("to_workflow", metavar="AFTER", type=Path)
    diff_cmd.add_argument("--skills", action="store_true",
                          help="Both files are Markdown Skills; compile in memory and show source lines in text mode")
    diff_cmd.add_argument("--format", choices=["json", "text"], default="json")

    explain_cmd = subparsers.add_parser(
        "explain",
        help="Explain a Workflow DSL file, local Skill or bundled example without executing it",
        description="Choose one source: saved Workflow DSL, --skill or --example. Use --format text --execution-notes "
                    "to see what runs; Skill inputs also show source lines and explicit versus inferred steps.",
    )
    _add_local_review_source(explain_cmd)
    explain_cmd.add_argument("--draft-review", action="store_true",
                             help="Read a legacy draft with an omitted HTTP request")
    _add_explanation_options(explain_cmd)
    explain_cmd.add_argument("--node-page", type=_positive_page_decimal, metavar="N",
                             help="Review 20 nodes in DSL order, starting with page 1; includes execution behavior")
    explain_cmd.add_argument("--expected-workflow-checksum", type=_workflow_checksum_arg, metavar="HEX",
                             help="Require the exact DSL checksum printed by a previous --node-page review")

    preflight_cmd = subparsers.add_parser(
        "preflight",
        help="Check a local workflow, Skill or bundled example without executing it",
        description="Choose one source: a saved Workflow DSL, --skill, or --example. "
                    "Add --http-request-checks to check endpoints and mappings without sending requests.",
    )
    _add_local_review_source(preflight_cmd)
    _add_local_preflight_options(preflight_cmd)
    preflight_cmd.add_argument("--require-ordered-steps", action="store_true",
                               help="With --skill or --example, refuse a generated fallback before reading test input")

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

    bundle_export_cmd = subparsers.add_parser(
        "bundle-export-dsl", help="Copy the verified Workflow DSL from a bundle into a new file",
    )
    bundle_export_cmd.add_argument("bundle", type=Path)
    bundle_export_cmd.add_argument("-o", "--output", type=Path, required=True, help="New DSL file in an existing directory")
    _add_bundle_pin(bundle_export_cmd)

    bundle_explain_cmd = subparsers.add_parser(
        "bundle-explain",
        help="Explain the execution plan in a verified Workflow DSL bundle without running it",
    )
    bundle_explain_cmd.add_argument("bundle", type=Path)
    _add_explanation_options(bundle_explain_cmd)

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
    bundle_diff_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                 help="Use text to review changed node and HTTP request fields")
    bundle_diff_cmd.add_argument("--expected-from-bundle-sha256", metavar="HEX", help="Require this reviewed baseline archive digest")
    bundle_diff_cmd.add_argument("--expected-to-bundle-sha256", metavar="HEX", help="Require this reviewed candidate archive digest")
    bundle_diff_cmd.add_argument("--include-archive-digests", action="store_true",
                                 help="Also report each archive's SHA-256 and whether its bytes changed")

    bundle_preflight_cmd = subparsers.add_parser(
        "bundle-preflight",
        help="Verify a Workflow DSL bundle and check trigger input without side effects",
    )
    bundle_preflight_cmd.add_argument("bundle", type=Path)
    _add_local_preflight_options(bundle_preflight_cmd)

    bundle_run_cmd = subparsers.add_parser(
        "bundle-run",
        help="Verify a Workflow DSL bundle, then run it through the local executor",
    )
    bundle_run_cmd.add_argument("bundle", type=Path)
    for command in (bundle_explain_cmd, bundle_preflight_cmd, bundle_publish_cmd, bundle_run_cmd):
        _add_bundle_pin(command)
    bundle_run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    bundle_run_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    bundle_run_cmd.add_argument("--input", type=Path)
    bundle_run_cmd.add_argument(
        "--require-ready-http-request", action="store_true",
        help="Require static HTTP request and input mapping checks before starting the run; does not grant side-effect consent",
    )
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
    _add_authoring_output(visualize_cmd.add_mutually_exclusive_group(), "Write LiteGraph JSON to a file distinct from both inputs")

    write_back_cmd = subparsers.add_parser("write-back", help="Apply safe LiteGraph edits back to Workflow DSL")
    write_back_cmd.add_argument("workflow", type=Path)
    write_back_cmd.add_argument("litegraph", type=Path)
    write_back_mode = write_back_cmd.add_mutually_exclusive_group()
    _add_authoring_output(write_back_mode, "Write edited DSL; may update the workflow, never the LiteGraph input")
    write_back_mode.add_argument("--check-export", metavar="SAVED_DSL", type=Path,
                                 help="Check the Save Graph and Save DSL exports against the original without writing")
    write_back_cmd.add_argument("--export-draft", action="store_true",
                                help="Export existing ill-typed HTTP fields to a new recovery draft")
    write_back_cmd.add_argument("--explain-mismatch", action="store_true",
                                help="With --check-export, locate a mismatch without printing workflow values")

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
    resume_cmd.add_argument("--reviewed-bundle-summary", type=Path, metavar="FILE",
                            help="Decide only the waiting local Bundle gate in this summary; print a new summary")
    resume_modes = resume_cmd.add_mutually_exclusive_group()
    resume_modes.add_argument("--outcome-only", action="store_true",
                              help="Read the decision at the reviewed Bundle gate without submitting it again")
    resume_modes.add_argument("--dry-run", action="store_true",
                              help="Compare both routes up to the next approval, without deciding")
    resume_cmd.add_argument("--format", choices=["json", "text"], help="Format a --dry-run preview (default: json)")
    resume_cmd.add_argument("--http-request-checks", action="store_true",
                            help="With --dry-run, check this gate's HTTP configurations and mappings against saved input")
    resume_cmd.add_argument("--require-ready-http-request", action="store_true",
                            help="Submit a reviewed decision only if local HTTP checks pass on its selected branch")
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
    show_modes = show_cmd.add_mutually_exclusive_group()
    show_modes.add_argument("--bundle-summary", action="store_true",
                          help="Read only the saved Bundle run's status, counts and provenance")
    show_modes.add_argument("--http-results", action="store_true",
                            help="Read saved HTTP response and assertion outcomes without business data")
    show_modes.add_argument("--gate-trace", type=_expected_waiting_sequence_arg, metavar="WAITING_SEQUENCE",
                            help="Trace recorded connector attempts for this exact decision, up to the next gate or stop")
    show_modes.add_argument("--list-gates", action="store_true",
                            help="Find the waiting-event numbers and recorded choices of this run's gate visits")
    show_cmd.add_argument("--before-waiting-sequence", type=_expected_waiting_sequence_arg, metavar="N",
                          help="With --list-gates, list older visits strictly before event N")
    show_cmd.add_argument("--format", choices=["json", "text"], help="Format --http-results, --gate-trace or --list-gates (default: json)")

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
    service_doctor_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                    help="Show JSON (default) or a terminal checklist")

    sqlite_lock_probe_cmd = subparsers.add_parser(
        "sqlite-lock-probe",
        help="Run an advisory SQLite concurrency probe using disposable synthetic data",
    )
    sqlite_lock_probe_cmd.add_argument("--iterations", type=sqlite_probe_iterations,
                                       help="Iterations per worker for the mixed-mode probe (default: 1000)")
    sqlite_lock_probe_cmd.add_argument("--wal-read", action="store_true",
                                       help="Compare cold WAL access and a live read-only snapshot")
    sqlite_lock_probe_cmd.add_argument("--temp-dir", type=Path, help="Existing writable parent for the disposable database")

    service_go_live_cmd = subparsers.add_parser(
        "service-go-live-check",
        help="Compose local Doctor, service probe, and protected operational readiness",
    )
    service_go_live_cmd.add_argument("--config", type=Path, required=True)
    service_go_live_cmd.add_argument("--service-url")
    service_go_live_cmd.add_argument("--auth-token-file", type=Path)
    service_go_live_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                     help="Show JSON (default) or an operator checklist")
    service_go_live_cmd.add_argument("--configured-instance", action="store_true",
                                     help="Check the configured local address, token, and running workspace")
    service_go_live_cmd.add_argument("--require-clean-run-audit", action="store_true",
                                     help="Require complete run audit coverage on the matched local SQLite workspace")
    service_go_live_cmd.add_argument("--require-recurring-dispatch-held", action="store_true",
                                     help="Require the matched running process to confirm recurring dispatch is held")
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
    quickstart_source = quickstart_cmd.add_mutually_exclusive_group()
    quickstart_source.add_argument(
        "--skill",
        type=Path,
        help="Optional local SKILL.md to compile into the new controlled workspace",
    )
    quickstart_source.add_argument(
        "--example", type=_bundled_example_name, metavar="NAME",
        help="Use a bundled Skill by name; try approval-flow without input, or list names with example-skill",
    )
    _add_local_input_options(quickstart_cmd, file_help="Non-secret JSON object for the initial controlled run")
    quickstart_cmd.add_argument("--dry-run", action="store_true", help="Preview input and mapping readiness without creating a workspace")
    quickstart_cmd.add_argument("--show-preview-checksum", action="store_true",
                                help="With --dry-run, bind a ready preview to its Skill, compiled DSL, input and workspace settings")
    quickstart_cmd.add_argument("--expected-preview-checksum", metavar="SHA256", type=_preview_checksum_arg,
                                help="Initialize only the first run matching the reviewed quickstart preview")
    quickstart_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                help="Show JSON (default) or a guided terminal handoff")
    quickstart_cmd.add_argument(
        "--execution-notes", action="store_true",
        help="Explain built-in node behavior; requires --dry-run --format text",
    )

    backup_cmd = subparsers.add_parser(
        "backup",
        help="Create a verified offline backup of self-hosted SQLite state",
    )
    backup_cmd.add_argument("--state-dir", type=Path, required=True)
    backup_cmd.add_argument("--output-dir", type=Path, required=True)

    backup_readiness_cmd = subparsers.add_parser(
        "backup-readiness",
        help="Check local SQLite backup readiness without starting the service",
    )
    backup_readiness_cmd.add_argument("--state-dir", type=Path, required=True)
    backup_readiness_cmd.add_argument("--format", choices=("json", "text"), default="json",
                                      help="Show JSON (default) or offline backup guidance")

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
    restore_cmd.add_argument("--require-clean-run-audit", action="store_true",
                             help="Publish only if every staged SQLite run matches its audit counts")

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
    resume_published_cmd.add_argument(
        "--require-ready-http-request", action="store_true",
        help="Refuse the selected branch before deciding if its saved-input HTTP checks fail "
             "(requires SQLite and the observed waiting sequence)",
    )
    resume_published_cmd.add_argument(
        '--outcome-only', action='store_true',
        help='Look up the recorded decision for an observed SQLite waiting event without deciding',
    )
    resume_published_cmd.add_argument(
        '--summary', action='store_true',
        help='Print only a fixed, value-free result status after a successful decision',
    )
    resume_published_cmd.add_argument(
        '--expected-waiting-sequence', type=_expected_waiting_sequence_arg,
        help='Require the reviewed one-based human_gate_waiting event position (1-1000000000)',
    )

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
    service_resume_cmd.add_argument(
        '--outcome-only', action='store_true',
        help='Look up the recorded decision for the observed waiting event without submitting one',
    )
    service_resume_cmd.add_argument(
        '--expected-waiting-sequence', type=_expected_waiting_sequence_arg,
        help='Require the observed human_gate_waiting sequence from service-show (1-1000000000)',
    )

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
        description="Show the latest run detail. For earlier numbered events, use service-run-events.",
    )
    service_show_cmd.add_argument("run_id")
    service_show_cmd.add_argument("--detail-version", choices=("0.1.0", "0.2.0"),
                                  help="Require this version of the run detail report")
    service_show_cmd.add_argument("--service-url", required=True)
    service_show_cmd.add_argument("--auth-token-file", type=Path, required=True)

    event_page_cmd = subparsers.add_parser("service-run-events", help="Read a page of redacted events for one run")
    event_page_cmd.add_argument("run_id")
    event_page_cmd.add_argument("--service-url", required=True)
    event_page_cmd.add_argument("--auth-token-file", type=Path, required=True)
    event_page_cmd.add_argument("--limit", type=_positive_page_decimal, default=25, help="Events per page (1–50; default 25)")
    event_page_cmd.add_argument("--before-sequence", type=_positive_page_decimal, help="Read events strictly before this run event number")
    event_page_cmd.add_argument("--format", choices=["json", "text"], default="json")
    event_page_cmd.add_argument("--explain-stop", action="store_true",
                                help="Include a recorded runtime deadline or visit limit if this page contains the final failure")

    service_approval_review_cmd = subparsers.add_parser(
        "service-approval-review", help="Show guarded decision commands from authenticated run evidence",
    )
    service_approval_review_cmd.add_argument("run_id")
    service_approval_review_cmd.add_argument("--service-url", required=True)
    service_approval_review_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_approval_review_cmd.add_argument("--format", choices=["text", "json"], default="text")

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

    service_schedule_get_cmd = subparsers.add_parser(
        "service-recurring-schedule-get", help="Read one redacted recurring schedule and its edit revision",
    )
    service_schedule_get_cmd.add_argument("schedule_id")
    service_schedule_get_cmd.add_argument("--service-url", required=True)
    service_schedule_get_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_receipt_cmd = subparsers.add_parser(
        "service-recurring-schedule-update-receipt", help="Read a recent schedule update outcome without writing",
    )
    service_schedule_receipt_cmd.add_argument("operation_id")
    service_schedule_receipt_cmd.add_argument("--service-url", required=True)
    service_schedule_receipt_cmd.add_argument("--auth-token-file", type=Path, required=True)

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

    service_dispatch_find_run_cmd = subparsers.add_parser(
        "service-recurring-dispatch-find-run", help="Find an existing recurring dispatch run without retrying",
    )
    service_dispatch_find_run_cmd.add_argument("dispatch_id")
    service_dispatch_find_run_cmd.add_argument("--service-url", required=True)
    service_dispatch_find_run_cmd.add_argument("--auth-token-file", type=Path, required=True)
    service_dispatch_find_run_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                               help="Show JSON (default) or read-only recovery guidance")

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
    service_wait_target = service_wait_cmd.add_mutually_exclusive_group(required=True)
    service_wait_target.add_argument("--service-url", help="Explicit HTTPS or loopback HTTP origin")
    service_wait_target.add_argument("--config", type=Path, help="Read the loopback target from a local service configuration")
    service_wait_cmd.add_argument(
        "--timeout-seconds",
        type=float,
        default=60.0,
        help="Readiness wait budget (up to 300 seconds; default: 60; 0 runs one probe)",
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
    service_preflight_cmd.add_argument("workflow_id")
    service_preflight_cmd.add_argument("--version", required=True)
    service_preflight_cmd.add_argument("--input", type=Path)
    service_preflight_cmd.add_argument("--format", choices=["json", "text"], default="json")
    service_preflight_profile = service_preflight_cmd.add_mutually_exclusive_group()
    service_preflight_profile.add_argument("--http-mapping-checks", action="store_true",
                                           help="Opt into detailed HTTP mapping checks")
    service_preflight_profile.add_argument("--http-request-checks", action="store_true",
                                           help="Check HTTP request configuration as well as input mappings")
    service_preflight_cmd.add_argument("--service-url", required=True)
    service_preflight_cmd.add_argument("--auth-token-file", type=Path, required=True)

    _add_service_release_commands(subparsers)
    for publisher in (publish_cmd, authoring_publish_cmd, bundle_publish_cmd):
        _add_candidate_pin(publisher)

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
    service_trigger_mode = service_trigger_cmd.add_mutually_exclusive_group()
    service_trigger_mode.add_argument(
        "--require-ready-input", action="store_true",
        help="Check input and HTTP mappings for the exact published version before triggering",
    )
    service_trigger_mode.add_argument(
        "--require-ready-http-request", action="store_true",
        help="Check input, mappings, and HTTP request configuration for the exact published version before triggering",
    )
    service_trigger_mode.add_argument(
        "--receipt-only", action="store_true",
        help="Look up a matching saved receipt without starting or replaying a run",
    )
    service_trigger_mode.add_argument(
        "--find-run", action="store_true",
        help="Find an existing run bound to the original trigger without executing it",
    )
    service_trigger_cmd.add_argument("--format", choices=["json", "text"], default="json",
                                     help="Show JSON (default) or read-only guidance with --find-run")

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
        service_schedule_state_cmd.add_argument("--expected-revision", help="Observed revision from schedule-get")
        service_schedule_state_cmd.add_argument("--operation-id", help="Fresh schedop_ identifier for read-only outcome lookup")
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
    service_schedule_update_cmd.add_argument("--expected-revision", help="Observed revision from schedule-get")
    service_schedule_update_cmd.add_argument("--operation-id", help="Fresh schedop_ identifier for read-only outcome lookup")
    service_schedule_update_cmd.add_argument("--auth-token-file", type=Path, required=True)

    service_schedule_patch_cmd = subparsers.add_parser(
        "service-recurring-schedule-patch",
        help="Patch recurring schedule fields or repair an unusable key prefix without replacing input",
    )
    service_schedule_patch_cmd.add_argument("schedule_id")
    service_schedule_patch_cmd.add_argument(
        "schedule",
        type=Path,
        help="JSON object with repair_key_prefix alone, or safe schedule fields: "
             "workflow_id, version, starts_at, interval_seconds, missed_run_policy, enabled",
    )
    service_schedule_patch_cmd.add_argument(
        "--expected-next-run-at",
        required=True,
        help="Last observed next_run_at; prevents stale patches from overwriting progress",
    )
    service_schedule_patch_cmd.add_argument("--service-url", required=True)
    service_schedule_patch_cmd.add_argument("--expected-revision", help="Observed revision from schedule-get")
    service_schedule_patch_cmd.add_argument("--operation-id", help="Fresh schedop_ identifier for read-only outcome lookup")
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
    service_schedule_delete_cmd.add_argument("--expected-revision", help="Observed revision from schedule-get")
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
    service_audit_mode = service_audit_cmd.add_mutually_exclusive_group()
    service_audit_mode.add_argument(
        "--run-id",
        default="",
        help="Inspect one run when the global bounded report is truncated",
    )
    service_audit_mode.add_argument(
        "--summary", action="store_true",
        help="Print only coverage and audit difference counts, without run identifiers",
    )
    service_audit_mode.add_argument("--page", action="store_true", help="Inspect a bounded page ordered by run ID")
    service_audit_mode.add_argument("--scan", action="store_true", help="Check multiple pages and report their combined coverage")
    service_audit_cmd.add_argument("--max-items", type=int, help="Page size, from 1 through 32 (default: 32)")
    service_audit_cmd.add_argument("--cursor", help="Continue a page with its returned next_cursor")
    service_audit_cmd.add_argument("--max-pages", type=int, help="Scan page budget, from 1 through 100 (default: 32)")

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

    control_run_page_cmd = subparsers.add_parser(
        "control-run-page", help="Page redacted run summaries from existing read-only SQLite state",
    )
    control_run_page_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    control_run_page_cmd.add_argument("--status", default="", help="Filter by an exact run status")
    control_run_page_cmd.add_argument("--workflow-id", default="", help="Filter by an exact workflow ID")
    control_run_page_cmd.add_argument("--cursor", default="", help="Continue a page with the same filters")
    control_run_page_cmd.add_argument("--max-items", type=int, default=100, help="Maximum page size (1-100)")

    control_run_cmd = subparsers.add_parser("control-run", help="Show a control-plane run detail")
    control_run_cmd.add_argument("run_id")
    control_run_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    control_run_cmd.add_argument("--storage", choices=["json", "sqlite"], default="sqlite")
    control_run_cmd.add_argument(
        "--redacted", action="store_true",
        help="Read bounded status and numbered events from existing SQLite state without business payloads",
    )

    approval_review_cmd = subparsers.add_parser(
        "approval-review", help="Show guarded decision commands for a reviewed local SQLite gate",
    )
    approval_review_cmd.add_argument("run_id")
    approval_review_cmd.add_argument("--state-dir", type=Path, default=Path(".skill2workflow"))
    approval_review_cmd.add_argument("--format", choices=["text", "json"], default="text")
    approval_review_cmd.add_argument("--show-effects", action="store_true",
                                     help="Include actions, attempt limits and next gates on both saved DSL branches")
    approval_review_cmd.add_argument("--http-request-checks", action="store_true",
                                     help="Show effects and check reachable HTTP requests against saved input offline")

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
    audit_consistency_mode = audit_consistency_cmd.add_mutually_exclusive_group()
    audit_consistency_mode.add_argument("--run-id", default="")
    audit_consistency_mode.add_argument("--scan", action="store_true", help="Scan stopped SQLite state without initializing it")
    audit_consistency_cmd.add_argument("--max-items", type=int, help="Page size, from 1 through 32 (default: 32)")
    audit_consistency_cmd.add_argument("--cursor", help="Continue a scan with its returned next_cursor")
    audit_consistency_cmd.add_argument("--max-pages", type=int, help="Scan page budget, from 1 through 100 (default: 32)")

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
    audit_evidence_verify_cmd.add_argument(
        "--check-page-consistency", action="store_true",
        help="Check first-page counts and cursor against the declared chain count; not a provenance proof",
    )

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

    if command_hint is not None and not subparsers.matched:
        return _command_parser()  # Let argparse diagnose unknown commands as usual.
    for name, command in registered_commands.items():
        if name in _COMMAND_HANDLERS:
            command.set_defaults(func=_COMMAND_HANDLERS[name])
    return parser


def _main(argv=None) -> int:
    console = argv is None
    if console:
        argv = sys.argv[1:]
    if console and argv and not argv[0].startswith('-'):
        # A normal console process handles just one literal subcommand. Leave
        # top-level flags and ambiguous forms to the complete native parser.
        parser = _build_command_parser(argv[0])
    else:
        parser = _command_parser()
    args = parser.parse_args(argv)
    if args.command in ("explain", "preflight") and args.legacy_inference and args.workflow is not None:
        parser.error("--legacy-inference requires --skill or --example")
    if args.command == 'preflight' and args.require_ordered_steps and args.workflow is not None:
        parser.error('--require-ordered-steps requires --skill or --example; saved DSL has no original Skill to check')
    if args.command == 'write-back' and args.explain_mismatch and args.check_export is None:
        parser.error('--explain-mismatch requires --check-export')
    if args.command in {"audit-consistency", "service-audit-consistency"}:
        page_mode = args.command == "service-audit-consistency" and args.page
        if not (page_mode or args.scan) and (args.max_items is not None or args.cursor is not None):
            parser.error("--max-items and --cursor require paging or scanning")
        if not args.scan and args.max_pages is not None:
            parser.error("--max-pages requires --scan")
        if args.command == "audit-consistency" and args.scan and args.storage != "sqlite":
            parser.error("offline run audit scan requires --storage sqlite")
    if args.command in {'explain', 'bundle-explain'} and args.execution_notes and args.format != 'text':
        parser.error('--execution-notes requires --format text')
    if args.command == 'explain' and args.expected_workflow_checksum is not None and args.node_page is None:
        parser.error('--expected-workflow-checksum requires --node-page')
    if args.command == 'quickstart' and args.execution_notes and not (args.dry_run and args.format == 'text'):
        parser.error('--execution-notes requires --dry-run --format text')
    if args.command == 'quickstart' and args.show_preview_checksum and not args.dry_run:
        parser.error('--show-preview-checksum requires --dry-run')
    if args.command == 'quickstart' and args.expected_preview_checksum is not None and args.dry_run:
        parser.error('--expected-preview-checksum is for initialization, not --dry-run')
    if args.command == 'service-trigger' and args.format == 'text' and not args.find_run:
        parser.error('--format text requires --find-run for service-trigger')
    if args.command == 'sqlite-lock-probe' and args.wal_read and args.iterations is not None:
        parser.error('--iterations cannot be used with --wal-read')
    if args.command == 'resume' and args.outcome_only and args.reviewed_bundle_summary is None:
        parser.error('--outcome-only requires --reviewed-bundle-summary for a standalone run')
    if args.command == 'resume' and args.dry_run and args.reviewed_bundle_summary is None:
        parser.error('--dry-run requires --reviewed-bundle-summary')
    if args.command == 'resume' and args.format is not None and not args.dry_run:
        parser.error('--format requires --dry-run for a standalone resume')
    if args.command == "show" and args.before_waiting_sequence is not None and not args.list_gates:
        parser.error("--before-waiting-sequence requires --list-gates")
    if args.command == "show" and args.format is not None and not (args.http_results or args.gate_trace or args.list_gates):
        parser.error("--format requires --http-results, --gate-trace or --list-gates for show")
    if args.command == 'resume' and args.http_request_checks and not args.dry_run:
        parser.error('--http-request-checks requires --dry-run for a standalone resume')
    if args.command == 'resume' and args.require_ready_http_request:
        if args.reviewed_bundle_summary is None:
            parser.error('--require-ready-http-request requires --reviewed-bundle-summary')
        if args.dry_run:
            parser.error('use --http-request-checks for --dry-run; --require-ready-http-request guards a decision')
    if args.command in {'resume-published', 'service-resume'} and args.outcome_only:
        if args.expected_waiting_sequence is None:
            parser.error('--outcome-only requires --expected-waiting-sequence')
        if args.command == 'resume-published' and args.storage != 'sqlite':
            parser.error('--outcome-only requires --storage sqlite for a local run')
    if args.command == "resume-published" and args.require_ready_http_request:
        if args.storage != "sqlite" or args.expected_waiting_sequence is None:
            parser.error("--require-ready-http-request requires --storage sqlite and --expected-waiting-sequence")
    if args.command == "service-go-live-check":
        if args.require_clean_run_audit and not args.configured_instance:
            parser.error("--require-clean-run-audit requires --configured-instance")
        if args.require_recurring_dispatch_held and not args.configured_instance:
            parser.error("--require-recurring-dispatch-held requires --configured-instance")
        if args.configured_instance and (args.service_url is not None or args.auth_token_file is not None):
            parser.error("--configured-instance cannot be combined with --service-url or --auth-token-file")
        if not args.configured_instance and (args.service_url is None or args.auth_token_file is None):
            parser.error("supply both --service-url and --auth-token-file, or use --configured-instance")
    release_action = getattr(args, "release_action", None)
    if (release_action == "release-preflight"
            and not args.http_request_checks and (args.input is not None or args.format == "text")):
        parser.error("--input and --format text require --http-request-checks for release preflight")
    if args.command == "backup-readiness":
        return _local_backup_readiness(args.state_dir, output_format=args.format)
    if args.command in {"example-skill", "example-input"}:
        if args.name is None:
            print("\n".join(EXAMPLE_SKILL_NAMES if args.command == "example-skill" else sorted(EXAMPLE_INPUTS)))
            return 0
        if args.command == "example-input":
            source = json.dumps(EXAMPLE_INPUTS[args.name], indent=2) + "\n"
        else:
            from .example_skills import read_example_skill
            source = read_example_skill(args.name)
        output = getattr(sys.stdout, "buffer", None)
        if output is None:
            sys.stdout.write(source)
        else:
            output.write(source.encode("utf-8"))
        return 0
    if args.command == "rehearse":
        if args.example == "http-action-flow":
            from .rehearsal_action import rehearse_http_action
            return rehearse_http_action(sys.stdin, sys.stdout, sys.stderr, ready=args.provider_result != "not-ready")
        if args.provider_result is not None:
            parser.error("--provider-result applies only to the http-action-flow rehearsal")
        if args.example == "http-operation-retry":
            from .rehearsal_retry import rehearse_operation_retry
            return rehearse_operation_retry(sys.stdin, sys.stdout, sys.stderr)
        from .rehearsal import rehearse_two_stage
        return rehearse_two_stage(sys.stdin, sys.stdout, sys.stderr)
    _load_command_dependencies(args.command)
    return args.func(args)


def cmd_parse(args: argparse.Namespace) -> int:
    _print_json(parse_skill_file(args.skill))
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    ir = parse_skill_file(args.skill, require_ordered_steps=args.require_ordered_steps)
    workflow = compile_ir_to_workflow(ir, legacy_inference=args.legacy_inference)
    review = summarize_skill_compile(ir, workflow)
    written = _write_authoring_json(args, workflow, ("Skill source", args.skill))
    if args.review:
        _print_json(review if written else {"workflow": workflow, "review": review})
    elif not written:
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


def cmd_validate(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    structured_errors = validate_workflow_structured(workflow, legacy_diagnostics=args.legacy_diagnostics)
    if args.format == "json":
        _print_json(
            {
                "valid": not structured_errors,
                "schema_version": workflow.get("schema_version") if isinstance(workflow, dict) else None,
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


def cmd_diff(args: argparse.Namespace) -> int:
    def operand(path, side):
        try:
            if args.skills:
                workflow, origins = _compile_review_skill(path, locate_steps=args.format == "text")
            else:
                return _load_json(path), None
        except (OSError, ValueError, RecursionError):
            if args.skills:
                raise ValueError(f"could not compile {side} Skill; check the source with explain --skill FILE. "
                                 "For saved Workflow DSL files, use diff without --skills.") from None
            raise ValueError(f"could not read {side} draft as a bounded UTF-8 JSON file") from None
        _check_compiled_review_size(workflow, f"{side} Skill", "draft diff")
        return workflow, origins

    before, old_lines = operand(args.from_workflow, "from")
    after, new_lines = operand(args.to_workflow, "to")
    report = build_draft_diff(before, after)
    counts = (len(old_lines), len(new_lines)) if old_lines is not None and new_lines is not None else None
    print(render_draft_diff(report, args.format, operands=(before, after), skill_step_counts=counts), end="")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    if args.command == "explain" and args.node_page is not None:
        from .explanation_page import build_explanation_page, render_explanation_page
        workflow, source_lines = _load_review_workflow(args, locate_steps=True)
        report = build_explanation_page(workflow, args.node_page, expected_checksum=args.expected_workflow_checksum,
                                        fresh_step_annotations=source_lines)
        print(render_explanation_page(report, args.format), end="")
        return 0
    from .explain import ExplanationGraphLimitExceeded
    workflow, source_lines = _load_review_workflow(args, locate_steps=args.execution_notes)
    try:
        if args.execution_notes:
            print(render_workflow_execution_notes(workflow, fresh_step_annotations=source_lines), end="")
            return 0
        if getattr(args, "draft_review", False):
            from .explain import build_draft_explanation
            explanation = build_draft_explanation(workflow)
        else:
            explanation = build_workflow_explanation(workflow)
    except ExplanationGraphLimitExceeded as exc:
        if args.command == "explain":
            raise ValueError(f"{exc}; for a bounded node review, add --node-page 1") from None
        raise
    if args.format == "text":
        print(render_workflow_explanation_text(explanation), end="")
    else:
        _print_json(explanation)
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    bundled = args.command == "bundle-preflight"
    workflow, generated_skill_step = _load_preflight_workflow(args)
    if args.input_stdin:
        try:
            input_value = _read_local_input_stdin(args.command)
        except KeyboardInterrupt:
            print("Preflight input interrupted; no check was run.", file=sys.stderr)
            return 130
    else:
        input_value = _load_json(args.input) if args.input is not None else None
    input_present = args.input_stdin or args.input is not None
    if bundled and input_present:
        input_value = normalize_trigger_input(input_value, label="bundle input")
    hints = {} if args.format == "text" and (args.http_request_checks or args.http_mapping_checks) else None
    report = build_workflow_preflight(
        workflow,
        input_value=input_value,
        input_present=input_present,
        http_mapping_checks=args.http_mapping_checks,
        http_request_checks=args.http_request_checks,
        mapping_hints=hints,
    )
    if args.format == "text":
        print(render_workflow_preflight_text(
            report, input_schema=workflow.get("input_schema"), local_nodes=workflow["nodes"],
            local_input=input_value if input_present else {}, mapping_hints=hints,
            generated_skill_step=generated_skill_step,
        ), end="")
        if (not bundled and args.workflow is None and any(
                item["status"] in {"missing_request", "missing_url"} for item in report.get("http_requests", ())
        )):
            print("Skill correction: declare the intended HTTP request on the indicated ordered step. "
                  "For annotation syntax, run: skill2workflow example-skill http-action-flow")
            if args.example is not None:
                print("To edit a local copy, print the bundled source with: skill2workflow example-skill " + args.example)
    else:
        _print_json(report)
    return 0 if report["ready"] else 1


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


def cmd_bundle_export_dsl(args: argparse.Namespace) -> int:
    _print_json(export_bundle_dsl(args.bundle, args.output, expected_bundle_sha256=args.expected_bundle_sha256))
    return 0


def cmd_bundle_diff(args: argparse.Namespace) -> int:
    compare = diff_workflow_bundles_text if args.format == "text" else diff_workflow_bundles
    result = compare(
        args.from_bundle, args.to_bundle,
        expected_from_bundle_sha256=args.expected_from_bundle_sha256,
        expected_to_bundle_sha256=args.expected_to_bundle_sha256,
        include_archive_digests=args.include_archive_digests,
    )
    if args.format == "text":
        print(result, end="")
    else:
        _print_json(result)
    return 0


def cmd_bundle_run(args: argparse.Namespace) -> int:
    workflow, bundle_report = load_verified_workflow_bundle_with_report(
        args.bundle, expected_bundle_sha256=args.expected_bundle_sha256,
    )
    input_value = _load_bundle_input(args.input)
    hints = {} if args.format == "text" and args.require_ready_http_request else None
    preflight = build_workflow_preflight(
        workflow,
        input_value=input_value,
        input_present=args.input is not None,
        http_request_checks=args.require_ready_http_request,
        mapping_hints=hints,
    )
    if not preflight["ready"]:
        if args.format == "text":
            print(render_workflow_preflight_text(
                preflight, input_schema=workflow.get("input_schema"), local_nodes=workflow["nodes"],
                local_input=input_value if args.input is not None else {}, mapping_hints=hints,
            ), end="")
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
    if not _write_authoring_json(args, graph, ("Workflow DSL input", args.workflow),
                                 ("run-state input", args.run_state)):
        _print_json(graph)
    return 0


def cmd_write_back(args: argparse.Namespace) -> int:
    if args.export_draft and args.check_export is not None:
        raise ValueError("--export-draft and --check-export require separate commands")
    if args.check_export is not None:
        from .editor_exports import verify_editor_exports

        def document(path, label):
            try:
                value = _load_json(path)
            except (OSError, ValueError, RecursionError):
                value = None
            if not isinstance(value, dict):
                raise ValueError(f"could not read {label} as a bounded JSON object")
            return value

        verify_editor_exports(document(args.workflow, "original Workflow DSL"), document(args.litegraph, "LiteGraph"),
                              document(args.check_export, "saved DSL"), explain_mismatch=args.explain_mismatch)
        print("Editor exports match.")
        return 0
    try:
        updated = _write_back_workflow(_load_json(args.workflow), _load_json(args.litegraph), export_draft=args.export_draft)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.export_draft and (args.output or args.atomic_output):
        from ._atomic_publish import publish_new_file, staged_file
        destination = args.output or args.atomic_output
        data = json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        with staged_file(destination, data) as staged:
            publish_new_file(staged, destination)
        return 0
    if not _write_authoring_json(args, updated, ("LiteGraph input", args.litegraph)):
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
    if args.reviewed_bundle_summary is not None:
        try:
            review = _load_json(args.reviewed_bundle_summary)
        except (OSError, ValueError):
            raise ValueError("cannot read the reviewed Bundle summary; supply its JSON file") from None
        if args.dry_run:
            from .bundle_runs import preview_reviewed_bundle
            from .gate_preview import render_gate_preview

            hints = {} if args.http_request_checks and args.format == "text" else None
            preview = preview_reviewed_bundle(args.state_dir, args.storage, args.run_id, review,
                                              approved=not args.reject, http_request_checks=args.http_request_checks,
                                              source_hints=hints)
            if args.format == "text":
                print(render_gate_preview(preview, source_hints=hints), end="")
            else:
                _print_json(preview)
            return 0
        if args.outcome_only:
            from .bundle_runs import read_reviewed_bundle_outcome

            return _control_action(lambda: read_reviewed_bundle_outcome(
                args.state_dir, args.storage, args.run_id, review, approved=not args.reject,
            ), success_status="recorded")
        return _approval_decision_action(lambda: resume_reviewed_bundle(
            args.state_dir, args.storage, args.run_id, review, approved=not args.reject,
            credential_provider=lambda: _credential_provider(args), connector_runtime=lambda: _connector_runtime(args),
            require_ready_http_request=args.require_ready_http_request,
        ), guarded=True, bundle=True)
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
    if args.bundle_summary or args.http_results or args.gate_trace or args.list_gates:
        from .storage import read_existing_run_state

        state = read_existing_run_state(args.state_dir, args.storage, args.run_id,
                                        reject_duplicates=args.gate_trace is not None or args.list_gates)
        if args.list_gates:
            from .gate_history import build_gate_history, render_gate_history

            report = build_gate_history(state, before=args.before_waiting_sequence)
            if args.format == "text":
                print(render_gate_history(report), end="")
            else:
                _print_json(report)
        elif args.gate_trace is not None:
            from .gate_trace import build_gate_trace, render_gate_trace

            report = build_gate_trace(state, args.gate_trace)
            if args.format == "text":
                print(render_gate_trace(report, events=state["events"]), end="")
            else:
                _print_json(report)
        elif args.http_results:
            from .run_http_results import build_run_http_results, render_run_http_results

            report = build_run_http_results(state)
            if args.format == "text":
                print(render_run_http_results(report, events=state["events"]), end="")
            else:
                _print_json(report)
        else:
            _print_json(_bundle_run_summary(state))
        return 0
    _print_json(LocalExecutor(args.state_dir, storage=args.storage).get_run(args.run_id))
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    if args.command == "authoring-publish":
        workflow = load_verified_authoring_workflow(args.output_dir)
    elif args.command == "bundle-publish":
        workflow = load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256)
    else:
        workflow = _load_json(args.workflow)
    return _control_action(lambda: _publish_workflow(
        workflow, args.state_dir, args.storage, expected_candidate_checksum=args.expected_candidate_checksum,
    ))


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
    if args.format == "text":
        print(render_service_doctor_text(result), end="")
    else:
        _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_sqlite_lock_probe(args: argparse.Namespace) -> int:
    result = (probe_wal_read(temp_dir=args.temp_dir) if args.wal_read
              else probe_sqlite_locks(args.iterations or 1000, temp_dir=args.temp_dir))
    _print_json(result)
    return 0 if result["outcome"] == "no_failure_observed" else 1


def cmd_service_go_live_check(args: argparse.Namespace) -> int:
    try:
        result = assess_go_live(
            args.config,
            args.service_url,
            args.auth_token_file,
            verify_lark_tenant_credential=args.verify_lark_tenant_credential,
            **({"configured_instance": True} if args.configured_instance else {}),
            **({"require_clean_run_audit": True} if args.require_clean_run_audit else {}),
            **({"require_recurring_dispatch_held": True} if args.require_recurring_dispatch_held else {}),
        )
    except KeyboardInterrupt:
        if not (args.require_clean_run_audit or args.require_recurring_dispatch_held):
            raise
        print("go-live check interrupted", file=sys.stderr)
        return 130
    if args.format == "text":
        print(render_go_live_text(result), end="")
    else:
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
        ),
        interrupt_message="service bootstrap interrupted",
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
    handoff_options = {}
    if args.format == "text" and not args.dry_run:
        handoff_options["text_handoff_encoding"] = getattr(sys.stdout, "encoding", None) or "utf-8"
    with_preview_text = args.dry_run and args.format == "text"

    def quickstart_result():
        options = {
            "host": args.host, "port": args.port, "skill_path": args.skill,
        }
        if args.input_stdin:
            options["trigger_input"] = _require_trigger_input_object(_read_local_input_stdin(args.command))
        elif args.input is not None:
            options["trigger_input"] = _load_trigger_input(args.input)
        if args.example is not None:
            options["example_name"] = args.example
        if args.show_preview_checksum:
            options["show_preview_checksum"] = True
        if args.expected_preview_checksum is not None:
            options["expected_preview_checksum"] = args.expected_preview_checksum
        if with_preview_text:
            return preview_quickstart_text(args.root, execution_notes=args.execution_notes, **options)
        return initialize_quickstart_workspace(args.root, dry_run=args.dry_run, **options, **handoff_options)

    return _quickstart_action(
        quickstart_result,
        readiness=args.dry_run,
        output_format=args.format,
        with_preview_text=with_preview_text,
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
    if args.require_clean_run_audit:
        try:
            return _backup_action(lambda: restore_state_backup(
                args.backup_dir, args.state_dir, require_clean_run_audit=True,
            ))
        except KeyboardInterrupt:
            print("restore interrupted; inspect the destination before retrying", file=sys.stderr)
            return 130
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
    if args.outcome_only:
        from .approval_review import read_local_approval_outcome

        return _control_action(
            lambda: read_local_approval_outcome(args.state_dir, args.run_id,
                                                args.expected_waiting_sequence, approved=not args.reject),
            success_status="recorded",
        )
    resume_options = {}
    if args.expected_waiting_sequence is not None:
        resume_options['expected_waiting_sequence'] = args.expected_waiting_sequence
    guarded_sqlite = args.storage == "sqlite" and args.expected_waiting_sequence is not None
    def resume_published():
        if guarded_sqlite:
            from .local_approval import resume_reviewed_sqlite_run

            state = resume_reviewed_sqlite_run(
                args.state_dir, args.run_id, approved=not args.reject,
                expected_waiting_sequence=args.expected_waiting_sequence,
                credential_provider_factory=lambda: _credential_provider(args),
                require_ready_http_request=args.require_ready_http_request,
            )
        else:
            state = LocalControlPlane(
                args.state_dir,
                storage=args.storage,
                credential_provider=_credential_provider(args),
            ).resume_published_run(
                args.run_id, approved=not args.reject, **resume_options
            )
        if not args.summary:
            return state
        status = state.get('status') if isinstance(state, dict) else None
        if type(status) is not str or status not in (
            'created', 'running', 'waiting', 'completed', 'failed', 'cancelled', 'interrupted'
        ):
            status = 'other'
        return {'schema_version': 'skill2workflow-resume-summary-0.1.0', 'status': status}
    return _approval_decision_action(resume_published, guarded=guarded_sqlite)


def cmd_cancel_run(args: argparse.Namespace) -> int:
    return _control_action(lambda: _cancel_run(args))


def cmd_service_resume(args: argparse.Namespace) -> int:
    if args.outcome_only:
        from .approval_review import fetch_service_approval_outcome

        return _service_action(
            lambda: fetch_service_approval_outcome(
                args.service_url, args.auth_token_file, args.run_id,
                args.expected_waiting_sequence, approved=not args.reject,
            ),
            success_status="recorded",
        )
    resume_options = {}
    if args.expected_waiting_sequence is not None:
        resume_options['expected_waiting_sequence'] = args.expected_waiting_sequence
    return _approval_decision_action(
        lambda: post_run_resume(
            args.service_url,
            args.auth_token_file,
            args.run_id,
            approved=not args.reject,
            **resume_options,
        ),
        guarded=args.expected_waiting_sequence is not None,
        remote=True,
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


def cmd_service_run_events(args: argparse.Namespace) -> int:
    from .run_event_page import checked_options, render_event_page
    from .service_client import fetch_run_event_page
    try:
        checked_options(args.limit, args.before_sequence)
    except ValueError as error:
        _command_parser().error(str(error))
    return _service_action(
        lambda: fetch_run_event_page(args.service_url, args.auth_token_file, args.run_id,
                                     limit=args.limit, before_sequence=args.before_sequence, explain_stop=args.explain_stop),
        text_renderer=render_event_page if args.format == "text" else None,
    )


def cmd_service_approval_review(args: argparse.Namespace) -> int:
    from .approval_review import build_service_approval_review

    return _approval_review_action(
        lambda: build_service_approval_review(args.service_url, args.auth_token_file, args.run_id),
        args.format,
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


def cmd_service_recurring_schedule_get(args: argparse.Namespace) -> int:
    return _service_action(lambda: fetch_recurring_schedule_edit_state(
        args.service_url, args.auth_token_file, args.schedule_id,
    ))


def cmd_service_recurring_schedule_update_receipt(args: argparse.Namespace) -> int:
    return _service_action(lambda: fetch_recurring_schedule_update_receipt(
        args.service_url, args.auth_token_file, args.operation_id,
    ))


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


def cmd_service_recurring_dispatch_find_run(args: argparse.Namespace) -> int:
    renderer = None
    if args.format == "text":
        from .triggers import render_recurring_dispatch_run_review_text
        renderer = render_recurring_dispatch_run_review_text
    return _service_action(lambda: fetch_recurring_dispatch_run_review(
        args.service_url, args.auth_token_file, args.dispatch_id,
    ), text_renderer=renderer)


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
    service_url = args.service_url
    if args.config is not None:
        try:
            config = load_service_config(args.config)
        except (OSError, ValueError, RecursionError):
            print("service configuration is unavailable or invalid", file=sys.stderr)
            return 1
        try:
            service_url = config.loopback_origin()
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 1
    return _service_wait_action(
        service_url,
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
    return _service_preflight_action(
        lambda: fetch_workflow_preflight(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
            input_value=_load_json(args.input) if args.input else None,
            input_present=args.input is not None,
            **profile,
        ),
        output_format=args.format,
    )


def cmd_service_workflow_publish(args: argparse.Namespace) -> int:
    def publish_candidate():
        workflow = _load_service_release_candidate(args)
        options = {}
        if args.expected_candidate_checksum is not None:
            options["expected_candidate_checksum"] = args.expected_candidate_checksum
        return post_workflow_release(args.service_url, args.auth_token_file, workflow, **options)

    return _service_action(publish_candidate)


def cmd_service_workflow_release_preflight(args: argparse.Namespace) -> int:
    if not args.http_request_checks:
        return _service_action(lambda: post_workflow_release_preflight(
            args.service_url, args.auth_token_file, _load_service_release_candidate(args),
        ))

    hints = {} if args.format == "text" else None

    def review_candidate():
        workflow = _load_service_release_candidate(args)
        input_value = _load_json(args.input) if args.input is not None else None
        result = post_workflow_release_preflight(
            args.service_url, args.auth_token_file, workflow, http_request_checks=True,
            input_value=input_value, input_present=args.input is not None, mapping_hints=hints,
        )
        return result, workflow, input_value if args.input is not None else {}

    return _service_preflight_action(review_candidate, output_format=args.format, candidate=True, mapping_hints=hints)


def cmd_service_workflow_release_target_review(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: post_workflow_release_target_review(
            args.service_url,
            args.auth_token_file,
            _load_service_release_candidate(args),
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
    options = {}
    if args.require_ready_input:
        options["require_ready_input"] = True
    elif args.require_ready_http_request:
        options["require_ready_http_request"] = True
    elif args.receipt_only:
        options["receipt_only"] = True
    elif args.find_run:
        options["find_run"] = True
    lookup = args.receipt_only or args.find_run

    def trigger_workflow():
        try:
            trigger_input = (None if (args.require_ready_input or args.require_ready_http_request)
                             and args.input is None else _load_trigger_input(args.input))
        except KeyboardInterrupt:
            if lookup:
                raise
            raise TriggerPreparationInterrupted("trigger not sent: input preparation interrupted") from None
        return post_workflow_trigger(
            args.service_url,
            args.auth_token_file,
            args.workflow_id,
            args.version,
            idempotency_key=args.idempotency_key,
            source=args.source,
            trigger_input=trigger_input,
            **options,
        )

    return _service_trigger_action(trigger_workflow, lookup=lookup, output_format=args.format)


def cmd_service_schedule_disable(args: argparse.Namespace) -> int:
    state_kwargs = {}
    if args.expected_next_run_at is not None:
        state_kwargs["expected_next_run_at"] = args.expected_next_run_at
    if args.expected_revision is not None:
        state_kwargs["expected_revision"] = args.expected_revision
    if args.operation_id is not None:
        state_kwargs["operation_id"] = args.operation_id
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
            **({"expected_revision": args.expected_revision} if args.expected_revision is not None else {}),
            **({"operation_id": args.operation_id} if args.operation_id is not None else {}),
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
            **({"expected_revision": args.expected_revision} if args.expected_revision is not None else {}),
            **({"operation_id": args.operation_id} if args.operation_id is not None else {}),
        )
    )


def cmd_service_recurring_schedule_delete(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: delete_recurring_schedule(
            args.service_url,
            args.auth_token_file,
            args.schedule_id,
            expected_next_run_at=args.expected_next_run_at,
            **({"expected_revision": args.expected_revision} if args.expected_revision is not None else {}),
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
    if args.scan:
        return _audit_scan_action(args, lambda **options: scan_run_audit(args.service_url, args.auth_token_file, **options))
    if args.page:
        page_options = {"cursor": args.cursor} if args.cursor is not None else {}
        if args.max_items is not None:
            page_options["max_items"] = args.max_items
        return _service_action(
            lambda: fetch_run_audit_page(args.service_url, args.auth_token_file, **page_options)
        )
    if args.summary:
        return _service_action(
            lambda: fetch_audit_consistency(args.service_url, args.auth_token_file, summary_only=True)
        )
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


def cmd_control_run_page(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: build_local_run_page(
            args.state_dir, max_items=args.max_items, cursor=args.cursor,
            status=args.status, workflow_id=args.workflow_id,
        )
    )


def cmd_control_run(args: argparse.Namespace) -> int:
    if args.redacted:
        return _control_action(
            lambda: build_local_run_review(args.state_dir, args.run_id, storage=args.storage)
        )
    return _control_action(
        lambda: LocalControlPlane(args.state_dir, storage=args.storage).get_run(args.run_id)
    )


def cmd_approval_review(args: argparse.Namespace) -> int:
    from .approval_review import build_approval_review

    hints = {} if args.http_request_checks and args.format == "text" else None
    return _approval_review_action(
        lambda: build_approval_review(args.state_dir, args.run_id, show_effects=args.show_effects,
                                      http_request_checks=args.http_request_checks, source_hints=hints),
        args.format, source_hints=hints,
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
    if args.scan:
        from .run_audit_scan import scan_offline_run_audit

        return _audit_scan_action(args, lambda **options: scan_offline_run_audit(args.state_dir, **options))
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
    _print_json(verify_audit_evidence_file(args.path, check_page_consistency=args.check_page_consistency))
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


_COMMAND_HANDLERS = {
    'parse': cmd_parse,
    'compile': cmd_compile,
    'authoring-export': cmd_authoring_export,
    'authoring-verify': cmd_authoring_verify,
    'authoring-repair': cmd_authoring_repair,
    'authoring-bundle': cmd_authoring_bundle,
    'validate': cmd_validate,
    'diff': cmd_diff,
    'explain': cmd_explain,
    'bundle-explain': cmd_explain,
    'preflight': cmd_preflight,
    'bundle-preflight': cmd_preflight,
    'bundle-create': cmd_bundle_create,
    'bundle-verify': cmd_bundle_verify,
    'bundle-export-dsl': cmd_bundle_export_dsl,
    'bundle-diff': cmd_bundle_diff,
    'bundle-run': cmd_bundle_run,
    'visualize': cmd_visualize,
    'write-back': cmd_write_back,
    'run': cmd_run,
    'resume': cmd_resume,
    'runs': cmd_runs,
    'show': cmd_show,
    'publish': cmd_publish,
    'authoring-publish': cmd_publish,
    'bundle-publish': cmd_publish,
    'deprecate': cmd_deprecate,
    'promote': cmd_promote,
    'workflows': cmd_workflows,
    'workflow-artifacts': cmd_workflow_artifacts,
    'workflow': cmd_workflow,
    'workflow-diff': cmd_workflow_diff,
    'run-published': cmd_run_published,
    'trigger': cmd_trigger,
    'schedule-add': cmd_schedule_add,
    'schedules': cmd_schedules,
    'schedule-dispatches': cmd_schedule_dispatches,
    'schedule-dispatch-review': cmd_schedule_dispatch_review,
    'schedule-dispatch-review-get': cmd_schedule_dispatch_review_get,
    'schedule-disable': cmd_schedule_disable,
    'schedule-enable': cmd_schedule_disable,
    'schedule-run-due': cmd_schedule_run_due,
    'webhook-server': cmd_webhook_server,
    'ui': cmd_ui,
    'service': cmd_service,
    'service-doctor': cmd_service_doctor,
    'sqlite-lock-probe': cmd_sqlite_lock_probe,
    'service-go-live-check': cmd_service_go_live_check,
    'service-lark-tenant-credential-check': cmd_service_lark_tenant_credential_check,
    'service-init': cmd_service_init,
    'service-token-rotate': cmd_service_token_rotate,
    'systemd-unit': cmd_systemd_unit,
    'quickstart': cmd_quickstart,
    'backup': cmd_backup,
    'backup-verify': cmd_backup_verify,
    'backup-list': cmd_backup_list,
    'backup-retention-plan': cmd_backup_retention_plan,
    'restore': cmd_restore,
    'state-upgrade-plan': cmd_state_upgrade_plan,
    'state-upgrade': cmd_state_upgrade,
    'state-retention-plan': cmd_state_retention_plan,
    'state-retention-apply': cmd_state_retention_apply,
    'resume-published': cmd_resume_published,
    'cancel-run': cmd_cancel_run,
    'service-resume': cmd_service_resume,
    'service-cancel': cmd_service_cancel,
    'service-show': cmd_service_show,
    'service-run-events': cmd_service_run_events,
    'service-approval-review': cmd_service_approval_review,
    'service-runs': cmd_service_runs,
    'service-run-page': cmd_service_run_page,
    'service-recurring-schedules': cmd_service_recurring_schedules,
    'service-recurring-schedule-get': cmd_service_recurring_schedule_get,
    'service-recurring-schedule-update-receipt': cmd_service_recurring_schedule_update_receipt,
    'service-recurring-dispatches': cmd_service_recurring_dispatches,
    'service-recurring-dispatch-page': cmd_service_recurring_dispatch_page,
    'service-recurring-dispatch-review': cmd_service_recurring_dispatch_review,
    'service-recurring-dispatch-review-get': cmd_service_recurring_dispatch_review_get,
    'service-recurring-dispatch-find-run': cmd_service_recurring_dispatch_find_run,
    'service-workflow-artifacts': cmd_service_workflow_artifacts,
    'service-backup-readiness': cmd_service_backup_readiness,
    'service-backup-inventory': cmd_service_backup_inventory,
    'service-backup-inventory-page': cmd_service_backup_inventory_page,
    'service-retention-readiness': cmd_service_retention_readiness,
    'service-backup-retention-plan': cmd_service_backup_retention_plan,
    'service-operational-readiness': cmd_service_operational_readiness,
    'service-probe': cmd_service_probe,
    'service-wait': cmd_service_wait,
    'service-audit-integrity': cmd_service_audit_integrity,
    'service-runtime-info': cmd_service_runtime_info,
    'service-workflows': cmd_service_workflows,
    'service-workflow-diff': cmd_service_workflow_diff,
    'service-workflow-explain': cmd_service_workflow_explain,
    'service-workflow-preflight': cmd_service_workflow_preflight,
    'service-workflow-publish': cmd_service_workflow_publish,
    'authoring-service-publish': cmd_service_workflow_publish,
    'bundle-service-publish': cmd_service_workflow_publish,
    'service-workflow-release-preflight': cmd_service_workflow_release_preflight,
    'authoring-service-release-preflight': cmd_service_workflow_release_preflight,
    'bundle-service-release-preflight': cmd_service_workflow_release_preflight,
    'service-workflow-release-target-review': cmd_service_workflow_release_target_review,
    'authoring-service-release-target-review': cmd_service_workflow_release_target_review,
    'bundle-service-release-target-review': cmd_service_workflow_release_target_review,
    'service-workflow-promote': cmd_service_workflow_promote,
    'service-workflow-deprecate': cmd_service_workflow_deprecate,
    'service-trigger': cmd_service_trigger,
    'service-schedule-disable': cmd_service_schedule_disable,
    'service-schedule-enable': cmd_service_schedule_disable,
    'service-recurring-schedule-add': cmd_service_recurring_schedule_add,
    'service-recurring-schedule-update': cmd_service_recurring_schedule_update,
    'service-recurring-schedule-patch': cmd_service_recurring_schedule_patch,
    'service-recurring-schedule-delete': cmd_service_recurring_schedule_delete,
    'service-support-bundle': cmd_service_support_bundle,
    'service-audit-consistency': cmd_service_audit_consistency,
    'service-audit-events': cmd_service_audit_events,
    'control-runs': cmd_control_runs,
    'control-run-page': cmd_control_run_page,
    'control-run': cmd_control_run,
    'approval-review': cmd_approval_review,
    'audit': cmd_audit,
    'audit-consistency': cmd_audit_consistency,
    'audit-verify': cmd_audit_verify,
    'audit-evidence': cmd_audit_evidence,
    'audit-evidence-verify': cmd_audit_evidence_verify,
    'connectors': cmd_connectors,
    'control-snapshot': cmd_control_snapshot,
}


def _load_json(path: Path):
    before = path.stat()  # Follow existing regular-file symlinks for compatibility.
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("JSON document must be a regular file")
    if before.st_size > MAX_CLI_JSON_DOCUMENT_BYTES:
        raise ValueError(f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes")

    def version(details):
        return details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("JSON document must be a regular file")
        if opened.st_size > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes")
        if version(opened) != version(before):
            raise ValueError("JSON document changed while being read")
        chunks, remaining = [], MAX_CLI_JSON_DOCUMENT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes")
        after = os.fstat(descriptor)
        if after.st_size > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes")
        try:
            current = path.stat()
        except OSError:
            raise ValueError("JSON document changed while being read") from None
        if current.st_size > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes")
        if (not stat.S_ISREG(current.st_mode)
                or version(after) != version(before) or version(current) != version(before)):
            raise ValueError("JSON document changed while being read")
    finally:
        os.close(descriptor)
    return _decode_cli_json(raw)


def _load_service_release_candidate(args):
    """Verify the selected local artifact before input, token or transport access."""
    if args.release_source == "bundle":
        return load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256)
    if args.release_source == "output_dir":
        return load_verified_authoring_workflow(args.output_dir)
    return _load_json(args.workflow)


def _load_review_workflow(args, *, locate_steps=False):
    """Return authoritative DSL and optional line origins from the very same Skill read."""
    if args.command in {"bundle-explain", "bundle-preflight"}:
        return load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256), None
    if args.workflow is None:
        return _compile_review_skill(args.skill, example=args.example, locate_steps=locate_steps,
                                     legacy_inference=args.legacy_inference,
                                     paged=getattr(args, "node_page", None) is not None)
    return _load_json(args.workflow), None


def _read_review_skill(path, example, *, require_ordered_steps=False):
    from .parser import parse_skill_text, read_skill_text
    if path is not None:
        source = read_skill_text(path)
        source_path = str(path)
    else:
        from .example_skills import read_example_skill

        source = read_example_skill(example)
        source_path = "SKILL.md"
    _require_markdown_review_source(source)
    return parse_skill_text(source, source_path=source_path, require_ordered_steps=require_ordered_steps)


def _load_preflight_workflow(args):
    # Only a fresh parse distinguishes a fallback from an authored step with
    # the exact same title and ID. Do not infer it from DSL or Bundle metadata.
    if args.command == "preflight" and args.workflow is None:
        ir = _read_review_skill(args.skill, args.example, require_ordered_steps=args.require_ordered_steps)
        from .compiler import compile_ir_to_workflow
        return compile_ir_to_workflow(ir, legacy_inference=args.legacy_inference), not ir["ordered_step_details"]
    workflow, _ = _load_review_workflow(args)
    return workflow, False


def _compile_review_skill(path, *, example=None, locate_steps=False, paged=False, legacy_inference=False):
    from .compiler import compile_ir_to_workflow
    ir = _read_review_skill(path, example)
    if paged:
        from .explanation_page import MAX_PAGE_GRAPH_NODES
        if len(ir["ordered_step_details"]) > MAX_PAGE_GRAPH_NODES:
            raise ValueError(f"node-page review supports at most {MAX_PAGE_GRAPH_NODES} nodes")
    origins = {step["line"]: "node_type" in step for step in ir["ordered_step_details"]} if locate_steps else None
    workflow = compile_ir_to_workflow(ir, legacy_inference=legacy_inference)
    if paged:
        _check_compiled_review_size(workflow, "Skill", "node-page")
    return workflow, origins


def _check_compiled_review_size(workflow, source, review):
    # Match the actual UTF-8 file produced by compile -o, including the text
    # stream's newline translation. Stop counting as soon as review would refuse it.
    size = 0
    for chunk in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(workflow):
        size += len(chunk.replace("\n", os.linesep).encode("utf-8"))
        if size > MAX_CLI_JSON_DOCUMENT_BYTES:
            raise ValueError(f"{source} expands beyond the {MAX_CLI_JSON_DOCUMENT_BYTES}-byte {review} limit")


def _require_markdown_review_source(source):
    # A complete JSON download parsed as prose would compile to a generic
    # review step and give a false READY. Inspect the same bounded Skill read.
    candidate = source.removeprefix("\ufeff").lstrip()
    if not candidate.startswith(("{", "[")):
        return
    try:
        json.loads(candidate, parse_int=str, parse_float=str)
    except json.JSONDecodeError:
        return  # Markdown may start with a link or contain an inline JSON example.
    except RecursionError:
        pass  # Do not issue a readiness report for an unassessable JSON container.
    raise ValueError("--skill expects Markdown. Check Workflow DSL JSON without --skill; "
                     "for an editor graph, use Save DSL first.")


def _read_local_input_stdin(command):
    """Read an explicitly selected input stream, not an implicit file named '-'."""
    from .triggers import MAX_TRIGGER_INPUT_BYTES

    stdin = sys.stdin
    stream = getattr(stdin, "buffer", None)
    if stream is None or stdin.isatty():
        raise ValueError(f"pipe or redirect a JSON object to {command} --input-stdin")
    label = command.removeprefix("bundle-") + " standard input"
    raw = bytearray()
    while len(raw) <= MAX_TRIGGER_INPUT_BYTES:
        try:
            chunk = stream.read(min(64 * 1024, MAX_TRIGGER_INPUT_BYTES + 1 - len(raw)))
        except OSError:
            raise ValueError(f"could not read {label}") from None
        if chunk is None:
            raise ValueError(f"could not read {label}")
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > MAX_TRIGGER_INPUT_BYTES:
        raise ValueError(f"{label} exceeds {MAX_TRIGGER_INPUT_BYTES} bytes")
    if not raw.strip():
        raise ValueError(f"{label} is empty; provide a JSON object such as {{}}")
    return _decode_cli_json(raw)


def _decode_cli_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("JSON document must be UTF-8") from error
    from ._json_values import encode_finite_json, unique_json_object
    try:
        value = json.loads(text, object_pairs_hook=unique_json_object)
    except RecursionError as error:
        raise ValueError("JSON document nesting is too deep") from error
    encode_finite_json(value, label="JSON document")
    return value


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _write_authoring_json(args, value, *protected_inputs) -> bool:
    output = args.atomic_output or args.output
    if output is None:
        return False
    text = json.dumps(value, ensure_ascii=False, indent=2)
    sources = [(label, path.stat()) for label, path in protected_inputs if path is not None]
    if args.atomic_output is not None:
        from ._atomic_publish import publish_authoring_output
        publish_authoring_output(output, text.replace("\n", os.linesep).encode("utf-8"), sources)
        return True

    def open_without_truncating(path, flags):
        return os.open(path, flags & ~os.O_TRUNC, 0o666)

    # Compare the actual opened file, not the spelling of its path. Opening
    # with ordinary "w" would already have erased a hard/symbolic link target.
    with open(output, "w", encoding="utf-8", opener=open_without_truncating) as stream:
        destination = os.fstat(stream.fileno())
        for label, source in sources:
            if os.path.samestat(source, destination):
                raise ValueError(f"output would overwrite the {label}; choose a different output file")
        if stat.S_ISREG(destination.st_mode):
            stream.truncate(0)
        stream.write(text)
    return True


def _publish_workflow(workflow, state_dir: Path, storage: str, *, expected_candidate_checksum=None):
    """Admit the verified document and optional review pin before opening local state."""
    errors = validate_workflow(workflow)
    if errors:
        raise ValueError("; ".join(errors))
    if expected_candidate_checksum is not None:
        from .artifact_io import (
            WorkflowCandidateMismatch, publication_candidate_checksum, validate_expected_candidate_checksum,
        )
        validate_expected_candidate_checksum(expected_candidate_checksum)
        if publication_candidate_checksum(workflow) != expected_candidate_checksum:
            raise WorkflowCandidateMismatch()
    # The writer independently checks its publication projection. Never reopen the source.
    return LocalControlPlane(state_dir, storage=storage).publish_workflow(
        workflow, expected_candidate_checksum=expected_candidate_checksum,
    )


def _control_action(callback, *, success_status=None) -> int:
    try:
        report = callback()
        _print_json(report)
        return 0 if success_status is None or report.get("status") == success_status else 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("run not found", file=sys.stderr)
        return 1


def _audit_scan_action(args, callback) -> int:
    options = {name: getattr(args, name) for name in ("cursor", "max_items", "max_pages")
               if getattr(args, name) is not None}
    try:
        report = callback(**options)
        _print_json(report)
    except KeyboardInterrupt:
        print("run audit scan interrupted", file=sys.stderr)
        return 130
    if report["window"]["stop_reason"] == "interrupted":
        return 130
    return {"clean": 0, "attention": 1, "incomplete": 3}[report["status"]]


def _service_action(callback, *, success_status=None, text_renderer=None) -> int:
    try:
        report = callback()
        if text_renderer is None:
            _print_json(report)
        else:
            print(text_renderer(report), end="")
        return 0 if success_status is None or report.get("status") == success_status else 1
    except TriggerPreflightError as error:
        print(str(error), file=sys.stderr)
        if error.report is not None:
            print(render_workflow_preflight_text(error.report), end="", file=sys.stderr)
        return 1
    except TriggerOutcomeUnconfirmed as error:
        print(str(error), file=sys.stderr)
        _print_trigger_outcome_hint()
        return 1
    except ApprovalOutcomeUnconfirmed as error:
        print(str(error), file=sys.stderr)
        _print_approval_outcome_hint()
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("service action failed", file=sys.stderr)
        return 1


def _print_trigger_outcome_hint() -> None:
    print("Trigger outcome not confirmed. To check without starting a run, use the original request "
          "with --receipt-only in place of any readiness flag.", file=sys.stderr)
    print("If the receipt is unavailable, use --find-run instead of --receipt-only.", file=sys.stderr)
    print("Do not retry with a new key while the outcome is unresolved.", file=sys.stderr)


def _service_trigger_action(callback, *, lookup: bool, output_format: str = "json") -> int:
    try:
        if output_format == "text":
            from .triggers import render_trigger_run_review_text
            return _service_action(callback, text_renderer=render_trigger_run_review_text)
        return _service_action(callback)
    except TriggerPreparationInterrupted as error:
        print(str(error), file=sys.stderr)
    except KeyboardInterrupt:
        if lookup:
            print("trigger lookup interrupted", file=sys.stderr)
        else:
            # The signal may arrive after a successful POST but before output.
            print("trigger command interrupted", file=sys.stderr)
            _print_trigger_outcome_hint()
    return 130


def _print_approval_outcome_hint(*, bundle=False) -> None:
    observed = "reviewed summary file" if bundle else "waiting sequence"
    print("To check without deciding again, add --outcome-only to the original guarded command. "
          f"Keep the same {observed} and approval or rejection choice.", file=sys.stderr)


def _approval_decision_action(callback, *, guarded: bool, remote: bool = False, bundle: bool = False) -> int:
    try:
        return (_service_action if remote else _control_action)(callback)
    except KeyboardInterrupt as error:
        if not guarded:
            raise
        location = "remote" if remote else "local"
        message = f"{location} approval interrupted; outcome not confirmed"
        if bundle:
            from .bundle_runs import BundleDecisionInterrupted

            if isinstance(error, BundleDecisionInterrupted):
                message = {
                    "waiting": "Local approval interrupted before a decision was saved. The original gate is still waiting.",
                    "interrupted": "The gate decision was recorded; the local run was interrupted. External effects are not confirmed.",
                    "unconfirmed": "Could not confirm the saved checkpoint; the run may still show running.",
                }.get(error.checkpoint, message)
        print(message, file=sys.stderr)
        _print_approval_outcome_hint(bundle=bundle)
        return 130


def _approval_review_action(callback, output_format: str, *, source_hints=None) -> int:
    from .approval_review import render_approval_review_text

    try:
        report = callback()
        if output_format == "json":
            _print_json(report)
        else:
            print(render_approval_review_text(report, source_hints=source_hints))
        return 0
    except FileNotFoundError:
        print("run not found", file=sys.stderr)
    except ValueError as error:
        print(str(error), file=sys.stderr)
    except OSError:
        print("approval review unavailable", file=sys.stderr)
    return 1


def _service_preflight_action(callback, *, output_format="json", candidate=False, mapping_hints=None) -> int:
    try:
        result = callback()
        workflow, local_input = {}, None
        if candidate:
            result, workflow, local_input = result  # Retain submitted operands; do not reopen either file.
        report = result["preflight"] if candidate else result
        if output_format == "text":
            print(render_workflow_preflight_text(
                report, input_schema=workflow.get("input_schema"), local_nodes=workflow.get("nodes", ()),
                local_input=local_input, mapping_hints=mapping_hints,
            ), end="")
            if candidate:
                print("Candidate SHA-256: " + result["candidate_checksum"])
        else:
            _print_json(result)
        return 0 if report.get("ready") is True else 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("service action failed", file=sys.stderr)
        return 1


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


def _local_backup_readiness(state_dir: Path, *, output_format: str = "json") -> int:
    from .backup import build_state_backup_readiness_report, render_state_backup_readiness_text

    try:
        report = build_state_backup_readiness_report(state_dir)
    except (ValueError, OSError, sqlite3.Error):
        print("backup readiness unavailable", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("backup readiness interrupted", file=sys.stderr)
        return 130
    if output_format == "text":
        print(render_state_backup_readiness_text(report), end="")
    else:
        _print_json(report)
    return 0 if report["backup_allowed"] else 1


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


def _service_bootstrap_action(callback, *, interrupt_message: Optional[str] = None) -> int:
    try:
        _print_json(callback())
        return 0
    except KeyboardInterrupt as error:
        if interrupt_message is None:
            raise
        print(interrupt_message, file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 130
    except ValueError as error:
        print(str(error), file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1
    except OSError as error:
        print("service bootstrap operation failed", file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1


def _quickstart_action(callback, *, readiness: bool = False, output_format: str = "json",
                       with_preview_text: bool = False) -> int:
    try:
        result = callback()
        preview_text = None
        if with_preview_text:
            result, preview_text = result
        if output_format == "text":
            text = preview_text if with_preview_text else (
                render_workflow_preflight_text(result) if readiness else render_quickstart_text(result)
            )
            print(text, end="")
        else:
            _print_json(result)
        return 0 if not readiness or result.get('preflight', result)['ready'] else 1
    except KeyboardInterrupt as error:
        print("quickstart interrupted", file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 130
    except ValueError as error:
        print(_format_skill_error(error), file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1
    except OSError as error:
        print("quickstart operation failed", file=sys.stderr)
        _warn_unconfirmed_workspace_cleanup(error)
        return 1


def _warn_unconfirmed_workspace_cleanup(error: BaseException) -> None:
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
    return _require_trigger_input_object(_load_json(path))


def _require_trigger_input_object(value):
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


def _same_source_http_timeout(workflow, updated, index):
    previous = workflow["nodes"][index].get("connector", {}).get("request", {})
    if not isinstance(previous, dict) or "timeout_ms" not in previous:
        return False
    before = previous["timeout_ms"]
    after = updated["nodes"][index]["connector"]["request"]["timeout_ms"]
    return type(before) is type(after) and before == after


def _write_back_workflow(workflow, graph, *, export_draft=False):
    updated = apply_litegraph_edits_to_workflow(workflow, graph, preserve_http_draft=export_draft)
    errors = []
    for error in validate_workflow_structured(updated):
        path = error["path"]
        if (export_draft and error["code"] == "workflow_field_invalid" and len(path) == 5
                and path[0] == "nodes" and path[2:4] == ["connector", "request"]
                and path[4] in ("method", "url", "headers", "timeout_ms")
                and updated["nodes"][path[1]]["connector"].get("id") == "http"
                and (path[4] != "timeout_ms" or _same_source_http_timeout(workflow, updated, path[1]))):
            # The projector accepts an ill-typed value only when it is identical
            # to the source. All other DSL diagnostics still apply to a draft.
            continue
        errors.append(str(error["message"]))
    if errors:
        raise ValueError("; ".join(errors))
    return updated


if __name__ == "__main__":
    raise SystemExit(main())
