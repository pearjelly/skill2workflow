import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli, example_skills
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.parser import parse_skill_text


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "examples" / "skills"


def run_cli(cwd, *args, stdin=None):
    # The installed qualification runs this same child against its wheel,
    # without importing repository runtime code or using its working directory.
    command = [sys.executable, "-I", "-B", "-c",
               "import sys; sys.path.insert(0,sys.argv.pop(1)); "
               "from skill2workflow.cli import main; sys.exit(main())",
               str(Path(cli.__file__).resolve().parents[1]), *args]
    return subprocess.run(command, cwd=cwd, input=stdin, capture_output=True, timeout=10)


class ExampleSkillTests(TestCase):
    def test_printed_sample_inputs_check_their_shipped_workflows_without_a_checkout(self):
        expected = {
            "risk-routing": {"amount"},
            "http-action-flow": {"record_id", "title"},
            "http-connector": {"customer_id"},  # Required by a mapping, not the schema.
            "http-operation-retry": {"operation_id", "title"},
            "two-stage-http": {"case_id"},
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            listed = run_cli(root, "example-input")
            self.assertEqual((listed.returncode, listed.stderr), (0, b""))
            self.assertEqual(listed.stdout.decode().splitlines(), sorted(expected))
            for name, keys in expected.items():
                with self.subTest(name=name):
                    sample = run_cli(root, "example-input", name)
                    self.assertEqual((sample.returncode, sample.stderr), (0, b""))
                    payload = json.loads(sample.stdout.decode("utf-8"))
                    self.assertEqual(set(payload), keys)
                    workflow = ROOT / "examples/workflows" / (name + ".workflow.json")
                    (root / "input.json").write_bytes(sample.stdout)
                    saved = run_cli(root, "preflight", str(workflow), "--input", "input.json", "--http-request-checks")
                    source = [str(workflow)] if name == "http-connector" else ["--example", name]
                    piped = run_cli(root, "preflight", *source, "--input-stdin", "--http-request-checks", stdin=sample.stdout)
                    self.assertEqual((saved.returncode, saved.stderr, piped.returncode, piped.stderr), (0, b"", 0, b""))
                    report = json.loads(piped.stdout)
                    self.assertEqual(report, json.loads(saved.stdout))
                    self.assertTrue(report["ready"] and report["input"]["provided"])
                    self.assertEqual({r["status"] for r in report["http_requests"]}, {"configured"})
                    self.assertFalse(report["safety"]["connector_calls"])
            self.assertEqual([p.name for p in root.iterdir()], ["input.json"])

    def test_example_input_refuses_absent_samples_without_reading_local_files(self):
        with TemporaryDirectory() as root:
            private = Path(root) / "private-canary.json"
            private.write_bytes(b'{"secret":"private-file-content"}')
            for name in ("approval-flow", str(private)):
                result = run_cli(root, "example-input", name)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
                self.assertIn(b"run example-input", result.stderr)
                self.assertNotIn(b"private-", result.stderr)

    def test_required_fields_can_be_repaired_together_from_the_named_preview(self):
        with TemporaryDirectory() as directory, patch('skill2workflow.connectors._open_http_request') as request, \
                patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            parent = Path(directory)
            root, source = parent / 'unused', parent / 'input.json'
            args = ['quickstart', '--example', 'http-action-flow', '--root', str(root), '--dry-run']
            for supplied, missing in ((None, ['record_id', 'title']), ({'title': 'private-title'}, ['record_id']),
                                      ({'record_id': 'private-id', 'title': 'private-title'}, [])):
                options = []
                if supplied is not None:
                    source.write_text(json.dumps(supplied), encoding='utf-8')
                    options = ['--input', str(source)]
                for mode in ([], ['--execution-notes']):
                    out, err = StringIO(), StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        status = cli.main([*args, *options, '--format', 'text', *mode])
                    self.assertEqual((status, err.getvalue()), (int(bool(missing)), ''))
                    self.assertEqual([line for line in out.getvalue().splitlines() if line.startswith('input correction:')],
                                     [f'input correction: Add the required field "/{name}". Expected: a JSON string.'
                                      for name in missing])
                    self.assertEqual(out.getvalue().splitlines()[0], 'BLOCKED' if missing else 'READY')
                    self.assertIn('Basic report: mapping counts show source presence only.', out.getvalue())
                    self.assertNotIn('http_mapping_check=', out.getvalue())
                    self.assertNotIn('private-', out.getvalue())
                self.assertFalse(root.exists())
            request.assert_not_called()
            credentials.assert_not_called()

    def test_named_quickstart_uses_the_same_preview_and_refusals_as_the_canonical_skill(self):
        def preview(root, *options):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = cli.main(['quickstart', '--root', str(root), '--dry-run', *options])
            return status, out.getvalue(), err.getvalue()

        with TemporaryDirectory() as directory, patch('skill2workflow.connectors._open_http_request') as request, \
                patch('skill2workflow.connectors._apply_http_credentials') as credentials:
            root = Path(directory) / 'workspace'
            for name in example_skills.EXAMPLE_SKILL_NAMES:
                with self.subTest(name=name):
                    local = ['--skill', str(SKILLS / name / 'SKILL.md')]
                    for mode in ([], ['--format', 'text', '--execution-notes']):
                        named = preview(root, '--example', name, *mode)
                        self.assertEqual(named, preview(root, *local, *mode))
                        if not mode:  # Keep the example guide's no-input handoff honest.
                            status, out, err = named
                            if name in ("operations-analysis", "risk-routing"):
                                self.assertEqual((status, out), (1, ""))
                                self.assertIn("before the first human gate", err)
                            else:
                                requires_input = name in ("http-action-flow", "http-operation-retry", "two-stage-http")
                                self.assertEqual((status, json.loads(out)["ready"], err),
                                                 (1 if requires_input else 0, not requires_input, ""))
            self.assertFalse(root.exists())
            request.assert_not_called()
            credentials.assert_not_called()

    def test_installed_named_http_example_stops_at_approval_with_exact_source_and_dsl(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory)
            (parent / 'SKILL.md').write_text('decoy: do not use the working directory', encoding='utf-8')
            (parent / 'input.json').write_text('{"case_id":"demo-001"}', encoding='utf-8')
            root = parent / 'workspace'
            args = ('quickstart', '--root', str(root), '--example', 'two-stage-http', '--input', 'input.json', '--port', '0')
            preview = run_cli(parent, *args, '--dry-run')
            self.assertEqual((preview.returncode, preview.stderr), (0, b''))
            self.assertTrue(json.loads(preview.stdout)['ready'])
            self.assertFalse(root.exists())
            started = run_cli(parent, *args)
            self.assertEqual((started.returncode, started.stderr), (0, b''))
            self.assertEqual(json.loads(started.stdout)['run_status'], 'waiting')
            source = (SKILLS / 'two-stage-http/SKILL.md').read_bytes()
            self.assertEqual((root / 'example/SKILL.md').read_bytes(), source)
            self.assertEqual(json.loads((root / 'example/workflow.json').read_bytes()),
                             compile_ir_to_workflow(parse_skill_text(source.decode(), source_path='SKILL.md')))

    def test_unknown_or_conflicting_quickstart_sources_are_refused_before_read_or_write(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory)
            for options in (['--example', 'private-unknown-canary'], ['--example', 'http-connector'],
                            ['--example', 'approval-flow', '--skill', 'missing-SKILL.md']):
                result = run_cli(parent, 'quickstart', '--root', str(parent / 'workspace'), *options)
                self.assertEqual((result.returncode, result.stdout), (2, b''))
                self.assertNotIn(b'private-unknown-canary', result.stderr)
                self.assertEqual(list(parent.iterdir()), [])

    def test_quickstart_never_falls_back_from_an_explicit_example_to_another_skill(self):
        from skill2workflow.quickstart import initialize_quickstart_workspace, preview_quickstart_text

        with TemporaryDirectory() as directory, patch('skill2workflow.quickstart.read_example_skill',
                side_effect=ValueError('bundled example Skill unavailable')) as bundled, \
                patch('skill2workflow.quickstart.read_skill_text') as local:
            root = Path(directory) / 'unused'
            with self.assertRaisesRegex(ValueError, 'either a local Skill or a bundled example'):
                initialize_quickstart_workspace(root, skill_path=root, example_name='approval-flow')
            bundled.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'bundled example Skill unavailable'):
                preview_quickstart_text(root, example_name='approval-flow', execution_notes=True)
            bundled.assert_called_once_with('approval-flow')
            local.assert_not_called()
            self.assertFalse(root.exists())

    def test_relocated_flat_install_reads_its_own_sibling_data(self):
        with TemporaryDirectory() as directory:
            target = Path(directory)
            module = target / "skill2workflow/example_skills.py"
            source = target / "share/skill2workflow/examples/skills/approval-flow/SKILL.md"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"# Relocated source\n")
            with patch.object(example_skills, "__file__", str(module)):
                self.assertEqual(example_skills.read_example_skill("approval-flow"), "# Relocated source\n")

    def test_wheel_resolves_only_its_own_metadata_when_another_install_is_visible(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, active = root / 'first', root / 'active'
            for site in (first, active):
                meta = site / 'skill2workflow-0.1.0.dist-info'
                meta.mkdir(parents=True)
                member = '../' + site.name + '-data/share/skill2workflow/examples/skills/approval-flow/SKILL.md'
                (meta / 'METADATA').write_text('Name: skill2workflow\nVersion: 0.1.0\n', encoding='utf-8')
                (meta / 'RECORD').write_text(member + ',,\n', encoding='utf-8')
                source = site / member
                source.parent.mkdir(parents=True)
                source.write_text(site.name, encoding='utf-8')
            with patch.object(example_skills, '__file__', str(active / 'skill2workflow/example_skills.py')), \
                    patch.object(sys, 'path', [str(first), str(active), *sys.path]):
                self.assertEqual(example_skills.read_example_skill('approval-flow'), 'active')
                (active / 'skill2workflow-0.1.0.dist-info').rename(active / 'removed')
                with self.assertRaisesRegex(ValueError, 'bundled example Skill unavailable'):
                    example_skills.read_example_skill('approval-flow')

    def test_list_and_export_all_canonical_sources_without_a_checkout_cwd(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            listed = run_cli(base, "example-skill")
            self.assertEqual((listed.returncode, listed.stderr), (0, b""))
            names = [p.parent.name for p in sorted(SKILLS.glob("*/SKILL.md"))]
            self.assertEqual(listed.stdout.decode().splitlines(), names)
            self.assertNotIn("http-connector", names)
            for name in names:
                source = SKILLS / name / "SKILL.md"
                with self.subTest(name=name):
                    result = run_cli(base, "example-skill", name)
                    self.assertEqual((result.returncode, result.stderr), (0, b""))
                    self.assertEqual(result.stdout, source.read_bytes())
                    compiled = compile_ir_to_workflow(parse_skill_text(
                        result.stdout.decode("utf-8"), source_path=source.relative_to(ROOT).as_posix()))
                    fixture = ROOT / "examples/workflows" / (name + ".workflow.json")
                    self.assertEqual(compiled, json.loads(fixture.read_bytes()))
            self.assertEqual(list(base.iterdir()), [])

    def test_exported_source_compiles_and_preflights_without_any_runtime_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            result = run_cli(root, "example-skill", "two-stage-http")
            self.assertEqual(result.returncode, 0)
            (root / "SKILL.md").write_bytes(result.stdout)
            built = run_cli(root, "compile", "SKILL.md", "-o", "workflow.json")
            self.assertEqual(built.returncode, 0, built.stderr)
            (root / "input.json").write_text('{"case_id":"demo-001"}')
            checked = run_cli(root, "preflight", "workflow.json", "--input", "input.json", "--http-request-checks")
            self.assertEqual(checked.returncode, 0, checked.stderr)
            report = json.loads(checked.stdout)
            self.assertTrue(report["ready"])
            self.assertEqual([r["status"] for r in report["http_requests"]], ["configured", "configured"])
            self.assertEqual({p.name for p in root.iterdir()}, {"SKILL.md", "workflow.json", "input.json"})

    def test_graph_only_example_and_unrecognized_names_do_not_emit_markdown(self):
        with TemporaryDirectory() as directory:
            for name in ("http-connector", "unlisted-example"):
                result = run_cli(directory, "example-skill", name)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"Traceback", result.stderr)
