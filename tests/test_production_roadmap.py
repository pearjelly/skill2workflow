"""Check that the roadmap connects current acceptance criteria to retained delivery records."""
import re
from pathlib import Path
from unittest import TestCase

from scripts.documentation_check import find_path

ROOT = Path(__file__).resolve().parents[1]


class ProductionRoadmapTests(TestCase):
    def test_archived_delivery_table_has_every_completed_loop(self):
        history = (ROOT / "docs/loops/history.md").read_text()
        completed = {int(value) for value in re.findall(r"^\| Loop (\d+): [^|]+\| Complete \|", history, re.M)}
        self.assertTrue(set(range(1, 286)) <= completed)

    def test_release_qualification_and_historical_evidence_are_reachable(self):
        for document in ("docs/architecture-refactor-status.md", "docs/loops/history.md", "docs/reference.md",
                         "docs/pilot-evidence/loop-40"):
            with self.subTest(document=document):
                self.assertIsNotNone(find_path(ROOT, "README.md", document, max_hops=3))
