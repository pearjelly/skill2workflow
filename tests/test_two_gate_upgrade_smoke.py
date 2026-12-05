from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import two_gate_upgrade_smoke as smoke


class TwoGateUpgradeSmokeTests(TestCase):
    def test_new_run_crosses_process_boundary_in_both_stores(self):
        report = smoke.probe(smoke.ROOT, smoke.ROOT)
        self.assertTrue(report["ok"], report)
        self.assertEqual(set(report["stores"]), {"json", "sqlite"})
        for evidence in report["stores"].values():
            self.assertEqual(evidence["decisions"], [True, False])
            self.assertEqual(evidence["wait_rows"], 2)
            self.assertTrue(evidence["history_preserved"])

    def test_clean_totals_cannot_hide_rewritten_baseline_history(self):
        before = [{"type": "run_waiting", "timestamp": "old"},
                  {"type": "run_resumed", "approved": True}, {"type": "run_waiting"}]
        after = [dict(before[0], timestamp="new"), *before[1:], {"type": "run_resumed", "approved": False}]

        def worker(action, *unused):
            if action == "seed":
                return {"run_id": "fixture", "node": "second", "rows": before}
            return {"status": "failed", "audit": "clean", "rows": after}

        with patch.object(smoke, "_invoke", side_effect=worker):
            report = smoke.probe(smoke.ROOT, smoke.ROOT)
        self.assertFalse(report["ok"])
        self.assertFalse(report["stores"]["sqlite"]["history_preserved"])

    def test_unusable_checkout_is_not_reported_as_an_incompatible_run(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(smoke.main(["--baseline-checkout", directory]), 2)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(directory, err.getvalue())
