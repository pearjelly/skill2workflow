"""Exercise service resources in process or with their real socket boundary."""
from contextlib import contextmanager
from threading import Event, Thread

from fastapi.testclient import TestClient

from skill2workflow.api.app import create_app
from skill2workflow.service import RuntimeService


@contextmanager
def serving(config_or_runtime):
    runtime = config_or_runtime if isinstance(config_or_runtime, RuntimeService) else RuntimeService(config_or_runtime)
    ready = Event()
    errors = []

    def serve():
        try:
            runtime.serve(lambda _: ready.set())
        except BaseException as error:
            errors.append(error)
            ready.set()

    thread = Thread(target=serve, daemon=True)
    thread.start()
    try:
        if not ready.wait(4):
            raise TimeoutError("service did not become ready")
        if errors:
            raise errors[0]
        yield runtime
    finally:
        runtime.begin_shutdown()
        thread.join(5)
        if thread.is_alive():
            raise TimeoutError("service did not finish shutdown")
        if errors:
            raise errors[0]


@contextmanager
def serving_address(config):
    with serving(config) as runtime:
        yield runtime.server_address


@contextmanager
def service_sdk(config):
    """Exercise the public SDK and the raw failure paths against the same service."""
    with serving_address(config) as (host, port):
        origin = f"http://{host}:{port}"

        def call(operation, *args, **options):
            return operation(origin, config.auth_token_file, *args, **options)

        yield origin, call


@contextmanager
def asgi_client(runtime, *, ready=False):
    """Run the ASGI lifespan with an optional real scheduler lease."""
    try:
        if ready:
            runtime.scheduler.start()
            runtime._status = "ready"
        with TestClient(create_app(runtime)) as client:
            yield client
    finally:
        try:
            if ready:
                runtime.scheduler.stop()
        finally:
            runtime._server.server_close()
            runtime.close_storage()


@contextmanager
def api_request(config):
    with asgi_client(RuntimeService(config), ready=True) as client:
        def send(method, path, payload=None, token=None):
            headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
            result = client.request(method, path, json=payload, headers=headers)
            return result.status_code, result.json()
        yield send
