"""Atomically publish a verified directory without replacing a destination."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path


_AT_FDCWD = -100  # Linux
_RENAME_NOREPLACE = 1  # Linux
_RENAME_EXCL = 0x00000004  # Darwin
_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}


def publish_directory(staged: Path, destination: Path, label: str) -> None:
    """Commit a staged directory on the same filesystem, or leave both names alone."""
    try:
        _rename_noreplace(staged, destination)
    except OSError as error:
        if error.errno in (errno.EEXIST, errno.ENOTEMPTY):
            raise ValueError(f"{label} must not already exist") from error
        if error.errno in _UNSUPPORTED:
            raise ValueError(
                f"{label} requires a local filesystem and platform supporting "
                "atomic directory rename without replacement"
            ) from error
        raise


def _rename_noreplace(staged: Path, destination: Path) -> None:
    if sys.platform == "win32":
        # Unlike on POSIX, Python's os.rename refuses an existing target on Windows.
        os.rename(staged, destination)
        return
    if sys.platform not in ("linux", "darwin"):
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

    # The standard POSIX rename, even after a fresh lstat, can replace an
    # empty directory. Require the OS to check absence at the commit point.
    old, new = os.fsencode(staged), os.fsencode(destination)
    if b"\x00" in old or b"\x00" in new:
        raise ValueError("directory paths must not contain NUL")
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
