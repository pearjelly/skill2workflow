"""Check published command examples against the actual CLI and HTTP inventory."""
import re
import shlex
from pathlib import Path
from unittest import TestCase

from skill2workflow.cli import _command_parser
from skill2workflow.service import _request_route


ROOT = Path(__file__).resolve().parents[1]


class DocumentedCommandsTests(TestCase):
    def test_reference_examples_parse_with_the_installed_command_grammar(self):
        text = (ROOT / "docs/reference.md").read_text()
        commands = re.findall(r"`(?:PYTHONPATH=src python3 -m skill2workflow.cli |skill2workflow )([^`]+)`", text)
        self.assertTrue(commands)
        for command in commands:
            with self.subTest(command=command):
                _command_parser().parse_args(shlex.split(command))

    def test_documented_http_methods_and_paths_are_registered(self):
        text = (ROOT / "docs/api-reference.md").read_text()
        examples = re.findall(r"^(GET|POST|PUT|PATCH|DELETE) (/[^\s?]+)", text, re.MULTILINE)
        self.assertTrue(examples)
        for method, template in examples:
            path = re.sub(r"[<{][^>}]+[>}]", "example", template)
            with self.subTest(method=method, path=path):
                self.assertNotEqual(_request_route(method, path), "unknown")
