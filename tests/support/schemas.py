"""Read the same standalone contracts that the repository exports."""

from functools import cache
import json


@cache
def _published_files():
    from scripts.export_contracts import standalone_files

    return standalone_files()


def load_schema(name):
    return json.loads(_published_files()[name])
