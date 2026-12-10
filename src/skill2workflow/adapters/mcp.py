"""One allowlisted MCP call over a bounded, initialized transport session."""
import json
import time
from contextlib import contextmanager

from .http import request_bytes
from .._json_values import load_bounded_json
from ..connectors import ConnectorExecutionError
from ..domain.expr import valid_data_pointer
from ..domain.pointers import MISSING, lookup

_VERSION = "2025-06-18"
_LIMIT = 1024 * 1024


@contextmanager
def http_session(profile, credentials):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if profile.credential_handle:
        headers["Authorization"] = "Bearer " + credentials.resolve(profile.credential_handle)
    deadline = time.monotonic() + profile.timeout_ms / 1000

    def exchange(msg, expect_reply=True):
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError()
        encoded = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > _LIMIT:
            raise ValueError()
        status, response_headers, raw = request_bytes("POST", profile.endpoint, headers, encoded, seconds, _LIMIT,
                                                      sse_id=msg.get("id"))
        if not 200 <= status < 300:
            raise ValueError()
        if msg.get("method") == "initialize":
            session = {k.lower(): v for k, v in response_headers.items()}.get("mcp-session-id")
            if session is not None:
                if not 1 <= len(session) <= 1024 or any(not 33 <= ord(c) <= 126 for c in session):
                    raise ValueError()
                headers["Mcp-Session-Id"] = session
            headers["MCP-Protocol-Version"] = _VERSION
        return load_bounded_json(raw) if expect_reply else None

    try:
        yield exchange
    finally:
        if "Mcp-Session-Id" in headers:
            try:
                request_bytes("DELETE", profile.endpoint, headers, None, 1, 4096)
            except Exception:
                pass


def call_tool(profile, node, selected, context, credentials):
    binding = node["connector"]
    tool = binding.get("tool")
    if not isinstance(tool, str) or tool not in profile.tools:
        raise ConnectorExecutionError("MCP tool is not allowed")
    if profile.tools[tool] == "side_effect":
        if node.get("side_effect") == "none":
            raise ConnectorExecutionError("MCP tool requires a side-effecting workflow declaration")
        gate = binding.get("approval_gate")
        if not gate or gate not in context.get("_execution", {}).get("approved_gates", []):
            raise ConnectorExecutionError("MCP tool requires a recorded approval")
    arguments = dict(binding.get("arguments", {}))
    for key, path in binding.get("argument_paths", {}).items():
        if not valid_data_pointer(path):
            raise ValueError()
        value = lookup(selected, path)
        if value is MISSING or key in arguments:
            raise ConnectorExecutionError("MCP argument is unavailable")
        arguments[key] = value
    if profile.provider == "mcp_stdio":
        from .process import RPCProcess
        session = RPCProcess(profile.command, profile.timeout_ms / 1000)
    else:
        session = http_session(profile, credentials)
    with session as connection:
        exchange = connection if callable(connection) else connection.exchange
        def rpc(identifier, method, params):
            reply = exchange({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params})
            if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or type(reply.get("id")) is not int
                    or reply["id"] != identifier or "error" in reply or not isinstance(reply.get("result"), dict)):
                raise ConnectorExecutionError("MCP request failed")
            return reply["result"]

        info = rpc(1, "initialize", {"protocolVersion": _VERSION, "capabilities": {},
                                     "clientInfo": {"name": "skill2workflow", "version": "0.1.0"}})
        if info.get("protocolVersion") != _VERSION or "tools" not in info.get("capabilities", {}):
            raise ConnectorExecutionError("MCP server does not support the required protocol")
        exchange({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        result = rpc(2, "tools/call", {"name": tool, "arguments": arguments})
        if result.get("isError"):
            raise ConnectorExecutionError("MCP tool failed")
        if "structuredContent" in result:
            return result["structuredContent"]
        item, = result["content"]
        if item.get("type") != "text":
            raise ValueError()
        return load_bounded_json(item["text"])
