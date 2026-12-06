"""Exercise the public quickstart and CLI admission boundaries on a fresh workspace."""
from unittest.mock import Mock, patch

from skill2workflow.quickstart import initialize_quickstart_workspace
from tests.support.cli import invoke_cli
from tests.support.state import StateWorkspaceTestCase


class QuickstartCase(StateWorkspaceTestCase):
    def assert_refused(self, source, diagnostic, *, modes=(False, True), includes=(), private=(), **options):
        destination = source.parent / "workspace"
        for dry_run in modes:
            token = Mock(return_value="q" * 48)
            with self.subTest(dry_run=dry_run), patch("skill2workflow.connectors._open_http_request") as send, \
                    patch("skill2workflow.connectors._apply_http_credentials") as credentials:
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
                credentials.assert_not_called()
                send.assert_not_called()

    def assert_cli_refused(self, source, diagnostic, *, input_path=None, workspace=None, private=()):
        destination = workspace or source.parent / "workspace"
        arguments = ["quickstart", "--root", destination, "--skill", source]
        if input_path is not None:
            arguments.extend(["--input", input_path])
        for mode in ([], ["--dry-run"]):
            with self.subTest(flags=mode):
                reply = invoke_cli(*arguments, *mode)
                self.assertEqual((reply.status, reply.stdout), (1, ""))
                self.assertIn(diagnostic, reply.stderr)
                for hidden in (str(source.parent), *private):
                    self.assertNotIn(hidden, reply.stderr)
                self.assertFalse(destination.exists())
