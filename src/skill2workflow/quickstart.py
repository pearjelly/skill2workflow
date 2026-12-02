"""Installed first-run controlled workflow quickstart."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import parse_qsl, urlsplit

from ._operator_text import operator_text
from ._quickstart_preview import PREVIEW_VERSION, preview_checksum, validate_preview_checksum
from ._skill_source import source_field_hint
from .approval_review import local_approval_decision_argv, local_run_inspection_argv
from .compiler import compile_ir_to_workflow, validate_workflow
from .connectors import (
    ConnectorExecutionError, MAX_HTTP_PAYLOAD_BYTES, MAX_HTTP_URL_BYTES, _BodyMappingOverlay, _MISSING,
    _body_overlay_json_chunks, _bounded_query_url, _json_pointer_get, _json_pointer_tokens,
    _query_string_value, _replace_query_parameter,
)
from .control_plane import LocalControlPlane, _current_waiting_sequence, normalize_expected_waiting_sequence
from .example_skills import read_example_skill
from .parser import parse_skill_text, read_skill_text
from .service_bootstrap import (
    _provision_service_workspace, validate_service_workspace_location,
)
from .schedules import RecurringScheduleStore
from .input_schema import validate_trigger_input
from .explain import MAX_WORKFLOW_EXPLANATION_BYTES, render_workflow_execution_notes
from .preflight import (
    HTTP_REQUEST_PREFLIGHT_ISSUES, _http_request_status, build_workflow_preflight, render_workflow_preflight_text,
)
from .triggers import MAX_TRIGGER_INPUT_BYTES, normalize_trigger_input


QUICKSTART_RESULT_SCHEMA_VERSION = "skill2workflow-quickstart-result-0.1.0"
QUICKSTART_SKILL = """---
name: controlled-quickstart
description: Demonstrate a controlled workflow with an explicit human decision.
---

# Controlled Quickstart

Use this skill to verify that a workflow cannot finish before operator approval.

<HARD-GATE>
Do NOT complete the controlled action until the operator approves it.
</HARD-GATE>

## Checklist

1. Inspect the request
2. Prepare the controlled action
3. Ask the operator for approval
4. Record the completion audit

## Verification

- Confirm the run paused at the human gate.
- Confirm the resumed run recorded a completed audit trail.
"""


def initialize_quickstart_workspace(
    root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    token_factory: Optional[Callable[[], str]] = None,
    skill_path: Optional[Path] = None,
    example_name: Optional[str] = None,
    trigger_input: Optional[Dict[str, object]] = None,
    dry_run: bool = False,
    text_handoff_encoding: Optional[str] = None,
    show_preview_checksum: bool = False,
    expected_preview_checksum: Optional[str] = None,
) -> Dict[str, object]:
    """Create a controlled workspace, or preview readiness without creating it."""

    if show_preview_checksum and not dry_run:
        raise ValueError("--show-preview-checksum requires --dry-run")
    if expected_preview_checksum is not None:
        if dry_run:
            raise ValueError("--expected-preview-checksum is for initialization, not --dry-run")
        validate_preview_checksum(expected_preview_checksum)
    skill_text, workflow, normalized_input, readiness, workspace_path = _prepare_quickstart(
        root, host=host, port=port, skill_path=skill_path, example_name=example_name,
        trigger_input=trigger_input, dry_run=dry_run,
    )
    if dry_run:
        if show_preview_checksum:
            checksum = (preview_checksum(skill_text, workflow, normalized_input, trigger_input is not None,
                                         workspace_path, host, port) if readiness['ready'] else None)
            return {"schema_version": PREVIEW_VERSION, "preview_checksum": checksum, "preflight": readiness}
        return readiness
    if not readiness['ready']:
        raise ValueError("quickstart input does not satisfy required connector mappings")
    if expected_preview_checksum is not None:
        if preview_checksum(skill_text, workflow, normalized_input, trigger_input is not None,
                            workspace_path, host, port) != expected_preview_checksum:
            raise ValueError("quickstart does not match the reviewed preview; preview the current source, input "
                             "and workspace settings again")
        root = workspace_path  # Provision the same canonical destination used in the comparison.
    if text_handoff_encoding is not None:
        _require_text_handoff_argument(str(workspace_path), encoding=text_handoff_encoding)
        # Use the checked canonical path, not the caller's possible alias.
        root = workspace_path

    with _provision_service_workspace(
        root,
        host=host,
        port=port,
        token_factory=token_factory,
    ) as (bootstrap, verify_workspace):
        workspace = Path(str(bootstrap["root"]))
        example_dir = workspace / "example"
        example_dir.mkdir(mode=0o700)
        os.chmod(example_dir, 0o700)
        workspace_skill_path = example_dir / "SKILL.md"
        workflow_path = example_dir / "workflow.json"
        _write_private_file(workspace_skill_path, skill_text)
        _write_private_file(
            workflow_path,
            json.dumps(workflow, ensure_ascii=False, indent=2) + "\n",
        )
        metadata = workflow.get("workflow", {})
        if not isinstance(metadata, dict):
            raise ValueError("quickstart workflow metadata must be an object")
        workflow_id = str(metadata.get("id", ""))
        workflow_version = str(metadata.get("version", ""))
        if not workflow_id or not workflow_version:
            raise ValueError("quickstart workflow identity is invalid")

        verify_workspace()
        # Complete the new SQLite backup boundary without a lease or worker.
        workspace_state = Path(str(bootstrap["state_dir"]))
        RecurringScheduleStore(workspace_state)
        verify_workspace()
        os.chmod(workspace_state / "scheduler.sqlite3", 0o600)
        verify_workspace()
        control = LocalControlPlane(
            workspace_state, storage="sqlite"
        )
        control.publish_workflow(workflow)
        verify_workspace()
        if trigger_input is None:
            run = control.run_published_workflow(workflow_id, workflow_version)
        else:
            triggered = control.trigger_workflow({
                'workflow_id': workflow_id, 'version': workflow_version,
                'source': 'quickstart', 'idempotency_key': 'quickstart-initial',
                'input': normalized_input,
            })
            run = control.get_run(str(triggered['run_id']))
        if str(run.get("status", "")) != "waiting":
            raise ValueError("quickstart run did not stop at its human gate")
        waiting_sequence = normalize_expected_waiting_sequence(_current_waiting_sequence(run))

    run_id = str(run["run_id"])
    state_dir = str(bootstrap["state_dir"])
    config_file = str(bootstrap["config_file"])
    return {
        "schema_version": QUICKSTART_RESULT_SCHEMA_VERSION,
        "status": "ready_for_review",
        "root": str(workspace),
        "config_file": config_file,
        "state_dir": state_dir,
        "token_file": str(bootstrap["token_file"]),
        "credential_directory": str(bootstrap["credential_directory"]),
        "skill_file": str(workspace_skill_path),
        "workflow_file": str(workflow_path),
        "workflow_id": workflow_id,
        "workflow_version": workflow_version,
        "run_id": run_id,
        "run_status": str(run["status"]),
        "operator_commands": {
            "inspect_run": local_run_inspection_argv(run_id, state_dir),
            "approve_run": local_approval_decision_argv(run_id, state_dir, waiting_sequence),
            "service_doctor": [
                "skill2workflow",
                "service-doctor",
                "--config",
                config_file,
            ],
            "start_service": [
                "skill2workflow",
                "service",
                "--config",
                config_file,
            ],
        },
    }


def preview_quickstart_workspace(
    root: Path, *, host: str = "127.0.0.1", port: int = 8080,
    skill_path: Optional[Path] = None, example_name: Optional[str] = None,
    trigger_input: Optional[Dict[str, object]] = None,
) -> tuple[Dict[str, object], object]:
    """Pair a no-write preview with its exact local schema for terminal guidance."""
    _, workflow, _, readiness, _ = _prepare_quickstart(
        root, host=host, port=port, skill_path=skill_path, example_name=example_name,
        trigger_input=trigger_input, dry_run=True,
    )
    return readiness, workflow.get("input_schema")


def preview_quickstart_text(
    root: Path, *, host: str = "127.0.0.1", port: int = 8080,
    skill_path: Optional[Path] = None, example_name: Optional[str] = None,
    trigger_input: Optional[Dict[str, object]] = None,
    execution_notes: bool = False,
    show_preview_checksum: bool = False,
) -> tuple[Dict[str, object], str]:
    """Render readiness and optional static notes from one accepted compilation."""
    skill_text, workflow, normalized_input, readiness, workspace = _prepare_quickstart(
        root, host=host, port=port, skill_path=skill_path, example_name=example_name,
        trigger_input=trigger_input, dry_run=True,
    )
    text = render_workflow_preflight_text(
        readiness, input_schema=workflow.get("input_schema"), local_nodes=workflow["nodes"], local_input=normalized_input,
    )
    if show_preview_checksum and readiness["ready"]:
        checksum = preview_checksum(skill_text, workflow, normalized_input, trigger_input is not None, workspace, host, port)
        text += ("\nTo initialize, keep the same source, input and workspace settings; replace the preview-only options with:"
                 "\n  --expected-preview-checksum " + checksum + "\n")
    if execution_notes:
        text += "\n" + render_workflow_execution_notes(workflow, include_plan=False)
        if len(text.encode("utf-8")) > MAX_WORKFLOW_EXPLANATION_BYTES:
            raise ValueError(
                f"quickstart preview with execution notes exceeds {MAX_WORKFLOW_EXPLANATION_BYTES} bytes"
            )
    return readiness, text


def _prepare_quickstart(root, *, host, port, skill_path, example_name, trigger_input, dry_run):
    """Share source admission and readiness without provisioning or rereading the Skill."""
    skill_text = QUICKSTART_SKILL
    if skill_path is not None and example_name is not None:
        raise ValueError("choose either a local Skill or a bundled example, not both")
    if example_name is not None:
        skill_text = read_example_skill(example_name)
    elif skill_path is not None:
        skill_text = read_skill_text(Path(skill_path))
    workflow = compile_ir_to_workflow(
        parse_skill_text(skill_text, source_path="SKILL.md")
    )
    if validate_workflow(workflow) or not _has_human_gate(workflow):
        raise ValueError(
            "quickstart SKILL must compile to a valid workflow with a human gate"
        )
    _require_pre_effect_gate(workflow)
    _require_configured_http_actions(workflow)
    try:
        normalized_input = normalize_trigger_input({} if trigger_input is None else trigger_input)
        json.dumps(normalized_input, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise ValueError(
            f"quickstart input must be a finite JSON object of at most {MAX_TRIGGER_INPUT_BYTES} UTF-8 bytes"
        ) from error
    if not dry_run:
        # Preserve existing value-free contract diagnostics for real admission.
        validate_trigger_input(workflow.get('input_schema'), normalized_input)
    readiness = build_workflow_preflight(
        workflow, normalized_input, input_present=trigger_input is not None
    )
    if readiness['ready']:
        _require_static_http_request_readiness(workflow)
        _require_http_mapping_values(workflow, normalized_input)
    workspace_path = validate_service_workspace_location(root, host=host, port=port)
    return skill_text, workflow, normalized_input, readiness, workspace_path


def render_quickstart_text(result: Dict[str, object]) -> str:
    """Present the existing decision guard as an interactive POSIX-shell handoff."""
    commands = result["operator_commands"]
    refresh = ["skill2workflow", "approval-review", result["run_id"], "--state-dir", result["state_dir"], "--show-effects"]
    for argv in (*commands.values(), refresh):
        for argument in argv:
            _require_text_handoff_argument(argument)
    return "\n".join([
        "Workspace ready. The workflow is waiting for human review.",
        "Commands below are for a POSIX shell; copy them one at a time.",
        "",
        "1. Inspect the waiting run (read-only and redacted):",
        "  " + shlex.join(commands["inspect_run"]),
        "Compare both branches and their attempt limits (read-only, from the saved workflow):",
        "  " + shlex.join(refresh),
        "",
        "2. Review the business request separately. With the service stopped, choose one decision:",
        "Approve:",
        "  " + shlex.join(commands["approve_run"]),
        "Reject:",
        "  " + shlex.join([*commands["approve_run"], "--reject"]),
        "If the gate changes, rerun the branch review above and use its fresh decision commands.",
        "",
        "3. Check the service configuration, then start the service if needed:",
        "  " + shlex.join([*commands["service_doctor"], "--format", "text"]),
        "  " + shlex.join(commands["start_service"]),
        "",
    ])


def _require_text_handoff_argument(argument: str, *, encoding: Optional[str] = None) -> None:
    if operator_text(argument) != argument:
        raise ValueError("quickstart path cannot be shown as a shell command; use --format json")
    if encoding is not None:
        try:
            argument.encode(encoding)
        except (UnicodeEncodeError, LookupError):
            raise ValueError("quickstart path cannot be printed; use UTF-8 output or a different path") from None


def _write_private_file(path: Path, value: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    os.chmod(path, 0o600)


def _has_human_gate(workflow: Dict[str, object]) -> bool:
    nodes = workflow.get("nodes")
    return isinstance(nodes, list) and any(
        isinstance(node, dict) and node.get("type") == "human_gate"
        for node in nodes
    )


def _require_pre_effect_gate(workflow: Dict[str, object]) -> None:
    """Bound the compiled success prefix before creating a service workspace."""
    nodes = workflow['nodes']
    indices = {node['id']: index for index, node in enumerate(nodes)}
    current = workflow.get('entry')
    visited = set()
    while current in indices and current not in visited:
        visited.add(current)
        index = indices[current]
        node = nodes[index]
        if node.get('type') == 'human_gate':
            return
        connector = node.get('connector')
        if connector and connector.get('id') != 'manual':
            raise ValueError('quickstart SKILL cannot execute a non-manual connector before the first human gate; '
                             'place an explicit approval step before this action. ' + source_field_hint(node, index))
        current = node.get('on_success')
    raise ValueError('quickstart SKILL must reach a human gate on its initial success path')


def _require_configured_http_actions(workflow: Dict[str, object]) -> None:
    """Refuse compiler-inferred HTTP placeholders before creating a workspace."""
    for index, node in enumerate(workflow['nodes']):
        connector = node.get('connector')
        if (node.get('type') == 'tool_call' and isinstance(connector, dict)
                and connector.get('id') == 'http'
                and not isinstance(connector.get('request'), dict)):
            raise ValueError(
                'quickstart SKILL contains an unconfigured HTTP action; use an explicit HTTP declaration. '
                'Inferred shell commands are not executed. ' + source_field_hint(node, index, 'connector', 'request')
            )


def _request_refusal(reason, node, index, *fields, mapping_index=None):
    """Keep the human ordinals, and separately locate the declaration (never a trigger value)."""
    ordinal = f'workflow node {index + 1}'
    if mapping_index is not None:
        ordinal += f', mapping {mapping_index + 1}'
        fields = ('connector', 'request', 'input_mapping', str(mapping_index))
    return ValueError(f'{reason} ({ordinal}). ' + source_field_hint(node, index, *fields))


def _require_static_http_request_readiness(workflow: Dict[str, object]) -> None:
    """Refuse deterministic request failures without changing the preview report."""
    for index, node in enumerate(workflow['nodes']):
        connector = node.get('connector')
        if (node.get('type') != 'tool_call' or not isinstance(connector, dict)
                or connector.get('id') not in ('http', 'http_assert')):
            continue
        status = _http_request_status(connector, None)
        if status == 'configured':
            continue
        reason = {
            'missing_request': 'request configuration is missing; declare an explicit HTTP request',
            'missing_url': 'request URL is missing; declare an HTTP(S) URL',
            'invalid_url': 'request URL cannot be sent; check the host, port and request target',
            'invalid_metadata': 'request metadata cannot be sent; check the method and header values',
            'body_too_large': f'request body exceeds {MAX_HTTP_PAYLOAD_BYTES} bytes; reduce the declared body',
            'workflow_origin_blocked': 'request URL is not allowed by allowed_origins; align the URL and workflow allowlist',
        }.get(status, 'request configuration must be corrected')
        fields = HTTP_REQUEST_PREFLIGHT_ISSUES.get(status, (None, ('connector', 'request')))[1]
        raise _request_refusal(f'quickstart HTTP {reason}', node, index, *fields)


def _require_http_mapping_values(workflow: Dict[str, object], value: Dict[str, object]) -> None:
    """Check deterministic input mapping failures without I/O or value copies."""
    for index, node in enumerate(workflow['nodes']):
        connector = node.get('connector')
        if not isinstance(connector, dict) or connector.get('id') not in ('http', 'http_assert'):
            continue
        request = connector.get('request')
        mappings = request.get('input_mapping', []) if isinstance(request, dict) else []
        body = request.get('body') if isinstance(request, dict) else None
        overlay = _BodyMappingOverlay(body if isinstance(body, dict) else {})
        has_body_mapping = False
        has_query_mapping = any(mapping['to'].startswith('/query/') for mapping in (mappings or []))
        query_url = urlsplit(request['url']) if has_query_mapping else None
        query_parts = parse_qsl(query_url.query, keep_blank_values=True) if query_url is not None else []
        for mapping_index, mapping in enumerate(mappings or []):
            if mapping['to'].startswith('/body/'):
                has_body_mapping = True
            mapped = _json_pointer_get({'input': value}, mapping['from'])
            if mapped is _MISSING:
                continue  # The existing readiness report handles missing sources.
            if mapping['to'].startswith('/query/'):
                try:
                    converted = _query_string_value(mapped)
                    query_parts = _replace_query_parameter(query_parts, _json_pointer_tokens(mapping['to'])[1], converted)
                except ConnectorExecutionError:
                    raise _request_refusal('quickstart query input mapping must be a string, number, or boolean',
                                           node, index, mapping_index=mapping_index) from None
            elif not overlay.set(_json_pointer_tokens(mapping['to'])[1:], mapped):
                raise _request_refusal('quickstart body mapping target parent must be an object',
                                       node, index, mapping_index=mapping_index)
        if query_url is not None:
            try:
                _bounded_query_url(query_url, query_parts)
            except ConnectorExecutionError as error:
                if str(error) == f'http connector request URL exceeds {MAX_HTTP_URL_BYTES} bytes':
                    raise _request_refusal(f'quickstart HTTP request URL exceeds {MAX_HTTP_URL_BYTES} bytes',
                                           node, index, 'connector', 'request') from None
                raise _request_refusal('quickstart HTTP query mapping is invalid',
                                       node, index, 'connector', 'request', 'input_mapping') from None
        if has_body_mapping:
            byte_count = 0
            for chunk in _body_overlay_json_chunks(overlay):
                byte_count += len(chunk.encode('utf-8'))
                if byte_count > MAX_HTTP_PAYLOAD_BYTES:
                    raise _request_refusal(f'quickstart HTTP request body exceeds {MAX_HTTP_PAYLOAD_BYTES} bytes',
                                           node, index, 'connector', 'request')
