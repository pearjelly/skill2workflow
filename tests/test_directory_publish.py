import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from skill2workflow._directory_publish import publish_directory


class DirectoryPublicationTests(TestCase):
    def test_publishes_whole_directory_without_copying(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged, output = root / "staged", root / "new #目录"
            staged.mkdir()
            (staged / "data").write_bytes(b"verified")
            identity = staged.stat().st_ino

            publish_directory(staged, output, "output directory")

            self.assertFalse(staged.exists())
            self.assertEqual(output.stat().st_ino, identity)
            self.assertEqual((output / "data").read_bytes(), b"verified")

    def test_preserves_file_and_dangling_symlink_at_destination(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged, occupied, dangling = root / "staged", root / "file", root / "link"
            staged.mkdir()
            occupied.write_bytes(b"existing")
            dangling.symlink_to(root / "missing")
            for output in (occupied, dangling):
                with self.subTest(output=output.name):
                    before = output.lstat()
                    with self.assertRaisesRegex(ValueError, "output directory must not already exist"):
                        publish_directory(staged, output, "output directory")
                    self.assertTrue(staged.is_dir())
                    self.assertEqual(output.lstat().st_ino, before.st_ino)
            self.assertEqual(occupied.read_bytes(), b"existing")
            self.assertEqual(dangling.readlink(), root / "missing")

    def test_concurrent_publishers_cannot_replace_the_winner_even_if_empty(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = [root / "first", root / "second"]
            output = root / "output"
            identities = []
            for path in staging:
                path.mkdir()
                identities.append(path.stat().st_ino)
            ready = Barrier(2)

            def publish(path):
                ready.wait(timeout=5)
                try:
                    publish_directory(path, output, "output directory")
                except ValueError as error:
                    self.assertEqual(str(error), "output directory must not already exist")
                    return False
                return True

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(publish, staging))

            self.assertEqual(results.count(True), 1)
            winner = results.index(True)
            self.assertEqual(output.stat().st_ino, identities[winner])
            self.assertFalse(staging[winner].exists())
            self.assertEqual(staging[1 - winner].stat().st_ino, identities[1 - winner])

    def test_unsupported_atomic_publication_never_falls_back_to_rename(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged, output = root / "staged", root / "output"
            staged.mkdir()
            for code in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL, errno.EXDEV):
                with self.subTest(errno=code):
                    with patch("skill2workflow._directory_publish._rename_noreplace", side_effect=OSError(code, "private detail")):
                        with self.assertRaisesRegex(ValueError, "^output directory requires a local filesystem"):
                            publish_directory(staged, output, "output directory")
                    self.assertTrue(staged.is_dir())
                    self.assertFalse(output.exists())
