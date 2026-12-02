"""Atomically publish a verified directory without replacing a destination."""

from __future__ import annotations

import errno
from pathlib import Path

from ._atomic_publish import _rename_noreplace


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
