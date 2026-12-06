"""Exercise service resources in process or with their real socket boundary."""
from contextlib import contextmanager
from threading import Event, Thread

from fastapi.testclient import TestClient

from skill2workflow.api.app import create_app
from skill2workflow.service import RuntimeService


@contextmanager
def serving(config):
    runtime = RuntimeService(config)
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
def asgi_client(runtime):
    """Exercise the ASGI lifespan without acquiring a service scheduler lease."""
    try:
        with TestClient(create_app(runtime)) as client:
            yield client
    finally:
        runtime._server.server_close()
        runtime.close_storage()


@contextmanager
def api_request(config):
    runtime = RuntimeService(config)
    try:
        runtime.scheduler.start()
        runtime._status = "ready"
        with TestClient(create_app(runtime)) as client:
            def send(method, path, payload=None, token=None):
                headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
                result = client.request(method, path, json=payload, headers=headers)
                return result.status_code, result.json()
            yield send
    finally:
        runtime.scheduler.stop()
        runtime._server.server_close()
