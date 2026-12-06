"""Export the installed runtime's OpenAPI document to stdout, without starting a server."""
import json
import sys

from .app import create_app


def openapi_bytes():
    return (json.dumps(create_app().openapi(), ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


if __name__ == "__main__":
    sys.stdout.buffer.write(openapi_bytes())
