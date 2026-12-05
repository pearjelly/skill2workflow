"""Bounded reads of stable regular files for credentials and configuration."""

from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from pathlib import Path


_READ_FLAGS = (
    os.O_RDONLY | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
)
_DIRECTORY_RELATIVE = (
    os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)


def read_stable_regular_file(
    path: Path,
    *,
    label: str,
    max_bytes: int,
    oversized_message: str,
    owner_only: bool = True,
    private_parent: bool = False,
) -> bytes:
    """Reject observed file replacement, mutation, or permission changes."""
    path = Path(path)
    changed = f"{label} changed while being read"
    try:
        with ExitStack() as stack:
            parent_fd = None
            parent_identity = None
            if private_parent:
                parent = path.parent.lstat()
                if not stat.S_ISDIR(parent.st_mode) or stat.S_IMODE(parent.st_mode) & 0o077:
                    raise ValueError("credential directory must be a private non-symlink directory")
                parent_identity = _directory_identity(parent)
                if _DIRECTORY_RELATIVE:
                    parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    stack.callback(os.close, parent_fd)
                    if _directory_identity(os.fstat(parent_fd)) != parent_identity:
                        raise ValueError(changed)

            before = (
                path.lstat() if parent_fd is None
                else os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            )
            if not stat.S_ISREG(before.st_mode):
                raise ValueError(f"{label} must be a regular non-symlink file")
            if owner_only and stat.S_IMODE(before.st_mode) & 0o077:
                raise ValueError(f"{label} must not be accessible by group or others")
            if before.st_size > max_bytes:
                raise ValueError(oversized_message)
            expected = _file_identity(before)

            # Nonblocking open matters if a regular path was replaced by a
            # FIFO after inspection. Never read it before checking fstat.
            fd = (
                os.open(path, _READ_FLAGS) if parent_fd is None
                else os.open(path.name, _READ_FLAGS, dir_fd=parent_fd)
            )
            stack.callback(os.close, fd)
            if _file_identity(os.fstat(fd)) != expected:
                raise ValueError(changed)
            if parent_identity is not None and _directory_identity(path.parent.lstat()) != parent_identity:
                raise ValueError(changed)

            data = bytearray()
            while len(data) <= max_bytes:
                chunk = os.read(fd, min(64 * 1024, max_bytes + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > max_bytes:
                raise ValueError(oversized_message)
            if (
                len(data) != before.st_size
                or _file_identity(os.fstat(fd)) != expected
                or _file_identity(path.lstat()) != expected
                or (parent_identity is not None
                    and _directory_identity(path.parent.lstat()) != parent_identity)
            ):
                raise ValueError(changed)
            return bytes(data)
    except OSError as error:
        raise ValueError(f"{label} is unavailable") from error


# Credential readers use the same descriptor checks and private mode default.
read_secret_file = read_stable_regular_file


def _file_identity(info: os.stat_result) -> tuple:
    return (_directory_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory_identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode)
