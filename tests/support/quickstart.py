"""Exercise the public quickstart and CLI admission boundaries on a fresh workspace."""
from unittest.mock import Mock

from skill2workflow.quickstart import initialize_quickstart_workspace
from tests.support.cli import invoke_cli
from tests.support.review import HTTP_CREDENTIALS, HTTP_SEND, no_calls
from tests.support.state import StateWorkspaceTestCase


class QuickstartCase(StateWorkspaceTestCase):
    def assert_refused(self, source, diagnostic, *, modes=(False, True), includes=(), private=(), **options):
        destination = source.parent / "workspace"
        for dry_run in modes:
            token = Mock(return_value="q" * 48)
            with self.subTest(dry_run=dry_run), no_calls(HTTP_SEND, HTTP_CREDENTIALS):
                with self.assertRaisesRegex(ValueError, diagnostic) as refusal:
                    initialize_quickstart_workspace(destination, skill_path=source, dry_run=dry_run,
                                                   token_factory=token, **options)
                message = str(refusal.exception)
                for required in includes:
                    self.assertIn(required, message)
                for hidden in (str(source.parent), *private):
                    self.assertNotIn(hidden, message)
                self.assertFalse(destination.exists())
                token.assert_not_called()

    def assert_cli_refused(self, source, diagnostic, *, input_path=None, workspace=None, includes=(), private=()):
        destination = workspace or source.parent / "workspace"
        arguments = ["quickstart", "--root", destination, "--skill", source]
        if input_path is not None:
            arguments.extend(["--input", input_path])
        for mode in ([], ["--dry-run"]):
            with self.subTest(flags=mode):
                reply = invoke_cli(*arguments, *mode)
                stderr = reply.refusal(self)
                for required in (diagnostic, *includes):
                    self.assertIn(required, stderr)
                for hidden in (str(source.parent), *private):
                    self.assertNotIn(hidden, stderr)
                self.assertFalse(destination.exists())
