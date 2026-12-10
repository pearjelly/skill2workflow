"""Verify both workspace producers against the same real filesystem changes."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from skill2workflow.service_bootstrap import _pin_workspace
from tests.support.cli import invoke_cli


class WorkspaceOwnershipChecks:
    def assert_uncertain_cli(self, command, stage, error, exit_code, *messages):
        root = self.root / "private-path-canary"
        with patch("skill2workflow.service_bootstrap._pin_workspace", return_value=None), \
                patch(stage, side_effect=error("private-error-canary")):
            status, output, diagnostic = invoke_cli(command, "--root", root)
        self.assertEqual((status, output), (exit_code, ""))
        self.assertTrue((root / "secrets/ingress-token").is_file())
        for message in ("workspace cleanup could not be confirmed", *messages):
            self.assertIn(message, diagnostic)
        for private in ("private-path-canary", "private-error-canary"):
            self.assertNotIn(private, diagnostic)

    def test_publication_failure_keeps_replacement_directory_or_symlink(self):
        for use_symlink in (False, True):
            with self.subTest(symlink=use_symlink), TemporaryDirectory() as temporary:
                parent = Path(temporary)
                workspace, moved = parent / "workspace", parent / "original"
                replacement = parent / "other" if use_symlink else workspace

                def replace(*args, workspace=workspace, moved=moved, replacement=replacement, use_symlink=use_symlink):
                    workspace.rename(moved)
                    replacement.mkdir()
                    (replacement / "keep.txt").write_text("keep", encoding="utf-8")
                    if use_symlink:
                        workspace.symlink_to(replacement, target_is_directory=True)
                    raise ValueError("simulated publication failure")

                with patch(self.publication_target, side_effect=replace), self.assertRaisesRegex(ValueError, "simulated publication failure"):
                    self.initialize_workspace(workspace)
                self.assertTrue(moved.is_dir())
                self.assertEqual(workspace.is_symlink(), use_symlink)
                self.assertEqual((replacement / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_publication_failure_keeps_unverified_workspace_and_token(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            with patch("skill2workflow.service_bootstrap._pin_workspace", return_value=None), \
                    patch(self.publication_target, side_effect=self.publication_error("simulated publication failure")), \
                    self.assertRaisesRegex(self.publication_error, "simulated publication failure"):
                self.initialize_workspace(root)
            self.assertTrue(root.is_dir())
            self.assertTrue((root / "secrets/ingress-token").is_file())

    def test_workspace_identity_descriptor_closes_after_success_and_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail), TemporaryDirectory() as temporary:
                root, descriptors = Path(temporary) / "workspace", []

                def pin(path, descriptors=descriptors):
                    descriptor = _pin_workspace(path)
                    descriptors.append(descriptor)
                    return descriptor

                with patch("skill2workflow.service_bootstrap._pin_workspace", side_effect=pin):
                    if fail:
                        with patch(self.publication_target, side_effect=self.publication_error("failure")), \
                                self.assertRaisesRegex(self.publication_error, "failure"):
                            self.initialize_workspace(root)
                    else:
                        self.initialize_workspace(root)
                self.assertEqual(len(descriptors), 1)
                if descriptors[0] is not None:
                    with self.assertRaises(OSError):
                        os.fstat(descriptors[0])
