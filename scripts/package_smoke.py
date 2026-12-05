#!/usr/bin/env python3
"""Build a wheel and verify it without importing from the source checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import venv
import zipfile
from concurrent.futures import ThreadPoolExecutor
from email.parser import Parser
from pathlib import Path
from pathlib import PurePosixPath
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Dict, List, Optional


if __package__:
    from . import _wheel_build as wheel_build
else:  # Direct checkout script.
    import _wheel_build as wheel_build

_run = wheel_build.run_command
_run_offline_pip = wheel_build.run_offline_pip

try:
    from release_manifest import (
        PACKAGED_UI_DATA_FILES,
        build_release_manifest,
        verify_current_wheel_sources,
        write_release_manifest,
    )
    from release_sbom import build_release_sbom, write_release_sbom
except ImportError:  # pragma: no cover - exercised when imported as scripts.package_smoke
    from scripts.release_manifest import (
        PACKAGED_UI_DATA_FILES,
        build_release_manifest,
        verify_current_wheel_sources,
        write_release_manifest,
    )
    from scripts.release_sbom import build_release_sbom, write_release_sbom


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
                      stage_progress: bool = False, build_wheelhouse: Optional[Path] = None) -> Dict[str, object]:
    started = time.monotonic()

    def mark(stage: str) -> None:
        if stage_progress:
            print(f"package-stage {int((time.monotonic() - started) * 1000)}ms {stage}", file=sys.stderr, flush=True)

    mark("workspace")
    repo_root = Path(repo_root).resolve()
    wheel_links = wheel_build.build_wheel_links(build_wheelhouse, work_dir) if build_wheelhouse is not None else None
    with wheel_build.smoke_workspace_session(repo_root, work_dir, kind='package', reset=reset) as workspace:
        result = _run_package_in_workspace(repo_root, workspace, mark, wheel_links)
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
        python = _venv_executable(env, "python")
        _install_build_tools(python, root, links)
        _run_offline_pip([str(python), "-m", "pip", "check"], cwd=root)
        return json.loads(_run([str(python), "-I", "-c",
                                "import json, setuptools.build_meta; from importlib.metadata import version; "
                                "print(json.dumps({name: version(name) for name in ('pip', 'setuptools')}))"],
                               cwd=root))


def _run_package_in_workspace(repo_root: Path, work_dir: Path, mark: Callable[[str], None],
                              wheel_links: Optional[List[str]]) -> Dict[str, object]:
    build_venv_dir = work_dir / "build-venv"
    venv_dir = work_dir / "venv"
    wheel_dir = work_dir / "wheelhouse"
    isolated_dir = work_dir / "isolated"
    isolated_fixture = isolated_dir / "approval-flow.workflow.json"
    isolated_skill = isolated_dir / "approval-flow.SKILL.md"
    compiled_skill_workflow = isolated_dir / "compiled-approval-flow.workflow.json"
    authoring_artifact_dir = isolated_dir / "authoring-artifacts"
    authoring_repair_backup_dir = isolated_dir / "authoring-artifacts-before-repair"
    authoring_bundle_path = isolated_dir / "authoring-artifacts.s2w"
    authoring_publish_state_dir = isolated_dir / "authoring-publish-control"
    # Match python -m venv: POSIX links preserve standalone Python library paths;
    # Windows keeps its default copy behavior. Neither enables system packages.
    mark("environments")
    _create_package_venvs(build_venv_dir, venv_dir)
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

    build_python = _venv_executable(build_venv_dir, "python")
    python_bin = _venv_executable(venv_dir, "python")
    console_script = _venv_executable(venv_dir, "skill2workflow")

    mark("build-tools")
    tooling = _install_build_tools(build_python, isolated_dir, wheel_links)
    run_pip = _run if wheel_links is None else _run_offline_pip
    mark("wheel-build")
    wheel, build = wheel_build.build_checkout_wheel(build_python, repo_root, wheel_dir, cwd=isolated_dir, run_pip=run_pip)
    mark("wheel-inspection")
    _verify_packaged_ui_assets(wheel)
    wheel_contents = _inspect_wheel(wheel)
    release_manifest = build_release_manifest(wheel)
    verify_current_wheel_sources(release_manifest, repo_root)
    release_manifest_path = work_dir / "release-artifact-manifest.json"
    write_release_manifest(release_manifest_path, release_manifest)
    release_sbom = build_release_sbom(wheel)
    release_sbom_path = work_dir / "release-artifact-sbom.json"
    write_release_sbom(release_sbom_path, release_sbom)
    mark("wheel-install")
    install = run_pip(
        [
            str(python_bin),
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            str(wheel),
        ],
        cwd=isolated_dir,
    )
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
    help_output = _run([str(console_script), "--help"], cwd=isolated_dir)
    if "usage:" not in help_output:
        raise RuntimeError("installed skill2workflow --help did not print usage text")
    version_output = _run([str(console_script), "--version"], cwd=isolated_dir).strip()
    if version_output != f"skill2workflow {version}":
        raise RuntimeError(
            "installed skill2workflow --version did not match wheel metadata"
        )
    required_help_status = _qualify_installed_command_help(console_script, isolated_dir)
    go_live_help = _run(
        [str(console_script), "service-go-live-check", "--help"],
        cwd=isolated_dir,
    )
    if "--verify-lark-tenant-credential" not in go_live_help:
        raise RuntimeError(
            "installed service-go-live-check is missing the Feishu credential preflight option"
        )
    mark("sqlite-and-readers")
    sqlite_lock_probe_status = _qualify_installed_sqlite_probe(console_script, isolated_dir)
    sqlite_literal_path_status = _qualify_installed_backup_uri_paths(
        python_bin, console_script, isolated_fixture, isolated_dir
    )
    audit_snapshot_status = _qualify_installed_reader_boundaries(repo_root, python_bin, isolated_dir)
    mark("service-bootstrap")
    bootstrap_root = isolated_dir / "service-bootstrap"
    bootstrap_output = _run(
        [
            str(console_script),
            "service-init",
            "--root",
            str(bootstrap_root),
            "--port",
            "0",
        ],
        cwd=isolated_dir,
    )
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
    rotate_output = _run(
        [
            str(console_script),
            "service-token-rotate",
            "--config",
            str(bootstrap_config),
        ],
        cwd=isolated_dir,
    )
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
    doctor_output = _run(
        [
            str(console_script),
            "service-doctor",
            "--config",
            str(bootstrap_config),
        ],
        cwd=isolated_dir,
    )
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
    doctor_text = _run(
        [str(console_script), "service-doctor", "--config", str(bootstrap_config), "--format", "text"],
        cwd=isolated_dir,
    )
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
    live_snapshot_status = _qualify_live_snapshot(
        console_script,
        isolated_dir,
        bootstrap_secret_path,
    )
    ui_status = _qualify_installed_ui(console_script, isolated_dir)
    ui_cursor_boundary_status = _qualify_installed_ui_cursor_boundary(repo_root, python_bin, isolated_dir)
    mark("runtime-and-recovery")
    _qualify_installed_runtime_and_trigger_boundaries(repo_root, python_bin, console_script, isolated_dir)
    mark("authoring-and-input")
    _qualify_installed_authoring_journeys(repo_root, python_bin, console_script, isolated_dir)
    mark("static-ui")
    _qualify_installed_ui_static(repo_root, console_script, isolated_dir)
    mark("artifact-round-trip")
    validate_output = _run(
        [
            str(console_script),
            "validate",
            str(isolated_fixture),
            "--format",
            "json",
        ],
        cwd=isolated_dir,
    )
    validate_result = json.loads(validate_output)
    if not validate_result.get("valid"):
        raise RuntimeError(f"installed skill2workflow validate returned invalid result: {validate_output}")
    compile_review = json.loads(
        _run(
            [
                str(console_script),
                "compile",
                str(isolated_skill),
                "--output",
                str(compiled_skill_workflow),
                "--review",
            ],
            cwd=isolated_dir,
        )
    )
    compiled_skill_validation = json.loads(
        _run(
            [
                str(console_script),
                "validate",
                str(compiled_skill_workflow),
                "--format",
                "json",
            ],
            cwd=isolated_dir,
        )
    )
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
    authoring_artifacts = json.loads(
        _run(
            [
                str(console_script),
                "authoring-export",
                str(isolated_skill),
                "--output-dir",
                str(authoring_artifact_dir),
            ],
            cwd=isolated_dir,
        )
    )
    authoring_workflow_validation = json.loads(
        _run(
            [
                str(console_script),
                "validate",
                str(authoring_artifact_dir / "workflow.json"),
                "--format",
                "json",
            ],
            cwd=isolated_dir,
        )
    )
    authoring_artifact_verification = json.loads(
        _run(
            [str(console_script), "authoring-verify", str(authoring_artifact_dir)],
            cwd=isolated_dir,
        )
    )
    authoring_repair_preflight_result = json.loads(
        _run(
            [
                str(console_script),
                "authoring-repair",
                str(isolated_skill),
                str(authoring_artifact_dir),
                "--backup-dir",
                str(authoring_repair_backup_dir),
                "--dry-run",
            ],
            cwd=isolated_dir,
        )
    )
    authoring_repair_preflight_backup_exists = authoring_repair_backup_dir.exists()
    (authoring_artifact_dir / "workflow.json").write_text("{}", encoding="utf-8")
    authoring_repair_result = json.loads(
        _run(
            [
                str(console_script),
                "authoring-repair",
                str(isolated_skill),
                str(authoring_artifact_dir),
                "--backup-dir",
                str(authoring_repair_backup_dir),
            ],
            cwd=isolated_dir,
        )
    )
    authoring_repaired_verification = json.loads(
        _run(
            [str(console_script), "authoring-verify", str(authoring_artifact_dir)],
            cwd=isolated_dir,
        )
    )
    authoring_publish_result = json.loads(
        _run(
            [
                str(console_script),
                "authoring-publish",
                str(authoring_artifact_dir),
                "--state-dir",
                str(authoring_publish_state_dir),
                "--storage",
                "sqlite",
            ],
            cwd=isolated_dir,
        )
    )
    authoring_bundle_result = json.loads(
        _run(
            [
                str(console_script),
                "authoring-bundle",
                str(authoring_artifact_dir),
                "--output",
                str(authoring_bundle_path),
            ],
            cwd=isolated_dir,
        )
    )
    authoring_bundle_verification = json.loads(
        _run(
            [str(console_script), "bundle-verify", str(authoring_bundle_path)],
            cwd=isolated_dir,
        )
    )
    if (
        not isinstance(authoring_artifacts, dict)
        or authoring_artifacts.get("schema_version")
        != "skill2workflow-authoring-artifacts-result-0.1.0"
        or authoring_artifacts.get("status") != "created"
        or authoring_artifacts.get("valid") is not True
        or authoring_artifacts.get("files")
        != [
            "workflow.json",
            "workflow.litegraph.json",
            "compile-review.json",
            "manifest.json",
        ]
        or not all(
            (authoring_artifact_dir / name).is_file()
            for name in authoring_artifacts["files"]
        )
        or (authoring_artifact_dir / "SKILL.md").exists()
        or not isinstance(authoring_workflow_validation, dict)
        or not authoring_workflow_validation.get("valid")
        or not isinstance(authoring_artifact_verification, dict)
        or authoring_artifact_verification.get("schema_version")
        != "skill2workflow-authoring-artifacts-verification-0.1.0"
        or authoring_artifact_verification.get("valid") is not True
        or authoring_artifact_verification.get("files") != 4
        or authoring_artifact_verification.get("errors") != []
        or not isinstance(authoring_repair_preflight_result, dict)
        or authoring_repair_preflight_result.get("schema_version")
        != "skill2workflow-authoring-artifacts-repair-preflight-0.1.0"
        or authoring_repair_preflight_result.get("status") != "ready"
        or authoring_repair_preflight_result.get("valid") is not True
        or authoring_repair_preflight_result.get("previous_valid") is not True
        or authoring_repair_preflight_backup_exists
        or not isinstance(authoring_repair_result, dict)
        or authoring_repair_result.get("schema_version")
        != "skill2workflow-authoring-artifacts-repair-result-0.1.0"
        or authoring_repair_result.get("status") != "repaired"
        or authoring_repair_result.get("valid") is not True
        or authoring_repair_result.get("previous_valid") is not False
        or not authoring_repair_backup_dir.is_dir()
        or not isinstance(authoring_repaired_verification, dict)
        or authoring_repaired_verification.get("valid") is not True
        or not isinstance(authoring_publish_result, dict)
        or authoring_publish_result.get("status") != "published"
        or not isinstance(authoring_publish_result.get("workflow_id"), str)
        or not authoring_publish_result["workflow_id"]
        or authoring_publish_state_dir.exists() is not True
        or not isinstance(authoring_bundle_result, dict)
        or authoring_bundle_result.get("status") != "created"
        or authoring_bundle_result.get("valid") is not True
        or not authoring_bundle_path.is_file()
        or not isinstance(authoring_bundle_verification, dict)
        or authoring_bundle_verification.get("valid") is not True
        or authoring_bundle_verification.get("errors") != []
    ):
        raise RuntimeError(
            "installed skill2workflow authoring export did not preserve its contract"
        )
    bundle_path = isolated_dir / "approval-flow.s2w"
    bundle_create_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-create",
                str(isolated_fixture),
                "--output",
                str(bundle_path),
            ],
            cwd=isolated_dir,
        )
    )
    bundle_verify_result = json.loads(
        _run(
            [str(console_script), "bundle-verify", str(bundle_path)],
            cwd=isolated_dir,
        )
    )
    bundle_control_state_dir = isolated_dir / "bundle-control"
    bundle_publish_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-publish",
                str(bundle_path),
                "--state-dir",
                str(bundle_control_state_dir),
                "--storage",
                "sqlite",
            ],
            cwd=isolated_dir,
        )
    )
    bundle_diff_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-diff",
                str(bundle_path),
                str(bundle_path),
            ],
            cwd=isolated_dir,
        )
    )
    bundle_preflight_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-preflight",
                str(bundle_path),
            ],
            cwd=isolated_dir,
        )
    )
    bundle_run_state_dir = isolated_dir / "bundle-run-control"
    bundle_run_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-run",
                str(bundle_path),
                "--state-dir",
                str(bundle_run_state_dir),
                "--storage",
                "sqlite",
            ],
            cwd=isolated_dir,
        )
    )
    bundle_summary_result = json.loads(
        _run(
            [
                str(console_script),
                "bundle-run",
                str(bundle_path),
                "--summary",
                "--state-dir",
                str(isolated_dir / "bundle-summary-control"),
                "--storage",
                "sqlite",
            ],
            cwd=isolated_dir,
        )
    )
    audit_evidence_path = isolated_dir / "audit-evidence" / "window.json"
    audit_evidence_result = json.loads(
        _run(
            [
                str(console_script),
                "audit-evidence",
                "--state-dir",
                str(bundle_control_state_dir),
                "--output",
                str(audit_evidence_path),
                "--max-items",
                "10",
            ],
            cwd=isolated_dir,
        )
    )
    audit_evidence_verification = json.loads(
        _run(
            [str(console_script), "audit-evidence-verify", str(audit_evidence_path)],
            cwd=isolated_dir,
        )
    )
    strict_audit_evidence_verification = json.loads(
        _run(
            [str(console_script), "audit-evidence-verify", str(audit_evidence_path), "--check-page-consistency"],
            cwd=isolated_dir,
        )
    )
    if (
        bundle_create_result.get("valid") is not True
        or bundle_create_result.get("status") != "created"
        or bundle_verify_result.get("valid") is not True
        or bundle_publish_result.get("status") != "published"
        or bundle_diff_result.get("changed") is not False
        or bundle_preflight_result.get("ready") is not True
        or bundle_run_result.get("status") != "waiting"
        or bundle_summary_result.get("schema_version")
        != "skill2workflow-workflow-bundle-summary-0.1.0"
        or bundle_summary_result.get("status") != "waiting"
        or bundle_summary_result.get("bundle_run", {}).get("bundle_verified") is not True
        or bundle_summary_result.get("bundle_run", {}).get("side_effects_authorized")
        is not False
        or not _is_sha256(
            bundle_summary_result.get("bundle_run", {}).get("bundle_sha256")
        )
        or not bundle_path.is_file()
        or audit_evidence_result.get("output") != str(audit_evidence_path)
        or not isinstance(audit_evidence_result.get("event_count"), int)
        or audit_evidence_result.get("event_count", 0) <= 0
        or not isinstance(audit_evidence_result.get("truncated"), bool)
        or not _is_sha256(audit_evidence_result.get("head_digest"))
        or not audit_evidence_path.is_file()
        or audit_evidence_verification.get("schema_version")
        != "skill2workflow-audit-evidence-verification-0.1.0"
        or audit_evidence_verification.get("valid") is not True
        or audit_evidence_verification.get("event_count") != audit_evidence_result.get("event_count")
        or audit_evidence_verification.get("truncated") != audit_evidence_result.get("truncated")
        or audit_evidence_verification.get("head_digest") != audit_evidence_result.get("head_digest")
        or strict_audit_evidence_verification != audit_evidence_verification
    ):
        raise RuntimeError("installed bundle or audit-evidence commands did not preserve their contract")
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
        "sqlite_lock_probe_status": sqlite_lock_probe_status,
        "sqlite_literal_path_status": sqlite_literal_path_status,
        "audit_snapshot_status": audit_snapshot_status,
        "go_live_preflight_option_status": True,
        "systemd_unit_status": systemd_unit_status,
        "live_snapshot_status": live_snapshot_status,
        "ui_status": ui_status,
        "ui_cursor_boundary_status": ui_cursor_boundary_status,
        "release_manifest_status": True,
        "release_manifest_file_count": len(release_manifest["files"]),
        "release_artifact_sha256": release_manifest["artifact"]["sha256"],
        "release_sbom_status": True,
        "release_sbom_file_count": len(release_sbom["files"]),
        "release_sbom_wheel_sha256": _sbom_wheel_sha256(release_sbom),
        **wheel_contents,
        "tooling_command": tooling.splitlines()[-1] if tooling.splitlines() else "",
        "build_command": build.splitlines()[-1] if build.splitlines() else "",
        "install_command": install.splitlines()[-1] if install.splitlines() else "",
        "help_contains_usage": True,
        "version_matches_metadata": True,
        "required_command_help_contains_usage": required_help_status,
        "validate_status": True,
        "compile_review_status": True,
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
    args = parser.parse_args(argv)

    if args.check_build_tools is not None:
        result = _check_build_tools(args.check_build_tools)
    else:
        result = run_package_smoke(args.repo_root, args.work_dir, reset=not args.no_reset,
                                   stage_progress=args.stage_progress,
                                   build_wheelhouse=wheel_build.configured_wheelhouse())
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
            for command, future in zip(batch, futures):
                if 'usage:' not in future.result():
                    raise RuntimeError(f'installed skill2workflow {command} --help did not print usage text')
    return True


def _qualify_installed_sqlite_probe(console_script: Path, isolated_dir: Path) -> bool:
    """Check the installed command contract, not the host's SQLite safety."""
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["PYTHONNOUSERSITE"] = "1"
    with tempfile.TemporaryDirectory(prefix="sqlite-probe-smoke-", dir=isolated_dir) as directory:
        parent = Path(directory)
        marker = parent / "existing-state"
        marker.write_text("untouched", encoding="utf-8")
        completed = subprocess.run(
            [str(console_script), "sqlite-lock-probe", "--iterations", "3", "--temp-dir", str(parent)],
            cwd=str(isolated_dir), env=environment, text=True, capture_output=True, timeout=30,
        )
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
        completed = subprocess.run(
            [str(console_script), "sqlite-lock-probe", "--wal-read", "--temp-dir", str(parent)],
            cwd=str(isolated_dir), env=environment, text=True, capture_output=True, timeout=30,
        )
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


def _qualify_installed_trigger_recovery_boundary(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Qualify trigger admission and one-shot recovery in the wheel."""
    source = (
        "import os,sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from tests.test_triggers import TriggerTests; from tests.test_webhooks import WebhookTests; "
        "from tests.test_service import RuntimeServiceTests; "
        "from tests.test_control_plane import ControlPlaneTests; "
        "from tests.test_backup import StateBackupTests; "
        "from tests.test_retention import StateRetentionTests; "
        "from tests.test_state_migration import StateMigrationTests; "
        "from tests.test_telemetry import RuntimeTelemetryTests; "
        "from tests.test_storage import StorageTests; "
        "from tests.test_schedules import ScheduleTests; "
        "from tests.test_recurring_schedules import RecurringSchedulePersistenceTests; "
        "from tests.test_guarded_service_trigger import GuardedServiceTriggerTests; "
        "from tests.test_trigger_receipt_review import TriggerReceiptReviewTests; "
        "from tests.test_trigger_outcome_recovery import TriggerOutcomeRecoveryTests; "
        "from tests.test_trigger_run_review import TriggerRunReviewTests; "
        "from tests.test_recurring_dispatch_run_recovery import RecurringDispatchRunRecoveryTests; "
        "from tests.test_schedule_trigger_key_admission import ScheduleTriggerKeyAdmissionTests; "
        "from tests.test_schedule_key_prefix_repair import ScheduleKeyPrefixRepairTests; "
        "from tests.test_recurring_schedule_revision import RecurringScheduleRevisionTests; "
        "from tests.test_recurring_schedule_write_lease import RecurringScheduleWriteLeaseTests; "
        "from tests.test_recurring_schedule_update_receipt import RecurringScheduleUpdateReceiptTests; "
        "from tests.test_cli import CliTests; "
        "cases=[(TriggerTests,'test_trigger_rejects_unencodable_input_and_metadata_without_disclosure'),"
        "(TriggerTests,'test_trigger_accepts_valid_international_utf8_unchanged'),"
        "(WebhookTests,'test_unencodable_webhook_input_is_rejected_before_control_plane'),"
        "(RuntimeServiceTests,'test_webhook_invalid_unicode_is_rejected_without_claiming_idempotency'),"
        "(RuntimeServiceTests,'test_webhook_rejects_corrupt_idempotency_receipt_without_exposing_it'),"
        "(RuntimeServiceTests,'test_webhook_alias_replays_after_incompatible_input_contract_promotion'),"
        "(ControlPlaneTests,'test_sqlite_trigger_rejects_structurally_corrupt_receipts_without_second_http_effect'),"
        "(ControlPlaneTests,'test_sqlite_valid_receipt_replays_legacy_unicode_and_whitespace_metadata'),"
        "(ControlPlaneTests,'test_workflow_alias_promotion_resolves_triggers_and_pins_replays'),"
        "(ControlPlaneTests,'test_sqlite_alias_lookup_and_promotion_skip_unrelated_versions'),"
        "(ControlPlaneTests,'test_sqlite_alias_index_rolls_back_with_failed_promotion_audit'),"
        "(StorageTests,'test_sqlite_alias_index_backfills_once_and_preserves_exact_and_ambiguous_resolution'),"
        "(StorageTests,'test_sqlite_exact_precedence_and_alias_lookup_use_one_read_snapshot'),"
        "(StateBackupTests,'test_local_backup_readiness_checks_real_lease_without_writing_state'),"
        "(StateBackupTests,'test_local_backup_readiness_refuses_missing_or_damaged_state_and_handles_interrupt'),"
        "(StateBackupTests,'test_local_backup_readiness_text_explains_real_lease_and_preserves_state'),"
        "(StateBackupTests,'test_local_backup_readiness_text_retains_refusal_and_interrupt_exits'),"
        "(StateBackupTests,'test_local_backup_readiness_explicit_json_and_legacy_text_keep_read_only_boundary'),"
        "(StateBackupTests,'test_backup_never_recreates_database_removed_after_preflight'),"
        "(StateBackupTests,'test_backup_preserves_a_claimed_but_unsaved_waiting_decision'),"
        "(StateBackupTests,'test_backup_source_open_does_not_create_database_in_lock_or_copy_race'),"
        "(StateBackupTests,'test_backup_rejects_source_replacement_even_when_database_bytes_match'),"
        "(StateBackupTests,'test_backup_refuses_legacy_scheduler_appearing_during_copy'),"
        "(StateBackupTests,'test_backup_refuses_source_layout_change_during_copy'),"
        "(StateBackupTests,'test_backup_does_not_replace_destination_created_after_verification'),"
        "(StateBackupTests,'test_restore_does_not_replace_destination_created_after_verification'),"
        "(StateBackupTests,'test_created_backup_report_does_not_reopen_published_manifest'),"
        "(StateBackupTests,'test_verified_backup_report_is_from_the_manifest_checked_not_a_second_read'),"
        "(StateBackupTests,'test_backup_manifest_byte_limit_applies_to_create_verify_restore_and_inventory'),"
        "(StateBackupTests,'test_bad_manifest_shape_and_ambiguous_json_do_not_break_inventory'),"
        "(StateBackupTests,'test_backup_manifest_open_does_not_accept_replaced_file_or_block_on_fifo'),"
        "(StateBackupTests,'test_backup_manifest_growth_is_bounded_during_the_read'),"
        "(StateBackupTests,'test_restore_refuses_member_or_parent_link_replaced_after_verification'),"
        "(StateBackupTests,'test_backup_member_open_cannot_block_on_a_fifo_replacement'),"
        "(StateBackupTests,'test_restore_reads_at_most_one_extra_byte_if_a_member_grows_during_copy'),"
        "(StateBackupTests,'test_undeclared_tree_entries_are_invalid_without_following_them'),"
        "(StateBackupTests,'test_restore_rechecks_each_copied_file_and_remains_atomic_on_race'),"
        "(RuntimeServiceTests,'test_backup_inventory_page_is_authenticated_redacted_and_cursor_paged'),"
        "(StateRetentionTests,'test_apply_does_not_replace_destination_created_after_verification'),"
        "(StateMigrationTests,'test_upgrade_does_not_replace_destination_created_after_verification'),"
        "(ControlPlaneTests,'test_alias_replay_ignores_new_input_contract_but_new_keys_still_validate'),"
        "(ControlPlaneTests,'test_json_alias_trigger_still_validates_current_input_contract'),"
        "(ControlPlaneTests,'test_validation_failure_rechecks_completed_claim_created_during_validation'),"
        "(ControlPlaneTests,'test_waiting_deadline_scan_advances_past_future_deadlines_and_ignores_input_keys'),"
        "(ControlPlaneTests,'test_deadline_sweep_does_not_decode_future_unrelated_or_already_audited_states'),"
        "(ControlPlaneTests,'test_deadline_audit_recovery_advances_after_a_committed_batch_loses_audit'),"
        "(ControlPlaneTests,'test_deadline_recovery_does_not_duplicate_an_existing_terminal_audit'),"
        "(ControlPlaneTests,'test_deadline_repair_budget_survives_a_full_new_expiry_batch'),"
        "(ControlPlaneTests,'test_deadline_repair_and_initial_publisher_share_terminal_evidence'),"
        "(StorageTests,'test_sqlite_deadline_projection_backfills_once_and_follows_state_transitions'),"
        "(RuntimeTelemetryTests,'test_deadline_backlog_is_bounded_and_uses_only_eligible_index_rows'),"
        "(RuntimeTelemetryTests,'test_deadline_sweep_age_uses_monotonic_time_since_success'),"
        "(RuntimeServiceTests,'test_scheduler_deadline_cadence_and_success_signal_are_monotonic'),"
        "(RuntimeServiceTests,'test_deadline_expires_while_recurring_connector_is_still_in_flight'),"
        "(RuntimeServiceTests,'test_shutdown_drains_admitted_deadline_sweep_before_releasing_lease'),"
        "(RuntimeServiceTests,'test_idle_listener_wakes_for_shutdown_without_polling_or_an_http_request'),"
        "(RuntimeServiceTests,'test_listener_wakeup_sockets_close_on_ready_callback_failure_or_early_drain'),"
        "(RuntimeServiceTests,'test_reentrant_drain_before_ready_store_cannot_reopen_the_listener'),"
        "(RuntimeServiceTests,'test_deadline_admission_rejects_stale_generation_standby_and_shutdown'),"
        "(RuntimeServiceTests,'test_old_lease_probe_cannot_clear_new_scheduler_recovery'),"
        "(RuntimeServiceTests,'test_deadline_worker_start_failure_drains_started_workers_and_lease'),"
        "(StorageTests,'test_trigger_idempotency_lookup_is_read_only_and_does_not_claim'),"
        "(StorageTests,'test_trigger_idempotency_lookup_never_recreates_removed_database'),"
        "(StorageTests,'test_oversized_trigger_receipts_are_rejected_before_python_decoding'),"
        "(StorageTests,'test_trigger_receipt_at_byte_limit_remains_readable'),"
        "(RuntimeServiceTests,'test_service_startup_corrupt_stale_claim_releases_listener_and_lease_without_replay'),"
        "(RuntimeServiceTests,'test_standby_recovery_failure_stays_not_ready_and_releases_lease'),"
        "(RuntimeServiceTests,'test_shutdown_does_not_start_later_claims_in_admitted_batch'),"
        "(RuntimeServiceTests,'test_shutdown_batch_gate_prevents_second_real_http_effect'),"
        "(RuntimeServiceTests,'test_service_batch_stops_after_lease_takeover_during_real_http'),"
        "(RuntimeServiceTests,'test_service_batch_stops_after_renewal_error_during_real_http'),"
        "(RuntimeServiceTests,'test_service_old_batch_stays_fenced_after_same_process_reacquires'),"
        "(RuntimeServiceTests,'test_service_failed_lease_renewal_clears_recovery_admission'),"
        "(RuntimeServiceTests,'test_remote_recurring_create_rejects_corrupt_one_shot_name_collision'),"
        "(RuntimeServiceTests,'test_remote_recurring_create_serializes_with_local_one_shot_write'),"
        "(ScheduleTests,'test_one_shot_retry_after_schedule_save_failure_respects_storage_boundary'),"
        "(ScheduleTests,'test_manual_due_renews_lease_during_slow_http_trigger'),"
        "(ScheduleTests,'test_manual_due_stops_after_losing_lease_during_http_trigger'),"
        "(ScheduleTests,'test_manual_due_stops_when_lease_renewal_fails'),"
        "(ScheduleTests,'test_manual_recurring_batch_stops_after_losing_lease_during_http_trigger'),"
        "(ScheduleTests,'test_corrupt_one_shot_lookup_and_cross_kind_add_fail_closed'),"
        "(ScheduleTests,'test_sqlite_cross_kind_creates_serialize_in_both_orders'),"
        "(ScheduleTests,'test_cross_kind_lock_releases_on_failed_one_shot_write'),"
        "(ScheduleTests,'test_corrupt_recurring_row_cannot_be_shadowed_by_one_shot_add'),"
        "(ScheduleTests,'test_cross_kind_checks_keep_valid_lookup_and_one_shot_update_behavior'),"
        "(ScheduleTests,'test_cross_kind_checks_do_not_treat_path_access_failure_as_absence'),"
        "(ScheduleTests,'test_corrupt_one_shot_documents_fail_closed_without_source_details'),"
        "(CliTests,'test_corrupt_one_shot_schedule_cli_refuses_without_traceback'),"
        "(ScheduleTests,'test_unresolved_trigger_claim_blocks_one_shot_retry_without_second_effect'),"
        "(ScheduleTests,'test_ascii_one_shot_id_at_default_key_byte_limit_runs_with_sqlite')]; "
        "cases += [(RecurringSchedulePersistenceTests,'test_due_runner_releases_owned_lease_after_stale_recovery_failure'),"
        "(RecurringSchedulePersistenceTests,'test_unadmitted_claim_preserves_previous_run_and_is_not_replayed'),"
        "(RecurringSchedulePersistenceTests,'test_existing_recurring_retry_survives_historical_one_shot_collision'),"
        "(RecurringSchedulePersistenceTests,'test_due_runner_recovery_failure_never_releases_new_owner_lease'),"
        "(RecurringSchedulePersistenceTests,'test_due_runner_releases_lease_after_real_corrupt_stale_claim_then_recovers')]; "
        "cases += [(ScheduleTests,'test_one_shot_fifo_or_swapped_file_fails_without_blocking'),"
        "(ScheduleTests,'test_dangling_one_shot_link_blocks_cross_kind_collision'),"
        "(ScheduleTests,'test_one_shot_fifo_write_or_swapped_file_fails_without_blocking'),"
        "(ScheduleTests,'test_fifo_at_post_trigger_save_keeps_sqlite_receipt_for_manual_recovery'),"
        "(ScheduleTests,'test_one_shot_write_preserves_inode_permissions_and_links')] "
        "if os.name=='posix' and hasattr(os,'mkfifo') and hasattr(os,'O_NONBLOCK') else []; "
        "suite=unittest.TestSuite(cls(name) for cls,name in cases); "
        "guarded_triggers=unittest.defaultTestLoader.loadTestsFromTestCase(GuardedServiceTriggerTests); "
        "receipt_reviews=unittest.defaultTestLoader.loadTestsFromTestCase(TriggerReceiptReviewTests); "
        "outcome_reviews=unittest.defaultTestLoader.loadTestsFromTestCase(TriggerOutcomeRecoveryTests); "
        "run_reviews=unittest.defaultTestLoader.loadTestsFromTestCase(TriggerRunReviewTests); "
        "dispatch_reviews=unittest.defaultTestLoader.loadTestsFromTestCase(RecurringDispatchRunRecoveryTests); "
        "key_admission=unittest.defaultTestLoader.loadTestsFromTestCase(ScheduleTriggerKeyAdmissionTests); "
        "key_repairs=unittest.defaultTestLoader.loadTestsFromTestCase(ScheduleKeyPrefixRepairTests); "
        "schedule_revisions=unittest.defaultTestLoader.loadTestsFromTestCase(RecurringScheduleRevisionTests); "
        "schedule_write_leases=unittest.defaultTestLoader.loadTestsFromTestCase(RecurringScheduleWriteLeaseTests); "
        "schedule_update_receipts=unittest.defaultTestLoader.loadTestsFromTestCase(RecurringScheduleUpdateReceiptTests); "
        "groups=(guarded_triggers,receipt_reviews,outcome_reviews,run_reviews,dispatch_reviews,key_admission,key_repairs,schedule_revisions,schedule_write_leases,schedule_update_receipts); "
        "expected=len(cases)+sum(group.countTestCases() for group in groups); "
        "suite.addTests(guarded_triggers); suite.addTests(receipt_reviews); suite.addTests(outcome_reviews); suite.addTests(run_reviews); suite.addTests(dispatch_reviews); "
        "suite.addTests(key_admission); suite.addTests(key_repairs); suite.addTests(schedule_revisions); "
        "suite.addTests(schedule_write_leases); "
        "suite.addTests(schedule_update_receipts); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==expected and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), '-I', '-c', source, str(repo_root)], cwd=isolated_dir)
    return True


def _qualify_installed_runtime_and_trigger_boundaries(
    repo_root: Path, python_bin: Path, console_script: Path, isolated_dir: Path
) -> bool:
    """Keep independent process-local checks within one three-job budget.

    Each check owns its temporary state and ports. Installed assets and source
    fixtures are read-only. Drain all admitted jobs, including on failure,
    before admitting later sequential UI/authoring stages.
    """

    # Admit the three longest subprocesses first. Both runtime partitions
    # enumerate the same installed inventory but run disjoint tests.
    jobs = (
        (_qualify_installed_http_execution_boundary, python_bin, (1,)),
        (_qualify_installed_trigger_recovery_boundary, python_bin, ()),
        (_qualify_installed_http_execution_boundary, python_bin, (0,)),
        (_qualify_installed_release_preflight, python_bin, ()),
        (_qualify_installed_http_assertions, console_script, ()),
        (_qualify_installed_skill_http_actions, console_script, ()),
    )
    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(check, repo_root, executable, isolated_dir, *extra)
                   for check, executable, extra in jobs]
        for future in futures:
            if future.result() is not True:
                raise RuntimeError('installed runtime and trigger qualification failed')
    return True


def _qualify_installed_runtime_boundaries(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Overlap isolated unittest processes, never shared in-process patches."""
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(check, repo_root, python_bin, isolated_dir) for check in
                   (_qualify_installed_http_execution_boundary, _qualify_installed_release_preflight)]
        for future in futures:
            if future.result() is not True:
                raise RuntimeError('installed runtime boundary qualification failed')
    return True


def _qualify_installed_release_preflight(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Exercise partial and strict release verdicts against the installed wheel."""
    source = (
        "import os,sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from tests.test_release_preflight import ReleasePreflightTests; "
        "names=['test_skipped_checks_are_visibly_partial_and_optionally_fail_closed',"
        "'test_git_stdout_limit_is_byte_bounded_and_fails_closed',"
        "'test_git_failures_do_not_echo_private_output',"
        "'test_git_runner_discards_stderr_but_retains_status_stdout',"
        "'test_git_runner_preserves_fallback_without_posix_group_support',"
        "'test_fail_on_skipped_keeps_complete_pass_and_failed_preflight_status',"
        "'test_tag_check_fails_closed_on_local_git_errors_before_remote_query',"
        "'test_verification_failures_do_not_echo_child_output',"
        "'test_default_verification_runner_discards_large_child_output',"
        "'test_release_preflight_uses_discarding_runner_for_real_verification',"
        "'test_unconfirmed_git_cleanup_stops_release_before_verification']; "
        "names += ['test_git_output_is_drained_in_bounded_chunks_after_overflow',"
        "'test_git_timeout_reaps_owned_process_group_even_after_parent_exits',"
        "'test_git_timeout_fails_closed_and_refuses_unconfirmed_cleanup',"
        "'test_git_late_success_is_not_reported_as_pass_and_reaped_pid_is_not_signaled',"
        "'test_git_deadline_rejects_invalid_budget_before_launch'] if os.name=='posix' and hasattr(os,'killpg') else []; "
        "names += ['test_git_remote_timeout_against_real_unresponsive_loopback',"
        "'test_release_preflight_checks_real_local_and_remote_git_tags'] if os.name=='posix' and hasattr(os,'killpg') and __import__('shutil').which('git') else []; "
        "suite=unittest.TestSuite(ReleasePreflightTests(name) for name in names); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==len(names) and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), '-I', '-c', source, str(repo_root)], cwd=isolated_dir)
    return True


def _qualify_installed_http_execution_boundary(repo_root: Path, python_bin: Path, isolated_dir: Path,
                                                partition: Optional[int] = None) -> bool:
    """Exercise HTTP mapping, transport and durable failure paths in the wheel."""
    if partition is not None and (type(partition) is not int or partition not in (0, 1)):
        raise ValueError('invalid installed runtime test partition')
    source = (
        "import sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from tests.test_connectors import ConnectorTests; from tests.test_executor import ExecutorTests; "
        "from tests.test_http_assertions import HttpAssertionTests; "
        "from tests.test_cancellation import CancellationTests; "
        "from tests.test_retention import StateRetentionTests; "
        "from tests.test_preflight import WorkflowPreflightTests; "
        "from tests.test_http_request_preflight import HttpRequestPreflightTests; "
        "from tests.test_preflight_stdin import PreflightStdinTests; "
        "from tests.test_draft_diff import DraftDiffTests; "
        "from tests.test_bundle_http_preflight import BundleHttpPreflightTests; "
        "from tests.test_reviewed_bundle import ReviewedBundleTests; "
        "from tests.test_reviewed_bundle_diff import ReviewedBundleDiffTests; "
        "from tests.test_reviewed_bundle_resume import ReviewedBundleResumeTests; "
        "from tests.test_bundle_gate_preview import BundleGatePreviewTests; "
        "from tests.test_bundle_gate_guard import BundleGateGuardTests; "
        "from tests.test_bundle_service_release import BundleServiceReleaseTests; "
        "from tests.test_bundle_explain import BundleExplainTests; "
        "from tests.test_bundle_export_dsl import BundleDslExportTests; "
        "from tests.test_bundle_publication import BundlePublicationTests; "
        "from tests.test_workflow_diff_values import WorkflowDiffValueTests; "
        "from tests.test_retry_inheritance import RetryInheritanceTests; "
        "from tests.test_visualizer import VisualizerTests; "
        "from tests.test_authoring_scale import AuthoringScaleTests; "
        "from tests.test_example_skill_cli import ExampleSkillTests; "
        "from tests.test_skill_preflight import SkillPreflightTests; "
        "from tests.test_skill_explanation import SkillExplanationTests; "
        "from tests.test_required_skill_steps import RequiredSkillStepsTests; "
        "from tests.test_explanation_page import ExplanationPageTests; "
        "from tests.test_draft_release_preflight import DraftReleasePreflightTests; "
        "from tests.test_guarded_workflow_publication import GuardedWorkflowPublicationTests; "
        "from tests.test_configured_go_live import ConfiguredGoLiveTests; "
        "from tests.test_explain import WorkflowExplanationTests; "
        "from tests.test_execution_notes import ExecutionNotesTests; "
        "from tests.test_cli_startup import CliStartupTests; "
        "from tests.test_workflow_structure import WorkflowStructureTests; "
        "from tests.test_workflow_metadata import WorkflowMetadataTests; "
        "from tests.test_cli_publication_admission import CliPublicationAdmissionTests; "
        "from tests.test_cli_json_files import CliJsonFileTests; "
        "from tests.test_authoring_outputs import AuthoringOutputTests; "
        "from tests.test_atomic_authoring_output import AtomicAuthoringOutputTests; "
        "from tests.test_editor_export_check import EditorExportCheckTests; "
        "from tests.test_json_value_boundaries import JsonValueBoundaryTests; "
        "from tests.test_json_duplicate_admission import JsonDuplicateAdmissionTests; "
        "from tests.test_http_json_admission import HttpJsonAdmissionTests; "
        "from tests.test_approval_concurrency import ApprovalConcurrencyTests; "
        "from tests.test_legacy_waiting_audit import LegacyWaitingAuditTests; "
        "from tests.test_approval_preconditions import ApprovalPreconditionTests; "
        "from tests.test_console_approval_preconditions import ConsoleApprovalPreconditionTests; "
        "from tests.test_quickstart_approval_preconditions import QuickstartApprovalPreconditionTests; "
        "from tests.test_quickstart_handoff import QuickstartHandoffTests; "
        "from tests.test_quickstart_execution_notes import QuickstartExecutionNotesTests; "
        "from tests.test_approval_review import ApprovalReviewTests; "
        "from tests.test_approval_effects import ApprovalEffectsTests; "
        "from tests.test_gate_trace import GateTraceTests; "
        "from tests.test_gate_history import GateHistoryTests; "
        "from tests.test_execution_visit_limit import ExecutionVisitLimitTests; "
        "from tests.test_deadline_checkpoint import DeadlineCheckpointTests; "
        "from tests.test_run_event_page import RunEventPageTests; "
        "from tests.test_approval_outcome import ApprovalOutcomeTests; "
        "from tests.test_audit_consistency_summary import AuditConsistencySummaryTests; "
        "from tests.test_run_audit_pages import RunAuditPageTests; "
        "from tests.test_run_audit_scan import RunAuditScanTests; "
        "from tests.test_offline_run_audit_scan import OfflineRunAuditScanTests; "
        "from tests.test_guarded_restore_audit import GuardedRestoreAuditTests; "
        "from tests.test_local_approval_lease import LocalApprovalLeaseTests; "
        "from tests.test_service_approval_lease import ServiceApprovalLeaseTests; "
        "from tests.test_cancellation_lease import CancellationLeaseTests; "
        "from tests.test_scheduler_run_write_lease import SchedulerRunWriteLeaseTests; "
        "from tests.test_scheduler_transaction_clock import SchedulerTransactionClockTests; "
        "from tests.test_sqlite_mode_isolation import SQLiteModeIsolationTests; "
        "from tests.test_service_approval_review import ServiceApprovalReviewTests; "
        "from tests.test_secret_file_reads import SecretFileReadTests; "
        "from tests.test_service_config_reads import ServiceConfigReadTests; "
        "from tests.test_input_schema import InputSchemaTests; "
        "from tests.test_service_bootstrap import ServiceBootstrapTests; "
        "from tests.test_service_doctor import ServiceDoctorTests; "
        "from tests.test_quickstart import InstalledQuickstartTests; "
        "from tests.test_two_stage_http_example import TwoStageHttpExampleTests; "
        "from tests.test_http_rehearsal import HttpRehearsalTests; "
        "from tests.test_action_rehearsal import ActionRehearsalTests; "
        "from tests.test_local_run_review import LocalRunReviewTests; "
        "from tests.test_run_http_results import RunHttpResultTests; "
        "from tests.test_production_baseline_workspace import ProductionBaselineWorkspaceTests; "
        "from tests.test_service_soak_workspace import ServiceSoakWorkspaceTests; "
        "from tests.test_interrupted_workspace import InterruptedWorkspaceTests; "
        "from tests.test_service import RuntimeServiceTests; "
        "from tests.test_service_client import ServiceClientTests; "
        "from tests.test_cli import CliTests; "
        "from tests.test_workflow_explanation_remote import WorkflowExplanationClientTests; "
        "from tests.test_quickstart_preview import QuickstartPreviewTests; "
        "from tests.test_skill_http_actions import SkillHttpActionTests; "
        "from tests.test_skill_http_retry import SkillHttpRetryTests; "
        "from tests.test_skill_http_assertions import SkillHttpAssertionTests; "
        "cases=[(ServiceBootstrapTests,'test_concurrent_cli_rotation_cannot_both_commit_after_the_final_check'),"
        "(ServiceBootstrapTests,'test_rotate_refuses_same_inode_rewrite_and_preserves_the_changed_value'),"
        "(ServiceBootstrapTests,'test_rotate_does_not_remove_a_temporary_name_that_it_did_not_create'),"
        "(ServiceBootstrapTests,'test_rotate_refuses_to_publish_a_value_the_reader_would_reject'),"
        "(ServiceBootstrapTests,'test_rotate_sync_failure_reports_that_the_new_token_is_already_visible'),"
        "(ServiceBootstrapTests,'test_rotate_uses_the_pinned_directory_if_the_visible_parent_changes_at_commit'),"
        "(ServiceBootstrapTests,'test_rotate_has_no_unlocked_fallback'),"
        "(ServiceBootstrapTests,'test_workspace_replaced_before_descriptor_open_is_not_adopted_for_cleanup'),"
        "(ServiceBootstrapTests,'test_service_init_interrupt_cleans_a_pinned_workspace_and_returns_130'),"
        "(ServiceDoctorTests,'test_bind_check_agrees_with_runtime_on_a_recently_closed_listener'),"
        "(ServiceDoctorTests,'test_bind_check_detects_listen_failure_and_closes_the_socket'),"
        "(ServiceDoctorTests,'test_text_doctor_has_fixed_guidance_and_the_same_exit_as_json'),"
        "(ServiceDoctorTests,'test_text_doctor_explains_skipped_checks_without_echoing_invalid_config'),"
        "(InstalledQuickstartTests,'test_quickstart_refuses_a_replacement_at_the_service_bootstrap_handoff'),"
        "(InstalledQuickstartTests,'test_quickstart_does_not_report_success_if_initial_run_moves_the_root'),"
        "(InstalledQuickstartTests,'test_quickstart_interrupt_preserves_unverified_root_and_prints_fixed_warning'),"
        "(InstalledQuickstartTests,'test_quickstart_is_backup_ready_before_service_or_decision'),"
        "(InstalledQuickstartTests,'test_quickstart_waiting_gate_survives_guarded_backup_before_first_service'),"
        "(InstalledQuickstartTests,'test_quickstart_scheduler_initialization_failure_cleans_owned_workspace'),"
        "(InstalledQuickstartTests,'test_quickstart_refuses_workspace_replaced_during_scheduler_initialization'),"
        "(StateRetentionTests,'test_purge_explicitly_enables_uri_and_keeps_attached_runs_read_only'),"
        "(StateRetentionTests,'test_apply_publishes_verified_copy_and_preserves_protected_and_source_state'),"
        "(StateRetentionTests,'test_v2_policy_disposes_cancelled_runs_and_their_cancellation_ledger'),"
        "(StateRetentionTests,'test_v3_policy_disposes_interrupted_runs_and_execution_ledger'),"
        "(StateRetentionTests,'test_retention_removes_timeout_projection_only_from_retained_copy'),"
        "(ConnectorTests,'test_http_protocol_and_invalid_url_errors_are_value_free'),"
        "(ConnectorTests,'test_malformed_provider_status_is_a_value_free_connector_failure'),"
        "(ConnectorTests,'test_hostname_encoding_error_is_a_value_free_failure'),"
        "(ConnectorTests,'test_wire_invalid_static_host_and_header_fail_before_credentials_and_transport'),"
        "(ConnectorTests,'test_wire_header_check_preserves_replacements_casing_order_and_latin1'),"
        "(ConnectorTests,'test_wire_invalid_resolved_header_is_redacted_and_not_sent'),"
        "(ConnectorTests,'test_origin_allowlists_admit_long_targets_without_relaxing_either_boundary'),"
        "(ConnectorTests,'test_service_origin_policy_normalizes_and_rejects_ambiguous_values'),"
        "(ConnectorTests,'test_array_mapping_indices_match_preflight_without_unbounded_conversion'),"
        "(ConnectorTests,'test_query_mapping_rejects_unencodable_text_without_network_or_disclosure'),"
        "(ConnectorTests,'test_oversized_repeated_query_mappings_stop_before_full_url_encoding'),"
        "(ConnectorTests,'test_query_mapping_url_limit_and_final_overwrite_match_runtime'),"
        "(ConnectorTests,'test_bounded_query_encoding_matches_standard_library'),"
        "(ConnectorTests,'test_single_oversized_query_value_is_not_encoded'),"
        "(ConnectorTests,'test_unescaped_request_target_fails_before_credential_resolution'),"
        "(ConnectorTests,'test_raw_tab_in_url_is_rejected_before_query_normalization_or_credentials'),"
        "(ConnectorTests,'test_tab_in_unsent_fragment_and_encoded_tab_query_remain_usable'),"
        "(ConnectorTests,'test_raw_tab_cannot_silently_change_a_real_loopback_destination'),"
        "(ConnectorTests,'test_raw_tab_in_authority_is_refused_before_credentials'),"
        "(ConnectorTests,'test_query_mapping_encoding_and_percent_encoded_paths_remain_usable'),"
        "(ConnectorTests,'test_percent_encoded_target_reaches_real_loopback_server'),"
        "(SkillHttpActionTests,'test_action_rejects_unescaped_path_before_compilation'),"
        "(SkillHttpAssertionTests,'test_assertion_rejects_unescaped_path_before_compilation'),"
        "(ConnectorTests,'test_invalid_http_body_does_not_resolve_credentials'),"
        "(ConnectorTests,'test_oversized_repeated_body_mapping_fails_before_copying_values'),"
        "(ConnectorTests,'test_overwritten_large_mappings_are_not_copied_before_final_body'),"
        "(ConnectorTests,'test_python_api_preserves_aliased_body_and_input_mapping_semantics'),"
        "(ConnectorTests,'test_bounded_body_mapping_preserves_overwrites_and_input_ownership'),"
        "(ConnectorTests,'test_mapped_body_accepts_exact_limit_and_rejects_one_more_byte'),"
        "(ConnectorTests,'test_bounded_body_mapping_matches_legacy_output_and_error_order'),"
        "(ConnectorTests,'test_json_body_mapping_matches_legacy_across_seeded_cases'),"
        "(ConnectorTests,'test_mixed_body_and_query_mapping_reaches_loopback_unchanged'),"
        "(ConnectorTests,'test_valid_http_body_keeps_credential_content_type_precedence'),"
        "(ConnectorTests,'test_malformed_later_credential_is_rejected_before_any_resolution'),"
        "(ConnectorTests,'test_valid_multiple_credentials_keep_resolution_order_and_overwrite_behavior'),"
        "(ExecutorTests,'test_http_protocol_failure_completes_failure_path_without_leaking_error'),"
        "(ExecutorTests,'test_unescaped_http_path_is_a_durable_failed_run'),"
        "(ExecutorTests,'test_hostname_encoding_failure_is_a_durable_value_free_failure'),"
        "(ExecutorTests,'test_static_wire_failure_is_durable_without_credentials_or_http'),"
        "(ExecutorTests,'test_missing_digit_like_array_mapping_follows_failure_path'),"
        "(ExecutorTests,'test_query_mapping_encoding_failure_is_a_durable_failed_run'),"
        "(ExecutorTests,'test_repeated_large_query_fails_durably_before_credentials_and_network'),"
        "(ExecutorTests,'test_oversized_http_body_fails_durably_without_credential_resolution'),"
        "(ExecutorTests,'test_repeated_large_body_mapping_fails_durably_before_credentials_and_network'),"
        "(ExecutorTests,'test_invalid_credential_descriptor_fails_durably_before_any_resolution'),"
        "(ExecutorTests,'test_http_protocol_failure_obeys_existing_retry_policy'),"
        "(HttpAssertionTests,'test_protocol_failure_is_value_free_and_follows_failure_transition'),"
        "(CancellationTests,'test_cancel_during_malformed_http_response_prevents_retry'),"
        "(WorkflowPreflightTests,'test_array_mapping_indices_are_bounded_and_consistent'),"
        "(WorkflowPreflightTests,'test_http_mapping_preflight_work_budget_is_bounded_before_mapping'),"
        "(WorkflowPreflightTests,'test_http_preflight_schema_preserves_legacy_shape_and_codes'),"
        "(WorkflowPreflightTests,'test_preflight_text_escapes_controls_and_preserves_unicode_metadata'),"
        "(WorkflowExplanationTests,'test_text_preserves_existing_plain_output_exactly'),"
        "(VisualizerTests,'test_layout_only_edits_preserve_source_http_timeout_value_and_type'),"
        "(VisualizerTests,'test_http_repair_preserves_literal_title_and_unedited_action_fields'),"
        "(VisualizerTests,'test_unchanged_legacy_http_metadata_survives_other_edits_without_coercion'),"
        "(VisualizerTests,'test_new_ill_typed_http_graph_edits_are_not_coerced_or_mistaken_for_the_original'),"
        "(VisualizerTests,'test_http_timeout_edits_require_exact_integers_without_confusing_bool_with_one'),"
        "(WorkflowExplanationTests,'test_text_escapes_every_displayed_identifier_without_mutating_report'),"
        "(WorkflowExplanationTests,'test_cli_text_escapes_valid_dsl_metadata_but_json_and_source_stay_literal'),"
        "(CliStartupTests,'test_execution_notes_require_text_before_loading_runtime_or_workflow'),"
        "(CliStartupTests,'test_skill_explanation_stays_offline_without_input_or_a_workspace'),"
        "(CliStartupTests,'test_fresh_skill_diff_does_not_load_service_execution_or_storage'),"
        "(CliStartupTests,'test_bundle_explanation_and_dsl_export_leave_service_execution_and_state_modules_unloaded'),"
        "(CliStartupTests,'test_offline_authoring_commands_do_not_load_service_execution_or_state_modules'),"
        "(CliStartupTests,'test_offline_authoring_file_refusals_remain_light_and_create_no_state'),"
        "(CliStartupTests,'test_real_execution_after_offline_authoring_loads_the_runtime_and_still_waits'),"
        "(CliStartupTests,'test_bindings_remain_patchable_after_partial_loading_and_full_transition'),"
        "(CliStartupTests,'test_help_and_version_do_not_load_execution_or_service_modules'),"
        "(CliStartupTests,'test_argument_refusals_do_not_load_execution_or_service_modules'),"
        "(CliStartupTests,'test_execution_still_works_after_help_in_the_same_process'),"
        "(CliStartupTests,'test_existing_runtime_bindings_remain_patchable_before_first_command'),"
        "(CliStartupTests,'test_repeat_invocations_reuse_the_grammar_but_reparse_help_options_and_errors'),"
        "(CliStartupTests,'test_console_builds_only_the_requested_command_and_keeps_complete_diagnostics'),"
        "(CliStartupTests,'test_concurrent_callers_have_separate_grammars_and_fresh_repeatable_options'),"
        "(WorkflowPreflightTests,'test_detailed_preflight_reports_non_object_root_body_as_mapping_parent_error'),"
        "(WorkflowPreflightTests,'test_detailed_preflight_redacts_undeclared_input_names_but_preserves_legacy_path'),"
        "(WorkflowPreflightTests,'test_detailed_cli_preflight_omits_undeclared_input_names'),"
        "(WorkflowPreflightTests,'test_cli_preflight_text_names_the_declared_nested_field_and_required_mapping'),"
        "(WorkflowPreflightTests,'test_missing_field_hints_check_the_local_object_and_limit_long_lists'),"
        "(WorkflowPreflightTests,'test_preflight_text_never_prints_undeclared_or_unverified_paths'),"
        "(WorkflowPreflightTests,'test_preflight_text_uses_fixed_guidance_when_report_paths_cannot_be_verified'),"
        "(RuntimeServiceTests,'test_opt_in_remote_http_preflight_is_bounded_read_only_and_versioned'),"
        "(RuntimeServiceTests,'test_remote_detailed_preflight_explains_non_object_root_body'),"
        "(RuntimeServiceTests,'test_detailed_remote_preflight_omits_undeclared_input_names'),"
        "(ServiceClientTests,'test_http_preflight_version_and_value_free_response_are_strict'),"
        "(ServiceClientTests,'test_preflight_rejects_malformed_status_and_nonboolean_safety'),"
        "(ServiceClientTests,'test_operational_readiness_rejects_contradictions_without_changing_valid_report_order'),"
        "(ServiceClientTests,'test_operational_readiness_rejects_duplicate_raw_status'),"
        "(ServiceClientTests,'test_service_wait_shares_real_transport_budget_and_does_not_contact_after_expiry'),"
        "(ServiceClientTests,'test_service_wait_refuses_late_ready_and_retains_the_last_complete_probe'),"
        "(ServiceClientTests,'test_service_wait_zero_budget_is_one_ordinary_probe'),"
        "(ServiceClientTests,'test_service_probe_refuses_duplicate_fields_in_an_otherwise_ready_reply'),"
        "(ServiceClientTests,'test_service_probe_contains_unreadable_not_ready_body'),"
        "(AuditConsistencySummaryTests,'test_large_sqlite_window_reports_missing_audit_without_exporting_run_ids'),"
        "(AuditConsistencySummaryTests,'test_summary_client_refuses_old_wrong_or_contradictory_replies_without_fallback'),"
        "(RunAuditPageTests,'test_page_walk_finds_an_older_gap_without_skipping_an_updated_run'),"
        "(RunAuditPageTests,'test_byte_budget_returns_a_shorter_page_and_resumes_without_dropping_rows'),"
        "(RunAuditPageTests,'test_client_checks_page_identity_order_and_coverage_without_fallback'),"
        "(RunAuditScanTests,'test_scan_budget_can_resume_and_a_complete_scan_finds_an_old_gap'),"
        "(RunAuditScanTests,'test_unavailable_or_nonadvancing_page_preserves_the_last_accepted_cursor'),"
        "(RunAuditScanTests,'test_complete_clean_and_initial_unavailable_are_distinct'),"
        "(RunAuditScanTests,'test_interrupt_during_second_request_reports_only_the_completed_page'),"
        "(OfflineRunAuditScanTests,'test_restored_copy_is_scanned_without_starting_service_or_changing_database_bytes'),"
        "(OfflineRunAuditScanTests,'test_missing_state_is_not_created_and_live_scheduler_is_refused'),"
        "(OfflineRunAuditScanTests,'test_a_commit_during_scan_invalidates_progress_even_without_an_active_lease_at_end'),"
        "(OfflineRunAuditScanTests,'test_replaced_marker_is_not_accepted_even_with_the_same_contents'),"
        "(GuardedRestoreAuditTests,'test_guard_finds_gap_after_normal_scan_budget_and_leaves_no_destination'),"
        "(GuardedRestoreAuditTests,'test_guard_accepts_clean_snapshot_and_returns_existing_restore_report'),"
        "(GuardedRestoreAuditTests,'test_guard_does_not_initialize_missing_projections_or_leave_an_interrupted_stage'),"
        "(CliTests,'test_remote_preflight_http_mapping_checks_are_explicit'),"
        "(CliTests,'test_service_wait_config_uses_only_the_configured_loopback_address'),"
        "(CliTests,'test_service_wait_config_refuses_bad_targets_without_contacting_a_listener'),"
        "(CliTests,'test_service_wait_rejects_conflicting_target_options_before_probing'),"
        "(CliTests,'test_validate_json_non_object_roots_keep_structured_refusal_and_input'),"
        "(CliTests,'test_validate_json_object_reports_preserve_schema_and_validator_results'),"
        "(CliTests,'test_authoring_publish_refuses_tampered_artifact_before_state_initialization'),"
        "(CliTests,'test_remote_preflight_text_format_matches_local_and_preserves_exit_codes'),"
        "(CliTests,'test_remote_preflight_text_cannot_inject_terminal_control_characters'),"
        "(WorkflowExplanationClientTests,'test_cli_service_workflow_preflight_uses_optional_input'),"
        "(CliTests,'test_remote_preflight_malformed_response_is_value_free'),"
        "(WorkflowPreflightTests,'test_opt_in_http_mapping_preflight_catches_deterministic_failures'),"
        "(WorkflowPreflightTests,'test_opt_in_http_mapping_preflight_accepts_overwritten_values'),"
        "(WorkflowPreflightTests,'test_cli_opt_in_http_mapping_preflight_is_value_free'),"
        "(WorkflowPreflightTests,'test_cli_text_detailed_preflight_identifies_node_and_correction'),"
        "(WorkflowPreflightTests,'test_http_preflight_bounds_issues_without_losing_blocked_node_count'),"
        "(WorkflowPreflightTests,'test_http_assertion_mapping_is_checked_without_altering_workflow_or_input'),"
        "(WorkflowPreflightTests,'test_opt_in_preflight_does_not_evaluate_aliased_python_request'),"
        "(WorkflowPreflightTests,'test_very_long_array_indices_do_not_require_large_integer_conversion'),"
        "(WorkflowPreflightTests,'test_cli_reports_missing_array_mapping_without_echoing_input'),"
        "(QuickstartPreviewTests,'test_array_mapping_indices_are_preflighted_before_workspace_creation'),"
        "(QuickstartPreviewTests,'test_preview_and_initial_gate_keep_large_integer_input_exact_without_a_request'),"
        "(QuickstartPreviewTests,'test_static_http_request_defects_are_refused_before_preview_or_provisioning'),"
        "(QuickstartPreviewTests,'test_cli_refuses_origin_conflict_and_corrected_skill_keeps_legacy_preview'),"
        "(QuickstartPreviewTests,'test_unescaped_http_path_is_refused_before_preview_or_workspace'),"
        "(QuickstartPreviewTests,'test_invalid_query_mapping_is_refused_before_preview_or_bootstrap'),"
        "(QuickstartPreviewTests,'test_oversized_mapped_query_is_refused_before_workspace'),"
        "(QuickstartPreviewTests,'test_quickstart_query_size_uses_final_overwrite'),"
        "(QuickstartPreviewTests,'test_http_assertion_oversized_query_refuses_before_workspace'),"
        "(QuickstartPreviewTests,'test_body_mapping_parent_conflicts_are_refused_before_workspace'),"
        "(QuickstartPreviewTests,'test_oversized_mapped_body_is_refused_before_workspace_or_credentials'),"
        "(QuickstartPreviewTests,'test_body_mapping_size_limit_matches_runtime_json_bytes'),"
        "(QuickstartPreviewTests,'test_cli_refuses_oversized_mapped_body_without_disclosing_input'),"
        "(QuickstartPreviewTests,'test_body_size_check_uses_final_overwrites_not_intermediate_values'),"
        "(QuickstartPreviewTests,'test_body_overlay_json_matches_runtime_serialization'),"
        "(QuickstartPreviewTests,'test_oversized_body_size_check_stops_before_serializing_all_repeated_values'),"
        "(QuickstartPreviewTests,'test_body_mapping_preview_matches_runtime_overwrites_without_mutating_input'),"
        "(QuickstartPreviewTests,'test_body_mapping_preview_matches_runtime_across_nested_overwrites'),"
        "(QuickstartPreviewTests,'test_cli_refuses_static_body_parent_conflict_without_private_values'),"
        "(QuickstartPreviewTests,'test_valid_nested_body_mapping_executes_only_after_approval'),"
        "(QuickstartPreviewTests,'test_query_mapping_accepts_scalars_and_absent_optional_input'),"
        "(QuickstartPreviewTests,'test_query_check_preserves_existing_invalid_input_preview_report'),"
        "(QuickstartPreviewTests,'test_cli_and_http_assertion_refuse_invalid_query_values_without_disclosure'),"
        "(QuickstartPreviewTests,'test_valid_query_input_reaches_http_only_after_approval')]; "
        "suite=unittest.TestSuite(cls(name) for cls,name in cases); "
        "notes=unittest.defaultTestLoader.loadTestsFromTestCase(ExecutionNotesTests); "
        "structure=unittest.defaultTestLoader.loadTestsFromTestCase(WorkflowStructureTests); "
        "metadata=unittest.defaultTestLoader.loadTestsFromTestCase(WorkflowMetadataTests); "
        "publication=unittest.defaultTestLoader.loadTestsFromTestCase(CliPublicationAdmissionTests); "
        "json_files=unittest.defaultTestLoader.loadTestsFromTestCase(CliJsonFileTests); "
        "json_files.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(AuthoringOutputTests)); "
        "json_files.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(AtomicAuthoringOutputTests)); "
        "json_files.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(EditorExportCheckTests)); "
        "json_values=unittest.defaultTestLoader.loadTestsFromTestCase(JsonValueBoundaryTests); "
        "json_duplicates=unittest.defaultTestLoader.loadTestsFromTestCase(JsonDuplicateAdmissionTests); "
        "http_json=unittest.defaultTestLoader.loadTestsFromTestCase(HttpJsonAdmissionTests); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(HttpRequestPreflightTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PreflightStdinTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DraftDiffTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleHttpPreflightTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewedBundleTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewedBundleDiffTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewedBundleResumeTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleGatePreviewTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleGateGuardTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleServiceReleaseTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleExplainTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleDslExportTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundlePublicationTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(WorkflowDiffValueTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RetryInheritanceTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ExampleSkillTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SkillPreflightTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SkillExplanationTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RequiredSkillStepsTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ExplanationPageTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(AuthoringScaleTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DraftReleasePreflightTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GuardedWorkflowPublicationTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ConfiguredGoLiveTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ServiceConfigReadTests)); "
        "http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(InputSchemaTests)); "
        "approvals=unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalConcurrencyTests); "
        "approvals.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LegacyWaitingAuditTests)); "
        "approval_guards=unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalPreconditionTests); "
        "console_guards=unittest.defaultTestLoader.loadTestsFromTestCase(ConsoleApprovalPreconditionTests); "
        "quickstart_guards=unittest.defaultTestLoader.loadTestsFromTestCase(QuickstartApprovalPreconditionTests); "
        "quickstart_guards.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(QuickstartHandoffTests)); "
        "quickstart_guards.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(QuickstartExecutionNotesTests)); "
        "approval_review=unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalReviewTests); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalEffectsTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GateTraceTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GateHistoryTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ExecutionVisitLimitTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DeadlineCheckpointTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RunEventPageTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ServiceApprovalReviewTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalOutcomeTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LocalApprovalLeaseTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ServiceApprovalLeaseTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(CancellationLeaseTests)); "
        "approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SecretFileReadTests)); "
        "two_stage=unittest.defaultTestLoader.loadTestsFromTestCase(TwoStageHttpExampleTests); "
        "two_stage.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(HttpRehearsalTests)); "
        "two_stage.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ActionRehearsalTests)); "
        "two_stage.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SkillHttpRetryTests)); "
        "local_review=unittest.defaultTestLoader.loadTestsFromTestCase(LocalRunReviewTests); "
        "local_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RunHttpResultTests)); "
        "baseline_workspace=unittest.defaultTestLoader.loadTestsFromTestCase(ProductionBaselineWorkspaceTests); "
        "soak_workspace=unittest.defaultTestLoader.loadTestsFromTestCase(ServiceSoakWorkspaceTests); "
        "recovery_workspace=unittest.defaultTestLoader.loadTestsFromTestCase(InterruptedWorkspaceTests); "
        "scheduler_run_writes=unittest.defaultTestLoader.loadTestsFromTestCase(SchedulerRunWriteLeaseTests); "
        "scheduler_run_writes.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SchedulerTransactionClockTests)); "
        "scheduler_run_writes.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SQLiteModeIsolationTests)); "
        "expected=len(cases)+notes.countTestCases()+structure.countTestCases()+metadata.countTestCases()+publication.countTestCases()+json_files.countTestCases()+json_values.countTestCases()+json_duplicates.countTestCases()+http_json.countTestCases()+approvals.countTestCases()+approval_guards.countTestCases()+console_guards.countTestCases()+quickstart_guards.countTestCases()+approval_review.countTestCases()+two_stage.countTestCases()+local_review.countTestCases()+baseline_workspace.countTestCases()+soak_workspace.countTestCases()+recovery_workspace.countTestCases()+scheduler_run_writes.countTestCases(); "
        "suite.addTests(notes); suite.addTests(structure); suite.addTests(metadata); suite.addTests(publication); suite.addTests(json_files); suite.addTests(json_values); suite.addTests(json_duplicates); suite.addTests(http_json); suite.addTests(approvals); suite.addTests(approval_guards); suite.addTests(console_guards); suite.addTests(quickstart_guards); suite.addTests(approval_review); suite.addTests(two_stage); suite.addTests(local_review); suite.addTests(baseline_workspace); suite.addTests(soak_workspace); suite.addTests(recovery_workspace); "
        "suite.addTests(scheduler_run_writes); "
        "inventory=tuple(suite); "
        "sys.exit('invalid installed runtime test inventory') if (len(inventory)!=expected "
        "or any(not isinstance(test,unittest.TestCase) for test in inventory) "
        "or len({test.id() for test in inventory})!=expected) else None; "
        "partition=sys.argv[2] if len(sys.argv)>2 else None; "
        "sys.exit('invalid installed runtime test partition') if partition not in (None,'0','1') else None; "
        "selected=inventory if partition is None else inventory[int(partition)::2]; "
        "result=unittest.TextTestRunner().run(unittest.TestSuite(selected)); "
        "sys.exit(0 if selected and result.testsRun==len(selected) and not result.skipped and result.wasSuccessful() else 1)"
    )
    command = [str(python_bin), '-I', '-c', source, str(repo_root)]
    if partition is not None:
        command.append(str(partition))
    _run(command, cwd=isolated_dir)
    return True


def _qualify_installed_skill_comment_boundary(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Verify comment handling through the installed parser, CLI and local UI helper."""
    source = (
        "import sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from tests.test_parser import ParserTests; "
        "from tests.test_skill_compile_diagnostics import SkillCompileDiagnosticTests; "
        "cases=[(ParserTests,'test_standalone_html_comment_blocks_do_not_create_workflow_steps_or_hints'),"
        "(ParserTests,'test_standalone_comments_do_not_hide_live_annotations_or_fenced_examples'),"
        "(ParserTests,'test_hidden_checklist_heading_does_not_override_visible_workflow'),"
        "(ParserTests,'test_adjacent_standalone_comments_cannot_expose_later_hidden_steps'),"
        "(ParserTests,'test_standalone_comment_never_silently_discards_following_text_or_declarations'),"
        "(ParserTests,'test_standalone_comment_rules_allow_adjacent_comments_and_separate_declarations'),"
        "(ParserTests,'test_unclosed_standalone_html_comment_is_refused_without_source_content'),"
        "(ParserTests,'test_list_prefixed_html_comments_are_not_steps_or_guidance'),"
        "(ParserTests,'test_list_comment_prefix_preserves_visible_steps_and_annotations'),"
        "(ParserTests,'test_list_comment_ambiguous_or_unclosed_blocks_fail_without_source'),"
        "(ParserTests,'test_list_comments_in_numbered_process_and_fenced_examples'),"
        "(ParserTests,'test_inline_html_comments_do_not_create_steps_or_guidance'),"
        "(ParserTests,'test_inline_comment_syntax_in_code_spans_and_escaped_text_is_literal'),"
        "(ParserTests,'test_escaped_backticks_do_not_turn_real_comments_into_code'),"
        "(ParserTests,'test_unclosed_or_ambiguous_inline_comments_are_refused_without_source'),"
        "(ParserTests,'test_inline_comment_scanning_keeps_http_annotations_and_uses_linear_storage'),"
        "(SkillCompileDiagnosticTests,'test_html_comment_compile_boundary_is_value_free_and_compatible'),"
        "(SkillCompileDiagnosticTests,'test_inline_comment_compile_boundary_is_value_free'),"
        "(SkillCompileDiagnosticTests,'test_comment_diagnostics_are_opt_in_bounded_and_source_free'),"
        "(SkillCompileDiagnosticTests,'test_comment_diagnostic_keeps_prior_reasons_and_rejects_invalid_evidence'),"
        "(SkillCompileDiagnosticTests,'test_standalone_comment_trailing_text_is_refused_without_disclosure'),"
        "(SkillCompileDiagnosticTests,'test_list_comment_compile_boundary_is_value_free_and_compatible')]; "
        "suite=unittest.TestSuite(cls(name) for cls,name in cases); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==len(cases) and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), '-I', '-c', source, str(repo_root)], cwd=isolated_dir)
    return True


def _qualify_installed_skill_read_boundary(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Qualify POSIX FIFO replacement handling using the installed package."""
    source = (
        "import importlib.util,os,sys,unittest; "
        "sys.exit(0) if not (hasattr(os,'mkfifo') and hasattr(os,'O_NONBLOCK')) else None; "
        "spec=importlib.util.spec_from_file_location('installed_parser_tests',sys.argv[1]); "
        "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "names=['test_skill_path_swapped_to_fifo_does_not_block_reader',"
        "'test_skill_cli_entries_reject_a_swapped_fifo_without_output_or_workspace']; "
        "suite=unittest.defaultTestLoader.loadTestsFromNames(names,module.ParserTests); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==len(names) and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), '-I', '-c', source, str(repo_root / 'tests' / 'test_parser.py')], cwd=isolated_dir)
    return True


def _qualify_installed_reader_boundaries(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    # Each subprocess owns its test files, patches and SQLite state. All three
    # read the installed package; none needs the later service-bootstrap fixture.
    checks = (_qualify_installed_audit_snapshot, _qualify_installed_skill_read_boundary,
              _qualify_installed_skill_comment_boundary)
    return _qualify_isolated_checks(((check, (repo_root, python_bin, isolated_dir)) for check in checks),
                                    "installed reader qualification failed")


def _qualify_installed_audit_snapshot(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Run named concurrency regressions against the installed package only."""
    source = (
        # Spawned WAL fixtures must be importable by their real module names.
        # Add the test package root only, not the source implementation path.
        "import sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from tests.test_audit_integrity import AuditIntegrityTests; "
        "from tests.test_audit_evidence import AuditEvidenceExportTests; "
        "from tests.test_audit_evidence_cli import AuditEvidenceCliTests; "
        "names=['test_audit_verification_uses_one_snapshot_across_concurrent_append',"
        "'test_audit_verification_releases_only_its_own_transaction_on_failure',"
        "'test_audit_verification_retains_caller_uncommitted_writes',"
        "'test_readonly_audit_verification_releases_snapshot_without_writing',"
        "'test_audit_page_count_and_rows_share_snapshot_during_concurrent_append']; "
        "evidence_names=['test_export_chain_and_page_share_snapshot_during_concurrent_append',"
        "'test_export_does_not_mix_later_tampering_into_a_verified_snapshot',"
        "'test_missing_source_is_not_initialized_or_exported',"
        "'test_legacy_unsealed_audit_is_rejected_without_migration',"
        "'test_unversioned_state_still_requires_explicit_upgrade_without_mutation',"
        "'test_export_opens_existing_database_read_only_and_redacts_sqlite_failures',"
        "'test_optional_page_consistency_checks_counts_and_cursor_without_breaking_legacy',"
        "'test_page_consistency_accepts_filtered_and_sparse_sequence_evidence',"
        "'test_page_consistency_accepts_empty_and_untruncated_pages',"
        "'test_deep_or_parser_limited_json_fails_with_fixed_private_error',"
        "'test_large_valid_integer_preserves_interpreter_compatibility',"
        "'test_huge_integer_verification_is_bounded_and_private',"
        "'test_large_integer_comparisons_match_native_integers',"
        "'test_huge_counts_and_sequences_preserve_numeric_comparisons']; "
        "cli_names=['test_deep_evidence_json_fails_without_traceback_or_source_disclosure',"
        "'test_cli_verifies_large_integer_without_echoing_it']; "
        "suite=unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromNames(names,AuditIntegrityTests),"
        "unittest.defaultTestLoader.loadTestsFromNames(evidence_names,AuditEvidenceExportTests),"
        "unittest.defaultTestLoader.loadTestsFromNames(cli_names,AuditEvidenceCliTests)]); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==len(names)+len(evidence_names)+len(cli_names) and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), "-I", "-c", source, str(repo_root)], cwd=isolated_dir)
    return True


def _sbom_wheel_sha256(sbom: Dict[str, object]) -> str:
    comment = str(sbom.get("documentComment", ""))
    prefix = "skill2workflow-release-sbom-0.1.0; wheel-sha256="
    if not comment.startswith(prefix):
        raise RuntimeError("release SBOM document comment is malformed")
    return comment[len(prefix) :]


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

    payload = {
        "schema_version": "skill2workflow-control-snapshot-0.1.0",
        "summary": {
            "workflow_count": 0,
            "run_count": 0,
            "audit_event_count": 0,
            "connector_count": 0,
            "status_counts": {},
            "run_status_counts": {},
        },
        "workflows": [],
        "runs": [],
        "audit_events": [],
        "connectors": [],
        "version_comparisons": [],
        "operator_insights": {},
        "window": {
            "max_items": 100,
            "workflows": {"total": 0, "returned": 0, "truncated": False},
            "runs": {"total": 0, "returned": 0, "truncated": False},
            "audit_events": {"total": 0, "returned": 0, "truncated": False},
            "connectors": {"total": 0, "returned": 0, "truncated": False},
            "version_comparisons": {
                "total": 0,
                "returned": 0,
                "truncated": False,
            },
        },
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

    class SnapshotServer(HTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = SnapshotServer(("127.0.0.1", 0), SnapshotHandler)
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


def _qualify_installed_preflight_inputs(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run([
        sys.executable, str(repo_root / 'scripts/preflight_input_boundary_smoke.py'),
        '--executable', str(console_script),
    ], cwd=isolated_dir))
    checks = ('exact_ascii', 'exact_unicode', 'oversize_ascii', 'oversize_unicode',
              'numeric_expansion', 'bundle_parity', 'refusal_no_effects', 'valid_trigger')
    if result != {'ok': True, 'installed': True, 'checks': {name: True for name in checks}}:
        raise RuntimeError('installed preflight input qualification failed')
    return True


def _qualify_installed_authoring_journeys(repo_root: Path, python_bin: Path, console_script: Path, isolated_dir: Path) -> bool:
    """Use one three-job pool; each drill owns its own inputs, outputs and listeners."""
    args = (repo_root, console_script, isolated_dir)
    jobs = (
        (_qualify_installed_skill_compile_recovery, args), (_qualify_installed_skill_versions, args),
        (_qualify_installed_draft_input_ui, args),
        (_qualify_installed_quickstart_inputs, (python_bin, console_script, isolated_dir)),
        (_qualify_installed_preflight_inputs, args), (_qualify_installed_skill_compiles, (console_script, isolated_dir)),
    )
    # The static exclusion check deliberately creates a file under the installed
    # asset root; keep it outside this batch.
    return _qualify_isolated_checks(jobs, "installed authoring journey qualification failed")


def _qualify_isolated_checks(jobs, failure: str) -> bool:
    """Only continue after every admitted job drains, including on failure."""
    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(check, *args) for check, args in jobs]
        for future in futures:
            if future.result() is not True:
                raise RuntimeError(failure)
    return True


def _qualify_installed_http_assertions(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run(
        [sys.executable, str(repo_root / "scripts" / "http_assertion_smoke.py"),
         "--executable", str(console_script)], cwd=isolated_dir,
    ))
    if result != {"ok": True, "installed": True, "cases_verified": 10, "precision_refusals_verified": 3}:
        raise RuntimeError("installed HTTP assertion qualification failed")
    return True


def _qualify_installed_trigger_http_journeys(repo_root: Path, python_bin: Path,
                                            console_script: Path, isolated_dir: Path) -> bool:
    """Overlap independent subprocess/state boundaries, not shared test instances."""
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(_qualify_installed_trigger_recovery_boundary, repo_root, python_bin, isolated_dir),
            workers.submit(_qualify_installed_http_journeys, repo_root, console_script, isolated_dir),
        ]
        for future in futures:
            if future.result() is not True:
                raise RuntimeError('installed trigger/HTTP journey qualification failed')
    return True


def _qualify_installed_http_journeys(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    """Overlap only the two independent, temporary-directory HTTP drills."""
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(check, repo_root, console_script, isolated_dir) for check in
                   (_qualify_installed_http_assertions, _qualify_installed_skill_http_actions)]
        for future in futures:
            if future.result() is not True:
                raise RuntimeError('installed HTTP journey qualification failed')
    return True


def _qualify_installed_skill_http_actions(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run(
        [sys.executable, str(repo_root / "scripts" / "skill_http_action_smoke.py"),
         "--executable", str(console_script)], cwd=isolated_dir,
    ))
    if result != {"ok": True, "installed": True, "cases_verified": 9}:
        raise RuntimeError("installed Skill HTTP action qualification failed")
    return True


def _qualify_installed_quickstart_inputs(python_bin: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run([
        sys.executable, str(Path(__file__).resolve().parent / "quickstart_input_smoke.py"),
        "--executable", str(console_script), "--work-dir", str(isolated_dir),
    ], cwd=isolated_dir))
    expected = {name: True for name in ('custom_input_waiting', 'invalid_input_no_workspace',
                'network_prefix_refused', 'custom_input_approved_http', 'custom_input_compact_result',
                'quickstart_preview_no_workspace', 'required_mapping_no_workspace',
                'custom_input_rejected_without_http', 'unconfigured_action_refused', 'reviewed_first_run')}
    if result != expected:
        raise RuntimeError('installed input-aware quickstart qualification failed')
    return True


def _qualify_installed_ui_cursor_boundary(repo_root: Path, python_bin: Path, isolated_dir: Path) -> bool:
    """Exercise UI proxy cursor boundaries against the isolated installed package."""
    source = (
        "import sys,unittest; sys.path.insert(0,sys.argv[1]); "
        "from pathlib import Path; import skill2workflow.ui as installed_ui; "
        "sys.exit('installed UI qualification imported the source package') "
        "if Path(installed_ui.__file__).resolve()==(Path(sys.argv[1])/'src'/'skill2workflow'/'ui.py').resolve() else None; "
        "from tests.test_ui import UiTests; "
        "names=['test_live_run_page_cursor_matches_service_length_without_relaxing_audit',"
        "'test_live_run_page_proxy_forwards_service_generated_long_cursor_unchanged',"
        "'test_live_run_page_cursor_parser_accepts_only_one_opaque_cursor',"
        "'test_live_audit_page_cursor_parser_accepts_only_one_opaque_cursor']; "
        "suite=unittest.defaultTestLoader.loadTestsFromNames(names,UiTests); "
        "result=unittest.TextTestRunner().run(suite); "
        "sys.exit(0 if result.testsRun==len(names) and not result.skipped and result.wasSuccessful() else 1)"
    )
    _run([str(python_bin), '-I', '-c', source, str(repo_root)], cwd=isolated_dir)
    return True


def _qualify_installed_ui_static(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run([
        sys.executable, str(repo_root / 'scripts/ui_static_smoke.py'),
        '--executable', str(console_script),
    ], cwd=isolated_dir))
    if result != {'ok': True, 'installed': True, 'cases_verified': 10, 'private_file_excluded': True}:
        raise RuntimeError('installed UI static boundary qualification failed')
    return True


def _qualify_installed_draft_input_ui(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run(
        [sys.executable, str(repo_root / 'scripts' / 'draft_input_ui_smoke.py'), '--executable', str(console_script)],
        cwd=isolated_dir,
    ))
    if result != {'ok': True, 'installed': True, 'cases_verified': 26, 'module_served': True,
                  'diagnostics_verified': 8, 'http_mapping_cases_verified': 7, 'http_request_cases_verified': 2}:
        raise RuntimeError('installed draft input UI qualification failed')
    return True


def _qualify_installed_skill_compile_recovery(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run(
        [sys.executable, str(repo_root / 'scripts' / 'skill_compile_recovery_smoke.py'), '--executable', str(console_script)],
        cwd=isolated_dir,
    ))
    if result != {'ok': True, 'installed': True, 'cases_verified': 30,
                  'diagnostic_cases_verified': 12, 'legacy_cases_verified': 2,
                  'cli_cases_verified': 11, 'module_served': True} or any(
                      result.get(key) is not True for key in ('ok', 'installed', 'module_served')):
        raise RuntimeError('installed Skill compile recovery qualification failed')
    return True


def _qualify_installed_skill_versions(repo_root: Path, console_script: Path, isolated_dir: Path) -> bool:
    result = json.loads(_run(
        [sys.executable, str(repo_root / 'scripts' / 'skill_version_smoke.py'), '--executable', str(console_script)],
        cwd=isolated_dir,
    ))
    names = {'compile', 'artifacts', 'repair', 'bundles', 'publication',
             'immutable_conflict', 'pinned_runs', 'quickstart', 'ui', 'invalid_source'}
    if (not isinstance(result, dict) or set(result) != {'ok', 'installed', 'checks'}
            or result.get('ok') is not True or result.get('installed') is not True
            or not isinstance(result.get('checks'), dict) or set(result['checks']) != names
            or any(value is not True for value in result['checks'].values())):
        raise RuntimeError('installed versioned Skill qualification failed')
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
    """Make one JSON request to a credential-free installed UI process."""

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["PYTHONNOUSERSITE"] = "1"
    process = subprocess.Popen(
        [str(console_script), "ui", "--port", str(port), "--once"],
        cwd=str(isolated_dir),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    result = None
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    response = urllib.request.urlopen(request, timeout=1)
                except urllib.error.HTTPError as error:
                    response = error
                with response:
                    if response.headers.get("Cache-Control") != "no-store":
                        raise RuntimeError("installed UI JSON response was cacheable")
                    result = response.status, json.loads(response.read().decode("utf-8"))
                break
            except (OSError, urllib.error.URLError):
                if process.poll() is not None:
                    break
                time.sleep(0.05)
        if result is None:
            raise RuntimeError("installed UI JSON request did not complete")
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    if process.returncode != 0:
        raise RuntimeError("installed UI JSON server did not exit cleanly")
    return result


def _qualify_installed_ui(console_script: Path, isolated_dir: Path) -> bool:
    """Prove an installed wheel serves and locally validates through its UI."""

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["PYTHONNOUSERSITE"] = "1"
    process = subprocess.Popen(
        [str(console_script), "ui", "--port", str(port), "--once"],
        cwd=str(isolated_dir),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    body = b""
    error = None
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/web/index.html", timeout=1
                ) as response:
                    body = response.read()
                break
            except (OSError, urllib.error.URLError) as caught:
                error = caught
                time.sleep(0.05)
        if not body:
            raise RuntimeError(f"installed UI did not serve index.html: {error}")
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    if process.returncode != 0:
        raise RuntimeError("installed UI server did not exit cleanly")
    if b"skill2workflow" not in body or b"Workflow DSL Visual Editor" not in body:
        raise RuntimeError("installed UI served an unexpected index document")
    if b"Validate DSL" not in body:
        raise RuntimeError("installed UI did not serve the Workflow DSL validation action")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        control_port = probe.getsockname()[1]
    process = subprocess.Popen(
        [str(console_script), "ui", "--port", str(control_port), "--once"],
        cwd=str(isolated_dir),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    control_script = b""
    error = None
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{control_port}/web/control.js", timeout=1
                ) as response:
                    control_script = response.read()
                break
            except (OSError, urllib.error.URLError) as caught:
                error = caught
                time.sleep(0.05)
        if not control_script:
            raise RuntimeError(f"installed UI did not serve control.js: {error}")
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    if process.returncode != 0:
        raise RuntimeError("installed UI control script server did not exit cleanly")
    if (
        b"LIVE_WORKFLOW_RELEASE_URL" not in control_script
        or b"LIVE_WORKFLOW_RELEASE_TARGET_REVIEW_URL" not in control_script
        or b"validateWorkflowReleaseTargetReview" not in control_script
        or b"response.status === 409" not in control_script
        or b"candidate.targetReview = null" not in control_script
        or b"changeLiveWorkflowVersion" not in control_script
        or b'"liveWorkflowPromotionConflict" : "liveWorkflowDeprecationConflict"' not in control_script
        or b"state[conflictKey] = conflict" not in control_script
        or b"state.liveWorkflowGovernanceNeedsReview = true" not in control_script
        or b"governanceRevision === state.liveWorkflowGovernanceRevision" not in control_script
        or b"state.liveScheduleDispatchReviewConflict = true" not in control_script
        or b"state.liveScheduleDispatchReviewAttempts" not in control_script
        or b"review.outcome === expectedOutcome" not in control_script
        or b"ownsScheduleDispatchReview" not in control_script
        or b"liveRunPageRequestId" not in control_script
        or b"liveAuditPageRequestId" not in control_script
        or b"liveSchedulesRequestId" not in control_script
        or b"liveReadinessRequestId" not in control_script
        or b"ownsSnapshotInventory" not in control_script
        or b"liveAuditPageLimitReached" not in control_script
        or b"isSafeRunPageCursor" not in control_script
        or b"state.liveRunActionConflict = true" not in control_script
    ):
        raise RuntimeError("installed UI did not serve the interactive control script")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        validation_port = probe.getsockname()[1]
    process = subprocess.Popen(
        [str(console_script), "ui", "--port", str(validation_port), "--once"],
        cwd=str(isolated_dir),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    validation = None
    error = None
    request_body = json.dumps(
        {
            "workflow": json.loads(
                (isolated_dir / "approval-flow.workflow.json").read_text(
                    encoding="utf-8"
                )
            )
        },
        separators=(",", ":"),
    ).encode("utf-8")
    deadline = time.monotonic() + 5
    try:
        while time.monotonic() < deadline:
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{validation_port}/api/v1/workflow-validations",
                    data=request_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=1) as response:
                    if response.headers.get("Cache-Control") != "no-store":
                        raise RuntimeError("installed UI validation response was cacheable")
                    validation = json.loads(response.read().decode("utf-8"))
                break
            except (OSError, urllib.error.URLError) as caught:
                error = caught
                time.sleep(0.05)
        if validation is None:
            raise RuntimeError(f"installed UI did not validate Workflow DSL: {error}")
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    if process.returncode != 0:
        raise RuntimeError("installed UI validation server did not exit cleanly")
    if validation != {
        "schema_version": "skill2workflow-local-workflow-validation-0.1.0",
        "valid": True,
        "error_count": 0,
        "errors": [],
        "truncated": False,
    }:
        raise RuntimeError("installed UI did not preserve the Workflow DSL validation contract")
    return True


def _venv_executable(venv_dir: Path, name: str) -> Path:
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    suffix = ".exe" if os.name == "nt" else ""
    return venv_dir / scripts_dir / f"{name}{suffix}"


def _verify_packaged_ui_assets(wheel: Path) -> None:
    """Require the installed artifact to carry the static UI and examples."""

    with zipfile.ZipFile(Path(wheel)) as archive:
        names = set(archive.namelist())
    dist_info = sorted({
        name.split("/", 1)[0]
        for name in names
        if name.split("/", 1)[0].endswith(".dist-info")
    })
    if len(dist_info) != 1:
        raise RuntimeError("wheel must contain exactly one dist-info directory")
    data_root = f"{dist_info[0][:-len('.dist-info')]}.data"
    required = {f"{data_root}/{relative}" for relative in PACKAGED_UI_DATA_FILES}
    if not required.issubset(names):
        raise RuntimeError("wheel is missing packaged UI or example assets")



def _inspect_wheel(wheel: Path) -> Dict[str, object]:
    try:
        with zipfile.ZipFile(wheel) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            paths = [PurePosixPath(name) for name in names]
            if any(
                path.is_absolute()
                or not path.parts
                or any(part in ("", ".", "..") for part in path.parts)
                for path in paths
            ):
                raise RuntimeError("wheel contains an unsafe member path")

            dist_info = sorted(
                {
                    path.parts[0]
                    for path in paths
                    if path.parts[0].endswith(".dist-info")
                }
            )
            if len(dist_info) != 1:
                raise RuntimeError("wheel must contain exactly one dist-info directory")
            data_root = f"{dist_info[0][:-len('.dist-info')]}.data"
            allowed_roots = {"skill2workflow", dist_info[0], data_root}
            unexpected_roots = sorted(
                {path.parts[0] for path in paths} - allowed_roots
            )
            if unexpected_roots:
                raise RuntimeError(
                    "wheel contains unexpected top-level content: "
                    + ", ".join(unexpected_roots)
                )

            if any(
                path.parts[0] == "skill2workflow" and path.suffix == ".py"
                and (path.stem == "demo" or any(part in path.stem for part in ("pilot", "smoke", "lark")))
                for path in paths
            ):
                raise RuntimeError("wheel contains checkout tooling")

            forbidden_parts = {"__pycache__", "pilot-evidence", "private", "secrets"}
            forbidden_suffixes = {
                ".db",
                ".env",
                ".jsonl",
                ".key",
                ".pem",
                ".pyc",
                ".sqlite",
                ".sqlite3",
                ".token",
            }
            forbidden = sorted(
                path.as_posix()
                for path in paths
                if forbidden_parts.intersection(path.parts)
                or path.suffix.lower() in forbidden_suffixes
            )
            if forbidden:
                raise RuntimeError("wheel contains private or state artifacts")

            license_name = f"{dist_info[0]}/licenses/LICENSE"
            if license_name not in names:
                raise RuntimeError("wheel license file is missing")
            license_bytes = archive.read(license_name)
            license_text = license_bytes.decode("utf-8")
            if (
                hashlib.sha256(license_bytes).hexdigest()
                != APACHE_2_0_LICENSE_SHA256
                or "Apache License" not in license_text
                or "Version 2.0" not in license_text
            ):
                raise RuntimeError("wheel license file is invalid")

            metadata_name = f"{dist_info[0]}/METADATA"
            if metadata_name not in names:
                raise RuntimeError("wheel metadata is missing")
            metadata = Parser().parsestr(
                archive.read(metadata_name).decode("utf-8")
            )
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile) as error:
        raise RuntimeError("wheel contents could not be inspected") from error

    version = metadata.get("Version", "")
    expected_dist_info = f"skill2workflow-{version}.dist-info"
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
        for python_version in ("3.9", "3.10", "3.11", "3.12", "3.13", "3.14")
    }
    project_urls = set(metadata.get_all("Project-URL") or [])
    classifiers = set(metadata.get_all("Classifier") or [])
    if (
        metadata.get("Name") != "skill2workflow"
        or not version
        or dist_info[0] != expected_dist_info
        or metadata.get("License-Expression") != "Apache-2.0"
        or metadata.get_all("License-File") != ["LICENSE"]
        or metadata.get("Requires-Python") != ">=3.9"
        or project_urls != expected_project_urls
        or not expected_python_classifiers.issubset(classifiers)
    ):
        raise RuntimeError("wheel metadata does not match the package contract")
    return {
        "wheel_file_count": len(names),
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
