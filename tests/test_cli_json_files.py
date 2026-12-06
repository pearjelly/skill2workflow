"""Bounded descriptor reads for ordinary CLI JSON files, including link races."""

import errno
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from skill2workflow import cli
from tests.support.file_races import append_bytes, fifo_child, mutate_on_open, mutate_on_read
from tests.support.state import StateWorkspaceTestCase


class CliJsonFileTests(StateWorkspaceTestCase):
    def assert_closed(self, descriptor):
        with self.assertRaises(OSError) as error:
            os.fstat(descriptor)
        self.assertEqual(error.exception.errno, errno.EBADF)

    @skipUnless(hasattr(os, "mkfifo"), "named pipes unavailable on this platform")
    def test_real_fifo_refuses_validate_and_publication_without_hanging_or_state(self):
        source, state = self.root / "input.json", self.root / "state"
        os.mkfifo(source)
        for arguments in (["validate", str(source)],
                          ["publish", str(source), "--state-dir", str(state), "--storage", "json"],
                          ["publish", str(source), "--state-dir", str(state), "--storage", "sqlite"]):
            with self.subTest(command=arguments):
                result = fifo_child(self, source, arguments, swap="direct", timeout=3)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "JSON document must be a regular file\n")
                self.assertFalse(state.exists())

    @skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "nonblocking named pipes unavailable")
    def test_fifo_substituted_after_stat_is_rejected_without_blocking(self):
        source = self.root / "input.json"
        source.write_text("{}", encoding="utf-8")
        result = fifo_child(self, source, ["validate", str(source)], swap="after-stat", timeout=3)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "JSON document must be a regular file\n")

    def test_directory_and_device_inputs_are_fixed_refusals(self):
        for source in (self.root, Path(os.devnull)):
            with self.subTest(source=str(source)), self.assertRaisesRegex(ValueError, "^JSON document must be a regular file$"):
                cli._load_json(source)

    def test_regular_files_and_symlinks_preserve_json_types_and_content(self):
        values = [None, False, 0, 1.5, 9007199254740993, "跨团队 🧭", [], {"nested": [True, None, "unchanged"]}]
        source, link = self.root / "input.json", self.root / "linked.json"
        link.symlink_to(source)
        for value in values:
            original = json.dumps(value, ensure_ascii=False).encode("utf-8")
            source.write_bytes(original)
            for path in (source, link):
                with self.subTest(value=value, linked=path == link):
                    actual = cli._load_json(path)
                    self.assertEqual(actual, value)
                    self.assertEqual(type(actual), type(value))
                    self.assertEqual(source.read_bytes(), original)
                    self.assertTrue(link.is_symlink())

    def test_exact_byte_limit_remains_accepted_and_oversize_never_opens(self):
        source = self.root / "input.json"
        source.write_bytes(b'"' + b"x" * (cli.MAX_CLI_JSON_DOCUMENT_BYTES - 2) + b'"')
        self.assertEqual(len(cli._load_json(source)), cli.MAX_CLI_JSON_DOCUMENT_BYTES - 2)
        with source.open("ab") as stream:
            stream.write(b" ")
        with patch("os.open", side_effect=AssertionError("oversize file opened")) as opened:
            with self.assertRaisesRegex(ValueError, "JSON document exceeds"):
                cli._load_json(source)
        opened.assert_not_called()

    def test_replacement_before_open_is_refused_without_reading_and_closes_descriptor(self):
        source, other = self.root / "input.json", self.root / "replacement.json"
        source.write_text('{"old":1}', encoding="utf-8")
        other.write_text('{"private-reader-canary":2}', encoding="utf-8")
        with mutate_on_open(source, lambda: other.replace(source)) as descriptors, \
                patch("os.read", side_effect=AssertionError("replacement read")):
            with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                cli._load_json(source)
        self.assertEqual(len(descriptors), 1)
        self.assert_closed(descriptors[0])

    def test_growth_at_open_obeys_descriptor_size_before_reading(self):
        source = self.root / "input.json"
        source.write_text("{}", encoding="utf-8")
        def grow():
            with source.open("r+b") as stream:
                stream.truncate(cli.MAX_CLI_JSON_DOCUMENT_BYTES + 1)

        with mutate_on_open(source, grow) as descriptors, \
                patch("os.read", side_effect=AssertionError("oversize descriptor read")):
            with self.assertRaisesRegex(ValueError, "JSON document exceeds"):
                cli._load_json(source)
        self.assert_closed(descriptors[0])

    def test_replacement_or_link_retarget_after_read_is_refused(self):
        for linked in (False, True):
            with self.subTest(linked=linked), TemporaryDirectory() as tmp:
                original, other, source = Path(tmp) / "original.json", Path(tmp) / "other.json", Path(tmp) / "input.json"
                original.write_text('{"old":1}', encoding="utf-8")
                other.write_text('{"private-reader-canary":2}', encoding="utf-8")
                if linked:
                    source.symlink_to(original)
                else:
                    original.replace(source)
                def replace_source(linked=linked, source=source, other=other):
                    if linked:
                        source.unlink()
                        source.symlink_to(other)
                    else:
                        other.replace(source)

                with mutate_on_read(source, replace_source):
                    with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                        cli._load_json(source)

    def test_inplace_change_is_refused_even_when_size_is_unchanged(self):
        source = self.root / "input.json"
        source.write_text('{"value":1}', encoding="utf-8")
        before = source.stat()

        def rewrite():
            source.write_text('{"value":2}', encoding="utf-8")
            os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1000000000))

        with mutate_on_read(source, rewrite):
            with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                cli._load_json(source)

    def test_read_failure_closes_the_descriptor(self):
        source = self.root / "input.json"
        source.write_text("{}", encoding="utf-8")
        with mutate_on_open(source) as descriptors, patch("os.read", side_effect=OSError(errno.EIO, "synthetic read failure")):
            with self.assertRaises(OSError) as refusal:
                cli._load_json(source)
        self.assertEqual(refusal.exception.errno, errno.EIO)
        self.assert_closed(descriptors[0])

    def test_growth_during_reads_never_consumes_more_than_the_byte_window(self):
        source = self.root / "input.json"
        source.write_text("{}", encoding="utf-8")
        with mutate_on_read(source, lambda: append_bytes(source, b"x" * cli.MAX_CLI_JSON_DOCUMENT_BYTES)) as returned:
            with self.assertRaisesRegex(ValueError, "JSON document exceeds"):
                cli._load_json(source)
        self.assertTrue(returned)
        self.assertLessEqual(sum(returned), cli.MAX_CLI_JSON_DOCUMENT_BYTES + 1)

    def test_path_removed_after_read_receives_a_fixed_change_refusal(self):
        source = self.root / "input.json"
        source.write_text("{}", encoding="utf-8")
        with mutate_on_read(source, source.unlink):
            with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                cli._load_json(source)

    def test_success_and_decoder_refusals_close_the_descriptor(self):
        for raw in (b"{}", b"{", b"\xff"):
            with self.subTest(raw=raw), TemporaryDirectory() as tmp:
                source = Path(tmp) / "input.json"
                source.write_bytes(raw)
                with mutate_on_open(source) as descriptors:
                    if raw == b"{}":
                        self.assertEqual(cli._load_json(source), {})
                    else:
                        with self.assertRaises(ValueError):
                            cli._load_json(source)
                self.assertEqual(len(descriptors), 1)
                self.assert_closed(descriptors[0])
