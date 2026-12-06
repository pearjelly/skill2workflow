from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main


class GroupedCLITests(TestCase):
    def test_release_modes_verify_bundle_before_input_token_or_state(self):
        import json
        from skill2workflow.bundles import create_workflow_bundle
        fixture = Path(__file__).resolve().parents[1] / "examples/workflows/approval-flow.workflow.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, state = root / "sample.s2w", root / "state"
            create_workflow_bundle(json.loads(fixture.read_text()), bundle)
            remote = ["--service-url", "http://127.0.0.1:1", "--auth-token-file", str(root / "absent-token")]
            modes = [
                ("bundle-preflight", ["--input", str(root / "absent-input")]),
                ("bundle-run", ["--input", str(root / "absent-input"), "--state-dir", str(state)]),
                ("bundle-publish", ["--state-dir", str(state)]),
                ("bundle-service-release-preflight", [*remote, "--http-request-checks", "--input", str(root / "absent-input")]),
                ("bundle-service-release-target-review", remote),
                ("bundle-service-publish", remote),
            ]
            for command, options in modes:
                with self.subTest(command=command), redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error:
                    with patch("skill2workflow.client.operations._request_json", side_effect=AssertionError("unexpected transport")):
                        status = main([command, str(bundle), "--expected-bundle-sha256", "1" * 64, *options])
                    self.assertEqual(status, 1)
                    self.assertEqual(output.getvalue(), "")
                    self.assertEqual(error.getvalue().strip(), "workflow bundle does not match the reviewed archive SHA-256")
                    self.assertNotIn("absent-", error.getvalue())
                    self.assertFalse(state.exists())

    def test_declarative_commands_bind_to_their_named_service_or_local_methods(self):
        from importlib import import_module
        from skill2workflow import cli
        from skill2workflow.command_spec import COMMANDS, CommandModes
        from skill2workflow.client import operations
        from skill2workflow.control_plane import LocalControlPlane
        from skill2workflow.schedules import LocalScheduleRunner
        from skill2workflow.executor import LocalExecutor
        factories = {"control": LocalControlPlane, "schedules": LocalScheduleRunner, "executor": LocalExecutor}
        from skill2workflow.client import WorkflowClient
        clients = {"service": operations, "sdk": WorkflowClient}
        parser = cli._command_parser()
        children = next(action.choices for action in parser._actions if action.dest == "command")
        for name, command in COMMANDS.items():
            for operation in command.operations:
                with self.subTest(name=name, operation=operation.name):
                    destinations = {action.dest for action in children[name]._actions}
                    environment = {"service_url", "auth_token_file"} if operation.target in clients else set()
                    if operation.renderer:
                        environment.add("format")
                    if operation.target in factories:
                        environment = {"state_dir", "storage"}
                    values = {key: key for key in destinations | command.defaults.keys()}
                    if isinstance(command.operation, CommandModes):
                        values.pop(command.operation.option)
                    if operation.workflow_source:
                        environment.update({"expected_bundle_sha256", "release_action", "release_source"} & values.keys())
                    if operation.target in factories and "credential_file" in values:
                        environment.add("credential_file")
                    arguments, kwargs = operation.arguments(values, lambda value: value, lambda source=operation.workflow_source: source)
                    consumed = set(arguments) | set(kwargs.values()) - set(operation.constants.values())
                    self.assertEqual(consumed, set(values) - environment - {"help"})
                    owner = (factories | clients).get(operation.target)
                    if owner is None:
                        owner = import_module("skill2workflow." + operation.target)
                    method = getattr(owner, operation.name)
                    prefix = (None, None) if operation.target == "service" else (None,) if operation.target in factories or operation.target == "sdk" else ()
                    signature(method).bind(*prefix, *arguments, **kwargs)

    def test_publish_list_runs_and_flat_alias_share_the_same_workspace(self):
        with TemporaryDirectory() as tmp:
            source = Path(__file__).resolve().parents[1] / "examples/workflows/approval-flow.workflow.json"
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["workflows", "publish", str(source), "--state-dir", tmp]), 0)
                self.assertEqual(main(["workflows", "list", "--state-dir", tmp]), 0)
                self.assertEqual(main(["runs", "list", "--state-dir", tmp]), 0)
            self.assertIn("approval", output.getvalue())
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as flat:
                main(["schedule-add", "--help"])
            with redirect_stdout(StringIO()) as help_text, self.assertRaises(SystemExit) as grouped:
                main(["schedules", "create", "--help"])
            self.assertEqual(grouped.exception.code, flat.exception.code)
            self.assertIn("--state-dir", help_text.getvalue())

    def test_group_help_names_verbs_and_legacy_list_still_works(self):
        with self.assertRaises(SystemExit) as result, redirect_stdout(StringIO()) as output:
            main(["workflows", "--help"])
        self.assertEqual(result.exception.code, 0)
        self.assertIn("publish", output.getvalue())

    def test_every_grouped_spelling_uses_the_registered_command_grammar(self):
        from skill2workflow.cli import _command_parser
        from skill2workflow.command_groups import _GROUPS
        children = next(action.choices for action in _command_parser()._actions if action.dest == "command")
        for group, actions in _GROUPS.items():
            for verb, command in actions.items():
                with self.subTest(group=group, verb=verb), redirect_stdout(StringIO()) as output:
                    with self.assertRaises(SystemExit) as result:
                        main([group, verb, "--help"])
                    self.assertEqual(result.exception.code, 0)
                    self.assertEqual(output.getvalue(), children[command].format_help())
