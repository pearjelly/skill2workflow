import tempfile
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts.skill2workflow_testing import demo, authoring_delivery_smoke
from scripts.skill2workflow_testing import _smoke_workspace as guard

from tests.support.smoke_workspace import assert_busy_cli, holding_workspace, assert_unmarked_cli, linked_workspace


ROOT = Path(__file__).resolve().parents[1]


def run_onboarding(kind, work, *, reset):
    if kind == "demo":
        return demo.run_demo_bootstrap(ROOT, work, reset=reset)
    return authoring_delivery_smoke.run_authoring_delivery_smoke(work, reset=reset, repo_root=ROOT)


class OnboardingWorkspaceSafetyTests(TestCase):
    def assert_refused_before_write(self, work, artifact, expected):
        for kind in ("demo", "authoring-delivery"):
            for reset in (True, False):
                with self.subTest(kind=kind, reset=reset), patch("shutil.rmtree") as remove, \
                     patch.object(Path, "mkdir", side_effect=AssertionError("must not write")) as create:
                    with self.assertRaises(ValueError):
                        run_onboarding(kind, work, reset=reset)
                    remove.assert_not_called()
                    create.assert_not_called()
                self.assertEqual(artifact.read_text(), expected)

    def test_owned_authoring_directory_can_be_reset_and_repeated(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / 'authoring-delivery'
            first = authoring_delivery_smoke.run_authoring_delivery_smoke(work, repo_root=ROOT)
            (work / 'old-artifact').write_text('owned')
            second = authoring_delivery_smoke.run_authoring_delivery_smoke(work, repo_root=ROOT)
            self.assertEqual(first['status'], 'passed')
            self.assertEqual(second['status'], 'passed')
            self.assertTrue(all(second['checks'].values()))
            self.assertFalse((work / 'old-artifact').exists())
            self.assertEqual(second['initial_run_status'], 'waiting')
            self.assertEqual(second['rejected_final_run_status'], 'failed')

    def test_busy_in_process_directories_reject_before_workflow_processing(self):
        with tempfile.TemporaryDirectory() as temporary:
            for kind in ('demo', 'authoring-delivery'):
                work = Path(temporary) / kind
                with self.subTest(kind=kind), guard.smoke_workspace_session(ROOT, work, kind=kind, reset=True):
                    with patch.object(demo, 'parse_skill_file') as parse, \
                         patch.object(authoring_delivery_smoke, 'create_authoring_artifacts') as create:
                        for reset in (True, False):
                            with self.assertRaisesRegex(RuntimeError, '^smoke work_dir is already in use$'):
                                run_onboarding(kind, work, reset=reset)
                        parse.assert_not_called()
                        create.assert_not_called()

    def test_script_refusals_are_concise_and_preserve_unrelated_data(self):
        assert_unmarked_cli(self, ('demo_bootstrap.py', 'authoring_delivery_smoke.py'))

    def test_existing_unmarked_data_is_refused_before_reset_or_any_directory_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "private-path-canary"
            work.mkdir()
            artifact = work / "unrelated-data"
            artifact.write_text("private-value-canary")
            self.assert_refused_before_write(work, artifact, "private-value-canary")

    def test_home_and_repository_paths_are_never_removed(self):
        for work in (Path.home(), ROOT, ROOT.parent, ROOT / 'unsafe-demo'):
            for kind in ('demo', 'authoring-delivery'):
                with self.subTest(kind=kind, path=str(work)), patch('shutil.rmtree') as remove:
                    with self.assertRaises(ValueError):
                        if kind == 'demo':
                            demo._reset_work_dir(ROOT, work)
                        else:
                            authoring_delivery_smoke._reset_work_dir(work, repo_root=ROOT)
                    remove.assert_not_called()

    def test_target_symlink_is_refused_before_resolving_or_writing(self):
        with linked_workspace(self) as (link, artifact):
            self.assert_refused_before_write(link, artifact, "keep")


@skipUnless(os.name == 'posix', 'real process locking qualified on POSIX')
class OnboardingWorkspaceConcurrencyTests(TestCase):
    def test_running_onboarding_entrypoints_hold_lease_until_processing_finishes(self):
        for kind, script in (("demo", "demo_bootstrap.py"), ("authoring-delivery", "authoring_delivery_smoke.py")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                with holding_workspace(self, temporary, kind) as work:
                    assert_busy_cli(self, script, work)
                with guard.smoke_workspace_session(ROOT, work, kind=kind, reset=False):
                    self.assertEqual((work / "live-canary").read_text(), "keep")
