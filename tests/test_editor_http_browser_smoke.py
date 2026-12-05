"""Check the evidence verifier without requiring a browser for unit discovery."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.editor_http_browser_smoke import EXAMPLE, URL, unfinished_http_draft, verify_downloads
from skill2workflow.visualizer import workflow_to_litegraph


class EditorBrowserEvidenceTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        path = Path(__file__).resolve().parents[1] / 'examples' / 'workflows' / EXAMPLE
        self.original = unfinished_http_draft(json.loads(path.read_text(encoding='utf-8')))
        corrected = copy.deepcopy(self.original)
        action = next(n for n in corrected['nodes'] if n.get('connector', {}).get('id') == 'http')
        action['connector']['request']['url'] = URL
        for phase, dsl in [('original', self.original), ('corrected', corrected)]:
            self.save(phase + '.dsl.json', dsl)
            self.save(phase + '.graph.json', workflow_to_litegraph(dsl))

    def save(self, name, value):
        (self.directory / name).write_text(json.dumps(value), encoding='utf-8')

    def test_requires_both_pairs_and_the_exact_change(self):
        verify_downloads(self.directory, self.original)
        self.save('corrected.dsl.json', self.original)
        with self.assertRaisesRegex(RuntimeError, 'corrected Save DSL'):
            verify_downloads(self.directory, self.original)

    def test_does_not_accept_boolean_in_place_of_integer(self):
        changed = copy.deepcopy(self.original)
        retry = next(n['retry'] for n in changed['nodes'] if n.get('retry', {}).get('max_attempts') == 0)
        retry['max_attempts'] = False
        self.assertEqual(changed, self.original)  # Plain Python equality would miss this regression.
        self.save('original.dsl.json', changed)
        with self.assertRaisesRegex(RuntimeError, 'original Save DSL'):
            verify_downloads(self.directory, self.original)

    def test_graph_binding_and_embedded_source_are_independently_verified(self):
        path = self.directory / 'corrected.graph.json'
        graph = json.loads(path.read_text(encoding='utf-8'))
        for component in ('embedded DSL', 'graph write-back'):
            with self.subTest(component=component):
                changed = copy.deepcopy(graph)
                if component == 'embedded DSL':
                    changed['extra']['source_workflow'] = self.original
                else:
                    http = next(n['properties']['connector'] for n in changed['nodes']
                                if (n['properties'].get('connector') or {}).get('id') == 'http')
                    http['request']['url'] = 'https://example.invalid/different'
                self.save(path.name, changed)
                with self.assertRaisesRegex(RuntimeError, 'corrected ' + component):
                    verify_downloads(self.directory, self.original)
