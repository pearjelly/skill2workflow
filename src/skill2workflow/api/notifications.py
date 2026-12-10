"""Deliver configured audit lifecycle notifications without replaying uncertain effects."""
import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..adapters.http import request_bytes
from ..connectors import ConnectorExecutionError, _validate_http_destination
from ..security.safe_io import read_secret_file
from ..persistence import schema
from .._json_values import request_json_object
from urllib.parse import urlsplit


class Sink(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    url: str
    events: list[str] = Field(min_length=1, max_length=8)
    signing_handle: str = ""

    @field_validator("events")
    @classmethod
    def lifecycle(cls, value):
        allowed = {"run_completed", "run_failed", "run_cancelled", "run_interrupted", "run_waiting", "run_resumed"}
        if set(value) - allowed:
            raise ValueError("unexpected notification event")
        return value

    def for_origins(self, allowed_origins):
        u = urlsplit(self.url)
        if not allowed_origins or u.username or u.password or u.query or u.fragment or not (
                u.scheme == "https" or u.scheme == "http" and u.hostname in ("localhost", "::1", "127.0.0.1")):
            raise ValueError("notifications require a permitted HTTPS or loopback endpoint")
        try:
            _validate_http_destination(self.url, allowed_origins)
        except ConnectorExecutionError as error:
            raise ValueError(str(error)) from None
        return self


def load_sinks(path, allowed_origins):
    raw = read_secret_file(path, label="notification configuration", max_bytes=65536, oversized_message="too many notifications")
    values = json.loads(raw, object_pairs_hook=request_json_object)
    if not isinstance(values, list) or not 1 <= len(values) <= 16:
        raise ValueError("configure from one to sixteen notification subscriptions")
    sinks = [Sink.model_validate(value).for_origins(allowed_origins) for value in values]
    if len({sink.id for sink in sinks}) != len(sinks):
        raise ValueError("notification ids must be unique")
    return sinks


class Subscription:
    def __init__(self, control, config, credentials, allowed_origins):
        self.store = control.store
        self.config = Sink.model_validate(config).for_origins(allowed_origins)
        self.credentials = credentials
        with self.store._connection() as db:
            schema.install(db, schema.NOTIFICATIONS)
            db.execute("""insert or ignore into notification_cursors
                select ?, coalesce(max(sequence),0), 'ready' from audit_events""", (self.config.id,))

    def status(self):
        with self.store._connection() as db:
            return db.execute("select status from notification_cursors where sink=?", (self.config.id,)).fetchone()[0]

    def deliver_one(self):
        sink = self.config
        with self.store._connection() as db:
            last, status = db.execute("select last_sequence,status from notification_cursors where sink=?", (sink.id,)).fetchone()
            if status != "ready":
                return False
            placeholders = ",".join("?" for _ in sink.events)
            row = db.execute(f"""select sequence,event_type,run_id,workflow_id,workflow_version,timestamp,digest
                                 from audit_events where sequence>? and event_type in ({placeholders})
                                 order by sequence limit 1""", (last, *sink.events)).fetchone()
            if row is None:
                return False
            sequence, kind, run_id, workflow, version, stamp, digest = row
            updated = db.execute("""update notification_cursors set last_sequence=?,status='sending'
                                    where sink=? and status='ready' and last_sequence=?""", (sequence, sink.id, last))
            if updated.rowcount != 1:
                return False
        body = json.dumps({"sequence": sequence, "type": kind, "run_id": run_id, "workflow_id": workflow,
                           "workflow_version": version, "timestamp": stamp}, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json", "Idempotency-Key": digest}
        try:
            if sink.signing_handle:
                key = self.credentials.resolve(sink.signing_handle).encode()
                headers["X-Workflow-Signature"] = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
            status, _, _ = request_bytes("POST", sink.url, headers, body, 5, 4096)
            outcome = "ready" if 200 <= status < 300 else "rejected"
        except Exception:
            outcome = "uncertain"
        with self.store._connection() as db:
            db.execute("update notification_cursors set status=? where sink=? and last_sequence=? and status='sending'",
                       (outcome, sink.id, sequence))
        return True


@asynccontextmanager
async def notifications(runtime):
    path = runtime.config.notifications_file
    if not path:
        yield
        return
    origins = runtime.config.http_allowed_origins
    sinks = [Subscription(runtime.control_plane, sink, runtime.credential_provider, origins)
             for sink in load_sinks(path, origins)]
    stop = asyncio.Event()

    async def follow(sink):
        while not stop.is_set():
            if await asyncio.to_thread(sink.deliver_one):
                continue
            try:
                await asyncio.wait_for(stop.wait(), 1)
            except asyncio.TimeoutError:
                pass

    tasks = [asyncio.create_task(follow(sink)) for sink in sinks]
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks)
