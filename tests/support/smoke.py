"""Run a repository smoke as a real process and check its public evidence."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check_workspace_smoke(case, script, timeout, *, required=(), private=()):
    with TemporaryDirectory() as temporary:
        result = subprocess.run(
            [sys.executable, "scripts/" + script, "--work-dir", str(Path(temporary) / "smoke")],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=timeout,
        )
    case.assertEqual(result.returncode, 0, result.stderr or result.stdout)
    evidence = json.loads(result.stdout)
    case.assertEqual(evidence["status"], "passed")
    checks = evidence["checks"]
    case.assertTrue(checks)
    for name in (*required, *checks):
        case.assertIs(checks[name], True, name)
    for value in private:
        case.assertNotIn(value.lower(), result.stdout.lower())
    return evidence
