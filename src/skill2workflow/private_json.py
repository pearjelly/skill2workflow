"""Anchored JSON evidence reads and atomic private publication."""

import json
import os
import secrets
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .security.safe_io import read_stable_regular_file


def _canonicalize_root_alias(path: Path) -> Path:
    """Resolve only a root-owned top-level alias such as macOS /var."""
    if len(path.parts) < 2:
        return path
    top_level = Path(path.anchor) / path.parts[1]
    try:
        top_level_item = os.stat(top_level, follow_symlinks=False)
    except OSError:
        return path
    if not stat.S_ISLNK(top_level_item.st_mode):
        return path
    if hasattr(top_level_item, "st_uid") and top_level_item.st_uid != 0:
        return path
    resolved = top_level.resolve(strict=True)
    return resolved.joinpath(*path.parts[2:])


@contextmanager
def _directory(path, *, create):
    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd):
        raise ValueError("secure directory-fd evidence writes are not supported")
    absolute = _canonicalize_root_alias(Path(os.path.abspath(os.fspath(path))))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(absolute.anchor, flags)
        stack.callback(os.close, fd)
        for name in absolute.parts[1:]:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                fd = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                raise
            except OSError as error:
                raise ValueError("evidence path component must not be a symbolic link or non-directory") from error
            stack.callback(os.close, fd)
        yield fd
        # Repeat the no-follow traversal to detect replacement of any ancestor.
        current = os.open(absolute.anchor, flags)
        stack.callback(os.close, current)
        for name in absolute.parts[1:]:
            current = os.open(name, flags, dir_fd=current)
            stack.callback(os.close, current)
        if not os.path.samestat(os.fstat(current), os.fstat(fd)):
            raise ValueError("declared evidence directory changed")


def _read_json_at(
    parent_fd: int,
    name: str,
    *,
    owner_only: bool = False,
    max_bytes: int = 0,
    parse_int=None,
):
    try:
        raw = read_stable_regular_file(name, label="anchored JSON file", dir_fd=parent_fd, owner_only=owner_only,
                                       max_bytes=max_bytes or None, oversized_message="anchored JSON file exceeds its byte limit",
                                       preserve_os_errors=True)
    except FileNotFoundError:
        raise
    except ValueError as error:
        if "regular non-symlink" in str(error):
            raise ValueError("anchored JSON file must not be a symbolic link or non-regular file") from error
        if owner_only and "accessible by group" in str(error):
            raise ValueError("private authorization JSON must use owner-only permissions") from error
        raise
    except OSError as error:
        raise ValueError("anchored JSON file could not be opened safely") from error
    try:
        return json.loads(raw.decode("utf-8"), parse_int=parse_int)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ValueError("anchored JSON file is invalid") from error


def read_json_anchored(path, *, owner_only=False, max_bytes=0, parse_int=None):
    path = Path(path)
    with _directory(path.parent, create=False) as fd:
        return _read_json_at(fd, path.name, owner_only=owner_only, max_bytes=max_bytes, parse_int=parse_int)


def ensure_private_directory_anchored(path):
    path = Path(path)
    if not path.name:
        raise ValueError("private directory must not be a filesystem root")
    with _directory(path, create=True) as fd:
        os.fchmod(fd, 0o700)


def _target(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("private JSON target must be a regular file, not a symbolic link")
    return info.st_dev, info.st_ino, info.st_mode


def write_private_json_anchored(path, value, *, require_missing=False):
    path = Path(path)
    if not path.name:
        raise ValueError("private JSON path must not be a filesystem root")
    temporary = ".evidence-" + secrets.token_hex(16)
    parent = None
    published = None
    try:
        with _directory(path.parent, create=True) as fd:
            if os.fstat(fd).st_mode & 0o077:
                raise ValueError("private JSON parent must use owner-only permissions")
            original = _target(fd, path.name)
            if require_missing and original is not None:
                raise ValueError("private JSON target must not already exist")
            tmp = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(tmp, "w", encoding="utf-8") as handle:
                    json.dump(value, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                if _target(fd, path.name) != original:
                    raise ValueError("private JSON target changed during write")
                if require_missing:
                    parent = os.dup(fd)
                    published = _target(fd, temporary)
                    os.link(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                else:
                    os.replace(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
    except BaseException:
        if parent is not None and published is not None and _target(parent, path.name) == published:
            os.unlink(path.name, dir_fd=parent)
            os.fsync(parent)
        raise
    finally:
        if parent is not None:
            os.close(parent)
