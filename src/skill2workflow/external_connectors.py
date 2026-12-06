"""Explicit external connector fixture loading."""

from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

from .security.safe_io import read_stable_regular_file
from .adapters.process import RPCProcess
from .connectors import ExternalConnector, ConnectorExecutionError
from .credentials import CredentialResolutionError


MAX_EXTERNAL_CONNECTOR_FIXTURE_BYTES = 2 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024


def load_external_connector(path: Path) -> ExternalConnector:
    """Pin one stable fixture source and run each invocation in a fresh child."""
    path = Path(path).absolute()
    source = base64.b64encode(_read_fixture_source(path).encode()).decode("ascii")
    worker = Path(__file__).with_name("adapters") / "_fixture.py"
    command = [sys.executable, "-I", str(worker)]
    contract = {}

    def call(method, binding=None, context=None, provider=None):
        params = {"source": source, "filename": path.name, "binding": binding, "context": context}
        allowed = set()
        denied = []
        secrets = set()
        if method == "execute" and contract.get("supports_handles") and isinstance(binding, dict):
            bindings = binding.get("credentials", [])
            if isinstance(bindings, list):
                allowed = {r["handle"] for r in bindings if isinstance(r, dict) and
                           isinstance(r.get("handle"), str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", r["handle"])
                           and r.get("target") in contract.get("targets", [])}

        def resolve(frame):
            args = frame.get("params")
            handle = args.get("handle") if isinstance(args, dict) else None
            if frame.get("method") != "credentials/resolve" or not isinstance(handle, str) or handle not in allowed:
                raise ValueError("fixture requested an undeclared credential")
            response = {"jsonrpc": "2.0", "id": frame["id"]}
            try:
                if provider is None:
                    raise CredentialResolutionError("unavailable")
                value = provider.resolve(handle)
                if not isinstance(value, str) or not value:
                    raise CredentialResolutionError("unavailable")
                secrets.add(value)
                response["result"] = value
            except CredentialResolutionError:
                denied.append(handle)
                response["error"] = {"code": -32003, "message": "credential unavailable"}
            return response

        with RPCProcess(command, timeout=15, live_fixture=True) as peer:
            reply = peer.exchange({"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                                  callback=resolve if method == "execute" else None)
        if "error" in reply:
            if method == "describe":
                if reply["error"].get("code") == -32001:
                    raise ValueError(f"external connector file has invalid Python syntax: {path}")
                raise ValueError("external connector fixture requires MANIFEST and callable entrypoints")
            if denied:
                raise ConnectorExecutionError(f"credential handle not found: {denied[0]}")
            raise ConnectorExecutionError("external connector execution failed")
        result = reply["result"]
        if secrets and _contains_credential(result, secrets):
            raise ConnectorExecutionError("external connector returned credential material")
        return result

    descriptor = call("describe")
    manifest = descriptor["manifest"]
    contract = manifest.get("credential_contract", {})
    def execute(binding, credential_provider=None, context=None):
        return call("execute", binding, context, credential_provider)

    def preflight(binding, context=None):
        return call("preflight", binding, context)

    return ExternalConnector(manifest, execute, preflight if descriptor.get("preflight") else None)


def _contains_credential(value, secrets):
    if isinstance(value, dict):
        return any(_contains_credential(k, secrets) or _contains_credential(v, secrets) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_credential(v, secrets) for v in value)
    return isinstance(value, str) and any(secret in value for secret in secrets)


def _read_fixture_source(path: Path) -> str:
    raw = read_stable_regular_file(path, label="external connector file", max_bytes=MAX_EXTERNAL_CONNECTOR_FIXTURE_BYTES,
                                   oversized_message=f"external connector file exceeds {MAX_EXTERNAL_CONNECTOR_FIXTURE_BYTES} bytes",
                                   owner_only=False)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"external connector file must be UTF-8: {path}") from error
