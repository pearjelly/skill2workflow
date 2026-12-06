"""Installed workflow journey, including qualification of the offline wheel."""
import importlib.util
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless


class InstalledQuickstartTests(TestCase):
    @skipUnless(importlib.util.find_spec("ensurepip"), "installed quickstart smoke requires ensurepip (python3-venv)")
    def test_real_process_quickstart_smoke_proves_installed_user_journey(self):
        work = os.environ.get("SKILL2WORKFLOW_QUICKSTART_E2E_PARENT")
        with (nullcontext(work) if work else TemporaryDirectory()) as temporary:
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/quickstart_smoke.py",
                    "--work-dir",
                    str(Path(temporary) / "smoke"),
                    "--package-diagnostics",
                ],
                cwd=Path(__file__).resolve().parents[2],
                capture_output=True,
                text=True,
                # Allow the bounded package qualification plus the service drill.
                timeout=240,
            )
            if completed.returncode != 0:
                from scripts._unit_test_diagnostics import retain_quickstart_package_diagnostics
                try:
                    retained = retain_quickstart_package_diagnostics(
                        Path(temporary) / 'smoke' / 'package-diagnostics')
                except (OSError, ValueError, RuntimeError):
                    self.fail('quickstart smoke failed; package diagnostic retention failed')
                self.fail('quickstart smoke failed; private package diagnostics retained at '
                          + str(retained) + '\n' + completed.stderr)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        evidence = json.loads(completed.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(all(evidence["checks"].values()))
        for check in ('custom_input_waiting', 'invalid_input_no_workspace',
                      'network_prefix_refused', 'custom_input_approved_http', 'custom_input_compact_result',
                      'quickstart_preview_no_workspace', 'required_mapping_no_workspace', 'reviewed_first_run',
                      'custom_input_rejected_without_http', 'unconfigured_action_refused'):
            self.assertTrue(evidence['checks'][check])
        self.assertNotIn("secret", json.dumps(evidence).lower())
