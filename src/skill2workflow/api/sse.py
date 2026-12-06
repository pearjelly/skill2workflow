"""Bounded replay and follow for one persisted run event stream."""
import json
import re
import sqlite3
from functools import partial

import anyio
from starlette.responses import JSONResponse, StreamingResponse

from ..dashboard import redacted_run_event
from ..run_event_page import EventCursorError


async def events_response(resource, run_id):
    if denied := await anyio.to_thread.run_sync(resource._authentication_error):
        return denied
    cursors = resource.headers.get_all("Last-Event-ID", ["0"])
    if len(cursors) != 1 or re.fullmatch(r"0|[1-9][0-9]{0,9}", cursors[0]) is None or int(cursors[0]) > 10**9:
        return JSONResponse({"error": "invalid event cursor"}, 400)
    cursor = int(cursors[0])
    runtime = resource.runtime_service
    store = runtime.control_plane.executor.store

    async def read(after):
        return await anyio.to_thread.run_sync(partial(store.read_event_window, run_id, limit=32, after_sequence=after))

    try:
        first = await read(cursor)
    except FileNotFoundError:
        return JSONResponse({"error": "run not found"}, 404)
    except EventCursorError:
        return JSONResponse({"error": "event cursor outside current run"}, 409)
    except (OSError, ValueError, sqlite3.Error):
        return JSONResponse({"error": "run events unavailable"}, 503)

    async def follow():
        after = cursor
        batch = first
        app = resource.scope["app"].state
        service = app.workspaces["default"][0]
        next_check = anyio.current_time() + 15
        while all(item.status not in {"draining", "stopped"} for item in (runtime, service)):
            if anyio.current_time() >= next_check:
                grant, _ = await anyio.to_thread.run_sync(app.access.identify, resource.headers.get("Authorization", ""))
                if grant is None or grant != resource.scope.get("grant"):
                    return
                yield ": heartbeat\n\n"
                next_check = anyio.current_time() + 15
            status, total, rows = batch
            for sequence, event in rows:
                data = {"run_id": run_id, "sequence": sequence, "event": redacted_run_event(event, sequence)}
                yield f"id: {sequence}\nevent: run_event\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
                after = sequence
            if after >= total:
                if status in {"completed", "cancelled", "failed", "interrupted"}:
                    return
                await anyio.sleep(0.5)
            try:
                batch = await read(after)
            except (ValueError, OSError, sqlite3.Error):
                return

    return StreamingResponse(follow(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Content-Type-Options": "nosniff",
    })
