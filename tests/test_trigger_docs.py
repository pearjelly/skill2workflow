import json
from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class TriggerDocumentationTests(TestCase):
    def test_one_shot_guide_explains_key_validation_and_storage_semantics(self):
        guide = (ROOT / 'docs/triggers.md').read_text(encoding='utf-8')
        self.assertIn('102 ASCII bytes', guide)
        self.assertIn('validates the effective trigger key before saving', guide)
        self.assertIn('Existing invalid definitions remain readable', guide)
        self.assertIn('SQLite enforces', guide)
        self.assertIn('JSON storage records', guide)

    def test_one_shot_guide_explains_post_trigger_save_failure(self):
        guide = (ROOT / 'docs/triggers.md').read_text(encoding='utf-8')
        for phrase in ('saving the one-shot schedule status fails', 'completed idempotency receipt',
                       'unresolved or conflicting claim', 'With JSON storage',
                       'external actions again', 'provider evidence'):
            self.assertIn(phrase, guide)

    def test_trigger_guide_publishes_durable_idempotency_boundary(self):
        guide = (ROOT / "docs" / "triggers.md").read_text(encoding="utf-8")
        roadmap = (ROOT / "docs/loops/history.md").read_text(encoding="utf-8")
        _readme = (ROOT / "README.md").read_text(encoding="utf-8")

        for phrase in (
            "Durable Trigger Idempotency",
            "128 UTF-8 bytes",
            "request fingerprint",
            "completed identical request",
            "HTTP `409`",
            "unresolved outcome",
            "stores trigger input values, credentials",
            "backup and restore",
            "evaluation remains metadata-only",
            "1 MiB (1,048,576 bytes)",
            "idempotency fingerprint",
            "Stable Workflow Version Aliases",
            "workflow_promoted",
            "requested alias",
            "five-second socket deadline",
            "HTTP `408`",
            "request timed out",
            "request body incomplete",
            "fixed 2 MiB UTF-8 envelope",
            "growth-raced files fail closed",
        ):
            self.assertIn(phrase, guide)
        self.assertIn("Loop 62: Durable SQLite Trigger Idempotency", roadmap)
        assert_guide_reachable(self, 'docs/triggers.md#durable-trigger-idempotency')
        assert_guide_reachable(self, 'docs/triggers.md#stable-workflow-version-aliases')

    def test_trigger_ledger_is_not_a_payload_store(self):
        schema = json.loads(
            (ROOT / "schemas" / "state-layout-marker-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["properties"]["state_layout_version"]["const"],
            "skill2workflow-sqlite-layout-0.1.0",
        )
        source = (ROOT / "src" / "skill2workflow" / "storage.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("trigger_idempotency", source)
        self.assertIn("request_fingerprint", source)
        self.assertIn("response_json", source)
        self.assertNotIn("input_json", source)

    def test_trigger_input_limit_is_published_as_a_stable_runtime_boundary(self):
        stability = (ROOT / "docs" / "stability.md").read_text(encoding="utf-8")
        source = (ROOT / "src" / "skill2workflow" / "triggers.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("Shared 1 MiB canonical UTF-8 JSON-object trigger-input limit", stability)
        self.assertIn("MAX_TRIGGER_INPUT_BYTES = 1024 * 1024", source)
