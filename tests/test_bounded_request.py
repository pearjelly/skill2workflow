from http.client import HTTPConnection
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

import anyio
from starlette.requests import Request

from skill2workflow.api.app import RequestBody
from skill2workflow.webhooks import WebhookError
from tests.support.runtime import serving
from tests.test_service import AUTH_TOKEN, _service_config


class BoundedBodyTests(IsolatedAsyncioTestCase):
    @staticmethod
    def body(*chunks):
        frames = iter({"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
                      for i, chunk in enumerate(chunks))

        async def receive():
            return next(frames)

        return RequestBody(Request({"type": "http"}, receive))

    async def test_complete_single_frame_reuses_its_bytes_and_checks_the_end_of_stream(self):
        data = b"x" * 65536
        one = self.body(data)
        self.assertTrue(await anyio.to_thread.run_sync(one.read, len(data)) is data, "complete ASGI frames should retain their bytes")
        many = self.body(data[:2], data[2:7], data[7:])
        self.assertEqual(await anyio.to_thread.run_sync(many.read, len(data)), data)
        with self.assertRaisesRegex(WebhookError, "exceeds declared length"):
            await anyio.to_thread.run_sync(self.body(data, b"extra").read, len(data))


class BodyAdmissionTests(TestCase):
    def test_release_and_job_reject_bodies_in_their_historical_order(self):
        with TemporaryDirectory() as tmp, serving(_service_config(Path(tmp))) as runtime:
            for route, token, status, message in (
                ("/api/v1/skill-compiles", None, 401, b"authentication required"),
                ("/api/v1/skill-compiles", AUTH_TOKEN, 400, b"skill compile body is malformed"),
                ("/api/v1/triggers/wf/1?bad=1", AUTH_TOKEN, 400, b"invalid job submission query"),
                ("/api/v1/triggers/wf/1", AUTH_TOKEN, 400, b"transfer encoding is not supported"),
                ("/webhooks/wf/1", AUTH_TOKEN, 400, b"transfer encoding is not supported"),
            ):
                with self.subTest(route=route, status=status), closing(HTTPConnection(*runtime.server_address)) as peer:
                    headers = {"Transfer-Encoding": "chunked"}
                    if token:
                        headers["Authorization"] = "Bearer " + token
                    peer.request("POST", route, b"0\r\n\r\n", headers)
                    result = peer.getresponse()
                    self.assertEqual(result.status, status)
                    self.assertIn(message, result.read())
            self.assertEqual(runtime.control_plane.list_runs(), [])

    def test_gateway_buffers_complete_json_before_forwarding_the_upstream_status(self):
        from skill2workflow.client.transport import MAX_SERVICE_ACTION_RESPONSE_BYTES
        from tests.support.http import json_peer, workspace_gateway, workspace_request
        path = "/api/v1/jobs/job_" + "a" * 32
        limit = MAX_SERVICE_ACTION_RESPONSE_BYTES
        for size, status, expected in ((limit, 401, 401), (limit + 1, 200, 502), (limit + 1, 401, 502)):
            body = b'"' + b"x" * (size - 2) + b'"'
            upstream = json_peer("GET", body, status=status, headers={"WWW-Authenticate": "Bearer"})
            with self.subTest(size=size, status=status), workspace_gateway(upstream) as port:
                code, headers, data = workspace_request(port, "GET", path)
                self.assertEqual(code, expected)
                if code == 401:
                    self.assertEqual((data, headers["WWW-Authenticate"]), (body, "Bearer"))
                else:
                    self.assertEqual(data, b'{"error":"service response unavailable"}')
                    self.assertNotIn("WWW-Authenticate", headers)
