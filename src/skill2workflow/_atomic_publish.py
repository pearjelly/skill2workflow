"""Stage complete local artifacts and publish them at a single name."""

from __future__ import annotations

import errno
import os
import stat
import sys
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path


_AT_FDCWD = -100  # Linux
_RENAME_NOREPLACE = 1  # Linux
_RENAME_EXCL = 0x00000004  # Darwin
_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}


@contextmanager
def staged_file(destination: Path, payload, *, mode=None, encoding=None, best_effort_cleanup=False):
    """Stage bytes or stream a document through a writer callback before publication."""
    staged = None
    # Even a requested name that looks like a tempfile must stay absent until commit.
    prefix = ".s2w-tmp-" if destination.name.casefold().startswith(".s2w-stage-") else ".s2w-stage-"
    try:
        text_mode = {"mode": "w", "encoding": encoding} if encoding is not None else {}
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=prefix, delete=False, **text_mode) as handle:
            staged = Path(handle.name)
            if callable(payload):
                payload(handle)
            elif handle.write(payload) != len(payload):
                raise OSError(errno.EIO, "incomplete staging write")
            handle.flush()
            if mode is not None:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), mode)
                else:
                    os.chmod(staged, mode)
            os.fsync(handle.fileno())
        yield staged
    finally:
        if staged is not None:
            with suppress(OSError if best_effort_cleanup else FileNotFoundError):
                staged.unlink()


def publish_authoring_output(destination: Path, payload: bytes, protected_sources) -> None:
    """Create or refresh one private artifact. Replacement requires a stable single-writer directory."""
    try:
        before = destination.lstat()
    except FileNotFoundError:
        before = None
    if before is not None:
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("atomic output requires a regular file, not a link, directory or device")
        for label, source in protected_sources:
            if os.path.samestat(before, source):
                raise ValueError(f"output would overwrite the {label}; choose a different output file")
        if before.st_nlink != 1:
            raise ValueError("atomic output cannot refresh a file with other hard links; choose a new file")
        if os.name == "posix" and (before.st_uid != os.geteuid() or (before.st_mode & 0o600) != 0o600):
            raise ValueError("atomic output must be owned, readable and writable by the current user; choose a new file")
        # Replacing a directory entry is not permission to overwrite a read-only file.
        fd = os.open(destination, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            if _file_version(os.fstat(fd)) != _file_version(before):
                raise ValueError("atomic output changed before staging; check the destination")
        finally:
            os.close(fd)
    with staged_file(destination, payload) as staged:
        if before is None:
            try:
                publish_new_file(staged, destination)
            except FileExistsError:
                raise ValueError("atomic output appeared during staging; check the destination") from None
        else:
            try:
                current = destination.lstat()
            except FileNotFoundError:
                current = None
            if current is None or _file_version(current) != _file_version(before):
                raise ValueError("atomic output changed during staging; check the destination")
            # A version check followed by replace is not a multi-writer lock.
            os.replace(staged, destination)


def _file_version(info):
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def publish_new_file(staged: Path, destination: Path, *, prefer_rename: bool = False) -> None:
    """Install a complete sibling file only at a free name. Caller cleans up staging."""
    if prefer_rename:
        # Unlinking the temporary name after link() updates the published inode's
        # ctime. Immutable artifact readers validate that timestamp during reads.
        try:
            _rename_noreplace(staged, destination)
            return
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
    try:
        os.link(staged, destination)
        return
    except OSError as error:
        if error.errno not in _UNSUPPORTED and error.errno not in (errno.EPERM, errno.EMLINK):
            raise
    # Some filesystems cannot hard-link a file but can rename it exclusively.
    # Never fall back to a check followed by replace.
    try:
        _rename_noreplace(staged, destination)
    except OSError as error:
        if error.errno in _UNSUPPORTED:
            raise ValueError("output filesystem must support hard links or atomic rename without replacement") from None
        raise


def _rename_noreplace(staged: Path, destination: Path) -> None:
    if sys.platform == "win32":
        # Unlike on POSIX, Python's os.rename refuses an existing target on Windows.
        os.rename(staged, destination)
        return
    if sys.platform not in ("linux", "darwin"):
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

    # Standard POSIX rename can replace an existing entry even after a fresh
    # lstat. Require the OS to check absence at the commit point.
    old, new = os.fsencode(staged), os.fsencode(destination)
    if b"\x00" in old or b"\x00" in new:
        raise ValueError("publication paths must not contain NUL")
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "linux":
            rename = libc.renameat2
            rename.argtypes = (
                ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
            )
            arguments = (_AT_FDCWD, old, _AT_FDCWD, new, _RENAME_NOREPLACE)
        else:
            rename = libc.renamex_np
            rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            arguments = (old, new, _RENAME_EXCL)
    except (ImportError, AttributeError, OSError) as error:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS)) from error
    rename.restype = ctypes.c_int
    if rename(*arguments) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
