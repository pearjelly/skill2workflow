"""Secure first-run workspace initialization for the self-hosted service."""

from __future__ import annotations

import errno
import json
import os
import secrets
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from .connectors import normalize_http_allowed_origins
from .credentials import validate_lark_tenant_access_token_config
from .service import MAX_AUTH_TOKEN_BYTES, SERVICE_SCHEMA_VERSION, read_service_bearer_token


SERVICE_BOOTSTRAP_RESULT_SCHEMA_VERSION = (
    "skill2workflow-service-bootstrap-result-0.1.0"
)
SERVICE_TOKEN_ROTATION_RESULT_SCHEMA_VERSION = (
    "skill2workflow-service-token-rotation-result-0.1.0"
)
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_TOKEN_ROTATION_DIR_FD = (
    {os.open, os.rename, os.stat, os.unlink} <= os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)


def validate_service_workspace_location(
    root: Path, *, host: str = "127.0.0.1", port: int = 8080
) -> Path:
    """Check bootstrap location/configuration without reserving or creating it."""
    requested_root = Path(root)
    if not requested_root.is_absolute():
        raise ValueError("service bootstrap root must be an absolute path")
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("service bootstrap host must be an explicit loopback address")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("service bootstrap port must be an integer from 0 through 65535")
    if requested_root.exists() or requested_root.is_symlink():
        raise ValueError("service bootstrap root must not already exist")
    try:
        parent = requested_root.parent.resolve(strict=True)
    except OSError as error:
        raise ValueError("service bootstrap root parent must already exist") from error
    if not parent.is_dir():
        raise ValueError("service bootstrap root parent must be a directory")
    workspace = parent / requested_root.name
    if workspace.exists() or workspace.is_symlink():
        raise ValueError("service bootstrap root must not already exist")
    return workspace


def initialize_service_workspace(
    root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    token_factory: Optional[Callable[[], str]] = None,
    http_allowed_origins: object = None,
    lark_app_id: Optional[str] = None,
    lark_app_secret_handle: Optional[str] = None,
) -> Dict[str, object]:
    """Create one complete, non-overwriting, owner-only service workspace."""
    with _provision_service_workspace(
        root, host=host, port=port, token_factory=token_factory,
        http_allowed_origins=http_allowed_origins, lark_app_id=lark_app_id,
        lark_app_secret_handle=lark_app_secret_handle,
    ) as (result, _verify_workspace):
        return result


@contextmanager
def _provision_service_workspace(
    root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    token_factory: Optional[Callable[[], str]] = None,
    http_allowed_origins: object = None,
    lark_app_id: Optional[str] = None,
    lark_app_secret_handle: Optional[str] = None,
):
    """Hold one workspace identity until all first-run provisioning succeeds."""
    normalized_http_allowed_origins = normalize_http_allowed_origins(
        http_allowed_origins,
        label="service bootstrap http_allowed_origins",
    )
    if (lark_app_id is None) != (lark_app_secret_handle is None):
        raise ValueError(
            "service bootstrap lark_app_id and lark_app_secret_handle must be provided together"
        )
    lark_tenant_access_token = None
    if lark_app_id is not None:
        lark_tenant_access_token = validate_lark_tenant_access_token_config(
            handle="lark_bot_access_token",
            app_id=lark_app_id,
            app_secret_handle=lark_app_secret_handle,
        )
    workspace = validate_service_workspace_location(root, host=host, port=port)

    token = (token_factory or _new_ingress_token)()
    _validate_token(token)

    created = False
    workspace_fd = None
    pin_matches = False
    try:
        workspace.mkdir(mode=0o700)
        created = True
        identity = _workspace_path_identity(workspace)
        workspace_fd = _pin_workspace(workspace)
        if workspace_fd is not None:
            opened = os.fstat(workspace_fd)
            if (opened.st_dev, opened.st_ino) != identity:
                raise OSError("service workspace changed during initialization")
            pin_matches = True

        def verify_workspace() -> None:
            if _workspace_path_identity(workspace) != identity:
                raise OSError("service workspace changed during initialization")

        verify_workspace()
        _owner_only_directory(workspace)
        config_dir = _private_directory(workspace / "config")
        state_dir = _private_directory(workspace / "state")
        backup_parent_dir = _private_directory(workspace / "backups")
        secrets_dir = _private_directory(workspace / "secrets")
        credential_dir = _private_directory(secrets_dir / "connectors")
        token_file = secrets_dir / "ingress-token"
        _write_private_file(token_file, token + "\n")

        config_file = config_dir / "service.json"
        runtime = {
            "state_dir": str(state_dir),
            "storage": "sqlite",
            "backup_parent_dir": str(backup_parent_dir),
        }
        if normalized_http_allowed_origins is not None:
            runtime["http_allowed_origins"] = list(normalized_http_allowed_origins)
        credentials = {
            "provider": "directory",
            "directory": str(credential_dir),
        }
        if lark_tenant_access_token is not None:
            credentials["lark_tenant_access_token"] = lark_tenant_access_token
        config = {
            "schema_version": SERVICE_SCHEMA_VERSION,
            "service": {"host": host, "port": port},
            "runtime": runtime,
            "auth": {
                "provider": "bearer_token_file",
                "token_file": str(token_file),
            },
            "credentials": credentials,
        }
        temporary_config = config_dir / f".service.json.tmp-{secrets.token_hex(8)}"
        _write_private_file(
            temporary_config,
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        )
        os.replace(temporary_config, config_file)
        os.chmod(config_file, 0o600)
        verify_workspace()
        yield ({
            "schema_version": SERVICE_BOOTSTRAP_RESULT_SCHEMA_VERSION,
            "status": "initialized",
            "root": str(workspace),
            "config_file": str(config_file),
            "state_dir": str(state_dir),
            "backup_directory": str(backup_parent_dir),
            "token_file": str(token_file),
            "credential_directory": str(credential_dir),
        }, verify_workspace)
        verify_workspace()
    except BaseException as error:
        if created and not _cleanup_workspace(workspace, workspace_fd if pin_matches else None):
            _mark_cleanup_unconfirmed(error)
        raise
    finally:
        if workspace_fd is not None:
            os.close(workspace_fd)


def _workspace_path_identity(path: Path) -> Tuple[int, int]:
    current = path.lstat()
    if not stat.S_ISDIR(current.st_mode):
        raise OSError("service workspace is not a directory")
    return current.st_dev, current.st_ino


def _pin_workspace(path: Path) -> Optional[int]:
    """Hold a no-follow directory descriptor for best-effort failure cleanup."""
    if not (hasattr(os, 'O_DIRECTORY') and hasattr(os, 'O_NOFOLLOW')
            and getattr(shutil.rmtree, 'avoids_symlink_attacks', False)):
        return None
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        opened = os.fstat(descriptor)
        current = path.lstat()
        if not stat.S_ISDIR(opened.st_mode) or not stat.S_ISDIR(current.st_mode):
            raise OSError('workspace is not a directory')
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise OSError('workspace changed during initialization')
        return descriptor
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        return None


def _cleanup_workspace(path: Path, descriptor: Optional[int]) -> bool:
    """Skip cleanup if the original directory cannot be identified.

    This check is not atomic with rmtree. The parent and workspace must remain
    trusted and stable throughout initialization and cleanup.
    """
    if descriptor is None:
        return False
    try:
        opened = os.fstat(descriptor)
        current = path.lstat()
        if (not stat.S_ISDIR(current.st_mode)
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            return False
        shutil.rmtree(path)
        try:
            path.lstat()
        except FileNotFoundError:
            return True
        return False
    except Exception:
        return False


def _mark_cleanup_unconfirmed(error: BaseException) -> None:
    """Keep the original exception while signaling a potentially retained root."""
    try:
        error.workspace_cleanup_unconfirmed = True
    except Exception:
        # An unusual exception may refuse attributes; never replace the failure.
        pass


def rotate_service_token(
    token_file: Path,
    *,
    token_factory: Optional[Callable[[], str]] = None,
) -> Dict[str, object]:
    """Atomically replace one valid owner-only service ingress token.

    Rotation is intentionally a local filesystem operation.  The running
    service rereads this file for every request, so a successful replacement
    invalidates the previous token without requiring a restart.  The new
    token is never returned by this function or the CLI result.
    """

    path = Path(token_file)
    if not path.is_absolute():
        raise ValueError("service auth token file must be an absolute path")
    with _locked_token_directory(path.parent) as (directory_fd, identity):
        original = _require_private_token_file(path.name, directory_fd)
        read_service_bearer_token(path)
        token = (token_factory or _new_ingress_token)()
        _validate_token(token)
        _require_rotation_directory(path.parent, directory_fd, identity)
        _publish_rotated_token(path, directory_fd, identity, original, (token + "\n").encode("utf-8"))

    return {
        "schema_version": SERVICE_TOKEN_ROTATION_RESULT_SCHEMA_VERSION,
        "status": "rotated",
        "token_file": str(path),
    }


def _new_ingress_token() -> str:
    return secrets.token_urlsafe(32)


def _validate_token(token: object) -> None:
    if not isinstance(token, str):
        raise ValueError("service bootstrap token factory must return a string")
    size = len(token.encode("utf-8"))
    if size < 32 or "\r" in token or "\n" in token:
        raise ValueError(
            "service bootstrap token must be one line with at least 32 UTF-8 bytes"
        )
    if size + 1 > MAX_AUTH_TOKEN_BYTES:
        raise ValueError("service bootstrap token exceeds the size limit")


def _private_directory(path: Path) -> Path:
    path.mkdir(mode=0o700)
    _owner_only_directory(path)
    return path.resolve()


def _owner_only_directory(path: Path) -> None:
    os.chmod(path, 0o700)


def _require_private_directory(path: Path, label: str) -> os.stat_result:
    try:
        details = Path(path).lstat()
    except OSError as error:
        raise ValueError(f"{label} must exist") from error
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise ValueError(f"{label} must be a non-symlink directory")
    if stat.S_IMODE(details.st_mode) & 0o077:
        raise ValueError(f"{label} must not be accessible by group or others")
    return details


def _require_private_token_file(name: str, directory_fd: int) -> os.stat_result:
    try:
        details = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except OSError as error:
        raise ValueError("service auth token file is unavailable") from error
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
        raise ValueError("service auth token file must be a regular non-symlink file")
    if stat.S_IMODE(details.st_mode) & 0o077:
        raise ValueError("service auth token file must not be accessible by group or others")
    return details


def _rotation_inode(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_mode


def _rotation_file_identity(info: os.stat_result) -> tuple:
    return _rotation_inode(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _require_rotation_directory(parent: Path, fd: int, identity: tuple) -> None:
    try:
        if _rotation_inode(os.fstat(fd)) == _rotation_inode(parent.lstat()) == identity:
            return
    except OSError:
        pass
    raise ValueError("service auth token directory changed while rotating")


@contextmanager
def _locked_token_directory(parent: Path):
    unavailable = "service auth token rotation requires a local filesystem with directory locking"
    try:
        import fcntl
    except ImportError:
        raise ValueError(unavailable) from None
    if not _TOKEN_ROTATION_DIR_FD:
        raise ValueError(unavailable)
    identity = _rotation_inode(_require_private_directory(parent, "service auth token directory"))
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_rotation_directory(parent, fd, identity)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise ValueError("service auth token rotation is already in progress") from None
            raise ValueError(unavailable) from None
        _require_rotation_directory(parent, fd, identity)
        yield fd, identity
    finally:
        os.close(fd)


def _publish_rotated_token(
    path: Path, directory_fd: int, identity: tuple, original: os.stat_result, payload: bytes,
) -> None:
    temporary = f".{path.name}.rotate-{secrets.token_hex(8)}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory_fd)
    published = False
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as staged:
            staged.write(payload)
        os.fsync(fd)
        _require_rotation_directory(path.parent, directory_fd, identity)
        current = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        if _rotation_file_identity(current) != _rotation_file_identity(original):
            raise ValueError("service auth token file changed while being rotated")
        if _rotation_file_identity(os.stat(temporary, dir_fd=directory_fd, follow_symlinks=False)) != (
            _rotation_file_identity(os.fstat(fd))
        ):
            raise ValueError("staged service auth token changed while being rotated")
        os.replace(temporary, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        published = True
        try:
            os.fsync(directory_fd)
        except OSError:
            raise ValueError(
                "service auth token was replaced but directory sync could not be confirmed; inspect before retrying"
            ) from None
        try:
            _require_rotation_directory(path.parent, directory_fd, identity)
        except ValueError:
            raise ValueError(
                "service auth token was replaced in the original directory but its path changed; inspect before retrying"
            ) from None
    finally:
        try:
            if not published:
                current = os.stat(temporary, dir_fd=directory_fd, follow_symlinks=False)
                if _rotation_inode(current)[:2] == _rotation_inode(os.fstat(fd))[:2]:
                    os.unlink(temporary, dir_fd=directory_fd)
        except OSError:
            # Preserve the original failure. An unconfirmed temporary file
            # remains private and is never used as the ingress token.
            pass
        finally:
            os.close(fd)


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
