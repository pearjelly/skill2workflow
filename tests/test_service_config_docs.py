import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class ServiceConfigDocumentationTests(TestCase):
    def test_generated_tenant_descriptor_is_an_optional_closed_schema_object(self):
        from skill2workflow.service_bootstrap import initialize_service_workspace

        schema = json.loads((ROOT / "schemas/service-config-0.2.0.schema.json").read_text(encoding="utf-8"))
        credentials = schema["properties"]["credentials"]
        field = "lark_tenant_access_token"
        self.assertNotIn(field, credentials["required"])
        self.assertFalse(credentials["additionalProperties"])
        with TemporaryDirectory() as tmp:
            for label, options in (("ordinary", {}), ("derived", {"lark_app_id": "cli_example",
                                      "lark_app_secret_handle": "source_handle"})):
                config = initialize_service_workspace(Path(tmp) / label, port=0, **options)
                actual = json.loads(Path(config["config_file"]).read_bytes())["credentials"]
                self.assertLessEqual(set(actual), set(credentials["properties"]))
                self.assertEqual(field in actual, bool(options))
                if options:
                    descriptor = credentials["properties"][field]
                    self.assertEqual(set(descriptor["type"]), {"object", "null"})
                    self.assertFalse(descriptor["additionalProperties"])
                    self.assertEqual(set(actual[field]), set(descriptor["required"]))
                    self.assertEqual(set(actual[field]), set(descriptor["properties"]))
                    handle = descriptor["properties"]["handle"]
                    self.assertEqual(handle, descriptor["properties"]["app_secret_handle"])
                    self.assertEqual(schema["$defs"][handle["$ref"].split("/")[-1]]["maxLength"], 128)
                    self.assertEqual(descriptor["properties"]["app_id"]["maxLength"], 256)

    def test_service_config_boundary_documents_the_startup_contract(self):
        guide = (ROOT / "docs" / "service-config-boundary.md").read_text(
            encoding="utf-8"
        )

        for phrase in (
            "65,536",
            "64 KiB",
            "regular,\nnon-symlink",
            "device/inode",
            "growth race",
            "0600",
            "does not provide encrypted configuration",
            "runtime.http_allowed_origins",
            "before credential resolution or network access",
        ):
            self.assertIn(phrase, guide)

    def test_descriptor_field_patterns_exclude_controls_without_restricting_unicode_app_ids(self):
        schema = json.loads((ROOT / "schemas/service-config-0.2.0.schema.json").read_bytes())
        handle = schema["$defs"]["credentialHandle"]
        self.assertEqual((handle["type"], handle["minLength"], handle["maxLength"]), ("string", 1, 128))
        for name, valid in (("A", True), ("source.v2-1_test", True), ("2name", False),
                            ("a\n", False), ("a/b", False), ("a雪", False)):
            with self.subTest(name=name):
                self.assertEqual(bool(re.search(handle["pattern"], name)) and
                                 not re.search(handle["not"]["pattern"], name), valid)
        app_id = schema["properties"]["credentials"]["properties"]["lark_tenant_access_token"]["properties"]["app_id"]
        self.assertEqual((app_id["type"], app_id["minLength"], app_id["maxLength"]), ("string", 1, 256))
        self.assertNotRegex("示例-app", app_id["not"]["pattern"])
        for invalid in ("\r", "\n", "\x00"):
            self.assertRegex("id" + invalid, app_id["not"]["pattern"])

    def test_schema_documents_optional_http_origin_upper_bound(self):
        schema = json.loads(
            (ROOT / "schemas" / "service-config-0.2.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        policy = schema["properties"]["runtime"]["properties"]["http_allowed_origins"]
        self.assertEqual(policy["type"], "array")
        self.assertEqual(policy["maxItems"], 32)
        self.assertTrue(policy["uniqueItems"])
