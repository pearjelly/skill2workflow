"""Run the installed-wheel controlled quickstart evidence drill."""

from __future__ import annotations

import argparse
import json
import os
import selectors
import signal
import socket
import socketserver
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from scripts.skill2workflow_testing._smoke_workspace import prepare_smoke_workspace, smoke_workspace_session
from scripts import _wheel_build


# Wheel qualification builds an isolated virtual environment. On a busy CI
# worker, dependency installation and installed CLI checks can exceed a minute.
# Keep a finite bound so an actual stalled build still fails visibly.
PACKAGE_QUALIFICATION_TIMEOUT_SECONDS = 180
PACKAGE_REPORT_MAX_BYTES = 1024 * 1024
PACKAGE_PROCESS_REAP_TIMEOUT_SECONDS = 5
PACKAGE_STDERR_MAX_BYTES = 1024 * 1024
PACKAGE_DIAGNOSTIC_SCHEMA_VERSION = 'skill2workflow-quickstart-package-diagnostics-0.1.0'


class _PackageCleanupError(RuntimeError):
    def __init__(self):
        super().__init__('quickstart wheel qualification cleanup could not be confirmed')


class _PackageTimeoutError(RuntimeError):
    def __init__(self):
        super().__init__('quickstart wheel qualification timed out')


def _private_capture_file(path: Path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(str(path), flags, 0o600)
    try:
        os.set_inheritable(descriptor, False)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _write_capture_bytes(descriptor, data):
    while data:
        written = os.write(descriptor, data)
        if written <= 0:
            raise OSError('diagnostic write made no progress')
        data = data[written:]


class _PackageDiagnostics:
    """Opt-in raw bytes: private, bounded, never forwarded or called redacted."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.bytes_written = 0
        self.truncated = False
        self.capture_error = False
        try:
            self.directory.mkdir(mode=0o700)
            self.descriptor = _private_capture_file(self.directory / 'stderr.log')
        except OSError:
            raise RuntimeError('quickstart package diagnostics could not be created') from None

    def record(self, data):
        remaining = max(0, PACKAGE_STDERR_MAX_BYTES - self.bytes_written)
        if len(data) > remaining:
            self.truncated = True
        retained = data[:remaining]
        try:
            while retained:
                written = os.write(self.descriptor, retained)
                if written <= 0:
                    raise OSError('diagnostic write made no progress')
                self.bytes_written += written
                retained = retained[written:]
        except OSError:
            self.capture_error = True
            raise RuntimeError('quickstart package diagnostic capture failed') from None

    def finish(self, status, returncode):
        try:
            os.close(self.descriptor)
        except OSError:
            self.capture_error = True
        report = {
            'schema_version': PACKAGE_DIAGNOSTIC_SCHEMA_VERSION,
            'status': 'failed' if self.capture_error and status == 'passed' else status,
            'returncode': returncode,
            'stderr_bytes': self.bytes_written,
            'stderr_truncated': self.truncated,
            'capture_error': self.capture_error,
        }
        descriptor = None
        try:
            descriptor = _private_capture_file(self.directory / 'summary.json')
            _write_capture_bytes(descriptor, (json.dumps(report, sort_keys=True) + '\n').encode('utf-8'))
        except OSError:
            self.capture_error = True
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    self.capture_error = True
        if self.capture_error:
            raise RuntimeError('quickstart package diagnostic capture failed') from None


def _package_process_groups_available() -> bool:
    return os.name == 'posix' and callable(getattr(os, 'killpg', None))


def _stop_package_process(process) -> None:
    """Stop only the owned group while its leader is still unreaped."""
    try:
        if type(process.pid) is not int or process.pid <= 1 or process.returncode is not None:
            raise _PackageCleanupError()
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=PACKAGE_PROCESS_REAP_TIMEOUT_SECONDS)
    except BaseException:
        raise _PackageCleanupError() from None


def _run_package_qualification(repo_root: Path, package_work: Path, *, diagnostic_dir=None):
    if not _package_process_groups_available():
        raise RuntimeError('quickstart wheel qualification process supervision unavailable')
    deadline = time.monotonic() + PACKAGE_QUALIFICATION_TIMEOUT_SECONDS
    if time.monotonic() >= deadline:
        raise _PackageTimeoutError()
    diagnostics = _PackageDiagnostics(diagnostic_dir) if diagnostic_dir is not None else None
    status, returncode, failed = 'failed', None, False
    try:
        if diagnostics is not None and time.monotonic() >= deadline:
            raise _PackageTimeoutError()
        result = _run_package_process(repo_root, package_work, deadline, diagnostics)
        returncode = result.returncode
        status = 'passed' if returncode == 0 else 'failed'
        return result
    except BaseException as error:
        failed = True
        if isinstance(error, _PackageCleanupError):
            status = 'cleanup_unconfirmed'
        elif isinstance(error, _PackageTimeoutError):
            status = 'timed_out'
        elif isinstance(error, (KeyboardInterrupt, SystemExit)):
            status = 'interrupted'
        if diagnostics is not None and isinstance(error, OSError):
            diagnostics.capture_error = True
            raise RuntimeError('quickstart package diagnostic capture failed') from None
        raise
    finally:
        if diagnostics is not None:
            try:
                diagnostics.finish(status, returncode)
            except RuntimeError:
                # Preserve an existing failure, especially unconfirmed cleanup
                # or interruption. A capture failure can never turn it into a pass.
                if not failed:
                    raise


def _capture_package_streams(process, selector, command, deadline, diagnostics):
    selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
    selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
    captured = bytearray()
    open_streams = 2
    while open_streams:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, PACKAGE_QUALIFICATION_TIMEOUT_SECONDS)
        events = selector.select(remaining)
        if not events:
            raise subprocess.TimeoutExpired(command, PACKAGE_QUALIFICATION_TIMEOUT_SECONDS)
        for key, _ in events:
            chunk = os.read(key.fileobj.fileno(), 65536)
            if not chunk:
                selector.unregister(key.fileobj)
                open_streams -= 1
            elif key.data == 'stderr':
                diagnostics.record(chunk)
            elif len(captured) + len(chunk) > PACKAGE_REPORT_MAX_BYTES:
                raise RuntimeError('quickstart wheel qualification report exceeds byte limit')
            else:
                captured.extend(chunk)
    return captured


def _run_package_process(repo_root, package_work, deadline, diagnostics):
    command = [sys.executable, str(repo_root / 'scripts' / 'package_smoke.py'),
               '--work-dir', str(package_work)]
    if diagnostics is not None:
        command.append('--stage-progress')
    try:
        process = subprocess.Popen(command, cwd=str(repo_root), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE if diagnostics is not None else subprocess.DEVNULL,
                                   start_new_session=True)
    except OSError:
        if diagnostics is not None:
            raise RuntimeError('quickstart wheel qualification could not start') from None
        raise
    selector = None
    captured = bytearray()
    try:
        selector = selectors.DefaultSelector()
        if diagnostics is not None:
            captured = _capture_package_streams(process, selector, command, deadline, diagnostics)
        else:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise subprocess.TimeoutExpired(command, PACKAGE_QUALIFICATION_TIMEOUT_SECONDS)
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                if len(captured) + len(chunk) > PACKAGE_REPORT_MAX_BYTES:
                    raise RuntimeError('quickstart wheel qualification report exceeds byte limit')
                captured.extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, PACKAGE_QUALIFICATION_TIMEOUT_SECONDS)
        returncode = process.wait(timeout=remaining)
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(command, PACKAGE_QUALIFICATION_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # Do not signal a potentially reused group ID after the leader was reaped.
        _stop_package_process(process)
        raise _PackageTimeoutError() from None
    except BaseException:
        if process.returncode is None:
            _stop_package_process(process)
        raise
    finally:
        try:
            if selector is not None:
                selector.close()
        finally:
            try:
                process.stdout.close()
            finally:
                if diagnostics is not None:
                    process.stderr.close()
    try:
        stdout = captured.decode('utf-8')
    except UnicodeDecodeError:
        raise RuntimeError('quickstart wheel qualification report is not UTF-8') from None
    return subprocess.CompletedProcess(command, returncode, stdout, '')


def run_quickstart_smoke(
    repo_root: Path, work_dir: Path, reset: bool = True, *, package_diagnostics: bool = False
) -> Dict[str, object]:
    repo_root = Path(repo_root).resolve()
    wheelhouse = _wheel_build.configured_wheelhouse()
    if wheelhouse is not None:
        _wheel_build.build_wheel_links(wheelhouse, work_dir)
    if not _package_process_groups_available():
        raise RuntimeError('quickstart wheel qualification process supervision unavailable')
    with smoke_workspace_session(repo_root, work_dir, kind='quickstart', reset=reset) as workspace:
        if package_diagnostics:
            return _run_quickstart_in_workspace(repo_root, workspace, package_diagnostics=True)
        return _run_quickstart_in_workspace(repo_root, workspace)


def _run_quickstart_in_workspace(repo_root: Path, work_dir: Path, *, package_diagnostics=False) -> Dict[str, object]:
    package_work = work_dir / "package"
    if package_diagnostics:
        package = _run_package_qualification(repo_root, package_work,
                                             diagnostic_dir=work_dir / 'package-diagnostics')
    else:
        package = _run_package_qualification(repo_root, package_work)
    if package.returncode != 0:
        raise RuntimeError("quickstart wheel qualification failed")
    package_result = json.loads(package.stdout)
    console = Path(str(package_result["console_script"]))
    isolated = work_dir / "isolated-user"
    isolated.mkdir(mode=0o700)
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["PYTHONNOUSERSITE"] = "1"
    workspace = isolated / "quickstart"
    port = _available_port()
    initialized, raw_initialize = _run_json(
        [
            str(console),
            "quickstart",
            "--root",
            str(workspace),
            "--port",
            str(port),
        ],
        isolated,
        environment,
    )
    custom_skill = isolated / "customer-controlled-review.SKILL.md"
    custom_skill_text = """---
name: installed-customer-review
description: A controlled customer review path.
---

<HARD-GATE>
Do not complete the review before an operator approves it.
</HARD-GATE>

## Checklist

1. Prepare the customer review
2. Ask the operator for approval
3. Record completion
"""
    custom_skill.write_text(custom_skill_text, encoding="utf-8")
    custom_workspace = isolated / "custom-quickstart"
    custom_initialized, raw_custom_initialize = _run_json(
        [
            str(console),
            "quickstart",
            "--root",
            str(custom_workspace),
            "--port",
            str(_available_port()),
            "--skill",
            str(custom_skill),
        ],
        isolated,
        environment,
    )
    custom_workflow_path = custom_workspace / "example" / "workflow.json"
    custom_workflow = json.loads(custom_workflow_path.read_text(encoding="utf-8"))
    custom_workspace_skill = custom_workspace / "example" / "SKILL.md"
    input_checks = _qualify_input_quickstart(console, isolated, environment)
    state_dir = Path(str(initialized["state_dir"]))
    config_file = Path(str(initialized["config_file"]))
    ingress_file = Path(str(initialized["token_file"]))
    ingress = ingress_file.read_text(encoding="utf-8").strip()
    redacted = ingress not in raw_initialize
    operator_commands = initialized.get("operator_commands", {})
    waiting, _ = _run_json(
        [str(console), "control-run", str(initialized["run_id"]),
         "--state-dir", str(state_dir), "--storage", "sqlite"],
        isolated, environment,
    )
    waiting_events = waiting.get('events', [])
    waiting_sequence = next((index + 1 for index in range(len(waiting_events) - 1, -1, -1)
                             if waiting_events[index].get('type') == 'human_gate_waiting'), None)
    if (waiting_sequence is None
            or waiting_events[waiting_sequence - 1].get('node_id') != waiting.get('current_node')):
        raise RuntimeError('installed quickstart waiting evidence is missing')
    expected_commands = {
        "inspect_run": [
            "skill2workflow",
            "control-run",
            str(initialized["run_id"]),
            "--state-dir",
            str(state_dir),
            "--storage",
            "sqlite",
            "--redacted",
        ],
        "approve_run": [
            "skill2workflow",
            "resume-published",
            str(initialized["run_id"]),
            "--state-dir",
            str(state_dir),
            "--storage",
            "sqlite",
            "--summary",
            "--expected-waiting-sequence",
            str(waiting_sequence),
        ],
        "service_doctor": [
            "skill2workflow",
            "service-doctor",
            "--config",
            str(config_file),
        ],
        "start_service": [
            "skill2workflow",
            "service",
            "--config",
            str(config_file),
        ],
    }
    commands_safe = (
        isinstance(operator_commands, dict)
        and all(
            operator_commands.get(name) == command
            for name, command in expected_commands.items()
        )
        and ingress not in json.dumps(operator_commands)
    )
    reviewed, raw_review = _run_json(
        [str(console)] + operator_commands['inspect_run'][1:], isolated, environment,
    )
    reviewed_gate = [event for event in reviewed.get('events', [])
                     if event.get('type') == 'human_gate_waiting']
    if (reviewed.get('schema_version') != 'skill2workflow-run-detail-0.2.0'
            or reviewed.get('run', {}).get('run_id') != initialized['run_id']
            or reviewed.get('run', {}).get('status') != 'waiting'
            or not reviewed_gate or reviewed_gate[-1].get('sequence') != waiting_sequence
            or reviewed_gate[-1].get('node_id') != waiting.get('current_node')
            or len(raw_review.encode('utf-8')) > 64 * 1024
            or ingress in raw_review):
        raise RuntimeError('installed quickstart redacted waiting review is invalid')

    resumed, _ = _run_json(
        [str(console)] + operator_commands['approve_run'][1:],
        isolated,
        environment,
    )
    outcome, raw_outcome = _run_json(
        [str(console)] + operator_commands['approve_run'][1:] + ['--outcome-only'],
        isolated,
        environment,
    )
    if (outcome != {'schema_version': 'skill2workflow-approval-outcome-0.1.0', 'status': 'recorded',
                    'run_id': initialized['run_id'], 'waiting_event_sequence': waiting_sequence,
                    'decision_event_sequence': waiting_sequence + 1, 'recorded_approved': True}
            or ingress in raw_outcome or str(workspace) in raw_outcome):
        raise RuntimeError('installed quickstart local approval outcome is invalid')

    process = subprocess.Popen(
        [str(console), "service", "--config", str(config_file)],
        cwd=str(isolated),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    graceful = False
    try:
        ready = _wait_ready(port, process)
        go_live = subprocess.run(
            [str(console), "service-go-live-check", "--config", str(config_file),
             "--configured-instance", "--format", "text"],
            cwd=isolated, env=environment, capture_output=True, text=True, timeout=15,
        )
        if (go_live.returncode != 0 or go_live.stderr
                or not go_live.stdout.startswith("Go-live: READY\n")
                or "PASS  Configured workspace\n" not in go_live.stdout
                or "PASS  Operational readiness\n" not in go_live.stdout
                or any(value in go_live.stdout for value in (str(workspace), ingress, f"http://127.0.0.1:{port}"))):
            raise RuntimeError("installed quickstart go-live checklist is invalid")
        triggered = _request_json(
            f"http://127.0.0.1:{port}/webhooks/{initialized['workflow_id']}/{initialized['workflow_version']}",
            ingress,
            {
                "source": "installed-quickstart-smoke",
                "idempotency_key": "installed-quickstart-001",
            },
        )
        triggered_run, _ = _run_json(
            [
                str(console),
                "control-run",
                str(triggered["run_id"]),
                "--state-dir",
                str(state_dir),
                "--storage",
                "sqlite",
            ],
            isolated,
            environment,
        )
        process.send_signal(signal.SIGTERM)
        graceful = process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()

    checks = {
        "wheel_installed": package_result.get("install_mode") == "wheel",
        "source_imports_disabled": package_result.get("isolated_from_source") is True,
        "quickstart_initialized": initialized.get("status") == "ready_for_review",
        "operator_commands_safe": commands_safe,
        "output_redacted": redacted,
        "skill_compiled_and_published": initialized.get("workflow_id")
        == "workflow_controlled_quickstart",
        "custom_skill_initialized": custom_initialized.get("status")
        == "ready_for_review"
        and custom_initialized.get("run_status") == "waiting"
        and custom_initialized.get("workflow_id")
        == "workflow_installed_customer_review",
        "custom_skill_source_private": (
            str(custom_skill) not in raw_custom_initialize
            and str(custom_skill) not in json.dumps(custom_workflow)
            and custom_workspace_skill.read_text(encoding="utf-8") == custom_skill_text
        ),
        "initial_run_waiting": waiting.get("status") == "waiting",
        "initial_run_resumed": resumed.get("status") == "completed",
        "service_ready": ready,
        "authenticated_trigger_waiting": triggered_run.get("status") == "waiting",
        "graceful_exit": graceful,
    }
    checks.update(input_checks)
    if not all(checks.values()):
        raise RuntimeError("quickstart evidence checks failed")
    return {
        "schema_version": "skill2workflow-quickstart-evidence-0.1.0",
        "status": "passed",
        "checks": checks,
    }


def _qualify_input_quickstart(console: Path, isolated: Path, environment: Dict[str, str]) -> Dict[str, bool]:
    """Qualify installed typed-input onboarding against one owned HTTP receiver."""
    directory = isolated / 'input-qualification'
    directory.mkdir(mode=0o700)
    payload = {'customer_id': 'quickstart-business-input-canary', 'count': 2}
    requests = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0')))))
            raw = b'{"ok":true,"private":"quickstart-response-canary"}'
            self.send_response(201)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    class ReceiverServer(HTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = ReceiverServer(('127.0.0.1', 0), Receiver)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = 'http://127.0.0.1:' + str(server.server_port)
        schema = {'type': 'object', 'properties': {'customer_id': {'type': 'string', 'minLength': 1},
                  'count': {'type': 'integer', 'minimum': 1}},
                  'required': ['customer_id', 'count'], 'additionalProperties': False}
        action = {'request': {'method': 'POST', 'url': origin + '/tasks', 'allowed_origins': [origin],
                  'body': {'source': 'quickstart'}, 'input_mapping': [
                      {'from': '/input/customer_id', 'to': '/body/id'},
                      {'from': '/input/count', 'to': '/body/count'}]}}
        approval = 'Review <!-- skill2workflow: human_gate -->'
        submit = 'Submit <!-- skill2workflow: http ' + json.dumps(action) + ' -->'
        def markdown(steps):
            return ('---\nname: input-quickstart\n---\n<!-- skill2workflow: input_schema '
                    + json.dumps(schema) + ' -->\n## Steps\n'
                    + '\n'.join(str(index) + '. ' + step for index, step in enumerate(steps, 1)) + '\n')
        source = directory / 'private-source.SKILL.md'
        source.write_text(markdown([approval, submit, 'Deliver']), encoding='utf-8')
        input_file = directory / 'private-input.json'
        rejected_root = directory / 'rejected'
        base = [str(console), 'quickstart', '--root', str(rejected_root), '--skill', str(source), '--port', '0']
        refused = []
        for value in (None, {'customer_id': 123, 'count': 2}, dict(payload, extra='invalid-input-canary'), 'malformed'):
            arguments = []
            if value is not None:
                input_file.write_text('{invalid-input-canary}' if value == 'malformed' else json.dumps(value), encoding='utf-8')
                arguments = ['--input', str(input_file)]
            completed = subprocess.run(base + arguments, cwd=str(isolated), env=environment,
                                       capture_output=True, text=True, timeout=10)
            refused.append(completed.returncode == 1 and not rejected_root.exists()
                           and 'invalid-input-canary' not in completed.stdout + completed.stderr)
        input_file.write_text(json.dumps(payload), encoding='utf-8')
        preview, preview_raw = _run_json(base + ['--input', str(input_file), '--dry-run'], isolated, environment)
        preview_ok = (preview.get('ready') is True and not rejected_root.exists() and not requests
                      and payload['customer_id'] not in preview_raw and str(input_file) not in preview_raw
                      and str(source) not in preview_raw and str(rejected_root) not in preview_raw)
        mapping_action = {'request': dict(action['request'], input_mapping=[
            {'from': '/input/customer/id', 'to': '/body/id'}])}
        mapping_source = directory / 'mapping.SKILL.md'
        mapping_source.write_text('---\nname: mapping-quickstart\n---\n## Steps\n1. ' + approval
                                  + '\n2. Submit <!-- skill2workflow: http ' + json.dumps(mapping_action)
                                  + ' -->\n3. Deliver\n', encoding='utf-8')
        mapping_base = [str(console), 'quickstart', '--root', str(rejected_root),
                        '--skill', str(mapping_source), '--port', '0', '--input', str(input_file)]
        blocked_preview = subprocess.run(mapping_base + ['--dry-run'], cwd=str(isolated), env=environment,
                                         capture_output=True, text=True, timeout=10)
        blocked = json.loads(blocked_preview.stdout)
        mapping_refusal = subprocess.run(mapping_base, cwd=str(isolated), env=environment,
                                         capture_output=True, text=True, timeout=10)
        mapping_refused = (blocked_preview.returncode == 1 and blocked.get('ready') is False
                           and any(issue.get('code') == 'required_mapping_input_missing'
                                   for issue in blocked.get('issues', []))
                           and mapping_refusal.returncode == 1
                           and 'required connector mappings' in mapping_refusal.stderr
                           and not rejected_root.exists() and not requests)
        input_file.write_text(json.dumps({'customer': {'id': payload['customer_id']}}), encoding='utf-8')
        corrected, corrected_raw = _run_json(mapping_base + ['--dry-run'], isolated, environment)
        preview_ok = (preview_ok and corrected.get('ready') is True and not rejected_root.exists()
                      and not requests and payload['customer_id'] not in corrected_raw)
        input_file.write_text(json.dumps(payload), encoding='utf-8')
        unsafe = directory / 'unsafe.SKILL.md'
        unsafe.write_text(markdown([submit, approval, 'Deliver']), encoding='utf-8')
        unsafe_root = directory / 'unsafe'
        rejected = subprocess.run([str(console), 'quickstart', '--root', str(unsafe_root),
                                  '--skill', str(unsafe), '--input', str(input_file), '--port', '0'],
                                 cwd=str(isolated), env=environment, capture_output=True, text=True, timeout=10)
        prefix_refused = (rejected.returncode == 1 and not unsafe_root.exists() and not requests
                          and 'before the first human gate' in rejected.stderr)
        unconfigured = directory / 'unconfigured.SKILL.md'
        unconfigured.write_text('## Steps\n1. ' + approval + '\n2. Run private-command-canary <!-- skill2workflow: http {} -->\n', encoding='utf-8')
        unconfigured_root = directory / 'unconfigured'
        unconfigured_base = [str(console), 'quickstart', '--root', str(unconfigured_root),
                             '--skill', str(unconfigured), '--port', '0']
        unconfigured_refusals = []
        for extra in ([], ['--dry-run']):
            result = subprocess.run(unconfigured_base + extra, cwd=str(isolated), env=environment,
                                    capture_output=True, text=True, timeout=10)
            unconfigured_refusals.append(
                result.returncode == 1 and not result.stdout and 'Invalid Skill step annotation' in result.stderr
                and 'private-command-canary' not in result.stderr
                and str(unconfigured) not in result.stderr and str(unconfigured_root) not in result.stderr
                and not unconfigured_root.exists() and not requests)
        decision_root = directory / 'decision-rejected'
        decision, _ = _run_json([str(console), 'quickstart', '--root', str(decision_root),
                                 '--skill', str(source), '--input', str(input_file), '--port', '0'],
                                isolated, environment)
        decision_common = ['--state-dir', str(decision['state_dir']), '--storage', 'sqlite']
        rejected_run, _ = _run_json([str(console)] + decision['operator_commands']['approve_run'][1:]
                                    + ['--reject'], isolated, environment)
        inspected, _ = _run_json([str(console), 'control-run', decision['run_id']]
                                 + decision_common, isolated, environment)
        rejected_without_http = (rejected_run.get('status') == 'failed'
                                 and inspected.get('status') == 'failed'
                                 and any(event.get('type') == 'human_gate_resumed'
                                         and event.get('approved') is False
                                         for event in inspected.get('events', []))
                                 and not requests)
        accepted_root = directory / 'accepted'
        launch = [str(console), 'quickstart', '--root', str(accepted_root), '--skill', str(source), '--port', '0']
        receipt, receipt_raw = _run_json(launch + ['--input', str(input_file), '--dry-run', '--show-preview-checksum'],
                                         isolated, environment)
        pin = receipt['preview_checksum']
        if not isinstance(pin, str) or len(pin) != 64 or not receipt['preflight']['ready'] or accepted_root.exists():
            raise RuntimeError('installed quickstart did not return a ready no-write preview checksum')
        guarded = launch + ['--expected-preview-checksum', pin]
        stale = subprocess.run(guarded + ['--input-stdin'], input=json.dumps(dict(payload, count=3)),
                               cwd=str(isolated), env=environment, capture_output=True, text=True, timeout=10)
        reviewed_first_run = (stale.returncode == 1 and not stale.stdout and 'does not match the reviewed preview' in stale.stderr
                              and payload['customer_id'] not in receipt_raw + stale.stderr and not accepted_root.exists() and not requests)
        initialized, raw = _run_json(guarded + ['--input', str(input_file)], isolated, environment)
        common = ['--state-dir', str(initialized['state_dir']), '--storage', 'sqlite']
        waiting, _ = _run_json([str(console), 'control-run', initialized['run_id']] + common, isolated, environment)
        reviewed, raw_review = _run_json(
            [str(console)] + initialized['operator_commands']['inspect_run'][1:], isolated, environment,
        )
        waiting_ok = (waiting.get('status') == 'waiting' and waiting.get('context', {}).get('input') == payload
                      and reviewed.get('schema_version') == 'skill2workflow-run-detail-0.2.0'
                      and reviewed.get('run', {}).get('status') == 'waiting'
                      and reviewed.get('run', {}).get('run_id') == initialized['run_id']
                      and payload['customer_id'] not in raw_review
                      and len(raw_review.encode('utf-8')) <= 64 * 1024 and not requests)
        completed, raw_resume = _run_json([str(console)] + initialized['operator_commands']['approve_run'][1:], isolated, environment)
        compact = (payload['customer_id'] not in raw and str(source) not in raw and str(input_file) not in raw
                   and not (accepted_root / 'example' / 'input.json').exists())
        checks = {
            'custom_input_waiting': waiting_ok,
            'invalid_input_no_workspace': all(refused),
            'network_prefix_refused': prefix_refused,
            'unconfigured_action_refused': all(unconfigured_refusals),
            'custom_input_approved_http': (completed.get('status') == 'completed'
                and completed.get('schema_version') == 'skill2workflow-resume-summary-0.1.0'
                and requests == [{'source': 'quickstart', 'id': payload['customer_id'], 'count': 2}]
                and payload['customer_id'] not in raw_resume and 'quickstart-response-canary' not in raw_resume),
            'custom_input_compact_result': compact,
            'quickstart_preview_no_workspace': preview_ok,
            'reviewed_first_run': reviewed_first_run and waiting_ok,
            'required_mapping_no_workspace': mapping_refused,
            'custom_input_rejected_without_http': rejected_without_http,
        }
        if not all(checks.values()):
            raise RuntimeError('installed input-aware quickstart qualification failed: ' + ', '.join(key for key, ok in checks.items() if not ok))
        return checks
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the installed-wheel controlled quickstart drill."
    )
    parser.add_argument(
        "--repo-root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--no-reset", action="store_true")
    parser.add_argument('--package-diagnostics', action='store_true',
                        help='Retain bounded private raw package stderr and a summary in the work directory.')
    args = parser.parse_args(argv)
    result = run_quickstart_smoke(
        args.repo_root, args.work_dir, reset=not args.no_reset,
        package_diagnostics=args.package_diagnostics
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _run_json(
    command: List[str], cwd: Path, environment: Dict[str, str]
):
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if completed.returncode != 0:
        raise RuntimeError("installed quickstart command failed")
    return json.loads(completed.stdout), completed.stdout + completed.stderr


def _wait_ready(port: int, process: subprocess.Popen) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/readyz", timeout=0.5
            ) as response:
                if int(response.status) == 200:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.05)
    return False


def _request_json(url: str, ingress: str, payload: Dict[str, str]):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {ingress}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        return json.loads(response.read().decode("utf-8"))


def _available_port() -> int:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return int(server.getsockname()[1])


def _reset_work_dir(repo_root: Path, work_dir: Path) -> Path:
    return prepare_smoke_workspace(repo_root, work_dir, kind='quickstart', reset=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from error
