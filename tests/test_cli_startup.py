import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import skill2workflow


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_PARENT = Path(skill2workflow.__file__).resolve().parent.parent
PRELUDE = '''import io,json,sys
from contextlib import redirect_stderr,redirect_stdout
sys.path.insert(0,sys.argv[1])
import skill2workflow.cli as cli
runtime_names=("connectors","control_plane","credentials","executor","quickstart","service","storage","ui")
service_runtime_names=("control_plane","executor","quickstart","service","service_client","storage","ui","schedules","webhooks")
def loaded():
    return sorted(name for name in runtime_names if "skill2workflow."+name in sys.modules)
def loaded_service_runtime():
    return sorted(name for name in service_runtime_names if "skill2workflow."+name in sys.modules)
def invoke(arguments):
    output,error=io.StringIO(),io.StringIO()
    with redirect_stdout(output),redirect_stderr(error):
        try:
            status=cli.main(arguments)
        except SystemExit as exception:
            status=exception.code
    return {"status":status,"stdout":output.getvalue(),"stderr":error.getvalue()}
'''


class CliStartupTests(TestCase):
    def test_import_defers_the_command_inventory_until_it_is_used(self):
        report = self.observe('''before="skill2workflow.command_spec" in sys.modules
reply=invoke(["--version"])
print(json.dumps({"inventory_loaded":before,"reply":reply}))
''')
        self.assertFalse(report["inventory_loaded"])
        self.assertEqual(report["reply"]["stdout"], "skill2workflow " + skill2workflow.__version__ + "\n")

    def test_repeat_invocations_resolve_the_current_operation_in_its_owner(self):
        report = self.observe('''from pathlib import Path
from unittest.mock import patch
from skill2workflow import compiler
workflow=str(Path(sys.argv[2])/"examples/workflows/approval-flow.workflow.json")
arguments=["validate",workflow,"--format","json"]
first=invoke(arguments)
with patch.object(compiler,"validate_workflow_structured",return_value=[{"message":"temporary refusal"}]) as changed:
    rejected=invoke(arguments)
last=invoke(arguments)
print(json.dumps({"first":first,"rejected":rejected,"last":last,"calls":changed.call_count}))
''')
        self.assertEqual(report["calls"], 1)
        self.assertEqual(report["rejected"]["status"], 1)
        self.assertEqual(json.loads(report["rejected"]["stdout"])["errors"], [{"message": "temporary refusal"}])
        self.assertEqual(report["first"], report["last"])

    def authoring_commands(self):
        workflow = str(ROOT / 'examples/workflows/approval-flow.workflow.json')
        skill = str(ROOT / 'examples/skills/approval-flow/SKILL.md')
        graph = str(ROOT / 'examples/workflows/approval-flow.litegraph.json')
        return [
            ['parse', skill], ['compile', skill, '--review'],
            ['validate', workflow, '--format', 'json'], ['visualize', workflow],
            ['diff', workflow, workflow, '--format', 'text'],
            ['write-back', workflow, graph],
            ['write-back', workflow, graph, '--check-export', workflow],
            ['explain', workflow, '--format', 'text', '--execution-notes'],
            ['explain', workflow, '--node-page', '1'],
            ['preflight', workflow, '--http-mapping-checks'],
        ]

    def test_offline_authoring_commands_do_not_load_service_execution_or_state_modules(self):
        for arguments in self.authoring_commands():
            with self.subTest(command=arguments[0]):
                report = self.observe('call=invoke(' + repr(arguments) + ')\n'
                                      'print(json.dumps({"call":call,"after":loaded_service_runtime()}))\n')
                self.assertEqual(report['after'], [])
                self.assertEqual(report['call']['status'], 0)
                self.assertEqual(report['call']['stderr'], '')
                self.assertTrue(report['call']['stdout'])

    def test_preflight_skill_sources_stay_offline_in_a_clean_operator_directory(self):
        for source in (['--skill', str(ROOT / 'examples/skills/sales-follow-up/SKILL.md')],
                       ['--example', 'sales-follow-up']):
            with self.subTest(source=source[0]):
                args = ['preflight', *source, '--http-request-checks']
                report = self.observe('call=invoke(' + repr(args) + ')\n'
                                      'print(json.dumps({"call":call,"after":loaded_service_runtime()}))\n')
                self.assertEqual(report['after'], [])
                self.assertEqual((report['call']['status'], report['call']['stderr']), (0, ''))
                self.assertEqual(json.loads(report['call']['stdout'])['http_requests'][0]['status'], 'configured')

    def test_skill_explanation_stays_offline_without_input_or_a_workspace(self):
        for source in (['--skill', str(ROOT / 'examples/skills/http-action-flow/SKILL.md')],
                       ['--example', 'http-action-flow']):
            with self.subTest(source=source[0]):
                args = ['explain', *source, '--format', 'text', '--execution-notes']
                report = self.observe('call=invoke(' + repr(args) + ')\n'
                                      'print(json.dumps({"call":call,"after":loaded_service_runtime()}))\n')
                self.assertEqual(report['after'], [])
                self.assertEqual((report['call']['status'], report['call']['stderr']), (0, ''))
                self.assertIn('[Skill line 21; explicit annotation]', report['call']['stdout'])

    def test_fresh_skill_diff_does_not_load_service_execution_or_storage(self):
        skill = ROOT / 'examples/skills/http-operation-retry/SKILL.md'
        with TemporaryDirectory() as tmp:
            edited = Path(tmp) / 'edited.md'
            edited.write_text(skill.read_text(encoding='utf-8').replace('"max_attempts":1', '"max_attempts":2'), encoding='utf-8')
            args = ['diff', '--skills', str(skill), str(edited), '--format', 'text']
            report = self.observe('call=invoke(' + repr(args) + ')\n'
                                  'print(json.dumps({"call":call,"after":loaded_service_runtime()}))\n')
        self.assertEqual(report['after'], [])
        self.assertEqual((report['call']['status'], report['call']['stderr']), (0, ''))
        self.assertIn('at most 3 dispatch attempts per visit', report['call']['stdout'])

    def test_offline_authoring_file_refusals_remain_light_and_create_no_state(self):
        for arguments in self.authoring_commands():
            arguments = list(arguments)
            arguments[1] = 'missing-authoring-input'
            with self.subTest(command=arguments[0]):
                report = self.observe('call=invoke(' + repr(arguments) + ')\n'
                                      'print(json.dumps({"call":call,"after":loaded_service_runtime()}))\n')
                self.assertEqual(report['after'], [])
                self.assertEqual(report['call']['status'], 1)
                self.assertEqual(report['call']['stdout'], '')
                if arguments[0] == 'diff' or '--check-export' in arguments:
                    self.assertIn('from draft' if arguments[0] == 'diff' else 'original Workflow DSL',
                                  report['call']['stderr'])
                    self.assertNotIn('missing-authoring-input', report['call']['stderr'])
                else:
                    self.assertIn('missing-authoring-input', report['call']['stderr'])

    def test_real_execution_after_offline_authoring_loads_the_runtime_and_still_waits(self):
        report = self.observe('''from pathlib import Path
from tempfile import TemporaryDirectory
root=Path(sys.argv[2])
first=invoke(["parse",str(root/"examples/skills/approval-flow/SKILL.md")])
before=loaded_service_runtime()
with TemporaryDirectory() as state:
    run=invoke(["run",str(root/"examples/workflows/approval-flow.workflow.json"),"--state-dir",state])
last=invoke(["validate",str(root/"examples/workflows/approval-flow.workflow.json"),"--format","json"])
print(json.dumps({"first":first,"before":before,"run":run,"last":last,"after":loaded_service_runtime()}))
''')
        self.assertEqual(report['first']['status'], 0)
        self.assertEqual(report['before'], [])
        self.assertEqual(report['run']['status'], 0)
        self.assertEqual(report['run']['stderr'], '')
        self.assertEqual(json.loads(report['run']['stdout'])['status'], 'waiting')
        self.assertIn('executor', report['after'])
        self.assertTrue(json.loads(report['last']['stdout'])['valid'])

    def test_bindings_remain_patchable_after_partial_loading_and_full_transition(self):
        report = self.observe('''from pathlib import Path
from unittest.mock import patch
workflow=str(Path(sys.argv[2])/"examples/workflows/approval-flow.workflow.json")
first=invoke(["validate",workflow,"--format","json"])
before=loaded_service_runtime()
with patch.object(cli,"validate_workflow_structured",return_value=[{"code":"workflow_invalid","message":"patched refusal"}]) as validate:
    refusal=invoke(["validate",workflow,"--format","json"])
    validation_calls=validate.call_count
with patch.object(cli,"serve_ui") as serve:
    service=invoke(["ui","--port","0","--once"])
    service_calls=serve.call_count
last=invoke(["validate",workflow,"--format","json"])
print(json.dumps({"first":first,"before":before,"refusal":refusal,"validation_calls":validation_calls,
"service":service,"service_calls":service_calls,"last":last}))
''')
        self.assertEqual(report['before'], [])
        self.assertEqual(report['validation_calls'], 1)
        self.assertEqual(report['refusal']['status'], 1)
        self.assertEqual(json.loads(report['refusal']['stdout'])['errors'][0]['message'], 'patched refusal')
        self.assertEqual(report['service'], {'status': 0, 'stdout': '', 'stderr': ''})
        self.assertEqual(report['service_calls'], 1)
        self.assertTrue(json.loads(report['last']['stdout'])['valid'])

    def test_execution_notes_require_text_before_loading_runtime_or_workflow(self):
        report = self.observe('''call=invoke(["explain","missing-private-file.json","--execution-notes"])
print(json.dumps({"after":loaded(),"call":call}))
''')
        self.assertEqual(report['after'], [])
        self.assertEqual(report['call']['status'], 2)
        self.assertEqual(report['call']['stdout'], '')
        self.assertIn('--execution-notes requires --format text', report['call']['stderr'])
        self.assertNotIn('No such file', report['call']['stderr'])

    def test_bundle_explanation_and_dsl_export_leave_service_execution_and_state_modules_unloaded(self):
        from skill2workflow.bundles import create_workflow_bundle

        with TemporaryDirectory() as directory:
            bundle = Path(directory) / "review.s2w"
            draft = ROOT / "examples/workflows/operations-analysis.workflow.json"
            create_workflow_bundle(json.loads(draft.read_bytes()), bundle)
            output = Path(directory) / "draft.json"
            report = self.observe(f'''call=invoke(["bundle-explain",{str(bundle)!r},"--format","text","--execution-notes"])
exported=invoke(["bundle-export-dsl",{str(bundle)!r},"-o",{str(output)!r}])
print(json.dumps({{"after":loaded_service_runtime(),"call":call,"export":exported}}))
''')
        self.assertEqual(report["after"], [])
        self.assertEqual((report["export"]["status"], report["export"]["stderr"]), (0, ""))
        self.assertEqual((report["call"]["status"], report["call"]["stderr"]), (0, ""))
        self.assertIn("attempts the declared HTTP request", report["call"]["stdout"])

    def observe(self, script):
        with TemporaryDirectory() as temporary:
            result = subprocess.run(
                [sys.executable, '-I', '-c', PRELUDE + script, str(PACKAGE_PARENT), str(ROOT)],
                cwd=temporary, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(Path(temporary).iterdir()), [])
        return json.loads(result.stdout)

    def test_help_and_version_do_not_load_execution_or_service_modules(self):
        report = self.observe('''before=loaded()
calls=[invoke(arguments) for arguments in (["--version"],["--help"],["quickstart","--help"],["service","--help"],["backup-readiness","--help"],["sqlite-lock-probe","--help"])]
print(json.dumps({"before":before,"after":loaded(),"calls":calls,"probe_loaded":"skill2workflow.sqlite_lock_probe" in sys.modules}))
''')
        self.assertEqual(report['before'], [])
        self.assertEqual(report['after'], [])
        self.assertFalse(report['probe_loaded'])
        for call in report['calls']:
            self.assertEqual(call['status'], 0)
            self.assertEqual(call['stderr'], '')
        self.assertEqual(report['calls'][0]['stdout'], 'skill2workflow ' + skill2workflow.__version__ + '\n')
        for call in report['calls'][1:]:
            self.assertIn('usage: skill2workflow', call['stdout'])

    def test_selecting_a_runtime_binding_imports_only_its_owner(self):
        report = self.observe('''binding=cli.probe_sqlite_locks
print(json.dumps({"module":binding.__module__,"after":loaded_service_runtime()}))
''')
        self.assertEqual(report["module"], "skill2workflow.sqlite_lock_probe")
        self.assertEqual(report["after"], [])

    def test_argument_refusals_do_not_load_execution_or_service_modules(self):
        report = self.observe('''calls=[invoke(arguments) for arguments in ([],["unknown-command"],["ui","--unknown-option"],["backup-readiness","--state-dir","private-path","--format","unknown"],["sqlite-lock-probe","--iterations","0"])]
print(json.dumps({"after":loaded(),"calls":calls}))
''')
        self.assertEqual(report['after'], [])
        for call in report['calls']:
            self.assertEqual(call['status'], 2)
            self.assertEqual(call['stdout'], '')
            self.assertIn('error:', call['stderr'])
        self.assertIn('iterations must be between 1 and 10000', report['calls'][-1]['stderr'])

    def test_repeat_invocations_reuse_the_grammar_but_reparse_help_options_and_errors(self):
        report = self.observe('''import argparse,os
from unittest.mock import patch
from pathlib import Path
workflow=str(Path(sys.argv[2])/"examples/workflows/approval-flow.workflow.json")
with patch.object(argparse.ArgumentParser, "add_subparsers", autospec=True,
                  side_effect=argparse.ArgumentParser.add_subparsers) as builds:
    help1=invoke(["explain","--help"])
    invalid=invoke(["explain",workflow,"--format","unknown"])
    notes=invoke(["explain",workflow,"--format","text","--execution-notes"])
    plain=invoke(["explain",workflow])
    help2=invoke(["explain","--help"])
    count=builds.call_count
    with patch.dict(os.environ, {"LANGUAGE":"example-test-locale"}):
        invoke(["explain","--help"])
    localized=builds.call_count
print(json.dumps(dict(builds=count,localized=localized,help_same=help1==help2,invalid=invalid,
                      notes=notes,plain=plain)))
''')
        self.assertEqual(report['builds'], 1)
        self.assertEqual(report['localized'], 2)
        self.assertTrue(report['help_same'])
        self.assertEqual(report['invalid']['status'], 2)
        self.assertEqual(report['invalid']['stdout'], '')
        self.assertIn('Execution notes', report['notes']['stdout'])
        self.assertEqual(report['plain']['status'], 0)
        self.assertIn('schema_version', json.loads(report['plain']['stdout']))

    def test_concurrent_callers_have_separate_grammars_and_fresh_repeatable_options(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from skill2workflow.cli import _command_parser

        together = Barrier(2)

        def parse(origin):
            parser = _command_parser()
            together.wait(timeout=5)
            base = ['service-init', '--root', '.']
            first = parser.parse_args([*base, '--http-allowed-origin', origin])
            again = _command_parser()
            plain = again.parse_args(base)
            return parser, again, first.http_allowed_origins, plain.http_allowed_origins

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(parse, ['https://one.invalid', 'https://two.invalid']))
        self.assertIsNot(results[0][0], results[1][0])
        for (parser, again, actual, omitted), expected in zip(results, ['https://one.invalid', 'https://two.invalid'], strict=True):
            self.assertIs(parser, again)
            self.assertEqual(actual, [expected])
            self.assertIsNone(omitted)

    def test_console_builds_only_the_requested_command_and_keeps_complete_diagnostics(self):
        report = self.observe('''import argparse
from unittest.mock import patch
with patch.object(argparse.ArgumentParser,"__init__",autospec=True,side_effect=argparse.ArgumentParser.__init__) as builds:
    with patch.object(sys,"argv",["skill2workflow","quickstart","--help"]):
        help_result=invoke(None)
    count=builds.call_count
cases=[["quickstart","--help"],["--help"],[],["unknown-command"],["--","unknown-command"],
       ["ui","--unknown-option"],["explain"],["explain","/unused","--execution-notes"],
       ["service-wait","--help"],["preflight","/unused","--input","x","--input-stdin"]]
commands=next(action.choices for action in cli._command_parser()._actions
              if isinstance(action,argparse._SubParsersAction))
cases.extend([name,"--help"] for name in commands)
equal=[]
for arguments in cases:
    with patch.object(sys,"argv",["skill2workflow",*arguments]):
        shell=invoke(None)
    equal.append(shell==invoke(arguments))
print(json.dumps(dict(builds=count,status=help_result["status"],equal=equal)))
''')
        self.assertEqual(report['status'], 0)
        self.assertEqual(report['builds'], 2)  # native root and selected child
        self.assertTrue(all(report['equal']))

    def test_execution_still_works_after_help_in_the_same_process(self):
        report = self.observe('''from pathlib import Path
help_result=invoke(["validate","--help"])
before=loaded()
result=invoke(["validate",str(Path(sys.argv[2])/"examples/workflows/approval-flow.workflow.json"),"--format","json"])
print(json.dumps({"help":help_result,"before":before,"after":loaded(),"result":result}))
''')
        self.assertEqual(report['before'], [])
        self.assertEqual(report['help']['status'], 0)
        self.assertEqual(report['result']['status'], 0)
        self.assertEqual(report['result']['stderr'], '')
        self.assertTrue(json.loads(report['result']['stdout'])['valid'])
        self.assertNotIn('executor', report['after'])
        self.assertNotIn('service', report['after'])
        self.assertNotIn('storage', report['after'])

    def test_existing_runtime_bindings_remain_patchable_before_first_command(self):
        report = self.observe('''from unittest.mock import patch
with patch.object(cli,"serve_ui") as serve:
    result=invoke(["ui","--port","0","--once"])
    called=serve.call_count
    arguments=serve.call_args.kwargs
print(json.dumps({"result":result,"called":called,"port":arguments["port"],"once":arguments["once"]}))
''')
        self.assertEqual(report['result'], {'status': 0, 'stdout': '', 'stderr': ''})
        self.assertEqual(report['called'], 1)
        self.assertEqual(report['port'], 0)
        self.assertTrue(report['once'])
