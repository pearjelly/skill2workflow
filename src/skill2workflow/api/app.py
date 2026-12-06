"""Same-origin ASGI control plane with bounded request bodies and isolated I/O lanes."""
import asyncio
import json
import mimetypes
from contextlib import asynccontextmanager, AsyncExitStack
from email.message import Message
from urllib.parse import urlsplit

import anyio
from fastapi import FastAPI, Path, Request
from starlette.requests import ClientDisconnect
from starlette.responses import PlainTextResponse, Response

from .contracts import published_contracts
from .transport import ResourceTransport
from .. import service
from ..service_routes import DISPATCH_ROUTES, ENDPOINTS, NATIVE_READ_PATHS, dispatch
from ..service_routes.handlers import ResourceHandlers
from ..domain.api import (
    CompiledSkill, ContinuationReceipt, GateVote, GraphDocument, Health, Job, NotReady, PublishedTopology, Ready,
    ResumeReceipt, RunApproval, TriggerReceipt, WorkflowReview, WorkflowValidation, WorkspaceAccess,
)
from .notifications import notifications
from .observability import RequestMetrics
from .auth import AccessRegistry
from .jobs import install_jobs
from .sse import events_response
from ..engine.worker_pool import WorkerPool
from .authoring import AUTHORING_ROUTES, AuthoringRoutes
from ..ui import UI_STATIC_FILES, _read_ui_asset, find_ui_root, static_cache_headers


class RequestBody:
    """Read on demand so authentication and size checks precede body consumption."""
    def __init__(self, request):
        self.stream = request.stream()
        self.finished = False

    def read(self, count):
        if self.finished:
            return b""
        self.finished = True
        return anyio.from_thread.run(self._consume, count)

    async def _consume(self, count):
        chunks = bytearray()
        with anyio.fail_after(service.REQUEST_SOCKET_TIMEOUT_SECONDS):
            try:
                async for chunk in self.stream:
                    if len(chunk) + len(chunks) > count:
                        raise service.WebhookError("request body exceeds declared length")
                    chunks.extend(chunk)
            except ClientDisconnect:
                raise service.WebhookError("request body incomplete", status_code=400) from None
        return bytes(chunks)


class Resources(ResourceTransport, AuthoringRoutes, ResourceHandlers):
    def __init__(self, request):
        self.runtime_service = request.scope.get("tenant_runtime", request.app.state.runtime)
        self.authentication = request.scope.get("authentication")
        self.scope = request.scope
        self.command = request.method
        path = request.scope["raw_path"].decode("ascii")
        query = request.scope["query_string"].decode("ascii")
        self.path = path + ("?" + query if query else "")
        self.headers = Message()
        for key, value in request.scope["headers"]:
            self.headers[key.decode("ascii")] = value.decode("latin1")
        self.rfile = RequestBody(request)
        self.response = None

    def _cancel_queued(self, run_id):
        return anyio.from_thread.run(self.scope["workers"].cancel_queued, run_id)

    def _send_bytes(self, status_code, data, content_type="application/json", headers=None):
        self.response = Response(data, status_code=status_code, headers={
            "Content-Type": content_type, "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", **(headers or {}),
        })

    def _write_json(self, status, payload, *, content_type="application/json"):
        data = json.dumps(payload, separators=(",", ":")).encode() if isinstance(payload, dict) else payload
        self._send_bytes(status, data, content_type)

    def handle(self):
        path = urlsplit(self.path).path
        author = AUTHORING_ROUTES.get(path)
        if author and self.command == "POST":
            if self._authenticate():
                getattr(self, author)()
        else:
            dispatch(self, self.command, path)
        return self.response


def create_app(runtime=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.access = AccessRegistry.load(runtime)
        app.state.workspaces = {}
        async with AsyncExitStack() as stack:
            for tenant_id in ["default", *app.state.access.config.workspaces]:
                workspace = runtime
                if tenant_id != "default":
                    paths = app.state.access.config.workspaces[tenant_id]
                    config = paths.service_config(runtime.config, tenant_id)
                    workspace = service.RuntimeService(config, event_logger=runtime.event_logger)
                    stack.callback(workspace.close_storage)
                    workspace._server.server_close()
                    workspace.scheduler.start()
                    stack.callback(workspace.scheduler.stop)
                    workspace._status = "ready"
                pool = WorkerPool(workspace.control_plane, workers=workspace.config.worker_concurrency,
                                  guard_factory=None if workspace.backend else workspace.scheduler.capture_execution_guard)
                stack.push_async_callback(pool.close)
                await pool.start()
                await stack.enter_async_context(notifications(workspace))
                app.state.workspaces[tenant_id] = workspace, pool
            yield

    app = FastAPI(lifespan=lifespan, title="skill2workflow", version=service.__version__, docs_url=None, redoc_url=None)
    app.state.runtime = runtime
    app.add_middleware(RequestMetrics)
    read_lane = anyio.CapacityLimiter(32)
    execution_lane = anyio.CapacityLimiter(64)

    admit = install_jobs(app, Resources)

    @app.get(NATIVE_READ_PATHS["workspace_access"], response_model=WorkspaceAccess)
    async def workspace_access(request: Request):
        resource = Resources(request)
        if not await anyio.to_thread.run_sync(resource._authenticate):
            return resource.response
        return WorkspaceAccess(role=request.scope["grant"].role)

    async def approval_read(request, run_id, waiting_sequence=None):
        from ..engine.signals import current_approval, recorded_vote
        resource = Resources(request)
        if not await anyio.to_thread.run_sync(resource._authenticate):
            return resource.response
        store = resource.runtime_service.control_plane.executor.store
        try:
            if waiting_sequence is None:
                return await anyio.to_thread.run_sync(current_approval, store, run_id, limiter=read_lane)
            return await anyio.to_thread.run_sync(recorded_vote, store, run_id, waiting_sequence,
                                                  request.scope["grant"].actor_id, limiter=read_lane)
        except FileNotFoundError:
            resource._send_json(404, {"error": "run not found"})
        except (KeyError, TypeError, ValueError, RecursionError, service.sqlite3.Error):
            resource._send_json(503, {"error": "approval unavailable"})
        return resource.response

    @app.get(NATIVE_READ_PATHS["run_approval"], response_model=RunApproval, response_model_exclude_unset=True)
    async def run_approval(request: Request, run_id: str):
        return await approval_read(request, run_id)

    @app.get(NATIVE_READ_PATHS["run_vote"], response_model=GateVote)
    async def run_vote(request: Request, run_id: str, waiting_sequence: int = Path(ge=1, le=10**9)):
        return await approval_read(request, run_id, waiting_sequence)

    @app.get(NATIVE_READ_PATHS["run_event_stream"], response_class=Response,
             responses={200: {"content": {"text/event-stream": {}}}})
    async def stream_run_events(request: Request, run_id: str):
        return await events_response(Resources(request), run_id)

    @app.get(NATIVE_READ_PATHS["workflow_definition"], response_model=PublishedTopology,
             response_model_exclude_unset=True)
    async def published_definition(request: Request, workflow_id: str, version: str):
        resource = Resources(request)
        if not await anyio.to_thread.run_sync(resource._authenticate):
            return resource.response
        try:
            workflow = await anyio.to_thread.run_sync(resource.runtime_service.control_plane.get_workflow,
                                                      workflow_id, version)
            return PublishedTopology.project(workflow)
        except (FileNotFoundError, ValueError):
            resource._send_json(404, {"error": "workflow not found"})
            return resource.response

    @app.get("/examples/{asset:path}", include_in_schema=False)
    async def example(asset: str, request: Request):
        return await serve_asset("examples/" + asset, request)

    @app.get("/web/{asset:path}", include_in_schema=False)
    async def static_asset(asset: str, request: Request):
        return await serve_asset("web/" + (asset or "index.html"), request)

    async def serve_asset(relative, request):
        if relative not in UI_STATIC_FILES:
            return Response(status_code=404)
        try:
            data = await anyio.to_thread.run_sync(lambda: _read_ui_asset(find_ui_root(), relative))
        except (OSError, ValueError):
            return Response(status_code=404)
        headers = {"X-Content-Type-Options": "nosniff", **static_cache_headers(relative, data)}
        if "ETag" in headers and request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type=mimetypes.guess_type(relative)[0] or "application/octet-stream",
                        headers=headers)

    async def route_request(request: Request):
        resource = Resources(request)
        route = service._request_route(request.method, urlsplit(resource.path).path)
        try:
            if request.app.state.runtime.rejects_during_drain(request.method, request.url.path):
                resource._send_json(503, {"error": "service is draining"}, headers={"Retry-After": "1"})
                return resource.response
            preferences = (item.strip().lower() for header in request.headers.getlist("prefer") for item in header.split(","))
            use_queue = "wait_ms" in request.query_params or "respond-async" in preferences
            if use_queue and route in {"workflow_trigger", "run_resume"} and request.path_params:
                operation = "trigger" if route == "workflow_trigger" else "resume"
                resource.response = await admit(request, operation, **request.path_params)
                return resource.response
            lane = execution_lane if route in {"workflow_trigger", "run_resume"} else read_lane
            response = await anyio.to_thread.run_sync(resource.handle, limiter=lane)
            return response
        except (TimeoutError, service.WebhookError) as error:
            resource._send_json(getattr(error, "status_code", 408), {"error": str(error) or "request timed out"})
            return resource.response
        except Exception:
            resource._send_json(503, {"error": "service unavailable"})
            return resource.response

    models = {
        "health": Health, "readiness": Ready, "run_cancel": ContinuationReceipt, "run_resume": ResumeReceipt,
        "workflow_trigger": TriggerReceipt, "trigger_receipt": TriggerReceipt, "skill_compile": CompiledSkill,
        "workflow_validation": WorkflowValidation, "graph_export": GraphDocument, "graph_import": WorkflowReview,
    }
    for route in sorted(DISPATCH_ROUTES, key=lambda r: (r.method, r.path)):
        options = {"parameters": [{"in": "path", "name": field, "required": True, "schema": {"type": "string"}}
                                  for field in route.fields]} if route.fields else {}
        extra = {}
        if route.operation == "metrics":
            extra["response_class"] = PlainTextResponse
        elif route.operation == "readiness":
            extra["responses"] = {503: {"model": NotReady}}
        elif route.operation in ("run_resume", "workflow_trigger"):
            extra["responses"] = {202: {"model": Job}}
        app.add_api_route(route.path, route_request, methods=[route.method], openapi_extra=options,
                          response_model=models.get(route.operation), **extra)
    app.add_api_route("/{rest:path}", route_request, methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                      include_in_schema=False)
    generate = app.openapi

    complete_contract = None

    def openapi():
        nonlocal complete_contract
        if complete_contract is not None:
            return complete_contract
        schema = generate()
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["Bearer"] = {"type": "http", "scheme": "bearer"}
        schema["security"] = [{"Bearer": []}]
        for operation in ("health", "readiness"):
            schema["paths"][ENDPOINTS[operation].path]["get"]["security"] = []
        complete_contract = published_contracts(schema)
        return complete_contract

    app.openapi = openapi
    return app


def serve_asgi(runtime, ready_callback):
    import socket
    from contextlib import nullcontext
    import uvicorn

    reader, writer = socket.socketpair()
    reader.setblocking(False)

    class Server(uvicorn.Server):
        callback_error = None

        def capture_signals(self):
            return nullcontext()  # The RuntimeService owns the process signal lifecycle.

        async def main_loop(self):
            with runtime._lifecycle_lock:
                runtime._shutdown_writer = writer
                if runtime.status == "draining":
                    return
                runtime._status = "ready"
                if writer.fileno() == -1:
                    runtime._status = "draining"
                    return
                runtime._log_lifecycle("ready")
            if ready_callback:
                try:
                    await asyncio.to_thread(ready_callback, runtime)
                except BaseException as error:
                    self.callback_error = error
                    runtime.begin_shutdown()
                    return
            await asyncio.get_running_loop().sock_recv(reader, 1)

    config = uvicorn.Config(create_app(runtime), lifespan="on", access_log=False, log_config=None,
                            proxy_headers=False, server_header=False, ws="none")
    try:
        with reader, writer:
            server = Server(config)
            asyncio.run(server.serve(sockets=[runtime._server.socket]))
            if server.callback_error is not None:
                raise server.callback_error
            if not server.started:
                raise RuntimeError("ASGI service failed to start")
    finally:
        with runtime._lifecycle_lock:
            runtime._shutdown_writer = None
