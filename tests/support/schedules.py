"""Build durable schedule scenarios through the same public store and runner used in production."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import LocalScheduleRunner, RecurringScheduleDispatcher, RecurringScheduleStore
from tests.support.state import published_control


def _recurring_store(root, definitions):
    store = RecurringScheduleStore(root)
    for definition in definitions:
        store.add(definition)
    return store


def _schedule_runner(root, definitions, storage="sqlite"):
    runner = LocalScheduleRunner(root, storage=storage)
    for definition in definitions:
        runner.add_schedule(definition)
    return runner


@contextmanager
def recurring_store(*definitions):
    with TemporaryDirectory() as directory:
        yield _recurring_store(Path(directory), definitions)


@contextmanager
def schedule_runner(*definitions):
    with TemporaryDirectory() as directory:
        yield _schedule_runner(Path(directory), definitions)


@contextmanager
def configured_recurring_store(configure, *definitions):
    """Write the service credentials and seed definitions before the test starts its listeners."""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        config = configure(root)
        yield config, _recurring_store(config.state_dir, definitions)


@contextmanager
def published_recurring_store(workflow, *definitions):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        yield published_control(root, workflow), _recurring_store(root, definitions)


@contextmanager
def published_schedule_runner(workflow, *definitions, storage="sqlite"):
    """The publisher and runner retain separate SQLite connections in the same workspace."""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        control = LocalControlPlane(root, storage=storage)
        control.publish_workflow(workflow)
        yield control, _schedule_runner(root, definitions, storage)


def acquire_dispatcher(case, root, owner, *, now_epoch=1000, **lease_options):
    dispatcher = RecurringScheduleDispatcher(root, owner_id=owner, **lease_options)
    case.assertTrue(dispatcher.try_acquire(now_epoch=now_epoch))
    return dispatcher
