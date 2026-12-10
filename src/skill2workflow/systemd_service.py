"""Generate one least-privilege systemd unit for a self-hosted service."""

from __future__ import annotations

import re
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Optional

from ._atomic_publish import publish_new_file, staged_file
from .security.safe_io import regular_file_info
from .service import ServiceConfig, _read_service_config_payload, parse_service_config


SYSTEMD_SERVICE_UNIT_RESULT_SCHEMA_VERSION = (
    "skill2workflow-systemd-service-unit-result-0.1.0"
)
_IDENTITY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}\Z")
_UNIT_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.service\Z")
_UNSAFE_UNIT_ARGUMENT_CHARACTERS = {"\x00", "\r", "\n", "\t", " ", '"', "'", "\\", "$", "%"}


def write_systemd_service_unit(
    config_path: Path,
    output_path: Path,
    *,
    service_user: str,
    executable: Path,
    service_group: Optional[str] = None,
) -> Dict[str, str]:
    """Write a non-overwriting hardened systemd unit for one service workspace.

    The caller remains responsible for placing the unit under systemd, selecting
    an existing OS identity, and explicitly enabling it.  This function neither
    runs systemctl nor reads a credential value.
    """

    config_file, payload = _read_private_service_config(config_path)
    config = parse_service_config(payload)
    unit_file = _new_unit_file(output_path)
    user = _identity(service_user, "service user")
    group = _identity(service_group or user, "service group")
    command = _regular_executable(executable)
    writable, protected = _unit_paths(config_file, config, command)
    rendered = _render_unit(
        unit_name=unit_file.name,
        config_file=config_file,
        writable=writable, protected=protected,
        service_user=user,
        service_group=group,
        executable=command,
    )
    _write_new_unit(unit_file, rendered)
    return {
        "schema_version": SYSTEMD_SERVICE_UNIT_RESULT_SCHEMA_VERSION,
        "status": "written",
        "unit_name": unit_file.name,
        "unit_file": str(unit_file),
        "service_user": user,
        "service_group": group,
        "config_file": str(config_file),
        "state_dir": str(writable[0]),
    }


@contextmanager
def _checked_parent(path: Path, label: str, *, unavailable=None):
    """Resolve aliases above the leaf before the caller checks the named object."""
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    try:
        if candidate.name == "..":
            # Let the filesystem handle directory traversal through a final '..'.
            yield candidate.resolve(strict=True)
        else:
            yield candidate.parent.resolve(strict=True) / candidate.name
    except (OSError, RuntimeError) as error:
        raise ValueError(unavailable or f"{label} is unavailable") from error


def _private_regular_file(path: Path, label: str) -> Path:
    with _checked_parent(path, label) as candidate:
        regular_file_info(candidate, label, owner_only=True)
        return candidate


def _read_private_service_config(path: Path):
    """Keep the systemd path and permissions policy on the shared reader."""
    with _checked_parent(path, "service config") as candidate:
        return candidate, _read_service_config_payload(candidate, owner_only=True)


def _new_unit_file(path: Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError("systemd unit output must be an absolute path")
    if not _UNIT_NAME_PATTERN.fullmatch(candidate.name):
        raise ValueError("systemd unit output name must end with .service")
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError as error:
        raise ValueError("systemd unit output parent is unavailable") from error
    if not parent.is_dir():
        raise ValueError("systemd unit output parent must be a directory")
    output = parent / candidate.name
    try:
        output.lstat()
    except FileNotFoundError:
        return output
    except OSError as error:
        raise ValueError("systemd unit output is unavailable") from error
    raise ValueError("systemd unit output must not already exist")


def _private_directory(path: Path, label: str) -> Path:
    with _checked_parent(path, label) as candidate:
        mode = candidate.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise ValueError(f"{label} must be a directory and not a symbolic link")
        if mode & 0o077:
            raise ValueError(f"{label} must not be accessible by group or others")
        return candidate


def _identity(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENTITY_PATTERN.fullmatch(value):
        raise ValueError(f"{label} must be a simple POSIX account name")
    return value


def _regular_executable(path: Path) -> Path:
    invalid = "service executable must be a regular executable file"
    with _checked_parent(path, "service executable", unavailable=invalid) as candidate:
        mode = candidate.lstat().st_mode
        if not stat.S_ISREG(mode) or not mode & 0o111:
            raise ValueError(invalid)
        return candidate


def _unit_paths(config_file: Path, config: ServiceConfig, executable: Path):
    if config.port == 0:
        raise ValueError("service config port must be nonzero for a supervised service")
    writable = [_private_directory(config.state_dir, "service state directory")]
    protected = [("service config", config_file), ("service auth token", _private_regular_file(config.auth_token_file, "service auth token")),
                 ("service credential directory", _private_directory(config.credential_dir, "service credential directory"))]
    if config.backup_parent_dir:
        protected.append(("service backup parent directory", _private_directory(config.backup_parent_dir, "service backup parent directory")))
    files = [config.access_file, config.adapters_file, config.notifications_file, config.postgres_dsn_file]
    if config.access_file:
        from .api.auth import Access, private_json
        policy = Access.model_validate(private_json(config.access_file))
        for workspace in policy.workspaces.values():
            writable.append(_private_directory(workspace.state_dir, "tenant state directory"))
            protected.append(("tenant credential directory", _private_directory(workspace.credential_dir, "tenant credential directory")))
            files.extend([workspace.adapters_file, workspace.notifications_file])
        files.extend(key.token_file for key in policy.keys)
        if policy.oidc:
            files.append(policy.oidc.jwks_file)
    protected.extend(("service private configuration", _private_regular_file(path, "service private configuration"))
                     for path in files if path)
    for i, state in enumerate(writable):
        _unit_argument("service state directory", state)
        if any(_paths_overlap(state, peer) for peer in writable[:i]):
            raise ValueError("tenant state directories must be disjoint")
        for label, path in [*protected, ("service executable", executable)]:
            _unit_argument(label, path)
            if _paths_overlap(state, path):
                raise ValueError(f"{label} must not overlap the writable service state directory")
    return writable, [path for _, path in protected]


def _unit_argument(label: str, path: Path) -> str:
    value = str(path)
    if not Path(value).is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    if any(character in _UNSAFE_UNIT_ARGUMENT_CHARACTERS for character in value):
        raise ValueError(f"{label} contains characters unsafe for a systemd unit")
    return value


def _paths_overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _render_unit(
    *,
    unit_name: str,
    config_file: Path,
    writable: list[Path],
    protected: list[Path],
    service_user: str,
    service_group: str,
    executable: Path,
) -> str:
    """Return a deterministic unit with no credential values or environment."""

    config_value = _unit_argument("service config", config_file)
    executable_value = _unit_argument("service executable", executable)
    return "\n".join(
        (
            "[Unit]",
            f"Description=skill2workflow self-hosted service ({unit_name})",
            "Documentation=https://github.com/pearjelly/skill2workflow/tree/main/docs",
            "After=network-online.target",
            "Wants=network-online.target",
            "StartLimitIntervalSec=60",
            "StartLimitBurst=3",
            "",
            "[Service]",
            "Type=simple",
            f"User={service_user}",
            f"Group={service_group}",
            "UMask=0077",
            "WorkingDirectory=/",
            f"ExecStart={executable_value} service --config {config_value}",
            "StandardOutput=journal",
            "StandardError=journal",
            "Restart=on-failure",
            "RestartSec=5s",
            "TimeoutStartSec=60s",
            "TimeoutStopSec=60s",
            "KillSignal=SIGTERM",
            "SendSIGKILL=no",
            "NoNewPrivileges=yes",
            "PrivateTmp=yes",
            "PrivateDevices=yes",
            "ProtectSystem=strict",
            "ProtectHome=read-only",
            "ProtectControlGroups=yes",
            "ProtectKernelTunables=yes",
            "ProtectKernelModules=yes",
            "ProtectKernelLogs=yes",
            "ProtectClock=yes",
            "ProtectHostname=yes",
            "LockPersonality=yes",
            "MemoryDenyWriteExecute=yes",
            "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
            "RestrictNamespaces=yes",
            "RestrictRealtime=yes",
            "SystemCallArchitectures=native",
            "CapabilityBoundingSet=",
            "AmbientCapabilities=",
            "ReadWritePaths=" + " ".join(map(str, writable)),
            "ReadOnlyPaths=" + " ".join(map(str, protected)),
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )


def _write_new_unit(path: Path, content: str) -> None:
    try:
        with staged_file(path, content.encode("utf-8"), mode=0o644) as staged:
            publish_new_file(staged, path)
    except FileExistsError as error:
        raise ValueError("systemd unit output must not already exist") from error
    except OSError as error:
        raise ValueError("systemd unit output could not be created") from error
