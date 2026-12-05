"""The reviewer receives the verified DSL bytes, never a re-serialization."""
import hashlib
import json
import os
import stat
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundles
from tests.test_approval_review import _invoke


EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/workflows/sales-follow-up.workflow.json'


class BundleDslExportTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root / 'review.s2w'
        self.output = self.root / 'review.workflow.json'
        self.workflow = json.loads(EXAMPLE.read_bytes())
        self.workflow['workflow']['description'] = 'private-handoff-value'
        bundles.create_workflow_bundle(self.workflow, self.bundle)

    def export(self, *args):
        return _invoke(['bundle-export-dsl', str(self.bundle), '-o', str(self.output), *args])

    def test_verified_noncanonical_bytes_and_pin_come_from_one_read(self):
        with zipfile.ZipFile(self.bundle) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        payload = (json.dumps(self.workflow, indent=3) + '\r\n').encode()
        metadata = {'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        manifest['workflow'].update(metadata)
        manifest['files'][0].update(metadata)
        with zipfile.ZipFile(self.bundle, 'w') as archive:
            archive.writestr('workflow.json', payload)
            archive.writestr('manifest.json', json.dumps(manifest))
        verified = bundles.verify_workflow_bundle(self.bundle)
        self.assertTrue(verified['valid'])
        read = bundles._read_bundle_bytes

        def read_original(path):
            raw = read(path)
            self.bundle.write_bytes(b'a newer delivery')
            return raw

        with patch.object(bundles, '_read_bundle_bytes', side_effect=read_original) as reader:
            code, out, err = self.export('--expected-bundle-sha256', verified['bundle_sha256'])
        reader.assert_called_once_with(self.bundle)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out), verified)
        self.assertNotIn('private-handoff-value', out)
        self.assertEqual(self.output.read_bytes(), payload)
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(self.output.stat().st_mode) & 0o077, 0)
        self.assertEqual(set(self.root.iterdir()), {self.bundle, self.output})

    def test_bundle_and_pin_admission_precede_any_output(self):
        raw = self.bundle.read_bytes()
        for bad, pin, message in [(raw, 'invalid', '64 lowercase'), (raw, '0'*64, 'reviewed archive'),
                                  (b'private-bad-archive', None, 'verification failed')]:
            with self.subTest(message=message):
                self.bundle.write_bytes(bad)
                with patch('skill2workflow._atomic_publish.tempfile.NamedTemporaryFile', side_effect=AssertionError('early write')):
                    code, out, err = self.export(*(['--expected-bundle-sha256', pin] if pin else []))
                self.assertEqual((code, out), (1, ""))
                self.assertIn(message, err)
                self.assertNotIn("private-", err)
                self.assertEqual(set(self.root.iterdir()), {self.bundle})

    def test_existing_output_and_late_destination_are_never_replaced(self):
        raw = self.bundle.read_bytes()
        self.output.symlink_to(self.bundle)
        code, out, err = self.export()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already exists", err)
        self.assertTrue(self.output.is_symlink())
        self.assertEqual(self.bundle.read_bytes(), raw)
        self.output.unlink()
        link = os.link

        def competing_writer(staged, destination):
            self.output.write_bytes(b'newer local draft')
            return link(staged, destination)

        with patch.object(bundles.os, 'link', side_effect=competing_writer):
            code, out, err = self.export()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already exists", err)
        self.assertEqual(self.output.read_bytes(), b'newer local draft')
        self.assertEqual(set(self.root.iterdir()), {self.bundle, self.output})

    def test_matching_archive_pin_does_not_bypass_member_verification(self):
        with zipfile.ZipFile(self.bundle) as archive:
            manifest = archive.read('manifest.json')
            workflow = archive.read('workflow.json')
        with zipfile.ZipFile(self.bundle, 'w') as archive:
            archive.writestr('manifest.json', manifest)
            archive.writestr('workflow.json', workflow + b' ')
        pin = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        code, out, err = self.export('--expected-bundle-sha256', pin)
        self.assertEqual((code, out, err), (1, '', 'workflow bundle verification failed\n'))
        self.assertEqual(set(self.root.iterdir()), {self.bundle})

    def test_staging_failure_and_missing_parent_leave_no_partial_output(self):
        with patch.object(bundles.os, 'fsync', side_effect=OSError('private-error')):
            code, out, err = self.export()
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn("private-error", err)
        self.assertEqual(set(self.root.iterdir()), {self.bundle})
        self.output = self.root / 'missing' / 'private-file'
        code, out, err = self.export()
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn("private-file", err)
        self.assertFalse(self.output.parent.exists())
