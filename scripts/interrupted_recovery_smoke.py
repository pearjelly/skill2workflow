#!/usr/bin/env python3
"""Prove crash takeover and isolated diagnostic restore without replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

try:
    from .smoke_http_fixture import ThreadingHTTPServer
except ImportError:
    from smoke_http_fixture import ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from skill2workflow.backup import BACKUP_READINESS_SCHEMA_VERSION
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.run_audit_scan import RUN_AUDIT_SCAN_SCHEMA_VERSION
from skill2workflow.schedules import RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION, RecurringScheduleStore
from skill2workflow.service import SERVICE_SCHEMA_VERSION
from skill2workflow.service_client import ServiceActionError, post_workflow_trigger
from skill2workflow.triggers import TRIGGER_RUN_REVIEW_SCHEMA_VERSION
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing._smoke_workspace import smoke_workspace_session


AUTH_TOKEN = "interrupted-recovery-smoke-token-0123456789"
CRASH_WORKFLOW = "workflow_crash_recovery"
CRASH_VERSION = "0.1.0"
CRASH_SOURCE = "interrupted-recovery-smoke"
CRASH_KEY = "crash-001"
CRASH_INPUT = {"record": "synthetic-crash-input"}
SCHEDULED_WORKFLOW = "workflow_scheduled_crash_recovery"
CRASH_SCHEDULE = "schedule_crash_recovery"
SCHEDULED_INPUT = {"record": "synthetic-scheduled-crash-input"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    arguments = parser.parse_args(argv)

    # Admission precedes resolution/writes, provider startup and service launch.
    # Keep the lease until teardown and evidence publication have both finished.
    with ExitStack() as stack:
        try:
            work_dir = stack.enter_context(smoke_workspace_session(
                ROOT, arguments.work_dir, kind='interrupted-recovery', reset=True))
        except (ValueError, RuntimeError, OSError) as error:
            message = ('smoke work_dir is already in use' if str(error) == 'smoke work_dir is already in use'
                       else 'interrupted recovery smoke workspace rejected; choose a new dedicated directory')
            print(message, file=sys.stderr)
            return 1
        evidence = _run_recovery_smoke(work_dir)
    # Never publish a passing stdout result until lease release is confirmed.
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence['status'] == 'passed' else 1


def _run_recovery_smoke(work_dir: Path) -> dict:
    state_dir = work_dir / "state"
    token_file = work_dir / "ingress.token"
    input_file = work_dir / "trigger-input.json"
    credential_dir = work_dir / "credentials"
    config_path = work_dir / "service.json"
    token_file.write_text(AUTH_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    input_file.write_text(json.dumps(CRASH_INPUT), encoding="utf-8")
    input_file.chmod(0o600)
    credential_dir.mkdir(exist_ok=True)
    credential_dir.chmod(0o700)
    service_port = _available_port()
    config_path.write_text(
        json.dumps(
            {
                "schema_version": SERVICE_SCHEMA_VERSION,
                "service": {"host": "127.0.0.1", "port": service_port},
                "runtime": {"state_dir": str(state_dir), "storage": "sqlite"},
                "auth": {
                    "provider": "bearer_token_file",
                    "token_file": str(token_file),
                },
                "credentials": {
                    "provider": "directory",
                    "directory": str(credential_dir),
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    service_url = f"http://127.0.0.1:{service_port}"
    trigger_args = [
        "service-trigger", CRASH_WORKFLOW, "--version", CRASH_VERSION,
        "--service-url", service_url, "--auth-token-file", str(token_file),
        "--source", CRASH_SOURCE, "--idempotency-key", CRASH_KEY, "--input", str(input_file),
    ]
    active = replacement = client = None
    provider = _Provider()
    provider.start()
    try:
        control = LocalControlPlane(state_dir, storage="sqlite")
        control.publish_workflow(_crash_workflow(provider.url))
        control.publish_workflow(_crash_workflow(provider.url, scheduled=True))
        control.publish_workflow(_waiting_workflow())
        waiting = control.run_published_workflow("workflow_crash_waiting", "0.1.0")
        schedules = RecurringScheduleStore(state_dir)
        schedules.add({
            "schema_version": "skill2workflow-schedule-0.2.0",
            "schedule": {"id": CRASH_SCHEDULE, "workflow_id": SCHEDULED_WORKFLOW, "version": CRASH_VERSION,
                         "starts_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                         "interval_seconds": 3600, "missed_run_policy": "latest"},
            "trigger": {"input": SCHEDULED_INPUT},
        })
        active = _start_service(config_path)
        _wait_until_ready(service_port, active, timeout=5)
        client = subprocess.Popen(_cli_command(*trigger_args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, cwd=str(ROOT), env=_cli_environment())
        if not provider.committed.wait(timeout=5):
            raise RuntimeError("provider did not receive the first request")
        if not provider.scheduled_committed.wait(timeout=5):
            raise RuntimeError("provider did not receive the scheduled request")
        run_id = _active_run_id(state_dir, CRASH_WORKFLOW)
        scheduled_run_id = _active_run_id(state_dir, SCHEDULED_WORKFLOW)
        claims = schedules.list_dispatches(CRASH_SCHEDULE)
        active.kill()
        active.wait(timeout=5)
        provider.release.set()
        reply, diagnostic = client.communicate(timeout=5)

        expected_review = {
            "schema_version": TRIGGER_RUN_REVIEW_SCHEMA_VERSION, "run_id": run_id,
            "workflow_id": CRASH_WORKFLOW, "workflow_version": CRASH_VERSION, "run_status": "interrupted",
        }
        cold_checks = _cold_restore_checks(
            work_dir, config_path, service_port, token_file, trigger_args, provider, control, schedules,
            claims, expected_review, scheduled_run_id, waiting,
        )

        replacement = _start_service(config_path)
        _wait_until_ready(service_port, replacement, timeout=15)
        recovered = LocalControlPlane(state_dir, storage="sqlite")
        run = recovered.get_run(run_id)
        waiting_after = recovered.get_run(waiting["run_id"])
        audit_before = recovered.list_audit_events()
        receipt = _run_cli(*trigger_args, "--receipt-only")
        found = _run_cli(*trigger_args, "--find-run")
        text = _run_cli(*trigger_args, "--find-run", "--format", "text")
        found_review = _cli_json(found)
        history = _run_cli("service-run-events", run_id, "--service-url", service_url,
                           "--auth-token-file", str(token_file), "--format", "text")
        private_parts = (AUTH_TOKEN, str(token_file), str(input_file), CRASH_SOURCE, CRASH_KEY, CRASH_INPUT["record"])
        lookup_read_only = (recovered.list_audit_events() == audit_before
                            and recovered.get_run(run_id) == run and len(recovered.list_runs()) == 3)
        scheduled_checks = _scheduled_recovery_checks(
            recovered, schedules, claims, scheduled_run_id, service_url, token_file,
        )

        # This is a negative assertion against the disposable fixture only;
        # the operator recovery path above sends no trigger request.
        try:
            post_workflow_trigger(service_url, token_file, CRASH_WORKFLOW, CRASH_VERSION,
                                  source=CRASH_SOURCE, idempotency_key=CRASH_KEY, trigger_input=CRASH_INPUT)
        except ServiceActionError as error:
            replay_refused = error.status_code == 409
        else:
            replay_refused = False
        audits = recovered.list_audit_events(
            run_id=run_id, event_type="run_interrupted"
        )
        metrics = _request_text(
            f"http://127.0.0.1:{service_port}/metrics", token=AUTH_TOKEN
        )
        with closing(_run_database(state_dir)) as database:
            tickets = dict(database.execute(
                "select run_id, status from run_executions where run_id in (?, ?)", (run_id, scheduled_run_id)
            ))

        checks = {
            **cold_checks,
            "provider_side_effect_committed_once": provider.primary_calls == 1,
            "successor_not_called": provider.successor_calls == 0,
            "run_marked_interrupted": run["status"] == "interrupted",
            "event_page_explains_unconfirmed_attempt": (
                history.returncode == 0 and not history.stderr
                and "http attempt 1 started" in history.stdout
                and "No connector finish recorded between start #" in history.stdout
                and "provider's operation record" in history.stdout
                and not any(value in history.stdout for value in (*private_parts, provider.url))
            ),
            "interruption_recorded_once": (
                [event.get("type") for event in run.get("events", [])].count(
                    "run_interrupted"
                )
                == 1
                and len(audits) == 1
            ),
            "execution_ticket_fenced": tickets == {run_id: "interrupted", scheduled_run_id: "interrupted"},
            "waiting_run_preserved": waiting_after["status"] == "waiting",
            "no_automatic_retry": provider.primary_calls == 1,
            "trigger_reply_unconfirmed": (client.returncode == 1 and not reply
                                          and "--receipt-only" in diagnostic and "--find-run" in diagnostic),
            "receipt_remains_unconfirmed": (receipt.returncode == 1 and not receipt.stdout
                                             and receipt.stderr.strip() == "trigger receipt cannot be confirmed"),
            "find_run_reports_interrupted": (found.returncode == 0 and not found.stderr
                                             and found_review == expected_review),
            "find_run_text_guides_recovery": (text.returncode == 0 and not text.stderr
                                              and "Trigger run found: interrupted" in text.stdout
                                              and "The external outcome is unknown." in text.stdout
                                              and f"service-show {run_id}" in text.stdout
                                              and "Do not resubmit the trigger or use a new key" in text.stdout
                                              and not any(value in text.stdout + found.stdout for value in private_parts)),
            "read_only_lookups_preserve_state": lookup_read_only,
            "original_key_replay_refused": replay_refused and len(recovered.list_runs()) == 3,
            **scheduled_checks,
            "scheduled_provider_called_once": provider.scheduled_primary_calls == 1,
            "aggregate_metric_exported": (
                'skill2workflow_runs{status="interrupted"} 2\n' in metrics
            ),
            "standby_became_ready": True,
        }
        replacement.terminate()
        if replacement.wait(timeout=5) != 0:
            raise RuntimeError("standby did not stop cleanly before backup")
        if all(checks.values()):
            checks.update(_diagnostic_restore_checks(
                work_dir, config_path, service_port, token_file, trigger_args,
                provider, recovered, schedules, expected_review, scheduled_run_id,
            ))
        evidence = {
            "schema_version": "skill2workflow-interrupted-recovery-evidence-0.1.0",
            "status": "passed" if all(checks.values()) else "failed",
            "checks": checks,
            "provider_attempts": provider.primary_calls,
            "scheduled_provider_attempts": provider.scheduled_primary_calls,
            "successor_attempts": provider.successor_calls,
        }
    finally:
        provider.release.set()
        provider.stop()
        for process in (client, active, replacement):
            if process is None:
                continue
            _close_process(process)

    evidence_path = work_dir / "interrupted-recovery-smoke.json"
    evidence_path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return evidence


def _scheduled_recovery_checks(control, schedules, claims, run_id, service_url, token_file):
    checks = dict.fromkeys(("scheduled_dispatch_was_claimed", "scheduled_dispatch_remains_uncertain",
                            "scheduled_run_marked_interrupted", "scheduled_find_run_reports_interrupted",
                            "scheduled_find_run_text_guides_recovery", "scheduled_lookup_read_only",
                            "scheduled_review_does_not_replay"), False)
    run = control.get_run(run_id)
    checks["scheduled_run_marked_interrupted"] = (run["status"] == "interrupted"
        and [event.get("type") for event in run["events"]].count("run_interrupted") == 1
        and len(control.list_audit_events(run_id=run_id, event_type="run_interrupted")) == 1)
    if len(claims) != 1 or claims[0]["status"] != "claimed" or claims[0]["run_id"]:
        return checks
    checks["scheduled_dispatch_was_claimed"] = True
    dispatch_id = claims[0]["dispatch_id"]
    dispatches = schedules.list_dispatches(CRASH_SCHEDULE)
    if (len(dispatches) != 1 or dispatches[0]["dispatch_id"] != dispatch_id
            or dispatches[0]["status"] != "uncertain" or dispatches[0]["run_id"]):
        return checks
    checks["scheduled_dispatch_remains_uncertain"] = True
    auth = ["--service-url", service_url, "--auth-token-file", str(token_file)]
    lookup_args = ["service-recurring-dispatch-find-run", dispatch_id, *auth]
    before = control.list_audit_events()
    found = _run_cli(*lookup_args)
    text = _run_cli(*lookup_args, "--format", "text")
    checks["scheduled_find_run_reports_interrupted"] = _cli_json(found) == {
        "schema_version": RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION, "dispatch_id": dispatch_id,
        "run": {"schema_version": TRIGGER_RUN_REVIEW_SCHEMA_VERSION, "run_id": run_id,
                "workflow_id": SCHEDULED_WORKFLOW, "workflow_version": CRASH_VERSION, "run_status": "interrupted"},
    }
    checks["scheduled_find_run_text_guides_recovery"] = (
        text.returncode == 0 and not text.stderr and "Dispatch run found: interrupted" in text.stdout
        and "The external outcome is unknown." in text.stdout and f"service-show {run_id}" in text.stdout
        and "Finding a run does not resolve the dispatch." in text.stdout
        and not any(value in text.stdout + found.stdout for value in (
            AUTH_TOKEN, str(token_file), SCHEDULED_INPUT["record"], "fingerprint", "idempotency_key",
        ))
    )
    checks["scheduled_lookup_read_only"] = (control.list_audit_events() == before and control.get_run(run_id) == run
        and schedules.list_dispatches(CRASH_SCHEDULE) == dispatches and len(control.list_runs()) == 3)
    review = _cli_json(_run_cli("service-recurring-dispatch-review", dispatch_id, *auth,
                               "--expected-completed-at", dispatches[0]["completed_at"], "--outcome", "no_conclusion"))
    after = schedules.list_dispatches(CRASH_SCHEDULE)
    stored_review = after[0].get("review") if len(after) == 1 else None
    checks["scheduled_review_does_not_replay"] = (isinstance(review, dict) and review.get("changed") is True
        and review.get("outcome") == "no_conclusion" and review.get("status") == "uncertain"
        and len(after) == 1 and after[0]["dispatch_id"] == dispatch_id and after[0]["status"] == "uncertain"
        and isinstance(stored_review, dict) and stored_review.get("outcome") == "no_conclusion"
        and len(control.list_audit_events(event_type="recurring_schedule_dispatch_reviewed")) == 1
        and control.get_run(run_id) == run
        and len(control.list_runs()) == 3)
    return checks


def _cold_restore_checks(work_dir, config_path, port, token_file, trigger_args,
                         provider, source, schedules, claims, expected_review, scheduled_run_id, waiting):
    """Let a copied workspace be the first to recover the abandoned execution."""
    state_dir = source.state_dir
    backup = work_dir / "cold-crash-backup"
    diagnostic = work_dir / "cold-diagnostic-restore"
    if len(claims) != 1 or claims[0]["status"] != "claimed" or claims[0]["run_id"]:
        raise RuntimeError("crashed service did not leave a claimed dispatch")
    dispatch_id = claims[0]["dispatch_id"]
    ids = {expected_review["run_id"], scheduled_run_id}
    before = _recovery_state(source, schedules)
    if ({run_id for run_id, run in before["runs"].items() if run["status"] == "running"} != ids
            or {ticket[0] for ticket in before["tickets"] if ticket[-1] == "active"} != ids
            or before["dispatches"] != claims or len(before["runs"]) != 3):
        raise RuntimeError("crashed source no longer contains the unrecovered runs and tickets")

    if _local_backup_is_ready(state_dir):
        raise RuntimeError("crashed service's lease expired before the blocked-readiness check")
    blocked = _run_cli("backup", "--state-dir", str(state_dir), "--output-dir", str(backup))
    if (blocked.returncode != 1 or blocked.stdout or backup.exists()
            or blocked.stderr.strip() != "state backup requires the service to be stopped; active scheduler lease found"):
        raise RuntimeError("backup did not refuse the still-current crashed service lease")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _local_backup_is_ready(state_dir):
            break
        time.sleep(0.2)
    else:
        raise RuntimeError("crashed service lease did not expire before backup deadline")

    verified = _verified_crash_backup(state_dir, backup)
    source_digest = _fixture_state_checksums(state_dir)
    backup_digest = _fixture_state_checksums(backup)
    _require_audit_restore_refusal(backup, work_dir / "cold-guarded-restore")
    _restore_crash_diagnostic(backup, diagnostic, verified)
    control = LocalControlPlane(diagnostic, storage="sqlite")
    copied_schedules = RecurringScheduleStore(diagnostic)
    with copied_schedules._connection() as database:
        leases_cleared = database.execute("select count(*) from scheduler_leases").fetchone()[0] == 0
    preserved = leases_cleared and _recovery_state(control, copied_schedules) == before
    offline_before = _offline_crash_audit(diagnostic)

    with _isolated_restored_service(config_path, port, diagnostic):
        recovered = _recovery_state(control, copied_schedules)
        lookups = _restored_lookups(port, token_file, trigger_args, expected_review, dispatch_id, scheduled_run_id)
        readonly = _recovery_state(control, copied_schedules) == recovered

    runs = recovered["runs"]
    audits = recovered["audits"]
    tickets = {ticket[0]: ticket[1:] for ticket in recovered["tickets"] if ticket[0] in ids}
    expected_tickets = {ticket[0]: (*ticket[1:-1], "interrupted") for ticket in before["tickets"] if ticket[0] in ids}
    dispatches = recovered["dispatches"]
    return {
        "cold_backup_blocked_while_lease_live": True,
        "cold_backup_verified_after_lease_expired": True,
        "cold_restore_preserved_unrecovered_state": preserved,
        "cold_restore_guard_refused_crash_gap": True,
        "cold_restore_first_takeover_fenced_both_runs": (
            runs.keys() == before["runs"].keys() and runs.get(waiting["run_id"]) == waiting
            and tickets == expected_tickets and _offline_crash_audit(diagnostic) == offline_before
            and all(
                runs[run_id]["status"] == "interrupted"
                and runs[run_id]["events"][:-1] == before["runs"][run_id]["events"]
                and runs[run_id]["events"][-1]["type"] == "run_interrupted"
                and sum(event.get("run_id") == run_id and event.get("type") == "run_interrupted"
                        for event in audits) == 1
                for run_id in ids
            )
        ),
        "cold_restore_claim_became_uncertain": (
            len(dispatches) == 1 and dispatches[0]["dispatch_id"] == dispatch_id
            and dispatches[0]["status"] == "uncertain" and not dispatches[0]["run_id"]
            and not dispatches[0].get("review")
        ),
        "cold_restore_lookups_preserved": (
            all(lookups) and readonly and recovered["trigger_claim"] == before["trigger_claim"]
        ),
        "cold_restore_did_not_change_source_or_replay": (
            _fixture_state_checksums(state_dir) == source_digest and _fixture_state_checksums(backup) == backup_digest
            and (provider.primary_calls, provider.scheduled_primary_calls, provider.successor_calls) == (1, 1, 0)
        ),
    }


def _local_backup_is_ready(state_dir):
    result = _run_cli("backup-readiness", "--state-dir", str(state_dir))
    if result.returncode not in (0, 1) or result.stderr:
        raise RuntimeError("offline backup readiness unavailable in crash drill")
    report = json.loads(result.stdout)
    ready = result.returncode == 0
    active_lease = not ready
    if (report.get("schema_version") != BACKUP_READINESS_SCHEMA_VERSION
            or report.get("status") != ("ready" if ready else "blocked")
            or report.get("active_scheduler_lease") is not active_lease
            or report.get("backup_allowed") is not ready
            or report.get("blocking_reasons") != ([] if ready else ["active_scheduler_lease"])):
        raise RuntimeError("offline backup readiness report disagrees with its exit status")
    return ready


def _verified_crash_backup(state_dir, backup):
    created = _cli_json(_run_cli("backup", "--state-dir", str(state_dir), "--output-dir", str(backup)))
    verified = _cli_json(_run_cli("backup-verify", "--backup-dir", str(backup)))
    if (not created or not verified or verified.get("status") != "valid"
            or verified.get("database_count") != 3 or verified.get("workflow_artifact_count") != 3
            or created != {**verified, "status": "created"}):
        raise RuntimeError("post-crash backup did not verify")
    return verified


def _require_audit_restore_refusal(backup, refused):
    guarded = _run_cli("restore", "--backup-dir", str(backup), "--state-dir", str(refused), "--require-clean-run-audit")
    if (guarded.returncode != 1 or guarded.stdout
            or guarded.stderr.strip() != "restore found run audit differences; destination not published"
            or refused.exists() or any(refused.parent.glob(f".{refused.name}.restore-*"))):
        raise RuntimeError("guarded restore did not refuse the crash audit gap cleanly")


def _restore_crash_diagnostic(backup, diagnostic, verified):
    # Never bypass a cutover guard in production. Only this private loopback
    # fixture boots the unguarded copy to check what an incident preserved.
    restored = _cli_json(_run_cli("restore", "--backup-dir", str(backup), "--state-dir", str(diagnostic)))
    if restored != {**verified, "status": "restored"}:
        raise RuntimeError("isolated diagnostic copy was not restored")


def _diagnostic_restore_checks(work_dir, config_path, port, token_file, trigger_args,
                               provider, source, schedules, expected_review, scheduled_run_id):
    state_dir = source.state_dir
    backup = work_dir / "post-crash-backup"
    diagnostic = work_dir / "diagnostic-restore"
    verified = _verified_crash_backup(state_dir, backup)
    audit_before = _offline_crash_audit(state_dir)
    dispatches = schedules.list_dispatches(CRASH_SCHEDULE)
    dispatch_id = dispatches[0]["dispatch_id"]  # The takeover checks already prove exactly one.
    before = _recovery_state(source, schedules)
    source_digest = _fixture_state_checksums(state_dir)
    backup_digest = _fixture_state_checksums(backup)
    _require_audit_restore_refusal(backup, work_dir / "guarded-restore")
    _restore_crash_diagnostic(backup, diagnostic, verified)
    restored_audit = _offline_crash_audit(diagnostic)

    with _isolated_restored_service(config_path, port, diagnostic) as diagnostic_config:
        # Matching the configured directory is different from approving cutover.
        go_live_args = ("service-go-live-check", "--config", str(diagnostic_config), "--configured-instance")
        instance = _cli_json(_run_cli(*go_live_args))
        strict = _run_cli(*go_live_args, "--require-clean-run-audit")
        blocked = json.loads(strict.stdout) if strict.returncode == 1 and not strict.stderr else {}
        trigger_found, dispatch_found = _restored_lookups(
            port, token_file, trigger_args, expected_review, dispatch_id, scheduled_run_id,
        )

    restored_control = LocalControlPlane(diagnostic, storage="sqlite")
    restored_schedules = RecurringScheduleStore(diagnostic)
    return {
        "post_crash_backup_verified": True,
        "audit_guard_refused_crash_gap": True,
        "restored_offline_audit_preserved": restored_audit == audit_before == _offline_crash_audit(diagnostic),
        "diagnostic_service_matches_restored_workspace": (
            isinstance(instance, dict) and instance.get("status") == "ready"
            and instance.get("configured_instance") == {"status": "matched"}
        ),
        "diagnostic_go_live_audit_blocks_cutover": (
            blocked.get("status") == "not_ready" and blocked.get("configured_instance") == {"status": "matched"}
            and blocked.get("operational_readiness", {}).get("status") == "ready"
            and blocked.get("run_audit") == {"status": "attention", "checked_runs": 3, "attention_runs": 2}
        ),
        "restored_trigger_lookup_preserved": trigger_found,
        "restored_dispatch_lookup_preserved": dispatch_found,
        "restored_recovery_state_preserved": _recovery_state(restored_control, restored_schedules) == before,
        "diagnostic_restore_left_source_unchanged": (
            _fixture_state_checksums(state_dir) == source_digest and _fixture_state_checksums(backup) == backup_digest
        ),
        "diagnostic_restore_did_not_replay": (
            (provider.primary_calls, provider.scheduled_primary_calls, provider.successor_calls) == (1, 1, 0)
        ),
    }


@contextmanager
def _isolated_restored_service(config_path, port, diagnostic):
    diagnostic_config = diagnostic.with_suffix(".json")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["runtime"]["state_dir"] = str(diagnostic)
    config["runtime"]["recurring_dispatch_enabled"] = False
    diagnostic_config.write_text(json.dumps(config), encoding="utf-8")
    diagnostic_config.chmod(0o600)
    process = _start_service(diagnostic_config)
    try:
        _wait_until_ready(port, process, timeout=5)
        yield diagnostic_config
        process.terminate()
        if process.wait(timeout=5) != 0:
            raise RuntimeError("isolated diagnostic service did not stop cleanly")
    finally:
        _close_process(process)


def _restored_lookups(port, token_file, trigger_args, expected_review, dispatch_id, scheduled_run_id):
    found = _cli_json(_run_cli(*trigger_args, "--find-run"))
    receipt = _run_cli(*trigger_args, "--receipt-only")
    dispatch = _cli_json(_run_cli(
        "service-recurring-dispatch-find-run", dispatch_id,
        "--service-url", f"http://127.0.0.1:{port}", "--auth-token-file", str(token_file),
    ))
    return (
        found == expected_review and receipt.returncode == 1 and not receipt.stdout
        and receipt.stderr.strip() == "trigger receipt cannot be confirmed",
        dispatch == {
            "schema_version": RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
            "dispatch_id": dispatch_id,
            "run": {**expected_review, "run_id": scheduled_run_id, "workflow_id": SCHEDULED_WORKFLOW},
        },
    )


def _offline_crash_audit(state_dir):
    result = _run_cli("audit-consistency", "--scan", "--storage", "sqlite", "--state-dir", str(state_dir))
    if result.returncode != 1 or result.stderr:
        raise RuntimeError("offline crash audit did not report attention")
    report = json.loads(result.stdout)
    summary = report["summary"]
    if (report["schema_version"] != RUN_AUDIT_SCAN_SCHEMA_VERSION or report["status"] != "attention"
            or report["window"]["stop_reason"] != "end" or report["window"]["started_from_cursor"]
            or summary["checked_runs"] != 3 or summary["attention_runs"] != 2
            or summary["missing_events"] <= 0 or summary["duplicate_events"] or summary["unexpected_events"]):
        raise RuntimeError("offline audit did not isolate the two crashed executions' missing evidence")
    return report


def _recovery_state(control, schedules):
    with closing(_run_database(control.state_dir)) as database:
        tickets = database.execute(
            "select run_id, owner_id, execution_id, status from run_executions order by run_id"
        ).fetchall()
    return {
        "runs": {run["run_id"]: control.get_run(run["run_id"]) for run in control.list_runs()},
        "audits": control.list_audit_events(),
        "dispatches": schedules.list_dispatches(CRASH_SCHEDULE),
        "trigger_claim": control.store.lookup_trigger_idempotency(CRASH_WORKFLOW, CRASH_VERSION, CRASH_KEY),
        "tickets": tickets,
    }


def _fixture_state_checksums(directory):
    # Only the small synthetic fixture is read in full. Empty WAL and shared
    # memory coordination sidecars do not contain durable evidence.
    names = ("runs.sqlite3", "scheduler.sqlite3", "control.sqlite3")
    paths = [directory / name for name in (*names, "state-layout.json")]
    wals = (directory / (name + "-wal") for name in names)
    paths.extend(path for path in wals if path.is_file() and path.stat().st_size)
    paths.extend(directory.glob("workflows/**/*.json"))
    if (directory / "manifest.json").is_file():
        paths.append(directory / "manifest.json")
    return {path.relative_to(directory): hashlib.sha256(path.read_bytes()).digest() for path in paths}


def _close_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()


def _cli_environment():
    environment = dict(os.environ)
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = str(SRC) + (
        os.pathsep + existing if existing else ""
    )
    return environment


def _cli_command(*args):
    return [sys.executable, "-m", "skill2workflow.cli", *args]


def _run_cli(*args):
    return subprocess.run(_cli_command(*args), cwd=str(ROOT), env=_cli_environment(),
                          capture_output=True, text=True, timeout=5)


def _cli_json(result):
    if result.returncode == 0 and not result.stderr:
        try:
            return json.loads(result.stdout)
        except ValueError:
            pass
    return None


def _start_service(config_path: Path):
    return subprocess.Popen(
        _cli_command("service", "--config", str(config_path)),
        cwd=str(ROOT),
        env=_cli_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_until_ready(port: int, process: subprocess.Popen, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = process.stderr.read().strip() if process.stderr else ""
            raise RuntimeError(f"service stopped before readiness: {detail}")
        try:
            payload = _request_json(f"http://127.0.0.1:{port}/readyz", timeout=1)
            if payload.get("status") == "ready":
                return
        except urllib.error.HTTPError as error:
            error.close()
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.05)
    raise RuntimeError("service readiness timed out")


def _active_run_id(state_dir: Path, workflow_id: str) -> str:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        runs = LocalControlPlane(state_dir, storage="sqlite").list_runs()
        active = [run for run in runs if run["status"] == "running" and run["workflow_id"] == workflow_id]
        if len(active) == 1:
            return str(active[0]["run_id"])
        time.sleep(0.02)
    raise RuntimeError("active run was not persisted")


def _request_json(url: str, timeout=2):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _request_text(url: str, token: str) -> str:
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        return response.read().decode("utf-8")


def _run_database(state_dir: Path):
    import sqlite3

    return sqlite3.connect(state_dir / "runs.sqlite3")


def _available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Provider:
    def __init__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                if self.path == "/primary":
                    owner.primary_calls += 1
                    owner.committed.set()
                    owner.release.wait(timeout=30)
                elif self.path == "/scheduled-primary":
                    owner.scheduled_primary_calls += 1
                    owner.scheduled_committed.set()
                    owner.release.wait(timeout=30)
                elif self.path == "/successor":
                    owner.successor_calls += 1
                body = b'{"status":"ok"}'
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format, *args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.committed = threading.Event()
        self.scheduled_committed = threading.Event()
        self.release = threading.Event()
        self.primary_calls = 0
        self.scheduled_primary_calls = 0
        self.successor_calls = 0

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _crash_workflow(provider_url: str, *, scheduled=False):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": SCHEDULED_WORKFLOW if scheduled else CRASH_WORKFLOW,
            "name": "Crash recovery",
            "version": CRASH_VERSION,
            "status": "draft",
        },
        "entry": "primary",
        "nodes": [
            {
                "id": "primary",
                "type": "tool_call",
                "title": "Primary side effect",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": provider_url + ("/scheduled-primary" if scheduled else "/primary"),
                        "body": {"operation": "primary"},
                        "timeout_ms": 30000,
                    },
                },
                "on_success": "successor",
                "on_failure": "failure",
            },
            {
                "id": "successor",
                "type": "tool_call",
                "title": "Successor",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": provider_url + "/successor",
                        "body": {"operation": "successor"},
                        "timeout_ms": 2000,
                    },
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "end", "type": "end", "title": "Done"},
            {"id": "failure", "type": "failure", "title": "Failed"},
        ],
        "edges": [
            {"id": "edge_primary_successor", "from": "primary", "to": "successor", "label": "next"},
            {"id": "edge_primary_failure", "from": "primary", "to": "failure", "label": "failure"},
            {"id": "edge_successor_end", "from": "successor", "to": "end", "label": "next"},
            {"id": "edge_successor_failure", "from": "successor", "to": "failure", "label": "failure"},
        ],
    }


def _waiting_workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_crash_waiting",
            "name": "Preserved waiting run",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "review",
        "nodes": [
            {
                "id": "review",
                "type": "human_gate",
                "title": "Review",
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "end", "type": "end", "title": "Done"},
            {"id": "failure", "type": "failure", "title": "Failed"},
        ],
        "edges": [
            {"id": "edge_review_end", "from": "review", "to": "end", "label": "next"},
            {"id": "edge_review_failure", "from": "review", "to": "failure", "label": "failure"},
        ],
    }


if __name__ == "__main__":
    raise SystemExit(main())
