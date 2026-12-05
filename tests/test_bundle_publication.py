"""A successful Bundle delivery must not silently overwrite another author's work."""
import errno
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundles
from tests.test_approval_review import _invoke


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/workflows/approval-flow.workflow.json'


class BundlePublicationTests(TestCase):
    def test_simultaneous_default_deliveries_publish_one_complete_verified_archive(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / 'team workflow.s2w'
            drafts = [json.loads(EXAMPLE.read_bytes()) for _ in range(2)]
            for index, draft in enumerate(drafts):
                draft['workflow']['description'] = f'Author {index}'
            checked = Barrier(2, timeout=10)
            original_check = bundles._check_output_path

            def both_saw_free(path, *, overwrite):
                original_check(path, overwrite=overwrite)
                checked.wait()

            def deliver(index):
                try:
                    return index, bundles.create_workflow_bundle(drafts[index], output)
                except ValueError as error:
                    self.assertIn('already exists', str(error))
                    return index, None

            with patch.object(bundles, '_check_output_path', side_effect=both_saw_free), ThreadPoolExecutor(2) as pool:
                deliveries = list(pool.map(deliver, range(2)))
            winners = [(index, result) for index, result in deliveries if result]
            self.assertEqual(len(winners), 1)
            index, result = winners[0]
            workflow, report = bundles.load_verified_workflow_bundle_with_report(output)
            self.assertEqual(workflow, drafts[index])
            self.assertEqual(result['workflow_sha256'], report['workflow']['sha256'])
            self.assertEqual(list(output.parent.iterdir()), [output])

    def test_authoring_and_raw_cli_share_no_overwrite_and_explicit_force(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / 'nested' / 'review.s2w'
            source = root / 'authoring'
            skill = ROOT / 'examples/skills/sales-follow-up/SKILL.md'
            self.assertEqual(_invoke(['authoring-export', str(skill), '--output-dir', str(source)])[0], 0)
            raw = ['bundle-create', str(EXAMPLE), '-o', str(output)]
            authored = ['authoring-bundle', str(source), '-o', str(output)]
            for first, second in ((raw, authored), (authored, raw)):
                with self.subTest(command=second[0]):
                    self.assertEqual(_invoke(first)[0], 0)
                    old = output.read_bytes()
                    code, stdout, stderr = _invoke(second)
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertIn("already exists", stderr)
                    self.assertEqual(output.read_bytes(), old)
                    code, stdout, stderr = _invoke([*second, '--force'])
                    self.assertEqual((code, stderr), (0, ''))
                    self.assertNotEqual(output.read_bytes(), old)
                    self.assertEqual(json.loads(stdout)['workflow_sha256'], bundles.verify_workflow_bundle(output)['workflow']['sha256'])
                    if os.name == 'posix':
                        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o644)
                    self.assertEqual(list(output.parent.iterdir()), [output])
                    output.unlink()

    def test_create_and_private_dsl_export_work_without_hard_links_when_exclusive_rename_is_supported(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, dsl = root / 'review.s2w', root / 'review.json'
            with patch.object(os, 'link', side_effect=OSError(errno.EOPNOTSUPP, 'no hard links')):
                bundles.create_workflow_bundle(json.loads(EXAMPLE.read_bytes()), bundle)
                report = bundles.export_bundle_dsl(bundle, dsl)
            self.assertTrue(report['valid'])
            self.assertEqual(json.loads(dsl.read_bytes()), json.loads(EXAMPLE.read_bytes()))
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(dsl.stat().st_mode) & 0o077, 0)
            self.assertEqual(set(root.iterdir()), {bundle, dsl})

    def test_exclusive_rename_also_refuses_a_late_delivery(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / 'new.s2w'

            def unsupported_link(_staged, destination):
                destination.write_bytes(b'first delivery')
                raise OSError(errno.EOPNOTSUPP, 'filesystem has no hard links')

            with patch.object(os, 'link', side_effect=unsupported_link):
                with self.assertRaisesRegex(ValueError, 'already exists'):
                    bundles.create_workflow_bundle(json.loads(EXAMPLE.read_bytes()), output)
            self.assertEqual(output.read_bytes(), b'first delivery')
            self.assertEqual(list(root.iterdir()), [output])

    def test_unavailable_filesystem_or_failed_staging_never_falls_back_to_replace(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / 'archive.s2w'
            workflow = json.loads(EXAMPLE.read_bytes())
            with patch.object(os, 'link', side_effect=OSError(errno.EOPNOTSUPP, 'no links')), \
                    patch('skill2workflow._atomic_publish._rename_noreplace', side_effect=OSError(errno.ENOSYS, 'no rename')), \
                    patch.object(os, 'replace', side_effect=AssertionError('unexpected replacement')):
                with self.assertRaisesRegex(ValueError, 'hard links or atomic rename'):
                    bundles.create_workflow_bundle(workflow, output)
            self.assertEqual(list(root.iterdir()), [])
            bundles.create_workflow_bundle(workflow, output)
            old = output.read_bytes()
            workflow['workflow']['description'] = 'a different delivery'
            with patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'not enough space')):
                with self.assertRaises(OSError):
                    bundles.create_workflow_bundle(workflow, output, overwrite=True)
            self.assertEqual(output.read_bytes(), old)
            self.assertEqual(list(root.iterdir()), [output])
