"""Read bounded files without following links or accepting replacement during a read."""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager, ExitStack, suppress
from pathlib import Path


_READ_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY_RELATIVE = (
    os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)


class PrivateFilePermissionsError(ValueError):
    """A regular file grants group or other permissions."""


def open_directory_fd(path, *, dir_fd=None):
    """Open a directory without following the leaf on platforms that support it."""
    return os.open(path, _DIRECTORY_FLAGS, dir_fd=dir_fd)


def directory_identity(info):
    return info.st_dev, info.st_ino, info.st_mode


def file_identity(info):
    return directory_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def require_private_directory(path, label):
    try:
        info = Path(path).lstat()
    except OSError as exc:
        raise ValueError(f"{label} must exist") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{label} must be a non-symlink directory")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(f"{label} must not be accessible by group or others")
    return info


def regular_file_info(path, label, *, owner_only, dir_fd=None):
    info = Path(path).lstat() if dir_fd is None else os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{label} must be a regular non-symlink file")
    if owner_only and stat.S_IMODE(info.st_mode) & 0o077:
        raise PrivateFilePermissionsError(f"{label} must not be accessible by group or others")
    return info


@contextmanager
def staged_private_file(dir_fd, name, write, *, encoding=None):
    """Stage one owner-only file and retain its descriptor through the named commit."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb" if encoding is None else "w", encoding=encoding, closefd=False) as handle:
            write(handle)
            handle.flush()
        expected = file_identity(os.fstat(fd))
        os.fsync(fd)

        def verify(changed):
            try:
                named = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                raise ValueError(changed) from None
            if file_identity(named) != expected or file_identity(os.fstat(fd)) != expected:
                raise ValueError(changed)
            return directory_identity(named)

        yield verify
    finally:
        with suppress(OSError):
            if os.path.samestat(os.stat(name, dir_fd=dir_fd, follow_symlinks=False), os.fstat(fd)):
                os.unlink(name, dir_fd=dir_fd)
        os.close(fd)


@contextmanager
def stable_descriptor(path, label, *, owner_only=True, dir_fd=None, max_bytes=None, oversized_message="", follow_links=False):
    """Pin a named file through a trusted parent and verify it again after use."""
    if follow_links:
        if owner_only:
            raise ValueError("link following is only supported for public input paths")
        before = Path(path).stat() if dir_fd is None else os.stat(path, dir_fd=dir_fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"{label} must be a regular file")
    else:
        before = regular_file_info(path, label, owner_only=owner_only, dir_fd=dir_fd)
    if max_bytes is not None and before.st_size > max_bytes:
        raise ValueError(oversized_message)
    expected = file_identity(before)
    changed = f"{label} changed while being read"
    flags = _READ_FLAGS & ~getattr(os, "O_NOFOLLOW", 0) if follow_links else _READ_FLAGS
    fd = os.open(path, flags) if dir_fd is None else os.open(path, flags, dir_fd=dir_fd)
    try:
        opened = os.fstat(fd)
        if follow_links and not stat.S_ISREG(opened.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if max_bytes is not None and opened.st_size > max_bytes:
            raise ValueError(oversized_message)
        if file_identity(opened) != expected:
            raise ValueError(changed)
        yield fd, before.st_size
        try:
            if dir_fd is not None:
                after = os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_links)
            else:
                after = Path(path).stat() if follow_links else Path(path).lstat()
        except OSError as exc:
            raise ValueError(changed) from exc
        actual = os.fstat(fd)
        if max_bytes is not None and max(after.st_size, actual.st_size) > max_bytes:
            raise ValueError(oversized_message)
        if file_identity(actual) != expected or file_identity(after) != expected:
            raise ValueError(changed)
    finally:
        os.close(fd)


def read_stable_regular_file(
    path: Path, *, label: str, max_bytes: int | None, oversized_message: str,
    owner_only: bool = True, preserve_os_errors: bool = False, private_parent: bool = False, dir_fd=None, follow_links=False,
) -> bytes:
    path = Path(path)
    if private_parent and follow_links:
        raise ValueError("private-directory reads cannot follow links")
    changed = f"{label} changed while being read"
    try:
        with ExitStack() as stack:
            name = path
            parent_identity = None
            if private_parent:
                parent = path.parent.lstat()
                if not stat.S_ISDIR(parent.st_mode) or stat.S_IMODE(parent.st_mode) & 0o077:
                    raise ValueError("credential directory must be a private non-symlink directory")
                parent_identity = directory_identity(parent)
                if _DIRECTORY_RELATIVE:
                    dir_fd = open_directory_fd(path.parent)
                    stack.callback(os.close, dir_fd)
                    if directory_identity(os.fstat(dir_fd)) != parent_identity:
                        raise ValueError(changed)
                    name = path.name
            fd, size = stack.enter_context(stable_descriptor(name, label, owner_only=owner_only, dir_fd=dir_fd,
                                                            max_bytes=max_bytes, oversized_message=oversized_message,
                                                            follow_links=follow_links))
            data = bytearray()
            limit = size if max_bytes is None else max_bytes
            while len(data) <= limit:
                chunk = os.read(fd, min(65536, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if max_bytes is not None and len(data) > max_bytes:
                raise ValueError(oversized_message)
            if max_bytes is not None and os.fstat(fd).st_size > max_bytes:
                raise ValueError(oversized_message)
            if len(data) != size or (parent_identity and directory_identity(path.parent.lstat()) != parent_identity):
                raise ValueError(changed)
            return bytes(data)
    except OSError as error:
        if preserve_os_errors:
            raise
        raise ValueError(f"{label} is unavailable") from error


read_secret_file = read_stable_regular_file


def path_has_symlink_component(root: Path, path: Path) -> bool:
    try:
        relative = Path(path).relative_to(Path(root))
    except ValueError:
        return True
    current = Path(root)
    try:
        if stat.S_ISLNK(current.lstat().st_mode):
            return True
    except OSError:
        return True
    for part in relative.parts:
        current = current / part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def existing_directory(path: Path, label: str, *, expand_user=False) -> Path:
    value = Path(path).expanduser() if expand_user else Path(path)
    if value.is_symlink() or not value.is_dir():
        raise ValueError(f"{label} must be an existing non-symlink directory")
    return value.resolve()


def new_output_path(path: Path, label: str) -> Path:
    value = Path(path).expanduser()
    absolute = value if value.is_absolute() else Path.cwd() / value
    resolved = absolute.resolve(strict=False)
    if resolved.exists() or absolute.is_symlink():
        raise ValueError(f"{label} must not already exist")
    return resolved
