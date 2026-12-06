#!/usr/bin/env python3
"""Release preflight checks for skill2workflow maintainers."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import selectors
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence

MAX_GIT_OUTPUT_BYTES = 64 * 1024
_GIT_READ_CHUNK_BYTES = 8 * 1024
_GIT_OUTPUT_REJECTED = 125
_GIT_TIMEOUT_SECONDS = 30
_GIT_REAP_SECONDS = 5
_BASELINE_VERIFICATION_CHECKS = frozenset({"unit_tests", "py_compile", "package_wheel", "reproducible_wheel"})


class _GitCleanupError(RuntimeError):
    """An owned Git process group could not be confirmed stopped."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class CommandSpec:
    name: str
    command: Sequence[str]
    evidence_path: Optional[Path] = None


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str
    message: str

    def to_dict(self):
        return {"name": self.name, "status": self.status, "message": self.message}


@dataclass(frozen=True)
class PreflightResult:
    version: str
    tag: str
    dry_run: bool
    checks: Sequence[PreflightCheck]

    @property
    def ok(self) -> bool:
        return all(check.status != "failed" for check in self.checks)

    def to_dict(self):
        return {
            "ok": self.ok,
            "version": self.version,
            "tag": self.tag,
            "dry_run": self.dry_run,
            "checks": [check.to_dict() for check in self.checks],
        }


CommandRunner = Callable[[Sequence[str], Path], CommandResult]


def run_release_preflight(
    repo_root: Path,
    *,
    version: str,
    notes: Path,
    dry_run: bool = True,
    skip_git: bool = False,
    skip_commands: bool = False,
    production_baseline: bool = False,
    production_baseline_work_dir: Optional[Path] = None,
    command_runner: Optional[CommandRunner] = None,
    verification_commands: Optional[Sequence[CommandSpec]] = None,
) -> PreflightResult:
    """Run read-only checks before a release tag is created."""

    _validate_baseline_workspace_option(production_baseline_work_dir, production_baseline, skip_commands)
    repo_root = Path(repo_root).resolve()
    version = version.strip()
    tag = f"v{version}"
    runner = command_runner or _run_command
    checks: List[PreflightCheck] = []

    checks.append(_check_version_format(version))
    checks.append(_check_project_version(repo_root / "pyproject.toml", version))
    checks.append(_check_module_version(repo_root / "src" / "skill2workflow" / "__init__.py", version))
    checks.append(_check_changelog(repo_root / "CHANGELOG.md", version))
    checks.append(_check_release_notes(repo_root, notes, version, tag))

    if skip_git:
        checks.append(_skipped("git_status", "git checks skipped"))
        checks.append(_skipped("tag_available", "tag availability checks skipped"))
    else:
        checks.extend(_check_git_state(repo_root, tag, runner))

    if skip_commands:
        checks.append(_skipped("commands", "verification commands skipped"))
    else:
        commands = list(verification_commands or default_verification_commands(repo_root))
        if production_baseline:
            if not verification_commands:
                commands = [spec for spec in commands if spec.name not in _BASELINE_VERIFICATION_CHECKS]
            commands.append(production_baseline_command(repo_root, work_dir=production_baseline_work_dir))
        checks.extend(_check_verification_commands(
            repo_root, commands, command_runner or _run_verification_command
        ))

    return PreflightResult(version=version, tag=tag, dry_run=dry_run, checks=checks)


def default_verification_commands(repo_root: Path) -> Sequence[CommandSpec]:
    py_files = sorted(
        str(path.relative_to(repo_root)) for path in (repo_root / "src" / "skill2workflow").rglob("*.py")
    )
    return [
        CommandSpec("unit_tests", [sys.executable, "scripts/test_suite.py", "--workers", "4"]),
        CommandSpec("py_compile", [sys.executable, "-m", "py_compile", *py_files]),
        CommandSpec(
            "package_wheel",
            [
                sys.executable,
                "scripts/package_smoke.py",
                "--work-dir",
                "/tmp/skill2workflow-release-package-smoke",
            ],
        ),
        CommandSpec(
            "reproducible_wheel",
            [
                sys.executable,
                "scripts/reproducible_build.py",
                "--work-dir",
                "/tmp/skill2workflow-release-reproducible-build",
            ],
        ),
    ]


def production_baseline_command(repo_root: Path, *, work_dir: Optional[Path] = None) -> CommandSpec:
    """Return the optional bounded production evidence command for a release."""

    _validate_baseline_workspace_option(work_dir, True, False)
    destination = Path(work_dir) if work_dir is not None else Path("/tmp/skill2workflow-production-baseline")
    command = [sys.executable, "scripts/production_baseline_smoke.py", "--work-dir", str(destination), "--parallel"]
    evidence_path = None
    if work_dir is not None:
        command.append("--require-new-work-dir")
        evidence_path = destination / "production-baseline-evidence.json"
    return CommandSpec("production_baseline", command, evidence_path)


def _validate_baseline_workspace_option(work_dir: Optional[Path], production_baseline: bool, skip_commands: bool) -> None:
    if work_dir is None:
        return
    if not production_baseline or skip_commands:
        raise ValueError("--production-baseline-work-dir requires --production-baseline without --skip-commands")
    if not Path(work_dir).is_absolute():
        raise ValueError("--production-baseline-work-dir must be an absolute path")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run read-only release preflight checks.")
    parser.add_argument("--version", required=True, help="Package version, for example 0.1.1")
    parser.add_argument(
        "--notes",
        type=Path,
        required=True,
        help="Release notes path, for example docs/releases/v0.1.1.md",
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--dry-run", action="store_true", help="Label this run as a dry-run. The command is read-only.")
    parser.add_argument("--skip-git", action="store_true", help="Skip clean-tree and tag availability checks.")
    parser.add_argument("--skip-commands", action="store_true", help="Skip verification command execution.")
    parser.add_argument("--fail-on-skipped", action="store_true",
                        help="Return a nonzero exit code when any checks are skipped.")
    parser.add_argument(
        "--production-baseline",
        action="store_true",
        help="Run the bounded production-baseline evidence bundle.",
    )
    parser.add_argument("--production-baseline-work-dir", type=Path,
                        help="Retain baseline evidence at a new absolute directory outside the checkout.")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)
    try:
        _validate_baseline_workspace_option(args.production_baseline_work_dir, args.production_baseline, args.skip_commands)
    except ValueError as error:
        parser.error(str(error))

    try:
        result = run_release_preflight(
            args.repo_root,
            version=args.version,
            notes=args.notes,
            dry_run=args.dry_run,
            skip_git=args.skip_git,
            skip_commands=args.skip_commands,
            production_baseline=args.production_baseline,
            production_baseline_work_dir=args.production_baseline_work_dir,
        )
    except _GitCleanupError:
        print("release preflight Git process cleanup could not be confirmed", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_text_result(result)
    return 0 if result.ok and not (args.fail_on_skipped and any(
        check.status == "skipped" for check in result.checks
    )) else 1


def _check_version_format(version: str) -> PreflightCheck:
    if version.startswith("v"):
        return _failed("version_format", "use package version format without a leading v")
    if re.fullmatch(r"\d+\.\d+\.\d+(?:[A-Za-z0-9.+-]+)?", version):
        return _passed("version_format", f"version {version} is accepted")
    return _failed("version_format", f"version {version!r} is not semver-like")


def _check_project_version(path: Path, expected: str) -> PreflightCheck:
    return _check_version_file("project_version", path, r"(?m)^version\s*=\s*[\"']([^\"']+)[\"']", expected)


def _check_module_version(path: Path, expected: str) -> PreflightCheck:
    return _check_version_file("module_version", path, r"(?m)^__version__\s*=\s*[\"']([^\"']+)[\"']", expected)


def _check_version_file(name: str, path: Path, pattern: str, expected: str) -> PreflightCheck:
    if not path.exists():
        return _failed(name, f"{path} is missing")
    match = re.search(pattern, path.read_text(encoding="utf-8"))
    if not match:
        return _failed(name, f"{path} does not declare a version")
    actual = match.group(1)
    if actual != expected:
        return _failed(name, f"{path} has {actual}, expected {expected}")
    return _passed(name, f"{path.name} declares {expected}")


def _check_changelog(path: Path, version: str) -> PreflightCheck:
    if not path.exists():
        return _failed("changelog", f"{path} is missing")

    text = path.read_text(encoding="utf-8")
    unreleased = re.search(r"(?m)^## \[Unreleased\]\s*$", text)
    releases = list(
        re.finditer(
            rf"(?m)^## \[{re.escape(version)}\] - (\d{{4}}-\d{{2}}-\d{{2}})\s*$",
            text,
        )
    )
    problems = []
    if unreleased is None:
        problems.append("must contain an Unreleased heading")
    if len(releases) != 1:
        problems.append(f"must contain exactly one target version heading for {version}")
    elif _invalid_iso_date(releases[0].group(1)):
        problems.append("target version heading must contain a valid ISO date")
    if unreleased is not None and releases and unreleased.start() > releases[0].start():
        problems.append("Unreleased must appear before released versions")
    if len(releases) == 1:
        following = re.search(r"(?m)^## \[", text[releases[0].end() :])
        entry_end = (
            releases[0].end() + following.start()
            if following is not None
            else len(text)
        )
        entry = text[releases[0].end() : entry_end]
        if re.search(r"(?m)^- \S", entry) is None:
            problems.append("target version entry must contain at least one change")
    if problems:
        return _failed("changelog", "; ".join(problems))
    return _passed("changelog", f"{path.name} records {version}")


def _invalid_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return True
    return False


def _check_release_notes(repo_root: Path, notes: Path, version: str, tag: str) -> PreflightCheck:
    notes_path = notes if notes.is_absolute() else repo_root / notes
    if not notes_path.exists():
        return _failed("release_notes", f"{notes_path} is missing")

    problems = []
    if notes_path.name != f"{tag}.md":
        problems.append(f"filename must be {tag}.md")
    text = notes_path.read_text(encoding="utf-8")
    if tag not in text:
        problems.append(f"content must mention {tag}")
    if f"Package version: `{version}`" not in text:
        problems.append(f"content must include Package version: `{version}`")
    if problems:
        return _failed("release_notes", "; ".join(problems))
    try:
        display_path = notes_path.relative_to(repo_root)
    except ValueError:
        display_path = notes_path
    return _passed("release_notes", f"{display_path} matches {tag}")


def _check_git_state(repo_root: Path, tag: str, runner: CommandRunner) -> Sequence[PreflightCheck]:
    checks: List[PreflightCheck] = []
    status = runner(["git", "status", "--porcelain"], repo_root)
    if status.returncode != 0:
        checks.append(_failed("git_status", f"git status failed with exit {status.returncode}; run git status directly for details"))
    elif status.stdout.strip():
        checks.append(_failed("git_status", "working tree is not clean"))
    else:
        checks.append(_passed("git_status", "working tree is clean"))

    local_tag = runner(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], repo_root)
    if local_tag.returncode == 0:
        checks.append(_failed("tag_available", f"local tag {tag} already exists"))
        return checks
    if local_tag.returncode != 1:
        checks.append(_failed("tag_available", "local tag availability could not be determined"))
        return checks

    remote_tag = runner(["git", "ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/{tag}"], repo_root)
    if remote_tag.returncode == 0:
        checks.append(_failed("tag_available", f"remote tag {tag} already exists"))
    elif remote_tag.returncode == 2:
        checks.append(_passed("tag_available", f"tag {tag} is available"))
    else:
        checks.append(_failed("tag_available", f"remote tag check failed with exit {remote_tag.returncode}; run git ls-remote directly for details"))
    return checks


def _check_verification_commands(
    repo_root: Path, commands: Iterable[CommandSpec], runner: CommandRunner
) -> Sequence[PreflightCheck]:
    checks = []
    for spec in commands:
        result = runner(spec.command, repo_root)
        check_name = f"command:{spec.name}"
        command_text = " ".join(spec.command)
        evidence_note = ""
        if spec.evidence_path is not None:
            command_text = shlex.join(spec.command)
            evidence_note = f"; baseline report if produced by this attempt: {str(spec.evidence_path)!r}"
        if result.returncode == 0:
            checks.append(_passed(check_name, f"{command_text} passed{evidence_note}"))
        elif evidence_note:
            checks.append(_failed(check_name, f"{command_text} failed with exit {result.returncode}{evidence_note}"))
        else:
            checks.append(_failed(
                check_name,
                f"{command_text} failed with exit {result.returncode}; run the check directly for details",
            ))
    return checks


def _run_command(command: Sequence[str], cwd: Path, *, timeout_seconds=_GIT_TIMEOUT_SECONDS) -> CommandResult:
    """Drain Git stdout without retaining more than the fixed byte limit."""
    if os.name != "posix" or not callable(getattr(os, "killpg", None)):
        return _run_git_without_posix_deadline(command, cwd)
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        return CommandResult(124, "", "")
    limit = min(_GIT_TIMEOUT_SECONDS, timeout_seconds)
    deadline = time.monotonic() + limit
    captured = bytearray()
    overflow = False
    environment = _command_environment(cwd)
    environment["GIT_TERMINAL_PROMPT"] = "0"
    process = subprocess.Popen(command, cwd=str(cwd), env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    selector = None
    try:
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0 or not selector.select(remaining_time):
                raise subprocess.TimeoutExpired(command, limit)
            chunk = os.read(process.stdout.fileno(), _GIT_READ_CHUNK_BYTES)
            if not chunk:
                break
            if not overflow:
                remaining = MAX_GIT_OUTPUT_BYTES - len(captured)
                captured.extend(chunk[:remaining])
                overflow = len(chunk) > remaining
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0:
            raise subprocess.TimeoutExpired(command, limit)
        returncode = process.wait(timeout=remaining_time)
    except subprocess.TimeoutExpired:
        _stop_git_process(process)
        return CommandResult(124, "", "")
    except BaseException:
        if process.returncode is None:
            _stop_git_process(process)
        raise
    finally:
        if selector is not None:
            selector.close()
        process.stdout.close()
    if time.monotonic() >= deadline:
        return CommandResult(124, "", "")
    if overflow:
        return CommandResult(_GIT_OUTPUT_REJECTED, "", "")
    try:
        stdout = captured.decode("utf-8")
    except UnicodeDecodeError:
        return CommandResult(_GIT_OUTPUT_REJECTED, "", "")
    return CommandResult(returncode, stdout, "")


def _stop_git_process(process) -> None:
    try:
        if process.pid <= 1:
            raise _GitCleanupError()
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=_GIT_REAP_SECONDS)
    except BaseException:
        raise _GitCleanupError() from None


def _run_git_without_posix_deadline(command: Sequence[str], cwd: Path) -> CommandResult:
    """Preserve legacy behavior where safe POSIX process groups are unavailable."""
    captured = bytearray()
    overflow = False
    with subprocess.Popen(command, cwd=str(cwd), env=_command_environment(cwd),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        while True:
            chunk = process.stdout.read(_GIT_READ_CHUNK_BYTES)
            if not chunk:
                break
            if not overflow:
                remaining = MAX_GIT_OUTPUT_BYTES - len(captured)
                captured.extend(chunk[:remaining])
                overflow = len(chunk) > remaining
        returncode = process.wait()
    if overflow:
        return CommandResult(_GIT_OUTPUT_REJECTED, "", "")
    try:
        return CommandResult(returncode, captured.decode("utf-8"), "")
    except UnicodeDecodeError:
        return CommandResult(_GIT_OUTPUT_REJECTED, "", "")


def _run_verification_command(command: Sequence[str], cwd: Path) -> CommandResult:
    """Discard child output instead of retaining or publishing arbitrary logs."""
    completed = subprocess.run(command, cwd=str(cwd), env=_command_environment(cwd),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return CommandResult(completed.returncode, "", "")


def _command_environment(cwd: Path):
    env = os.environ.copy()
    src_path = str(cwd / "src")
    if (cwd / "src").exists():
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = src_path if not existing else f"{src_path}{os.pathsep}{existing}"
    return env


def _print_text_result(result: PreflightResult) -> None:
    skipped = any(check.status == "skipped" for check in result.checks)
    overall = "FAIL" if not result.ok else ("PARTIAL" if skipped else "PASS")
    mode = "dry-run" if result.dry_run else "read-only"
    print(f"{overall} release preflight for {result.tag} ({mode})")
    for check in result.checks:
        print(f"{check.status.upper()} {check.name}: {check.message}")
    if skipped:
        print("NOTE: skipped checks are not release evidence.")


def _passed(name: str, message: str) -> PreflightCheck:
    return PreflightCheck(name, "passed", message)


def _failed(name: str, message: str) -> PreflightCheck:
    return PreflightCheck(name, "failed", message)


def _skipped(name: str, message: str) -> PreflightCheck:
    return PreflightCheck(name, "skipped", message)


if __name__ == "__main__":
    raise SystemExit(main())
