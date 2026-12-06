import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from scripts.export_contracts import recurring_schedule_schemas
from skill2workflow.api.app import create_app
from skill2workflow.domain.requests import NewSchedule, OPERATIONS
from skill2workflow.schedules import RecurringScheduleStore, normalize_recurring_schedule_definition, normalize_schedule_definition
from tests.support.runtime import serving_address
from tests.test_schedules import _schedule_definition
from tests.test_service import AUTH_TOKEN, _patch_json, _post_json, _service_config
from tests.test_cron_schedules import _calendar
from tests.test_recurring_schedules import _recurring_definition


class ScheduleDefinitionContractTests(TestCase):
    def test_persisted_dispatch_fields_keep_each_schedule_versions_coercion_and_validation_order(self):
        for normalize, author, previous, error in (
            (normalize_schedule_definition, _schedule_definition(), "False", "schedule.workflow_id is required"),
            (normalize_recurring_schedule_definition, _recurring_definition(), "", "recurring schedule trigger input must be an object"),
        ):
            with self.subTest(version=author["schema_version"]):
                stored = normalize(author)
                stored["schedule"]["last_run_id"] = False
                stored["schedule"]["last_trigger_id"] = 17
                decoded = normalize(stored, persisted=True)
                self.assertEqual(decoded["schedule"]["last_run_id"], previous)
                self.assertEqual(decoded["schedule"]["last_trigger_id"], "17")
                self.assertEqual(normalize(decoded, persisted=True), decoded)
                stored["schedule"]["workflow_id"] = ""
                stored["trigger"]["input"] = []
                with self.assertRaises(ValueError) as raised:
                    normalize(stored, persisted=True)
                self.assertEqual(str(raised.exception), error)

    def test_published_versions_and_create_request_admit_the_same_author_fields(self):
        for version, valid, changes in (
            ("0.2.0", _recurring_definition(), ({"interval_seconds": True}, {"cron": "*/5 * * * *"})),
            ("0.3.0", _calendar("15 9 * * MON", "Asia/Shanghai", "2099-01-01T00:00:00Z"),
             ({"jitter_seconds": 60}, {"concurrency_policy": "unknown"}, {"interval_seconds": 30})),
        ):
            filename = f"recurring-schedule-{version}.schema.json"
            schema = json.loads((Path(__file__).resolve().parents[1]/"schemas"/filename).read_bytes())
            self.assertEqual(schema, recurring_schedule_schemas()[filename])
            schema = Draft202012Validator(schema)
            for patch in ({}, *changes):
                with self.subTest(version=version, patch=patch):
                    definition = copy.deepcopy(valid)
                    definition["schedule"].update(patch)
                    if not patch:
                        self.assertTrue(schema.is_valid(definition))
                        self.assertEqual(TypeAdapter(NewSchedule).validate_python({"schedule": definition})["schedule"], definition)
                    else:
                        self.assertFalse(schema.is_valid(definition))
                        with self.assertRaises(ValidationError):
                            TypeAdapter(NewSchedule).validate_python({"schedule": definition})
                        with self.assertRaises(ValueError):
                            normalize_recurring_schedule_definition(definition)

    def test_openapi_create_and_replace_publish_both_standalone_versions_with_their_exact_fields(self):
        api = create_app().openapi()
        schemas = api["components"]["schemas"]
        published = recurring_schedule_schemas()
        for method, path in (("post", "/api/v1/recurring-schedules"), ("put", "/api/v1/recurring-schedules/{schedule_id}")):
            body = api["paths"][path][method]["requestBody"]["content"]["application/json"]["schema"]
            definition = body["properties"]["schedule"]
            self.assertEqual(definition["discriminator"]["propertyName"], "schema_version")
            self.assertEqual(len(definition["oneOf"]), 2)
            for version in ("0.2.0", "0.3.0"):
                standalone = published[f"recurring-schedule-{version}.schema.json"]
                pointer = definition["discriminator"]["mapping"][f"skill2workflow-schedule-{version}"]
                model = schemas[pointer.rsplit("/", 1)[1]]
                self.assertEqual(model["allOf"], standalone["allOf"])
                for name in ("schedule", "trigger"):
                    ref = model["properties"][name]["$ref"]
                    self.assertEqual(schemas[ref.rsplit("/", 1)[1]], standalone["properties"][name])

    def test_preserves_legacy_ids_persisted_source_and_explicit_prefix(self):
        definition = _recurring_definition(extra_schedule={"id": "日报", "workflow_id": 19})
        definition["trigger"]["idempotency_key_prefix"] = "by-day"
        saved = normalize_recurring_schedule_definition(definition)
        self.assertEqual((saved["schedule"]["id"], saved["schedule"]["workflow_id"]), ("日报", "19"))
        self.assertEqual(TypeAdapter(NewSchedule).validate_python({"schedule": definition})["schedule"], definition)
        saved["trigger"]["idempotency_key_prefix"] = "旧前缀"
        self.assertEqual(normalize_recurring_schedule_definition(saved, persisted=True), saved)
        with self.assertRaises(ValueError):
            normalize_recurring_schedule_definition(saved)

    def test_cron_validation_uses_original_precedence_and_value_free_messages(self):
        definition = _calendar("not-a-private-cron", "../private-zone", "2099-01-01T00:00:00Z")
        schedule = definition["schedule"]
        schedule.update(jitter_seconds=60, concurrency_policy="private-policy")
        for message, repair in (
            ("schedule.jitter_seconds must be an integer between 0 and 59", {"jitter_seconds": 59}),
            ("schedule.concurrency_policy must be allow, forbid, or replace", {"concurrency_policy": "replace"}),
            ("schedule.timezone must be an IANA time zone", {"timezone": "America/New_York"}),
            ("schedule.cron must be a five-field cron expression", {"cron": "30 1 * * *"}),
        ):
            with self.subTest(message=message), self.assertRaises(ValueError) as raised:
                normalize_recurring_schedule_definition(definition)
            self.assertEqual(str(raised.exception), message)
            schedule.update(repair)
        self.assertEqual(normalize_recurring_schedule_definition(definition)["schedule"]["timezone"], "America/New_York")

    def test_patch_accepts_only_partial_author_fields_and_keeps_repair_variant(self):
        operation = OPERATIONS["recurring_schedule_patch"]
        guard = {"expected_next_run_at": "2099-01-01T00:00:00Z"}
        for changes in ({"schedule": {"enabled": False}}, {"repair_key_prefix": "fixed"}):
            payload = {**guard, **changes}
            self.assertEqual(operation.request.parse(payload, "invalid patch"), payload)
        with self.assertRaises(ValueError):
            operation.request.parse({**guard, "schedule": {"trigger": {"input": {"private": True}}}}, "invalid patch")

    def test_http_guard_conflict_precedes_field_validation_and_rejections_hide_values(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            definition = _recurring_definition(extra_schedule={"starts_at": "2099-01-01T00:00:00Z"})
            saved = store.add(definition)["schedule"]
            edit = store.get_edit_state(saved["id"])
            with serving_address(config) as (host, port):
                base = f"http://{host}:{port}/api/v1/recurring-schedules"
                path = base + "/" + saved["id"]
                patch = {"schedule": {"interval_seconds": "private-value"}, "expected_next_run_at": saved["next_run_at"]}
                self.assertEqual(_patch_json(path, {**patch, "expected_revision": "schedrev_" + "0" * 32}, token=AUTH_TOKEN),
                                 (409, {"error": "recurring schedule revision precondition failed"}))
                self.assertEqual(_patch_json(path, patch, token=AUTH_TOKEN), (400, {"error": "recurring schedule patch rejected"}))
                self.assertEqual(_post_json(base, {"schedule": []}, token=AUTH_TOKEN),
                                 (400, {"error": "recurring schedule create body must contain schedule"}))
                definition["trigger"]["idempotency_key_prefix"] = "private" * 16
                status, body = _post_json(base, {"schedule": definition}, token=AUTH_TOKEN)
                self.assertEqual(status, 400)
                self.assertIn("102 ASCII", body["error"])
                self.assertNotIn("private", body["error"])
            self.assertEqual(store.get_edit_state(saved["id"]), edit)
