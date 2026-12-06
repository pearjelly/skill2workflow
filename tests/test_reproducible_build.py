import json
import os
import zipfile
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import reproducible_build as reproducible
from tests.wheel_source_fixtures import seed_wheel_sources
from tests.wheel_source_fixtures import assert_public_receipt
from scripts.reproducible_build import (
    DEFAULT_SOURCE_DATE_EPOCH,
    REPRODUCIBLE_BUILD_SCHEMA_VERSION,
    _validate_epoch,
    run_reproducible_build,
    write_reproducible_evidence,
)


class ReproducibleBuildTests(TestCase):
    def test_equal_members_still_require_identical_wheel_bytes_and_filenames(self):
        from scripts import release_manifest

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "package.whl"
            second = root / "repeat" / first.name
            second.parent.mkdir()
            _write_wheel(first, {"skill2workflow/__init__.py": b""})
            second.write_bytes(first.read_bytes())
            with patch.object(release_manifest, "_read_regular_bytes", wraps=release_manifest._read_regular_bytes) as reads:
                manifest = release_manifest.reproducible_manifest(first, second)
            self.assertEqual([read.args[0] for read in reads.call_args_list], [first.resolve(), second])
            self.assertEqual(manifest["artifact"]["filename"], first.name)
            different = second.rename(second.with_name("different.whl"))
            with self.assertRaisesRegex(RuntimeError, "not reproducible"):
                release_manifest.reproducible_manifest(first, different)
            different.rename(second)
            with zipfile.ZipFile(second, "a") as archive:
                archive.comment = b"changed archive metadata"
            with self.assertRaisesRegex(RuntimeError, "not reproducible"):
                release_manifest.reproducible_manifest(first, second)

    def test_refuses_unowned_paths_before_building_in_both_reset_modes(self):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            work = Path(tmp) / "work"
            work.mkdir()
            keep = work / "keep"
            keep.write_bytes(b"keep")
            for reset in (True, False):
                with self.subTest(reset=reset), patch.object(reproducible.venv, "EnvBuilder",
                                                           side_effect=AssertionError("unexpected build")) as builder:
                    with self.assertRaisesRegex(ValueError, "matching safety marker"):
                        run_reproducible_build(repo, work, reset=reset)
                    builder.assert_not_called()
                    self.assertEqual(keep.read_bytes(), b"keep")

    def test_cli_refuses_incomplete_or_overlapping_offline_wheelhouse_before_reset(self):
        with TemporaryDirectory() as tmp:
            repo, work = Path(tmp) / "repo", Path(tmp) / "work"
            repo.mkdir()
            for cache, message in ((work / "tools", "separate"), (Path(tmp) / "absent", "wheelhouse"),
                                   (Path("relative"), "absolute")):
                with self.subTest(cache=cache), patch.dict(os.environ, {"SKILL2WORKFLOW_BUILD_WHEELHOUSE": str(cache)}), \
                        patch.object(reproducible.venv, "EnvBuilder", side_effect=AssertionError("unexpected build")), \
                        redirect_stderr(StringIO()) as error:
                    self.assertEqual(reproducible.main(["--repo-root", str(repo), "--work-dir", str(work)]), 1)
                    self.assertIn(message, error.getvalue())
                    self.assertFalse(work.exists())

    def test_work_path_is_checked_before_resolving_and_does_not_adopt_other_gates(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "checkout"
            repo.mkdir()
            package = root / "package"
            with reproducible.wheel_build.smoke_workspace_session(repo, package, kind="package", reset=True):
                (package / "canary").write_bytes(b"package")
            link = root / "alias"
            try:
                link.symlink_to(package, target_is_directory=True)
            except OSError:
                self.skipTest("directory links unavailable")
            for work, message in ((link, "symlink"), (package, "matching safety marker"),
                                  (root, "ancestors"), (repo / "out", "repository")):
                for reset in (True, False):
                    with self.subTest(work=work, reset=reset), self.assertRaisesRegex(ValueError, message):
                        run_reproducible_build(repo, work, reset=reset)
            self.assertEqual((package / "canary").read_bytes(), b"package")
            self.assertFalse((repo / "out").exists())

    def test_no_reset_refuses_each_managed_output_without_touching_prior_evidence(self):
        with TemporaryDirectory() as tmp:
            repo, work = Path(tmp) / "repo", Path(tmp) / "work"
            repo.mkdir()
            with reproducible.wheel_build.smoke_workspace_session(repo, work, kind="reproducible-build", reset=True):
                (work / "notes").write_bytes(b"keep")
            for name in ("build-1", "build-2", "build-venv", "isolated", "reproducible-build.json"):
                prior = work / name
                prior.write_bytes(b"previous")
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "--no-reset"):
                    run_reproducible_build(repo, work, reset=False)
                self.assertEqual(prior.read_bytes(), b"previous")
                self.assertEqual((work / "notes").read_bytes(), b"keep")
                prior.unlink()

    def test_offline_builds_sanitize_pip_settings_and_actually_use_the_fixed_seed(self):
        # Check the interpreter's effective seed, not just the env dictionary.
        import sys
        probe = [sys.executable, "-c",
                 "import os, sys; print(sys.flags.hash_randomization, os.getenv('PIP_NO_INDEX'), "
                 "os.getenv('PIP_TARGET'), os.getenv('SOURCE_DATE_EPOCH'))"]
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "PIP_TARGET": "ambient", "PYTHONHASHSEED": "random", "PYTHONHOME": "/not-a-python-home"}):
            actual = reproducible.wheel_build.run_offline_pip(
                probe, Path(tmp), extra_environment={"PYTHONHASHSEED": "0", "SOURCE_DATE_EPOCH": "946684800"})
            self.assertEqual(actual.strip(), "0 1 None 946684800")

    def test_fixed_epoch_builds_are_compared_and_evidence_is_public(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            work = root / "work"
            repo.mkdir()
            builders = []
            payload = seed_wheel_sources(repo)

            class FakeEnvBuilder:
                def __init__(self, **kwargs):
                    builders.append(kwargs)

                def create(self, target):
                    binary_dir = Path(target) / ("Scripts" if os.name == "nt" else "bin")
                    binary_dir.mkdir(parents=True)
                    (binary_dir / ("python.exe" if os.name == "nt" else "python")).touch()

            commands = []

            def fake_run(command, *, cwd, extra_environment=None):
                command = [str(value) for value in command]
                commands.append((command, Path(cwd), extra_environment or {}))
                if "wheel" in command:
                    wheel_dir = Path(command[command.index("--wheel-dir") + 1])
                    wheel_dir.mkdir(parents=True, exist_ok=True)
                    _write_wheel(wheel_dir / "skill2workflow-0.1.0-py3-none-any.whl", payload)
                return "ok\n"

            def write_under_lease(output, evidence):
                for reset in (True, False):
                    with self.assertRaisesRegex(RuntimeError, "already in use"):
                        run_reproducible_build(repo, work, reset=reset)
                write_reproducible_evidence(output, evidence)

            with patch("scripts.reproducible_build.venv.EnvBuilder", FakeEnvBuilder), patch(
                "scripts.reproducible_build.wheel_build.run_command", side_effect=fake_run
            ) as normal, patch.object(reproducible.wheel_build, "run_offline_pip", side_effect=fake_run) as offline, \
                    patch.object(reproducible, "write_reproducible_evidence", side_effect=write_under_lease):
                with patch.dict(payload, {"skill2workflow/removed.py": b"# previous build"}):
                    with self.assertRaisesRegex(RuntimeError, "inventory differs from checkout"):
                        run_reproducible_build(repo, work)
                self.assertFalse((work / "reproducible-build.json").exists())
                normal.reset_mock()
                commands.clear()
                builders.clear()
                result = run_reproducible_build(repo, work)
                self.assertEqual(normal.call_count, 3)
                offline.assert_not_called()
                wheels = root / "wheels"
                wheels.mkdir()
                for name in ("pip-25-py3-none-any.whl", "setuptools-78-py3-none-any.whl"):
                    (wheels / name).touch()
                repeated = run_reproducible_build(repo, work, build_wheelhouse=wheels)
                self.assertEqual(result, repeated)
                self.assertEqual(normal.call_count, 3)
                self.assertEqual(offline.call_count, 3)
                install, first, second = offline.call_args_list
                self.assertEqual(install.args[0],
                                 reproducible.wheel_build.install_command(Path(install.args[0][0]),
                                     reproducible.wheel_build.build_wheel_links(wheels)))
                self.assertEqual(first.kwargs["extra_environment"], second.kwargs["extra_environment"])

            self.assertEqual(builders, [dict(with_pip=True, clear=True, symlinks=os.name != 'nt')] * 2)
            self.assertTrue(result["ok"])
            self.assertTrue(result["builds_equal"])
            self.assertEqual(result["builds_compared"], 2)
            self.assertEqual(result["source_date_epoch"], DEFAULT_SOURCE_DATE_EPOCH)
            evidence_path = Path(result["evidence_file"])
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            self.assertEqual(evidence["schema_version"], REPRODUCIBLE_BUILD_SCHEMA_VERSION)
            self.assertEqual(evidence["artifact"]["sha256"], result["artifact_sha256"])
            self.assertEqual(evidence["environment"]["timezone"], "UTC")
            self.assertEqual(evidence_path.stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(evidence_path.parent.glob("*.tmp")), [])
            wheel_commands = [entry for entry in commands if "wheel" in entry[0]]
            self.assertEqual(len(wheel_commands), 4)
            for _command, _cwd, environment in wheel_commands:
                self.assertEqual(environment["SOURCE_DATE_EPOCH"], str(DEFAULT_SOURCE_DATE_EPOCH))
                self.assertEqual(environment["PYTHONHASHSEED"], "0")

            # Two identical archives can both be stale relative to the checkout.
            (repo / "src/skill2workflow/__init__.py").write_text("# changed source\n", encoding="utf-8")
            stale_work = root / "stale"
            with patch("scripts.reproducible_build.venv.EnvBuilder", FakeEnvBuilder), patch(
                "scripts.reproducible_build.wheel_build.run_command", side_effect=fake_run
            ), self.assertRaisesRegex(RuntimeError, "differs from checkout"):
                run_reproducible_build(repo, stale_work)
            self.assertFalse((stale_work / evidence_path.name).exists())

    def test_evidence_writer_is_atomic_and_public(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "nested" / "reproducible-build.json"
            evidence = {"schema_version": REPRODUCIBLE_BUILD_SCHEMA_VERSION, "builds_equal": True}

            assert_public_receipt(self, output, evidence, write_reproducible_evidence)

    def test_epoch_validation_is_fail_closed(self):
        for value in (-1, True, "946684800"):
            with self.assertRaises(ValueError):
                _validate_epoch(value)


def _write_wheel(path: Path, payload) -> None:
    metadata = (
        "Metadata-Version: 2.4\n"
        "Name: skill2workflow\n"
        "Version: 0.1.0\n"
        "Requires-Python: >=3.9\n"
        "License-Expression: Apache-2.0\n"
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in (
            *payload.items(),
            ("skill2workflow-0.1.0.dist-info/METADATA", metadata),
        ):
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, content)
