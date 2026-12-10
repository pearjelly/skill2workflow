"""Same-origin ASGI control plane with bounded request bodies and isolated I/O lanes."""
import asyncio
import json
from contextlib import asynccontextmanager, AsyncExitStack
from functools import wraps
from urllib.parse import urlsplit

import anyio
from fastapi import FastAPI, Path, Request
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.responses import PlainTextResponse, Response

from .contracts import published_contracts
from .transport import ResourceTransport
from .. import service
from ..service_routes import DISPATCH_ROUTES, ENDPOINTS, NATIVE_READ_PATHS, request_route
from ..service_routes.handlers import ResourceHandlers
from ..domain.api import HTTP_RESPONSES, PublishedTopology, WorkspaceAccess
from .notifications import notifications
from .observability import RequestMetrics
from .auth import AccessRegistry
from .jobs import install_jobs
from .sse import events_response
from ..engine.worker_pool import WorkerPool
from .authoring import AuthoringRoutes
from ..ui import workspace_asset
from ..webhooks import BoundedBody


class RequestBody:
    """Read on demand so authentication and size checks precede body consumption."""
    def __init__(self, request):
        self.request = request
        self.finished = False

    def read(self, count):
        return anyio.from_thread.run(self.read_async, count)

    async def read_async(self, count, *, complete=False):
        if self.finished:
            return b""
        self.finished = True
        body = BoundedBody(count)
        with anyio.fail_after(service.REQUEST_SOCKET_TIMEOUT_SECONDS):
            try:
                async for chunk in self.request.stream():
                    body.append(chunk)
            except ClientDisconnect:
                raise service.WebhookError("request body incomplete", status_code=400) from None
        return body.value(complete=complete)


class RequestHeaders(Headers):
    """Expose duplicate values to the shared socket handlers."""

    def get_all(self, name, default=None):
        return self.getlist(name) or default


class Resources(ResourceTransport, AuthoringRoutes, ResourceHandlers):
    def __init__(self, request):
        self.runtime_service = request.scope.get("tenant_runtime", request.app.state.runtime)
        self.authentication = request.scope.get("authentication")
        self.request = request
        self.scope = request.scope
        self.command = request.method
        path = request.scope["raw_path"].decode("ascii")
        query = request.scope["query_string"].decode("ascii")
        self.path = path + ("?" + query if query else "")
        self.headers = RequestHeaders(raw=[(key.lower(), value) for key, value in request.scope["headers"]])
        self.rfile = RequestBody(request)

    def _cancel_queued(self, run_id):
        return anyio.from_thread.run(self.scope["workers"].cancel_queued, run_id)

    def _send_bytes(self, status_code, data, content_type="application/json", headers=None):
        return Response(data, status_code=status_code, headers={
            "Content-Type": content_type, "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", **(headers or {}),
        })

    def _write_json(self, status, payload, *, content_type="application/json"):
        data = json.dumps(payload, separators=(",", ":")).encode() if isinstance(payload, dict) else payload
        return self._send_bytes(status, data, content_type)

    def handle(self, binding):
        route = binding.template
        if binding.arguments is None or route.name == "workflow_trigger":
            return self._handle_webhook(binding.label)
        if route.mode == "authoring":
            if denied := self._authentication_error():
                return denied
            return getattr(self, route.handler)()
        args, kwargs = binding.arguments
        return getattr(self, "_handle_" + (route.handler or route.name))(*args, **kwargs)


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
                    workspace = service.RuntimeService(config, event_logger=runtime.event_logger, _bind_listener=False,
                                                       _authenticator=runtime.authenticator)
                    stack.enter_context(service.cleanup_on_exit(workspace.close_storage))
                    stack.enter_context(service.cleanup_on_exit(workspace.scheduler.stop))
                    workspace.scheduler.start()
                    workspace._status = "ready"
                pool = WorkerPool(workspace.control_plane, workers=workspace.config.worker_concurrency, scheduler=workspace.scheduler,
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

    def read(operation, **options):
        def register(endpoint):
            @wraps(endpoint)
            async def authorized(request, **parameters):
                if "grant" not in request.scope:
                    return await anyio.to_thread.run_sync(Resources(request)._authentication_error)
                return await endpoint(request, **parameters)

            return app.get(NATIVE_READ_PATHS[operation], response_model=HTTP_RESPONSES[operation][200], **options)(authorized)
        return register

    admit = install_jobs(app, Resources, read)

    @read("workspace_access")
    async def workspace_access(request: Request):
        return WorkspaceAccess(role=request.scope["grant"].role)

    async def approval_read(request, run_id, waiting_sequence=None):
        from ..engine.signals import current_approval, recorded_vote
        resource = Resources(request)
        store = resource.runtime_service.control_plane.executor.store
        try:
            if waiting_sequence is None:
                return await anyio.to_thread.run_sync(current_approval, store, run_id, limiter=read_lane)
            return await anyio.to_thread.run_sync(recorded_vote, store, run_id, waiting_sequence,
                                                  request.scope["grant"].actor_id, limiter=read_lane)
        except FileNotFoundError:
            return resource._send_json(404, {"error": "run not found"})
        except (KeyError, TypeError, ValueError, RecursionError, service.sqlite3.Error):
            return resource._send_json(503, {"error": "approval unavailable"})

    @read("run_approval", response_model_exclude_unset=True)
    async def run_approval(request: Request, run_id: str):
        return await approval_read(request, run_id)

    @read("run_vote")
    async def run_vote(request: Request, run_id: str, waiting_sequence: int = Path(ge=1, le=10**9)):
        return await approval_read(request, run_id, waiting_sequence)

    @app.get(NATIVE_READ_PATHS["run_event_stream"], response_class=Response,
             responses={200: {"content": {"text/event-stream": {}}}})
    async def stream_run_events(request: Request, run_id: str):
        return await events_response(Resources(request), run_id)

    @read("workflow_definition", response_model_exclude_unset=True)
    async def published_definition(request: Request, workflow_id: str, version: str):
        resource = Resources(request)
        try:
            workflow = await anyio.to_thread.run_sync(resource.runtime_service.control_plane.get_workflow,
                                                      workflow_id, version)
            return PublishedTopology.project(workflow)
        except (FileNotFoundError, ValueError):
            return resource._send_json(404, {"error": "workflow not found"})

    @app.api_route("/examples/{asset:path}", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/web/{asset:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def static_asset(request: Request):
        target = request.scope["raw_path"].decode("latin1")
        status, data, headers = await anyio.to_thread.run_sync(
            workspace_asset, target, request.headers.get("If-None-Match"),
        )
        return Response(data, status_code=status, headers=headers)

    async def route_request(request: Request):
        resource = Resources(request)
        binding = request_route(request.scope, urlsplit(resource.path).path)
        try:
            drain_route = request_route(request.scope, request.url.path).label
            if request.app.state.runtime.rejects_during_drain(request.method, drain_route):
                return resource._send_json(503, {"error": "service is draining"}, headers={"Retry-After": "1"})
            preferences = (item.strip().lower() for header in request.headers.getlist("prefer") for item in header.split(","))
            use_queue = "wait_ms" in request.query_params or "respond-async" in preferences
            execution = binding.label in {"workflow_trigger", "run_resume"}
            if use_queue and execution and request.path_params:
                operation = "trigger" if binding.label == "workflow_trigger" else "resume"
                return await admit(resource, operation, **request.path_params)
            return await anyio.to_thread.run_sync(resource.handle, binding,
                                                  limiter=execution_lane if execution else read_lane)
        except service.WebhookError as error:
            return resource._send_json(error.status_code, {"error": str(error)})
        except TimeoutError as error:
            return resource._send_json(408, {"error": str(error) or "request timed out"})
        except Exception:
            return resource._send_json(503, {"error": "service unavailable"})

    for route in sorted(DISPATCH_ROUTES, key=lambda r: (r.method, r.path)):
        options = {"parameters": [{"in": "path", "name": field, "required": True, "schema": {"type": "string"}}
                                  for field in route.fields]} if route.fields else {}
        models = HTTP_RESPONSES.get(route.operation, {})
        extra = {"responses": {code: {"model": model} for code, model in models.items() if code != 200}}
        if route.operation == "metrics":
            extra["response_class"] = PlainTextResponse
        app.add_api_route(route.path, route_request, methods=[route.method], openapi_extra=options,
                          response_model=models.get(200), **extra)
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

    class Server(uvicorn.Server):
        callback_error = None

        def capture_signals(self):
            return nullcontext()  # The RuntimeService owns the process signal lifecycle.

        async def main_loop(self):
            with runtime._lifecycle_lock:
                runtime._shutdown_writer = writer
                if runtime._shutdown_requested:
                    runtime.begin_shutdown()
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

    async def run():
        with service._loop_signal_wakeup(runtime, asyncio.get_running_loop()):
            await server.serve(sockets=[runtime._server.socket])

    try:
        with reader, writer:
            reader.setblocking(False)
            config = uvicorn.Config(create_app(runtime), lifespan="on", access_log=False, log_config=None,
                                    proxy_headers=False, server_header=False, ws="none")
            server = Server(config)
            asyncio.run(run())
            if server.callback_error is not None:
                raise server.callback_error
            if not server.started:
                raise RuntimeError("ASGI service failed to start")
    finally:
        with runtime._lifecycle_lock:
            runtime._shutdown_writer = None
