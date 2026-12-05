import ast
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from scripts import package_smoke


ROOT = Path(__file__).resolve().parents[1]


class SkillHttpActionDocumentationTests(TestCase):
    def test_guides_explain_retention_authority_and_published_journey(self):
        guide = (ROOT / 'docs/skill-http-actions.md').read_text(encoding='utf-8')
        for text in ('skill2workflow: http ', 'metadata', 'explicit `full`',
                     'skill2workflow trigger', 'skill2workflow resume-published',
                     'does not add approval', 'make no HTTP request',
                     'exactly-once', 'skill_http_action_smoke.py'):
            self.assertIn(text, guide)
        for relative in ('README.md', 'docs/README.md', 'docs/authoring.md', 'docs/connectors.md', 'docs/skill-input-boundary.md'):
            self.assertIn('skill-http-actions.md', (ROOT / relative).read_text(encoding='utf-8'))
        self.assertIn('legacy retention defaults', (ROOT / 'docs/workflow-dsl-compatibility.md').read_text(encoding='utf-8'))

    def test_committed_example_and_package_gate_cover_actual_actions(self):
        workflow = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_text(encoding='utf-8'))
        self.assertEqual([node['type'] for node in workflow['nodes'][1:5]], ['human_gate', 'tool_call', 'tool_call', 'step'])
        self.assertEqual(workflow['nodes'][2]['connector']['id'], 'http')
        self.assertEqual(workflow['nodes'][2]['connector']['request']['response_mode'], 'metadata')
        self.assertEqual(workflow['nodes'][3]['connector']['id'], 'http_assert')
        package = (ROOT / 'scripts/package_smoke.py').read_text(encoding='utf-8')
        calls = [node for node in ast.walk(ast.parse(package)) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == '_qualify_installed_runtime_and_trigger_boundaries']
        self.assertTrue(calls, 'package qualification must invoke both HTTP journey gates')
        executable, python, isolated = Path('/installed/skill2workflow'), Path('/installed/python'), Path('/isolated')
        with patch.object(package_smoke, '_qualify_installed_http_assertions', return_value=True) as assertions, \
             patch.object(package_smoke, '_qualify_installed_skill_http_actions', return_value=True) as actions, \
             patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', return_value=True) as trigger, \
             patch.object(package_smoke, '_qualify_installed_http_execution_boundary', return_value=True) as runtime, \
             patch.object(package_smoke, '_qualify_installed_release_preflight', return_value=True) as release:
            self.assertTrue(package_smoke._qualify_installed_runtime_and_trigger_boundaries(ROOT, python, executable, isolated))
        assertions.assert_called_once_with(ROOT, executable, isolated)
        actions.assert_called_once_with(ROOT, executable, isolated)
        trigger.assert_called_once_with(ROOT, python, isolated)
        self.assertCountEqual(runtime.call_args_list, [call(ROOT, python, isolated, 0), call(ROOT, python, isolated, 1)])
        release.assert_called_once_with(ROOT, python, isolated)
        self.assertIn('skill_http_action_smoke.py', package)
