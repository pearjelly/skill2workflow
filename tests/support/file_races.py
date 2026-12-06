"""Mutate a real file between its initial inspection and descriptor open."""
import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


@contextmanager
def mutate_on_open(path, mutate, *, allow_basename=False):
    real_open = os.open
    changed = False

    def open_after_mutation(name, flags, *args, **kwargs):
        nonlocal changed
        opening = Path(name)
        if not changed and (opening == path or allow_basename and opening == Path(path.name)):
            changed = True
            mutate()
        return real_open(name, flags, *args, **kwargs)

    with patch("os.open", side_effect=open_after_mutation):
        yield
    if not changed:
        raise AssertionError(f"race fixture did not reach the open of {path.name}")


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
