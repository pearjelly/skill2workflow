import json
import os
import socket
from subprocess import CompletedProcess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skill2workflow import __version__
from scripts import docker_service_smoke as smoke
from scripts.docker_service_smoke import (
    CONTAINER_ROOT,
    _WaitingRecoveryRun,
    _complete_restored_recovery_run,
    _docker_cli,
    _offline_args,
    _require_configured_go_live,
    _runtime_args,
    _seed_waiting_recovery_run,
    _sqlite_checksums,
    _verify_container_boundary,
    _verify_restored_workspace,
)


ROOT = Path(__file__).resolve().parents[1]


@skipUnless(os.name == "posix" and hasattr(socket, "AF_UNIX"), "requires a POSIX Unix socket")
@patch.object(smoke.sys, "platform", "linux")
@patch.object(smoke.os, "geteuid", lambda: 1000)
class DockerEngineBoundaryTests(TestCase):
    def test_remote_or_malformed_selection_stops_before_contacting_a_daemon(self):
        with TemporaryDirectory() as tmp:
            not_a_socket = Path(tmp) / "file"
            not_a_socket.touch()
            for endpoint in (
                "tcp://private.invalid:2376", "tcp://127.0.0.1:2375", "ssh://private.invalid", "unix://relative.sock",
                "unix:///tmp/socket\nextra", f"unix://{not_a_socket}", f"unix://{not_a_socket}.absent",
                "npipe:////./pipe/docker_engine", "", None,
            ):
                with self.subTest(endpoint=endpoint), patch.object(smoke.subprocess, "run") as run:
                    run.return_value = CompletedProcess([], 0, stdout=json.dumps(endpoint) + "\n", stderr="")
                    with self.assertRaisesRegex(RuntimeError, "local Unix socket") as refused:
                        smoke.main()
                    self.assertNotIn("private.invalid", str(refused.exception))
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(run.call_args.args[0][:3], ["docker", "context", "inspect"])

    def test_non_linux_or_desktop_daemon_is_only_inspected(self):
        with TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            endpoint = Path(tmp).resolve() / "d.sock"
            listener.bind(str(endpoint))
            for info in ('windows\nWindows Server\n', 'linux\nDocker Desktop\n', 'linux\n'):
                with self.subTest(info=info), patch.object(smoke.subprocess, "run") as run:
                    run.side_effect = [
                        CompletedProcess([], 0, stdout=json.dumps(f"unix://{endpoint}"), stderr=""),
                        CompletedProcess([], 0, stdout=info, stderr=""),
                    ]
                    with self.assertRaisesRegex(RuntimeError, "native Linux Docker Engine"):
                        smoke.main()
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(run.call_args.args[0][:4], ["docker", "--host", f"unix://{endpoint}", "info"])

    def test_build_and_failure_cleanup_stay_pinned_to_the_same_engine(self):
        overrides = {
            "DOCKER_CONTEXT": "operator-context", "DOCKER_HOST": "unix:///selection.sock",
            "DOCKER_TLS": "1", "DOCKER_TLS_VERIFY": "1", "DOCKER_CERT_PATH": "/local/certs",
            "BUILDX_BUILDER": "remote-builder", "BUILDKIT_HOST": "tcp://private.invalid:1234",
        }
        with TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            endpoint = Path(tmp).resolve() / "d.sock"
            listener.bind(str(endpoint))
            alias = endpoint.with_name("alias.sock")
            alias.symlink_to(endpoint)
            with patch.dict(os.environ, {**overrides, "DOCKER_CONFIG": "/local/config"}, clear=True), \
                    patch.object(smoke.subprocess, "run") as run:
                responses = iter([
                    (0, json.dumps(f"unix://{alias}")), (0, "linux\nUbuntu 24.04\n"),
                    (0, ""), (0, "0:0"), (1, ""), (0, ""),
                ])

                def respond(command, **kwargs):
                    if command[1:3] == ["context", "inspect"]:
                        os.environ["DOCKER_HOST"] = "ssh://changed.invalid"
                        os.environ["DOCKER_CONFIG"] = "/changed/config"
                    code, output = next(responses)
                    return CompletedProcess(command, code, stdout=output, stderr="")

                run.side_effect = respond
                with self.assertRaisesRegex(RuntimeError, "must default to a non-root user"):
                    smoke.main()
            selection, *operations = run.call_args_list
            self.assertEqual(selection.kwargs["env"], {**overrides, "DOCKER_CONFIG": "/local/config"})
            self.assertEqual([call.args[0][3] for call in operations], ["info", "build", "image", "rm", "image"])
            for call in operations:
                self.assertEqual(call.args[0][:3], ["docker", "--host", f"unix://{endpoint}"])
                self.assertEqual(call.kwargs["env"], {"DOCKER_CONFIG": "/local/config", "BUILDX_BUILDER": "default"})
            self.assertNotIn("--builder", operations[1].args[0])
            self.assertEqual(operations[-2].args[0][3:5], ["rm", "--force"])
            self.assertEqual(operations[-1].args[0][3:5], ["image", "rm"])

    def test_socket_replacement_refuses_build_and_cleanup_without_fallback(self):
        with TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as original, \
                socket.socket(socket.AF_UNIX) as replacement, patch.object(smoke.subprocess, "run") as run:
            endpoint = Path(tmp).resolve() / "d.sock"
            original.bind(str(endpoint))

            def respond(command, **kwargs):
                if command[1:3] == ["context", "inspect"]:
                    return CompletedProcess(command, 0, stdout=json.dumps(f"unix://{endpoint}"), stderr="")
                endpoint.unlink()
                replacement.bind(str(endpoint))
                return CompletedProcess(command, 0, stdout="linux\nUbuntu\n", stderr="")

            run.side_effect = respond
            with self.assertRaisesRegex(RuntimeError, "socket changed after preflight"):
                smoke.main()
            self.assertEqual(run.call_count, 2)


class DockerSelfHostTests(TestCase):
    def test_expected_package_version_matches_module_version(self):
        self.assertEqual(smoke._expected_package_version(), __version__)

    def test_recovery_fixture_refuses_to_trigger_a_different_publication_checksum(self):
        cli = Mock(return_value=json.dumps({"workflow_id": "workflow_docker_recovery_smoke", "version": "0.1.0",
                                           "status": "published", "checksum": "b" * 64}))
        with self.assertRaisesRegex(RuntimeError, "fixture publication was not confirmed"):
            _seed_waiting_recovery_run(cli, "/fixture.json", "a" * 64, 8080, "/private/token")
        cli.assert_called_once_with(
            "service-workflow-publish", "/fixture.json", "--expected-candidate-checksum", "a" * 64,
            "--service-url", "http://127.0.0.1:8080", "--auth-token-file", "/private/token",
        )

    def test_restore_does_not_approve_if_the_saved_receipt_or_waiting_gate_changed(self):
        checksum = "a" * 64
        receipt = {"run_id": "run_original", "run_status": "waiting"}
        fixture = _WaitingRecoveryRun(checksum=checksum, receipt=receipt, waiting_sequence=5)
        inventory = {"versions": [{"workflow_id": "workflow_docker_recovery_smoke", "version": "0.1.0",
                                   "status": "published", "aliases": [], "checksum": checksum}]}
        review = {"status": "ready_for_review", "waiting_event_sequence": 6,
                  "run": {"run_id": "run_original", "workflow_id": "workflow_docker_recovery_smoke",
                          "workflow_version": "0.1.0", "status": "waiting", "current_node": "review"}}
        for replies, message, commands in (
            ([inventory, {**receipt, "run_id": "run_different"}], "saved trigger receipt changed",
             ["service-workflows", "service-trigger"]),
            ([inventory, receipt, review], "waiting sequence changed",
             ["service-workflows", "service-trigger", "service-approval-review"]),
        ):
            with self.subTest(message=message):
                cli = Mock(side_effect=[json.dumps(reply) for reply in replies])
                with self.assertRaisesRegex(RuntimeError, message):
                    _complete_restored_recovery_run(cli, fixture, 8080, "/private/token")
                self.assertEqual([call.args[0] for call in cli.call_args_list], commands)
                self.assertIn("--receipt-only", cli.call_args_list[1].args)

    def test_docker_runner_accepts_only_the_expected_exit(self):
        with patch("scripts.docker_service_smoke.subprocess.run") as run:
            run.return_value = CompletedProcess([], 1, stdout='{"status":"not_ready"}\n', stderr="private")
            self.assertEqual(_docker_cli("run", "--rm", "image", environment={}, expected_exit_code=1),
                             '{"status":"not_ready"}')
            for code in (0, 2, 125):
                run.return_value = CompletedProcess([], code, stdout="", stderr="private")
                with self.subTest(exit_code=code), self.assertRaisesRegex(RuntimeError, "^Docker command failed: run$"):
                    _docker_cli("run", "--rm", "image", environment={}, expected_exit_code=1)

    def test_docker_runner_requires_the_fixed_refusal_when_requested(self):
        message = "restore found run audit differences; destination not published"
        with patch("scripts.docker_service_smoke.subprocess.run") as run:
            run.return_value = CompletedProcess([], 1, stdout="", stderr=message + "\n")
            self.assertEqual(_docker_cli("run", "--rm", "image", environment={}, expected_exit_code=1,
                                         expected_stderr=message), "")
            run.return_value = CompletedProcess([], 1, stdout="", stderr="private-daemon-error")
            with self.assertRaisesRegex(RuntimeError, "^Docker command did not report the expected refusal: run$") as refused:
                _docker_cli("run", "--rm", "image", environment={}, expected_exit_code=1, expected_stderr=message)
            self.assertNotIn("private-daemon-error", str(refused.exception))

    def test_startup_wait_requires_the_installed_configured_probe_contract(self):
        ready = {
            "schema_version": "skill2workflow-service-probe-0.1.0", "status": "ready",
            "health": {"status": "ok", "http_status": 200},
            "readiness": {"status": "ready", "http_status": 200},
        }
        docker = Mock(return_value=json.dumps(ready))
        smoke._require_configured_service_wait(docker, "restored")
        docker.assert_called_once_with(
            "exec", "restored", "skill2workflow", "service-wait", "--config",
            f"{CONTAINER_ROOT}/config/service.json", "--timeout-seconds", "25",
            "--poll-interval-seconds", "0.25", timeout=35,
        )
        for output in ("private-response-canary", json.dumps({"status": "ready"}),
                       json.dumps({**ready, "readiness": {"status": "not_ready", "http_status": 503}})):
            with self.subTest(output=output), self.assertRaisesRegex(RuntimeError, "configured service wait") as error:
                smoke._require_configured_service_wait(Mock(return_value=output), "restored")
            self.assertNotIn("private-response-canary", str(error.exception))

    def test_workspace_gate_requires_match_or_the_specific_mismatch(self):
        ready = {
            "schema_version": "skill2workflow-go-live-check-0.1.0",
            "status": "ready",
            "local_doctor": {"status": "ready"},
            "service_probe": {"status": "ready"},
            "operational_readiness": {"status": "ready"},
            "configured_instance": {"status": "matched"},
        }
        mismatch = {
            **ready,
            "status": "not_ready",
            "operational_readiness": {"status": "not_checked"},
            "configured_instance": {"status": "mismatch"},
        }
        docker = Mock(return_value=json.dumps(ready))
        _require_configured_go_live(docker, "exec", "restored", "skill2workflow")
        docker.assert_called_once_with(
            "exec", "restored", "skill2workflow", "service-go-live-check", "--config",
            f"{CONTAINER_ROOT}/config/service.json", "--configured-instance", expected_exit_code=0,
        )
        docker = Mock(return_value=json.dumps(mismatch))
        _require_configured_go_live(docker, "run", "--rm", "image", expect_match=False)
        self.assertEqual(docker.call_args.kwargs["expected_exit_code"], 1)
        for report, expect_match in (
            ({"status": "ready"}, True),
            ({**ready, "configured_instance": {"status": "unavailable"}}, True),
            ({**mismatch, "configured_instance": {"status": "not_checked"}}, False),
            ({**mismatch, "local_doctor": {"status": "not_ready"}}, False),
            ({**mismatch, "service_probe": {"status": "unavailable"}}, False),
            ({**mismatch, "operational_readiness": {"status": "ready"}}, False),
        ):
            with self.subTest(report=report), self.assertRaisesRegex(RuntimeError, "configured workspace"):
                _require_configured_go_live(Mock(return_value=json.dumps(report)), "run", "--rm", "image",
                                            expect_match=expect_match)

    def test_restore_check_uses_the_restored_container_and_the_original_state_mount(self):
        original = Path("/tmp/workspace")
        docker = Mock()
        with patch("scripts.docker_service_smoke._require_configured_go_live") as gate:
            _verify_restored_workspace(docker, "restored", "image", original)
        matched, mismatch = gate.call_args_list
        self.assertEqual(matched.args, (docker, "exec", "restored", "skill2workflow"))
        self.assertEqual(mismatch.args[:3], (docker, "run", "--rm"))
        self.assertIn(f"type=bind,src={original / 'state'},dst={CONTAINER_ROOT}/state", mismatch.args)
        self.assertEqual(mismatch.args[-1], "image")
        self.assertEqual(mismatch.kwargs, {"expect_match": False})

    def test_original_sqlite_snapshot_includes_durable_wal_but_not_transient_sidecars(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "runs.sqlite3").write_bytes(b"database")
            (state / "runs.sqlite3-shm").write_bytes(b"shared memory")
            wal = state / "runs.sqlite3-wal"
            wal.touch()
            baseline = _sqlite_checksums(state)
            self.assertEqual(set(baseline), {"runs.sqlite3"})
            wal.write_bytes(b"durable frames")
            self.assertEqual(set(_sqlite_checksums(state)), {"runs.sqlite3", "runs.sqlite3-wal"})
            self.assertNotEqual(_sqlite_checksums(state), baseline)

    def test_update_stops_the_service_before_workspace_doctor(self):
        guide = (ROOT / "docs/docker-self-host.md").read_text(encoding="utf-8")
        update = guide.split("To update,", 1)[1].split("The Linux container smoke", 1)[0]
        self.assertIn("disposable workspace", update)
        self.assertLess(update.index("stop the old service"), update.index("one-off Doctor"))
        self.assertIn("Doctor must report `ready` before removing the old container", update)

    def test_restored_service_uses_only_the_selected_state_mount(self):
        original = Path("/tmp/workspace")
        restored = Path("/tmp/restore/state")
        args = _runtime_args(original, state_dir=restored)
        mounts = [args[index + 1] for index, item in enumerate(args[:-1]) if item == "--mount"]
        self.assertIn(
            f"type=bind,src={restored},dst={CONTAINER_ROOT}/state", mounts
        )
        self.assertNotIn(
            f"type=bind,src={original / 'state'},dst={CONTAINER_ROOT}/state", mounts
        )

    def test_offline_backup_mounts_exclude_credentials(self):
        args = _offline_args(Path("/tmp/workspace"), writable_backup=True, include_state=True)
        joined = " ".join(args)
        self.assertIn("--network none", joined)
        self.assertIn("/tmp/workspace/state", joined)
        self.assertIn("/tmp/workspace/backups", joined)
        self.assertNotIn("/tmp/workspace/secrets", joined)
        self.assertNotIn("/tmp/workspace/config", joined)
        verify_args = _offline_args(Path("/tmp/workspace"), writable_backup=False, include_state=False)
        self.assertIn("/backups,readonly", " ".join(verify_args))
        self.assertNotIn("/tmp/workspace/state", " ".join(verify_args))
        clone = _offline_args(Path("/tmp/workspace"), writable_backup=True, include_state=True,
                              state_dir=Path("/tmp/clone/state"))
        self.assertIn(f"type=bind,src=/tmp/clone/state,dst={CONTAINER_ROOT}/state", clone)
        self.assertNotIn("/tmp/workspace/state", " ".join(clone))

    def test_container_restore_guard_is_offline_and_does_not_accept_a_partial_candidate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "original"
            parent = root / "candidate"
            parent.mkdir()

            def succeed(*_args, **_kwargs):
                (parent / "state").mkdir()
                return '{"status":"restored"}'

            docker = Mock(side_effect=succeed)
            state = smoke._restore_offline_candidate(docker, "image", workspace, "/backup", parent)
            self.assertEqual(state, parent / "state")
            args = docker.call_args.args
            mounts = [args[i + 1] for i, item in enumerate(args[:-1]) if item == "--mount"]
            self.assertEqual(mounts, [
                f"type=bind,src={workspace / 'backups'},dst={CONTAINER_ROOT}/backups,readonly",
                f"type=bind,src={parent},dst=/restore",
            ])
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertIn("--require-clean-run-audit", args)

            rejected = root / "rejected"
            rejected.mkdir()
            docker = Mock(return_value="")
            self.assertIsNone(smoke._restore_offline_candidate(
                docker, "image", workspace, "/backup-gap", rejected, expect_audit_difference=True,
            ))
            self.assertEqual(docker.call_args.kwargs["expected_exit_code"], 1)
            self.assertEqual(docker.call_args.kwargs["expected_stderr"],
                             "restore found run audit differences; destination not published")
            (rejected / ".state.restore-leftover").mkdir()
            with self.assertRaisesRegex(RuntimeError, "left a restore candidate"):
                smoke._restore_offline_candidate(
                    docker, "image", workspace, "/backup-gap", rejected, expect_audit_difference=True,
                )

    def test_smoke_rejects_a_writable_secret_mount(self):
        mounts = [
            {
                "Type": "bind",
                "Destination": f"{CONTAINER_ROOT}/{name}",
                "RW": name == "state",
                "Source": f"/tmp/workspace/{name}",
            }
            for name in ("config", "secrets", "backups", "state")
        ]
        details = [{
            "HostConfig": {"NetworkMode": "host", "ReadonlyRootfs": True},
            "Config": {"User": f"{os.getuid()}:{os.getgid()}"},
            "Mounts": mounts,
        }]
        docker = Mock(side_effect=lambda *_: json.dumps(details))
        _verify_container_boundary(docker, "service")
        _verify_container_boundary(docker, "service", expected_state_source=Path("/tmp/workspace/state"))
        mounts[1]["RW"] = True
        with self.assertRaisesRegex(RuntimeError, "mount write boundary"):
            _verify_container_boundary(docker, "service")
        mounts[1]["RW"] = False
        with self.assertRaisesRegex(RuntimeError, "restored state mount source"):
            _verify_container_boundary(docker, "service", expected_state_source=Path("/tmp/restore/state"))

    def test_image_is_non_root_and_installs_a_wheel(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn("pip wheel --no-deps", dockerfile)
        self.assertIn("--no-index --find-links=/wheelhouse /wheelhouse/skill2workflow-*.whl", dockerfile)
        self.assertIn("--require-hashes -r requirements-runtime.txt", dockerfile)
        self.assertIn("USER 65532:65532", dockerfile)
        self.assertIn('ENTRYPOINT ["skill2workflow"]', dockerfile)
        self.assertIn("*\n!Dockerfile", ignore)
        self.assertIn("!examples/workflows/**", ignore)
        self.assertNotIn("COPY . .", dockerfile)

    def test_builder_context_includes_only_named_schema_and_skill_sources_in_those_directories(self):
        from scripts.release_manifest import PACKAGED_EXAMPLE_SKILL_FILES, PACKAGED_SERVICE_CONFIG_SCHEMA

        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        rules = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        prefix = "data/share/skill2workflow/"
        schema = PACKAGED_SERVICE_CONFIG_SCHEMA.removeprefix(prefix)
        self.assertIn(f"COPY {schema} ./schemas/", dockerfile)
        self.assertIn("COPY examples/skills ./examples/skills", dockerfile)
        self.assertIn("COPY src/skill2workflow/domain/__init__.py src/skill2workflow/domain/node_types.py ./src/skill2workflow/domain/",
                      dockerfile)
        for folder, files in (("schemas", {schema}), ("examples/skills", {
                item.removeprefix(prefix) for item in PACKAGED_EXAMPLE_SKILL_FILES})):
            denied = rules.index(folder + "/**")
            self.assertEqual({rule[1:] for rule in rules[denied + 1:]
                              if rule.startswith("!" + folder + "/")}, files)

    def test_documented_runtime_preserves_existing_security_boundary(self):
        guide = (ROOT / "docs/docker-self-host.md").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("--network host", guide)
        self.assertIn("--host 127.0.0.1", guide)
        self.assertIn("--read-only", guide)
        self.assertIn("--cap-drop ALL", guide)
        self.assertIn("src=$HOST_ROOT/state,dst=/srv/skill2workflow/team-a/state", guide)
        self.assertIn("python3 scripts/docker_service_smoke.py", workflow)
        self.assertIn("skill2workflow:0.1.0 backup-verify", guide)
        self.assertIn("skill2workflow:0.1.0 restore", guide)
        self.assertIn("--configured-instance", guide)
        self.assertIn("python3 scripts/docker_service_smoke.py",
                      (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8"))
        baseline = (ROOT / "docs/production-baseline-evidence.md").read_text(encoding="utf-8")
        self.assertIn("bundle does not build or run the optional Linux Docker image", baseline)
        self.assertIn("[Single-service Docker self-hosting](docker-self-host.md)",
                      (ROOT / "docs/README.md").read_text(encoding="utf-8"))
