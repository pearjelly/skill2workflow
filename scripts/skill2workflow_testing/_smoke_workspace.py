"""Accidental-reset guards for dedicated local qualification directories.

Callers must keep the selected directory and its trusted parent stable. These
checks are not atomic protection against hostile concurrent path replacement.
"""

import errno
import json
import os
import shutil
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path


WORKSPACE_MARKERS = {
    'demo': ('.skill2workflow-demo-smoke', b'skill2workflow-demo-smoke-v1\n'),
    'authoring-delivery': ('.skill2workflow-authoring-delivery-smoke', b'skill2workflow-authoring-delivery-smoke-v1\n'),
    'quickstart': ('.skill2workflow-quickstart-smoke', b'skill2workflow-quickstart-smoke-v1\n'),
    'package': ('.skill2workflow-package-smoke', b'skill2workflow-package-smoke-v1\n'),
    'interrupted-recovery': ('.skill2workflow-interrupted-recovery-smoke', b'skill2workflow-interrupted-recovery-smoke-v1\n'),
    'production-baseline': ('.skill2workflow-production-baseline', b'skill2workflow production baseline work directory\n'),
    'service-soak': ('.skill2workflow-service-soak', b'skill2workflow service soak work directory\n'),
    **{
        kind: (f'.skill2workflow-{kind}-smoke', f'skill2workflow-{kind}-smoke-v1\n'.encode('ascii'))
        for kind in (
            'backup-restore', 'state-upgrade', 'recurring-scheduler', 'service-boundary',
            'service-doctor', 'systemd-service', 'retention', 'cancellation',
            'security-boundary', 'observability', 'schedule', 'reproducible-build',
        )
    },
}
WORKSPACE_LOCK_NAME = '.skill2workflow-smoke.lock'
_WORKSPACE_CLI_REFUSALS = frozenset({
    'smoke work_dir must not be a symlink',
    'smoke work_dir cannot be a filesystem root, home or home ancestor',
    'smoke work_dir must be outside the repository and its ancestors',
    'smoke work_dir already exists; choose a new dedicated directory',
    'non-empty smoke work_dir requires its matching safety marker; choose a new dedicated directory',
    'smoke work_dir is already in use',
    'smoke workspace locking unavailable',
})


def _valid_marker(path: Path, expected: bytes) -> bool:
    descriptor = None
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size != len(expected):
            return False
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        descriptor = os.open(str(path), flags)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            return False
        return os.read(descriptor, len(expected) + 1) == expected
    except OSError:
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _same_directory(path: Path, expected) -> bool:
    try:
        current = path.lstat()
        return stat.S_ISDIR(current.st_mode) and (current.st_dev, current.st_ino) == (expected.st_dev, expected.st_ino)
    except OSError:
        return False


def _admit_smoke_workspace(repo_root: Path, work_dir: Path, *, kind: str, require_new: bool = False):
    if kind not in WORKSPACE_MARKERS:
        raise ValueError('unknown smoke workspace kind')
    requested = Path(work_dir)
    if requested.is_symlink():
        raise ValueError('smoke work_dir must not be a symlink')
    work = requested.resolve()
    repo = Path(repo_root).resolve()
    home = Path.home().resolve()
    if work == Path(work.anchor) or work == home or work in home.parents:
        raise ValueError('smoke work_dir cannot be a filesystem root, home or home ancestor')
    if work == repo or repo in work.parents or work in repo.parents:
        raise ValueError('smoke work_dir must be outside the repository and its ancestors')

    name, value = WORKSPACE_MARKERS[kind]
    existing = None
    marker_present = False
    try:
        existing = work.lstat()
    except FileNotFoundError:
        pass
    if existing is not None:
        if require_new:
            raise ValueError('smoke work_dir already exists; choose a new dedicated directory')
        if not stat.S_ISDIR(existing.st_mode):
            raise ValueError('smoke work_dir must be a dedicated directory')
        with os.scandir(work) as entries:
            empty = next(entries, None) is None
        if not empty:
            if not _valid_marker(work / name, value):
                raise ValueError('non-empty smoke work_dir requires its matching safety marker')
            marker_present = True
        if not _same_directory(work, existing):
            raise ValueError('smoke work_dir changed during admission')
    if existing is None:
        try:
            work.mkdir(mode=0o700, parents=True, exist_ok=False)
        except FileExistsError:
            raise RuntimeError('smoke work_dir initialization is already in progress') from None
        existing = work.lstat()
    if not marker_present:
        # Empty directories are safe to adopt; never stamp unrelated contents.
        with os.scandir(work) as entries:
            if next(entries, None) is not None:
                raise ValueError('smoke work_dir changed during admission')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        try:
            descriptor = os.open(str(work / name), flags, 0o600)
        except FileExistsError:
            raise RuntimeError('smoke work_dir initialization is already in progress') from None
        with os.fdopen(descriptor, 'wb') as marker:
            marker.write(value)
        work.chmod(0o700)
    if not _same_directory(work, existing):
        raise ValueError('smoke work_dir changed during admission')
    return work, existing


def _locking_backend():
    if os.name == 'posix':
        try:
            import fcntl
            return 'posix', fcntl
        except ImportError:
            pass
    elif os.name == 'nt':  # Real process qualification runs on Linux/macOS.
        try:
            import msvcrt
            return 'windows', msvcrt
        except ImportError:
            pass
    raise RuntimeError('smoke workspace locking unavailable')


def _change_lock(descriptor, backend, *, release=False):
    platform, api = backend
    if platform == 'posix':
        api.flock(descriptor, api.LOCK_UN if release else api.LOCK_EX | api.LOCK_NB)
    else:
        os.lseek(descriptor, 0, os.SEEK_SET)
        api.locking(descriptor, api.LK_UNLCK if release else api.LK_NBLCK, 1)


def _open_lock(work: Path):
    path = work / WORKSPACE_LOCK_NAME
    try:
        before = path.lstat()
    except FileNotFoundError:
        before = None
    if before is not None and (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1):
        raise ValueError('smoke workspace lock is invalid')
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    descriptor = os.open(str(path), flags, 0o600)
    try:
        os.set_inheritable(descriptor, False)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise ValueError('smoke workspace lock is invalid')
        if before is not None and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('smoke workspace lock changed during open')
        return descriptor, opened
    except BaseException:
        os.close(descriptor)
        raise


def _clear_workspace(work: Path, kind: str) -> None:
    marker, value = WORKSPACE_MARKERS[kind]
    if not _valid_marker(work / marker, value):
        raise ValueError('smoke workspace marker changed before reset')
    # Preserve the directory and lock inode, including for already-open contenders.
    with os.scandir(work) as entries:
        for entry in entries:
            if entry.name in (marker, WORKSPACE_LOCK_NAME):
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.unlink(entry.path)


def _release_workspace_lock(descriptor, backend, locked) -> None:
    try:
        try:
            if locked:
                _change_lock(descriptor, backend, release=True)
        finally:
            os.close(descriptor)
    except BaseException:
        raise RuntimeError('smoke workspace lock release could not be confirmed') from None


@contextmanager
def smoke_workspace_session(repo_root: Path, work_dir: Path, *, kind: str, reset: bool, require_new: bool = False):
    """Hold an exclusive local-process lease through reset and caller execution."""
    backend = _locking_backend()
    work, identity = _admit_smoke_workspace(repo_root, work_dir, kind=kind, require_new=require_new)
    descriptor, opened = _open_lock(work)
    locked = False
    try:
        try:
            _change_lock(descriptor, backend)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EBUSY):
                raise RuntimeError('smoke work_dir is already in use') from None
            raise RuntimeError('smoke workspace locking unavailable') from None
        locked = True
        current = (work / WORKSPACE_LOCK_NAME).lstat()
        if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino) or not _same_directory(work, identity):
            raise ValueError('smoke workspace identity changed before use')
        os.lseek(descriptor, 0, os.SEEK_SET)
        if opened.st_size == 0:
            if os.write(descriptor, b'1') != 1:
                raise RuntimeError('smoke workspace lock initialization failed')
        elif opened.st_size != 1 or os.read(descriptor, 2) != b'1':
            raise ValueError('smoke workspace lock is invalid')
        if reset:
            _clear_workspace(work, kind)
        yield work
    finally:
        _release_workspace_lock(descriptor, backend, locked)


def prepare_smoke_workspace(repo_root: Path, work_dir: Path, *, kind: str, reset: bool) -> Path:
    """Prepare under a transient lease; runners must hold smoke_workspace_session."""
    with smoke_workspace_session(repo_root, work_dir, kind=kind, reset=reset) as work:
        return work


def run_smoke_workspace_cli(repo_root: Path, work_dir: Path, *, kind: str, exercise,
                            reset: bool = True, require_new: bool = False) -> int:
    """Run a CLI drill under the workspace lease, then print its existing report."""
    with ExitStack() as stack:
        try:
            workspace = stack.enter_context(smoke_workspace_session(
                repo_root, work_dir, kind=kind, reset=reset, require_new=require_new,
            ))
        except (OSError, ValueError, RuntimeError) as error:
            message = str(error)
            if message == 'non-empty smoke work_dir requires its matching safety marker':
                message += '; choose a new dedicated directory'
            if message not in _WORKSPACE_CLI_REFUSALS:
                message = 'smoke work_dir rejected; choose a new dedicated directory'
            print(message, file=sys.stderr)
            return 1
        evidence = exercise(workspace)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    passed = evidence['status'] == 'passed' if 'status' in evidence else evidence.get('ok') is True
    return 0 if passed else 1


def run_evidence_drill(argv, repo_root, description, *, kind, exercise, ascii_artifact=False) -> int:
    """Write the drill's checked evidence under the workspace lease, then report its status."""
    import argparse

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    def write_evidence(workspace):
        fields = exercise(workspace)
        evidence = {
            "schema_version": f"skill2workflow-{kind}-evidence-0.1.0",
            "status": "passed" if all(fields["checks"].values()) else "failed",
            **fields,
        }
        (workspace / f"{kind}-smoke.json").write_text(
            json.dumps(evidence, ensure_ascii=ascii_artifact, indent=2), encoding="utf-8",
        )
        return evidence

    return run_smoke_workspace_cli(repo_root, args.work_dir, kind=kind, exercise=write_evidence)
