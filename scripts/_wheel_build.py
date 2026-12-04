"""Build a checkout wheel with a fresh setuptools build tree."""

import tempfile
from pathlib import Path
from typing import Tuple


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
