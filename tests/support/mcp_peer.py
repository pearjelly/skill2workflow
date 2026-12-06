"""A loopback/stdio MCP fixture. Persist the wire messages across adapter sessions."""
import json
import sys
from pathlib import Path


def reply(message, journal):
    with journal.open("a", encoding="utf-8") as handle:
        print(json.dumps(message), file=handle)
    method = message["method"]
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
    elif method == "notifications/initialized":
        return None
    elif method == "tools/call":
        params = message["params"]
        output = {"item/id": params["arguments"].get("item")} if params["name"] == "lookup" else {"reserved": True}
        result = {"structuredContent": output}
    else:
        raise AssertionError("unexpected RPC method")
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


if __name__ == "__main__":
    for line in sys.stdin:
        response = reply(json.loads(line), Path(sys.argv[1]))
        if response is not None:
            print(json.dumps(response), flush=True)
