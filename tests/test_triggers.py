import json
from unittest import TestCase

from skill2workflow.triggers import (
    MAX_IDEMPOTENCY_KEY_BYTES,
    MAX_TRIGGER_INPUT_BYTES,
    normalize_trigger_request,
    trigger_request_fingerprint,
    trigger_audit_fields,
    trigger_response,
    trigger_run_context,
)


class TriggerTests(TestCase):
    def test_trigger_rejects_unencodable_input_and_metadata_without_disclosure(self):
        base = {'workflow_id': 'workflow_control', 'version': '1.0.0'}
        for field in ('workflow_id', 'version', 'source', 'trigger_id', 'idempotency_key'):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, '^' + field + ' must be valid UTF-8$') as error:
                    normalize_trigger_request(dict(base, **{field: 'private-value-canary\ud800'}))
                self.assertNotIn('private-value-canary', str(error.exception))
        for input_value in ({'value': 'private-value-canary\ud800'},
                            {'private-key-canary\ud800': 'safe'},
                            {'nested': ['private-value-canary\ud800']}):
            with self.subTest(input_type=type(input_value).__name__):
                with self.assertRaisesRegex(ValueError, '^trigger input must be valid UTF-8$') as error:
                    normalize_trigger_request(dict(base, input=input_value))
                self.assertNotIn('private-', str(error.exception))

    def test_trigger_accepts_valid_international_utf8_unchanged(self):
        request = {'workflow_id': 'workflow_control', 'version': '1.0.0',
                   'source': '合作方😀', 'trigger_id': '任务一', 'idempotency_key': 'event-1',
                   'input': {'姓名': '张三😀'}}
        normalized = normalize_trigger_request(request)
        self.assertEqual(normalized['source'], request['source'])
        self.assertEqual(normalized['trigger_id'], request['trigger_id'])
        self.assertEqual(normalized['input'], request['input'])
        self.assertEqual(len(trigger_request_fingerprint(normalized)), 64)

    def test_normalize_trigger_request_accepts_local_envelope(self):
        normalized = normalize_trigger_request(
            {
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "source": "local-test",
                "idempotency_key": "demo-1",
                "input": {
                    "customer_id": "customer_123",
                    "priority": "high",
                },
            }
        )

        self.assertTrue(normalized["trigger_id"].startswith("trigger_"))
        self.assertEqual(normalized["workflow_id"], "workflow_control")
        self.assertEqual(normalized["version"], "1.0.0")
        self.assertEqual(normalized["source"], "local-test")
        self.assertEqual(normalized["idempotency_key"], "demo-1")
        self.assertEqual(normalized["input_keys"], ["customer_id", "priority"])
        self.assertEqual(
            normalized["input"],
            {
                "customer_id": "customer_123",
                "priority": "high",
            },
        )

    def test_normalize_trigger_request_uses_safe_defaults(self):
        normalized = normalize_trigger_request({"workflow_id": "workflow_control", "version": "1.0.0"})

        self.assertEqual(normalized["source"], "local")
        self.assertEqual(normalized["idempotency_key"], "")
        self.assertEqual(normalized["input_keys"], [])

    def test_normalize_trigger_request_rejects_invalid_envelopes(self):
        with self.assertRaisesRegex(ValueError, "workflow_id is required"):
            normalize_trigger_request({"version": "1.0.0"})
        with self.assertRaisesRegex(ValueError, "version is required"):
            normalize_trigger_request({"workflow_id": "workflow_control"})
        with self.assertRaisesRegex(ValueError, "trigger input must be a JSON object"):
            normalize_trigger_request({"workflow_id": "workflow_control", "version": "1.0.0", "input": []})
        with self.assertRaisesRegex(ValueError, "trigger input must be JSON serializable"):
            normalize_trigger_request(
                {
                    "workflow_id": "workflow_control",
                    "version": "1.0.0",
                    "input": {"not_json": object()},
                }
            )
        with self.assertRaisesRegex(ValueError, "idempotency_key"):
            normalize_trigger_request(
                {
                    "workflow_id": "workflow_control",
                    "version": "1.0.0",
                    "idempotency_key": "unsafe key",
                }
            )
        with self.assertRaisesRegex(ValueError, "at most"):
            normalize_trigger_request(
                {
                    "workflow_id": "workflow_control",
                    "version": "1.0.0",
                    "idempotency_key": "a" * (MAX_IDEMPOTENCY_KEY_BYTES + 1),
                }
            )

    def test_normalize_trigger_request_rejects_oversized_input_before_persistence(self):
        with self.assertRaisesRegex(ValueError, "trigger input exceeds"):
            normalize_trigger_request(
                {
                    "workflow_id": "workflow_control",
                    "version": "1.0.0",
                    "input": {"payload": "x" * MAX_TRIGGER_INPUT_BYTES},
                }
            )

    def test_normalize_trigger_input_accepts_exact_canonical_byte_limit(self):
        from skill2workflow.triggers import normalize_trigger_input

        overhead = len(
            json.dumps(
                {"payload": ""},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        accepted = normalize_trigger_input(
            {"payload": "x" * (MAX_TRIGGER_INPUT_BYTES - overhead)}
        )
        encoded = json.dumps(
            accepted,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self.assertEqual(len(encoded), MAX_TRIGGER_INPUT_BYTES)

    def test_trigger_request_fingerprint_is_stable_and_excludes_trigger_id(self):
        first = normalize_trigger_request(
            {
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "trigger_id": "trigger_first",
                "source": "partner",
                "idempotency_key": "event-001",
                "input": {"customer_id": "customer_123", "priority": "high"},
            }
        )
        second = dict(first)
        second["trigger_id"] = "trigger_second"
        self.assertEqual(trigger_request_fingerprint(first), trigger_request_fingerprint(second))
        changed = dict(second)
        changed["input"] = {"customer_id": "customer_456", "priority": "high"}
        self.assertNotEqual(trigger_request_fingerprint(first), trigger_request_fingerprint(changed))

    def test_trigger_request_fingerprint_can_pin_an_alias_idempotency_scope(self):
        first = normalize_trigger_request(
            {
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "source": "partner",
                "idempotency_key": "event-001",
            }
        )
        second = dict(first)
        second["version"] = "2.0.0"
        first["idempotency_version"] = "production"
        second["idempotency_version"] = "production"

        self.assertEqual(trigger_request_fingerprint(first), trigger_request_fingerprint(second))

    def test_trigger_audit_fields_and_response_keep_compact_metadata(self):
        trigger = normalize_trigger_request(
            {
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "source": "local-test",
                "idempotency_key": "demo-1",
                "input": {"customer_id": "customer_123"},
            }
        )
        state = {
            "run_id": "run_123",
            "status": "completed",
            "workflow_id": "workflow_control",
            "workflow_version": "1.0.0",
        }

        self.assertEqual(
            trigger_audit_fields(trigger),
            {
                "trigger_id": trigger["trigger_id"],
                "trigger_source": "local-test",
                "idempotency_key": "demo-1",
                "input_keys": ["customer_id"],
            },
        )
        self.assertNotIn("input", trigger_audit_fields(trigger))
        self.assertNotIn("input", trigger_response(trigger, state))
        self.assertEqual(
            trigger_response(trigger, state),
            {
                "trigger_id": trigger["trigger_id"],
                "workflow_id": "workflow_control",
                "workflow_version": "1.0.0",
                "run_id": "run_123",
                "run_status": "completed",
                "source": "local-test",
                "idempotency_key": "demo-1",
                "input_keys": ["customer_id"],
            },
        )

    def test_trigger_run_context_carries_input_without_audit_leakage(self):
        trigger = normalize_trigger_request(
            {
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "source": "local-test",
                "idempotency_key": "demo-1",
                "input": {
                    "customer_id": "customer_123",
                    "priority": "high",
                },
            }
        )

        context = trigger_run_context(trigger)

        self.assertEqual(
            context,
            {
                "trigger": {
                    "trigger_id": trigger["trigger_id"],
                    "source": "local-test",
                    "idempotency_key": "demo-1",
                    "input_keys": ["customer_id", "priority"],
                },
                "input": {
                    "customer_id": "customer_123",
                    "priority": "high",
                },
            },
        )
        self.assertNotIn("input", trigger_audit_fields(trigger))
