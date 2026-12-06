"""Build a checkout wheel with a fresh setuptools build tree."""

import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


_guard_path = Path(__file__).resolve().parents[1] / "scripts/skill2workflow_testing/_smoke_workspace.py"
_spec = importlib.util.spec_from_file_location("_skill2workflow_smoke_workspace_guard", _guard_path)
if _spec is None or _spec.loader is None:
    raise RuntimeError("wheel build workspace guard unavailable")
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
prepare_smoke_workspace = _guard.prepare_smoke_workspace
smoke_workspace_session = _guard.smoke_workspace_session

BUILD_WHEELHOUSE_ENV = "SKILL2WORKFLOW_BUILD_WHEELHOUSE"
BUILD_TOOL_REQUIREMENTS = ("pip>=23.1", "setuptools>=77.0.1")


def venv_executable(venv_dir: Path, name: str) -> Path:
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    suffix = ".exe" if os.name == "nt" else ""
    return venv_dir / scripts_dir / f"{name}{suffix}"


def configured_wheelhouse() -> Optional[Path]:
    source = os.environ.get(BUILD_WHEELHOUSE_ENV)
    if source is None:
        return None
    if not Path(source).is_absolute():
        raise ValueError(f"{BUILD_WHEELHOUSE_ENV}: build wheelhouse must be an absolute directory path")
    return Path(source)


def build_wheel_links(source: Path, work_dir: Optional[Path] = None) -> List[str]:
    """Give pip individual local files, never an index page or source archive."""
    source = source.resolve()
    if work_dir is not None:
        target = work_dir.resolve()
        if source == target or source in target.parents or target in source.parents:
            raise ValueError("build wheelhouse and work directory must be separate")
    if not source.is_dir():
        raise ValueError("build wheelhouse must be an existing local directory")
    links = []
    for package in ("pip", "setuptools"):
        wheels = sorted(p for p in source.glob(f"{package}-*.whl") if p.is_file() and not p.is_symlink())
        if not wheels:
            raise ValueError(f"build wheelhouse has no {package} wheel; prepare it before qualification")
        for wheel in wheels:
            links.extend(["--find-links", wheel.as_uri()])
    return links


def install_command(python: Path, links: Optional[List[str]]) -> List[str]:
    command = [str(python), "-m", "pip", "install", "--upgrade"]
    if links is not None:
        # Resolve even the seeded pip against the trusted wheels.
        command.extend(["--only-binary=:all:", "--no-deps", "--force-reinstall", *links])
    return [*command, *BUILD_TOOL_REQUIREMENTS]


def build_checkout_wheel(
    python: Path, repo: Path, wheel_dir: Path, *, cwd: Path, run_pip, extra_environment=None
) -> Tuple[Path, str]:
    """Build from the real checkout, never from its old build/lib or output wheel."""
    if wheel_dir.is_symlink():
        raise ValueError("wheel output directory must not be a symlink")
    with tempfile.TemporaryDirectory(prefix="wheel-build-", dir=wheel_dir) as tmp:
        scratch = Path(tmp).resolve()
        dest = scratch / "out"
        dest.mkdir()
        # pip >=23.1 passes repeated keys to setuptools as separate arguments,
        # including when the build-base path contains whitespace.
        command = [
            str(python),
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--no-cache-dir",
            "--config-settings=--build-option=build",
            f"--config-settings=--build-option=--build-base={scratch / 'backend'}",
            "--wheel-dir",
            str(dest),
            str(repo),
        ]
        kwargs = {"extra_environment": extra_environment} if extra_environment is not None else {}
        log = run_pip(command, cwd=cwd, **kwargs)
        wheels = list(dest.glob("*.whl"))
        if (
            len(wheels) != 1
            or not wheels[0].name.startswith("skill2workflow-")
            or wheels[0].is_symlink()
            or not wheels[0].is_file()
        ):
            raise RuntimeError("build must produce exactly one new skill2workflow wheel")
        target = wheel_dir / wheels[0].name
        if any(prior != target for prior in wheel_dir.glob("*.whl")):
            raise RuntimeError("wheel output directory contains another wheel; choose a fresh workspace")
        wheels[0].replace(target)
        return target, log


def run_command(
    command: Sequence[str], cwd: Path, *, offline_pip: bool = False, extra_environment: Optional[Dict[str, str]] = None
) -> str:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    if offline_pip:
        environment = {
            key: value for key, value in environment.items() if not key.upper().startswith(("PIP_", "PYTHON"))
        }
        environment.update(
            PIP_CONFIG_FILE=os.devnull,
            PIP_NO_INDEX="1",
            PIP_NO_CACHE_DIR="1",
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            PIP_NO_INPUT="1",
        )
    environment["PYTHONNOUSERSITE"] = "1"
    if extra_environment:
        environment.update(extra_environment)
    completed = subprocess.run(list(command), cwd=str(cwd), env=environment, text=True, capture_output=True)
    if completed.returncode != 0:
        raise RuntimeError(
            "command failed: {command}\nexit: {code}\nstdout:\n{stdout}\nstderr:\n{stderr}".format(
                command=" ".join(command),
                code=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
        )
    return completed.stdout


def run_offline_pip(command: Sequence[str], cwd: Path, *, extra_environment=None) -> str:
    # -I ignores PYTHONHASHSEED. Keep it for bootstrap/qualification, but
    # honor the explicit fixed seed in both reproducible wheel builds.
    flag = "-s" if extra_environment and "PYTHONHASHSEED" in extra_environment else "-I"
    return run_command([command[0], flag, *command[1:]], cwd, offline_pip=True, extra_environment=extra_environment)
