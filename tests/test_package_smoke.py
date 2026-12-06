import hashlib
import json
import http.client
import os
import unittest
import zipfile
from contextlib import ExitStack, closing, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import package_smoke
from scripts.quickstart_input_smoke import INPUT_CHECKS
from tests.support.cli import invoke_cli
from tests.support.http import workspace_gateway
from tests.wheel_source_fixtures import seed_wheel_sources
from scripts.package_smoke import (
    REQUIRED_CONSOLE_COMMANDS,
    _inspect_wheel,
    _run,
    run_package_smoke,
)


class PackageSmokeTests(TestCase):
    def test_release_evidence_distinguishes_booleans_in_arrays_and_requires_named_fields(self):
        matches = package_smoke._matches_evidence
        self.assertFalse(matches({"counts": [True]}, {"counts": [1]}))
        self.assertTrue(matches({"counts": [1.0]}, {"counts": [1]}))
        self.assertFalse(matches({"count": 1, "extra": True}, {"count": 1}))
        self.assertTrue(matches({"run": {"count": 1, "detail": "value"}}, {"run": {"count": 1}}, exact=False))
        self.assertFalse(matches({"run": {}}, {"run": {"field": None}}, exact=False))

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
            package_smoke._installed_suite(root, python, isolated, "runtime", 1)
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
                with self.subTest(outcome=outcome), patch("subprocess.run", side_effect=run):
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
                with self.subTest(outcome=outcome, code=code, extra=extra), patch("subprocess.run",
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
            altered = json.loads(json.dumps(manifest))
            empty_file = next(entry for entry in altered["files"] if entry["path"] == "skill2workflow/__init__.py")
            self.assertEqual(empty_file["size_bytes"], 0)
            empty_file["size_bytes"] = False
            for path, value in receipts.items():
                path.write_text(value)
            with patch("venv.EnvBuilder.create"), patch.object(package_smoke, "_run_offline_pip") as install:
                for path, bad, error in ((release / "release-artifact-manifest.json", "{}", "manifest differs"),
                                         (release / "release-artifact-manifest.json", json.dumps(altered), "manifest differs"),
                                         (release / "release-artifact-sbom.json", json.dumps({**spdx, "files": []}), "SPDX"),
                                         (folder / "requirements.txt", "--index-url https://example.invalid", "requirements")):
                    with self.subTest(path=path.name):
                        path.write_text(bad)
                        try:
                            with self.assertRaisesRegex(ValueError, error):
                                run_package_smoke(repo, root / "consumer", from_release=release, install_only=True)
                        finally:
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
            fixture.write_bytes((Path(__file__).resolve().parents[1] / fixture.relative_to(repo)).read_bytes())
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
                    console = binary_dir / ("skill2workflow.exe" if os.name == "nt" else "skill2workflow")
                    console.touch(mode=0o755)

            console_capture = Lock()

            def fake_run(command, cwd):
                command = [str(value) for value in command]
                commands.append((command, Path(cwd)))
                if "wheel" in command:
                    wheel_dir = Path(command[command.index("--wheel-dir") + 1])
                    wheel_dir.mkdir(parents=True, exist_ok=True)
                    wheel = wheel_dir / "skill2workflow-0.1.0-py3-none-any.whl"
                    _write_test_wheel(wheel, extra=payload)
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
                if len(command) > 1 and Path(command[1]).name == "quickstart_input_smoke.py":
                    return json.dumps(dict.fromkeys(INPUT_CHECKS, True))
                if Path(command[0]).stem == "skill2workflow":
                    # The fixture isolates build and installation. Exercise the real CLI for each artifact journey.
                    with console_capture:  # In-process CLI capture redirects the interpreter stdout.
                        reply = invoke_cli(*command[1:])
                    self.assertEqual(reply.status, 0, f"{command[1]}: {reply.stderr}")
                    return reply.stdout
                return "ok\n"

            checks = (
                "sqlite_probe", "backup_uri_paths", "ui", "skill_compiles", "http_assertions", "skill_http_actions",
                "draft_input_ui", "ui_static", "skill_compile_recovery", "skill_versions",
                "preflight_inputs",
            )
            with ExitStack() as stack:
                for target in ("_run", "_run_offline_pip"):
                    stack.enter_context(patch.object(package_smoke, target, side_effect=fake_run))
                stack.enter_context(patch.object(package_smoke.venv, "EnvBuilder", FakeEnvBuilder))
                probes = {name: stack.enter_context(patch.object(package_smoke, "_qualify_installed_" + name, return_value=True))
                          for name in checks}
                live_snapshot = stack.enter_context(patch.object(package_smoke, "_qualify_live_snapshot", return_value=True))
                with patch.dict(payload, {"skill2workflow/removed.py": b"# previous build"}):
                    with self.assertRaisesRegex(RuntimeError, "inventory differs from checkout"):
                        run_package_smoke(repo, work)
                self.assertFalse((work / "release-artifact-manifest.json").exists())
                self.assertFalse(any("install" in cmd and "--no-index" in cmd for cmd, _ in commands))
                commands.clear()
                builders.clear()
                progress = stack.enter_context(redirect_stderr(StringIO()))
                result = run_package_smoke(repo, work, stage_progress=True)

        lines = progress.getvalue().splitlines()
        self.assertEqual([line.rsplit(' ', 1)[-1] for line in lines], [
            'workspace', 'environments', 'build-tools', 'wheel-build', 'wheel-inspection', 'wheel-install',
            'cli-help', 'sqlite-and-readers', 'service-bootstrap', 'live-ui', 'runtime-and-authoring',
            'static-ui', 'artifact-round-trip', 'report-ready',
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
        for outcome in (
            "isolated_from_source", "version_matches_metadata", "service_bootstrap_status",
            "service_token_rotation_status", "service_doctor_status", "sqlite_lock_probe_status",
            "sqlite_literal_path_status", "audit_snapshot_status", "systemd_unit_status",
            "live_snapshot_status", "release_manifest_status", "release_sbom_status", "ui_status",
            "ui_cursor_boundary_status", "license_included", "private_artifacts_excluded", "bundle_status",
            "bundle_publish_status", "bundle_diff_status", "bundle_preflight_status", "bundle_run_status",
            "bundle_summary_status", "audit_evidence_status", "audit_evidence_verification_status",
            "compile_review_status", "authoring_artifact_status", "authoring_repair_preflight_status",
            "authoring_repair_status", "authoring_bundle_status", "authoring_publish_status",
            "wheel_metadata_valid", "project_urls_valid", "python_classifiers_valid",
        ):
            with self.subTest(outcome=outcome):
                self.assertTrue(result[outcome])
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
        live_snapshot.assert_called_once()
        for name in ("ui", "http_assertions", "skill_http_actions", "draft_input_ui",
                     "ui_static", "skill_compile_recovery", "skill_versions", "preflight_inputs"):
            with self.subTest(qualification=name):
                probes[name].assert_called_once()
        probes["skill_compiles"].assert_called_once_with(Path(result["console_script"]), (work / "isolated").resolve())
        inputs = [command for command, _ in commands if len(command) > 1 and Path(command[1]).name == "quickstart_input_smoke.py"]
        self.assertEqual(len(inputs), 1)
        self.assertEqual(result["quickstart_input_checks"], dict.fromkeys(INPUT_CHECKS, True))
        self.assertTrue(any("audit-evidence-verify" in command and "--check-page-consistency" in command
                            for command, _cwd in commands))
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
        isolated_suites = [(command, cwd) for command, cwd in commands if command[1:2] == ["-I"]]
        prefix = [result["python"], "-I", str(repo.resolve() / "tests/compat/installed.py")]
        self.assertCountEqual(isolated_suites, [
            (prefix + args, (work / "isolated").resolve())
            for args in (["audit"], ["readers"], ["comments"], ["ui"], ["runtime", "0"],
                         ["runtime", "1"], ["triggers"], ["release"], ["cli-help", *REQUIRED_CONSOLE_COMMANDS])
        ])

    def run_compile_command(self, command):
        reply = invoke_cli(*command[1:])
        self.assertEqual(reply.status, 0, reply.stderr)
        return json.loads(reply.stdout)

    def test_installed_skill_compiles_cover_cli_ui_and_ambiguity(self):
        with TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            console = isolated / "bin" / "skill2workflow"
            commands, sessions = [], []

            def run(command, cwd):
                self.assertEqual((command[0], cwd), (str(console), isolated))
                commands.append(command[1])
                source = Path(command[2])
                self.assertTrue(source.is_file())
                if command[1] == "compile":
                    markdown = source.read_text(encoding="utf-8")
                    for marker in ("等待负责人审核 <!-- skill2workflow: human_gate -->", "~~~~markdown",
                                   "private fenced example", "private nested example"):
                        self.assertIn(marker, markdown)
                else:
                    self.assertEqual(command[1], "validate")
                return json.dumps(self.run_compile_command(command))

            @contextmanager
            def workspace(cmd, env, cwd, *, once=False):
                self.assertEqual((cmd, cwd), ([str(console)], isolated))
                self.assertNotIn("PYTHONPATH", env)
                self.assertEqual(env["PYTHONNOUSERSITE"], "1")
                with workspace_gateway(once=once) as port:
                    sessions.append((once, []))
                    yield port

            original = package_smoke.workspace_response
            def response(port, method, path, body):
                self.assertEqual((method, path), ("POST", "/api/v1/skill-compiles"))
                sessions[-1][1].append(json.loads(body)["skill_markdown"])
                return original(port, method, path, body)

            with patch.dict(os.environ, {"PYTHONPATH": "/source/leak"}), patch.object(
                package_smoke, "_run", side_effect=run
            ), patch.object(package_smoke, "running_workspace", side_effect=workspace), patch.object(
                package_smoke, "workspace_response", side_effect=response
            ):
                self.assertTrue(package_smoke._qualify_installed_skill_compiles(console, isolated))

        self.assertEqual((commands.count("compile"), commands.count("validate")), (3, 6))
        self.assertEqual([(once, len(inputs)) for once, inputs in sessions], [(False, 3), (True, 1)])
        self.assertIn("Private ambiguous source step", sessions[1][1][0])

    def test_installed_skill_compiles_reject_fallback_missing_gates_and_bad_sources(self):
        cases = {
            "fallback": [(("review", "ordered_step_count"), 0),
                         (("workflow", "nodes"), [{"type": "step", "title": "Review skill guidance"}])],
            "human gate": [(("workflow", "nodes", 2, "type"), "step")],
            "verification": [(("workflow", "nodes", 3, "type"), "step")],
            "section": [(("workflow", "nodes", 1, "metadata", "source", "section"), "Checklist")],
            "line": [(("workflow", "nodes", 1, "metadata", "source", "line"), 99)],
            "identity": [(("workflow", "workflow", "id"), "private-metadata-canary")],
            "description": [(("workflow", "workflow", "description"), "private-metadata-canary")],
            "fenced example": [(("workflow", "guards"), [{"description": "private fenced example"}])],
            "nested example": [(("workflow", "guards"), [{"description": "private nested example"}])],
        }
        for defect, mutations in cases.items():
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                def run(command, cwd, mutations=mutations):
                    report = self.run_compile_command(command)
                    for path, value in mutations:
                        target = report
                        for field in path[:-1]:
                            target = target[field]
                        target[path[-1]] = value
                    return json.dumps(report)
                with patch.object(package_smoke, "_run", side_effect=run), patch.object(
                    package_smoke, "running_workspace"
                ) as ui_request, self.assertRaisesRegex(RuntimeError, "Skill compile"):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), Path(temporary))
                ui_request.assert_not_called()

    def test_installed_skill_compiles_reject_invalid_dsl_and_unsafe_ambiguity_results(self):
        original = package_smoke.workspace_response
        for defect in ("invalid_dsl", "accepted_ambiguity", "echoed_source", "cacheable_success", "cacheable_refusal"):
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                def run(command, cwd, defect=defect):
                    document = self.run_compile_command(command)
                    if command[1] == "validate" and defect == "invalid_dsl":
                        document["valid"] = False
                    return json.dumps(document)

                accepted = []
                def response(port, method, path, body, defect=defect, accepted=accepted):
                    status, headers, raw = original(port, method, path, body)
                    if status == 200:
                        accepted.append(raw)
                    if (status, defect) in ((200, "cacheable_success"), (400, "cacheable_refusal")):
                        return status, {**headers, "Cache-Control": "public"}, raw
                    if status == 400 and defect == "accepted_ambiguity":
                        return 200, headers, accepted[0]
                    if status == 400 and defect == "echoed_source":
                        return 400, headers, json.dumps({"error": json.loads(body)["skill_markdown"]}).encode()
                    return status, headers, raw

                with patch.object(package_smoke, "_run", side_effect=run), patch.object(
                    package_smoke, "running_workspace", side_effect=lambda *_args, once=False: workspace_gateway(once=once)
                ), patch.object(package_smoke, "workspace_response", side_effect=response), self.assertRaisesRegex(
                    RuntimeError, "cacheable" if defect.startswith("cacheable") else "Skill compile"
                ):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), Path(temporary))

    def test_installed_ui_json_request_handles_rejection_once_and_isolates_python(self):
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
            "scripts._wheel_build.subprocess.run"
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
        files = {"skill2workflow/__init__.py": "", **(extra or {})}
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
        for name, value in files.items():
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
