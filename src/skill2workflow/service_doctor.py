"""Read-only operational readiness diagnostics for the self-hosted service."""

from __future__ import annotations

import sqlite3
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Dict, List

from .credentials import DirectoryCredentialProvider
from .operational_readiness import _workspace_directory_identity
from .service import (
    FileBearerTokenAuthenticator,
    ServiceConfig,
    _http_server,
    _require_private_directory,
    load_service_config,
    validate_service_state_environment,
)
from .state_layout import EMPTY_STATE_LAYOUT


SERVICE_DOCTOR_RESULT_SCHEMA_VERSION = (
    "skill2workflow-service-doctor-result-0.1.0"
)
_CHECK_IDS = ("config", "auth", "credentials", "state", "bind")
_CHECK_LABELS = {
    "config": "Configuration",
    "auth": "Ingress token file",
    "credentials": "Connector credential directory",
    "state": "SQLite state",
    "bind": "Loopback listener",
}
_FAILURE_GUIDANCE = {
    ("config", "invalid"): "Check the supplied configuration against the service configuration guide.",
    ("auth", "unavailable"): "Check that the configured ingress token file exists and is readable by the service user.",
    ("credentials", "unavailable"): "Restore the configured credential directory and check access for the service user.",
    ("state", "invalid"): (
        "Check state layout and integrity. For WAL state, use sqlite-lock-probe --wal-read "
        "to check the interpreter. Follow the backup or upgrade guide; do not delete state to retry."
    ),
    ("bind", "address_unavailable"): (
        "Check the configured loopback port or choose another one. "
        "If the service is already running, use service-go-live-check instead."
    ),
}
_COMMON_GUIDANCE = {
    "unsafe_permissions": "Restrict the file or directory to its owner and check the service user.",
    "unsafe_path": "Use the documented regular file or directory, not a symbolic link.",
    "oversized": "Check the documented size limit without displaying the token.",
}


def diagnose_service(
    config_path: Path,
    *,
    check_bind: bool = True,
) -> Dict[str, object]:
    """Return a fixed, secret-free startup report without mutating the workspace."""
    report, _, _ = _diagnose_service_with_config(config_path, check_bind=check_bind)
    return report


def _diagnose_service_with_config(config_path: Path, *, check_bind: bool, bind_workspace: bool = False):
    """Retain the parsed config and, on request, the checked state directory identity."""
    try:
        config = load_service_config(config_path)
    except (OSError, ValueError):
        return _result(
            [_check("config", "failed", "invalid")]
            + [_check(check_id, "skipped", "blocked_by_config") for check_id in _CHECK_IDS[1:]]
        ), None, None

    checks = [_check("config", "passed", "valid")]
    auth, tenants = _auth_check(config)
    checks.append(auth)
    checks.append(_first_failure(_credential_check, [config, *tenants]))
    state, identity = _checked_state(config, bind_workspace=bind_workspace)
    if tenants and state["status"] == "passed":
        tenant_state = _first_failure(_state_check, tenants)
        if tenant_state["status"] == "failed":
            state, identity = tenant_state, None
    checks.append(state)
    if check_bind:
        checks.append(_bind_check(config))
    else:
        checks.append(_check("bind", "skipped", "running_service"))
    return _result(checks, allow_running_bind_skip=not check_bind), config, identity


def _checked_state(config: ServiceConfig, *, bind_workspace: bool):
    if not bind_workspace:
        return _state_check(config), None
    try:
        before = _workspace_directory_identity(config.state_dir)
        check = _state_check(config)
        if check["status"] != "passed":
            return check, None
        if _workspace_directory_identity(config.state_dir) == before:
            return check, before
    except (ValueError, OSError):
        pass
    return _check("state", "failed", "invalid"), None


def _first_failure(check, configs):
    for config in configs:
        result = check(config)
        if result["status"] == "failed":
            break
    return result


def _auth_check(config):
    try:
        authenticator = FileBearerTokenAuthenticator(config.auth_token_file)
        tenants = []
        if config.access_file:
            from .api.auth import AccessRegistry
            access = AccessRegistry.from_config(config, authenticator).config
            tenants = [workspace.service_config(config, name) for name, workspace in access.workspaces.items()]
        return _check("auth", "passed", "ready"), tenants
    except (OSError, ValueError) as error:
        return _check("auth", "failed", _failure_code(error)), []


def _credential_check(config: ServiceConfig) -> Dict[str, str]:
    try:
        _require_private_directory(
            config.credential_dir,
            "service credential directory",
        )
        DirectoryCredentialProvider(config.credential_dir)
        if config.adapters_file:
            from .adapters.native import load_profiles
            from .connectors import ConnectorRuntime
            ConnectorRuntime(profiles=load_profiles(config.adapters_file), http_allowed_origins=config.http_allowed_origins)
        if config.notifications_file:
            from .api.notifications import load_sinks
            load_sinks(config.notifications_file, config.http_allowed_origins)
        return _check("credentials", "passed", "ready")
    except (OSError, ValueError) as error:
        return _check("credentials", "failed", _failure_code(error))


def _state_check(config: ServiceConfig) -> Dict[str, str]:
    try:
        layout = validate_service_state_environment(config)
        code = "initializable" if layout == EMPTY_STATE_LAYOUT else "ready"
        return _check("state", "passed", code)
    except (OSError, sqlite3.Error, ValueError) as error:
        return _check("state", "failed", _failure_code(error, default="invalid"))


def _bind_check(config: ServiceConfig) -> Dict[str, str]:
    try:
        # Use the actual bind and listen behavior, including loopback alias
        # handling and socket reuse, without serving or creating runtime state.
        with _http_server(config.host, config.port, BaseHTTPRequestHandler):
            pass
    except OSError:
        return _check("bind", "failed", "address_unavailable")
    return _check(
        "bind",
        "passed",
        "ephemeral_available" if config.port == 0 else "address_available",
    )


def render_service_doctor_text(result: Dict[str, object]) -> str:
    """Explain the fixed check results without inspecting config or error details."""
    heading = "READY" if result["status"] == "ready" else "NOT READY"
    lines = [f"Service pre-start checks: {heading}"]
    badges = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}
    for check in result["checks"]:
        check_id, status, code = check["id"], check["status"], check["code"]
        lines.append(f"{badges[status]}  {_CHECK_LABELS[check_id]} [{code}]")
        if status == "failed":
            guidance = _FAILURE_GUIDANCE.get((check_id, code)) or _COMMON_GUIDANCE.get(code)
            if guidance:
                lines.append(f"      {guidance}")
        elif code == "initializable":
            lines.append("      The service can initialize this state on its first start.")
    lines.append("No service was started. The listener check does not reserve the port.")
    return "\n".join(lines) + "\n"


def _failure_code(error: Exception, default: str = "unavailable") -> str:
    message = str(error)
    if "group or others" in message:
        return "unsafe_permissions"
    if "non-symlink" in message or "symbolic link" in message:
        return "unsafe_path"
    if "size limit" in message:
        return "oversized"
    return default


def _check(check_id: str, status: str, code: str) -> Dict[str, str]:
    return {"id": check_id, "status": status, "code": code}


def _result(
    checks: List[Dict[str, str]],
    *,
    allow_running_bind_skip: bool = False,
) -> Dict[str, object]:
    ready = all(
        check["status"] == "passed"
        or (
            allow_running_bind_skip
            and check["id"] == "bind"
            and check["status"] == "skipped"
            and check["code"] == "running_service"
        )
        for check in checks
    )
    return {
        "schema_version": SERVICE_DOCTOR_RESULT_SCHEMA_VERSION,
        "status": "ready" if ready else "not_ready",
        "checks": checks,
    }
