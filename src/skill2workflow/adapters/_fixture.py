"""Child-side adapter for the explicitly supplied Python fixture."""
import base64
import json
import os
import sys
import types
from pathlib import Path

# Isolated Python mode omits the source checkout. Add only this distribution.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from skill2workflow.credentials import CredentialResolutionError  # noqa: E402

reader = sys.stdin.buffer
writer = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())


def write(message):
    writer.write(json.dumps({"jsonrpc": "2.0", **message}, allow_nan=False, separators=(",", ":")).encode() + b"\n")
    writer.flush()


class CredentialProxy:
    def resolve(self, handle):
        write({"id": "credential", "method": "credentials/resolve", "params": {"handle": handle}})
        response = json.loads(reader.readline(4 * 1024 * 1024))
        if "error" in response:
            raise CredentialResolutionError(f"credential handle not found: {handle}")
        return response["result"]


def main():
    request = json.loads(reader.readline(4 * 1024 * 1024))
    arguments = request["params"]
    path = arguments["filename"]
    module = types.ModuleType("_skill2workflow_fixture")
    module.__file__ = path
    module.__package__ = ""
    try:
        code = compile(base64.b64decode(arguments["source"], validate=True), path, "exec")
    except SyntaxError:
        write({"id": request["id"], "error": {"code": -32001, "message": "invalid syntax"}})
        return
    try:
        exec(code, module.__dict__)
        if not isinstance(getattr(module, "MANIFEST", None), dict) or not callable(getattr(module, "execute", None)):
            raise ValueError("invalid fixture")
        preflight = getattr(module, "preflight", None)
        if preflight is not None and not callable(preflight):
            raise ValueError("invalid preflight")
        operation = request["method"]
        if operation == "describe":
            result = {"manifest": module.MANIFEST, "preflight": bool(preflight)}
        elif operation == "preflight":
            result = preflight(arguments["binding"], context=arguments.get("context"))
        elif operation == "execute":
            result = module.execute(arguments["binding"], context=arguments.get("context"), credential_provider=CredentialProxy())
        else:
            raise ValueError("invalid operation")
        write({"id": request["id"], "result": result})
    except Exception:
        write({"id": request["id"], "error": {"code": -32000, "message": "fixture operation failed"}})


if __name__ == "__main__":
    main()
