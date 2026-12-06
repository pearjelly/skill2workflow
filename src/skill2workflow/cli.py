"""Command line interface for skill2workflow."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import sys
from functools import partial
from pathlib import Path
from threading import local
from typing import TYPE_CHECKING, Optional

from . import __version__
from ._cli_runtime import legacy_binding
from .example_skills import EXAMPLE_INPUTS, EXAMPLE_SKILL_NAMES
from .frontmatter import (FrontmatterError, SkillHttpSchemeError, SkillHttpTargetError, SkillNumberPrecisionError,
                          format_frontmatter_error, format_http_scheme_error, format_http_target_error, format_number_precision_error)


if TYPE_CHECKING:
    from . import _cli_runtime as runtime
else:
    from ._cli_runtime import bound_modules
    runtime = bound_modules(globals())


MAX_CLI_JSON_DOCUMENT_BYTES = 8 * 1024 * 1024
BUNDLE_RUN_ADMISSION_SCHEMA_VERSION = "skill2workflow-workflow-bundle-run-0.1.0"


_parser_cache = local()


def __getattr__(name):
    return legacy_binding(name, globals())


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


class _ConsoleRoot(argparse.ArgumentParser):
    def format_usage(self):
        # Unknown options and cross-option errors still name every command.
        return _command_parser().format_usage()


_HANDLER_ALIASES = {
    "bundle-explain": "explain",
    "bundle-preflight": "preflight",
    "authoring-publish": "publish",
    "bundle-publish": "publish",
}
_INLINE_COMMANDS = {"example-input", "example-skill", "rehearse", "backup-readiness"}


def _command_handler(command):
    if command.name in _INLINE_COMMANDS:
        return None
    if command.operation:
        return partial(_invoke_operation, command.operation)
    name = _HANDLER_ALIASES.get(command.name, command.name)
    if "release_action" in command.defaults:
        name = "service-workflow-" + command.defaults["release_action"]
    return globals()["cmd_" + name.replace("-", "_")]


def _build_command_parser(command_hint=None) -> argparse.ArgumentParser:
    root_type = argparse.ArgumentParser if command_hint is None else _ConsoleRoot
    from .command_groups import GROUP_HELP
    parser = root_type(prog="skill2workflow", epilog=GROUP_HELP)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Print the installed package version and exit",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, parser_class=argparse.ArgumentParser)
    from .command_spec import COMMANDS
    if command_hint is not None and command_hint not in COMMANDS:
        return _command_parser()
    commands = (COMMANDS[command_hint],) if command_hint is not None else COMMANDS.values()
    for command in commands:
        command.install(subparsers, _command_handler(command))
    return parser


def _main(argv=None) -> int:
    from .command_groups import grouped_arguments
    console = argv is None
    if console:
        argv = sys.argv[1:]
    argv = grouped_arguments(argv)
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
    return args.func(args)


def cmd_parse(args: argparse.Namespace) -> int:
    _print_json(runtime.parser.parse_skill_file(args.skill))
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    if args.assist_llm:
        from .adapters.assist import make_draft
        from .adapters.native import Profile, load_profiles
        from .credentials import load_credential_file
        from .parser import read_skill_text
        if not args.connector_config or not args.credential_file:
            raise ValueError("--assist-llm requires --connector-config and --credential-file")
        profiles = load_profiles(args.connector_config)
        if args.assist_llm not in profiles:
            raise ValueError("unknown model profile")
        draft = make_draft(read_skill_text(args.skill), Profile.model_validate(profiles[args.assist_llm]),
                           load_credential_file(args.credential_file))
        if not _write_authoring_json(args, draft, ("Skill source", args.skill),
                                     ("credential file", args.credential_file), ("adapter profiles", args.connector_config)):
            _print_json(draft)
        return 0
    ir = runtime.parser.parse_skill_file(args.skill, require_ordered_steps=args.require_ordered_steps)
    workflow = runtime.compiler.compile_ir_to_workflow(ir, legacy_inference=args.legacy_inference)
    review = runtime.compiler.summarize_skill_compile(ir, workflow)
    written = _write_authoring_json(args, workflow, ("Skill source", args.skill))
    if args.review:
        _print_json(review if written else {"workflow": workflow, "review": review})
    elif not written:
        _print_json(workflow)
    return 0


def cmd_accept_draft(args):
    from .adapters.assist import accept_draft
    workflow = accept_draft(_load_json(args.draft), args.expected_candidate_checksum)
    if not _write_authoring_json(args, workflow, ("assisted draft", args.draft)):
        _print_json(workflow)
    return 0


def cmd_authoring_export(args: argparse.Namespace) -> int:
    _print_json(runtime.authoring_artifacts.create_authoring_artifacts(args.skill, args.output_dir))
    return 0


def cmd_authoring_verify(args: argparse.Namespace) -> int:
    report = runtime.authoring_artifacts.verify_authoring_artifacts(args.output_dir)
    _print_json(report)
    return 0 if report["valid"] else 1


def cmd_authoring_repair(args: argparse.Namespace) -> int:
    operation = (
        runtime.authoring_artifacts.preflight_authoring_repair
        if args.dry_run
        else runtime.authoring_artifacts.repair_authoring_artifacts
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
        runtime.bundles.create_workflow_bundle(
            runtime.authoring_artifacts.load_verified_authoring_workflow(args.output_dir),
            args.output,
            overwrite=args.force,
        )
    )
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    structured_errors = runtime.compiler.validate_workflow_structured(workflow, legacy_diagnostics=args.legacy_diagnostics)
    if args.format == "json":
        _print_json(
            {
                "valid": not structured_errors,
                "schema_version": workflow.get("schema_version") if isinstance(workflow, dict) else None,
                "errors": structured_errors,
                "notices": runtime.compiler.validate_workflow_notices(workflow),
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
    report = runtime.workflow_diff.build_draft_diff(before, after)
    counts = (len(old_lines), len(new_lines)) if old_lines is not None and new_lines is not None else None
    print(runtime.workflow_diff.render_draft_diff(report, args.format, operands=(before, after), skill_step_counts=counts), end="")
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
            print(runtime.explain.render_workflow_execution_notes(workflow, fresh_step_annotations=source_lines), end="")
            return 0
        if getattr(args, "draft_review", False):
            from .explain import build_draft_explanation
            explanation = build_draft_explanation(workflow)
        else:
            explanation = runtime.explain.build_workflow_explanation(workflow)
    except ExplanationGraphLimitExceeded as exc:
        if args.command == "explain":
            raise ValueError(f"{exc}; for a bounded node review, add --node-page 1") from None
        raise
    if args.format == "text":
        print(runtime.explain.render_workflow_explanation_text(explanation), end="")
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
        input_value = runtime.triggers.normalize_trigger_input(input_value, label="bundle input")
    hints = {} if args.format == "text" and (args.http_request_checks or args.http_mapping_checks) else None
    report = runtime.preflight.build_workflow_preflight(
        workflow,
        input_value=input_value,
        input_present=input_present,
        http_mapping_checks=args.http_mapping_checks,
        http_request_checks=args.http_request_checks,
        mapping_hints=hints,
    )
    if args.format == "text":
        print(runtime.preflight.render_workflow_preflight_text(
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
    result = runtime.bundles.create_workflow_bundle(
        _load_json(args.workflow),
        args.output,
        overwrite=args.force,
    )
    _print_json(result)
    return 0


def cmd_bundle_verify(args: argparse.Namespace) -> int:
    report = runtime.bundles.verify_workflow_bundle(args.bundle)
    _print_json(report)
    return 0 if report["valid"] else 1


def cmd_bundle_export_dsl(args: argparse.Namespace) -> int:
    _print_json(runtime.bundles.export_bundle_dsl(args.bundle, args.output, expected_bundle_sha256=args.expected_bundle_sha256))
    return 0


def cmd_bundle_diff(args: argparse.Namespace) -> int:
    compare = runtime.bundles.diff_workflow_bundles_text if args.format == "text" else runtime.bundles.diff_workflow_bundles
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
    workflow, bundle_report = runtime.bundles.load_verified_workflow_bundle_with_report(
        args.bundle, expected_bundle_sha256=args.expected_bundle_sha256,
    )
    input_value = _load_bundle_input(args.input)
    hints = {} if args.format == "text" and args.require_ready_http_request else None
    preflight = runtime.preflight.build_workflow_preflight(
        workflow,
        input_value=input_value,
        input_present=args.input is not None,
        http_request_checks=args.require_ready_http_request,
        mapping_hints=hints,
    )
    if not preflight["ready"]:
        if args.format == "text":
            print(runtime.preflight.render_workflow_preflight_text(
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
    result = runtime.executor.LocalExecutor(
        args.state_dir,
        storage=args.storage,
        credential_provider=_credential_provider(args),
        connector_runtime=_connector_runtime(args),
    ).run(workflow, context=context)
    _print_json(runtime.bundle_runs.bundle_run_summary(result) if args.summary else result)
    return 0


def cmd_visualize(args: argparse.Namespace) -> int:
    workflow = _load_json(args.workflow)
    errors = runtime.compiler.validate_workflow(workflow)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    run_state = _load_json(args.run_state) if args.run_state else None
    graph = runtime.visualizer.workflow_to_litegraph(workflow, run_state=run_state)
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
    errors = runtime.compiler.validate_workflow(workflow)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    _print_json(
        runtime.executor.LocalExecutor(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
            connector_runtime=_connector_runtime(args),
        ).run(workflow)
    )
    return 0


def cmd_resume_from_checkpoint(args: argparse.Namespace) -> int:
    from uuid import uuid4
    control = runtime.control_plane.LocalControlPlane(args.state_dir, storage="sqlite", execution_owner="checkpoint_" + uuid4().hex,
                                credential_provider=_credential_provider(args), connector_runtime=_connector_runtime(args))
    state = control.executor.resume_from_checkpoint(args.run_id)
    control.audit_continuation(state)
    _print_json({"run_id": state["run_id"], "status": state["status"]})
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
        return _approval_decision_action(lambda: runtime.bundle_runs.resume_reviewed_bundle(
            args.state_dir, args.storage, args.run_id, review, approved=not args.reject,
            credential_provider=lambda: _credential_provider(args), connector_runtime=lambda: _connector_runtime(args),
            require_ready_http_request=args.require_ready_http_request,
        ), guarded=True, bundle=True)
    state = runtime.executor.LocalExecutor(
        args.state_dir,
        storage=args.storage,
        credential_provider=_credential_provider(args),
        connector_runtime=_connector_runtime(args),
    ).resume(args.run_id, approved=not args.reject)
    _print_json(state)
    return 0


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
            _print_json(runtime.bundle_runs.bundle_run_summary(state))
        return 0
    _print_json(runtime.executor.LocalExecutor(args.state_dir, storage=args.storage).get_run(args.run_id))
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    if args.command == "authoring-publish":
        workflow = runtime.authoring_artifacts.load_verified_authoring_workflow(args.output_dir)
    elif args.command == "bundle-publish":
        workflow = runtime.bundles.load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256)
    else:
        workflow = _load_json(args.workflow)
    return _control_action(lambda: _publish_workflow(
        workflow, args.state_dir, args.storage, expected_candidate_checksum=args.expected_candidate_checksum,
    ))


def cmd_workflows(args: argparse.Namespace) -> int:
    control = runtime.control_plane.LocalControlPlane(args.state_dir, storage=args.storage)
    if args.limit is None:
        _print_json(control.list_workflows())
        return 0
    return _control_action(
        lambda: runtime.dashboard.build_workflow_inventory_from_control(
            control, max_items=args.limit
        )
    )


def cmd_run_published(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: runtime.control_plane.LocalControlPlane(
            args.state_dir,
            storage=args.storage,
            credential_provider=_credential_provider(args),
        ).run_published_workflow(
            args.workflow_id, args.version
        )
    )


def cmd_trigger(args: argparse.Namespace) -> int:
    return _control_action(lambda: _trigger_workflow(args))


def cmd_schedules(args: argparse.Namespace) -> int:
    runner = runtime.schedules.LocalScheduleRunner(args.state_dir, storage=args.storage)
    if args.limit is None:
        _print_json(runner.list_schedules())
        return 0
    return _control_action(lambda: runner.list_schedules_bounded(args.limit))


def cmd_schedule_dispatches(args: argparse.Namespace) -> int:
    runner = runtime.schedules.LocalScheduleRunner(args.state_dir, storage=args.storage)
    if args.dead_letters or args.acknowledge is not None:
        if runner.recurring_store is None:
            raise ValueError("dead-letter queue requires sqlite storage")
        if args.acknowledge is not None:
            if args.schedule_id or args.limit is not None:
                raise ValueError("acknowledgement accepts only a dispatch id")
            return _control_action(lambda: runner.recurring_store.acknowledge_dead_letter(args.acknowledge))
        return _control_action(lambda: runner.recurring_store.list_dead_letters(
            100 if args.limit is None else args.limit, args.schedule_id,
        ))
    if args.limit is None:
        return _control_action(
            lambda: runner.list_dispatches(schedule_id=args.schedule_id)
        )
    return _control_action(
        lambda: runner.list_dispatches_bounded(
            args.limit, schedule_id=args.schedule_id
        )
    )


def cmd_schedule_run_due(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: runtime.schedules.LocalScheduleRunner(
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
    result = runtime.service_doctor.diagnose_service(args.config)
    if args.format == "text":
        print(runtime.service_doctor.render_service_doctor_text(result), end="")
    else:
        _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_sqlite_lock_probe(args: argparse.Namespace) -> int:
    result = (runtime.sqlite_lock_probe.probe_wal_read(temp_dir=args.temp_dir) if args.wal_read
              else runtime.sqlite_lock_probe.probe(args.iterations or 1000, temp_dir=args.temp_dir))
    _print_json(result)
    return 0 if result["outcome"] == "no_failure_observed" else 1


def cmd_service_go_live_check(args: argparse.Namespace) -> int:
    try:
        result = runtime.go_live.assess_go_live(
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
        print(runtime.go_live.render_go_live_text(result), end="")
    else:
        _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_service_lark_tenant_credential_check(args: argparse.Namespace) -> int:
    result = runtime.tenant_credentials.check_lark_tenant_credential(args.config)
    _print_json(result)
    return 0 if result["status"] == "ready" else 1


def cmd_service_init(args: argparse.Namespace) -> int:
    return _service_bootstrap_action(
        lambda: runtime.service_bootstrap.initialize_service_workspace(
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
        lambda: runtime.service_bootstrap.rotate_service_token(runtime.service.load_service_config(args.config).auth_token_file)
    )


def cmd_systemd_unit(args: argparse.Namespace) -> int:
    return _systemd_unit_action(
        lambda: runtime.systemd_service.write_systemd_service_unit(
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
            return runtime.quickstart.preview_quickstart_text(args.root, execution_notes=args.execution_notes, **options)
        return runtime.quickstart.initialize_quickstart_workspace(args.root, dry_run=args.dry_run, **options, **handoff_options)

    return _quickstart_action(
        quickstart_result,
        readiness=args.dry_run,
        output_format=args.format,
        with_preview_text=with_preview_text,
    )


def cmd_backup(args: argparse.Namespace) -> int:
    return _state_action("backup",
        lambda: runtime.backup.create_state_backup(args.state_dir, args.output_dir, **({"online": True} if args.online else {}))
    )


def cmd_backup_verify(args: argparse.Namespace) -> int:
    return _state_action("backup", lambda: runtime.backup.verify_state_backup(args.backup_dir))


def cmd_backup_list(args: argparse.Namespace) -> int:
    return _state_action("backup",
        lambda: runtime.backup.list_state_backups(args.parent_dir, limit=args.limit)
    )


def cmd_backup_retention_plan(args: argparse.Namespace) -> int:
    return _state_action("backup",
        lambda: runtime.backup.build_backup_retention_plan(
            args.parent_dir,
            _load_json(args.policy),
            limit=args.limit,
        )
    )


def cmd_restore(args: argparse.Namespace) -> int:
    if args.require_clean_run_audit:
        try:
            return _state_action("backup", lambda: runtime.backup.restore_state_backup(
                args.backup_dir, args.state_dir, require_clean_run_audit=True,
            ))
        except KeyboardInterrupt:
            print("restore interrupted; inspect the destination before retrying", file=sys.stderr)
            return 130
    return _state_action("backup",
        lambda: runtime.backup.restore_state_backup(args.backup_dir, args.state_dir)
    )


def cmd_state_import_json(args):
    from .persistence.json_exchange import import_json
    return _state_action("upgrade", lambda: import_json(args.state_dir, args.output_dir))


def cmd_state_export_json(args):
    from .persistence.json_exchange import export_json
    return _state_action("upgrade", lambda: export_json(args.state_dir, args.output_dir))


def cmd_state_upgrade_plan(args: argparse.Namespace) -> int:
    return _state_action("upgrade", lambda: runtime.migration.inspect_state_upgrade(args.state_dir))


def cmd_state_upgrade(args: argparse.Namespace) -> int:
    return _state_action("upgrade",
        lambda: runtime.migration.upgrade_state(
            args.state_dir,
            args.output_dir,
            args.backup_dir,
        )
    )


def cmd_state_retention_plan(args: argparse.Namespace) -> int:
    return _state_action("retention",
        lambda: runtime.retention.inspect_state_retention(
            args.state_dir,
            _load_json(args.policy),
        )
    )


def cmd_state_retention_apply(args: argparse.Namespace) -> int:
    if args.config:
        if not args.online:
            print("--config requires --online", file=sys.stderr)
            return 1
        from .retention import apply_configured_online_retention
        return _state_action("retention", lambda: apply_configured_online_retention(args.config, _load_json(args.policy)))
    if args.online:
        from .retention import apply_online_retention
        return _state_action("retention", lambda: apply_online_retention(args.state_dir, _load_json(args.policy)))
    return _state_action("retention",
        lambda: runtime.retention.apply_state_retention(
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
            state = runtime.control_plane.LocalControlPlane(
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

        if args.form_file is not None or args.wait_ms is not None:
            def ballot():
                vote = _workflow_client(args).vote(args.run_id, args.expected_waiting_sequence)
                if vote.recorded_approved is None:
                    if args.form_file is None:
                        # An ordinary gate can also be submitted with --wait-ms.
                        outcome = fetch_service_approval_outcome(args.service_url, args.auth_token_file,
                            args.run_id, args.expected_waiting_sequence, approved=not args.reject)
                        if outcome["recorded_approved"] is not None:
                            return outcome
                    status = "unconfirmed"
                else:
                    status = "recorded" if vote.recorded_approved == (not args.reject) else "different_decision"
                return {**vote.model_dump(), "status": status}
            return _service_action(ballot, success_status="recorded")
        return _service_action(
            lambda: fetch_service_approval_outcome(
                args.service_url, args.auth_token_file, args.run_id,
                args.expected_waiting_sequence, approved=not args.reject,
            ),
            success_status="recorded",
        )
    if args.form_file is not None or args.wait_ms is not None:
        from .domain.api import Resume
        def submit():
            form = _service_input_file(args.form_file) if args.form_file is not None else None
            request = Resume(approved=not args.reject, expected_waiting_sequence=args.expected_waiting_sequence, form=form)
            result = _workflow_client(args).resume(args.run_id, request, wait_ms=30000 if args.wait_ms is None else args.wait_ms)
            return result.model_dump(exclude_unset=True)
        return _approval_decision_action(submit, guarded=args.expected_waiting_sequence is not None, remote=True)
    resume_options = {}
    if args.expected_waiting_sequence is not None:
        resume_options['expected_waiting_sequence'] = args.expected_waiting_sequence
    return _approval_decision_action(
        lambda: runtime.service_client.post_run_resume(
            args.service_url,
            args.auth_token_file,
            args.run_id,
            approved=not args.reject,
            **resume_options,
        ),
        guarded=args.expected_waiting_sequence is not None,
        remote=True,
    )


def _service_input_file(path):
    from .triggers import normalize_trigger_input
    try:
        return normalize_trigger_input(_load_json(path))
    except (OSError, UnicodeError, RecursionError, ValueError):
        raise ValueError("input file must contain a bounded JSON object") from None


def _workflow_client(args):
    from .client import WorkflowClient
    return WorkflowClient(args.service_url, args.auth_token_file)


def cmd_service_job(args):
    return _service_action(lambda: _workflow_client(args).job(args.job_id).model_dump(exclude_unset=True))


def cmd_service_signal(args):
    from .domain.api import Signal
    def submit():
        if not 1 <= len(args.signal) <= 128:
            raise ValueError("signal name must contain 1 through 128 characters")
        payload = _service_input_file(args.payload_file) if args.payload_file is not None else {}
        signal = Signal(signal=args.signal, payload=payload, expected_waiting_sequence=args.expected_waiting_sequence)
        result = _workflow_client(args).signal(args.run_id, signal, wait_ms=args.wait_ms or 0)
        return result.model_dump(exclude_unset=True)
    return _service_action(submit)


def cmd_service_resume_from_checkpoint(args):
    return _service_action(lambda: _workflow_client(args).resume_from_checkpoint(
        args.run_id, wait_ms=args.wait_ms or 0).model_dump(exclude_unset=True))


def cmd_service_run_events(args: argparse.Namespace) -> int:
    from .run_event_page import checked_options, render_event_page
    from .client.operations import fetch_run_event_page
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
        lambda: build_service_approval_review(args.service_url, args.auth_token_file, args.run_id,
                                              **({"form_file": args.form_file} if args.form_file is not None else {})),
        args.format,
    )


def cmd_service_recurring_dispatch_find_run(args: argparse.Namespace) -> int:
    renderer = None
    if args.format == "text":
        from .triggers import render_recurring_dispatch_run_review_text
        renderer = render_recurring_dispatch_run_review_text
    return _service_action(lambda: runtime.service_client.fetch_recurring_dispatch_run_review(
        args.service_url, args.auth_token_file, args.dispatch_id,
    ), text_renderer=renderer)


def cmd_service_probe(args: argparse.Namespace) -> int:
    return _service_probe_action(args.service_url)


def cmd_service_wait(args: argparse.Namespace) -> int:
    service_url = args.service_url
    if args.config is not None:
        try:
            config = runtime.service.load_service_config(args.config)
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


def cmd_service_workflow_preflight(args: argparse.Namespace) -> int:
    profile = {}
    if args.http_request_checks:
        profile["http_request_checks"] = True
    elif args.http_mapping_checks:
        profile["http_mapping_checks"] = True
    return _service_preflight_action(
        lambda: runtime.service_client.fetch_workflow_preflight(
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
        return runtime.service_client.post_workflow_release(args.service_url, args.auth_token_file, workflow, **options)

    return _service_action(publish_candidate)


def cmd_service_workflow_release_preflight(args: argparse.Namespace) -> int:
    if not args.http_request_checks:
        return _service_action(lambda: runtime.service_client.post_workflow_release_preflight(
            args.service_url, args.auth_token_file, _load_service_release_candidate(args),
        ))

    hints = {} if args.format == "text" else None

    def review_candidate():
        workflow = _load_service_release_candidate(args)
        input_value = _load_json(args.input) if args.input is not None else None
        result = runtime.service_client.post_workflow_release_preflight(
            args.service_url, args.auth_token_file, workflow, http_request_checks=True,
            input_value=input_value, input_present=args.input is not None, mapping_hints=hints,
        )
        return result, workflow, input_value if args.input is not None else {}

    return _service_preflight_action(review_candidate, output_format=args.format, candidate=True, mapping_hints=hints)


def cmd_service_workflow_release_target_review(args: argparse.Namespace) -> int:
    return _service_action(
        lambda: runtime.service_client.post_workflow_release_target_review(
            args.service_url,
            args.auth_token_file,
            _load_service_release_candidate(args),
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
        lambda: runtime.service_client.post_workflow_deprecation(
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
            raise runtime.service_client.TriggerPreparationInterrupted("trigger not sent: input preparation interrupted") from None
        return runtime.service_client.post_workflow_trigger(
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


def cmd_service_support_bundle(args: argparse.Namespace) -> int:
    try:
        bundle = runtime.service_client.fetch_support_bundle(args.service_url, args.auth_token_file)
        runtime.live_snapshot.write_private_snapshot(args.output, bundle)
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
        return _audit_scan_action(args, lambda **options: runtime.service_client.scan_run_audit(args.service_url, args.auth_token_file, **options))
    if args.page:
        page_options = {"cursor": args.cursor} if args.cursor is not None else {}
        if args.max_items is not None:
            page_options["max_items"] = args.max_items
        return _service_action(
            lambda: runtime.service_client.fetch_run_audit_page(args.service_url, args.auth_token_file, **page_options)
        )
    if args.summary:
        return _service_action(
            lambda: runtime.service_client.fetch_audit_consistency(args.service_url, args.auth_token_file, summary_only=True)
        )
    if args.run_id:
        return _service_action(
            lambda: runtime.service_client.fetch_audit_consistency(
                args.service_url,
                args.auth_token_file,
                args.run_id,
            )
        )
    return _service_action(
        lambda: runtime.service_client.fetch_audit_consistency(
            args.service_url,
            args.auth_token_file,
        )
    )


def cmd_control_run_page(args: argparse.Namespace) -> int:
    return _control_action(
        lambda: runtime.dashboard.build_local_run_page(
            args.state_dir, max_items=args.max_items, cursor=args.cursor,
            status=args.status, workflow_id=args.workflow_id,
        )
    )


def cmd_control_run(args: argparse.Namespace) -> int:
    if args.redacted:
        return _control_action(
            lambda: runtime.dashboard.build_local_run_review(args.state_dir, args.run_id, storage=args.storage)
        )
    return _control_action(
        lambda: runtime.control_plane.LocalControlPlane(args.state_dir, storage=args.storage).get_run(args.run_id)
    )


def cmd_approval_review(args: argparse.Namespace) -> int:
    from .approval_review import build_approval_review

    hints = {} if args.http_request_checks and args.format == "text" else None
    return _approval_review_action(
        lambda: build_approval_review(args.state_dir, args.run_id, show_effects=args.show_effects,
                                      http_request_checks=args.http_request_checks, source_hints=hints),
        args.format, source_hints=hints,
    )


def cmd_audit_consistency(args: argparse.Namespace) -> int:
    if args.scan:
        from .run_audit_scan import scan_offline_run_audit

        return _audit_scan_action(args, lambda **options: scan_offline_run_audit(args.state_dir, **options))
    return _control_action(
        lambda: runtime.control_plane.LocalControlPlane(
            args.state_dir, storage=args.storage
        ).inspect_run_audit(run_id=args.run_id)
    )


def cmd_audit_verify(args: argparse.Namespace) -> int:
    result = runtime.control_plane.LocalControlPlane(args.state_dir, storage=args.storage).verify_audit_integrity()
    _print_json(result)
    return 0 if result.get("status") == "valid" else 1


def cmd_audit_evidence(args: argparse.Namespace) -> int:
    result = runtime.audit_evidence.export_audit_evidence(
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
    _print_json(runtime.audit_evidence.verify_audit_evidence_file(args.path, check_page_consistency=args.check_page_consistency))
    return 0


def cmd_connectors(args: argparse.Namespace) -> int:
    connectors = _connector_runtime(args)
    if connectors is not None:
        _print_json(connectors.list_connectors())
    else:
        _print_json(runtime.control_plane.LocalControlPlane(args.state_dir).list_connectors())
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
            snapshot = runtime.live_snapshot.fetch_live_control_snapshot(
                args.service_url,
                args.auth_token_file,
            )
        else:
            if args.auth_token_file is not None:
                raise ValueError("--auth-token-file requires --service-url")
            snapshot = runtime.dashboard.build_control_snapshot(
                args.state_dir or Path(".skill2workflow"),
                storage=args.storage,
                max_items=args.max_items,
            )
        if args.output:
            runtime.live_snapshot.write_private_snapshot(args.output, snapshot)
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
    from .security.safe_io import read_stable_regular_file
    raw = read_stable_regular_file(path, label="JSON document", max_bytes=MAX_CLI_JSON_DOCUMENT_BYTES,
                                   oversized_message=f"JSON document exceeds {MAX_CLI_JSON_DOCUMENT_BYTES} bytes",
                                   owner_only=False, preserve_os_errors=True, follow_links=True)
    return _decode_cli_json(raw)


def _load_service_release_candidate(args):
    """Verify the selected local artifact before input, token or transport access."""
    if args.release_source == "bundle":
        return runtime.bundles.load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256)
    if args.release_source == "output_dir":
        return runtime.authoring_artifacts.load_verified_authoring_workflow(args.output_dir)
    return _load_json(args.workflow)


def _load_review_workflow(args, *, locate_steps=False):
    """Return authoritative DSL and optional line origins from the very same Skill read."""
    if args.command == "bundle-explain" and args.draft_review:
        from .bundles import load_bundle_for_draft_review
        return load_bundle_for_draft_review(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256), None
    if args.command in {"bundle-explain", "bundle-preflight"}:
        return runtime.bundles.load_verified_workflow_bundle(args.bundle, expected_bundle_sha256=args.expected_bundle_sha256), None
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
    errors = runtime.compiler.validate_workflow(workflow)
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
    return runtime.control_plane.LocalControlPlane(state_dir, storage=storage).publish_workflow(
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


def _invoke_operation(operation, args):
    def invoke():
        if operation.target == "service":
            method = getattr(runtime.service_client, operation.name)
            prefix = (args.service_url, args.auth_token_file)
        else:
            if operation.target == "control":
                factory = runtime.control_plane.LocalControlPlane
            elif operation.target == "schedules":
                factory = runtime.schedules.LocalScheduleRunner
            else:
                factory = runtime.executor.LocalExecutor
            method = getattr(factory(args.state_dir, storage=args.storage), operation.name)
            prefix = ()
        values = vars(args)
        arguments = [_load_json(values[key]) if key in operation.json_files else values[key]
                     for key in operation.positional]
        options = {key: values[key] for key in operation.keywords}
        options.update({key: values[key] for key in operation.optional if values[key] is not None})
        return method(*prefix, *arguments, **options, **operation.constants)

    action = _service_action if operation.target == "service" else _control_action
    return action(invoke)


def _service_action(callback, *, success_status=None, text_renderer=None) -> int:
    try:
        report = callback()
        if text_renderer is None:
            _print_json(report)
        else:
            print(text_renderer(report), end="")
        return 0 if success_status is None or report.get("status") == success_status else 1
    except runtime.service_client.TriggerPreflightError as error:
        print(str(error), file=sys.stderr)
        if error.report is not None:
            print(runtime.preflight.render_workflow_preflight_text(error.report), end="", file=sys.stderr)
        return 1
    except runtime.service_client.TriggerOutcomeUnconfirmed as error:
        print(str(error), file=sys.stderr)
        _print_trigger_outcome_hint()
        return 1
    except runtime.service_client.ApprovalOutcomeUnconfirmed as error:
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
    except runtime.service_client.TriggerPreparationInterrupted as error:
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
            print(runtime.preflight.render_workflow_preflight_text(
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
        result = runtime.service_client.fetch_service_probe(service_url)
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
        result = runtime.service_client.wait_for_service_ready(
            service_url,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        _print_json(result)
        return {"ready": 0, "not_ready": 1, "unavailable": 2}[result["status"]]
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1


def _state_action(kind, callback) -> int:
    try:
        _print_json(callback())
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print(f"state {kind} operation failed", file=sys.stderr)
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
                runtime.preflight.render_workflow_preflight_text(result) if readiness else runtime.quickstart.render_quickstart_text(result)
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
    return runtime.control_plane.LocalControlPlane(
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
    state = runtime.control_plane.LocalControlPlane(
        args.state_dir,
        storage=args.storage,
    ).cancel_published_run(args.run_id)
    return {
        "run_id": str(state["run_id"]),
        "status": str(state["status"]),
    }


def _serve_webhook_server(args) -> int:
    try:
        runtime.webhooks.serve_webhook_requests(
            host=args.host,
            port=args.port,
            control_plane=runtime.control_plane.LocalControlPlane(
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
        runtime.ui.serve_ui(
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
        runtime.service.serve_runtime_service(
            runtime.service.load_service_config(args.config),
            event_logger=runtime.telemetry.OperationalEventLogger(),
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
    return runtime.credentials.load_credential_file(path)


def _connector_runtime(args):
    """Load explicitly requested local connector code for this CLI process."""

    path = getattr(args, "connector_fixture", None)
    profile_path = getattr(args, "connector_config", None)
    if path is None and profile_path is None:
        return None
    from .adapters.native import load_profiles
    return runtime.connectors.ConnectorRuntime([runtime.external_connectors.load_external_connector(path)] if path else [],
                            profiles=load_profiles(profile_path) if profile_path else None)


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
    return runtime.triggers.normalize_trigger_input(_load_json(path), label="bundle input")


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
    updated = runtime.visualizer.apply_litegraph_edits_to_workflow(workflow, graph, preserve_http_draft=export_draft)
    errors = []
    for error in runtime.compiler.validate_workflow_structured(updated):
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
