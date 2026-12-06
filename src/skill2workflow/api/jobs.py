"""Durable trigger and approval admission with an optional bounded wait."""
import json
import re

import anyio
from fastapi import Request
from pydantic import ValidationError
from starlette.responses import JSONResponse

from .. import service
from ..domain.api import ContinuationReceipt, Job, Resume, ResumeReceipt, Signal, TriggerReceipt
from ..domain.requests import EMPTY_OBJECT
from ..service_routes import JOB_ROUTES, MAX_WAIT_MS, NATIVE_READ_PATHS, url_for
from ..webhooks import parse_webhook_request, _content_length



def install_jobs(app, resources):
    async def admit(request, operation, workflow_id="", version="", run_id=""):
        resource = resources(request)
        route = JOB_ROUTES[operation].name
        if not request.scope.get("grant"):
            await anyio.to_thread.run_sync(resource._authenticate, route)
            return resource.response
        worker = request.scope["workers"]
        await worker.audit_admission(route)
        if resource.runtime_service.status != "ready":
            return JSONResponse({"error": "service is not ready"}, 503)
        try:
            waits = request.query_params.getlist("wait_ms")
            if len(waits) > 1 or waits and not re.fullmatch(r"[0-9]{1,5}", waits[0]):
                raise ValueError("invalid wait_ms")
            wait_ms = int(waits[0]) if waits else 0
            if wait_ms > MAX_WAIT_MS:
                raise ValueError(f"wait_ms must be between 0 and {MAX_WAIT_MS}")
            size = _content_length(resource)
            body = await resource.rfile._consume(size) if size else b""
            if len(body) != size:
                raise service.WebhookError("request body incomplete", status_code=400)
            if operation == "trigger":
                trigger = parse_webhook_request("POST", url_for("workflow_trigger", workflow_id=workflow_id, version=version), body)
                keys = request.headers.getlist("idempotency-key")
                if keys:
                    if len(keys) > 1 or trigger["idempotency_key"] not in ("", keys[0]):
                        raise ValueError("ambiguous idempotency key")
                    trigger["idempotency_key"] = keys[0]
                job = await worker.submit_trigger(trigger)
            elif operation == "checkpoint":
                EMPTY_OBJECT.parse(json.loads(body, object_pairs_hook=service.request_json_object),
                                   "checkpoint request requires an empty object")
                job = await worker.submit_checkpoint(run_id)
            elif operation == "signal":
                signal = Signal.model_validate(json.loads(body, object_pairs_hook=service.request_json_object))
                job = await worker.submit_signal(run_id, signal.signal, signal.payload, signal.expected_waiting_sequence)
            else:
                data = json.loads(body, object_pairs_hook=service.request_json_object)
                approval = Resume.model_validate(data)
                if "expected_waiting_sequence" in data and approval.expected_waiting_sequence is None:
                    raise ValueError("invalid waiting sequence")
                job = await worker.submit_resume(run_id, approval.approved, approval.expected_waiting_sequence,
                                                 form=approval.form, actor_id=request.scope["grant"].actor_id)
            if wait_ms:
                job = await worker.wait(job["job_id"], wait_ms)
                if job["status"] == "succeeded":
                    return JSONResponse(job["result"])
                if error := job.get("error"):
                    return JSONResponse({"error": error["message"]}, error["status_code"])
            return JSONResponse(Job.model_validate(job).model_dump(exclude_unset=True), 202,
                                {"Location": url_for("job_detail", job_id=job["job_id"]), "Cache-Control": "no-store"})
        except TimeoutError:
            return JSONResponse({"error": "request timed out"}, 408)
        except (ValidationError, json.JSONDecodeError, UnicodeDecodeError):
            return JSONResponse({"error": "invalid request body"}, 400)
        except (service.WebhookError, service.TriggerIdempotencyError) as exc:
            return JSONResponse({"error": str(exc)}, exc.status_code)
        except service.ExecutionFencedError:
            return JSONResponse({"error": "approval gate has changed"}, 409)
        except FileNotFoundError:
            return JSONResponse({"error": "workflow or run not found"}, 404)
        except PermissionError:
            return JSONResponse({"error": "actor is not an approver at this gate"}, 403)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)

    @app.post(JOB_ROUTES["trigger"].path, responses={200: {"model": TriggerReceipt}, 202: {"model": Job}})
    async def trigger(request: Request, workflow_id: str, version: str):
        return await admit(request, "trigger", workflow_id=workflow_id, version=version)

    @app.post(JOB_ROUTES["resume"].path, responses={200: {"model": ResumeReceipt}, 202: {"model": Job}})
    async def resume(request: Request, run_id: str):
        return await admit(request, "resume", run_id=run_id)

    @app.post(JOB_ROUTES["signal"].path, responses={200: {"model": ContinuationReceipt}, 202: {"model": Job}})
    async def signal(request: Request, run_id: str):
        return await admit(request, "signal", run_id=run_id)

    @app.post(JOB_ROUTES["checkpoint"].path, responses={200: {"model": ContinuationReceipt}, 202: {"model": Job}})
    async def checkpoint(request: Request, run_id: str):
        return await admit(request, "checkpoint", run_id=run_id)

    @app.get(NATIVE_READ_PATHS["job_detail"], response_model=Job, response_model_exclude_unset=True)
    async def job(request: Request, job_id: str):
        resource = resources(request)
        if not await anyio.to_thread.run_sync(resource._authenticate):
            return resource.response
        try:
            return await request.scope["workers"].get(job_id)
        except FileNotFoundError:
            return JSONResponse({"error": "job not found"}, 404)

    return admit
