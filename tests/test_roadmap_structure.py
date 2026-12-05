import re
from pathlib import Path
from unittest import TestCase

from scripts.documentation_check import anchors, check_links


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs" / "loops" / "history.md"
FOLDED = re.compile(r'(?ms)^<details>\n<summary>[^\n]+</summary>\n\n.*?^</details>\n')


class RoadmapStructureTests(TestCase):
    def test_current_planning_is_bounded_and_precedes_completed_loop_details(self):
        text = ARCHIVE.read_text(encoding='utf-8')
        planning = text.split('## Delivery History\n', 1)[0]
        self.assertLessEqual(len(planning.splitlines()), 160)
        self.assertNotRegex(planning, r'(?m)^### Loop \d+:|^\| Loop \d+:')
        for heading in ('## Product Direction', '## Status At A Glance',
                        '## Production Readiness Path', '## Active Loop',
                        '## Rolling Loop Queue', '## Capability Baseline'):
            self.assertIn(heading, planning)
        self.assertIn('Selection rules:', planning)

    def test_completed_records_are_explicitly_folded_inside_history(self):
        text = ARCHIVE.read_text(encoding='utf-8')
        history = text.split('## Delivery History\n', 1)[1].split('## Release Direction\n', 1)[0]
        disclosures = list(FOLDED.finditer(history))
        self.assertEqual(len(disclosures), 6)
        self.assertEqual(history.count('<details>\n'), 6)
        self.assertEqual(history.count('</details>\n'), 6)
        outside = FOLDED.sub('', history)
        self.assertNotRegex(outside, r'(?m)^### Loop \d+:|^\| Loop \d+:')
        numbers = {int(number) for number in re.findall(r'(?m)^### Loop (\d+):', history)}
        self.assertEqual(numbers, set(range(56, 286)))
        for match in re.finditer(r'(?m)^### Loop \d+:|^\| Loop \d+:', history):
            self.assertTrue(any(section.start() < match.start() < section.end() for section in disclosures))

    def test_preexisting_public_anchors_are_retained(self):
        expected = (ROOT / 'tests/fixtures/roadmap-anchors.txt').read_text(encoding='utf-8')
        inventory = {line for line in expected.splitlines() if line and not line.startswith('#')}
        self.assertEqual(len(inventory), 245)
        current = anchors(ARCHIVE.read_text(encoding='utf-8')) | anchors((ROOT / 'ROADMAP.md').read_text(encoding='utf-8'))
        self.assertLessEqual(inventory, current, 'Existing public roadmap links must remain valid')

    def test_all_root_roadmap_links_resolve(self):
        roadmap = (ROOT / 'ROADMAP.md').read_text(encoding='utf-8')
        self.assertIn('(docs/loops/history.md)', roadmap)
        self.assertLessEqual(len(roadmap.splitlines()), 160)
        self.assertEqual(check_links(ROOT, Path('ROADMAP.md')), [])
        self.assertEqual(check_links(ROOT, ARCHIVE.relative_to(ROOT)), [])

    def test_current_gate_selection_and_policy_are_not_folded_as_history(self):
        text = FOLDED.sub('', ARCHIVE.read_text(encoding='utf-8'))
        self.assertIn('- Current maturity: Self-hosted Beta', text)
        self.assertIn('- Completed delivery loops: 1-285', text)
        self.assertIn('- Active loop: None; Loop 285 is complete', text)
        self.assertIn('**Status:** Directional; Loops 44-285 complete', text)
        self.assertIn('Selection rules:', text)
        for heading in ('## Release Direction', '## Deferred Work', '## Roadmap Rules'):
            self.assertIn(heading, text)
