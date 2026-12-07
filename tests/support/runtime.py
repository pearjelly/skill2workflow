"""Exercise service resources in process or with their real socket boundary."""
from contextlib import contextmanager
from functools import partial
from threading import Event, Thread
from time import monotonic, sleep

from fastapi.testclient import TestClient

from skill2workflow.api.app import create_app
from skill2workflow.service import RuntimeService, serve_runtime_service


def poll_until(observe, matches=bool, *, timeout, interval=0.01):
    """Return the last observation within the deadline, including failures for diagnostics."""
    deadline = monotonic() + timeout
    last = None
    while monotonic() < deadline:
        last = observe()
        if matches(last):
            break
        sleep(interval)
    return last


@contextmanager
def _service_thread(start, ready_timeout, join_timeout, runtime=None):
    ready, stopping = Event(), Event()
    errors = []

    def bound(service):
        nonlocal runtime
        runtime = service
        if stopping.is_set():
            service.begin_shutdown()
        ready.set()

    def serve():
        try:
            start(bound)
        except BaseException as error:
            errors.append(error)
            ready.set()

    thread = Thread(target=serve, daemon=True)
    thread.start()
    try:
        if not ready.wait(ready_timeout):
            raise TimeoutError("service did not become ready")
        if errors:
            raise errors[0]
        yield runtime, thread
    finally:
        stopping.set()
        if runtime is not None and thread.is_alive():
            runtime.begin_shutdown()
        thread.join(join_timeout)
        if thread.is_alive():
            raise TimeoutError("service did not finish shutdown")
        if errors:
            raise errors[0]


def serving_entry(config, *, ready_timeout=2, join_timeout=3):
    """Exercise the public entry point, including its exporter and signal-handler lifecycle."""
    return _service_thread(partial(serve_runtime_service, config), ready_timeout, join_timeout)


@contextmanager
def serving(config_or_runtime, *, ready_timeout=4, join_timeout=5):
    runtime = config_or_runtime if isinstance(config_or_runtime, RuntimeService) else RuntimeService(config_or_runtime)
    with _service_thread(runtime.serve, ready_timeout, join_timeout, runtime):
        yield runtime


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
