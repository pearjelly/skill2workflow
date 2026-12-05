"""The authoring CLI must not replace a source with a different file format."""

import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow import cli


ROOT = Path(__file__).resolve().parents[1]


class AuthoringOutputTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.skill = self.root / "SKILL.md"
        self.dsl = self.root / "workflow.json"
        self.graph = self.root / "graph.json"
        self.run = self.root / "run.json"
        for destination, source in (
            (self.skill, "skills/approval-flow/SKILL.md"),
            (self.dsl, "workflows/approval-flow.workflow.json"),
            (self.graph, "workflows/approval-flow.litegraph.json"),
        ):
            destination.write_bytes((ROOT / "examples" / source).read_bytes())
        self.run.write_text('{"status":"waiting","events":[]}', encoding="utf-8")

    def invoke(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([str(arg) for arg in args])
        return code, out.getvalue(), err.getvalue()

    def sources(self):
        return {path.name: path.read_bytes() for path in (self.skill, self.dsl, self.graph, self.run)}

    def conversion_inputs(self):
        return (
            (("compile", self.skill, "--review"), self.skill, "Skill source"),
            (("visualize", self.dsl, "--run-state", self.run), self.dsl, "Workflow DSL input"),
            (("visualize", self.dsl, "--run-state", self.run), self.run, "run-state input"),
            (("write-back", self.dsl, self.graph), self.graph, "LiteGraph input"),
        )

    def assert_refusal(self, args, output, label):
        before = self.sources()
        self.assertEqual(self.invoke(*args, "-o", output),
                         (1, "", f"output would overwrite the {label}; choose a different output file\n"))
        self.assertEqual(self.sources(), before)

    def test_direct_output_to_input_is_refused_without_printing_or_modifying_any_source(self):
        for args, source, label in self.conversion_inputs():
            with self.subTest(source=source.name):
                self.assert_refusal(args, source, label)

    def test_hardlinked_output_names_are_not_separate_files(self):
        for args, source, label in self.conversion_inputs():
            with self.subTest(source=source.name):
                alias = self.root / ("alias-" + source.name)
                os.link(source, alias)
                self.assert_refusal(args, alias, label)
                self.assertTrue(alias.samefile(source))

    def test_symlink_output_to_input_is_left_intact(self):
        for args, source, label in self.conversion_inputs():
            with self.subTest(source=source.name):
                alias = self.root / ("alias-" + source.name)
                try:
                    alias.symlink_to(source)
                except (OSError, NotImplementedError):
                    self.skipTest("filesystem does not support creating symbolic links")
                self.assert_refusal(args, alias, label)
                self.assertTrue(alias.is_symlink())

    def test_distinct_existing_outputs_are_refreshed_in_the_existing_format(self):
        before = self.sources()
        for args in (("compile", self.skill), ("visualize", self.dsl, "--run-state", self.run),
                     ("write-back", self.dsl, self.graph)):
            with self.subTest(command=args[0]):
                code, text, error = self.invoke(*args)
                self.assertEqual((code, error), (0, ""))
                expected = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
                output = self.root / "output.json"
                output.write_text("." * (len(expected) + 20), encoding="utf-8")
                self.assertEqual(self.invoke(*args, "-o", output), (0, "", ""))
                self.assertEqual(output.read_text(encoding="utf-8"), expected)
        self.assertEqual(self.sources(), before)

    def test_in_place_write_back_still_updates_dsl_but_not_its_graph(self):
        graph = json.loads(self.graph.read_bytes())
        graph["nodes"][0]["title"] = "Operator reviewed"
        self.graph.write_text(json.dumps(graph), encoding="utf-8")
        original = self.graph.read_bytes()
        self.assertEqual(self.invoke("write-back", self.dsl, self.graph, "-o", self.dsl), (0, "", ""))
        self.assertEqual(json.loads(self.dsl.read_bytes())["nodes"][0]["title"], "Operator reviewed")
        self.assertEqual(self.graph.read_bytes(), original)
        self.assertEqual(self.invoke("validate", self.dsl), (0, "valid\n", ""))
