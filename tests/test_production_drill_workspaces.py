import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.skill2workflow_testing._smoke_workspace import WORKSPACE_LOCK_NAME, WORKSPACE_MARKERS, smoke_workspace_session


ROOT = Path(__file__).resolve().parents[1]
DRILLS = (
    'backup-restore', 'state-upgrade', 'recurring-scheduler', 'service-boundary',
    'service-doctor', 'systemd-service', 'retention', 'cancellation',
    'security-boundary', 'observability', 'schedule',
)


def run_drill(kind, work, *arguments):
    script = ROOT / 'scripts' / (kind.replace('-', '_') + '_smoke.py')
    return subprocess.run([sys.executable, str(script), '--work-dir', str(work), *arguments],
                          cwd=ROOT, capture_output=True, text=True, timeout=18)


class ProductionDrillWorkspaceTests(TestCase):
    def assert_refused(self, result, reason):
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertIn(reason, result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertNotIn('private-', result.stderr)

    def test_backup_restore_never_resets_an_unmarked_directory(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            work = Path(tmp)
            canary = work / 'private-unrelated-backup'
            canary.write_bytes(b'keep original backup')
            self.assert_refused(run_drill('backup-restore', work), 'matching safety marker')
            self.assertEqual(list(work.iterdir()), [canary])
            self.assertEqual(canary.read_bytes(), b'keep original backup')

    def test_drills_refuse_unmarked_and_symlinked_directories_without_mutation(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            work = Path(tmp) / 'state'
            work.mkdir()
            token = work / 'ingress.token'
            token.write_text('private-value-canary', encoding='utf-8')
            link = work.with_name('linked-state')
            try:
                link.symlink_to(work, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest('symlinks unavailable')
            for kind in DRILLS:
                for target, reason in ((work, 'matching safety marker'), (link, 'must not be a symlink')):
                    with self.subTest(kind=kind, target=target.name):
                        self.assert_refused(run_drill(kind, target), reason)
                        self.assertEqual(list(work.iterdir()), [token])
                        self.assertEqual(token.read_text(encoding='utf-8'), 'private-value-canary')
                        self.assertTrue(link.is_symlink())
            self.assert_refused(run_drill('schedule', work, '--no-reset'), 'matching safety marker')
            self.assertEqual(token.read_text(encoding='utf-8'), 'private-value-canary')

    @skipUnless(os.name == 'posix', 'cross-process lock qualification uses POSIX')
    def test_every_drill_refuses_a_workspace_held_by_another_process(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            for kind in DRILLS:
                with self.subTest(kind=kind), smoke_workspace_session(
                    ROOT, Path(tmp) / kind, kind=kind, reset=True,
                ) as work:
                    artifact = work / 'in-progress'
                    artifact.write_bytes(b'keep live evidence')
                    self.assert_refused(run_drill(kind, work), 'already in use')
                    self.assertEqual(artifact.read_bytes(), b'keep live evidence')
                    self.assertEqual(set(item.name for item in work.iterdir()),
                                     {WORKSPACE_MARKERS[kind][0], WORKSPACE_LOCK_NAME, artifact.name})

    def test_doctor_and_systemd_no_reset_still_require_a_new_path(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            for kind in ('service-doctor', 'systemd-service'):
                with self.subTest(kind=kind):
                    work = Path(tmp) / kind
                    work.mkdir()
                    self.assert_refused(run_drill(kind, work, '--no-reset'), 'already exists')
                    self.assertEqual(list(work.iterdir()), [])

    def test_service_boundary_rerun_rebuilds_only_its_owned_evidence(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp:
            work = Path(tmp) / 'work'
            first = run_drill('service-boundary', work)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(json.loads(first.stdout)['persisted_run_count'], 2)
            marker = work / WORKSPACE_MARKERS['service-boundary'][0]
            lock = work / WORKSPACE_LOCK_NAME
            identities = [item.stat().st_ino for item in (work, marker, lock)]
            old = work / 'stale-evidence'
            old.touch()

            second = run_drill('service-boundary', work)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads(second.stdout), json.loads(first.stdout))
            self.assertFalse(old.exists())
            self.assertEqual([item.stat().st_ino for item in (work, marker, lock)], identities)

    def test_other_drills_cannot_adopt_a_marked_workspace(self):
        with TemporaryDirectory(prefix='private-workspace-') as tmp, smoke_workspace_session(
            ROOT, Path(tmp) / 'work', kind='service-soak', reset=True,
        ) as work:
            artifact = work / 'prior-evidence'
            artifact.write_bytes(b'keep other drill')
            for kind in ('service-boundary', 'backup-restore', 'schedule'):
                with self.subTest(kind=kind):
                    self.assert_refused(run_drill(kind, work), 'matching safety marker')
                    self.assertEqual(artifact.read_bytes(), b'keep other drill')
