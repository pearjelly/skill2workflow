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
