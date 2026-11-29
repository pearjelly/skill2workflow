import json
from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class WorkflowExplanationDocumentationTests(TestCase):
    def test_opt_in_execution_notes_explain_recorded_progress_and_placeholder_actions(self):
        guide = (ROOT / 'docs/workflow-explanation.md').read_text(encoding='utf-8')
        examples = (ROOT / 'docs/examples.md').read_text(encoding='utf-8')
        for phrase in ('--execution-notes', 'record progress only', 'human_gate',
                       'unconfigured HTTP', '64 KiB', 'default JSON', 'static'):
            self.assertIn(phrase, guide)
        for phrase in ('control-shape fixtures', 'does not execute shell',
                       'text-only verification', 'unconfigured HTTP',
                       'quickstart', '--execution-notes'):
            self.assertIn(phrase, examples)

    def test_text_control_escaping_is_documented_as_presentation_only(self):
        guide = (ROOT / 'docs/workflow-explanation.md').read_text(encoding='utf-8')
        compatibility = (ROOT / 'docs/workflow-dsl-compatibility.md').read_text(encoding='utf-8')
        for phrase in ('terminal control', 'direction-formatting', 'visible escapes',
                       'ordinary Unicode', 'JSON', 'not a redaction'):
            self.assertIn(phrase, guide)
        self.assertIn('explain --format text', compatibility)
        self.assertIn('JSON', compatibility)

    def test_fixed_schema_and_public_surfaces_are_linked(self):
        schema = json.loads(
            (ROOT / "schemas" / "workflow-explanation-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        guide = (ROOT / "docs" / "workflow-explanation.md").read_text(encoding="utf-8")
        service = (ROOT / "docs" / "service.md").read_text(encoding="utf-8")
        stability = (ROOT / "docs" / "stability.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cli = (ROOT / "src" / "skill2workflow" / "cli.py").read_text(encoding="utf-8")
        package_smoke = (ROOT / "scripts" / "package_smoke.py").read_text(encoding="utf-8")

        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-explanation-0.1.0.json",
        )
        assert_guide_reachable(self, 'docs/workflow-explanation.md')
        for content in (guide, service, stability):
            self.assertIn("skill2workflow-workflow-explanation-0.1.0", content)
        self.assertIn("GET /api/v1/workflow-explanations", service)
        self.assertIn("service-workflow-explain", guide)
        self.assertIn('"service-workflow-explain"', cli)
        self.assertIn('"service-workflow-explain"', package_smoke)
