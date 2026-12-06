"""Run a repository smoke as a real process and check its public evidence."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check_workspace_smoke(case, script, timeout, *, required=(), private=(), evidence_file=None):
    with TemporaryDirectory() as temporary:
        workspace = Path(temporary) / "smoke"
        result = subprocess.run(
            [sys.executable, "scripts/" + script, "--work-dir", str(workspace)],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=timeout,
        )
        case.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        evidence = json.loads(result.stdout)
        if evidence_file:
            case.assertEqual(evidence, json.loads((workspace / evidence_file).read_text(encoding="utf-8")))
    case.assertEqual(evidence["status"], "passed")
    checks = evidence["checks"]
    case.assertTrue(checks)
    for name in (*required, *checks):
        case.assertIs(checks[name], True, name)
    for value in private:
        case.assertNotIn(value.lower(), result.stdout.lower())
    return evidence
