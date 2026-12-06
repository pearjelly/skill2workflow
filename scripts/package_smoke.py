#!/usr/bin/env python3
"""Build a wheel and verify it without importing from the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import venv
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from pathlib import PurePosixPath
from http.server import BaseHTTPRequestHandler
from typing import Callable, Dict, List, Optional


if __package__:
    from . import _wheel_build as wheel_build
    from .quickstart_input_smoke import require_input_checks
    from .smoke_http_fixture import HTTPServer
    from .skill2workflow_testing.service import SmokeCLI
    from .workspace_smoke import command_environment, running_workspace, workspace_response
else:  # Direct checkout script.
    import _wheel_build as wheel_build
    from quickstart_input_smoke import require_input_checks
    from smoke_http_fixture import HTTPServer
    from skill2workflow_testing.service import SmokeCLI
    from workspace_smoke import command_environment, running_workspace, workspace_response

_run = wheel_build.run_command
_run_offline_pip = wheel_build.run_offline_pip

try:
    from release_manifest import (
        inspect_release_wheel,
        qualification_receipt,
        read_release_receipt,
        same_receipt,
        verify_current_wheel_sources,
        write_release_manifest,
    )
    from release_sbom import build_runtime_sbom, sbom_wheel_sha256, spdx_from_manifest, write_release_sbom
except ImportError:  # pragma: no cover - exercised when imported as scripts.package_smoke
    from scripts.release_manifest import (
        inspect_release_wheel,
        qualification_receipt,
        read_release_receipt,
        same_receipt,
        verify_current_wheel_sources,
        write_release_manifest,
    )
    from scripts.release_sbom import build_runtime_sbom, sbom_wheel_sha256, spdx_from_manifest, write_release_sbom


DEFAULT_WORK_DIR = Path("/tmp/skill2workflow-package-smoke")
MATURITY_CLASSIFIER = "Development Status :: 4 - Beta"
HELP_CHECK_WORKERS = 4
APACHE_2_0_LICENSE_SHA256 = (
    "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
)
REQUIRED_CONSOLE_COMMANDS = (
    "example-skill",
    "example-input",
    "validate",
    "diff",
    "authoring-export",
    "authoring-verify",
    "authoring-repair",
    "authoring-bundle",
    "authoring-publish",
    "authoring-service-release-preflight",
    "authoring-service-release-target-review",
    "authoring-service-publish",
    "bundle-create",
    "bundle-verify",
    "bundle-export-dsl",
    "bundle-explain",
    "bundle-publish",
    "bundle-diff",
    "bundle-preflight",
    "bundle-run",
    "run",
    "resume",
    "publish",
    "promote",
    "workflow-diff",
    "workflow-artifacts",
    "audit-consistency",
    "run-published",
    "quickstart",
    "service-init",
    "service-token-rotate",
    "service-doctor",
    "sqlite-lock-probe",
    "service-go-live-check",
    "service-lark-tenant-credential-check",
    "systemd-unit",
    "service",
    "schedule-run-due",
    "backup",
    "backup-readiness",
    "backup-verify",
    "backup-list",
    "backup-retention-plan",
    "workflows",
    "schedules",
    "schedule-dispatches",
    "schedule-dispatch-review",
    "schedule-dispatch-review-get",
    "restore",
    "state-upgrade",
    "state-retention-apply",
    "audit-verify",
    "audit-evidence",
    "audit-evidence-verify",
    "cancel-run",
    "service-resume",
    "service-cancel",
    "service-show",
    "service-run-events",
    "service-runs",
    "service-run-page",
    "control-run-page",
    "service-recurring-schedules",
    "service-recurring-schedule-get",
    "service-recurring-schedule-add",
    "service-recurring-schedule-update",
    "service-recurring-schedule-update-receipt",
    "service-recurring-schedule-patch",
    "service-recurring-schedule-delete",
    "service-recurring-dispatches",
    "service-recurring-dispatch-page",
    "service-recurring-dispatch-review",
    "service-recurring-dispatch-review-get",
    "service-recurring-dispatch-find-run",
    "ui",
    "service-workflow-artifacts",
    "service-backup-readiness",
    "service-backup-inventory",
    "service-backup-inventory-page",
    "service-backup-retention-plan",
    "service-retention-readiness",
    "service-operational-readiness",
    "service-probe",
    "service-wait",
    "service-audit-integrity",
    "service-runtime-info",
    "service-workflows",
    "service-workflow-diff",
    "service-workflow-explain",
    "explain",
    "preflight",
    "service-workflow-preflight",
    "service-workflow-release-preflight",
    "service-workflow-release-target-review",
    "service-workflow-publish",
    "service-workflow-promote",
    "service-workflow-deprecate",
    "service-trigger",
    "service-schedule-enable",
    "service-schedule-disable",
    "service-support-bundle",
    "service-audit-consistency",
    "service-audit-events",
    "control-snapshot",
)


def run_package_smoke(repo_root: Path, work_dir: Path = DEFAULT_WORK_DIR, reset: bool = True, *,
                      stage_progress: bool = False, build_wheelhouse: Optional[Path] = None,
                      prepare_wheel=None, from_release=None, install_only=False, checks="all") -> Dict[str, object]:
    started = time.monotonic()

    def mark(stage: str) -> None:
        if stage_progress:
            print(f"package-stage {int((time.monotonic() - started) * 1000)}ms {stage}", file=sys.stderr, flush=True)

    mark("workspace")
    repo_root = Path(repo_root).resolve()
    if checks not in ("all", "operator", "runtime") or (checks != "all" and (not from_release or install_only or prepare_wheel)):
        raise ValueError("a partial qualification scope requires --from-release and cannot use --install-only")
    if prepare_wheel and from_release or install_only and not from_release:
        raise ValueError("choose one release input; --install-only requires --from-release")
    for supplied in (prepare_wheel, from_release):
        if supplied:
            original, output = Path(supplied).resolve(), Path(work_dir).resolve()
            if original.is_relative_to(output) or output.is_relative_to(original):
                raise ValueError("release input and qualification workspace must be separate")
    wheel_links = wheel_build.build_wheel_links(build_wheelhouse, work_dir) if build_wheelhouse is not None else None
    with wheel_build.smoke_workspace_session(repo_root, work_dir, kind='package', reset=reset) as workspace:
        receipt_path = workspace / "qualification.json"
        receipt_path.unlink(missing_ok=True)
        result = _run_package_in_workspace(repo_root, workspace, mark, wheel_links, build_wheelhouse,
                                           prepare_wheel, from_release, install_only, checks)
        if checks != "all":
            result["qualification_scope"] = checks
            write_release_manifest(receipt_path, qualification_receipt(checks, result["release_artifact_sha256"]))
    mark("report-ready")
    return result


def _create_package_venvs(build_dir: Path, runtime_dir: Path) -> None:
    """Seed both private environments before installing anything in either."""
    with ThreadPoolExecutor(max_workers=2) as workers:
        # Use separate builders and prefixes. No build/qualifier is admitted
        # until both creates have finished, even when one raises.
        creates = [workers.submit(venv.EnvBuilder(with_pip=True, clear=True, symlinks=os.name != "nt").create, path)
                   for path in (build_dir, runtime_dir)]
        for create in creates:
            create.result()


def _install_build_tools(python: Path, cwd: Path, wheel_links: Optional[List[str]]) -> str:
    run_pip = _run if wheel_links is None else _run_offline_pip
    return run_pip(wheel_build.install_command(python, wheel_links), cwd=cwd)


def _check_build_tools(source: Path) -> Dict[str, str]:
    links = wheel_build.build_wheel_links(source)
    with tempfile.TemporaryDirectory(prefix="skill2workflow-build-tools-") as tmp:
        root = Path(tmp)
        env = root / "venv"
        venv.EnvBuilder(with_pip=True, symlinks=os.name != "nt").create(env)
        python = wheel_build.venv_executable(env, "python")
        _install_build_tools(python, root, links)
        _run_offline_pip([str(python), "-m", "pip", "check"], cwd=root)
        return json.loads(_run([str(python), "-I", "-c",
                                "import json, setuptools.build_meta; from importlib.metadata import version; "
                                "print(json.dumps({name: version(name) for name in ('pip', 'setuptools')}))"],
                               cwd=root))


def _run_package_in_workspace(repo_root: Path, work_dir: Path, mark: Callable[[str], None],
                              wheel_links: Optional[List[str]], input_wheels: Optional[Path],
                              prepare_wheel=None, from_release=None, install_only=False, checks="all") -> Dict[str, object]:
    build_venv_dir = work_dir / "build-venv"
    venv_dir = work_dir / "venv"
    release_dir = Path(from_release).resolve() if from_release else work_dir
    wheel_dir = release_dir / "wheelhouse"
    isolated_dir = work_dir / "isolated"
    isolated_fixture = isolated_dir / "approval-flow.workflow.json"
    isolated_skill = isolated_dir / "approval-flow.SKILL.md"
    # Match python -m venv: POSIX links preserve standalone Python library paths;
    # Windows keeps its default copy behavior. Neither enables system packages.
    mark("environments")
    if prepare_wheel or from_release:
        venv.EnvBuilder(with_pip=True, clear=True, symlinks=os.name != "nt").create(venv_dir)
    else:
        _create_package_venvs(build_venv_dir, venv_dir)
    if not from_release:
        wheel_dir.mkdir(parents=True, exist_ok=True)
    isolated_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        repo_root / "examples" / "workflows" / "approval-flow.workflow.json",
        isolated_fixture,
    )
    shutil.copy2(
        repo_root / "examples" / "skills" / "approval-flow" / "SKILL.md",
        isolated_skill,
    )

    build_python = wheel_build.venv_executable(build_venv_dir, "python")
    python_bin = wheel_build.venv_executable(venv_dir, "python")
    console_script = wheel_build.venv_executable(venv_dir, "skill2workflow")

    def run_console(*arguments):
        return _run([str(console_script), *(str(value) for value in arguments)], cwd=isolated_dir)

    def read_console_json(*arguments, expected=None):
        report = json.loads(run_console(*arguments))
        if expected is not None and not _matches_evidence(report, expected, exact=False):
            raise RuntimeError(f"installed {arguments[0]} returned inconsistent evidence")
        return report

    tooling = build = ""
    run_pip = _run if wheel_links is None else _run_offline_pip
    if from_release:
        wheels = list(wheel_dir.glob("skill2workflow-*.whl"))
        if len(wheels) != 1 or wheels[0].is_symlink() or not wheels[0].is_file():
            raise ValueError("shared release must contain one skill2workflow wheel")
        wheel = wheels[0]
    elif prepare_wheel:
        wheel = wheel_dir / Path(prepare_wheel).name
        shutil.copy2(prepare_wheel, wheel)
        build_python = python_bin
    else:
        mark("build-tools")
        tooling = _install_build_tools(build_python, isolated_dir, wheel_links)
        mark("wheel-build")
        wheel, build = wheel_build.build_checkout_wheel(build_python, repo_root, wheel_dir, cwd=isolated_dir, run_pip=run_pip)
    mark("wheel-inspection")
    release_manifest, metadata = inspect_release_wheel(wheel)
    wheel_contents = _current_wheel_contents(release_manifest, metadata)
    verify_current_wheel_sources(release_manifest, repo_root)
    manifest_path = release_dir / "release-artifact-manifest.json"
    sbom_path = release_dir / "release-artifact-sbom.json"
    release_sbom = spdx_from_manifest(release_manifest)
    if from_release:
        if not same_receipt(read_release_receipt(manifest_path), release_manifest):
            raise ValueError("shared release manifest differs from the wheel")
        received = read_release_receipt(sbom_path)
        created = received["creationInfo"]["created"]
        if not created.endswith("Z") or datetime.fromisoformat(created[:-1] + "+00:00").tzinfo is None:
            raise ValueError("shared release SPDX creation time is invalid")
        release_sbom["creationInfo"]["created"] = created
        if not same_receipt(received, release_sbom):
            raise ValueError("shared release SPDX inventory differs from the wheel")
    else:
        write_release_manifest(manifest_path, release_manifest)
        write_release_sbom(sbom_path, release_sbom)
    mark("wheel-install")
    locked_runtime = repo_root / "requirements-runtime.txt"
    offline_lock = wheel_dir / "requirements.txt"
    distribution = release_manifest["distribution"]
    pinned = (locked_runtime.read_text(encoding="utf-8") +
              f"\nskill2workflow=={distribution['version']} --hash=sha256:{release_manifest['artifact']['sha256']}\n")
    if from_release:
        if offline_lock.read_text(encoding="utf-8") != pinned:
            raise ValueError("shared release requirements differ from the checkout and wheel")
    else:
        runtime_links = []
        if input_wheels is not None:
            for candidate in sorted(input_wheels.resolve().glob("*.whl")):
                if candidate.is_file() and not candidate.is_symlink():
                    runtime_links.extend(["--find-links", candidate.as_uri()])
        run_pip([str(build_python), "-m", "pip", "download", "--only-binary=:all:",
                 "--require-hashes", *runtime_links, "-r", str(locked_runtime), "-d", str(wheel_dir)], cwd=isolated_dir)
        offline_lock.write_text(pinned, encoding="utf-8")
    # Even a network-backed build must prove that the resulting wheelhouse
    # installs with disabled indexes, no cache and no ambient pip config.
    with tempfile.TemporaryDirectory(dir=isolated_dir) as tmp:
        report = Path(tmp) / "installation.json"
        install = _run_offline_pip(
            [str(python_bin), "-m", "pip", "install", "--no-index", "--find-links", str(wheel_dir),
             "--only-binary=:all:", "--require-hashes", "--force-reinstall", "-r", str(offline_lock),
             "--report", str(report)], cwd=isolated_dir)
        runtime_sbom = build_runtime_sbom(wheel_dir, json.loads(report.read_text(encoding="utf-8")))
    _run_offline_pip([str(python_bin), "-m", "pip", "check"], cwd=isolated_dir)
    runtime_receipt = wheel_dir / "bom.cdx.json"
    if from_release:
        if not same_receipt(read_release_receipt(runtime_receipt), runtime_sbom):
            raise ValueError("shared release CycloneDX inventory differs from the offline installation")
    else:
        write_release_sbom(runtime_receipt, runtime_sbom)
    if checks == "runtime":
        mark("installed-runtime")
        _qualify_isolated_checks(("installed runtime and trigger qualification failed",
                                  _installed_runtime_checks(repo_root, python_bin, console_script, isolated_dir)))
    if prepare_wheel or install_only or checks == "runtime":
        return {"ok": True, "wheel": str(wheel), "release_artifact_sha256": release_manifest["artifact"]["sha256"],
                "offline_wheelhouse": str(wheel_dir), "runtime_sbom": str(runtime_receipt),
                "console_script": str(console_script), "python": str(python_bin), "install_mode": "wheel"}
    mark("cli-help")
    installed_metadata = json.loads(
        _run(
            [
                str(python_bin),
                "-c",
                (
                    "import importlib.metadata as metadata, json; "
                    "distribution=metadata.metadata('skill2workflow'); "
                    "print(json.dumps({'version': metadata.version('skill2workflow'), "
                    "'classifiers': distribution.get_all('Classifier') or []}))"
                ),
            ],
            cwd=isolated_dir,
        )
    )
    version = str(installed_metadata.get("version", ""))
    classifiers = installed_metadata.get("classifiers", [])
    if not isinstance(classifiers, list) or MATURITY_CLASSIFIER not in classifiers:
        raise RuntimeError(
            f"installed wheel metadata must include {MATURITY_CLASSIFIER}"
        )
    help_output = run_console("--help")
    if "usage:" not in help_output:
        raise RuntimeError("installed skill2workflow --help did not print usage text")
    version_output = run_console("--version").strip()
    if version_output != f"skill2workflow {version}":
        raise RuntimeError(
            "installed skill2workflow --version did not match wheel metadata"
        )
    required_help_status = _qualify_installed_command_help(console_script, isolated_dir)
    go_live_help = run_console("service-go-live-check", "--help")
    if "--verify-lark-tenant-credential" not in go_live_help:
        raise RuntimeError(
            "installed service-go-live-check is missing the Feishu credential preflight option"
        )
    mark("sqlite-and-readers")
    _qualify_installed_sqlite_and_readers(repo_root, python_bin, console_script, isolated_fixture, isolated_dir)
    mark("service-bootstrap")
    bootstrap_root = isolated_dir / "service-bootstrap"
    bootstrap_output = run_console("service-init", "--root", bootstrap_root, "--port", "0")
    bootstrap_result = json.loads(bootstrap_output)
    bootstrap_config = Path(str(bootstrap_result.get("config_file", ""))).resolve()
    bootstrap_secret_path = Path(
        str(bootstrap_result.get("token_file", ""))
    ).resolve()
    bootstrap_root = bootstrap_root.resolve()
    if (
        bootstrap_result.get("status") != "initialized"
        or bootstrap_root not in bootstrap_config.parents
        or bootstrap_root not in bootstrap_secret_path.parents
        or not bootstrap_config.is_file()
        or not bootstrap_secret_path.is_file()
    ):
        raise RuntimeError("installed service-init did not create its declared workspace")
    bootstrap_secret = bootstrap_secret_path.read_text(encoding="utf-8").strip()
    if (
        len(bootstrap_secret.encode("utf-8")) < 32
        or bootstrap_secret in bootstrap_output
    ):
        raise RuntimeError("installed service-init did not preserve secret redaction")
    rotate_output = run_console("service-token-rotate", "--config", bootstrap_config)
    rotate_result = json.loads(rotate_output)
    rotated_secret = bootstrap_secret_path.read_text(encoding="utf-8").strip()
    if (
        rotate_result.get("status") != "rotated"
        or rotated_secret == bootstrap_secret
        or len(rotated_secret.encode("utf-8")) < 32
        or rotated_secret in rotate_output
    ):
        raise RuntimeError("installed service-token-rotate did not preserve secret redaction")
    bootstrap_secret = rotated_secret
    doctor_output = run_console("service-doctor", "--config", bootstrap_config)
    doctor_result = json.loads(doctor_output)
    doctor_checks = doctor_result.get("checks", [])
    if (
        doctor_result.get("status") != "ready"
        or [check.get("id") for check in doctor_checks]
        != ["config", "auth", "credentials", "state", "bind"]
        or not all(check.get("status") == "passed" for check in doctor_checks)
        or bootstrap_secret in doctor_output
    ):
        raise RuntimeError("installed service-doctor did not validate its generated workspace")
    doctor_text = run_console("service-doctor", "--config", bootstrap_config, "--format", "text")
    if (
        not doctor_text.startswith("Service pre-start checks: READY\n")
        or "does not reserve the port" not in doctor_text
        or str(bootstrap_config) in doctor_text
        or bootstrap_secret in doctor_text
    ):
        raise RuntimeError("installed service-doctor terminal checklist failed qualification")
    systemd_unit_status = _qualify_systemd_unit(
        console_script,
        isolated_dir,
        bootstrap_config,
        console_script,
    )
    mark("live-ui")
    _qualify_installed_live_ui(repo_root, python_bin, console_script, isolated_dir, bootstrap_secret_path)
    mark("runtime-and-authoring" if checks == "all" else "authoring")
    quickstart_input_checks = _qualify_installed_runtime_and_authoring(
        repo_root, python_bin, console_script, isolated_dir, include_runtime=checks == "all")
    # The static exclusion check temporarily writes under the installed asset root.
    mark("static-ui")
    _qualify_installed_ui_static(repo_root, console_script, isolated_dir)
    mark("artifact-round-trip")
    validate_output = run_console("validate", isolated_fixture, "--format", "json")
    validate_result = json.loads(validate_output)
    if not validate_result.get("valid"):
        raise RuntimeError(f"installed skill2workflow validate returned invalid result: {validate_output}")
    bundle_control_state_dir = _qualify_artifact_archives(read_console_json, isolated_skill, isolated_fixture)
    audit_evidence_path = isolated_dir / "audit-evidence" / "window.json"
    evidence = read_console_json("audit-evidence", "--state-dir", bundle_control_state_dir, "--output", audit_evidence_path,
                                 "--max-items", "10", expected={"output": str(audit_evidence_path)})
    if (type(evidence.get("event_count")) is not int or evidence["event_count"] <= 0
            or type(evidence.get("truncated")) is not bool or not _is_sha256(evidence.get("head_digest"))
            or not audit_evidence_path.is_file()):
        raise RuntimeError("installed audit evidence export did not preserve its contract")
    expected_audit = {"schema_version": "skill2workflow-audit-evidence-verification-0.1.0", "valid": True,
                      **{field: evidence[field] for field in ("event_count", "truncated", "head_digest")}}
    verified_audit = read_console_json("audit-evidence-verify", audit_evidence_path, expected=expected_audit)
    strict_audit = read_console_json("audit-evidence-verify", audit_evidence_path, "--check-page-consistency")
    if not _matches_evidence(strict_audit, verified_audit):
        raise RuntimeError("installed audit evidence verification reports disagree")
    _run(
        [
            str(python_bin),
            "-c",
            (
                "import pathlib, skill2workflow, sys; "
                "from skill2workflow.backup import create_state_backup; "
                "from skill2workflow.retention import inspect_state_retention; "
                "from skill2workflow.quickstart import initialize_quickstart_workspace; "
                "from skill2workflow.live_snapshot import fetch_live_control_snapshot; "
                "from skill2workflow.service import RuntimeService; "
                "from skill2workflow.service_bootstrap import initialize_service_workspace; "
                "from skill2workflow.service_doctor import diagnose_service; "
                "source=pathlib.Path(sys.argv[1]).resolve(); "
                "installed=pathlib.Path(skill2workflow.__file__).resolve(); "
                "assert installed != source and source not in installed.parents"
            ),
            str(repo_root),
        ],
        cwd=isolated_dir,
    )

    return {
        "ok": True,
        "work_dir": str(work_dir),
        "venv": str(venv_dir),
        "python": str(python_bin),
        "console_script": str(console_script),
        "wheel": str(wheel),
        "package": "skill2workflow",
        "version": version,
        "maturity_classifier": MATURITY_CLASSIFIER,
        "install_mode": "wheel",
        "isolated_from_source": True,
        "required_console_commands": list(REQUIRED_CONSOLE_COMMANDS),
        "service_bootstrap_status": True,
        "service_token_rotation_status": True,
        "service_doctor_status": True,
        "sqlite_lock_probe_status": True,
        "sqlite_literal_path_status": True,
        "audit_snapshot_status": True,
        "go_live_preflight_option_status": True,
        "systemd_unit_status": systemd_unit_status,
        "live_snapshot_status": True,
        "ui_status": True,
        "ui_cursor_boundary_status": True,
        "release_manifest_status": True,
        "release_manifest_file_count": len(release_manifest["files"]),
        "release_artifact_sha256": release_manifest["artifact"]["sha256"],
        "release_sbom_status": True,
        "runtime_sbom": str(wheel_dir / "bom.cdx.json"),
        "offline_wheelhouse": str(wheel_dir),
        "release_sbom_file_count": len(release_sbom["files"]),
        "release_sbom_wheel_sha256": sbom_wheel_sha256(release_sbom),
        **wheel_contents,
        "tooling_command": tooling.splitlines()[-1] if tooling.splitlines() else "",
        "build_command": build.splitlines()[-1] if build.splitlines() else "",
        "install_command": install.splitlines()[-1] if install.splitlines() else "",
        "help_contains_usage": True,
        "version_matches_metadata": True,
        "required_command_help_contains_usage": required_help_status,
        "validate_status": True,
        "compile_review_status": True,
        "quickstart_input_checks": quickstart_input_checks,
        "authoring_artifact_status": True,
        "authoring_repair_preflight_status": True,
        "authoring_repair_status": True,
        "authoring_bundle_status": True,
        "authoring_publish_status": True,
        "bundle_status": True,
        "bundle_publish_status": True,
        "bundle_diff_status": True,
        "bundle_preflight_status": True,
        "bundle_run_status": True,
        "bundle_summary_status": True,
        "audit_evidence_status": True,
        "audit_evidence_verification_status": True,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="package_smoke", description="Build and verify an isolated wheel locally.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    parser.add_argument("--no-reset", action="store_true", help="Keep existing package smoke work directory contents.")
    parser.add_argument("--stage-progress", action="store_true",
                        help="Print fixed stage names and elapsed milliseconds to stderr; stdout remains the final JSON.")
    parser.add_argument("--check-build-tools", type=Path, metavar="DIR",
                        help=f"Check trusted local pip/setuptools wheels without building. Set {wheel_build.BUILD_WHEELHOUSE_ENV} "
                             "to the same directory for offline package qualification.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--prepare-wheel", type=Path, metavar="WHEEL",
                        help="Prepare the offline release, receipts and SBOMs from an existing project wheel.")
    source.add_argument("--from-release", type=Path, metavar="DIR",
                        help="Qualify an existing offline release against this checkout without rebuilding it.")
    parser.add_argument("--install-only", action="store_true",
                        help="Stop after verifying and installing --from-release for an independent installed drill.")
    parser.add_argument("--checks", choices=("all", "operator", "runtime"), default="all",
                        help="For a shared release, run all checks or one independently reported qualification group.")
    args = parser.parse_args(argv)
    if args.check_build_tools and args.checks != "all":
        parser.error("--checks requires installed wheel qualification")

    if args.check_build_tools is not None:
        result = _check_build_tools(args.check_build_tools)
    else:
        result = run_package_smoke(args.repo_root, args.work_dir, reset=not args.no_reset,
                                   stage_progress=args.stage_progress,
                                   build_wheelhouse=wheel_build.configured_wheelhouse(),
                                   prepare_wheel=args.prepare_wheel, from_release=args.from_release,
                                   install_only=args.install_only, checks=args.checks)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _qualify_installed_command_help(console_script: Path, isolated_dir: Path) -> bool:
    """Run every actual read-only CLI command, admitting at most four at once."""
    with ThreadPoolExecutor(max_workers=HELP_CHECK_WORKERS) as workers:
        for start in range(0, len(REQUIRED_CONSOLE_COMMANDS), HELP_CHECK_WORKERS):
            batch = REQUIRED_CONSOLE_COMMANDS[start:start + HELP_CHECK_WORKERS]
            futures = [workers.submit(_run, [str(console_script), command, '--help'], cwd=isolated_dir)
                       for command in batch]
            # Input order keeps failures deterministic. No later batch is
            # admitted after failure; the context drains already-started work.
            for command, future in zip(batch, futures, strict=True):
                if 'usage:' not in future.result():
                    raise RuntimeError(f'installed skill2workflow {command} --help did not print usage text')
    return True


def _qualify_installed_sqlite_probe(console_script: Path, isolated_dir: Path) -> bool:
    """Check the installed command contract, not the host's SQLite safety."""
    command, environment = command_environment(console_script)
    cli = SmokeCLI(command, isolated_dir, environment)
    with tempfile.TemporaryDirectory(prefix="sqlite-probe-smoke-", dir=isolated_dir) as directory:
        parent = Path(directory)
        marker = parent / "existing-state"
        marker.write_text("untouched", encoding="utf-8")
        completed = cli.run("sqlite-lock-probe", "--iterations", "3", "--temp-dir", parent, timeout=30)
        try:
            report = json.loads(completed.stdout)
        except (ValueError, TypeError):
            raise RuntimeError("installed SQLite probe did not return a valid report") from None
        fields = {"schema_version", "outcome", "python_version", "sqlite_version", "sqlite_source_id",
                  "iterations_per_worker", "readers", "writers", "reads_completed", "writes_completed",
                  "integrity", "committed_writes_match", "failure"}
        if (not isinstance(report, dict) or set(report) != fields
                or report.get("schema_version") != "skill2workflow-sqlite-lock-probe-0.1.0"
                or report.get("iterations_per_worker") != 3 or report.get("readers") != 2 or report.get("writers") != 2
                or type(report.get("reads_completed")) is not int or not 0 <= report["reads_completed"] <= 6
                or type(report.get("writes_completed")) is not int or not 0 <= report["writes_completed"] <= 6
                or report.get("integrity") not in ("ok", "failed", "not_checked")
                or (report.get("committed_writes_match") is not None
                    and type(report.get("committed_writes_match")) is not bool)
                or completed.stderr or str(parent) in completed.stdout
                or list(parent.iterdir()) != [marker] or marker.read_text(encoding="utf-8") != "untouched"):
            raise RuntimeError("installed SQLite probe did not preserve its bounded report contract")
        if report["outcome"] == "no_failure_observed":
            if (completed.returncode != 0 or report["failure"] is not None
                    or report["reads_completed"] != 6 or report["writes_completed"] != 6
                    or report["integrity"] != "ok" or report["committed_writes_match"] is not True):
                raise RuntimeError("installed SQLite probe returned an inconsistent success")
        elif report["outcome"] == "error_observed":
            failure = report["failure"]
            if (completed.returncode != 1 or not isinstance(failure, dict)
                    or set(failure) != {"operation", "category", "sqlite_errorcode", "indicator", "indicator_source"}):
                raise RuntimeError("installed SQLite probe returned an inconsistent failure")
        else:
            raise RuntimeError("installed SQLite probe could not complete")
        completed = cli.run("sqlite-lock-probe", "--wal-read", "--temp-dir", parent, timeout=30)
        try:
            wal_report = json.loads(completed.stdout)
        except (ValueError, TypeError):
            raise RuntimeError("installed WAL read probe did not return a valid report") from None
        _verify_installed_wal_probe(wal_report, completed, parent, marker)
    return True


def _verify_installed_wal_probe(report, completed, parent: Path, marker: Path) -> None:
    """Require a real coherent live snapshot without assuming cold support."""
    fields = {"schema_version", "outcome", "python_version", "sqlite_version", "sqlite_source_id",
              "cold_read", "live_snapshot", "failure"}
    if (not isinstance(report, dict) or set(report) != fields
            or report["schema_version"] != "skill2workflow-sqlite-wal-read-probe-0.1.0"
            or report["failure"] is not None or completed.stderr or str(parent) in completed.stdout
            or list(parent.iterdir()) != [marker] or marker.read_text(encoding="utf-8") != "untouched"):
        raise RuntimeError("installed WAL read probe did not preserve its bounded report contract")
    cold, live = report["cold_read"], report["live_snapshot"]
    if (not isinstance(cold, dict) or set(cold) != {"status", "wal_present_before", "shm_present_before", "failure"}
            or type(cold["wal_present_before"]) is not bool or type(cold["shm_present_before"]) is not bool
            or not isinstance(live, dict)
            or set(live) != {"status", "snapshot_stable", "fresh_read_sees_commit", "integrity", "failure"}
            or live["status"] != "passed" or live["snapshot_stable"] is not True
            or live["fresh_read_sees_commit"] is not True or live["integrity"] != "ok" or live["failure"] is not None):
        raise RuntimeError("installed WAL read probe did not verify the live snapshot")
    if cold["status"] == "passed":
        if completed.returncode == 0 and report["outcome"] == "no_failure_observed" and cold["failure"] is None:
            return
    elif cold["status"] == "failed":
        failure = cold["failure"]
        if (completed.returncode == 1 and report["outcome"] == "error_observed" and isinstance(failure, dict)
                and set(failure) == {"operation", "category", "sqlite_errorcode", "indicator", "indicator_source"}
                and failure["operation"] == "cold_read"):
            return
    raise RuntimeError("installed WAL read probe returned an inconsistent cold result")


def _qualify_installed_backup_uri_paths(
    python_bin: Path, console_script: Path, fixture: Path, isolated_dir: Path
) -> bool:
    """Exercise real installed backup and restore under URI-significant paths."""
    with tempfile.TemporaryDirectory(prefix="sqlite-path-smoke-", dir=isolated_dir) as directory:
        root = Path(directory)
        state = root / ("state?literal" if os.name != "nt" else "state#literal")
        backup = root / "backup#literal"
        restored = root / "restore%25 literal"
        publish = json.loads(_run(
            [str(console_script), "publish", str(fixture), "--state-dir", str(state), "--storage", "sqlite"],
            cwd=isolated_dir,
        ))
        _run([str(python_bin), "-c",
              "from pathlib import Path; import sys; from skill2workflow.schedules import RecurringScheduleStore; "
              "RecurringScheduleStore(Path(sys.argv[1]))", str(state)], cwd=isolated_dir)
        created = json.loads(_run(
            [str(console_script), "backup", "--state-dir", str(state), "--output-dir", str(backup)],
            cwd=isolated_dir,
        ))
        verified = json.loads(_run(
            [str(console_script), "backup-verify", "--backup-dir", str(backup)], cwd=isolated_dir,
        ))
        restored_report = json.loads(_run(
            [str(console_script), "restore", "--backup-dir", str(backup), "--state-dir", str(restored)],
            cwd=isolated_dir,
        ))
        workflows = json.loads(_run(
            [str(console_script), "workflows", "--state-dir", str(restored), "--storage", "sqlite"],
            cwd=isolated_dir,
        ))
        if (publish.get("status") != "published" or created.get("status") != "created"
                or verified.get("status") != "valid" or restored_report.get("status") != "restored"
                or set(root.iterdir()) != {state, backup, restored}
                or not isinstance(workflows, list)
                or not any(isinstance(item, dict) and item.get("workflow_id") == "workflow_approval_flow"
                           for item in workflows)):
            raise RuntimeError("installed SQLite backup did not preserve literal paths and workflow state")
    return True


def _qualify_artifact_archives(read_console_json, isolated_skill, isolated_fixture):
    # The authored Skill and the already-compiled fixture own separate artifacts
    # and state. Observe errors in their original order and drain both on failure.
    with ThreadPoolExecutor(max_workers=1) as worker:
        bundle = worker.submit(_qualify_fixture_bundle, read_console_json, isolated_fixture)
        authoring_bundle_path = _qualify_authoring_artifacts(read_console_json, isolated_skill)
        bundle_path, bundle_control_state_dir, summary = bundle.result()
    if not authoring_bundle_path.is_file() or not bundle_path.is_file() or not _is_sha256(summary["bundle_run"].get("bundle_sha256")):
        raise RuntimeError("installed bundle commands did not preserve the archive evidence")
    return bundle_control_state_dir


def _qualify_authoring_artifacts(read_console_json, isolated_skill):
    isolated_dir = isolated_skill.parent
    compiled_skill_workflow = isolated_dir / "compiled-approval-flow.workflow.json"
    authoring_artifact_dir = isolated_dir / "authoring-artifacts"
    authoring_repair_backup_dir = isolated_dir / "authoring-artifacts-before-repair"
    authoring_bundle_path = isolated_dir / "authoring-artifacts.s2w"
    authoring_publish_state_dir = isolated_dir / "authoring-publish-control"
    compile_review = read_console_json(
        "compile", isolated_skill,
        "--output", compiled_skill_workflow,
        "--review",
    )
    compiled_skill_validation = read_console_json("validate", compiled_skill_workflow, "--format", "json")
    if not isinstance(compile_review, dict) or not isinstance(
        compiled_skill_validation, dict
    ):
        raise RuntimeError("installed skill2workflow compile review did not return objects")
    if (
        compile_review.get("schema_version")
        != "skill2workflow-skill-compile-review-0.1.0"
        or set(compile_review)
        != {
            "schema_version",
            "ordered_step_count",
            "executable_node_count",
            "human_gate_count",
            "verification_node_count",
            "hard_gate_count",
            "notices",
        }
        or not all(
            isinstance(compile_review.get(field), int)
            and not isinstance(compile_review.get(field), bool)
            and 0 <= compile_review[field] <= 10000
            for field in (
                "ordered_step_count",
                "executable_node_count",
                "human_gate_count",
                "verification_node_count",
                "hard_gate_count",
            )
        )
        or not isinstance(compile_review.get("notices"), list)
        or len(compile_review["notices"]) > compile_review["executable_node_count"] + 3
        or not all(isinstance(notice, str) for notice in compile_review["notices"])
        or any(
            notice
            not in {
                "checklist_not_found",
                "human_gate_not_inferred",
                "verification_not_inferred",
            } and not re.fullmatch(r"inferred_node:[1-9][0-9]*:(step|human_gate|verification):[^:\r\n]*", notice)
            for notice in compile_review["notices"]
        )
        or len(set(compile_review["notices"])) != len(compile_review["notices"])
        or not compiled_skill_workflow.is_file()
        or not compiled_skill_validation.get("valid")
    ):
        raise RuntimeError("installed skill2workflow compile review did not preserve its contract")
    files = ["workflow.json", "workflow.litegraph.json", "compile-review.json", "manifest.json"]
    read_console_json("authoring-export", isolated_skill, "--output-dir", authoring_artifact_dir, expected={
        "schema_version": "skill2workflow-authoring-artifacts-result-0.1.0", "status": "created", "valid": True, "files": files,
    })
    if (authoring_artifact_dir / "SKILL.md").exists() or not all((authoring_artifact_dir / name).is_file() for name in files):
        raise RuntimeError("installed authoring export did not create the required artifact set")
    read_console_json("validate", authoring_artifact_dir / "workflow.json", "--format", "json", expected={"valid": True})
    verified = {"schema_version": "skill2workflow-authoring-artifacts-verification-0.1.0",
                "valid": True, "files": len(files), "errors": []}
    read_console_json("authoring-verify", authoring_artifact_dir, expected=verified)
    repair = ("authoring-repair", isolated_skill, authoring_artifact_dir, "--backup-dir", authoring_repair_backup_dir)
    read_console_json(*repair, "--dry-run", expected={
        "schema_version": "skill2workflow-authoring-artifacts-repair-preflight-0.1.0",
        "status": "ready", "valid": True, "previous_valid": True,
    })
    if authoring_repair_backup_dir.exists():
        raise RuntimeError("installed authoring repair dry run created a backup")
    (authoring_artifact_dir / "workflow.json").write_text("{}", encoding="utf-8")
    read_console_json(*repair, expected={
        "schema_version": "skill2workflow-authoring-artifacts-repair-result-0.1.0",
        "status": "repaired", "valid": True, "previous_valid": False,
    })
    read_console_json("authoring-verify", authoring_artifact_dir, expected=verified)
    published = read_console_json("authoring-publish", authoring_artifact_dir,
                                  "--state-dir", authoring_publish_state_dir, "--storage", "sqlite",
                                  expected={"status": "published"})
    if not (isinstance(published.get("workflow_id"), str) and published["workflow_id"]
            and authoring_repair_backup_dir.is_dir() and authoring_publish_state_dir.is_dir()):
        raise RuntimeError("installed authoring repair or publication did not preserve the workspace")
    created = {"status": "created", "valid": True}
    read_console_json("authoring-bundle", authoring_artifact_dir, "--output", authoring_bundle_path, expected=created)
    read_console_json("bundle-verify", authoring_bundle_path, expected={"valid": True, "errors": []})
    return authoring_bundle_path


def _qualify_fixture_bundle(read_console_json, isolated_fixture):
    isolated_dir = isolated_fixture.parent
    bundle_path = isolated_dir / "approval-flow.s2w"
    read_console_json("bundle-create", isolated_fixture, "--output", bundle_path, expected={"status": "created", "valid": True})
    read_console_json("bundle-verify", bundle_path, expected={"valid": True})
    bundle_control_state_dir = isolated_dir / "bundle-control"
    read_console_json("bundle-publish", bundle_path, "--state-dir", bundle_control_state_dir,
                      "--storage", "sqlite", expected={"status": "published"})
    read_console_json("bundle-diff", bundle_path, bundle_path, expected={"changed": False})
    read_console_json("bundle-preflight", bundle_path, expected={"ready": True})
    read_console_json("bundle-run", bundle_path, "--state-dir", isolated_dir / "bundle-run-control",
                      "--storage", "sqlite", expected={"status": "waiting"})
    summary = read_console_json("bundle-run", bundle_path, "--summary", "--state-dir", isolated_dir / "bundle-summary-control",
                                "--storage", "sqlite", expected={
                                    "schema_version": "skill2workflow-workflow-bundle-summary-0.1.0", "status": "waiting",
                                    "bundle_run": {"bundle_verified": True, "side_effects_authorized": False},
                                })
    return bundle_path, bundle_control_state_dir, summary


def _installed_suite(repo_root, python_bin, isolated_dir, group, partition=None):
    script = repo_root / "tests" / "compat" / "installed.py"
    command = [str(python_bin), "-I", str(script), group]
    if partition is not None:
        if type(partition) is not int or partition not in (0, 1):
            raise ValueError("invalid installed runtime test partition")
        command.append(str(partition))
    _run(command, cwd=isolated_dir)
    return True


def _installed_runtime_checks(repo_root, python_bin, console_script, isolated_dir):
    args = (repo_root, python_bin, isolated_dir)
    console_args = (repo_root, console_script, isolated_dir)
    # Start the longest independent subprocesses first. The runtime partitions
    # read the same installed inventory and execute disjoint cases.
    return (
        (_installed_suite, (*args, "runtime", 1)), (_installed_suite, (*args, "triggers")),
        (_installed_suite, (*args, "runtime", 0)), (_installed_suite, (*args, "release")),
        (_qualify_installed_http_assertions, console_args), (_qualify_installed_skill_http_actions, console_args),
    )


def _qualify_installed_sqlite_and_readers(repo_root, python_bin, console_script, fixture, isolated_dir):
    probes = (
        (_qualify_installed_sqlite_probe, (console_script, isolated_dir)),
        (_qualify_installed_backup_uri_paths, (python_bin, console_script, fixture, isolated_dir)),
    )
    readers = ((_installed_suite, (repo_root, python_bin, isolated_dir, group))
               for group in ("audit", "readers", "comments"))
    return _qualify_isolated_checks(("installed SQLite qualification failed", probes),
                                    ("installed reader qualification failed", readers))


def _qualify_installed_live_ui(repo_root, python_bin, console_script, isolated_dir, token_file):
    checks = (
        (_qualify_live_snapshot, (console_script, isolated_dir, token_file)),
        (_qualify_installed_ui, (console_script, isolated_dir)),
        (_installed_suite, (repo_root, python_bin, isolated_dir, "ui")),
    )
    _qualify_isolated_checks(("installed live UI qualification failed", checks))


def _is_sha256(value: object) -> bool:
    digest = str(value or "")
    return len(digest) == 64 and all(
        character in "0123456789abcdef" for character in digest
    )


def _qualify_live_snapshot(
    console_script: Path,
    isolated_dir: Path,
    token_file: Path,
) -> bool:
    """Run the installed CLI against one strict loopback snapshot response."""

    groups = ("workflows", "runs", "audit_events", "connectors", "version_comparisons")
    payload = {
        "schema_version": "skill2workflow-control-snapshot-0.1.0",
        "summary": {"workflow_count": 0, "run_count": 0, "audit_event_count": 0, "connector_count": 0,
                    "status_counts": {}, "run_status_counts": {}},
        **{group: [] for group in groups},
        "operator_insights": {},
        "window": {"max_items": 100, **{group: {"total": 0, "returned": 0, "truncated": False} for group in groups}},
    }
    expected_token = token_file.read_text(encoding="utf-8").strip()
    observed = {}

    class SnapshotHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            observed["path"] = self.path
            observed["authorization"] = self.headers.get("Authorization", "")
            data = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), SnapshotHandler)
    server.timeout = 2
    thread = threading.Thread(target=server.handle_request, daemon=True)
    output = isolated_dir / "installed-live-snapshot.json"
    thread.start()
    try:
        cli_output = _run(
            [
                str(console_script),
                "control-snapshot",
                "--service-url",
                f"http://127.0.0.1:{server.server_port}",
                "--auth-token-file",
                str(token_file),
                "--output",
                str(output),
            ],
            cwd=isolated_dir,
        )
    finally:
        thread.join(timeout=3)
        server.server_close()
    if thread.is_alive():
        raise RuntimeError("installed live snapshot request did not complete")
    if (
        cli_output
        or observed.get("path") != "/api/v1/control-snapshot"
        or observed.get("authorization") != f"Bearer {expected_token}"
        or json.loads(output.read_text(encoding="utf-8")) != payload
        or output.stat().st_mode & 0o777 != 0o600
    ):
        raise RuntimeError("installed live snapshot client did not preserve its contract")
    return True


def _qualify_systemd_unit(
    console_script: Path,
    isolated_dir: Path,
    config_file: Path,
    executable: Path,
) -> bool:
    """Prove the installed CLI can generate one redacted fixed-port unit."""

    config = json.loads(config_file.read_text(encoding="utf-8"))
    config["service"]["port"] = 8080
    systemd_config = isolated_dir / "systemd-service.json"
    systemd_config.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    systemd_config.chmod(0o600)
    output = isolated_dir / "skill2workflow-wheel.service"
    result = json.loads(
        _run(
            [
                str(console_script),
                "systemd-unit",
                "--config",
                str(systemd_config),
                "--output",
                str(output),
                "--service-user",
                "skill2workflow",
                "--service-group",
                "skill2workflow",
                "--executable",
                str(executable),
            ],
            cwd=isolated_dir,
        )
    )
    content = output.read_text(encoding="utf-8")
    token_value = Path(config["auth"]["token_file"]).read_text(encoding="utf-8").strip()
    if (
        result.get("status") != "written"
        or result.get("unit_name") != output.name
        or output.stat().st_mode & 0o777 != 0o644
        or token_value in content
        or "Environment=" in content
        or "StandardOutput=journal" not in content
        or "ProtectSystem=strict" not in content
        or "ReadWritePaths=" + config["runtime"]["state_dir"] not in content
    ):
        raise RuntimeError("installed systemd unit generator did not preserve its contract")
    return True


def _matches_evidence(actual, expected, *, exact=True):
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or not expected.keys() <= actual.keys():
            return False
        return (not exact or actual.keys() == expected.keys()) and all(
            _matches_evidence(actual[key], value, exact=exact) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _matches_evidence(item, wanted, exact=exact) for item, wanted in zip(actual, expected, strict=True))
    if type(expected) is bool or type(actual) is bool:
        return actual is expected
    return actual == expected


def _installed_drill(script, label, **checks):
    expected = {"ok": True, "installed": True, **checks}

    def qualify(repo_root, console_script, isolated_dir):
        command = [sys.executable, str(repo_root / "scripts" / script), "--executable", str(console_script)]
        if not _matches_evidence(json.loads(_run(command, cwd=isolated_dir)), expected):
            raise RuntimeError(f"installed {label} qualification failed")
        return True

    return qualify


_qualify_installed_preflight_inputs = _installed_drill(
    "preflight_input_boundary_smoke.py", "preflight input",
    checks=dict.fromkeys(("exact_ascii", "exact_unicode", "oversize_ascii", "oversize_unicode",
                          "numeric_expansion", "bundle_parity", "refusal_no_effects", "valid_trigger"), True))
_qualify_installed_http_assertions = _installed_drill(
    "http_assertion_smoke.py", "HTTP assertion", cases_verified=10, precision_refusals_verified=3)
_qualify_installed_skill_http_actions = _installed_drill("skill_http_action_smoke.py", "Skill HTTP action", cases_verified=9)
_qualify_installed_ui_static = _installed_drill(
    "ui_static_smoke.py", "UI static boundary", cases_verified=10, private_file_excluded=True)
_qualify_installed_draft_input_ui = _installed_drill(
    "draft_input_ui_smoke.py", "draft input UI", cases_verified=26, module_served=True,
    diagnostics_verified=8, http_mapping_cases_verified=7, http_request_cases_verified=2)
_qualify_installed_skill_compile_recovery = _installed_drill(
    "skill_compile_recovery_smoke.py", "Skill compile recovery", cases_verified=30,
    diagnostic_cases_verified=12, legacy_cases_verified=2, cli_cases_verified=11, module_served=True)
_qualify_installed_skill_versions = _installed_drill(
    "skill_version_smoke.py", "versioned Skill",
    checks=dict.fromkeys(("compile", "artifacts", "repair", "bundles", "publication", "immutable_conflict",
                          "pinned_runs", "quickstart", "ui", "invalid_source"), True))


def _qualify_installed_runtime_and_authoring(repo_root: Path, python_bin: Path, console_script: Path, isolated_dir: Path, *, include_runtime=True) -> dict:
    args = (repo_root, console_script, isolated_dir)
    quickstart_input_checks = {}
    authoring = (
        (_qualify_installed_skill_compile_recovery, args), (_qualify_installed_skill_versions, args),
        (_qualify_installed_draft_input_ui, args),
        (_qualify_installed_quickstart_inputs, (console_script, isolated_dir, quickstart_input_checks)),
        (_qualify_installed_preflight_inputs, args), (_qualify_installed_skill_compiles, (console_script, isolated_dir)),
    )
    # Each drill owns its workspace and listeners. Start authoring as slots
    # free up even while the last runtime check is still running.
    runtime = _installed_runtime_checks(repo_root, python_bin, console_script, isolated_dir) if include_runtime else ()
    _qualify_isolated_checks(
        ("installed runtime and trigger qualification failed", runtime),
        ("installed authoring journey qualification failed", authoring),
    )
    return quickstart_input_checks


def _qualify_isolated_checks(*groups) -> bool:
    """Only continue after every admitted job drains, including on failure."""
    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [(workers.submit(check, *args), failure) for failure, jobs in groups for check, args in jobs]
        for future, failure in futures:
            if future.result() is not True:
                raise RuntimeError(failure)
    return True


def _qualify_installed_quickstart_inputs(console_script: Path, isolated_dir: Path, checks: dict) -> bool:
    result = json.loads(_run([
        sys.executable, str(Path(__file__).resolve().parent / "quickstart_input_smoke.py"),
        "--executable", str(console_script), "--work-dir", str(isolated_dir),
    ], cwd=isolated_dir))
    checks.update(require_input_checks(result))
    return True


def _qualify_installed_skill_compiles(console_script: Path, isolated_dir: Path) -> bool:
    """Qualify process headings and fenced examples through installed CLI and UI."""

    for section in ("Workflow", "Steps", "Checklist"):
        fixture_dir = isolated_dir / f"skill-compile-{section.lower()}"
        fixture_dir.mkdir(parents=True, exist_ok=True)
        source = fixture_dir / "SKILL.md"
        markdown = (
            "---\nname: installed-process\ndescription: >-\n"
            "  Compile reviewed input.\n  Keep the intended identity.\n"
            "metadata:\n  name: private-metadata-name-canary\n"
            "  description: private-metadata-description-canary\n---\n\n"
            f"## {section}\n\n"
            "1. Prepare output\n"
            "2. 等待负责人审核 <!-- skill2workflow: human_gate -->\n"
            "3. Verify completion\n"
            "~~~~markdown\n"
            "4. Run private fenced example\n"
            "<HARD-GATE>private fenced example</HARD-GATE>\n"
            "~~~~\n"
            "    ~~~~markdown\n"
            "    4. Run private nested example\n"
            "    <HARD-GATE>private nested example</HARD-GATE>\n"
            "    ~~~~\n"
        )
        # Exercise a marked source at both installed entry points. The other
        # two process headings still exercise ordinary unmarked UTF-8.
        if section == "Steps":
            markdown = "\ufeff" + markdown
        source.write_text(markdown, encoding="utf-8")
        compiled = json.loads(
            _run([str(console_script), "compile", str(source), "--review"], cwd=isolated_dir)
        )
        _require_installed_process_compile(compiled, section, str(source), source_offset=12)
        _validate_installed_process_compile(
            console_script, isolated_dir, compiled, fixture_dir / "cli.workflow.json"
        )

        status, compiled = _installed_ui_json_request(
            console_script, isolated_dir, "/api/v1/skill-compiles",
            {"skill_markdown": markdown},
        )
        if status != 200:
            raise RuntimeError("installed UI Skill compile did not accept a process section")
        _require_installed_process_compile(compiled, section, "SKILL.md", source_offset=12)
        _validate_installed_process_compile(
            console_script, isolated_dir, compiled, fixture_dir / "ui.workflow.json"
        )

    status, rejected = _installed_ui_json_request(
        console_script, isolated_dir, "/api/v1/skill-compiles",
        {"skill_markdown": (
            "## Workflow\n\n1. Private ambiguous source step\n\n"
            "## Steps\n\n1. Verify completion\n"
        )},
    )
    if status != 400 or rejected != {"error": "skill compile rejected"}:
        raise RuntimeError("installed UI Skill compile did not reject ambiguity without source text")
    return True


def _require_installed_process_compile(compiled, section: str, source_file: str, *, source_offset: int = 12) -> None:
    expected_review = {
        "schema_version": "skill2workflow-skill-compile-review-0.1.0",
        "ordered_step_count": 3,
        "executable_node_count": 3,
        "human_gate_count": 1,
        "verification_node_count": 1,
        "hard_gate_count": 0,
        "notices": ["inferred_node:1:step:", "inferred_node:3:verification:verify"],
    }
    if not isinstance(compiled, dict) or compiled.get("review") != expected_review:
        raise RuntimeError("installed Skill compile did not preserve process step counts and gates")
    workflow = compiled.get("workflow")
    if (not isinstance(workflow, dict) or workflow.get('guards') != []
            or any(value in json.dumps(workflow) for value in ('private fenced example', 'private nested example'))):
        raise RuntimeError('installed Skill compile included a fenced example')
    identity = workflow.get('workflow') if isinstance(workflow, dict) else None
    if not isinstance(identity, dict) or identity.get('id') != 'workflow_installed_process' or identity.get('name') != 'installed-process' or identity.get('description') != 'Compile reviewed input. Keep the intended identity.':
        raise RuntimeError('installed Skill compile did not preserve frontmatter identity and text')
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if (
        not isinstance(nodes, list)
        or len(nodes) != 6
        or not all(isinstance(node, dict) for node in nodes)
        or [node.get("type") for node in nodes]
        != ["start", "step", "human_gate", "verification", "failure", "end"]
        or [node.get("title") for node in nodes[1:4]]
        != ["Prepare output", "等待负责人审核", "Verify completion"]
    ):
        raise RuntimeError("installed Skill compile did not preserve executable steps and gates")
    for index, node in enumerate(nodes[1:4], 1):
        metadata = node.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("source") != {
            "file": source_file,
            "kind": "ordered_step",
            "index": index,
            "line": index + source_offset,
            "section": section,
            **({"inferred_type": "step", "matched_term": None} if index == 1 else
               {"inferred_type": "verification", "matched_term": "verify"} if index == 3 else {}),
        }:
            raise RuntimeError("installed Skill compile did not preserve process source provenance")


def _validate_installed_process_compile(
    console_script: Path, isolated_dir: Path, compiled, output: Path,
) -> None:
    output.write_text(json.dumps(compiled["workflow"]), encoding="utf-8")
    validation = json.loads(
        _run([str(console_script), "validate", str(output), "--format", "json"], cwd=isolated_dir)
    )
    if not isinstance(validation, dict) or validation.get("valid") is not True:
        raise RuntimeError("installed Skill compile did not produce valid Workflow DSL")


def _installed_ui_json_request(
    console_script: Path, isolated_dir: Path, path: str, payload: Dict[str, object],
):
    """Qualify the single-request CLI path, including bounded error replies."""
    command, environment = command_environment(console_script)
    with running_workspace(command, environment, isolated_dir, once=True) as port:
        status, headers, body = workspace_response(port, "POST", path, json.dumps(payload).encode())
    if headers.get("Cache-Control") != "no-store":
        raise RuntimeError("installed UI JSON response was cacheable")
    return status, json.loads(body)


def _qualify_installed_ui(console_script: Path, isolated_dir: Path) -> bool:
    """Check the installed shell, offline application bundle, and server validation."""
    command, environment = command_environment(console_script)
    workflow = json.loads((isolated_dir / "approval-flow.workflow.json").read_bytes())
    with running_workspace(command, environment, isolated_dir) as port:
        status, _, body = workspace_response(port, "GET", "/web/index.html")
        if status != 200 or b"workflow-workspace" not in body or b"./assets/workspace.js" not in body:
            raise RuntimeError("installed UI served an unexpected workspace shell")
        for asset in ("workspace.js", "vendor.js"):
            status, _, script = workspace_response(port, "GET", "/web/assets/" + asset)
            expected = Path(__file__).resolve().parents[1] / "web/assets" / asset
            if status != 200 or script != expected.read_bytes():
                raise RuntimeError("installed workspace bundle differs from the qualified source")
        status, headers, body = workspace_response(port, "POST", "/api/v1/workflow-validations",
                                                   json.dumps({"workflow": workflow}).encode())
        if status != 200 or headers.get("Cache-Control") != "no-store":
            raise RuntimeError("installed UI validation was unavailable or cacheable")
        validation = json.loads(body)
    if validation != {
        "schema_version": "skill2workflow-local-workflow-validation-0.1.0",
        "valid": True,
        "error_count": 0,
        "errors": [],
        "truncated": False,
    }:
        raise RuntimeError("installed UI did not preserve the Workflow DSL validation contract")
    return True


def _inspect_wheel(wheel: Path) -> Dict[str, object]:
    return _current_wheel_contents(*inspect_release_wheel(wheel))


def _current_wheel_contents(manifest, metadata):
    entries = {entry["path"]: entry for entry in manifest["files"]}
    for name in entries:
        path = PurePosixPath(name)
        if (path.parts[0] == "skill2workflow" and path.suffix == ".py"
                and (path.stem == "demo" or any(part in path.stem for part in ("pilot", "smoke", "lark")))):
            raise RuntimeError("wheel contains checkout tooling")
    dist = manifest["distribution"]
    license_name = f"skill2workflow-{dist['version']}.dist-info/licenses/LICENSE"
    if license_name not in entries:
        raise RuntimeError("wheel license file is missing")
    if entries[license_name]["sha256"] != APACHE_2_0_LICENSE_SHA256:
        raise RuntimeError("wheel license file is invalid")

    expected_project_urls = {
        "Homepage, https://github.com/pearjelly/skill2workflow",
        "Documentation, https://github.com/pearjelly/skill2workflow/tree/main/docs",
        "Repository, https://github.com/pearjelly/skill2workflow",
        "Issues, https://github.com/pearjelly/skill2workflow/issues",
        "Changelog, https://github.com/pearjelly/skill2workflow/blob/main/CHANGELOG.md",
        "Security, https://github.com/pearjelly/skill2workflow/blob/main/SECURITY.md",
    }
    expected_python_classifiers = {
        f"Programming Language :: Python :: {python_version}"
        for python_version in ("3.10", "3.11", "3.12", "3.13", "3.14")
    }
    project_urls = set(metadata.get_all("Project-URL") or [])
    classifiers = set(metadata.get_all("Classifier") or [])
    if (
        metadata.get("License-Expression") != "Apache-2.0"
        or metadata.get_all("License-File") != ["LICENSE"]
        or metadata.get("Requires-Python") != ">=3.10"
        or project_urls != expected_project_urls
        or not expected_python_classifiers.issubset(classifiers)
    ):
        raise RuntimeError("wheel metadata does not match the package contract")
    return {
        "wheel_file_count": len(entries),
        "license_included": True,
        "private_artifacts_excluded": True,
        "wheel_metadata_valid": True,
        "project_urls_valid": True,
        "python_classifiers_valid": True,
    }


def _reset_work_dir(repo_root: Path, work_dir: Path) -> Path:
    return wheel_build.prepare_smoke_workspace(repo_root, work_dir, kind='package', reset=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
