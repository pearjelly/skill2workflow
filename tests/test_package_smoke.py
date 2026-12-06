import hashlib
import json
import http.client
import os
import unittest
import zipfile
from contextlib import ExitStack, closing, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import package_smoke
from tests.wheel_source_fixtures import seed_wheel_sources
from scripts.package_smoke import (
    REQUIRED_CONSOLE_COMMANDS,
    _inspect_wheel,
    _run,
    run_package_smoke,
)


class PackageSmokeTests(TestCase):
    def test_installed_contract_partitions_cover_each_selected_case_once(self):
        from tests.compat.installed import cases
        complete = [t.id() for t in cases("runtime")]
        self.assertGreater(len(complete), 700)
        parts = [[t.id() for t in cases("runtime", index)] for index in (0, 1)]
        self.assertEqual(parts, [complete[::2], complete[1::2]])
        self.assertEqual(len(complete), len(set(complete)))
        for group in ("triggers", "audit", "comments", "release", "ui"):
            self.assertTrue(cases(group), group)

    def test_installed_runner_rejects_incomplete_and_skipped_results(self):
        from tests.compat.installed import qualify
        for missing, skipped in ((1, []), (0, ["skipped"])):
            with self.subTest(missing=missing, skipped=skipped), patch.object(unittest, "TextTestRunner") as runner:
                runner.return_value.run.side_effect = lambda suite, m=missing, s=skipped: SimpleNamespace(
                    testsRun=suite.countTestCases() - m, skipped=s, wasSuccessful=lambda: True)
                self.assertFalse(qualify("audit"))

    def test_installed_runner_uses_only_isolated_interpreter_and_named_suite(self):
        root = Path(__file__).resolve().parents[1]
        python, isolated = Path("installed-python"), Path("/isolated")
        with patch.object(package_smoke, "_run") as run:
            package_smoke._qualify_installed_http_execution_boundary(root, python, isolated, 1)
            run.assert_called_once_with([str(python), "-I", str(root / "tests/compat/installed.py"),
                                         "runtime", "1"], cwd=isolated)

    def test_standalone_package_stages_are_silent_by_default(self):
        with TemporaryDirectory() as tmp, redirect_stderr(StringIO()) as log, \
                patch.object(package_smoke, '_create_package_venvs', side_effect=RuntimeError('synthetic stop')):
            with self.assertRaisesRegex(RuntimeError, '^synthetic stop$'):
                run_package_smoke(Path(__file__).resolve().parents[1], Path(tmp) / 'work')
            self.assertEqual(log.getvalue(), '')

    def test_installed_http_assertions_require_all_numeric_journey_cases(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        executable = Path('/synthetic/installed/skill2workflow')
        with patch('scripts.package_smoke._run', return_value=json.dumps(
                {'ok': True, 'installed': True, 'cases_verified': 10, 'precision_refusals_verified': 3})) as run:
            self.assertTrue(package_smoke._qualify_installed_http_assertions(root, executable, isolated))
        self.assertEqual(run.call_args.args[0][1:],
                         [str(root / 'scripts/http_assertion_smoke.py'), '--executable', str(executable)])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)
        with patch('scripts.package_smoke._run', return_value=json.dumps(
                {'ok': 1, 'installed': True, 'cases_verified': 10, 'precision_refusals_verified': 3})):
            with self.assertRaisesRegex(RuntimeError, '^installed HTTP assertion qualification failed$'):
                package_smoke._qualify_installed_http_assertions(root, executable, isolated)
        for count in (2, 8, 10):
            with patch('scripts.package_smoke._run', return_value=json.dumps(
                    {'ok': True, 'installed': True, 'cases_verified': count})):
                with self.assertRaisesRegex(RuntimeError, '^installed HTTP assertion qualification failed$'):
                    package_smoke._qualify_installed_http_assertions(root, executable, isolated)

    def test_installed_backup_path_qualification_runs_all_checks_without_source_import(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            commands = []
            def run(command, cwd):
                commands.append(command)
                self.assertEqual(cwd, root)
                if "publish" in command:
                    Path(command[command.index("--state-dir") + 1]).mkdir()
                    return json.dumps({"status":"published"})
                if "backup" in command:
                    Path(command[command.index("--output-dir") + 1]).mkdir()
                    return json.dumps({"status":"created"})
                if "backup-verify" in command:
                    return json.dumps({"status":"valid"})
                if "restore" in command:
                    Path(command[command.index("--state-dir") + 1]).mkdir()
                    return json.dumps({"status":"restored"})
                if "workflows" in command:
                    return json.dumps([{"workflow_id":"workflow_approval_flow"}])
                return ""
            with patch("scripts.package_smoke._run", side_effect=run):
                self.assertTrue(package_smoke._qualify_installed_backup_uri_paths(
                    Path("installed-python"), Path("installed-cli"), Path("fixture"), root))
            self.assertEqual([next((arg for arg in command if arg in {"publish", "backup", "backup-verify", "restore", "workflows"}), "initialize")
                              for command in commands], ["publish", "initialize", "backup", "backup-verify", "restore", "workflows"])
            self.assertEqual(list(root.iterdir()), [])

    def test_installed_sqlite_probe_qualification_accepts_both_reported_outcomes(self):
        with TemporaryDirectory() as temporary:
            for outcome, code in (("no_failure_observed", 0), ("error_observed", 1)):
                def run(command, *, code=code, outcome=outcome, **kwargs):
                    parent = Path(command[command.index("--temp-dir") + 1])
                    self.assertEqual(parent.parent, Path(temporary))
                    self.assertNotIn("PYTHONPATH", kwargs["env"])
                    if "--wal-read" in command:
                        report = {"schema_version": "skill2workflow-sqlite-wal-read-probe-0.1.0", "outcome": outcome,
                                  "python_version": "3.9.6", "sqlite_version": "3.54.0", "sqlite_source_id": None,
                                  "cold_read": {"status": "passed" if code == 0 else "failed",
                                                "wal_present_before": False, "shm_present_before": False,
                                                "failure": None if code == 0 else {"operation": "cold_read",
                                                    "category": "sqlite_operational_error", "sqlite_errorcode": None,
                                                    "indicator": "other_or_unknown", "indicator_source": "unavailable"}},
                                  "live_snapshot": {"status": "passed", "snapshot_stable": True,
                                                    "fresh_read_sees_commit": True, "integrity": "ok", "failure": None},
                                  "failure": None}
                        return SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")
                    report = {"schema_version":"skill2workflow-sqlite-lock-probe-0.1.0", "outcome":outcome,
                              "python_version":"3.9.6", "sqlite_version":"3.0", "sqlite_source_id":None,
                              "iterations_per_worker":3, "readers":2, "writers":2,
                              "reads_completed":6 if code == 0 else 1, "writes_completed":6 if code == 0 else 1,
                              "integrity":"ok", "committed_writes_match":True,
                              "failure":None if code == 0 else {"operation":"write", "category":"sqlite_operational_error",
                                    "sqlite_errorcode":None, "indicator":"sqlite_io_error", "indicator_source":"standard_message"}}
                    return SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")
                with self.subTest(outcome=outcome), patch("scripts.package_smoke.subprocess.run", side_effect=run):
                    self.assertTrue(package_smoke._qualify_installed_sqlite_probe(Path("installed-cli"), Path(temporary)))
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_installed_sqlite_probe_qualification_rejects_false_or_private_reports(self):
        with TemporaryDirectory() as temporary:
            for outcome, code, extra in (("no_failure_observed", 1, ""), ("probe_unavailable", 1, ""),
                                         ("no_failure_observed", 0, "private-parent")):
                report = {"schema_version":"skill2workflow-sqlite-lock-probe-0.1.0", "outcome":outcome,
                          "python_version":"3.9.6", "sqlite_version":"3.0", "sqlite_source_id":None,
                          "iterations_per_worker":3, "readers":2, "writers":2,
                          "reads_completed":6, "writes_completed":6, "integrity":"ok", "committed_writes_match":True,
                          "failure":None, "unexpected":extra}
                with self.subTest(outcome=outcome, code=code, extra=extra), patch("scripts.package_smoke.subprocess.run",
                        return_value=SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")):
                    with self.assertRaises(RuntimeError):
                        package_smoke._qualify_installed_sqlite_probe(Path("installed-cli"), Path(temporary))

    def test_live_snapshot_fixture_does_not_require_reverse_dns(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            token = root / 'token'
            token.write_text('test-token', encoding='utf-8')

            def fake_run(command, cwd):
                url = command[command.index('--service-url') + 1]
                port = int(url.rsplit(':', 1)[1])
                with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=2)) as connection:
                    connection.request('GET', '/api/v1/control-snapshot', headers={'Authorization': 'Bearer test-token'})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    content = response.read()
                output = Path(command[command.index('--output') + 1])
                output.write_bytes(content)
                output.chmod(0o600)
                return ''

            with patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')), patch(
                'scripts.package_smoke._run', side_effect=fake_run
            ):
                self.assertTrue(package_smoke._qualify_live_snapshot(Path('installed-cli'), root, token))

    def test_wheel_rejects_checkout_tool_modules(self):
        for name in ("demo", "pilot", "quickstart_smoke", "controlled_lark_pilot",
                     "_controlled_lark_pilot_evidence_writer", "lark_task_live_validation"):
            with self.subTest(module=name), TemporaryDirectory() as temporary:
                wheel = Path(temporary) / "skill2workflow-0.1.0-py3-none-any.whl"
                _write_test_wheel(wheel, extra={"skill2workflow/" + name + ".py": ""})
                with self.assertRaisesRegex(RuntimeError, "checkout tooling"):
                    _inspect_wheel(wheel)

    def test_shared_release_is_checked_against_checkout_and_receipts_before_installing(self):
        from scripts.release_manifest import build_release_manifest
        from scripts.release_sbom import build_release_sbom

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, release = root / "checkout", root / "release"
            payload = seed_wheel_sources(repo)
            (repo / "src/skill2workflow/__init__.py").write_bytes(b"")
            payload.pop("skill2workflow/__init__.py")
            (repo / "requirements-runtime.txt").write_text("# locked dependencies\n")
            folder = release / "wheelhouse"
            folder.mkdir(parents=True)
            wheel = folder / "skill2workflow-0.1.0-py3-none-any.whl"
            _write_test_wheel(wheel, extra=payload)
            manifest = build_release_manifest(wheel)
            spdx = build_release_sbom(wheel)
            receipts = {release / "release-artifact-manifest.json": json.dumps(manifest),
                        release / "release-artifact-sbom.json": json.dumps(spdx),
                        folder / "requirements.txt": "# locked dependencies\n\nskill2workflow==0.1.0 --hash=sha256:" +
                        manifest["artifact"]["sha256"] + "\n"}
            for path, value in receipts.items():
                path.write_text(value)
            with patch("venv.EnvBuilder.create"), patch.object(package_smoke, "_run_offline_pip") as install:
                for path, bad, error in ((release / "release-artifact-manifest.json", "{}", "manifest differs"),
                                         (release / "release-artifact-sbom.json", json.dumps({**spdx, "files": []}), "SPDX"),
                                         (folder / "requirements.txt", "--index-url https://example.invalid", "requirements")):
                    with self.subTest(path=path.name):
                        path.write_text(bad)
                        with self.assertRaisesRegex(ValueError, error):
                            run_package_smoke(repo, root / "consumer", from_release=release, install_only=True)
                        path.write_text(receipts[path])
                install.assert_not_called()
            with self.assertRaisesRegex(ValueError, "must be separate"):
                run_package_smoke(repo, release, from_release=release, install_only=True)
            self.assertEqual((folder / "requirements.txt").read_text(), receipts[folder / "requirements.txt"])

    def test_smoke_builds_and_installs_a_wheel_without_editable_source(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            work = root / "work"
            schema = repo / "schemas/service-config-0.2.0.schema.json"
            schema.parent.mkdir(parents=True)
            schema.write_text("{}", encoding="utf-8")
            fixture = repo / "examples" / "workflows" / "approval-flow.workflow.json"
            fixture.parent.mkdir(parents=True)
            fixture.write_text("{}", encoding="utf-8")
            skill_fixture = repo / "examples" / "skills" / "approval-flow" / "SKILL.md"
            skill_fixture.parent.mkdir(parents=True)
            skill_fixture.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            payload = seed_wheel_sources(repo)
            (repo / "requirements-runtime.txt").write_text("# fixture lock\n")
            commands = []
            builders = []

            class FakeEnvBuilder:
                def __init__(self, **kwargs):
                    builders.append(kwargs)

                def create(self, target):
                    binary_dir = Path(target) / ("Scripts" if os.name == "nt" else "bin")
                    binary_dir.mkdir(parents=True)
                    (binary_dir / ("python.exe" if os.name == "nt" else "python")).touch()
                    (binary_dir / ("skill2workflow.exe" if os.name == "nt" else "skill2workflow")).touch()

            def fake_run(command, cwd):
                command = [str(value) for value in command]
                commands.append((command, Path(cwd)))
                if "wheel" in command:
                    wheel_dir = Path(command[command.index("--wheel-dir") + 1])
                    wheel_dir.mkdir(parents=True, exist_ok=True)
                    wheel = wheel_dir / "skill2workflow-0.1.0-py3-none-any.whl"
                    with zipfile.ZipFile(wheel, "w") as archive:
                        for name, data in payload.items():
                            archive.writestr(name, data)
                        archive.writestr(
                            "skill2workflow-0.1.0.dist-info/licenses/LICENSE",
                            (
                                Path(__file__).resolve().parents[1] / "LICENSE"
                            ).read_text(encoding="utf-8"),
                        )
                        archive.writestr(
                            "skill2workflow-0.1.0.dist-info/METADATA",
                            _valid_metadata(),
                        )
                if "--report" in command:
                    wheel, = (work / "wheelhouse").glob("*.whl")
                    Path(command[command.index("--report") + 1]).write_text(json.dumps({"install": [{
                        "metadata": {"name": "skill2workflow", "version": "0.1.0"},
                        "download_info": {"archive_info": {"hashes": {
                            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()
                        }}}
                    }]}))
                if "importlib.metadata" in " ".join(command):
                    return (
                        '{"version": "0.1.0", "classifiers": '
                        '["Development Status :: 4 - Beta"]}\n'
                    )
                if command[-1:] == ["--help"]:
                    if "service-go-live-check" in command:
                        return "usage: skill2workflow service-go-live-check --verify-lark-tenant-credential\n"
                    return "usage: skill2workflow\n" + "\n".join(
                        REQUIRED_CONSOLE_COMMANDS
                    )
                if command[-1:] == ["--version"]:
                    return "skill2workflow 0.1.0\n"
                if "service-init" in command:
                    bootstrap_root = Path(command[command.index("--root") + 1])
                    secret_path = bootstrap_root / "secrets" / "ingress-token"
                    config_path = bootstrap_root / "config" / "service.json"
                    state_path = bootstrap_root / "state"
                    credential_path = bootstrap_root / "secrets" / "connectors"
                    secret_path.parent.mkdir(parents=True)
                    config_path.parent.mkdir(parents=True)
                    state_path.mkdir(parents=True)
                    credential_path.mkdir(parents=True)
                    secret_path.write_text("s" * 48 + "\n", encoding="utf-8")
                    config_path.write_text(
                        json.dumps(
                            {
                                "schema_version": "skill2workflow-service-0.2.0",
                                "service": {"host": "127.0.0.1", "port": 0},
                                "runtime": {
                                    "state_dir": str(state_path),
                                    "storage": "sqlite",
                                },
                                "auth": {
                                    "provider": "bearer_token_file",
                                    "token_file": str(secret_path),
                                },
                                "credentials": {
                                    "provider": "directory",
                                    "directory": str(credential_path),
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    return json.dumps(
                        {
                            "status": "initialized",
                            "config_file": str(config_path),
                            "token_file": str(secret_path),
                            "state_dir": str(state_path),
                            "credential_directory": str(credential_path),
                        }
                    )
                if "service-doctor" in command:
                    if "--format" in command and command[command.index("--format") + 1] == "text":
                        return "Service pre-start checks: READY\nThe listener check does not reserve the port.\n"
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-service-doctor-result-0.1.0",
                            "status": "ready",
                            "checks": [
                                {"id": check_id, "status": "passed", "code": "ready"}
                                for check_id in (
                                    "config",
                                    "auth",
                                    "credentials",
                                    "state",
                                    "bind",
                                )
                            ],
                        }
                    )
                if "service-token-rotate" in command and "--help" not in command:
                    config_path = Path(command[command.index("--config") + 1])
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    secret_path = Path(config["auth"]["token_file"])
                    secret_path.write_text("r" * 48 + "\n", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-service-token-rotation-result-0.1.0",
                            "status": "rotated",
                            "token_file": str(secret_path),
                        }
                    )
                if "systemd-unit" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    config_path = Path(command[command.index("--config") + 1])
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    output_path.write_text(
                        "StandardOutput=journal\nProtectSystem=strict\n"
                        f"ReadWritePaths={config['runtime']['state_dir']}\n",
                        encoding="utf-8",
                    )
                    output_path.chmod(0o644)
                    return json.dumps(
                        {"status": "written", "unit_name": output_path.name}
                    )
                if "authoring-export" in command:
                    output_dir = Path(command[command.index("--output-dir") + 1])
                    output_dir.mkdir()
                    for filename in (
                        "workflow.json",
                        "workflow.litegraph.json",
                        "compile-review.json",
                        "manifest.json",
                    ):
                        (output_dir / filename).write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-authoring-artifacts-result-0.1.0",
                            "status": "created",
                            "valid": True,
                            "files": [
                                "workflow.json",
                                "workflow.litegraph.json",
                                "compile-review.json",
                                "manifest.json",
                            ],
                        }
                    )
                if "authoring-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-authoring-artifacts-verification-0.1.0"
                            ),
                            "valid": True,
                            "files": 4,
                            "errors": [],
                        }
                    )
                if "authoring-repair" in command:
                    output_dir = Path(command[3])
                    backup_dir = Path(command[command.index("--backup-dir") + 1])
                    if "--dry-run" in command:
                        return json.dumps(
                            {
                                "schema_version": (
                                    "skill2workflow-authoring-artifacts-repair-preflight-0.1.0"
                                ),
                                "status": "ready",
                                "valid": True,
                                "previous_valid": True,
                            }
                        )
                    output_dir.rename(backup_dir)
                    output_dir.mkdir()
                    for filename in (
                        "workflow.json",
                        "workflow.litegraph.json",
                        "compile-review.json",
                        "manifest.json",
                    ):
                        (output_dir / filename).write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-authoring-artifacts-repair-result-0.1.0"
                            ),
                            "status": "repaired",
                            "valid": True,
                            "previous_valid": False,
                        }
                    )
                if "authoring-bundle" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_bytes(b"bundle")
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-workflow-bundle-verification-0.1.0"
                            ),
                            "status": "created",
                            "valid": True,
                        }
                    )
                if "authoring-publish" in command:
                    state_dir = Path(command[command.index("--state-dir") + 1])
                    state_dir.mkdir(parents=True, exist_ok=True)
                    return json.dumps(
                        {
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "status": "published",
                        }
                    )
                if "compile" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-skill-compile-review-0.1.0",
                            "ordered_step_count": 1,
                            "executable_node_count": 1,
                            "human_gate_count": 0,
                            "verification_node_count": 0,
                            "hard_gate_count": 0,
                            "notices": [
                                "human_gate_not_inferred",
                                "verification_not_inferred",
                            ],
                        }
                    )
                if "validate" in command:
                    return '{"valid": true}\n'
                if "bundle-create" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_bytes(b"bundle")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-verification-0.1.0",
                            "status": "created",
                            "valid": True,
                        }
                    )
                if "bundle-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-verification-0.1.0",
                            "valid": True,
                            "errors": [],
                        }
                    )
                if "bundle-publish" in command:
                    return json.dumps(
                        {
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "status": "published",
                        }
                    )
                if "bundle-diff" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-diff-0.1.0",
                            "workflow_id": "workflow_demo",
                            "changed": False,
                            "changes": {"sections": []},
                        }
                    )
                if "bundle-preflight" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-preflight-0.1.0",
                            "ready": True,
                            "safety": {"side_effect_free": True},
                        }
                    )
                if "audit-evidence-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-audit-evidence-verification-0.1.0",
                            "valid": True,
                            "event_count": 3,
                            "truncated": False,
                            "head_digest": "a" * 64,
                        }
                    )
                if "audit-evidence" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "output": str(output_path),
                            "event_count": 3,
                            "truncated": False,
                            "head_digest": "a" * 64,
                        }
                    )
                if "bundle-run" in command:
                    if "--summary" in command:
                        return json.dumps(
                            {
                                "schema_version": "skill2workflow-workflow-bundle-summary-0.1.0",
                                "run_id": "run_bundle_summary",
                                "workflow_id": "workflow_demo",
                                "workflow_version": "0.1.0",
                                "status": "waiting",
                                "current_node": "approval",
                                "event_count": 3,
                                "node_result_count": 1,
                                "bundle_run": {
                                    "bundle_verified": True,
                                    "side_effects_authorized": False,
                                    "bundle_sha256": "a" * 64,
                                },
                            }
                        )
                    return json.dumps(
                        {
                            "run_id": "run_bundle",
                            "workflow_id": "workflow_demo",
                            "status": "waiting",
                        }
                    )
                return "ok\n"

            with patch("scripts.package_smoke.venv.EnvBuilder", FakeEnvBuilder), patch(
                "scripts.package_smoke._run", side_effect=fake_run
            ), patch(
                "scripts.package_smoke._qualify_installed_sqlite_probe", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_backup_uri_paths", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_audit_snapshot", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_live_snapshot",
                return_value=True,
            ) as qualify_live_snapshot, patch(
                "scripts.package_smoke._qualify_installed_ui",
                return_value=True,
            ) as qualify_installed_ui, patch(
                "scripts.package_smoke._qualify_installed_skill_compiles",
                return_value=True,
            ) as qualify_installed_skill_compiles, patch(
                "scripts.package_smoke._qualify_installed_skill_read_boundary", return_value=True,
            ), patch("scripts.package_smoke._run_offline_pip", side_effect=fake_run), patch.multiple(
                "scripts.package_smoke",
                _qualify_installed_ui_cursor_boundary=lambda *args: True,
                _qualify_installed_http_execution_boundary=lambda *args: True,
                _qualify_installed_release_preflight=lambda *args: True,
                _qualify_installed_skill_comment_boundary=lambda *args: True,
            ), patch(
                "scripts.package_smoke._qualify_installed_trigger_recovery_boundary", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_http_assertions", return_value=True,
            ) as qualify_installed_http_assertions, patch(
                "scripts.package_smoke._qualify_installed_skill_http_actions", return_value=True,
            ) as qualify_installed_skill_http_actions:
                with patch.dict(payload, {"skill2workflow/removed.py": b"# previous build"}):
                    with self.assertRaisesRegex(RuntimeError, "inventory differs from checkout"):
                        run_package_smoke(repo, work)
                self.assertFalse((work / "release-artifact-manifest.json").exists())
                self.assertFalse(any("install" in cmd and "--no-index" in cmd for cmd, _ in commands))
                commands.clear()
                builders.clear()
                with ExitStack() as stack:
                    def mock_check(name):
                        return stack.enter_context(patch.object(package_smoke, name, return_value=True))

                    qualify_quickstart_inputs = mock_check('_qualify_installed_quickstart_inputs')
                    qualify_draft_input = mock_check('_qualify_installed_draft_input_ui')
                    qualify_ui_static = mock_check('_qualify_installed_ui_static')
                    qualify_compile_recovery = mock_check('_qualify_installed_skill_compile_recovery')
                    qualify_skill_versions = mock_check('_qualify_installed_skill_versions')
                    qualify_preflight_inputs = mock_check('_qualify_installed_preflight_inputs')
                    progress = stack.enter_context(redirect_stderr(StringIO()))
                    result = run_package_smoke(repo, work, stage_progress=True)

        lines = progress.getvalue().splitlines()
        self.assertEqual([line.rsplit(' ', 1)[-1] for line in lines], [
            'workspace', 'environments', 'build-tools', 'wheel-build', 'wheel-inspection', 'wheel-install',
            'cli-help', 'sqlite-and-readers', 'service-bootstrap', 'live-ui', 'runtime-and-recovery',
            'authoring-and-input', 'static-ui', 'artifact-round-trip', 'report-ready',
        ])
        for line in lines:
            self.assertRegex(line, r'^package-stage [0-9]+ms [a-z-]+$')
        times = [int(line.split()[1][:-2]) for line in lines]
        self.assertEqual(times, sorted(times))

        self.assertEqual(builders, [dict(with_pip=True, clear=True, symlinks=os.name != 'nt')] * 2)
        flattened = [part for command, _cwd in commands for part in command]
        self.assertNotIn("-e", flattened)
        self.assertIn("wheel", flattened)
        self.assertEqual(result["install_mode"], "wheel")
        self.assertTrue(result["isolated_from_source"])
        self.assertTrue(result["version_matches_metadata"])
        self.assertTrue(result["service_bootstrap_status"])
        self.assertTrue(result["service_token_rotation_status"])
        self.assertTrue(result["service_doctor_status"])
        self.assertTrue(result["sqlite_lock_probe_status"])
        self.assertTrue(result["sqlite_literal_path_status"])
        self.assertTrue(result["audit_snapshot_status"])
        self.assertTrue(result["systemd_unit_status"])
        self.assertTrue(result["live_snapshot_status"])
        self.assertTrue(result["release_manifest_status"])
        self.assertTrue(result["release_sbom_status"])
        self.assertEqual(
            result["release_sbom_file_count"], result["release_manifest_file_count"]
        )
        self.assertEqual(
            result["release_sbom_wheel_sha256"], result["release_artifact_sha256"]
        )
        systemd_commands = [
            command
            for command, _cwd in commands
            if "systemd-unit" in command and "--output" in command
        ]
        self.assertEqual(len(systemd_commands), 1)
        executable_index = systemd_commands[0].index("--executable") + 1
        self.assertTrue(systemd_commands[0][executable_index].endswith("skill2workflow"))
        qualify_live_snapshot.assert_called_once()
        qualify_installed_ui.assert_called_once()
        qualify_installed_http_assertions.assert_called_once()
        qualify_installed_skill_http_actions.assert_called_once()
        qualify_quickstart_inputs.assert_called_once()
        qualify_draft_input.assert_called_once()
        qualify_ui_static.assert_called_once()
        qualify_compile_recovery.assert_called_once()
        qualify_skill_versions.assert_called_once()
        qualify_preflight_inputs.assert_called_once()
        qualify_installed_skill_compiles.assert_called_once_with(
            Path(result["console_script"]), (work / "isolated").resolve()
        )
        self.assertTrue(result["ui_status"])
        self.assertTrue(result["ui_cursor_boundary_status"])
        self.assertTrue(result["license_included"])
        self.assertTrue(result["private_artifacts_excluded"])
        self.assertTrue(result["bundle_status"])
        self.assertTrue(result["bundle_publish_status"])
        self.assertTrue(result["bundle_diff_status"])
        self.assertTrue(result["bundle_preflight_status"])
        self.assertTrue(result["bundle_run_status"])
        self.assertTrue(result["bundle_summary_status"])
        self.assertTrue(result["audit_evidence_status"])
        self.assertTrue(result["audit_evidence_verification_status"])
        self.assertTrue(any("audit-evidence-verify" in command and "--check-page-consistency" in command
                            for command, _cwd in commands))
        self.assertTrue(result["compile_review_status"])
        self.assertTrue(result["authoring_artifact_status"])
        self.assertTrue(result["authoring_repair_preflight_status"])
        self.assertTrue(result["authoring_repair_status"])
        self.assertTrue(result["authoring_bundle_status"])
        self.assertTrue(result["authoring_publish_status"])
        self.assertTrue(result["wheel_metadata_valid"])
        self.assertTrue(result["project_urls_valid"])
        self.assertTrue(result["python_classifiers_valid"])
        self.assertEqual(
            result["maturity_classifier"], "Development Status :: 4 - Beta"
        )
        self.assertEqual(
            result["required_console_commands"], list(REQUIRED_CONSOLE_COMMANDS)
        )
        runtime_cwds = [cwd for command, cwd in commands if "skill2workflow" in Path(command[0]).name]
        self.assertTrue(runtime_cwds)
        self.assertTrue(
            all(cwd == (work / "isolated").resolve() for cwd in runtime_cwds)
        )

    def test_installed_skill_compiles_cover_cli_ui_and_ambiguity(self):
        commands = []
        requests = []
        with TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            console = isolated / "bin" / "skill2workflow"

            def fake_run(command, cwd):
                self.assertEqual(command[0], str(console))
                self.assertEqual(cwd, isolated)
                commands.append(command)
                if command[1] == "compile":
                    source = Path(command[2])
                    markdown = source.read_text(encoding="utf-8")
                    self.assertIn('等待负责人审核 <!-- skill2workflow: human_gate -->', markdown)
                    self.assertIn('~~~~markdown', markdown)
                    self.assertIn('private fenced example', markdown)
                    self.assertIn('private nested example', markdown)
                    section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                    return json.dumps(_process_compile_result(section, str(source)))
                self.assertEqual(command[1], "validate")
                self.assertTrue(Path(command[2]).is_file())
                return json.dumps({"valid": True})

            def fake_request(_console, _isolated, path, payload):
                self.assertEqual((_console, _isolated), (console, isolated))
                self.assertEqual(path, "/api/v1/skill-compiles")
                markdown = payload["skill_markdown"]
                requests.append(markdown)
                if "## Workflow" in markdown and "## Steps" in markdown:
                    return 400, {"error": "skill compile rejected"}
                section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                return 200, _process_compile_result(section, "SKILL.md")

            with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                "scripts.package_smoke._installed_ui_json_request",
                side_effect=fake_request,
            ):
                self.assertTrue(package_smoke._qualify_installed_skill_compiles(console, isolated))

        self.assertEqual([command[1] for command in commands].count("compile"), 3)
        self.assertEqual([command[1] for command in commands].count("validate"), 6)
        self.assertEqual(len(requests), 4)

    def test_installed_skill_compiles_reject_fallback_missing_gates_and_bad_sources(self):
        for defect in ("fallback", "human_gate", "verification", "section", "line", "identity", "description", "fenced_guard", "nested_example"):
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                isolated = Path(temporary)

                def fake_run(command, cwd, defect=defect):
                    result = _process_compile_result("Workflow", str(command[2]))
                    if defect == "fallback":
                        result["review"]["ordered_step_count"] = 0
                        result["workflow"]["nodes"] = [
                            {"type": "step", "title": "Review skill guidance"}
                        ]
                    elif defect in ("human_gate", "verification"):
                        index = 2 if defect == "human_gate" else 3
                        result["workflow"]["nodes"][index]["type"] = "step"
                    elif defect == "section":
                        result["workflow"]["nodes"][1]["metadata"]["source"]["section"] = "Checklist"
                    elif defect in ("identity", "description"):
                        result['workflow']['workflow']['id' if defect == 'identity' else 'description'] = 'private-metadata-canary'
                    elif defect == 'fenced_guard':
                        result['workflow']['guards'] = [{'description': 'private fenced example'}]
                    elif defect == 'nested_example':
                        result['workflow']['guards'] = [{'description': 'private nested example'}]
                    else:
                        result["workflow"]["nodes"][1]["metadata"]["source"]["line"] = 99
                    return json.dumps(result)

                with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                    "scripts.package_smoke._installed_ui_json_request"
                ) as ui_request, self.assertRaisesRegex(RuntimeError, "Skill compile"):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), isolated)
                ui_request.assert_not_called()

    def test_installed_skill_compiles_reject_invalid_dsl_and_unsafe_ambiguity_results(self):
        for defect in ("invalid_dsl", "accepted_ambiguity", "echoed_source"):
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                isolated = Path(temporary)

                def fake_run(command, cwd, defect=defect):
                    if command[1] == "compile":
                        source = Path(command[2])
                        markdown = source.read_text()
                        section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                        return json.dumps(_process_compile_result(section, str(source)))
                    return json.dumps({"valid": defect != "invalid_dsl"})

                def fake_request(_console, _isolated, _path, payload, defect=defect):
                    markdown = payload["skill_markdown"]
                    if "## Workflow" in markdown and "## Steps" in markdown:
                        if defect == "accepted_ambiguity":
                            return 200, _process_compile_result("Workflow", "SKILL.md")
                        return 400, {"error": markdown}
                    section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                    return 200, _process_compile_result(section, "SKILL.md")

                with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                    "scripts.package_smoke._installed_ui_json_request",
                    side_effect=fake_request,
                ), self.assertRaisesRegex(RuntimeError, "Skill compile"):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), isolated)

    def test_installed_ui_json_request_handles_rejection_once_and_isolates_python(self):
        from contextlib import contextmanager

        captured = {}
        @contextmanager
        def workspace(cmd, env, cwd, *, once):
            captured.update(cmd=cmd, env=env, cwd=cwd, once=once)
            yield 1234

        with patch.dict(os.environ, {"PYTHONPATH": "/source/leak"}), patch(
            "scripts.package_smoke.running_workspace", side_effect=workspace
        ), patch("scripts.package_smoke.workspace_response", return_value=(
            400, {"Cache-Control": "no-store"}, b'{"error":"skill compile rejected"}'
        )) as response:
            status, payload = package_smoke._installed_ui_json_request(
                Path("installed-cli"), Path("/tmp"), "/api/v1/skill-compiles", {"skill_markdown": "## Workflow"})
        self.assertEqual((status, payload), (400, {"error": "skill compile rejected"}))
        response.assert_called_once()
        self.assertNotIn("PYTHONPATH", captured["env"])
        self.assertEqual(captured["env"]["PYTHONNOUSERSITE"], "1")
        self.assertEqual(captured["cmd"], ["installed-cli"])
        self.assertEqual(captured["cwd"], Path("/tmp"))
        self.assertIs(captured["once"], True)

    def test_workspace_smoke_terminates_its_owned_cli_on_request_failure(self):
        from scripts.workspace_smoke import running_workspace
        with patch("scripts.workspace_smoke.subprocess.Popen") as popen:
            process = popen.return_value
            process.stdout.readline.return_value = "http://127.0.0.1:43210/web/\n"
            process.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "failed response"):
                with running_workspace(["installed-cli"], {}, Path("/tmp")) as port:
                    self.assertEqual(port, 43210)
                    raise RuntimeError("failed response")
            process.terminate.assert_called_once()
            process.wait.assert_called_once_with(timeout=5)
            process.stdout.close.assert_called_once()

    def test_run_removes_pythonpath_and_disables_user_site_packages(self):
        with patch.dict(os.environ, {"PYTHONPATH": "/source/leak"}, clear=False), patch(
            "scripts.package_smoke.subprocess.run"
        ) as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "ok"
            run.return_value.stderr = ""

            _run(["python", "-V"], Path("/tmp"))

        environment = run.call_args.kwargs["env"]
        self.assertNotIn("PYTHONPATH", environment)
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")

    def test_wheel_inspection_rejects_private_or_state_artifacts(self):
        with TemporaryDirectory() as temporary:
            wheel = Path(temporary) / "skill2workflow-0.1.0-py3-none-any.whl"
            _write_test_wheel(
                wheel,
                extra={"docs/pilot-evidence/loop-40/run.json": "{}"},
            )

            with self.assertRaisesRegex(RuntimeError, "unexpected top-level"):
                _inspect_wheel(wheel)

    def test_wheel_inspection_requires_license_and_matching_metadata(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing_license = root / "missing-license.whl"
            _write_test_wheel(missing_license, include_license=False)
            bad_metadata = root / "bad-metadata.whl"
            _write_test_wheel(
                bad_metadata,
                metadata=(
                    "Metadata-Version: 2.4\n"
                    "Name: skill2workflow\n"
                    "Version: 0.1.0\n"
                    "License-Expression: Proprietary\n"
                    "Requires-Python: >=3.10\n"
                ),
            )

            with self.assertRaisesRegex(RuntimeError, "license"):
                _inspect_wheel(missing_license)
            with self.assertRaisesRegex(RuntimeError, "metadata"):
                _inspect_wheel(bad_metadata)

    def test_wheel_inspection_rejects_modified_license_text(self):
        with TemporaryDirectory() as temporary:
            wheel = Path(temporary) / "modified-license.whl"
            official = (
                Path(__file__).resolve().parents[1] / "LICENSE"
            ).read_text(encoding="utf-8")
            _write_test_wheel(
                wheel,
                license_text=official + "\nmodified\n",
            )

            with self.assertRaisesRegex(RuntimeError, "license"):
                _inspect_wheel(wheel)


def _process_compile_result(section, source_file):
    steps = [
        ("step", "Prepare output"),
        ("human_gate", "等待负责人审核"),
        ("verification", "Verify completion"),
    ]
    return {
        "workflow": {
            "workflow": {'id': 'workflow_installed_process', 'name': 'installed-process',
                         'description': 'Compile reviewed input. Keep the intended identity.'},
            "guards": [],
            "nodes": [{"type": "start"}] + [
                {
                    "type": node_type,
                    "title": title,
                    "metadata": {"source": {
                        "file": source_file, "kind": "ordered_step", "index": index,
                        "section": section, "line": index + 12,
                        **({"inferred_type": "step", "matched_term": None} if index == 1 else
                           {"inferred_type": "verification", "matched_term": "verify"} if index == 3 else {}),
                    }},
                }
                for index, (node_type, title) in enumerate(steps, 1)
            ] + [{"type": "failure"}, {"type": "end"}],
        },
        "review": {
            "schema_version": "skill2workflow-skill-compile-review-0.1.0",
            "ordered_step_count": 3, "executable_node_count": 3,
            "human_gate_count": 1, "verification_node_count": 1,
            "hard_gate_count": 0, "notices": ["inferred_node:1:step:", "inferred_node:3:verification:verify"],
        },
    }


def _write_test_wheel(
    path: Path,
    *,
    include_license: bool = True,
    license_text: str = "",
    metadata: str = "",
    extra=None,
) -> None:
    metadata = metadata or _valid_metadata()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("skill2workflow/__init__.py", "")
        archive.writestr(
            "skill2workflow-0.1.0.dist-info/METADATA", metadata
        )
        if include_license:
            archive.writestr(
                "skill2workflow-0.1.0.dist-info/licenses/LICENSE",
                license_text
                or (Path(__file__).resolve().parents[1] / "LICENSE").read_text(
                    encoding="utf-8"
                ),
            )
        for name, value in (extra or {}).items():
            archive.writestr(name, value)


def _valid_metadata() -> str:
    from scripts.release_manifest import locked_wheel_dependencies
    classifiers = "".join(
        f"Classifier: Programming Language :: Python :: {version}\n"
        for version in ("3.10", "3.11", "3.12", "3.13", "3.14")
    )
    return (
        "Metadata-Version: 2.4\n"
        "Name: skill2workflow\n"
        "Version: 0.1.0\n"
        "License-Expression: Apache-2.0\n"
        "License-File: LICENSE\n"
        "Requires-Python: >=3.10\n"
        "Project-URL: Homepage, https://github.com/pearjelly/skill2workflow\n"
        "Project-URL: Repository, https://github.com/pearjelly/skill2workflow\n"
        "Project-URL: Issues, https://github.com/pearjelly/skill2workflow/issues\n"
        "Project-URL: Documentation, https://github.com/pearjelly/skill2workflow/tree/main/docs\n"
        "Project-URL: Changelog, https://github.com/pearjelly/skill2workflow/blob/main/CHANGELOG.md\n"
        "Project-URL: Security, https://github.com/pearjelly/skill2workflow/blob/main/SECURITY.md\n"
        + classifiers
        + "".join("Requires-Dist: " + dep + "\n" for dep in sorted(locked_wheel_dependencies()))
    )
