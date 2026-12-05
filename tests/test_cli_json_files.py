"""Bounded descriptor reads for ordinary CLI JSON files, including link races."""

import errno
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import skill2workflow
from skill2workflow import cli


PACKAGE_PARENT = Path(skill2workflow.__file__).resolve().parent.parent
CHILD = '''import json,os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from skill2workflow.cli import main
source=Path(sys.argv[2])
if sys.argv[4]=="swap":
    real_stat=Path.stat
    swapped=False
    def stat_then_swap(path,*args,**kwargs):
        global swapped
        result=real_stat(path,*args,**kwargs)
        if path==source and not swapped:
            swapped=True
            source.unlink()
            os.mkfifo(source)
        return result
    Path.stat=stat_then_swap
raise SystemExit(main(json.loads(sys.argv[3])))
'''


class CliJsonFileTests(TestCase):
    def assert_closed(self, descriptor):
        with self.assertRaises(OSError) as error:
            os.fstat(descriptor)
        self.assertEqual(error.exception.errno, errno.EBADF)

    def invoke_child(self, source, arguments, *, swap=False):
        try:
            return subprocess.run(
                [sys.executable, "-I", "-c", CHILD, str(PACKAGE_PARENT), str(source),
                 json.dumps(arguments), "swap" if swap else "direct"],
                cwd=str(source.parent), capture_output=True, text=True, timeout=3,
            )
        except subprocess.TimeoutExpired:
            # subprocess.run kills and reaps this single CLI child on timeout.
            self.fail("CLI JSON read blocked on a non-regular source")

    @skipUnless(hasattr(os, "mkfifo"), "named pipes unavailable on this platform")
    def test_real_fifo_refuses_validate_and_publication_without_hanging_or_state(self):
        with TemporaryDirectory() as tmp:
            source, state = Path(tmp) / "input.json", Path(tmp) / "state"
            os.mkfifo(source)
            for arguments in (["validate", str(source)],
                              ["publish", str(source), "--state-dir", str(state), "--storage", "json"],
                              ["publish", str(source), "--state-dir", str(state), "--storage", "sqlite"]):
                with self.subTest(command=arguments):
                    result = self.invoke_child(source, arguments)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(result.stderr, "JSON document must be a regular file\n")
                    self.assertFalse(state.exists())

    @skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "nonblocking named pipes unavailable")
    def test_fifo_substituted_after_stat_is_rejected_without_blocking(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text("{}", encoding="utf-8")
            result = self.invoke_child(source, ["validate", str(source)], swap=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "JSON document must be a regular file\n")

    def test_directory_and_device_inputs_are_fixed_refusals(self):
        with TemporaryDirectory() as tmp:
            for source in (Path(tmp), Path(os.devnull)):
                with self.subTest(source=str(source)), self.assertRaisesRegex(ValueError, "^JSON document must be a regular file$"):
                    cli._load_json(source)

    def test_regular_files_and_symlinks_preserve_json_types_and_content(self):
        values = [None, False, 0, 1.5, 9007199254740993, "跨团队 🧭", [], {"nested": [True, None, "unchanged"]}]
        with TemporaryDirectory() as tmp:
            source, link = Path(tmp) / "input.json", Path(tmp) / "linked.json"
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
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_bytes(b'"' + b"x" * (cli.MAX_CLI_JSON_DOCUMENT_BYTES - 2) + b'"')
            self.assertEqual(len(cli._load_json(source)), cli.MAX_CLI_JSON_DOCUMENT_BYTES - 2)
            with source.open("ab") as stream:
                stream.write(b" ")
            with patch("os.open", side_effect=AssertionError("oversize file opened")) as opened:
                with self.assertRaisesRegex(ValueError, "JSON document exceeds"):
                    cli._load_json(source)
            opened.assert_not_called()

    def test_replacement_before_open_is_refused_without_reading_and_closes_descriptor(self):
        with TemporaryDirectory() as tmp:
            source, other = Path(tmp) / "input.json", Path(tmp) / "replacement.json"
            source.write_text('{"old":1}', encoding="utf-8")
            other.write_text('{"private-reader-canary":2}', encoding="utf-8")
            real_open, descriptors = os.open, []

            def replace_before_open(path, flags, *args, **kwargs):
                other.replace(source)
                descriptor = real_open(path, flags, *args, **kwargs)
                descriptors.append(descriptor)
                return descriptor

            with patch("os.open", side_effect=replace_before_open), patch("os.read", side_effect=AssertionError("replacement read")):
                with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                    cli._load_json(source)
            self.assertEqual(len(descriptors), 1)
            self.assert_closed(descriptors[0])

    def test_growth_at_open_obeys_descriptor_size_before_reading(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text("{}", encoding="utf-8")
            real_open, descriptors = os.open, []

            def grow_before_open(path, flags, *args, **kwargs):
                with source.open("r+b") as stream:
                    stream.truncate(cli.MAX_CLI_JSON_DOCUMENT_BYTES + 1)
                descriptor = real_open(path, flags, *args, **kwargs)
                descriptors.append(descriptor)
                return descriptor

            with patch("os.open", side_effect=grow_before_open), patch("os.read", side_effect=AssertionError("oversize descriptor read")):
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
                real_read, changed = os.read, []

                def read_then_replace(descriptor, size, changed=changed, linked=linked, other=other, real_read=real_read, source=source):
                    raw = real_read(descriptor, size)
                    if not changed:
                        changed.append(True)
                        if linked:
                            source.unlink()
                            source.symlink_to(other)
                        else:
                            other.replace(source)
                    return raw

                with patch("os.read", side_effect=read_then_replace):
                    with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                        cli._load_json(source)

    def test_inplace_change_is_refused_even_when_size_is_unchanged(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text('{"value":1}', encoding="utf-8")
            before, real_read, changed = source.stat(), os.read, []

            def read_then_write(descriptor, size):
                raw = real_read(descriptor, size)
                if not changed:
                    changed.append(True)
                    source.write_text('{"value":2}', encoding="utf-8")
                    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1000000000))
                return raw

            with patch("os.read", side_effect=read_then_write):
                with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                    cli._load_json(source)

    def test_read_failure_closes_the_descriptor(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text("{}", encoding="utf-8")
            real_open, descriptors = os.open, []

            def track_open(*args, **kwargs):
                descriptor = real_open(*args, **kwargs)
                descriptors.append(descriptor)
                return descriptor

            with patch("os.open", side_effect=track_open), patch("os.read", side_effect=OSError(errno.EIO, "synthetic read failure")):
                with self.assertRaises(OSError) as refusal:
                    cli._load_json(source)
            self.assertEqual(refusal.exception.errno, errno.EIO)
            self.assert_closed(descriptors[0])

    def test_growth_during_reads_never_consumes_more_than_the_byte_window(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text("{}", encoding="utf-8")
            real_read, sizes, returned = os.read, [], []

            def read_then_grow(descriptor, size):
                raw = real_read(descriptor, size)
                if not sizes:
                    with source.open("ab") as stream:
                        stream.write(b"x" * cli.MAX_CLI_JSON_DOCUMENT_BYTES)
                sizes.append(size)
                returned.append(len(raw))
                return raw

            with patch("os.read", side_effect=read_then_grow):
                with self.assertRaisesRegex(ValueError, "JSON document exceeds"):
                    cli._load_json(source)
            self.assertTrue(sizes)
            self.assertLessEqual(sum(returned), cli.MAX_CLI_JSON_DOCUMENT_BYTES + 1)

    def test_path_removed_after_read_receives_a_fixed_change_refusal(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.json"
            source.write_text("{}", encoding="utf-8")
            real_read, changed = os.read, []

            def read_then_remove(descriptor, size):
                raw = real_read(descriptor, size)
                if not changed:
                    changed.append(True)
                    source.unlink()
                return raw

            with patch("os.read", side_effect=read_then_remove):
                with self.assertRaisesRegex(ValueError, "^JSON document changed while being read$"):
                    cli._load_json(source)

    def test_success_and_decoder_refusals_close_the_descriptor(self):
        for raw in (b"{}", b"{", b"\xff"):
            with self.subTest(raw=raw), TemporaryDirectory() as tmp:
                source = Path(tmp) / "input.json"
                source.write_bytes(raw)
                real_open, descriptors = os.open, []

                def track_open(*args, descriptors=descriptors, real_open=real_open, **kwargs):
                    descriptor = real_open(*args, **kwargs)
                    descriptors.append(descriptor)
                    return descriptor

                with patch("os.open", side_effect=track_open):
                    if raw == b"{}":
                        self.assertEqual(cli._load_json(source), {})
                    else:
                        with self.assertRaises(ValueError):
                            cli._load_json(source)
                self.assertEqual(len(descriptors), 1)
                self.assert_closed(descriptors[0])
