#!/usr/bin/env python3
"""Run the bounded local evidence suite for the self-hosted production baseline."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import signal
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.skill2workflow_testing._smoke_workspace import WORKSPACE_MARKERS, smoke_workspace_session

EVIDENCE_SCHEMA_VERSION = "skill2workflow-production-baseline-evidence-0.1.0"
_WORKSPACE_KIND = 'production-baseline'
WORK_DIR_MARKER, _MARKER_BYTES = WORKSPACE_MARKERS[_WORKSPACE_KIND]
WORK_DIR_MARKER_VALUE = _MARKER_BYTES.decode('utf-8')
CHECK_TIMEOUT_SECONDS = 180
UNIT_TEST_TIMEOUT_SECONDS = 240
SUITE_TIMEOUT_SECONDS = 600
PROCESS_REAP_TIMEOUT_SECONDS = 5


class _ProcessCleanupError(RuntimeError):
    def __init__(self):
        super().__init__("production baseline process cleanup could not be confirmed")


def run_baseline(
    work_dir: Path,
    *,
    command_runner=None,
    progress_stream=None,
    unit_test_diagnostics: bool = False,
    require_new_work_dir: bool = False,
    parallel: bool = False,
) -> Dict[str, object]:
    """Run every fixed local production-baseline check and write redacted evidence."""

    if not isinstance(unit_test_diagnostics, bool):
        raise ValueError('unit_test_diagnostics must be a boolean')
    if not isinstance(require_new_work_dir, bool):
        raise ValueError('require_new_work_dir must be a boolean')
    with smoke_workspace_session(ROOT, work_dir, kind=_WORKSPACE_KIND, reset=not require_new_work_dir,
                                 require_new=require_new_work_dir) as workspace:
        workspace.chmod(0o700)
        return _run_baseline_in_workspace(
            workspace, command_runner=command_runner, progress_stream=progress_stream,
            unit_test_diagnostics=unit_test_diagnostics, parallel=parallel,
        )


def _run_baseline_in_workspace(
    work_dir: Path, *, command_runner, progress_stream, unit_test_diagnostics: bool, parallel: bool = False
) -> Dict[str, object]:
    deadline = time.monotonic() + SUITE_TIMEOUT_SECONDS
    suite = (_suite(work_dir, unit_test_diagnostics=True) if unit_test_diagnostics
             else _suite(work_dir))
    def exercise(index, step):
        name, command, child_dir = step
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _write_progress(progress_stream, index, len(suite), name, "skipped")
            return {"name": name, "status": "skipped", "reason": "suite_timeout"}
        _write_progress(progress_stream, index, len(suite), name, "started")
        safe_to_clean = True
        try:
            if command_runner is None:
                timeout = UNIT_TEST_TIMEOUT_SECONDS if name == "unit_tests" else CHECK_TIMEOUT_SECONDS
                result = _run_command(command, ROOT, timeout_seconds=min(timeout, remaining), suite_deadline=deadline)
            else:
                result = command_runner(command, ROOT)
            exit_code, timed_out = _normalize_result(result)
            check = {"name": name, "status": "passed" if exit_code == 0 else "failed",
                     "exit_code": exit_code, "timed_out": timed_out}
        except _ProcessCleanupError:
            safe_to_clean = False
            _write_progress(progress_stream, index, len(suite), name, "cleanup_unconfirmed")
            raise
        except (OSError, RuntimeError, ValueError):
            check = {"name": name, "status": "failed", "exit_code": None, "timed_out": False, "reason": "runner_error"}
        finally:
            if safe_to_clean and child_dir is not None:
                _remove_owned_path(child_dir)
        _write_progress(progress_stream, index, len(suite), name, check["status"])
        return check

    # Unit tests own their temporary directories. The smoke checks stay ordered
    # so package qualification and reproducible builds never share a build tree.
    if parallel and suite and suite[0][0] == "unit_tests":
        with ThreadPoolExecutor(max_workers=1) as pool:
            unit = pool.submit(exercise, 1, suite[0])
            checks = []
            for index, step in enumerate(suite[1:], 2):
                if unit.done():
                    unit.result()  # Stop launching checks after an unconfirmed cleanup.
                checks.append(exercise(index, step))
            checks.insert(0, unit.result())
    else:
        checks = [exercise(index, step) for index, step in enumerate(suite, 1)]

    passed = sum(check["status"] == "passed" for check in checks)
    evidence = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "status": "passed" if len(checks) == len(suite) and passed == len(checks) else "failed",
        "check_count": len(checks),
        "passed_count": passed,
        "checks": checks,
    }
    _write_evidence(work_dir / "production-baseline-evidence.json", evidence)
    return evidence


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--parallel", action="store_true", help="Run unit tests alongside the ordered smoke checks")
    parser.add_argument("--require-new-work-dir", action="store_true",
                        help="refuse any existing workspace instead of resetting it")
    parser.add_argument(
        "--progress", action="store_true",
        help="write fixed check names and progress states to stderr; keep JSON on stdout",
    )
    parser.add_argument(
        '--unit-test-diagnostics', action='store_true',
        help='retain a private last-test progress snapshot and bounded failure details in the work directory',
    )
    args = parser.parse_args(argv)
    try:
        evidence = run_baseline(args.work_dir, progress_stream=sys.stderr if args.progress else None,
                                unit_test_diagnostics=args.unit_test_diagnostics,
                                require_new_work_dir=args.require_new_work_dir, **({"parallel": True} if args.parallel else {}))
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if evidence["status"] == "passed" else 1


def _write_progress(stream, index: int, total: int, name: str, status: str) -> None:
    if stream is None:
        return
    try:
        message = f"[{index}/{total}] {name}: {status}\n"
        try:
            descriptor = stream.fileno()
        except (AttributeError, OSError, ValueError):
            stream.write(message)
            stream.flush()
        else:
            # A failed buffered stderr flush can override Python's exit status
            # during shutdown, even after this observer caught the write error.
            pending = message.encode("utf-8")
            while pending:
                written = os.write(descriptor, pending)
                if written <= 0:
                    return
                pending = pending[written:]
    except Exception:
        # An optional observer cannot turn a completed check into a failure or
        # decide its verdict. Never echo a stream error or arbitrary child logs.
        pass


def _suite(work_dir: Path, *, unit_test_diagnostics=False):
    python = sys.executable
    source_files = [str(path.relative_to(ROOT)) for path in sorted((SRC / "skill2workflow").rglob("*.py"))]

    def script(name: str, *arguments: str, child: Optional[str] = None):
        child_dir = work_dir / child if child is not None else None
        command = [python, f"scripts/{name}.py", *arguments]
        if child_dir is not None:
            command.extend(("--work-dir", str(child_dir)))
        return (name, command, child_dir)

    unit_command = [python, "scripts/test_suite.py", "--workers", "4"]
    if unit_test_diagnostics:
        unit_command = [python, 'scripts/_unit_test_diagnostics.py', '--output-dir',
                        str(work_dir / 'unit-test-diagnostics')]
    return [
        ("unit_tests", unit_command, None),
        ("py_compile", [python, "-m", "py_compile", *source_files], None),
        script("package_smoke", child="package"),
        script("reproducible_build", child="reproducible"),
        ("secret_hygiene", [python, "scripts/secret_hygiene.py", "--repository-root", str(ROOT)], None),
        script("security_boundary_smoke", child="security"),
        script("observability_smoke", child="observability"),
        ("observability_rules", [python, "scripts/observability_rules_smoke.py"], None),
        ("observability_dashboard", [python, "scripts/observability_dashboard_smoke.py"], None),
        script("service_boundary_smoke", child="service-boundary"),
        script("service_doctor_smoke", child="service-doctor"),
        script("backup_restore_smoke", child="backup-restore"),
        script("state_upgrade_smoke", child="state-upgrade"),
        script("retention_smoke", child="retention"),
        script("cancellation_smoke", child="cancellation"),
        script("interrupted_recovery_smoke", child="interrupted-recovery"),
        script("schedule_smoke", child="schedule"),
        script("recurring_scheduler_smoke", child="recurring-scheduler"),
        (
            "service_soak_smoke",
            [
                python,
                "scripts/service_soak_smoke.py",
                "--cycles",
                "3",
                "--triggers-per-cycle",
                "6",
                "--work-dir",
                str(work_dir / "service-soak"),
            ],
            work_dir / "service-soak",
        ),
    ]


def _process_group_available() -> bool:
    return os.name == "posix" and callable(getattr(os, "killpg", None))


def _stop_owned_group(process) -> None:
    """Signal only the new session's group while its direct child is unreaped."""

    try:
        if process.pid <= 1:
            raise _ProcessCleanupError()
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=PROCESS_REAP_TIMEOUT_SECONDS)
    except BaseException:
        raise _ProcessCleanupError() from None


def _run_command(
    command: Sequence[str], cwd: Path, *, timeout_seconds=None, suite_deadline=None
) -> Tuple[int, bool]:
    limit = float(CHECK_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds)
    if not math.isfinite(limit) or limit <= 0:
        return 124, True
    limit = min(UNIT_TEST_TIMEOUT_SECONDS, limit)
    if not _process_group_available():
        raise RuntimeError("production baseline process supervision unavailable")
    deadline = time.monotonic() + limit
    if suite_deadline is not None:
        shared_deadline = float(suite_deadline)
        if not math.isfinite(shared_deadline):
            return 124, True
        deadline = min(deadline, shared_deadline)
    environment = dict(os.environ)
    source_path = str(cwd / "src")
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = source_path if not existing else f"{source_path}{os.pathsep}{existing}"
    if time.monotonic() >= deadline:
        return 124, True
    process = subprocess.Popen(
        list(command),
        cwd=str(cwd),
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, limit)
        returncode = process.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        _stop_owned_group(process)
        return 124, True
    except BaseException:
        if process.returncode is None:
            _stop_owned_group(process)
        raise
    if time.monotonic() >= deadline:
        return 124, True
    return int(returncode), False


def _normalize_result(result) -> Tuple[int, bool]:
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0]), bool(result[1])
    if isinstance(result, int):
        return result, False
    raise ValueError("command runner returned an unsupported result")


def _remove_owned_path(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_dir():
        raise ValueError("production baseline child work directory must be a directory")
    shutil.rmtree(path)


def _write_evidence(path: Path, evidence: Dict[str, object]) -> None:
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o644)


if __name__ == "__main__":
    raise SystemExit(main())
