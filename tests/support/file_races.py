"""Inject and observe changes around real descriptor opens and reads."""
import json
import os
import stat
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch


@contextmanager
def competing_directory(case, destination, *siblings):
    """Create a real competing destination at the caller's publication boundary."""
    inodes = []

    def occupy(*_args):
        destination.mkdir()
        inodes.append(destination.stat().st_ino)

    yield occupy
    case.assertEqual(inodes, [destination.stat().st_ino])
    case.assertEqual(list(destination.iterdir()), [])
    case.assertEqual(set(destination.parent.iterdir()), {destination, *siblings})


@contextmanager
def mutate_on_open(path, mutate=None, *, allow_basename=False, nonblocking=False):
    real_open = os.open
    changed = False
    opened = []

    def open_after_mutation(name, flags, *args, **kwargs):
        nonlocal changed
        opening = Path(name)
        if opening != path and not (allow_basename and opening == Path(path.name)):
            return real_open(name, flags, *args, **kwargs)
        if nonblocking and not flags & os.O_NONBLOCK:
            raise AssertionError("a substituted FIFO would block open")
        if not changed:
            changed = True
            if mutate:
                mutate()
        fd = real_open(name, flags, *args, **kwargs)
        opened.append(fd)
        return fd

    with patch("os.open", side_effect=open_after_mutation):
        yield opened
    if not changed:
        raise AssertionError(f"race fixture did not reach the open of {path.name}")


@contextmanager
def mutate_on_read(path, mutate, *, before=False):
    """Mutate at the first real read of this inode and report the bytes returned."""
    identity = path.stat()
    read = os.read
    sizes = []

    def read_then_record(fd, count):
        if not os.path.samestat(identity, os.fstat(fd)):
            return read(fd, count)
        if before and not sizes:
            mutate()
        data = read(fd, count)
        if not before and not sizes:
            mutate()
        sizes.append(len(data))
        return data

    with patch("os.read", side_effect=read_then_record):
        yield sizes
    if not sizes:
        raise AssertionError(f"race fixture did not reach the read of {path.name}")


def append_bytes(path, data):
    with path.open("ab") as stream:
        stream.write(data)


class BoundedReadChecks:
    """Exercise each public reader at the same three filesystem boundaries."""

    def assert_oversize_refused(self, path, reader, data, error):
        path.write_bytes(data)
        with patch("os.open") as opened, self.assertRaisesRegex(ValueError, error):
            reader(path)
        opened.assert_not_called()

    def assert_growth_refused(self, path, reader, initial, limit, error):
        path.write_text(initial, encoding="utf-8")
        with patch("os.read", return_value=b"x" * (limit + 1)), self.assertRaisesRegex(ValueError, error):
            reader(path)

    def assert_substitution_refused(self, path, reader, contents, error):
        outside, replacement = (path.with_name(name + path.suffix) for name in ("outside", "replacement"))
        outside.write_text(contents[0], encoding="utf-8")
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "regular non-symlink"):
            reader(path)
        path.unlink()
        path.write_text(contents[1], encoding="utf-8")
        replacement.write_text(contents[2], encoding="utf-8")
        with mutate_on_open(path, lambda: replacement.replace(path)), self.assertRaisesRegex(ValueError, error):
            reader(path)


def fifo_child(case, path, arguments=None, *, swap, timeout):
    """Run an installed reader in isolation with the parent's exact package and a hard FIFO deadline."""
    import skill2workflow
    package = Path(skill2workflow.__file__).resolve().parent.parent
    try:
        result = subprocess.run([sys.executable, "-I", __file__, str(package), str(path), swap, json.dumps(arguments)],
                                cwd=path.parent, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        case.fail("the reader blocked on a non-regular source")
    case.assertTrue(stat.S_ISFIFO(path.lstat().st_mode), "the child must exercise the actual FIFO")
    return result


if __name__ == "__main__":
    package, filename, swap, encoded = sys.argv[1:]
    sys.path.insert(0, package)
    path = Path(filename)
    arguments = json.loads(encoded)

    def swap_to_fifo():
        path.unlink()
        os.mkfifo(path, 0o600)

    boundary = nullcontext()
    if swap == "after-stat":
        real_stat = Path.stat

        def stat_then_swap(candidate, *args, **kwargs):
            result = real_stat(candidate, *args, **kwargs)
            if candidate == path and not stat.S_ISFIFO(result.st_mode):
                swap_to_fifo()
            return result
        boundary = patch.object(Path, "stat", stat_then_swap)
    elif swap == "before-open":
        boundary = mutate_on_open(path, swap_to_fifo)
    elif swap != "direct":
        raise ValueError("unknown file race boundary")

    with boundary:
        if arguments is None:
            from skill2workflow.parser import parse_skill_file
            try:
                parse_skill_file(path)
            except ValueError as error:
                print(error)
            else:
                sys.exit(2)
        else:
            from skill2workflow.cli import main
            sys.exit(main(arguments))
