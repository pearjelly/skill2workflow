import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts import package_smoke as smoke
from scripts import _wheel_build as tools
from scripts import reproducible_build
from scripts.skill2workflow_testing import quickstart_smoke


class OfflineBuildToolsTests(unittest.TestCase):
    def test_missing_directory_or_missing_tool_does_not_admit_a_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "tools"
            for present in (False, True):
                if present:
                    tools.mkdir()
                    (tools / "pip-1-py3-none-any.whl").touch()
                with self.subTest(present=present), self.assertRaisesRegex(ValueError, "wheelhouse"):
                    smoke.run_package_smoke(root / "repo", root / "work", build_wheelhouse=tools)
                self.assertFalse((root / "work").exists())

    def test_refuses_to_reset_a_work_directory_containing_the_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            tools = work / "wheels"
            tools.mkdir(parents=True)
            marker = work / "keep"
            marker.write_text("untouched")
            with self.assertRaisesRegex(ValueError, "separate"):
                smoke.run_package_smoke(Path(tmp) / "repo", work, build_wheelhouse=tools)
            self.assertEqual(marker.read_text(), "untouched")

    def test_nested_quickstart_and_reproducible_build_preserve_the_wheelhouse(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            work = Path(tmp) / "work"
            wheels = work / "wheels"
            wheels.mkdir(parents=True)
            with patch.dict(os.environ, {tools.BUILD_WHEELHOUSE_ENV: str(wheels)}):
                with self.assertRaisesRegex(ValueError, "separate"):
                    quickstart_smoke.run_quickstart_smoke(repo, work)
                with self.assertRaisesRegex(ValueError, "separate"):
                    reproducible_build.run_reproducible_build(repo, work, build_wheelhouse=wheels)
            self.assertTrue(wheels.is_dir())

    def test_cli_check_uses_explicit_directory_and_never_starts_qualification(self):
        with (
            patch.dict(os.environ, {tools.BUILD_WHEELHOUSE_ENV: "/another/cache"}),
            patch.object(smoke, "_check_build_tools", return_value={"pip": "25"}) as check,
            patch.object(smoke, "run_package_smoke") as run,
            redirect_stdout(StringIO()) as log,
        ):
            self.assertEqual(smoke.main(["--check-build-tools", "chosen"]), 0)
            check.assert_called_once_with(Path("chosen"))
            run.assert_not_called()
            self.assertEqual(json.loads(log.getvalue()), {"pip": "25"})

    def test_nested_package_command_refuses_paths_that_depend_on_working_directory(self):
        source = Path("chosen").resolve()
        with (
            patch.dict(os.environ, {tools.BUILD_WHEELHOUSE_ENV: str(source)}),
            patch.object(smoke, "run_package_smoke", return_value={}) as run,
            redirect_stdout(StringIO()),
        ):
            smoke.main([])
            self.assertEqual(run.call_args.kwargs["build_wheelhouse"], source)
            for invalid in ("", "relative/path"):
                os.environ[tools.BUILD_WHEELHOUSE_ENV] = invalid
                with self.assertRaisesRegex(ValueError, "absolute"):
                    smoke.main([])
            self.assertEqual(run.call_count, 1)
            del os.environ[tools.BUILD_WHEELHOUSE_ENV]
            smoke.main([])
            self.assertIsNone(run.call_args.kwargs["build_wheelhouse"])

    def test_installer_only_sees_explicit_escaped_local_binary_candidates(self):
        with tempfile.TemporaryDirectory(prefix="links #") as tmp:
            source = Path(tmp)
            pip = source / "pip-9-py3-none-any.whl"
            backend = source / "setuptools-99-py3-none-any.whl"
            for path in (pip, backend, source / "index.html", source / "setuptools-99.tar.gz", source / "other.whl"):
                path.touch()
            links = tools.build_wheel_links(source)
            self.assertEqual(
                links, ["--find-links", pip.resolve().as_uri(), "--find-links", backend.resolve().as_uri()]
            )
            with patch.object(smoke, "_run_offline_pip") as run:
                smoke._install_build_tools(Path("python"), source, links)
                args = run.call_args.args[0]
                for flag in ("--no-deps", "--only-binary=:all:", "--force-reinstall"):
                    self.assertIn(flag, args)
                self.assertEqual(args[-6:], [*links, *tools.BUILD_TOOL_REQUIREMENTS])

    def test_checks_wheel_compatibility_even_when_environment_already_has_pip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            names = ["pip-99-cp27-cp27m-win32.whl", "setuptools-98-cp27-cp27m-win32.whl", "index.html"]
            for name in names:
                (tools / name).touch()
            with self.assertRaisesRegex(RuntimeError, "No matching distribution"):
                smoke._check_build_tools(tools)
            self.assertEqual(sorted(p.name for p in tools.iterdir()), sorted(names))

    def test_local_pip_has_no_ambient_sources_or_install_targets(self):
        with (
            patch.dict(
                os.environ,
                {"PIP_FIND_LINKS": "invalid-source", "PIP_TARGET": "/wrong", "PIP_CONFIG_FILE": "/wrong.conf"},
            ),
            patch("subprocess.run") as run,
        ):
            run.return_value.returncode = 0
            tools.run_offline_pip(["python", "-m", "pip", "install"], cwd=Path("/isolated"))
            kwargs = run.call_args.kwargs
            self.assertEqual(kwargs["env"]["PIP_CONFIG_FILE"], os.devnull)
            self.assertEqual(kwargs["env"]["PIP_NO_INDEX"], "1")
            self.assertNotIn("PIP_FIND_LINKS", kwargs["env"])
            self.assertNotIn("PIP_TARGET", kwargs["env"])
            self.assertEqual(run.call_args.args[0][:4], ["python", "-I", "-m", "pip"])
