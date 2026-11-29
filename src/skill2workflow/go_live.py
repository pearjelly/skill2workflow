"""Read-only single-instance deployment gate composed from existing controls."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from .lark_tenant_credential_check import check_lark_tenant_credential
from .run_audit_scan import scan_live_run_audit
from .service_client import (
    RecurringDispatchEnabled, ServiceActionError, fetch_operational_readiness, fetch_service_probe,
    fetch_workspace_operational_readiness,
)
from .service_doctor import _CHECK_LABELS, _diagnose_service_with_config, diagnose_service


GO_LIVE_CHECK_SCHEMA_VERSION = "skill2workflow-go-live-check-0.1.0"

_STAGE_BADGES = {
    "ready": "PASS", "matched": "PASS", "clean": "PASS", "not_ready": "FAIL", "attention": "FAIL", "incomplete": "FAIL",
    "mismatch": "FAIL", "port_not_configured": "FAIL", "not_checked": "SKIP",
    "unavailable": "UNAVAILABLE", "held": "PASS", "enabled": "FAIL", "not_configured": "FAIL",
}
_FEISHU_GUIDANCE = {
    "invalid_config": "Review the approved Feishu China credential configuration.",
    "not_configured": "A Feishu China credential is not configured for this deployment.",
    "credential_unavailable": "Check the approved App ID and private App Secret file, and Feishu China access.",
}
_PROBE_GUIDANCE = {
    "not_ready": "The service responded but is not ready. Check its supervisor logs and scheduler lease.",
    "unavailable": "Check the configured listener, service address, and health/readiness routes.",
}
_WORKSPACE_GUIDANCE = {
    "port_not_configured": "Use a nonzero loopback port in the service configuration before checking this instance.",
    "mismatch": "The running service did not confirm the state directory checked by Doctor. "
                "Verify the listener and workspace; stop the service before replacing state.",
    "unavailable": "Check that the current client and service both support the configured-instance check.",
}
_OPERATIONAL_GUIDANCE = {
    "service_not_ready": "Service readiness changed or is no longer confirmed. Rerun service-probe and check the logs.",
    "state_layout_not_current": "Review the state layout with state-upgrade-plan; do not edit the layout marker.",
    "workflow_artifacts_attention": "Run service-workflow-artifacts and review the published artifact mismatches.",
    "workflow_artifacts_unavailable": "Check state and published artifact access, then rerun service-workflow-artifacts.",
    "audit_integrity_not_valid": "Review service-audit-integrity and the recovery guide before proceeding.",
    "audit_integrity_unavailable": "Check access to the audit state and rerun service-audit-integrity.",
    "offline_backup_unavailable": "Review service-backup-readiness before attempting a backup.",
}


def assess_go_live(
    config_path: Path,
    service_url: Optional[str] = None,
    auth_token_file: Optional[Path] = None,
    *,
    verify_lark_tenant_credential: bool = False,
    configured_instance: bool = False,
    require_clean_run_audit: bool = False,
    require_recurring_dispatch_held: bool = False,
) -> Dict[str, object]:
    """Compose local and remote readiness without mutation or error disclosure.

    The token-bearing operational read is deliberately skipped unless local
    Doctor checks and the unauthenticated probe have already reported ready.
    An approved Feishu China credential can be checked only when the caller
    explicitly opts in; it runs after the local Doctor and before any service
    or ingress-token access. A required run audit is checked only after a
    ready operational report for the exact configured local workspace.
    """

    if require_clean_run_audit and not configured_instance:
        raise ValueError("a required run audit needs configured-instance mode")
    if require_recurring_dispatch_held and not configured_instance:
        raise ValueError("a required recurring dispatch hold needs configured-instance mode")
    if configured_instance:
        if service_url is not None or auth_token_file is not None:
            raise ValueError("configured-instance mode derives its own address and token file")
        doctor, config, workspace_identity = _diagnose_service_with_config(
            config_path, check_bind=False, bind_workspace=True,
        )
    else:
        if service_url is None or auth_token_file is None:
            raise ValueError("explicit go-live mode requires a service URL and token file")
        doctor = diagnose_service(config_path, check_bind=False)
    local = {
        "status": doctor["status"],
        "check_count": len(doctor["checks"]),
        "failed_check_ids": [
            check["id"]
            for check in doctor["checks"]
            if check["status"] == "failed"
        ],
        "skipped_check_ids": [
            check["id"]
            for check in doctor["checks"]
            if check["status"] == "skipped"
        ],
    }
    instance = {"status": "not_checked"} if configured_instance else None
    lark_tenant_credential = None
    run_audit = _run_audit_not_observed("not_checked") if require_clean_run_audit else None
    recurring_dispatch = {"status": "not_checked"} if require_recurring_dispatch_held else None

    def finish(status, probe, operational):
        return _result(
            status, local, probe, operational, lark_tenant_credential=lark_tenant_credential,
            configured_instance=instance, run_audit=run_audit, recurring_dispatch=recurring_dispatch,
        )

    if doctor["status"] != "ready":
        if verify_lark_tenant_credential:
            lark_tenant_credential = _lark_tenant_credential_not_checked("blocked_by_local_doctor")
        return finish("not_ready", _probe_not_checked(), _operational_not_checked())

    if configured_instance:
        if config.port == 0:
            instance["status"] = "port_not_configured"
            if verify_lark_tenant_credential:
                lark_tenant_credential = _lark_tenant_credential_not_checked("blocked_by_configured_instance")
            return finish("not_ready", _probe_not_checked(), _operational_not_checked())
        service_url = config.loopback_origin()
        auth_token_file = config.auth_token_file
        if require_recurring_dispatch_held and config.recurring_dispatch_enabled:
            recurring_dispatch["status"] = "not_configured"
            return finish("not_ready", _probe_not_checked(), _operational_not_checked())

    if verify_lark_tenant_credential:
        lark_tenant_credential = _summarize_lark_tenant_credential(
            check_lark_tenant_credential(config_path)
        )
        if lark_tenant_credential["status"] != "ready":
            return finish("not_ready", _probe_not_checked(), _operational_not_checked())

    try:
        probe = fetch_service_probe(service_url)
    except Exception:
        return finish("unavailable", _probe_unavailable(), _operational_not_checked())

    probe_summary = {
        "status": probe["status"],
        "health": probe["health"]["status"],
        "readiness": probe["readiness"]["status"],
    }
    if probe["status"] != "ready":
        return finish("not_ready", probe_summary, _operational_not_checked())

    try:
        if configured_instance:
            operational = fetch_workspace_operational_readiness(
                service_url, auth_token_file, config.state_dir, expected_identity=workspace_identity,
                **({"require_recurring_dispatch_held": True} if require_recurring_dispatch_held else {}),
            )
            instance["status"] = "matched"
            if recurring_dispatch is not None:
                recurring_dispatch["status"] = "held"
        else:
            operational = fetch_operational_readiness(service_url, auth_token_file)
    except Exception as error:
        if require_recurring_dispatch_held and isinstance(error, RecurringDispatchEnabled):
            instance["status"] = "matched"
            recurring_dispatch["status"] = "enabled"
            return finish("not_ready", probe_summary, _operational_not_checked())
        if recurring_dispatch is not None:
            recurring_dispatch["status"] = "unavailable"
        if configured_instance:
            if isinstance(error, ServiceActionError) and error.status_code == 412:
                instance["status"] = "mismatch"
                return finish("not_ready", probe_summary, _operational_not_checked())
            instance["status"] = "unavailable"
        return finish("unavailable", probe_summary, _operational_unavailable())

    operational_summary = {
        "status": operational["status"],
        "blocking_reasons": list(operational["blocking_reasons"]),
        "operator_notes": list(operational["operator_notes"]),
    }
    if operational["status"] != "ready":
        return finish("not_ready", probe_summary, operational_summary)
    if require_clean_run_audit:
        try:
            run_audit = scan_live_run_audit(config.state_dir, expected_identity=workspace_identity)
        except Exception:
            run_audit = _run_audit_not_observed("unavailable")
            return finish("unavailable", probe_summary, operational_summary)
        if run_audit["status"] != "clean":
            return finish("not_ready", probe_summary, operational_summary)
    return finish("ready", probe_summary, operational_summary)


def render_go_live_text(result: Dict[str, object]) -> str:
    """Show fixed next steps from the existing report without echoing its values."""
    heading = {"ready": "READY", "not_ready": "BLOCKED", "unavailable": "UNAVAILABLE"}
    lines = [f"Go-live: {heading.get(result.get('status'), 'UNAVAILABLE')}"]

    def stage(label, report, guidance=None):
        status = report.get("status")
        lines.append(f"{_STAGE_BADGES.get(status, 'UNAVAILABLE')}  {label}")
        if guidance and status in guidance:
            lines.append(f"  {guidance[status]}")
        return status

    doctor = result["local_doctor"]
    if stage("Local Doctor", doctor) == "not_ready":
        failed = doctor.get("failed_check_ids", ())
        names = [label for check, label in _CHECK_LABELS.items() if check in failed]
        if names:
            lines.append(f"  Check: {', '.join(names)}.")
        lines.append("  Run service-doctor --format text for this configuration and review the failed checks.")

    if "lark_tenant_credential" in result:
        credential = result["lark_tenant_credential"]
        if stage("Feishu credential", credential) == "not_ready":
            lines.append("  " + _FEISHU_GUIDANCE.get(credential.get("reason"),
                                                      "Review the configured Feishu China credential."))

    stage("Service probe", result["service_probe"], _PROBE_GUIDANCE)
    if "configured_instance" in result:
        stage("Configured workspace", result["configured_instance"], _WORKSPACE_GUIDANCE)
    if "recurring_dispatch" in result:
        stage("Recurring dispatch hold", result["recurring_dispatch"], {
            "held": "This process has recurring dispatch held. Manual actions and deadline recovery remain active.",
            "not_configured": "Set runtime.recurring_dispatch_enabled to false before starting the isolated service.",
            "enabled": "The running process still enables recurring dispatch. Keep traffic isolated and restart with the held configuration.",
            "unavailable": "The running process did not confirm the hold. Check the service version and workspace; do not assume it is paused.",
        })

    operational = result["operational_readiness"]
    status = stage("Operational readiness", operational, {
        "unavailable": "Check the ingress token file, service version, and protected readiness route.",
    })
    if status == "attention":
        reasons = operational.get("blocking_reasons", ())
        guidance = [message for code, message in _OPERATIONAL_GUIDANCE.items() if code in reasons]
        lines.extend(f"  {message}" for message in (guidance or ["Review the protected readiness report."]))
    if "offline_backup_requires_stop" in operational.get("operator_notes", ()):
        lines.append("NOTE  Stop the service before making an offline backup.")
    if "run_audit" in result:
        stage("Run audit coverage", result["run_audit"], {
            "attention": "Review run audit differences before returning traffic. Do not replay work from the scan result.",
            "incomplete": "Coverage exceeded the live check limit. Keep traffic off and review a stopped copy with audit-consistency --scan.",
            "unavailable": "Check the configured SQLite state and keep traffic off. Retry only on a stable workspace.",
        })
    if "configured_instance" not in result:
        lines.append("NOTE  The local configuration and service address are checked independently; no workspace match is verified.")
    return "\n".join(lines) + "\n"


def _result(status, local, probe, operational, *, lark_tenant_credential=None, configured_instance=None,
            run_audit=None, recurring_dispatch=None):
    result = {
        "schema_version": GO_LIVE_CHECK_SCHEMA_VERSION,
        "status": status,
        "local_doctor": local,
        "service_probe": probe,
        "operational_readiness": operational,
    }
    if lark_tenant_credential is not None:
        result["lark_tenant_credential"] = lark_tenant_credential
    if configured_instance is not None:
        result["configured_instance"] = configured_instance
    if run_audit is not None:
        result["run_audit"] = run_audit
    if recurring_dispatch is not None:
        result["recurring_dispatch"] = recurring_dispatch
    return result


def _lark_tenant_credential_not_checked(reason):
    return {
        "status": "not_checked",
        "provider": "lark_tenant_access_token",
        "reason": reason,
    }


def _summarize_lark_tenant_credential(result):
    """Keep the opt-in provider result fixed and value-free at this boundary."""

    if not isinstance(result, dict):
        return {
            "status": "not_ready",
            "provider": "lark_tenant_access_token",
            "reason": "credential_unavailable",
        }
    status = result.get("status")
    reason = result.get("reason")
    if (status, reason) not in {
        ("ready", "validated"),
        ("not_ready", "invalid_config"),
        ("not_ready", "not_configured"),
        ("not_ready", "credential_unavailable"),
    }:
        return {
            "status": "not_ready",
            "provider": "lark_tenant_access_token",
            "reason": "credential_unavailable",
        }
    return {
        "status": status,
        "provider": "lark_tenant_access_token",
        "reason": reason,
    }


def _probe_not_checked():
    return {"status": "not_checked", "health": "not_checked", "readiness": "not_checked"}


def _probe_unavailable():
    return {"status": "unavailable", "health": "unavailable", "readiness": "unavailable"}


def _operational_not_checked():
    return {"status": "not_checked", "blocking_reasons": [], "operator_notes": []}


def _operational_unavailable():
    return {"status": "unavailable", "blocking_reasons": [], "operator_notes": []}


def _run_audit_not_observed(status):
    return {"status": status, "checked_runs": None, "attention_runs": None}
