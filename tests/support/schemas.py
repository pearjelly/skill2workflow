"""Read the same standalone contracts that the repository exports."""

from copy import deepcopy
from functools import cache
import json
from pathlib import Path


@cache
def _response_schemas():
    from scripts.response_schemas import responses

    return responses()


def load_schema(name):
    response = _response_schemas().get(name)
    if response is not None:
        return deepcopy(response)
    return json.loads((Path(__file__).resolve().parents[2] / "schemas" / name).read_bytes())
