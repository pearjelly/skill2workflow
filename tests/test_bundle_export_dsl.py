"""The reviewer receives the verified DSL bytes, never a re-serialization."""
import hashlib
import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

from tests.support.bundles import archive_members, pack_archive, pack_digest_matched, replace_archive_after_read
from tests.support.state import StateWorkspaceTestCase
from skill2workflow import bundles
from tests.test_approval_review import _invoke


EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/workflows/sales-follow-up.workflow.json'


class BundleDslExportTests(StateWorkspaceTestCase):
    def setUp(self):
        self.bundle = self.root / 'review.s2w'
        self.output = self.root / 'review.workflow.json'
        self.workflow = json.loads(EXAMPLE.read_bytes())
        self.workflow['workflow']['description'] = 'private-handoff-value'
        bundles.create_workflow_bundle(self.workflow, self.bundle)

    def export(self, *args):
        return _invoke(['bundle-export-dsl', str(self.bundle), '-o', str(self.output), *args])

    def test_verified_noncanonical_bytes_and_pin_come_from_one_read(self):
        manifest = json.loads(archive_members(self.bundle)["manifest.json"])
        payload = (json.dumps(self.workflow, indent=3) + '\r\n').encode()
        pack_digest_matched(self.bundle, manifest, payload, workflow_first=True)
        verified = bundles.verify_workflow_bundle(self.bundle)
        self.assertTrue(verified['valid'])
        with replace_archive_after_read(b'a newer delivery') as reader:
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
        err = self.export().refusal(self)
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
        members = archive_members(self.bundle)
        pack_archive(self.bundle, manifest=members["manifest.json"], workflow=members["workflow.json"] + b" ")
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
        err = self.export().refusal(self)
        self.assertNotIn("private-file", err)
        self.assertFalse(self.output.parent.exists())
