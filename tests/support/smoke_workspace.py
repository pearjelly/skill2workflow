"""Exercise real workspace owner processes and their competing CLI clients."""
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]


def _run_owner(kind, directory):
    # -I keeps the parent interpreter and its mocks out of the holder.
    sys.path.insert(0, str(ROOT / ("src" if kind in {"demo", "authoring-delivery"} else "scripts")))
    sys.path.append(str(ROOT))
    work = directory / "work"

    class Released(Exception):
        pass

    def hold(*args, **kwargs):
        (work / "live-canary").write_text("keep")
        (directory / "ready").write_text("ready")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (directory / "stop").exists():
                raise Released
            time.sleep(.01)
        raise TimeoutError("owner did not receive stop")

    try:
        if kind == "demo":
            from scripts.skill2workflow_testing import demo
            with patch.object(demo, "parse_skill_file", side_effect=hold):
                demo.run_demo_bootstrap(ROOT, work)
        elif kind == "authoring-delivery":
            from scripts.skill2workflow_testing import authoring_delivery_smoke as delivery
            with patch.object(delivery, "create_authoring_artifacts", side_effect=hold):
                delivery.run_authoring_delivery_smoke(work, repo_root=ROOT)
        elif kind == "quickstart":
            from scripts.skill2workflow_testing import quickstart_smoke as quickstart
            with patch.object(quickstart, "_package_process_groups_available", return_value=True), \
                 patch.object(quickstart, "_run_package_qualification", side_effect=hold):
                quickstart.run_quickstart_smoke(ROOT, work)
        elif kind == "package":
            from scripts import package_smoke
            with patch.object(package_smoke.venv, "EnvBuilder", side_effect=hold):
                package_smoke.run_package_smoke(ROOT, work)
        else:
            raise ValueError(kind)
    except Released:
        pass


@contextmanager
def holding_workspace(case, directory, kind, *, terminate=False):
    directory = Path(directory)
    process = subprocess.Popen([sys.executable, "-I", __file__, kind, str(directory)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        ready = directory / "ready"
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        case.assertTrue(ready.exists(), f"{kind} owner did not start")
        yield directory / "work"
    finally:
        if terminate:
            process.terminate()
        else:
            (directory / "stop").write_text("stop")
        try:
            output, error = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=3)
            raise
        if terminate:
            case.assertNotEqual(process.returncode, 0)
        else:
            case.assertEqual(process.returncode, 0, output + error)


@contextmanager
def linked_workspace(case, *, target_name="target"):
    with TemporaryDirectory() as temporary:
        target = Path(temporary) / target_name
        target.mkdir()
        artifact = target / "unrelated-data"
        artifact.write_text("keep")
        link = Path(temporary) / "work"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            case.skipTest("symlinks unavailable")
        yield link, artifact


def _refused_cli(case, script, work, extra):
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--work-dir", str(work), *extra],
                            capture_output=True, text=True, timeout=10)
    case.assertEqual(result.returncode, 1)
    case.assertEqual(result.stdout, "")
    return result.stderr


def assert_busy_cli(case, script, work):
    for extra in ([], ["--no-reset"]):
        with case.subTest(script=script, extra=extra):
            case.assertEqual(_refused_cli(case, script, work, extra), "smoke work_dir is already in use\n")
            case.assertEqual((work / "live-canary").read_text(), "keep")


def assert_unmarked_cli(case, scripts):
    with TemporaryDirectory() as temporary:
        work = Path(temporary) / "private-path-canary"
        work.mkdir()
        artifact = work / "unrelated-data"
        artifact.write_text("private-value-canary")
        for script in scripts:
            for extra in ([], ["--no-reset"]):
                with case.subTest(script=script, extra=extra):
                    error = _refused_cli(case, script, work, extra)
                    for private in ("Traceback", "private-path-canary", "private-value-canary"):
                        case.assertNotIn(private, error)
                    case.assertEqual(artifact.read_text(), "private-value-canary")


if __name__ == "__main__":
    _run_owner(sys.argv[1], Path(sys.argv[2]))
