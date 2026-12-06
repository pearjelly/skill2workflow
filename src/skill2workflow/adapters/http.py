"""Direct, bounded HTTP transport shared by synchronous and async connectors."""
import atexit
import os
import json
import threading
from contextlib import ExitStack
from http.cookiejar import CookieJar, DefaultCookiePolicy

import anyio
import httpx
from anyio.from_thread import start_blocking_portal


class DiscardCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False


class ResponseTooLarge(ValueError):
    pass


class Transport:
    def __init__(self):
        self.stack = ExitStack()
        self.portal = self.stack.enter_context(start_blocking_portal(name="workflow-http"))
        self.client = httpx.AsyncClient(trust_env=False, follow_redirects=False, http2=True,
                                        cookies=CookieJar(policy=DiscardCookies()),
                                        limits=httpx.Limits(max_connections=256, max_keepalive_connections=64))
        self.stack.callback(self.portal.call, self.client.aclose)

    async def request(self, method, url, headers, body, timeout, limit, sse_id=None):
        # Explicit Request avoids ambient cookies, credentials and proxy configuration.
        # Reading raw bytes also keeps compressed responses within the wire-size limit.
        fields = [(key.encode("ascii"), val.encode("latin1")) for key, val in headers.items()]
        request = httpx.Request(method, url, headers=fields, content=body,
                                extensions={"timeout": httpx.Timeout(timeout).as_dict()})
        with anyio.fail_after(timeout):
            response = await self.client.send(request, stream=True, follow_redirects=False)
            try:
                if sse_id is not None and response.headers.get("content-type", "").split(";")[0] == "text/event-stream":
                    # Stop at the matching JSON-RPC reply even when the server keeps the session open.
                    lines = []
                    total = 0
                    buffer = bytearray()
                    async for chunk in response.aiter_raw():
                        total += len(chunk)
                        if total > limit:
                            raise ResponseTooLarge()
                        buffer.extend(chunk)
                        while b"\n" in buffer:
                            line, _, tail = buffer.partition(b"\n")
                            buffer = tail
                            line = line.rstrip(b"\r")
                            if line.startswith(b"data:"):
                                lines.append(bytes(line[5:]).lstrip(b" "))
                            elif not line and lines:
                                raw = b"\n".join(lines)
                                lines.clear()
                                message = json.loads(raw)
                                if message.get("id") == sse_id and ("result" in message or "error" in message):
                                    return response.status_code, dict(response.headers), raw
                    raise ValueError("MCP stream ended before the reply")
                data = bytearray()
                async for chunk in response.aiter_raw():
                    if len(data) + len(chunk) > limit:
                        raise ResponseTooLarge()
                    data.extend(chunk)
                return response.status_code, {k.decode("ascii"): v.decode("latin1") for k, v in response.headers.raw}, bytes(data)
            finally:
                await response.aclose()


_lock = threading.Lock()
_shared = None


def transport():
    global _shared
    with _lock:
        if _shared is None or _shared[0] != os.getpid():
            _shared = os.getpid(), Transport()
        return _shared[1]


def _close():
    global _shared
    if _shared and _shared[0] == os.getpid():
        _shared[1].stack.close()
    _shared = None


atexit.register(_close)


def request_bytes(method, url, headers, body, timeout, limit, sse_id=None):
    pool = transport()
    from ..engine.io_window import request
    from ..api.tracing import client_headers
    with client_headers(method, headers) as traced:
        return request(pool.portal, pool.request, method, url, traced, body, timeout, limit, sse_id)
