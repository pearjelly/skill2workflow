import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.parser import MAX_SKILL_FILE_BYTES, parse_skill_file, parse_skill_text
from tests.support.file_races import mutate_on_open


class ParserTests(TestCase):
    def test_adjacent_multiline_comments_keep_their_context_and_latest_source_line(self):
        from skill2workflow.frontmatter import SkillCommentError

        for prefix, description in (
            ("", "SKILL.md standalone comment must not share a line with visible text or declarations"),
            ("- ", "SKILL.md list comment closing line must not contain visible text"),
            ("- Prepare ", "SKILL.md inline comment closing line must not contain visible text or declarations"),
        ):
            with self.subTest(prefix=prefix):
                source = "## Checklist\n" + prefix + "<!-- first\n--> <!-- second\n"
                for tail, code, line, message in (
                    ("", "unclosed_html_comment", 3, "Unclosed SKILL.md HTML comment"),
                    ("--> visible\n", "ambiguous_html_comment", 4, description),
                ):
                    with self.assertRaises(SkillCommentError) as error:
                        parse_skill_text(source + tail)
                    problem = error.exception
                    self.assertEqual((problem.code, problem.line, str(problem)), (code, line, message))

    def test_commonmark_setext_process_and_indented_code_preserve_source_lines(self):
        source = ("---\nname: review\n---\nSteps\n-----\n"
                  "1. Review <!-- skill2workflow: human_gate -->\n2. Complete\n")
        ir = parse_skill_text(source, require_ordered_steps=True)
        self.assertEqual([(s["line"], s["title"]) for s in ir["ordered_step_details"]], [(6, "Review"), (7, "Complete")])
        sample = ("## Checklist\n\n    1. Example <!-- skill2workflow: human_gate -->\n"
                  "    2. Run private command\n\n1. Record result\n")
        ir = parse_skill_text(sample, require_ordered_steps=True)
        self.assertEqual(ir["ordered_steps"], ["Record result"])
        self.assertEqual(ir["human_gates"], [])
        self.assertEqual(ir["tool_hints"], [])

    def test_literal_html_example_is_inert_while_explicit_steps_below_it_still_compile(self):
        source = ("## Checklist\n<pre>\n1. Run private example <!-- skill2workflow: human_gate -->\n"
                  "</pre>\n\n1. Review the actual request\n")
        ir = parse_skill_text(source, require_ordered_steps=True)
        self.assertEqual(ir["ordered_steps"], ["Review the actual request"])
        self.assertNotIn("private example", str(ir["human_gates"] + ir["tool_hints"]))

    def test_utf8_signature_preserves_workflow_identity_and_source_lines(self):
        from skill2workflow.compiler import compile_ir_to_workflow
        from skill2workflow.parser import read_skill_text
        source = ('---\r\nname: dispatch-review\r\ndescription: "保留\ufeff正文"\r\n---\r\n'
                  '## Steps\r\n1. Ask for approval\r\n2. Record\ufeff result\r\n')
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_bytes(source.encode("utf-8"))
            plain = parse_skill_file(path)
            marked = "\ufeff" + source
            path.write_bytes(marked.encode("utf-8"))
            self.assertEqual(read_skill_text(path), marked)
            self.assertEqual(parse_skill_file(path), plain)
            self.assertEqual(parse_skill_text(marked, source_path=str(path)), plain)
            workflow = compile_ir_to_workflow(plain)
            self.assertEqual(workflow["workflow"]["id"], "workflow_dispatch_review")
            self.assertEqual(workflow["workflow"]["description"], "保留\ufeff正文")
            self.assertEqual([s["line"] for s in plain["ordered_step_details"]], [6, 7])
            self.assertIn("Record\ufeff result", plain["ordered_steps"][-1])
        body = "1. Start\n2. Finish\n"
        self.assertEqual(parse_skill_text("\ufeff" + body), parse_skill_text(body))

    def test_utf8_signature_counts_towards_limit_and_double_signature_is_refused(self):
        source = "\ufeff---\nname: reviewed\n---\n## Steps\n1. Review\n"
        size = len(source.encode("utf-8"))
        with patch("skill2workflow.parser.MAX_SKILL_FILE_BYTES", size):
            self.assertEqual(parse_skill_text(source)["metadata"]["name"], "reviewed")
            with self.assertRaisesRegex(ValueError, f"SKILL.md exceeds {size} bytes"):
                parse_skill_text(source + "a")
        with self.assertRaisesRegex(ValueError, "^SKILL.md has multiple leading UTF-8 byte order marks"):
            parse_skill_text("\ufeff" + source)

    def test_inline_html_comments_do_not_create_steps_or_guidance(self):
        from skill2workflow.compiler import compile_ir_to_workflow
        text = ('---\nname: reviewed\n---\n## Steps\n'
                '1. Prepare <!-- private-comment approve --> materials\n'
                '2. Deliver <!-- archived\n'
                '3. private-hidden-canary approve user\n'
                '<HARD-GATE>private-gate-canary</HARD-GATE>\n-->\n'
                '3. Approve <!-- note --> <!-- skill2workflow: human_gate -->\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare  materials', 'Deliver', 'Approve'])
        self.assertEqual([item['line'] for item in ir['ordered_step_details']], [5, 6, 10])
        self.assertEqual(ir['ordered_step_details'][2]['node_type'], 'human_gate')
        self.assertEqual(ir['hard_gates'], [])
        self.assertNotIn('private-', str(compile_ir_to_workflow(ir)))

    def test_inline_comment_syntax_in_code_spans_and_escaped_text_is_literal(self):
        text = ('## Steps\n1. Explain `<!-- example -->`\n'
                '2. Explain ``<!-- longer ` example -->``\n'
                '3. Explain \\<!-- literal -->\n'
                '4. Show `<!-- code -->` <!-- private-hidden --> result\n5. Done\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Explain `<!-- example -->`',
                         'Explain ``<!-- longer ` example -->``',
                         'Explain \\<!-- literal -->', 'Show `<!-- code -->`  result', 'Done'])

    def test_escaped_backticks_do_not_turn_real_comments_into_code(self):
        from skill2workflow.compiler import compile_ir_to_workflow
        text = ('## Steps\n1. Prepare \\`<!-- private-hidden approve -->\\` now\n'
                '2. Deliver\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare \\`\\` now', 'Deliver'])
        self.assertNotIn('private-', str(compile_ir_to_workflow(ir)))

    def test_unclosed_or_ambiguous_inline_comments_are_refused_without_source(self):
        for suffix in ('', '--> private-visible-canary\n'):
            text = '## Steps\n1. Prepare <!-- private-hidden-canary\n' + suffix
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValueError) as error:
                    parse_skill_text(text)
                self.assertNotIn('private-', str(error.exception))

    def test_inline_comment_scanning_keeps_http_annotations_and_uses_linear_storage(self):
        comment = '<!-- x -->' * 10000
        text = ('## Steps\n1. Send ' + comment + ' <!-- skill2workflow: http '
                '{"request":{"url":"https://example.invalid/"}} -->\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Send'])
        self.assertEqual(ir['ordered_step_details'][0]['connector']['id'], 'http')


    def test_list_prefixed_html_comments_are_not_steps_or_guidance(self):
        from skill2workflow.compiler import compile_ir_to_workflow
        for marker in ('- ', '* ', '+ ', '1. ', '2) ', '- [ ] ', '[x] ', '    - '):
            text = ('---\nname: reviewed\n---\n## Checklist\n'
                    '- Prepare\n' + marker + '<!-- archived\n'
                    '- private-hidden-canary approve\n'
                    '<HARD-GATE>private-gate-canary</HARD-GATE>\n'
                    '<!-- skill2workflow: input_schema {"type":"object"}\n'
                    '-->\n- Deliver\n')
            with self.subTest(marker=marker):
                ir = parse_skill_text(text)
                self.assertEqual(ir['ordered_steps'], ['Prepare', 'Deliver'])
                self.assertEqual([item['line'] for item in ir['ordered_step_details']], [5, 11])
                self.assertEqual(ir['human_gates'], [])
                self.assertEqual(ir['hard_gates'], [])
                self.assertNotIn('input_schema', ir)
                self.assertNotIn('private-', str(compile_ir_to_workflow(ir)))

    def test_list_comment_prefix_preserves_visible_steps_and_annotations(self):
        text = ('## Checklist\n- <!-- archived --> <!-- second --> Prepare\n'
                '- <!-- note --> Approve <!-- skill2workflow: human_gate -->\n'
                '- <!-- hidden -->\n- Deliver\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare', 'Approve', 'Deliver'])
        self.assertEqual([item['line'] for item in ir['ordered_step_details']], [2, 3, 5])
        self.assertEqual(ir['ordered_step_details'][1]['node_type'], 'human_gate')
        with self.assertRaisesRegex(ValueError, 'Invalid Skill step annotation'):
            parse_skill_text('## Checklist\n- <!-- note --> <!-- skill2workflow: human_gate -->\n')

    def test_list_comment_ambiguous_or_unclosed_blocks_fail_without_source(self):
        cases = ('## Checklist\n- <!-- private-canary\n- Hidden\n',
                 '## Checklist\n- <!-- private-canary\n--> Visible\n')
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as error:
                    parse_skill_text(text)
                self.assertNotIn('private-canary', str(error.exception))

    def test_list_comments_in_numbered_process_and_fenced_examples(self):
        text = ('## Steps\n1. Prepare\n2. <!-- hidden\n'
                '3. private-hidden-canary approve\n-->\n'
                '2. <!-- note --> Deliver <!-- skill2workflow: http '
                '{"request":{"url":"https://example.invalid/tasks"}} -->\n'
                '3. <!-- example --> ```text\n'
                '4. private-fenced-canary\n   ```\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare', 'Deliver'])
        self.assertEqual([item['line'] for item in ir['ordered_step_details']], [2, 6])
        self.assertEqual(ir['ordered_step_details'][1]['connector']['id'], 'http')
        self.assertEqual(ir['human_gates'], [])

    def test_standalone_html_comment_blocks_do_not_create_workflow_steps_or_hints(self):
        from skill2workflow.compiler import compile_ir_to_workflow
        text = ('---\nname: comment-test\ndescription: Real work\n---\n'
                '## Steps\n1. Prepare\n<!-- hidden sample\n'
                '2. private-comment-canary approve user\n'
                '<HARD-GATE>private-hard-gate-canary</HARD-GATE>\n'
                '```json\n<!-- skill2workflow: input_schema {"type":"object"}\n'
                '## Workflow\n1. private-phantom-step\n-->\n'
                '2. Deliver\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare', 'Deliver'])
        self.assertEqual([item['line'] for item in ir['ordered_step_details']], [6, 15])
        self.assertEqual(ir['human_gates'], [])
        self.assertEqual(ir['hard_gates'], [])
        self.assertNotIn('input_schema', ir)
        workflow = compile_ir_to_workflow(ir)
        self.assertEqual([node['title'] for node in workflow['nodes'] if node['type'] == 'step'], ['Prepare', 'Deliver'])
        self.assertNotIn('private-', str(workflow))

    def test_standalone_comments_do_not_hide_live_annotations_or_fenced_examples(self):
        text = ('---\nname: reviewed\n---\n## Steps\n'
                '<!-- internal note -->\n'
                '1. Approve <!-- skill2workflow: human_gate -->\n'
                '```markdown\n<!-- example comment without close\n```\n'
                '2. Deliver\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Approve', 'Deliver'])
        self.assertEqual(ir['ordered_step_details'][0]['node_type'], 'human_gate')
        self.assertEqual([step['line'] for step in ir['ordered_step_details']], [6, 10])

    def test_hidden_checklist_heading_does_not_override_visible_workflow(self):
        text = ('---\nname: reviewed\n---\n## Workflow\n1. Prepare\n'
                '<!-- archived\n## Checklist\n- private-hidden-canary\n-->\n'
                '2. Deliver\n')
        ir = parse_skill_text(text)
        self.assertEqual(ir['ordered_steps'], ['Prepare', 'Deliver'])
        self.assertEqual([step['line'] for step in ir['ordered_step_details']], [5, 10])

    def test_adjacent_standalone_comments_cannot_expose_later_hidden_steps(self):
        for start in ('<!-- first --> <!-- second\n', '<!-- first\n--> <!-- second\n'):
            text = '---\nname: reviewed\n---\n## Steps\n1. Prepare\n' + start + '2. private-hidden-canary\n-->\n2. Deliver\n'
            with self.subTest(start=start):
                ir = parse_skill_text(text)
                self.assertEqual(ir['ordered_steps'], ['Prepare', 'Deliver'])

    def test_standalone_comment_never_silently_discards_following_text_or_declarations(self):
        cases = (
            '<!-- private-hidden --> 2. Deliver',
            '<!-- private-hidden --> visible <!-- later -->',
            '<!-- private-hidden --> <!-- skill2workflow: workflow_version 1.0.0 -->',
            '<!-- private-hidden --> <!-- skill2workflow: input_schema {"type":"object"} -->',
            '<!-- private-hidden\n--> 2. Deliver',
            '<!-- private-hidden\n--> <!-- skill2workflow: workflow_version 1.0.0 -->',
            '<!-- private-hidden --> <!-- next\n--> visible',
        )
        for comment in cases:
            with self.subTest(comment=comment):
                with self.assertRaises(ValueError) as error:
                    parse_skill_text('## Steps\n1. Prepare\n' + comment + '\n2. Finish\n')
                self.assertEqual(str(error.exception),
                                 'SKILL.md standalone comment must not share a line with visible text or declarations')
                self.assertNotIn('private-hidden', str(error.exception))

    def test_standalone_comment_rules_allow_adjacent_comments_and_separate_declarations(self):
        ir = parse_skill_text('<!-- one --> <!-- two -->\n'
                              '<!-- skill2workflow: workflow_version 1.0.0 -->\n'
                              '## Steps\n1. Prepare\n')
        self.assertEqual(ir['workflow_version'], '1.0.0')
        self.assertEqual(ir['ordered_steps'], ['Prepare'])

    def test_unclosed_standalone_html_comment_is_refused_without_source_content(self):
        text = '---\nname: reviewed\n---\n## Steps\n1. Prepare\n<!-- private-comment-canary\n2. Submit\n'
        with self.assertRaises(ValueError) as error:
            parse_skill_text(text)
        self.assertEqual(str(error.exception), 'Unclosed SKILL.md HTML comment')
        self.assertNotIn('private-comment-canary', str(error.exception))

    def test_skill_path_swapped_to_fifo_does_not_block_reader(self):
        if not hasattr(os, 'mkfifo') or not hasattr(os, 'O_NONBLOCK'):
            self.skipTest('requires POSIX FIFO and nonblocking open')
        import skill2workflow.parser as parser_module
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'SKILL.md'
            path.write_text('# Original Skill\n', encoding='utf-8')
            package_root = str(Path(parser_module.__file__).resolve().parent.parent)
            script = '''
import os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from skill2workflow.parser import parse_skill_file
path = Path(sys.argv[2])
real_open = os.open
def replace_with_fifo(candidate, flags, *args, **kwargs):
    if Path(candidate) == path:
        path.unlink()
        os.mkfifo(path, 0o600)
    return real_open(candidate, flags, *args, **kwargs)
with patch('os.open', side_effect=replace_with_fifo):
    try:
        parse_skill_file(path)
    except ValueError as error:
        print(str(error))
    else:
        raise SystemExit(2)
'''
            try:
                result = subprocess.run([sys.executable, '-I', '-c', script, package_root, str(path)],
                                        capture_output=True, text=True, timeout=5)
            except subprocess.TimeoutExpired:
                self.fail('Skill reader blocked after the checked file was replaced with a FIFO')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('SKILL.md changed while being read', result.stdout)
            self.assertNotIn(tmp, result.stdout + result.stderr)

    def test_skill_cli_entries_reject_a_swapped_fifo_without_output_or_workspace(self):
        if not hasattr(os, 'mkfifo') or not hasattr(os, 'O_NONBLOCK'):
            self.skipTest('requires POSIX FIFO and nonblocking open')
        import skill2workflow.parser as parser_module
        package_root = str(Path(parser_module.__file__).resolve().parent.parent)
        script = '''
import os, sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
path, workspace, command = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
real_open = os.open
def replace_with_fifo(candidate, flags, *args, **kwargs):
    if Path(candidate) == path:
        path.unlink()
        os.mkfifo(path, 0o600)
    return real_open(candidate, flags, *args, **kwargs)
args = ([command, str(path)] if command in ('parse', 'compile') else
        ['quickstart', '--root', str(workspace), '--skill', str(path), '--dry-run'])
out, err = StringIO(), StringIO()
with patch('os.open', side_effect=replace_with_fifo), redirect_stdout(out), redirect_stderr(err):
    status = main(args)
if status != 1 or out.getvalue() or err.getvalue() != 'SKILL.md changed while being read\\n' or workspace.exists():
    raise SystemExit(2)
'''
        for command in ('parse', 'compile', 'quickstart'):
            with self.subTest(command=command), TemporaryDirectory() as tmp:
                path, workspace = Path(tmp) / 'SKILL.md', Path(tmp) / 'workspace'
                path.write_text('# Original Skill\n', encoding='utf-8')
                try:
                    result = subprocess.run([sys.executable, '-I', '-c', script, package_root, str(path),
                                             str(workspace), command], capture_output=True, text=True, timeout=5)
                except subprocess.TimeoutExpired:
                    self.fail(command + ' blocked on a swapped FIFO')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertFalse(workspace.exists())

    def test_parse_bounded_skill_text_uses_an_explicit_non_path_source(self):
        ir = parse_skill_text(
            "---\nname: local-preview\n---\n\n## Checklist\n\n1. Review draft\n",
            source_path="SKILL.md",
        )

        self.assertEqual(ir["metadata"]["name"], "local-preview")
        self.assertEqual(ir["source_path"], "SKILL.md")
        self.assertEqual(ir["ordered_steps"], ["Review draft"])

    def test_parse_skill_text_rejects_non_string_and_oversized_values(self):
        with self.assertRaisesRegex(ValueError, "text must be a string"):
            parse_skill_text(None)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "must be valid UTF-8"):
            parse_skill_text("\ud800")
        with self.assertRaisesRegex(ValueError, f"SKILL.md exceeds {MAX_SKILL_FILE_BYTES} bytes"):
            parse_skill_text("x" * (MAX_SKILL_FILE_BYTES + 1))

    def test_parse_rejects_oversized_skill_before_opening(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_bytes(b"# skill\n" + b"x" * MAX_SKILL_FILE_BYTES)

            with patch("os.open") as open_file:
                with self.assertRaisesRegex(
                    ValueError,
                    f"SKILL.md exceeds {MAX_SKILL_FILE_BYTES} bytes",
                ):
                    parse_skill_file(path)

            open_file.assert_not_called()

    def test_parse_rejects_symlink_and_path_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "SKILL.md"
            outside = root / "outside.md"
            outside.write_text("# outside", encoding="utf-8")
            path.symlink_to(outside)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                parse_skill_file(path)

            path.unlink()
            path.write_text("# first", encoding="utf-8")
            replacement = root / "replacement.md"
            replacement.write_text("# replacement", encoding="utf-8")
            with mutate_on_open(path, lambda: replacement.replace(path)):
                with self.assertRaisesRegex(ValueError, "changed while being read"):
                    parse_skill_file(path)

    def test_parse_rejects_read_growth_past_bound(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text("# skill", encoding="utf-8")

            with patch(
                "os.read",
                return_value=b"x" * (MAX_SKILL_FILE_BYTES + 1),
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    f"SKILL.md exceeds {MAX_SKILL_FILE_BYTES} bytes",
                ):
                    parse_skill_file(path)

    def test_parse_standard_skill_into_ir(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: approval-flow
                    description: Convert approval work into a controlled workflow.
                    ---

                    <HARD-GATE>
                    Do NOT publish until the user approves the draft.
                    </HARD-GATE>

                    ## Checklist

                    1. Explore project context
                    2. Draft workflow
                    3. Ask user for approval
                    4. Publish workflow
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(ir["metadata"]["name"], "approval-flow")
        self.assertEqual(
            ir["metadata"]["description"],
            "Convert approval work into a controlled workflow.",
        )
        self.assertEqual(
            ir["hard_gates"],
            ["Do NOT publish until the user approves the draft."],
        )
        self.assertEqual(
            ir["ordered_steps"],
            [
                "Explore project context",
                "Draft workflow",
                "Ask user for approval",
                "Publish workflow",
            ],
        )
        self.assertEqual(
            ir["ordered_step_details"][0],
            {
                "title": "Explore project context",
                "detail": "",
                "line": 12,
                "section": "Checklist",
            },
        )
        self.assertNotIn("## Checklist", ir["verification_rules"])
        self.assertNotIn("# Approval Flow Skill", ir["human_gates"])

    def test_repeated_checklists_keep_source_order_and_guidance_scopes(self):
        text = (
            "## Checklist\n1. Draft the report\n"
            "## Verification\n- Verify completion and ask user for approval\n"
            "## Release checklist\n- Request manual approval\n"
            "## Checklist\n3. Use HTTP to publish\n"
            "## Workflow\n1. Unused numbered fallback\n"
        )
        ir = parse_skill_text(text, require_ordered_steps=True)
        self.assertEqual([(step["line"], step["section"]) for step in ir["ordered_step_details"]],
                         [(2, "Checklist"), (6, "Release checklist"), (8, "Checklist")])
        self.assertEqual(ir["sections"]["Checklist"], "1. Draft the report\n3. Use HTTP to publish")
        self.assertEqual(ir["human_gates"], ["- Request manual approval"])
        self.assertEqual(ir["verification_rules"], ["- Verify completion and ask user for approval"])

    def test_parse_checkbox_checklist_without_checkbox_marker(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: tdd
                    description: Test-first workflow.
                    ---

                    ## Verification Checklist

                    - [ ] Every new function has a test
                    - [x] Watched each test fail before implementing
                    - [ ] All tests pass
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(
            ir["ordered_steps"],
            [
                "Every new function has a test",
                "Watched each test fail before implementing",
                "All tests pass",
            ],
        )

    def test_parse_checklist_step_details_from_bold_title_and_dash_detail(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: brainstorming
                    description: Design workflow.
                    ---

                    ## Checklist

                    1. **Explore project context** — check files, docs, recent commits
                    2. **Ask clarifying questions** - one at a time
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(
            ir["ordered_step_details"],
            [
                {
                    "title": "Explore project context",
                    "detail": "check files, docs, recent commits",
                    "line": 8,
                    "section": "Checklist",
                },
                {
                    "title": "Ask clarifying questions",
                    "detail": "one at a time",
                    "line": 9,
                    "section": "Checklist",
                },
            ],
        )

    def test_parser_ignores_fenced_code_for_rule_hints(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: diagram-heavy
                    description: Skill with process diagrams.
                    ---

                    ## Checklist

                    1. Ask user for approval

                    ## Process Flow

                    ```dot
                    "User approves design?" [shape=diamond];
                    "Verify tests" -> "User approves design?";
                    ```

                    ## Verification

                    - Verify final output before completion.
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(ir["human_gates"], ["1. Ask user for approval"])
        self.assertEqual(ir["verification_rules"], ["- Verify final output before completion."])

    def test_human_gate_hints_do_not_treat_self_review_as_human_approval(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: review-gates
                    description: Distinguish self-review from user approval.
                    ---

                    ## Checklist

                    1. Spec self-review
                    2. User reviews written spec
                    3. Wait for user approval
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(
            ir["human_gates"],
            [
                "2. User reviews written spec",
                "3. Wait for user approval",
            ],
        )

    def test_human_gate_hints_skip_verification_section(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                dedent(
                    """\
                    ---
                    name: approval-audit
                    description: Avoid mixing verification and approval gates.
                    ---

                    ## Checklist

                    1. Ask user for approval

                    ## Verification

                    - Check that all approval events were recorded.
                    """
                ),
                encoding="utf-8",
            )

            ir = parse_skill_file(path)

        self.assertEqual(ir["human_gates"], ["1. Ask user for approval"])
        self.assertEqual(
            ir["verification_rules"],
            ["- Check that all approval events were recorded."],
        )
