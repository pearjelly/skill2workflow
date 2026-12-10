"""Atomically publish a verified directory without replacing a destination."""

from __future__ import annotations

import errno
import shutil
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path

from ._atomic_publish import _rename_noreplace


_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}


@contextmanager
def staged_directory(destination: Path, suffix: str):
    """Create a private sibling workspace and clean it up on return or interruption."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix=f".{destination.name}.{suffix}", dir=destination.parent))
    identity = path.lstat()
    try:
        path.chmod(0o700)
        yield path
    finally:
        # Its rename may already have committed. A cleanup error must preserve
        # either that successful result or the original pre-publication error.
        with suppress(OSError):
            current = path.lstat()
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                shutil.rmtree(path)


def staged_member_path(root: Path, relative) -> Path:
    """Create owner-only parents for a prevalidated relative path inside a private staging tree."""
    path = root / relative
    parent = root
    for part in path.relative_to(root).parts[:-1]:
        parent = parent / part
        parent.mkdir(exist_ok=True)
        parent.chmod(0o700)
    return path


def write_staged_member(root, relative, raw):
    path = staged_member_path(root, relative)
    with path.open("xb") as member:
        member.write(raw)
    path.chmod(0o600)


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
