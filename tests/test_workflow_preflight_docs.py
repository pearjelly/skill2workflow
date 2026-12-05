import ast
import json
from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class WorkflowPreflightDocumentationTests(TestCase):
    def test_request_profile_schema_and_release_scope_are_documented(self):
        from skill2workflow.preflight import HTTP_REQUEST_PREFLIGHT_ISSUES

        schema_path = ROOT / 'schemas' / 'workflow-preflight-0.3.0.schema.json'
        schema = json.loads(schema_path.read_text(encoding='utf-8'))
        properties = schema['properties']
        statuses = properties['http_requests']['items']['properties']['status']['enum']
        self.assertEqual(set(statuses), {'configured', *HTTP_REQUEST_PREFLIGHT_ISSUES})
        mapping_ref, request_issue = properties['issues']['items']['anyOf']
        self.assertEqual(set(request_issue['properties']['code']['enum']),
                         {code for code, _ in HTTP_REQUEST_PREFLIGHT_ISSUES.values()})
        schema_paths = {}
        for condition in request_issue['allOf']:
            codes = condition['if']['properties']['code']
            for code in codes['enum'] if 'enum' in codes else [codes['const']]:
                schema_paths[code] = condition['then']['properties']['path']['const']
        self.assertEqual(schema_paths, {code: list(path) for code, path in HTTP_REQUEST_PREFLIGHT_ISSUES.values()})
        path, fragment = mapping_ref['$ref'].split('#/properties/')
        self.assertEqual(fragment, 'issues/items')
        self.assertTrue(schema_path.with_name(path).is_file())
        guide = (ROOT / 'docs' / 'workflow-preflight.md').read_text(encoding='utf-8')
        release = (ROOT / 'docs' / 'remote-workflow-release.md').read_text(encoding='utf-8')
        self.assertIn(schema_path.name, guide)
        self.assertIn('"report_version": "0.3.0"', guide)
        self.assertIn('workflow-preflight.md#http-request-check', release)

    def test_detailed_remote_preflight_documents_opt_in_and_budget(self):
        guide = (ROOT / 'docs' / 'workflow-preflight.md').read_text(encoding='utf-8')
        compatibility = (ROOT / 'docs' / 'workflow-dsl-compatibility.md').read_text(encoding='utf-8')
        for phrase in ('"report_version": "0.2.0"', '--http-mapping-checks',
                       '16 MiB', 'not a memory or runtime guarantee', 'Older services',
                       'which can include an undeclared input key'):
            self.assertIn(phrase, guide)
        self.assertIn('default 0.1.0 preflight report', compatibility)

    def test_fixed_schema_and_public_surfaces_are_linked(self):
        schema = json.loads(
            (ROOT / "schemas" / "workflow-preflight-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        guide = (ROOT / "docs" / "workflow-preflight.md").read_text(encoding="utf-8")
        service = (ROOT / "docs" / "service.md").read_text(encoding="utf-8")
        stability = (ROOT / "docs" / "stability.md").read_text(encoding="utf-8")
        _readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cli = (ROOT / "src" / "skill2workflow" / "cli.py").read_text(encoding="utf-8")
        package_smoke = (ROOT / "scripts" / "package_smoke.py").read_text(encoding="utf-8")

        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-preflight-0.1.0.schema.json",
        )
        assert_guide_reachable(self, 'docs/workflow-preflight.md')
        for content in (guide, service, stability):
            self.assertIn("skill2workflow-workflow-preflight-0.1.0", content)
        self.assertIn("POST /api/v1/workflow-preflights", service)
        self.assertIn("service-workflow-preflight", guide)
        self.assertIn('"service-workflow-preflight"', cli)
        self.assertIn('"service-workflow-preflight"', package_smoke)
        self.assertIn('1 MiB of', guide)
        self.assertIn('canonical UTF-8 bytes', guide)
        self.assertIn('compact numeric', guide)
        self.assertIn('HTTP 400 `workflow preflight request rejected`', guide)
        functions = {node.name: node for node in ast.parse(package_smoke).body if isinstance(node, ast.FunctionDef)}

        def loaded_names(function):
            return {node.id for node in ast.walk(functions[function])
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}

        self.assertIn('_qualify_installed_authoring_journeys', loaded_names('_run_package_in_workspace'))
        self.assertIn('_qualify_installed_preflight_inputs', loaded_names('_qualify_installed_authoring_journeys'))
        self.assertIn('preflight_input_boundary_smoke.py', package_smoke)
