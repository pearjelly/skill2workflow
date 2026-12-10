"""Durable, lease-fenced jobs with separate admission and execution resources."""

import asyncio
import hashlib
import heapq
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from datetime import datetime, timezone

from .job_store import SQLiteJobQueue, _encode, job_is_terminal
from ..api.tracing import job_identity, worker_span
from ..api.identity import bound_identity, current_identity
from ..control_plane import LocalControlPlane, last_recorded_approval
from ..domain.dsl import MAX_DAG_CONCURRENCY
from ..storage import ExecutionFencedError
from ..triggers import normalize_trigger_request, trigger_request_fingerprint


class _AdmissionBatch:
    """Coalesce concurrent requests while acknowledging only committed writes."""
    def __init__(self, submit, action):
        self.submit = submit
        self.action = action
        self.pending = []
        self.task = None

    async def add(self, item):
        result = asyncio.get_running_loop().create_future()
        self.pending.append((result, item))
        if self.task is None:
            self.task = asyncio.create_task(self.drain())
        return await result

    async def drain(self):
        try:
            while self.pending:
                batch = self.pending[:128]
                del self.pending[:len(batch)]
                try:
                    replies = await self.submit(self.action, [item for _, item in batch])
                except Exception as error:
                    replies = [error] * len(batch)
                for (future, _), reply in zip(batch, replies, strict=True):
                    if not future.done():
                        if isinstance(reply, Exception):
                            future.set_exception(reply)
                        else:
                            future.set_result(reply)
        finally:
            self.task = None


class WorkerPool:
    """One workspace's durable command processor, owned by the ASGI lifespan."""

    def __init__(self, control, *, workers=16, lease_seconds=30, guard_factory=None, queue=None, scheduler=None):
        if type(workers) is not int or workers < 1 or lease_seconds < 1 or control.storage not in ("sqlite", "postgres"):
            raise ValueError("workers require relational storage, positive concurrency and a positive lease")
        self.owner = "worker_" + uuid.uuid4().hex
        if not control.executor.execution_owner:
            control = LocalControlPlane(control.state_dir, storage=control.backend, execution_owner=self.owner,
                                        credential_provider=control.executor.credential_provider,
                                        connector_runtime=control.executor.connector_runtime)
        self.control = control
        self.queue = queue if queue is not None else (control.backend.job_queue() if control.storage == "postgres"
                                                      else SQLiteJobQueue(control.executor.store.db_path))
        self.scheduler = scheduler
        self._sqlite_clock = None
        self._job_snapshot = None
        self._scheduled_work = False
        self._schedule_took_last_slot = False
        self.workers = workers
        self.lease_seconds = lease_seconds
        self.guard_factory = guard_factory
        self._io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job-admission")
        self._execution = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="workflow-execution")
        from .dag_runner import BranchWorkers
        self._branches = BranchWorkers(max(MAX_DAG_CONCURRENCY, workers))
        self._wake = asyncio.Event()
        self._timers = []  # One indexed head per durable source, owned by the event loop.
        self._probe_timers = True
        self._timer_listening = getattr(self.queue, "timer_listening", None)
        self._waiters = {}
        self._pump = None
        self._active = {}
        self._closing = False
        self._trigger_batch = _AdmissionBatch(self._db, self._enqueue_many)
        self._audit_batch = _AdmissionBatch(self._db, self._write_ingress)

    async def _db(self, action, *args, **kwargs):
        return await asyncio.get_running_loop().run_in_executor(self._io, partial(action, *args, **kwargs))

    async def start(self):
        if self._closing:
            raise RuntimeError("worker pool is closed")
        if self._pump is None:
            await self._db(self.queue.recover)
            if hasattr(self.queue, "watch"):
                loop = asyncio.get_running_loop()
                self.queue.watch(lambda payload: loop.call_soon_threadsafe(self._notify, payload))
            if self.scheduler is not None:
                loop = asyncio.get_running_loop()
                if isinstance(self.queue, SQLiteJobQueue) and sys.platform in ("darwin", "linux"):
                    from ..persistence.sqlite_clock import SQLiteTimerWatch
                    self._sqlite_clock = SQLiteTimerWatch.attach(
                        self.queue._connections.path, self.scheduler, lambda hint: loop.call_soon_threadsafe(self._notify, hint),
                    )
                    self._timer_listening = self._sqlite_clock
                self.scheduler.set_worker_wakeup(
                    lambda: loop.call_soon_threadsafe(self._notify_schedules),
                    arm_timer=lambda when: loop.call_soon_threadsafe(self._arm_timer, "recurring", when),
                    timer_listening=self._timer_listening,
                )
            self._pump = asyncio.create_task(self._dispatch())
            if self.scheduler is not None:
                self._pump.add_done_callback(self._pump_stopped)

    def _pump_stopped(self, _task):
        if not self._closing:
            self.scheduler.set_worker_wakeup(None)  # Restore the scheduler's own clock on pump failure.

    def _notify_schedules(self):
        self._scheduled_work = True
        self._wake.set()

    def _notify(self, payload):
        if payload in ("timer", "recurring", "resync"):
            if payload != "timer" and self.scheduler is not None:
                self.scheduler.dispatcher.store.changed.set()
            if payload != "recurring":
                self._probe_timers = True
                self._wake.set()
        elif payload == "work":
            self._probe_unwatched_timers()
            self._wake.set()
        else:
            self._wake_waiters(payload)

    def _wake_waiters(self, key):
        for waiter in self._waiters.get(key, ()):
            waiter.set()

    async def close(self):
        if self._closing:
            return
        self._closing = True
        if self.scheduler is not None:
            self.scheduler.set_worker_wakeup(None)
        self._wake.set()
        errors = []
        if self._pump is not None:
            try:
                await self._pump
            except BaseException as error:
                errors.append(error)
        # A failed pump may leave live executions that still need the receipt writer.
        pending = [b.task for b in (self._audit_batch, self._trigger_batch) if b.task]
        try:
            results = await asyncio.gather(*pending, *self._active, return_exceptions=True)
            errors.extend(result for result in results if isinstance(result, BaseException))
        except BaseException as error:
            errors.append(error)
        cleanup = (self._io.shutdown, self._execution.shutdown, self._branches.shutdown, self.queue.close)
        if self._sqlite_clock is not None:
            cleanup = (self._sqlite_clock.close, *cleanup)
        for close in cleanup:
            try:
                close()
            except BaseException as error:
                errors.append(error)
        if errors:
            raise errors[0]

    def _enqueue_keyed_trigger(self, trigger, identity):
        scope = _encode(["trigger", trigger["workflow_id"], trigger["version"], trigger["idempotency_key"]])
        fingerprint = trigger_request_fingerprint(trigger)
        previous = self.queue.replay(scope, fingerprint)
        if previous:
            return previous
        receipt = self.control._trigger_claim_receipt(trigger, fingerprint)
        if receipt is not None:
            return self.queue.enqueue("trigger", receipt["run_id"], {}, scope, fingerprint, result=receipt)
        pinned = self.control.resolve_workflow_version(trigger["workflow_id"], trigger["version"])
        self.control._validate_trigger_input(trigger["workflow_id"], pinned, trigger["input"])
        return self.queue.enqueue("trigger", "run_" + uuid.uuid4().hex[:12],
                                  {"trigger": trigger, "pinned_version": pinned, "_identity": identity}, scope, fingerprint)

    def _write_ingress(self, events):
        self.control.store.append_audit_batch(events)
        return [None] * len(events)

    async def audit_admission(self, route):
        await self._audit_batch.add({"type": "ingress_authenticated", "method": "POST", "route": route,
            "timestamp": datetime.now(timezone.utc).isoformat(), **current_identity()})

    def _enqueue_many(self, items):
        from ..input_schema import trigger_input_validator
        responses = [None] * len(items)
        inserts = []
        verified = {}
        for index, (request, identity) in enumerate(items):
            try:
                trigger = normalize_trigger_request(request)
                if trigger["idempotency_key"]:
                    responses[index] = self._enqueue_keyed_trigger(trigger, identity)
                    continue
                scope = (trigger["workflow_id"], trigger["version"])
                if scope not in verified:
                    pinned = self.control.resolve_workflow_version(*scope)
                    workflow, status = self.control.get_workflow_with_publication_status(scope[0], pinned)
                    if status != "published":
                        raise ValueError("workflow version is not published")
                    verified[scope] = pinned, trigger_input_validator(workflow.get("input_schema"))
                pinned, validate = verified[scope]
                validate(trigger["input"])
                job = {"job_id": "job_" + uuid.uuid4().hex, "run_id": "run_" + uuid.uuid4().hex[:12],
                       "operation": "trigger", "status": "queued"}
                inserts.append((job, {"trigger": trigger, "pinned_version": pinned, "_identity": identity}))
                responses[index] = job
            except (FileNotFoundError, ValueError) as error:
                responses[index] = error
        if inserts:
            self.queue.enqueue_unkeyed(inserts)
        return responses

    def _submitted(self, report):
        if not job_is_terminal(report):
            self._job_snapshot = None
            self._wake.set()
        return report

    async def submit_trigger(self, request):
        return self._submitted(await self._trigger_batch.add((request, job_identity())))

    def _enqueue_resume(self, run_id, approved, sequence, form, actor_id, identity):
        from .signals import checked_vote, current_approval
        if type(approved) is not bool:
            raise ValueError("approved must be a boolean")
        gate = None
        if sequence is None:
            gate = current_approval(self.control.executor.store, run_id).gate
            sequence = gate.expected_waiting_sequence if gate else None
        if type(sequence) is not int or sequence <= 0:
            raise ValueError("run is not waiting at an identified gate")
        payload = {"approved": approved, "expected_waiting_sequence": sequence}
        if actor_id is not None:
            payload["actor_id"] = actor_id
        if form is not None:
            from ..triggers import normalize_trigger_input
            payload["form"] = normalize_trigger_input(form, "approval form")
        fingerprint = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        key = _encode(["resume", run_id, sequence, actor_id])
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        if replay := self.queue.replay(key, digest):
            return replay
        gate = gate or current_approval(self.control.executor.store, run_id).gate
        if gate is None or gate.expected_waiting_sequence != sequence:
            # A racing submission may already have completed this visit between our reads.
            if replay := self.queue.replay(key, digest):
                return replay
            raise ExecutionFencedError("approval gate has changed")
        if gate.node.form_schema is not None or gate.node.quorum is not None:
            checked_vote(gate.node.model_dump(exclude_unset=True), actor_id, form)
        elif form is not None:
            raise ValueError("gate has no declared approval form")
        return self.queue.enqueue("resume", run_id, {**payload, "_identity": identity}, key, digest)

    async def submit_resume(self, run_id, approved, expected_waiting_sequence=None, *, form=None, actor_id=None):
        report = await self._db(self._enqueue_resume, run_id, approved, expected_waiting_sequence, form, actor_id or current_identity().get("actor_id"), job_identity())
        return self._submitted(report)

    async def submit_signal(self, run_id, signal, payload, expected_waiting_sequence):
        from ..triggers import normalize_trigger_input
        if not isinstance(signal, str) or not 1 <= len(signal) <= 128 or type(expected_waiting_sequence) is not int:
            raise ValueError("invalid signal or waiting sequence")
        request = {"signal": signal, "payload": normalize_trigger_input(payload, "signal payload"),
                   "expected_waiting_sequence": expected_waiting_sequence}
        digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        key = _encode(["signal", run_id, expected_waiting_sequence])
        existing = await self._db(self.queue.replay, key, digest)
        if existing:
            return existing
        state = await self._db(self.control.get_run, run_id)
        wait = state.get("execution", {}).get("wait", {})
        if (state.get("status") != "waiting" or wait.get("kind") != "wait_signal" or wait.get("signal") != signal
                or wait.get("sequence") != expected_waiting_sequence):
            raise ValueError("signal does not match the waiting run")
        job = await self._db(self.queue.enqueue, "signal", run_id, {**request, "_identity": job_identity()}, key, digest)
        return self._submitted(job)

    async def submit_checkpoint(self, run_id):
        from .checkpoints import replayable_tree
        state = await self._db(self.control.get_run, run_id)
        if state["status"] != "interrupted" or not await self._db(replayable_tree, self.control.executor, state):
            raise ValueError("run has no replayable interrupted checkpoint")
        key = _encode(["checkpoint", run_id, len(state["events"])])
        job = await self._db(self.queue.enqueue, "checkpoint", run_id, {"_identity": job_identity()}, key, key)
        return self._submitted(job)

    async def get(self, job_id):
        return await self._db(self.queue.get, job_id)

    async def wait(self, job_id, wait_ms):
        signal = asyncio.Event()
        waiters = self._waiters.setdefault(job_id, set())
        waiters.add(signal)
        try:
            report = await self.get(job_id)
            if job_is_terminal(report) or wait_ms <= 0:
                return report
            try:
                await asyncio.wait_for(signal.wait(), wait_ms / 1000)
            except asyncio.TimeoutError:
                pass
            return await self.get(job_id)
        finally:
            waiters.discard(signal)
            if not waiters:
                self._waiters.pop(job_id, None)

    async def cancel_queued(self, run_id):
        jobs = await self._db(self.queue.cancel_trigger_jobs, run_id)
        for key in jobs:
            self._wake_waiters(key)
        return bool(jobs)

    def _arm_timer(self, source, deadline, *, notify=True):
        # Replace in place on edits/cancellation; high churn never leaves stale heads.
        for index, (previous, kind) in enumerate(self._timers):
            if kind == source:
                if previous == deadline:
                    return
                self._timers.pop(index)
                heapq.heapify(self._timers)
                break
        else:
            if deadline is None:
                return
        if deadline is not None:
            heapq.heappush(self._timers, (deadline, source))
        if notify:
            self._wake.set()

    def _probe_unwatched_timers(self):
        if self._timer_listening is None or not self._timer_listening.is_set():
            self._probe_timers = True

    async def _dispatch(self):
        loop = asyncio.get_running_loop()
        heartbeat = loop.time() + self.lease_seconds / 3
        while not self._closing or self._active:
            self._wake.clear()
            try:
                workflow_due = False
                while self._timers and self._timers[0][0] <= time.time():
                    _, source = heapq.heappop(self._timers)
                    if source == "recurring":
                        self.scheduler.dispatcher.store.changed.set()
                    else:
                        workflow_due = True
                period = self.lease_seconds / 3
                revision, valid_until = (self._sqlite_clock.job_observation(period)
                                         if self._sqlite_clock and not self._active else (None, 0))
                if workflow_due:
                    self._job_snapshot = None  # Admitting a timer below can create a local command.
                idle = revision is not None and self._job_snapshot == (revision, True)
                if loop.time() >= heartbeat:
                    self._probe_unwatched_timers()
                    if not idle:
                        await self._db(self.queue.maintain, self.owner, self.lease_seconds, tuple(key for key in self._active.values() if key is not None))
                    heartbeat = loop.time() + period
                if (self._probe_timers or workflow_due) and not self._closing:
                    self._probe_timers = False
                    read = self.queue.admit_timers if workflow_due else self.queue.next_timer_at
                    self._arm_timer("workflow", await self._db(read), notify=False)
                capacity = self.workers - len(self._active)
                if capacity == 1 and not self._closing and self._scheduled_work and self._schedule_took_last_slot:
                    # Alternate the final slot when both backlogs remain nonempty.
                    capacity -= await self._start_commands(1)
                    self._schedule_took_last_slot = False
                if capacity and not self._closing and self._scheduled_work:
                    # Share the same execution budget as HTTP commands. Ordinary arrivals do not probe schedules.
                    self._scheduled_work = False
                    limit = (capacity + 1) // 2
                    jobs = await self._db(self.scheduler.take_jobs, limit)
                    for generation, job in jobs:
                        task = loop.run_in_executor(self._execution, self._execute_schedule, generation, job)
                        self._active[task] = None
                        task.add_done_callback(self._finished)
                    capacity -= len(jobs)
                    self._schedule_took_last_slot = bool(jobs) and capacity == 0
                    if len(jobs) == limit:
                        self._notify_schedules()
                if capacity and not self._closing and not idle:
                    await self._start_commands(capacity)
                    if (revision is not None and not self._active and not self._wake.is_set()
                            and self._job_snapshot != (revision, False)):
                        empty = await self._db(self.queue.no_unfinished_jobs)
                        if not self._wake.is_set():
                            self._job_snapshot = revision, empty
                if revision is not None and self._job_snapshot == (revision, True):
                    # Even a silently stalled observer cannot move recovery past the original period.
                    heartbeat = min(heartbeat, loop.time() + max(0, valid_until - time.monotonic()))
            except Exception as error:
                if not self.queue.transient_dispatch_error(error):
                    raise
                # No job body is replayed here. Rolled-back claims remain queued, while
                # unconfirmed committed claims are recovered by the usual lease checks.
                self._job_snapshot = None
                self._probe_timers = True
                await asyncio.sleep(min(1, self.lease_seconds / 3))
                continue
            if self._closing and not self._active:
                break
            delay = heartbeat - loop.time()
            if self._timers:
                delay = min(delay, self._timers[0][0] - time.time())
            # Python 3.10 wait_for can discard cancellation when an event wakes
            # at the same time. Let the timer wake the dispatch task directly.
            timer = loop.call_later(max(0.0, delay), self._wake.set)
            try:
                await self._wake.wait()
            finally:
                timer.cancel()

    async def _start_commands(self, capacity):
        jobs = await self._db(self.queue.claim, self.owner, capacity, self.lease_seconds)
        for job in jobs:
            task = asyncio.create_task(self._work(job))
            self._active[task] = job["job_id"]
            task.add_done_callback(self._finished)
        return len(jobs)

    def _execute_schedule(self, generation, job):
        from .checkpoints import job_scope
        # Scheduled runs are fenced and recovered by the scheduler lease. Only
        # worker_jobs IDs can participate in the separate command lease recovery.
        with job_scope("", self._branches):
            self.scheduler.execute_job(generation, job)

    def _finished(self, task):
        self._probe_unwatched_timers()
        if self._active.pop(task) is None:
            # Settling this occurrence can release its next forbid/replace job.
            self._scheduled_work = True
        self._wake.set()

    async def _work(self, job):
        key = job["job_id"]
        if not await self._db(self.queue.begin, key, self.owner):
            return
        try:
            result = await asyncio.get_running_loop().run_in_executor(self._execution, self._execute, job)
        except Exception as exc:
            uncertain = isinstance(exc, ExecutionFencedError) or not isinstance(exc, (ValueError, FileNotFoundError, PermissionError))
            status = 403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, FileNotFoundError) else 409 if isinstance(exc, ValueError) else 503
            await self._db(self.queue.finish, key, self.owner, uncertain=uncertain,
                           error={"status_code": status, "message": "job execution could not be confirmed" if uncertain
                                  else "workflow or gate unavailable"})
        else:
            await self._db(self.queue.finish, key, self.owner, result=result)
        finally:
            self._wake_waiters(key)

    def _execute(self, job):
        payload = dict(job["request"])
        from .checkpoints import job_scope
        identity = dict(payload.pop("_identity", {}))
        parent = identity.pop("traceparent", None)
        with bound_identity(**identity), worker_span(job["operation"], parent), job_scope(job["job_id"], self._branches):
            return self._execute_bound(job, payload)

    def _execute_bound(self, job, payload):
        service_guard = self.guard_factory() if self.guard_factory else None

        def guard():
            self.queue.guard(job["job_id"], self.owner)
            if service_guard is not None:
                service_guard()

        guard()
        with self.control.executor.bind_execution_guard(guard):
            if job["operation"] == "trigger" and payload.get("_checkpoint_recovery"):
                return self.control.recover_trigger(job["run_id"], payload["trigger"], payload["pinned_version"])
            if job["operation"] == "trigger":
                return self.control.trigger_workflow(payload["trigger"], pinned_version=payload["pinned_version"],
                                                     assigned_run_id=job["run_id"])
            if job["operation"] in ("signal", "timer", "checkpoint"):
                executor = self.control.executor
                run_id = job["run_id"]
                if job["operation"] == "signal":
                    state = executor.deliver_signal(run_id, **payload)
                elif job["operation"] == "timer":
                    state = self.control._wake_persisted_timer(run_id, payload["sequence"])
                else:
                    state = executor.resume_from_checkpoint(run_id)
                self.control.audit_continuation(state)
                return {"run_id": run_id, "status": state["status"]}
            state = self.control.resume_published_run(job["run_id"], **payload)
            verdict = state["execution"].get("gate_votes", {}).get(str(payload["expected_waiting_sequence"]), {})
            vote = verdict.get("votes", {}).get(payload.get("actor_id"))
            if vote and vote["approved"] is payload["approved"]:
                return {"run_id": job["run_id"], "status": state["status"], "approved": payload["approved"],
                        "votes_recorded": len(verdict["votes"]), "decision": verdict.get("decision")}
            if last_recorded_approval(state) is not payload["approved"]:
                raise ValueError("requested gate decision was not recorded")
            return {"run_id": job["run_id"], "status": state["status"], "approved": payload["approved"]}
