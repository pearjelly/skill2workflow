"""Opt-in authoring gate: never replace a candidate with an unrequested fallback."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli, parser
from skill2workflow.example_skills import EXAMPLE_SKILL_NAMES
from tests.test_skill_preflight import invoke


REQUIRE = "--require-ordered-steps"


class RequiredSkillStepsTests(TestCase):
    def test_refusal_leaves_new_and_existing_candidates_alone_in_every_output_mode(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, old, new = root / "private-source.md", root / "old.json", root / "new.json"
            source.write_text("# Private narrative\nDo not copy this private text.\n", encoding="utf-8")
            old.write_bytes(b"previous candidate bytes\n")
            for output in ([], ["-o", new], ["-o", old], ["-o", source]):
                for review in ([], ["--review"]):
                    with self.subTest(output=output, review=review), \
                            patch.object(cli, "compile_ir_to_workflow") as compile_ir, \
                            patch.object(cli, "_write_authoring_json") as write:
                        code, out, err = invoke("compile", source, REQUIRE, *output, *review)
                        self.assertEqual((code, out), (1, ""))
                        self.assertIn("No supported ordered steps", err)
                        self.assertIn("## Checklist", err)
                        self.assertNotIn("private", err.lower())
                        compile_ir.assert_not_called()
                        write.assert_not_called()
            self.assertEqual(old.read_bytes(), b"previous candidate bytes\n")
            self.assertEqual(source.read_text(), "# Private narrative\nDo not copy this private text.\n")
            self.assertEqual(set(root.iterdir()), {source, old})

    def test_error_locates_the_actual_selected_heading_not_a_heading_inside_an_example(self):
        prefix = ("\ufeff---\nname: private-name\n---\n"
                  "```markdown\n## Checklist\n1. Private example\n```\n"
                  "<!--\n## Checklist\n1. Private example\n-->\n")
        cases = (
            ("## Steps\n1. Ask for approval\n\n## Private Verification Checklist\nNo items here.\n",
             "Checklist heading at line 15", "takes precedence"),
            ("  ## sTePs ##\n- Private notes\n  1. Nested item\n",
             "process heading at line 12", "top-level numbered"),
            ("## Workflow notes\n1. Private instructions\n", "## Checklist", "## Steps"),
        )
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "private.md"
            for body, first, second in cases:
                with self.subTest(body=body):
                    source.write_bytes((prefix + body).replace("\n", "\r\n").encode("utf-8"))
                    code, out, err = invoke("compile", source, REQUIRE)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(first, err)
                    self.assertIn(second, err)
                    self.assertNotIn("private", err.lower())

    def test_correcting_shadowed_approval_restores_a_real_wait_from_the_same_candidate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, candidate = root / "SKILL.md", root / "workflow.json"
            steps = "## Steps\n1. Ask for approval\n2. Record result\n"
            source.write_text(steps + "## Verification Checklist\nNo items yet.\n")
            code, raw, err = invoke("compile", source, "-o", candidate, "--review")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(raw)["ordered_step_count"], 0)
            self.assertEqual(invoke("preflight", candidate, "--http-request-checks")[0], 0)
            before = candidate.read_bytes()
            self.assertEqual(invoke("compile", source, REQUIRE, "-o", candidate)[:2], (1, ""))
            self.assertEqual(candidate.read_bytes(), before)
            source.write_text(steps)
            with patch.object(parser, "read_skill_text", wraps=parser.read_skill_text) as read:
                code, raw, err = invoke("compile", source, REQUIRE, "--review", "-o", candidate)
                read.assert_called_once_with(source)
            self.assertEqual((code, err), (0, ""))
            review = json.loads(raw)
            self.assertEqual((review["ordered_step_count"], review["human_gate_count"]), (2, 1))
            self.assertEqual(json.loads(candidate.read_bytes()), json.loads(invoke("compile", source)[1]))
            code, raw, err = invoke("run", candidate, "--state-dir", root / "state", "--storage", "sqlite")
            self.assertEqual((code, err), (0, ""))
            result = json.loads(raw)
            self.assertEqual(result["status"], "waiting")
            self.assertEqual(result["current_node"], "node_001_ask_for_approval")

    def test_accepted_lists_and_authored_fallback_lookalike_keep_normal_output(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "SKILL.md"
            for body in ("## Steps\n1. Review skill guidance\n", "## Workflow\n  2) Record result\n",
                         "## Verification Checklist\n- [x] Record result\n",
                         "## Checklist\n- Record result\n", "## Checklist\n[ ] Record result\n"):
                with self.subTest(body=body):
                    source.write_text(body)
                    for mode in ([], ["--review"]):
                        guarded = invoke("compile", source, REQUIRE, *mode)
                        self.assertEqual(guarded[0], 0)
                        self.assertEqual(guarded, invoke("compile", source, *mode))
            # Authored steps are not necessarily configured HTTP requests.
            source.write_text("## Steps\n1. Run private command\n")
            candidate = Path(tmp) / "candidate.json"
            self.assertEqual(invoke("compile", source, REQUIRE, "-o", candidate), (0, "", ""))
            self.assertEqual(invoke("preflight", candidate, "--http-request-checks")[0], 0)
            self.assertEqual(invoke("compile", source, "--legacy-inference", REQUIRE, "-o", candidate), (0, "", ""))
            self.assertEqual(invoke("preflight", candidate, "--http-request-checks")[0], 1)

    def test_existing_parse_errors_still_take_priority(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "SKILL.md"
            for text in ("## Steps\n```\n", "## Steps\n- Notes <!-- skill2workflow: human_gate -->\n",
                         "## Workflow\n1. Prepare\n## Steps\n2. Record\n",
                         "---\nname: first\nname: second\n---\n"):
                with self.subTest(text=text):
                    source.write_text(text)
                    plain = invoke("compile", source)
                    self.assertEqual(plain[:2], (1, ""))
                    self.assertEqual(invoke("compile", source, REQUIRE), plain)

    def test_every_shipped_skill_keeps_identical_dsl_review_and_file_bytes(self):
        with TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "SKILL.md", Path(tmp) / "workflow.json"
            for name in EXAMPLE_SKILL_NAMES:
                with self.subTest(example=name):
                    code, markdown, err = invoke("example-skill", name)
                    self.assertEqual((code, err), (0, ""))
                    source.write_text(markdown, encoding="utf-8")
                    for mode in ([], ["--review"], ["-o", target], ["-o", target, "--review"]):
                        plain = invoke("compile", source, *mode)
                        self.assertEqual(plain[0], 0)
                        if "-o" in mode:
                            expected = target.read_bytes()
                            target.unlink()
                        self.assertEqual(invoke("compile", source, REQUIRE, *mode), plain)
                        if "-o" in mode:
                            self.assertEqual(target.read_bytes(), expected)
