"""Long-running single-instance runtime service boundary."""

from __future__ import annotations

import asyncio
import hmac
import json
import os as os
import re
import signal
import socket
import sqlite3
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import __version__ as __version__
from ._json_values import DuplicateJsonKeyError, request_json_object as request_json_object, unique_json_object
from .security.safe_io import require_private_directory as _require_private_directory, file_identity, read_stable_regular_file
from .backup import (
    build_remote_backup_inventory as build_remote_backup_inventory,
    build_remote_backup_inventory_page as build_remote_backup_inventory_page,
    build_remote_backup_retention_plan as build_remote_backup_retention_plan,
    build_state_backup_readiness_report as build_state_backup_readiness_report,
    inspect_state_backup_readiness,
    normalize_backup_retention_policy as normalize_backup_retention_policy,
)
from .artifact_io import WorkflowCandidateMismatch as WorkflowCandidateMismatch, validate_expected_candidate_checksum as validate_expected_candidate_checksum
from .approval_review import _approval_outcome_report as _approval_outcome_report
from .control_plane import (
    LocalControlPlane as LocalControlPlane, MAX_RUN_AUDIT_PAGE_ITEMS, MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES as MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
    MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES as MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES, RUN_AUDIT_SUMMARY_SCHEMA_VERSION as RUN_AUDIT_SUMMARY_SCHEMA_VERSION,
    WaitingAuditConflict as WaitingAuditConflict, last_recorded_approval as last_recorded_approval, normalize_expected_waiting_sequence, run_audit_page_position,
)
from .connectors import ConnectorRuntime
from .domain.config import ServiceDocument
from .credentials import (
    MAX_AUTH_TOKEN_BYTES as MAX_AUTH_TOKEN_BYTES, read_service_bearer_token as read_service_bearer_token,
    DirectoryCredentialProvider,
    LarkTenantAccessTokenCredentialProvider,
)
from .explain import (
    MAX_WORKFLOW_EXPLANATION_BYTES,
    build_workflow_explanation as build_workflow_explanation,
)
from .preflight import (
    HttpMappingPreflightBudgetError as HttpMappingPreflightBudgetError,
    MAX_WORKFLOW_PREFLIGHT_BYTES,
    MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS as MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS,
    build_workflow_preflight as build_workflow_preflight,
    normalize_preflight_input as normalize_preflight_input,
    build_workflow_release_preflight as build_workflow_release_preflight,
    build_workflow_release_target_review as build_workflow_release_target_review,
    WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION as WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
)
from .dashboard import (
    MAX_LIVE_SNAPSHOT_BYTES,
    MAX_RECURRING_SCHEDULE_LIST_ITEMS as MAX_RECURRING_SCHEDULE_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS as MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES as MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES as MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES as MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES as MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES as MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES,
    build_recurring_schedule_create_response as build_recurring_schedule_create_response,
    build_recurring_schedule_update_response as build_recurring_schedule_update_response,
    build_recurring_schedule_patch_response as build_recurring_schedule_patch_response,
    build_recurring_schedule_delete_response as build_recurring_schedule_delete_response,
    MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES as MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
    MAX_WORKFLOW_INVENTORY_ITEMS as MAX_WORKFLOW_INVENTORY_ITEMS,
    MAX_RUN_DETAIL_EVENTS as MAX_RUN_DETAIL_EVENTS,
    MAX_RUN_LIST_ITEMS as MAX_RUN_LIST_ITEMS,
    MAX_SUPPORT_BUNDLE_BYTES as MAX_SUPPORT_BUNDLE_BYTES,
    build_control_snapshot_from_control as build_control_snapshot_from_control,
    build_recurring_schedule_list_from_store as build_recurring_schedule_list_from_store,
    build_recurring_schedule_dispatch_list_from_store as build_recurring_schedule_dispatch_list_from_store,
    build_recurring_schedule_dispatch_page_from_store as build_recurring_schedule_dispatch_page_from_store,
    build_recurring_schedule_dispatch_review_response as build_recurring_schedule_dispatch_review_response,
    build_workflow_artifact_report_from_control as build_workflow_artifact_report_from_control,
    build_workflow_inventory_from_control as build_workflow_inventory_from_control,
    build_run_detail_from_control as build_run_detail_from_control,
    build_run_list_from_control as build_run_list_from_control,
    build_run_page_from_control as build_run_page_from_control,
    build_audit_event_page_from_control as build_audit_event_page_from_control,
    build_support_bundle_from_control as build_support_bundle_from_control,
)
from .schedules import (
    MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES as MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION as RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES as MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES,
    RecurringScheduleDispatcher, ScheduleKeyRepairConflict as ScheduleKeyRepairConflict, ScheduleRevisionConflict as ScheduleRevisionConflict,
    ScheduleTriggerKeyError as ScheduleTriggerKeyError, SchedulerLeaseError, ScheduleUpdateOperationConflict as ScheduleUpdateOperationConflict,
    valid_recurring_schedule_edit_state as valid_recurring_schedule_edit_state,
)
from .retention import (
    build_state_retention_readiness_report as build_state_retention_readiness_report,
    normalize_retention_policy as normalize_retention_policy,
)
from .operational_readiness import (
    MAX_WORKSPACE_READINESS_REQUEST_BYTES as MAX_WORKSPACE_READINESS_REQUEST_BYTES,
    WORKSPACE_READINESS_MISMATCH as WORKSPACE_READINESS_MISMATCH,
    WORKSPACE_READINESS_SCHEMA_VERSION as WORKSPACE_READINESS_SCHEMA_VERSION,
    WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION as WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION,
    OPERATIONAL_READINESS_SCHEMA_VERSION as OPERATIONAL_READINESS_SCHEMA_VERSION,
    build_operational_readiness_report as build_operational_readiness_report,
    _workspace_directory_identity,
    _workspace_proof_for_identity,
    validate_workspace_readiness_request as validate_workspace_readiness_request,
)
from .state_layout import EMPTY_STATE_LAYOUT, ensure_service_state_layout, inspect_service_layout, mark_service_state_initialized
from .telemetry import RuntimeTelemetry
from .storage import ExecutionFencedError as ExecutionFencedError
from .service_routes import MUTATING_ROUTE_LABELS, pagination
from .triggers import TriggerIdempotencyError as TriggerIdempotencyError
from .webhooks import (
    _content_length as _content_length,
    MAX_REQUEST_BODY_BYTES as MAX_REQUEST_BODY_BYTES,
    WebhookError as WebhookError,
    handle_webhook_request as handle_webhook_request,
    read_request_body as read_request_body,
)


SERVICE_SCHEMA_VERSION = "skill2workflow-service-0.2.0"
RUNTIME_INFO_SCHEMA_VERSION = "skill2workflow-runtime-info-0.1.0"
WORKFLOW_DSL_SCHEMA_VERSION = "0.1.0"
WORKFLOW_RELEASE_SCHEMA_VERSION = "skill2workflow-workflow-release-0.1.0"
WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION = (
    "skill2workflow-workflow-release-preflight-0.1.0"
)
WORKFLOW_PROMOTION_SCHEMA_VERSION = "skill2workflow-workflow-promotion-0.1.0"
WORKFLOW_DIFF_SCHEMA_VERSION = "skill2workflow-workflow-diff-0.1.0"
WORKFLOW_DEPRECATION_SCHEMA_VERSION = "skill2workflow-workflow-deprecation-0.1.0"
MAX_SERVICE_CONFIG_BYTES = 64 * 1024
MAX_SERVICE_CONFIG_NESTING = 16  # The current config uses at most three nested containers.
LIVE_CONTROL_SNAPSHOT_MAX_ITEMS = 100
MAX_LIVE_CONTROL_SNAPSHOT_BYTES = MAX_LIVE_SNAPSHOT_BYTES
MAX_RUN_DETAIL_RESPONSE_BYTES = 64 * 1024
MAX_RUN_LIST_RESPONSE_BYTES = 64 * 1024
MAX_RUN_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_WORKFLOW_PREFLIGHT_RESPONSE_BYTES = MAX_WORKFLOW_PREFLIGHT_BYTES
MAX_AUDIT_EVENT_LIST_RESPONSE_BYTES = 64 * 1024
MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES = 64 * 1024
MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES = 64 * 1024
MAX_BACKUP_READINESS_RESPONSE_BYTES = 16 * 1024
MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES = 64 * 1024
MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES = 16 * 1024
MAX_AUDIT_INTEGRITY_RESPONSE_BYTES = 16 * 1024
MAX_RUNTIME_INFO_RESPONSE_BYTES = 16 * 1024
MAX_WORKFLOW_RELEASE_RESPONSE_BYTES = 16 * 1024
MAX_WORKFLOW_PROMOTION_RESPONSE_BYTES = 16 * 1024
MAX_WORKFLOW_DIFF_RESPONSE_BYTES = 64 * 1024
MAX_WORKFLOW_DEPRECATION_RESPONSE_BYTES = 16 * 1024
MAX_WORKFLOW_DEPRECATION_ALIASES = 16
_WORKFLOW_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
MAX_WORKFLOW_INVENTORY_RESPONSE_BYTES = 64 * 1024
MAX_WORKFLOW_EXPLANATION_RESPONSE_BYTES = MAX_WORKFLOW_EXPLANATION_BYTES
MAX_RETENTION_READINESS_RESPONSE_BYTES = 16 * 1024
MAX_OPERATIONAL_READINESS_RESPONSE_BYTES = 16 * 1024
MAX_RECURRING_SCHEDULE_ACTION_RESPONSE_BYTES = 16 * 1024
REQUEST_SOCKET_TIMEOUT_SECONDS = 5.0
WORKFLOW_DEADLINE_SWEEP_INTERVAL_SECONDS = 1.0
MAX_SERVICE_SCHEDULER_BATCH = 100


@dataclass(frozen=True)
class ServiceConfig:
    """Validated configuration for the self-hosted runtime service."""

    host: str
    port: int
    state_dir: Path
    storage: str
    auth_token_file: Path
    credential_dir: Path
    backup_parent_dir: Optional[Path] = None
    http_allowed_origins: Optional[Tuple[str, ...]] = None
    lark_tenant_access_token: Optional[Dict[str, str]] = None
    recurring_dispatch_enabled: bool = True
    notifications_file: Optional[Path] = None
    adapters_file: Optional[Path] = None
    access_file: Optional[Path] = None
    postgres_dsn_file: Optional[Path] = None
    postgres_workspace: str = ""
    worker_concurrency: int = 128

    def loopback_origin(self) -> str:
        """Return the configured service origin without opening workspace files."""
        if self.port == 0:
            raise ValueError("service configuration must use a nonzero port")
        host = "[::1]" if self.host == "::1" else "127.0.0.1"
        return f"http://{host}:{self.port}"


def load_service_config(path: Path) -> ServiceConfig:
    """Load and validate a versioned service configuration file."""

    payload = _read_service_config_payload(path)
    return parse_service_config(payload)


def _read_service_config_payload(path: Path, *, owner_only: bool = False):
    """Read and decode one bounded, unambiguous configuration document."""
    raw = read_stable_regular_file(
        path, label="service config", max_bytes=MAX_SERVICE_CONFIG_BYTES,
        oversized_message="service config exceeds the size limit", owner_only=owner_only,
    )
    _check_service_config_nesting(raw)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json_object)
    except DuplicateJsonKeyError:
        raise ValueError("service config contains duplicate object keys") from None
    except (ValueError, RecursionError):
        raise ValueError("service config is unavailable") from None


def _check_service_config_nesting(raw: bytes) -> None:
    """Bound the stdlib decoder's stack use; leave syntax and duplicate keys to it."""
    if raw.count(b"{") + raw.count(b"[") <= MAX_SERVICE_CONFIG_NESTING:
        return  # Too few openers to exceed the limit, even counting quoted ones.
    depth = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                quoted = False
        elif byte == ord('"'):
            quoted = True
        elif byte in b"[{":
            depth += 1
            if depth > MAX_SERVICE_CONFIG_NESTING:
                raise ValueError(f"service config exceeds {MAX_SERVICE_CONFIG_NESTING} levels of JSON nesting")
        elif depth and byte in b"]}":
            depth -= 1


def parse_service_config(payload: object) -> ServiceConfig:
    """Validate the wire document before constructing local paths or opening files."""
    doc = ServiceDocument.read(payload)
    runtime = doc.runtime
    optional_paths = {key: Path(value) for key, value in runtime.model_dump(exclude_unset=True).items()
                      if key in ("backup_parent_dir", "adapters_file", "notifications_file", "postgres_dsn_file")}
    lark = doc.credentials.lark_tenant_access_token
    return ServiceConfig(
        host=doc.service.host, port=doc.service.port, state_dir=Path(runtime.state_dir), storage=runtime.storage,
        auth_token_file=Path(doc.auth.token_file), credential_dir=Path(doc.credentials.directory),
        access_file=Path(doc.auth.access_file) if doc.auth.access_file else None,
        lark_tenant_access_token=lark.model_dump() if lark else None,
        postgres_workspace=runtime.postgres_workspace, worker_concurrency=runtime.worker_concurrency,
        recurring_dispatch_enabled=runtime.recurring_dispatch_enabled,
        http_allowed_origins=tuple(runtime.http_allowed_origins) or None, **optional_paths,
    )


class FileBearerTokenAuthenticator:
    """Authenticate against the current private token file identity."""

    def __init__(self, token_file: Path):
        self.token_file = Path(token_file)
        self._cache_lock = threading.Lock()
        self._token_identity = None
        self._token = ""
        self._read_token()

    def is_ready(self) -> bool:
        try:
            self._read_token()
            return True
        except ValueError:
            return False

    def authenticate(self, authorization: str):
        header = str(authorization or "")
        if not header.startswith("Bearer ") or not header[7:]:
            return False, "missing_or_malformed"
        try:
            expected = self._read_token()
        except ValueError:
            return False, "provider_unavailable"
        supplied = header[7:]
        return (
            (True, "")
            if hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
            else (False, "invalid")
        )

    def _read_token(self) -> str:
        with self._cache_lock:
            try:
                identity = file_identity(self.token_file.lstat())
                if self._token_identity != identity:
                    self._token_identity = None
                    self._token = ""
                    token = read_service_bearer_token(self.token_file)
                    if file_identity(self.token_file.lstat()) != identity:
                        raise ValueError("service auth token file changed while being read")
                    self._token_identity, self._token = identity, token
                return self._token
            except OSError as error:
                self._token_identity, self._token = None, ""
                raise ValueError("service auth token file is unavailable") from error


@contextmanager
def cleanup_on_exit(cleanup):
    """Run cleanup on every exit while preserving an earlier startup or serving error."""
    try:
        yield
    except BaseException:
        with suppress(BaseException):
            cleanup()
        raise
    else:
        cleanup()


class RuntimeService:
    """Own one local HTTP server and its readiness lifecycle."""

    def __init__(self, config: ServiceConfig, event_logger=None, *, _bind_listener=True, _authenticator=None):
        self.config = config
        self.backend = self.scheduler = self.control_plane = self._server = None
        try:
            self._initialize(config, event_logger, _authenticator)
            if _bind_listener:
                self._server = _RuntimeListener(config.host, config.port)
            self._log_lifecycle("starting")
        except BaseException:
            self._abort_startup()
            raise

    def _initialize(self, config, event_logger, authenticator):
        authenticator, directory_credentials, _ = _inspect_runtime_environment(config, authenticator)
        self._workspace_identity = _workspace_directory_identity(config.state_dir)
        if config.storage == "postgres":
            from .persistence.postgres import PostgresBackend
            self.backend = PostgresBackend.from_config(config)
        else:
            ensure_service_state_layout(config.state_dir)
        self.telemetry = RuntimeTelemetry(config.state_dir, backend=self.backend)
        # State initialization may overlap token rotation or changes to credentials.
        # Recheck at the same point without rereading a token with the same identity.
        authenticator._read_token()
        if not directory_credentials.is_ready():
            raise ValueError("credential directory must be a private non-symlink directory")
        self.authenticator = authenticator
        self.credential_provider = directory_credentials
        if config.lark_tenant_access_token is not None:
            self.credential_provider = LarkTenantAccessTokenCredentialProvider(
                directory_credentials,
                **config.lark_tenant_access_token,
            )
        self.connector_runtime = _service_connector_runtime(config)
        self.scheduler = ServiceScheduleLoop(
            config.state_dir,
            credential_provider=self.credential_provider,
            connector_runtime=self.connector_runtime,
            telemetry=self.telemetry,
            recurring_dispatch_enabled=config.recurring_dispatch_enabled,
            queued=True,
            storage=self.backend or config.storage,
        )
        # HTTP, queued and scheduled work use the same owner. Request-specific
        # execution guards belong to the calling context, not to the control plane.
        self.control_plane = self.scheduler.dispatcher.control_plane
        if self.backend is None:
            inspect_state_backup_readiness(config.state_dir, require_stopped=False)
            mark_service_state_initialized(config.state_dir)
        if _workspace_directory_identity(config.state_dir) != self._workspace_identity:
            raise ValueError("service state directory changed during startup")
        self.event_logger = event_logger
        # The serving thread and embedding callers can request a drain concurrently.
        self._lifecycle_lock = threading.RLock()
        self._status = "starting"
        self._shutdown_requested = False
        self._shutdown_writer: Optional[socket.socket] = None

    @property
    def status(self) -> str:
        with self._lifecycle_lock:
            return self._status

    @property
    def server_address(self):
        return self._server.server_address

    def _matches_workspace_readiness(self, challenge: str, expected: str) -> bool:
        current = _workspace_directory_identity(self.config.state_dir)
        return current == self._workspace_identity and hmac.compare_digest(
            _workspace_proof_for_identity(current, challenge), expected,
        )

    def rejects_during_drain(self, method, route):
        return self.status == "draining" and method != "GET" and route in MUTATING_ROUTE_LABELS

    def readiness(self):
        if self.status != "ready":
            return 503, {"service": "skill2workflow", "status": "not_ready"}
        try:
            if not self.authenticator.is_ready() or not self.credential_provider.is_ready():
                raise ValueError("security provider unavailable")
            if self.backend is None and not self.scheduler.is_ready():
                raise ValueError("scheduler lease unavailable")
            self.control_plane.check_workflow_registry()
        except (OSError, sqlite3.Error, ValueError):
            return 503, {"service": "skill2workflow", "status": "not_ready"}
        return 200, {
            "service": "skill2workflow",
            "status": "ready",
            "storage": self.config.storage,
        }

    def request_shutdown_from_signal(self, _signum, _frame):
        # A signal may interrupt a logger write or a scheduler critical section.
        # Run the drain on the next loop iteration, after those locks are released.
        self._shutdown_requested = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # ASGI startup observes the pending request before marking ready.
        loop.call_soon_threadsafe(self.begin_shutdown)

    def begin_shutdown(self) -> None:
        with self._lifecycle_lock:
            if self._status in {"starting", "ready"}:
                self._status = "draining"
                try:
                    self.scheduler.stop_dispatching()
                    self._log_lifecycle("draining")
                finally:
                    if self._shutdown_writer is not None:
                        # EOF wakes the listener even if drain wins the race
                        # just before select(). No connection to the HTTP port.
                        self._shutdown_writer.close()

    def serve(self, ready_callback: Optional[Callable[["RuntimeService"], None]] = None) -> None:
        with cleanup_on_exit(self._mark_stopped), cleanup_on_exit(self.scheduler.stop), cleanup_on_exit(self._server.server_close):
            self.scheduler.start()
            from .api.app import serve_asgi
            serve_asgi(self, ready_callback)

    def _mark_stopped(self):
        with self._lifecycle_lock, cleanup_on_exit(self.close_storage):
            self._status = "stopped"
            self._log_lifecycle("stopped")

    def close_storage(self):
        if self.backend is not None:
            self.backend.close()
        elif self.scheduler is not None:
            try:
                self.scheduler.dispatcher.store._connections.close()
            finally:
                self.scheduler.dispatcher.control_plane.close()

    def _abort_startup(self):
        # Construction or signal setup failed before serve() took ownership.
        if self._server is not None:
            with suppress(Exception):
                self._server.server_close()
        with suppress(Exception):
            self.close_storage()

    def _log_lifecycle(self, status: str) -> None:
        if self.event_logger is None:
            return
        # Operational logging is deliberately outside the service's control
        # plane.  A broken pipe, closed collector, or user-supplied logger must
        # never prevent startup/teardown or change the lifecycle state.
        try:
            self.event_logger.lifecycle(status)
        except Exception:
            pass


def validate_service_runtime_environment(config: ServiceConfig) -> str:
    """Validate runtime inputs and storage before starting the service."""
    _, _, layout = _inspect_runtime_environment(config)
    return layout


def _inspect_runtime_environment(config, authenticator=None):
    if authenticator is None or authenticator.token_file != Path(config.auth_token_file):
        authenticator = FileBearerTokenAuthenticator(config.auth_token_file)
    else:
        authenticator._read_token()
    credentials = _service_directory_credentials(config)
    return authenticator, credentials, validate_service_state_environment(config)


def _service_directory_credentials(config):
    _require_private_directory(config.credential_dir, "service credential directory")
    return DirectoryCredentialProvider(config.credential_dir)


def _service_connector_runtime(config):
    profiles = None
    if config.adapters_file:
        from .adapters.native import load_profiles
        profiles = load_profiles(config.adapters_file)
    return ConnectorRuntime(profiles=profiles, http_allowed_origins=config.http_allowed_origins)


def validate_service_state_environment(config: ServiceConfig) -> str:
    """Check the configured storage catalog without creating runtime state."""

    _require_private_directory(config.state_dir, "service state directory")
    if config.storage == "postgres":
        from .persistence.postgres import inspect_workspace
        return inspect_workspace(config)
    layout = inspect_service_layout(config.state_dir)
    if layout == EMPTY_STATE_LAYOUT:
        return layout
    readiness = inspect_state_backup_readiness(config.state_dir, require_stopped=False)
    if readiness["state_layout_version"] != layout:
        raise ValueError("service state layout is not current")
    return layout


class ServiceScheduleLoop:
    """Run lease renewal, recurring dispatch and deadline expiry independently."""

    def __init__(
        self,
        state_dir: Path,
        credential_provider=None,
        telemetry=None,
        connector_runtime=None,
        *,
        recurring_dispatch_enabled: bool = True,
        queued: bool = False,
        storage="sqlite",
    ):
        self.distributed = getattr(storage, "name", None) == "postgres"
        if type(recurring_dispatch_enabled) is not bool:
            raise ValueError("recurring dispatch setting must be a boolean")
        self._recurring_dispatch_enabled = recurring_dispatch_enabled
        self._queued = queued
        self._wake_workers = None
        self._arm_recurring_timer = None
        self.dispatcher = RecurringScheduleDispatcher(
            state_dir,
            credential_provider=credential_provider,
            connector_runtime=connector_runtime,
            lease_seconds=10,
            storage=storage,
        )
        self.telemetry = telemetry
        self._dispatch_stop = threading.Event()
        self._heartbeat_stop = threading.Event()
        self._clock_hint = threading.Event()
        # A newly held lease is not an activation signal: takeover must first
        # finish fencing interrupted work and reconciling its audit evidence.
        self._recovery_complete = threading.Event()
        self._dispatch_thread = None
        self._heartbeat_thread = None
        self._deadline_thread = None
        self._last_error = ""
        self._dispatch_gate_lock = threading.RLock()
        self._dispatch_enabled = True
        self._recovery_generation = 0
        self._deadline_sweep_lock = threading.Lock()
        self._next_workflow_deadline_sweep = 0.0

    def start(self) -> None:
        self._try_recover_scheduler()
        with self._dispatch_gate_lock:
            try:
                self._heartbeat_thread = self._start_worker(self._heartbeat, "heartbeat")
                if self._recurring_dispatch_enabled:
                    self._dispatch_thread = self._start_worker(self._dispatch, "dispatch")
                self._deadline_thread = self._start_worker(self._poll_deadlines, "deadlines")
            except BaseException:
                # A partial worker startup must not admit recurring effects.
                self.stop_dispatching()
                raise

    @staticmethod
    def _start_worker(target, name: str) -> threading.Thread:
        # Keep references only to started workers so partial startup can drain.
        worker = threading.Thread(target=target, name=f"skill2workflow-scheduler-{name}", daemon=True)
        worker.start()
        return worker

    def is_ready(self) -> bool:
        return bool(
            self._heartbeat_thread
            and self._heartbeat_thread.is_alive()
            and (
                not self._recurring_dispatch_enabled
                or (self._dispatch_thread and self._dispatch_thread.is_alive())
            )
            and self._deadline_thread
            and self._deadline_thread.is_alive()
            and not self._dispatch_stop.is_set()
            and not self._last_error
            and self.dispatcher.has_current_lease()
            and self._recovery_complete.is_set()
        )

    def stop(self) -> None:
        self.stop_dispatching()
        if self._dispatch_thread:
            self._dispatch_thread.join()
        if self._deadline_thread:
            self._deadline_thread.join()
        self._heartbeat_stop.set()
        self._clock_hint.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join()
        self.dispatcher.release()

    def stop_dispatching(self) -> None:
        """Prevent new scheduled work without waiting for already admitted work."""

        with self._dispatch_gate_lock:
            self._dispatch_enabled = False
            self._dispatch_stop.set()
            self.dispatcher.store.changed.set()
            # Stop new admissions, but preserve recovery for HTTP writes already
            # admitted. A lost lease still invalidates them during drain.

    def _generation(self, *, admitting=False):
        """Snapshot the recovered generation. Drain stops admissions while allowing committed work to finish."""
        with self._dispatch_gate_lock:
            if self._last_error or not self._recovery_complete.is_set() or (admitting and not self._dispatch_enabled):
                return None
            return self._recovery_generation

    def _require_recovered(self, generation):
        if generation is None or generation != self._generation():
            raise SchedulerLeaseError("scheduler recovery changed before the write")

    def capture_operator_write_guard(self) -> Callable[[sqlite3.Connection], None]:
        if self.distributed:
            return lambda connection: None  # PostgreSQL schedule CAS takes the workspace writer lock.
        generation = self._generation()

        def check(connection):
            self._require_recovered(generation)
            self.dispatcher.require_current_lease(connection)

        return check

    def capture_execution_guard(self) -> Callable[[], None]:
        if self.distributed:
            return lambda: None  # Every ready PostgreSQL replica admits run mutations.
        return self._run_write_guard(self._generation(), request=True)

    def _scheduler_run_write_guard(self, generation=None):
        return self._run_write_guard(generation, request=False)

    def _run_write_guard(self, generation, *, request):
        # Recovery itself writes before a generation is activated. Every other
        # writer checks the generation on both sides of the database lease read.
        def check():
            if request or generation is not None:
                self._require_recovered(generation)
            try:
                owned = self.dispatcher.has_current_lease()
            except (OSError, ValueError, sqlite3.Error):
                if not request:
                    raise
                owned = False
            if not owned:
                message = "scheduler lease is unavailable during run mutation" if request else "scheduler lease was lost before a background write"
                raise SchedulerLeaseError(message)
            if request or generation is not None:
                self._require_recovered(generation)
        return check

    def _heartbeat(self) -> None:
        while not self._heartbeat_stop.is_set():
            if self._last_error:
                self._heartbeat_stop.wait(0.2)
                continue
            try:
                if self._recovery_complete.is_set() and self.dispatcher.has_current_lease():
                    if not self.dispatcher.renew():
                        self._recovery_complete.clear()
                    delay = self.dispatcher.lease_seconds / 3 if self._recovery_complete.is_set() else 0.2
                else:
                    # A renewal can commit after another worker observed the
                    # previous expiry. A live row alone cannot reactivate
                    # that retired recovery generation.
                    self._recovery_complete.clear()
                    self._try_recover_scheduler()
                    delay = 0.2
            except Exception as error:
                self._record_failure(error)
                delay = 0.2
            clock = self.dispatcher.store.timer_listening
            wait = getattr(clock, "wait_for_heartbeat", None)
            if wait is None or clock.stopped:
                self._heartbeat_stop.wait(delay)
            else:
                wait(delay)

    def _dispatch(self) -> None:
        wake = self.dispatcher.store.changed
        while True:
            wake.clear()
            if self._dispatch_stop.is_set() or not self._admit_dispatch():
                return
            delay = None
            with self._background_activity():
                generation = self._generation(admitting=True)
                if generation is not None and self._admit_scheduler_work(generation):
                    with self._track_dispatch():
                        now = datetime.now(timezone.utc).isoformat()

                        def claim_guard(generation=generation):
                            self._require_dispatch_generation(generation)
                        if self._queued:
                            if self.dispatcher.enqueue_due(now, max_items=MAX_SERVICE_SCHEDULER_BATCH, claim_guard=claim_guard):
                                self._notify_workers()
                        else:
                            self.dispatcher.dispatch_due(now, max_items=MAX_SERVICE_SCHEDULER_BATCH,
                                admit_trigger=lambda generation=generation: self._admit_scheduler_work(generation),
                                claim_guard=claim_guard)
                    next_at = self.dispatcher.store.next_enabled_at(arm_timer=True)
                    with self._dispatch_gate_lock:
                        if self._arm_recurring_timer is not None:
                            self._arm_recurring_timer(next_at)
                        elif next_at is not None:
                            # Embedded dispatchers without an attached pool own their clock.
                            delay = min(threading.TIMEOUT_MAX, max(0.0, next_at - time.time()))
            wake.wait(delay)

    @contextmanager
    def _background_activity(self):
        """Lease loss leaves the service on standby. Unexpected storage failures close readiness."""
        try:
            yield
        except SchedulerLeaseError:
            pass
        except Exception as error:
            self._record_failure(error)

    @contextmanager
    def _track_dispatch(self):
        tracked = False
        if self.telemetry is not None:
            with suppress(Exception):
                tracked = self.telemetry.begin_scheduler_dispatch()
        try:
            yield
        finally:
            if self.telemetry is not None:
                with suppress(Exception):
                    self.telemetry.end_scheduler_dispatch(tracked)

    def set_worker_wakeup(self, wake, *, arm_timer=None, timer_listening=None):
        with self._dispatch_gate_lock:
            self._wake_workers = wake
            self._arm_recurring_timer = arm_timer
            self.dispatcher.store.timer_listening = timer_listening
            self.dispatcher.store.changed.set()  # Hand the clock to or from the worker loop.
            if wake is not None:
                wake()  # Durable jobs may predate this worker lifespan.

    def _notify_workers(self):
        with self._dispatch_gate_lock:
            if self._wake_workers is not None:
                self._wake_workers()

    def take_jobs(self, limit):
        generation = self._generation(admitting=True)
        if generation is not None and self._admit_dispatch() and self._admit_scheduler_work(generation):
            with self._background_activity():
                jobs = self.dispatcher.take_jobs(limit, lambda: self._require_dispatch_generation(generation))
                return [(generation, job) for job in jobs]
        return []

    def execute_job(self, generation, job):
        claim, fingerprint, policy = job
        try:
            if not self._admit_scheduler_work(generation):
                self.dispatcher._finish_claim(claim, "uncertain", error_type="DispatchNotAdmitted")
                return
            guard = self._scheduler_run_write_guard(generation)
            with self._track_dispatch(), self.dispatcher.control_plane.executor.bind_execution_guard(guard):
                self.dispatcher.execute_claim(claim, fingerprint, policy, lambda: self._admit_scheduler_work(generation))
        except Exception as error:
            self._record_failure(error)

    def _poll_deadlines(self) -> None:
        while not self._dispatch_stop.is_set():
            with self._background_activity():
                generation = self._generation(admitting=True)
                if generation is not None:
                    self._sweep_workflow_deadlines(generation=generation)
            self._dispatch_stop.wait(0.2)

    def _admit_dispatch(self) -> bool:
        """Atomically admit one new recurring dispatch before shutdown."""

        with self._dispatch_gate_lock:
            return self._recurring_dispatch_enabled and self._dispatch_enabled

    def _mark_recovery_complete(self) -> None:
        with self._dispatch_gate_lock:
            if not self._dispatch_stop.is_set() and not self._last_error:
                self._recovery_generation += 1
                reset_clock = getattr(self.dispatcher.store.timer_listening, "reset", None)
                if reset_clock is not None:
                    reset_clock()
                self._recovery_complete.set()
                self.dispatcher.store.changed.set()
                self._notify_workers()  # A previous leader may already have advanced every due cursor.

    def _admit_scheduler_work(self, generation: int) -> bool:
        if generation is None or self._generation(admitting=True) != generation:
            return False
        try:
            owned = self.dispatcher.has_current_lease()
        except Exception as error:
            self._record_failure(error)
            return False
        if not owned:
            with self._dispatch_gate_lock:
                if generation == self._recovery_generation:
                    self._recovery_complete.clear()
            return False
        return self._generation(admitting=True) == generation

    def _require_dispatch_generation(self, generation: int) -> None:
        # Only the in-memory gate is checked here; the writer transaction checks ownership.
        if generation is None or self._generation(admitting=True) != generation:
            raise SchedulerLeaseError("scheduler recovery changed before claiming due work")

    def _record_failure(self, error: Exception) -> None:
        with self._dispatch_gate_lock:
            if self._last_error:
                return
            self._recovery_complete.clear()
            self._last_error = type(error).__name__
        try:
            self.dispatcher.release()
        except (OSError, sqlite3.Error, ValueError):
            pass

    def _sweep_workflow_deadlines(self, force: bool = False, *, generation: Optional[int] = None) -> None:
        # Serialize periodic work with the forced sweep during lease recovery.
        # Admission is checked after obtaining the lock, not before waiting.
        with self._deadline_sweep_lock:
            if self._dispatch_stop.is_set() or self._last_error:
                return
            started_at = time.monotonic()
            if not force and started_at < self._next_workflow_deadline_sweep:
                return
            dispatcher = self.dispatcher
            control = dispatcher.control_plane
            write_guard = self._scheduler_run_write_guard(generation)
            idle = False
            if generation is not None:
                if self._generation(admitting=True) != generation:
                    return
                if not force and control.storage == "sqlite" and control.executor.store.db_path == dispatcher.store.db_path:
                    idle = control.executor.store.idle_deadline_sweep_for_lease(
                        datetime.now(timezone.utc).isoformat(), dispatcher.LEASE_NAME, dispatcher.owner_id,
                    )
                if not idle and not self._admit_scheduler_work(generation):
                    return
            elif force and not dispatcher.has_current_lease():
                raise SchedulerLeaseError("scheduler lease was lost before deadline recovery")
            if not idle:
                control.expire_workflow_deadlines(now=datetime.now(timezone.utc).isoformat(), write_guard=write_guard)
            # A peer can take the lease after the idle observation has opened its WAL snapshot.
            write_guard()
            self._next_workflow_deadline_sweep = (
                started_at + WORKFLOW_DEADLINE_SWEEP_INTERVAL_SECONDS
            )
            if self.telemetry is not None:
                try:
                    self.telemetry.observe_workflow_deadline_sweep_completed()
                except Exception:
                    pass  # Metrics must not affect scheduler readiness or durable work.

    def _try_recover_scheduler(self) -> None:
        if self._last_error or not self.dispatcher.try_acquire():
            return
        # The attempt may have waited for the writer while another thread
        # recorded a fatal fault and released our previous ownership.
        if self._last_error:
            self.dispatcher.release()
            return
        try:
            self._recover_after_acquire()
        except SchedulerLeaseError:
            # A competing lease is normal standby, not a permanent fault.
            # Release only our own row so a later heartbeat can try again.
            self.dispatcher.release()
            return
        self._mark_recovery_complete()

    def _recovery_batches(self):
        """Yield between full batches, after their writer transaction has closed."""
        limit = MAX_SERVICE_SCHEDULER_BATCH
        guard = self._scheduler_run_write_guard()
        control = self.dispatcher.control_plane
        while self.dispatcher.recover_stale_claims(max_items=limit, after_acquire=True) >= limit:
            yield "stale-claim recovery"
        while control.recover_interrupted_runs_batch(max_items=limit, write_guard=guard)[1] >= limit:
            yield "interrupted-run recovery"
        cursor = ""
        while True:
            _, processed, next_cursor = control.reconcile_interrupted_run_audits_batch(
                max_items=limit, after_run_id=cursor, write_guard=guard)
            if processed < limit or not next_cursor or next_cursor == cursor:
                return
            yield "interrupted-run audit reconciliation"
            cursor = next_cursor

    def _recover_after_acquire(self) -> None:
        for phase in self._recovery_batches():
            if not self.dispatcher.renew():
                raise SchedulerLeaseError(f"scheduler lease was lost during {phase}")
        self._sweep_workflow_deadlines(force=True)


def serve_runtime_service(
    config: ServiceConfig,
    ready_callback: Optional[Callable[[RuntimeService], None]] = None,
    event_logger=None,
) -> None:
    """Serve until SIGINT/SIGTERM or an explicit graceful shutdown request."""

    from .api.tracing import service_exporter
    with service_exporter():
        service = RuntimeService(config, event_logger=event_logger)
        try:
            previous_handlers = _install_signal_handlers(service)
        except BaseException:
            service._abort_startup()
            raise
        try:
            service.serve(ready_callback=ready_callback)
        finally:
            _restore_signal_handlers(previous_handlers)


def _install_signal_handlers(service: RuntimeService):
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous = {}
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, service.request_shutdown_from_signal)
    except BaseException:
        with suppress(Exception):
            _restore_signal_handlers(previous)
        raise
    return previous


def _restore_signal_handlers(previous) -> None:
    if threading.current_thread() is not threading.main_thread():
        return
    for signum, handler in previous.items():
        signal.signal(signum, handler)


@contextmanager
def _loop_signal_wakeup(service: RuntimeService, loop):
    if os.name != "posix" or signal.getsignal(signal.SIGTERM) != service.request_shutdown_from_signal:
        yield
        return
    # The OS can deliver a process signal to a worker while the main thread is
    # blocked in the selector. Wake it at signal receipt, before Python runs
    # the main-thread handler and schedules the drain.
    reader, writer = socket.socketpair()

    def drain():
        with suppress(BlockingIOError):
            reader.recv(256)

    with reader, writer, ExitStack() as cleanup:
        reader.setblocking(False)
        writer.setblocking(False)
        loop.add_reader(reader, drain)
        cleanup.callback(loop.remove_reader, reader)
        previous = signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
        cleanup.callback(signal.set_wakeup_fd, previous)
        yield


class _RuntimeListener:
    """Own the socket passed to Uvicorn, including when startup exits early."""
    def __init__(self, host, port):
        address = "127.0.0.1" if host == "localhost" else host
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.socket = socket.create_server((address, port), family=family)
        self.server_address = self.socket.getsockname()
        self.server_port = self.server_address[1]

    def server_close(self):
        self.socket.close()


def _approval_outcome_query(request_path: str) -> Optional[int]:
    target = urlsplit(request_path)
    if not re.search(r"(?:^|&)approval_outcome(?:=|&|$)", target.query):
        return None  # Preserve ordinary run-detail queries and responses.
    match = re.fullmatch(r"approval_outcome=([1-9][0-9]{0,9})", target.query)
    if match is None or target.fragment:
        raise ValueError("approval outcome query is invalid")
    return normalize_expected_waiting_sequence(int(match.group(1)))


_run_page_query = pagination.RUN_PAGE.parse
_audit_event_page_query = pagination.AUDIT_PAGE.parse
_recurring_schedule_dispatch_page_query = pagination.DISPATCH_PAGE.parse
_backup_inventory_query = pagination.BACKUPS.parse
_backup_inventory_page_query = pagination.BACKUP_PAGE.parse


def _run_audit_page_query(query: str) -> Dict[str, object]:
    if len(query) > 512:
        raise ValueError("run audit page query is invalid")
    fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
    if (fields.get("page") != ["1"] or set(fields) - {"page", "max_items", "cursor"}
            or any(len(values) != 1 for values in fields.values())):
        raise ValueError("run audit page query is invalid")
    raw_limit = fields.get("max_items", [str(MAX_RUN_AUDIT_PAGE_ITEMS)])[0]
    if not re.fullmatch(r"[1-9][0-9]?", raw_limit):
        raise ValueError("run audit page query is invalid")
    max_items = int(raw_limit)
    cursor = fields.get("cursor", [""])[0]
    run_audit_page_position(max_items, cursor)
    return {"max_items": max_items, "cursor": cursor}
