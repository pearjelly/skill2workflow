"""Long-running single-instance runtime service boundary."""

from __future__ import annotations

import hmac
import json
import os
import re
import selectors
import signal
import socket
import socketserver
import sqlite3
import stat
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from ._json_values import DuplicateJsonKeyError, request_json_object, unique_json_object
from ._secret_file import read_secret_file, read_stable_regular_file
from .backup import (
    MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
    MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
    build_remote_backup_inventory,
    build_remote_backup_inventory_page,
    build_remote_backup_retention_plan,
    build_state_backup_readiness_report,
    inspect_state_backup_readiness,
    normalize_backup_retention_policy,
)
from .artifact_io import WorkflowCandidateMismatch, validate_expected_candidate_checksum
from .approval_review import _approval_outcome_report
from .control_plane import (
    LocalControlPlane, MAX_RUN_AUDIT_PAGE_ITEMS, MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES,
    MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES, RUN_AUDIT_SUMMARY_SCHEMA_VERSION,
    WaitingAuditConflict, last_recorded_approval, normalize_expected_waiting_sequence, run_audit_page_position,
)
from .connectors import ConnectorRuntime, normalize_http_allowed_origins
from .credentials import (
    DirectoryCredentialProvider,
    LarkTenantAccessTokenCredentialProvider,
    validate_lark_tenant_access_token_config,
)
from .explain import (
    MAX_WORKFLOW_EXPLANATION_BYTES,
    build_workflow_explanation,
)
from .preflight import (
    HttpMappingPreflightBudgetError,
    MAX_WORKFLOW_PREFLIGHT_BYTES,
    MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS,
    build_workflow_preflight,
    normalize_preflight_input,
    build_workflow_release_preflight,
    build_workflow_release_request_preflight,
    build_workflow_release_target_review,
    WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION,
)
from .dashboard import (
    MAX_LIVE_SNAPSHOT_BYTES,
    MAX_RECURRING_SCHEDULE_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES,
    build_recurring_schedule_create_response,
    build_recurring_schedule_update_response,
    build_recurring_schedule_patch_response,
    build_recurring_schedule_delete_response,
    MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
    MAX_WORKFLOW_INVENTORY_ITEMS,
    MAX_RUN_DETAIL_EVENTS,
    MAX_RUN_LIST_ITEMS,
    MAX_SUPPORT_BUNDLE_BYTES,
    build_control_snapshot_from_control,
    build_recurring_schedule_list_from_store,
    build_recurring_schedule_dispatch_list_from_store,
    build_recurring_schedule_dispatch_page_from_store,
    build_recurring_schedule_dispatch_review_response,
    build_workflow_artifact_report_from_control,
    build_workflow_inventory_from_control,
    build_run_detail_from_control,
    build_run_list_from_control,
    build_run_page_from_control,
    build_audit_event_page_from_control,
    MAX_AUDIT_EVENT_LIST_ITEMS,
    build_support_bundle_from_control,
)
from .schedules import (
    MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES, RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
    MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES,
    RecurringScheduleDispatcher, ScheduleKeyRepairConflict, ScheduleRevisionConflict,
    ScheduleTriggerKeyError, SchedulerLeaseError, ScheduleUpdateOperationConflict,
    valid_recurring_schedule_edit_state, validate_recurring_schedule_revision,
    validate_recurring_schedule_update_operation, validate_recurring_schedule_update_operation_id,
)
from .retention import (
    build_state_retention_readiness_report,
    normalize_retention_policy,
)
from .operational_readiness import (
    MAX_WORKSPACE_READINESS_REQUEST_BYTES,
    WORKSPACE_READINESS_MISMATCH,
    WORKSPACE_READINESS_SCHEMA_VERSION,
    WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION,
    OPERATIONAL_READINESS_SCHEMA_VERSION,
    _workspace_directory_identity,
    _workspace_proof_for_identity,
    validate_workspace_readiness_request,
    build_operational_readiness_report,
)
from .state_layout import ensure_service_state_layout, mark_service_state_initialized
from .state_layout import (
    CURRENT_STATE_LAYOUT_VERSION,
    EMPTY_STATE_LAYOUT,
    inspect_state_layout,
    validate_current_state_marker,
)
from .telemetry import RuntimeTelemetry
from .storage import ExecutionFencedError
from .triggers import TriggerIdempotencyError
from .webhooks import (
    MAX_REQUEST_BODY_BYTES,
    WebhookError,
    handle_webhook_request,
    read_request_body,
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
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
MAX_AUTH_TOKEN_BYTES = 16 * 1024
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
MAX_CONCURRENT_BUSINESS_REQUESTS = 16
_TRIGGER_RECEIPT_PATH = "/api/v1/trigger-receipts"
_TRIGGER_RUN_REVIEW_PATH = "/api/v1/trigger-run-reviews"
REQUEST_SOCKET_TIMEOUT_SECONDS = 5.0
WORKFLOW_DEADLINE_SWEEP_INTERVAL_SECONDS = 1.0
MAX_SERVICE_SCHEDULER_BATCH = 100
_MUTATING_REQUEST_ROUTES = frozenset(
    {
        "workflow_trigger",
        "workflow_release",
        "workflow_promotion",
        "workflow_deprecation",
        "recurring_schedule_action",
        "recurring_schedule_create",
        "recurring_schedule_update",
        "recurring_schedule_patch",
        "recurring_schedule_delete",
        "run_resume",
        "run_cancel",
    }
)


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
    """Validate a decoded service configuration without reading the filesystem."""

    if not isinstance(payload, dict):
        raise ValueError("service config must be a JSON object")
    if set(payload) != {"schema_version", "service", "runtime", "auth", "credentials"}:
        raise ValueError(
            "service config must contain only schema_version, service, runtime, auth, and credentials"
        )
    if payload.get("schema_version") != SERVICE_SCHEMA_VERSION:
        raise ValueError(f"service config schema_version must be {SERVICE_SCHEMA_VERSION}")

    service = payload.get("service")
    runtime = payload.get("runtime")
    auth = payload.get("auth")
    credentials = payload.get("credentials")
    if not isinstance(service, dict) or set(service) != {"host", "port"}:
        raise ValueError("service config service must contain only host and port")
    if not isinstance(runtime, dict) or not set(runtime).issubset(
        {"state_dir", "storage", "backup_parent_dir", "http_allowed_origins", "recurring_dispatch_enabled"}
    ) or set(runtime) < {"state_dir", "storage"}:
        raise ValueError(
            "service config runtime must contain state_dir and storage, with optional "
            "backup_parent_dir, http_allowed_origins, and recurring_dispatch_enabled"
        )
    if not isinstance(auth, dict) or set(auth) != {"provider", "token_file"}:
        raise ValueError("service config auth must contain only provider and token_file")
    if auth.get("provider") != "bearer_token_file":
        raise ValueError("service config auth.provider must be bearer_token_file")
    if not isinstance(credentials, dict) or not set(credentials).issubset(
        {"provider", "directory", "lark_tenant_access_token"}
    ) or set(credentials) < {"provider", "directory"}:
        raise ValueError("service config credentials must contain provider and directory, with optional lark_tenant_access_token")
    if credentials.get("provider") != "directory":
        raise ValueError("service config credentials.provider must be directory")

    host = service.get("host")
    port = service.get("port")
    state_dir_value = runtime.get("state_dir")
    storage = runtime.get("storage")
    recurring_dispatch_enabled = runtime.get("recurring_dispatch_enabled", True)
    if type(recurring_dispatch_enabled) is not bool:
        raise ValueError("service runtime.recurring_dispatch_enabled must be a boolean")
    auth_token_file = _absolute_path(auth.get("token_file"), "service auth.token_file")
    credential_dir = _absolute_path(credentials.get("directory"), "service credentials.directory")
    lark_tenant_access_token = credentials.get("lark_tenant_access_token")
    if lark_tenant_access_token is not None:
        if not isinstance(lark_tenant_access_token, dict) or set(lark_tenant_access_token) != {
            "handle", "app_id", "app_secret_handle"
        }:
            raise ValueError("service credentials.lark_tenant_access_token is invalid")
        try:
            validate_lark_tenant_access_token_config(
                handle=lark_tenant_access_token.get("handle"),
                app_id=lark_tenant_access_token.get("app_id"),
                app_secret_handle=lark_tenant_access_token.get("app_secret_handle"),
            )
        except (TypeError, ValueError):
            raise ValueError("service credentials.lark_tenant_access_token is invalid") from None
    backup_parent_dir = (
        _absolute_path(runtime.get("backup_parent_dir"), "service runtime.backup_parent_dir")
        if "backup_parent_dir" in runtime
        else None
    )
    try:
        http_allowed_origins = normalize_http_allowed_origins(
            runtime.get("http_allowed_origins"),
            label="service runtime.http_allowed_origins",
        )
    except ValueError:
        raise
    if not isinstance(host, str) or host not in _LOOPBACK_HOSTS:
        raise ValueError(
            "service host must be an explicit loopback address behind the external TLS boundary"
        )
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("service port must be an integer from 0 through 65535")
    if not isinstance(state_dir_value, str) or not state_dir_value.strip():
        raise ValueError("service runtime.state_dir must be a non-empty absolute path")
    state_dir = Path(state_dir_value)
    if not state_dir.is_absolute():
        raise ValueError("service runtime.state_dir must be an absolute path")
    if storage != "sqlite":
        raise ValueError("service runtime.storage must be sqlite")
    return ServiceConfig(
        host=host,
        port=port,
        state_dir=state_dir,
        storage=storage,
        auth_token_file=auth_token_file,
        credential_dir=credential_dir,
        lark_tenant_access_token=lark_tenant_access_token,
        backup_parent_dir=backup_parent_dir,
        http_allowed_origins=http_allowed_origins,
        recurring_dispatch_enabled=recurring_dispatch_enabled,
    )


class FileBearerTokenAuthenticator:
    """Authenticate one team token from an external file, rereading it per request."""

    def __init__(self, token_file: Path):
        self.token_file = Path(token_file)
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
        return read_service_bearer_token(self.token_file)


def read_service_bearer_token(token_file: Path) -> str:
    """Read one private Bearer token through a bounded, identity-checked descriptor."""

    payload = read_secret_file(
        token_file,
        label="service auth token file",
        max_bytes=MAX_AUTH_TOKEN_BYTES,
        oversized_message="service auth token file exceeds the size limit",
    )
    try:
        token = payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("service auth token file is unavailable") from error
    if token.endswith("\r\n"):
        token = token[:-2]
    elif token.endswith("\n"):
        token = token[:-1]
    if len(token.encode("utf-8")) < 32 or "\r" in token or "\n" in token:
        raise ValueError("service auth token must be one line with at least 32 UTF-8 bytes")
    return token


class RuntimeService:
    """Own one local HTTP server and its readiness lifecycle."""

    def __init__(self, config: ServiceConfig, event_logger=None):
        self.config = config
        validate_service_runtime_environment(config)
        self._workspace_identity = _workspace_directory_identity(config.state_dir)
        ensure_service_state_layout(config.state_dir)
        self.telemetry = RuntimeTelemetry(config.state_dir)
        self.authenticator = FileBearerTokenAuthenticator(config.auth_token_file)
        directory_credentials = DirectoryCredentialProvider(config.credential_dir)
        self.credential_provider = directory_credentials
        if config.lark_tenant_access_token is not None:
            self.credential_provider = LarkTenantAccessTokenCredentialProvider(
                directory_credentials,
                **config.lark_tenant_access_token,
            )
        self.connector_runtime = ConnectorRuntime(
            http_allowed_origins=config.http_allowed_origins,
        )
        self.scheduler = ServiceScheduleLoop(
            config.state_dir,
            credential_provider=self.credential_provider,
            connector_runtime=self.connector_runtime,
            telemetry=self.telemetry,
            recurring_dispatch_enabled=config.recurring_dispatch_enabled,
        )
        self.control_plane = LocalControlPlane(
            config.state_dir,
            storage=config.storage,
            credential_provider=self.credential_provider,
            connector_runtime=self.connector_runtime,
            execution_owner=self.scheduler.dispatcher.owner_id,
        )
        inspect_state_backup_readiness(
            config.state_dir,
            require_stopped=False,
        )
        mark_service_state_initialized(config.state_dir)
        if _workspace_directory_identity(config.state_dir) != self._workspace_identity:
            raise ValueError("service state directory changed during startup")
        self.event_logger = event_logger
        self._request_admission = threading.BoundedSemaphore(
            MAX_CONCURRENT_BUSINESS_REQUESTS
        )
        # Lifecycle transitions can be driven by the serving thread, a signal
        # handler, or an embedding caller.  An RLock keeps the ready/draining
        # decision atomic and remains safe when a signal is delivered while
        # the serving thread already owns the lock.
        self._lifecycle_lock = threading.RLock()
        self._status = "starting"
        self._shutdown_writer: Optional[socket.socket] = None
        self._server = _http_server(config.host, config.port, _handler_for(self))
        self._server.timeout = 0.2
        self._log_lifecycle("starting")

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

    def readiness(self):
        if self.status != "ready":
            return 503, {"service": "skill2workflow", "status": "not_ready"}
        try:
            if not self.authenticator.is_ready() or not self.credential_provider.is_ready():
                raise ValueError("security provider unavailable")
            if not self.scheduler.is_ready():
                raise ValueError("scheduler lease unavailable")
            self.control_plane.check_workflow_registry()
        except (OSError, sqlite3.Error, ValueError):
            return 503, {"service": "skill2workflow", "status": "not_ready"}
        return 200, {
            "service": "skill2workflow",
            "status": "ready",
            "storage": self.config.storage,
        }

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

    def admit_request(self, route: str) -> str:
        """Atomically decide whether one request may enter the service.

        The lifecycle decision and business-request semaphore acquisition share
        one short critical section.  A request admitted before shutdown may
        finish normally; a mutating request arriving after ``draining`` is
        published is rejected before authentication, body parsing, or any
        control-plane side effect.  Read-only diagnostics remain available for
        shutdown investigation.
        """

        with self._lifecycle_lock:
            if self._status == "draining" and route in _MUTATING_REQUEST_ROUTES:
                return "draining"
            if route in {"health", "readiness"}:
                return "allowed"
            if not self._request_admission.acquire(blocking=False):
                return "busy"
            return "admitted"

    def serve(self, ready_callback: Optional[Callable[["RuntimeService"], None]] = None) -> None:
        had_primary_error = False
        try:
            try:
                self.scheduler.start()
                self._serve_listener(ready_callback)
            except BaseException:
                had_primary_error = True
                raise
        finally:
            cleanup_error = None
            try:
                self._server.server_close()
            except BaseException as error:
                cleanup_error = error
            try:
                self.scheduler.stop()
            except BaseException as error:
                if cleanup_error is None:
                    cleanup_error = error
            finally:
                with self._lifecycle_lock:
                    self._status = "stopped"
                    self._log_lifecycle("stopped")
            if cleanup_error is not None and not had_primary_error:
                raise cleanup_error

    def _serve_listener(self, ready_callback) -> None:
        reader, writer = socket.socketpair()
        with reader, writer, selectors.DefaultSelector() as selector:
            selector.register(reader, selectors.EVENT_READ)
            selector.register(self._server, selectors.EVENT_READ)
            try:
                with self._lifecycle_lock:
                    self._shutdown_writer = writer
                    if self._status == "draining":
                        return
                    self._status = "ready"
                    # Signal handlers on this thread can re-enter the RLock
                    # between the above check and store. EOF is irreversible.
                    if writer.fileno() == -1:
                        self._status = "draining"
                        return
                    self._log_lifecycle("ready")
                if ready_callback:
                    ready_callback(self)
                while self.status == "ready":
                    events = selector.select()
                    if any(key.fileobj is reader for key, _ in events):
                        return
                    if events and self.status == "ready":
                        self._server.handle_request()
            finally:
                with self._lifecycle_lock:
                    self._shutdown_writer = None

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
    """Validate the non-network startup boundary without changing service state."""

    FileBearerTokenAuthenticator(config.auth_token_file)
    _require_private_directory(config.credential_dir, "service credential directory")
    DirectoryCredentialProvider(config.credential_dir)
    return validate_service_state_environment(config)


def validate_service_state_environment(config: ServiceConfig) -> str:
    """Validate only the private, compatible, read-only SQLite state boundary."""

    _require_private_directory(config.state_dir, "service state directory")
    layout = inspect_state_layout(config.state_dir)
    if layout == EMPTY_STATE_LAYOUT:
        return layout
    ensure_service_state_layout(config.state_dir)
    marker = validate_current_state_marker(config.state_dir)
    if not marker["service_initialized"]:
        return EMPTY_STATE_LAYOUT
    inspect_state_backup_readiness(config.state_dir, require_stopped=False)
    if layout != CURRENT_STATE_LAYOUT_VERSION:
        raise ValueError("service state layout is not current")
    return layout


def _require_private_directory(path: Path, label: str) -> None:
    value = Path(path)
    try:
        details = value.lstat()
    except OSError as error:
        raise ValueError(f"{label} must exist") from error
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise ValueError(f"{label} must be a non-symlink directory")
    if stat.S_IMODE(details.st_mode) & 0o077:
        raise ValueError(f"{label} must not be accessible by group or others")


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
    ):
        if type(recurring_dispatch_enabled) is not bool:
            raise ValueError("recurring dispatch setting must be a boolean")
        self._recurring_dispatch_enabled = recurring_dispatch_enabled
        self.dispatcher = RecurringScheduleDispatcher(
            state_dir,
            credential_provider=credential_provider,
            connector_runtime=connector_runtime,
            lease_seconds=10,
        )
        self.telemetry = telemetry
        self._dispatch_stop = threading.Event()
        self._heartbeat_stop = threading.Event()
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
        if self._heartbeat_thread:
            self._heartbeat_thread.join()
        self.dispatcher.release()

    def stop_dispatching(self) -> None:
        """Prevent new scheduled work without waiting for already admitted work."""

        with self._dispatch_gate_lock:
            self._dispatch_enabled = False
            self._dispatch_stop.set()
            # Stop new admissions, but preserve recovery for HTTP writes already
            # admitted. A lost lease still invalidates them during drain.

    def capture_operator_write_guard(self) -> Callable[[sqlite3.Connection], None]:
        """Bind a request to its recovery generation and transaction-time lease."""
        check_recovery = self._capture_recovery_guard()

        def check(connection: sqlite3.Connection) -> None:
            check_recovery()
            self.dispatcher.require_current_lease(connection)

        return check

    def capture_execution_guard(self) -> Callable[[], None]:
        """Keep a run mutation on the recovery generation that admitted it."""
        check_recovery = self._capture_recovery_guard()

        def check() -> None:
            check_recovery()
            try:
                owned = self.dispatcher.has_current_lease()
            except (OSError, ValueError, sqlite3.Error):
                owned = False
            if not owned:
                raise SchedulerLeaseError("scheduler lease is unavailable during run mutation")
            check_recovery()

        return check

    def _capture_recovery_guard(self, generation: Optional[int] = None) -> Callable[[], None]:
        with self._dispatch_gate_lock:
            expected = self._recovery_generation if generation is None else generation

        def check() -> None:
            with self._dispatch_gate_lock:
                if (expected != self._recovery_generation or self._last_error
                        or not self._recovery_complete.is_set()):
                    raise SchedulerLeaseError("scheduler recovery changed before the write")

        return check

    def _scheduler_run_write_guard(self, generation: Optional[int] = None) -> Callable[[], None]:
        """Recheck ownership after obtaining a run or audit writer lock."""
        check_recovery = self._capture_recovery_guard(generation) if generation is not None else None

        def check() -> None:
            if check_recovery is not None:
                check_recovery()
            if not self.dispatcher.has_current_lease():
                raise SchedulerLeaseError("scheduler lease was lost before a background write")
            if check_recovery is not None:
                check_recovery()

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
            self._heartbeat_stop.wait(delay)

    def _dispatch(self) -> None:
        while not self._dispatch_stop.is_set():
            if not self._admit_dispatch():
                return
            try:
                with self._dispatch_gate_lock:
                    generation = self._recovery_generation
                if self._admit_scheduler_work(generation):
                    tracked_dispatch = False
                    if self.telemetry is not None:
                        try:
                            tracked_dispatch = self.telemetry.begin_scheduler_dispatch()
                        except Exception:
                            # Operational metrics are best-effort and must not
                            # change recurring-trigger execution semantics.
                            tracked_dispatch = False
                    try:
                        self.dispatcher.dispatch_due(
                            datetime.now(timezone.utc).isoformat(),
                            max_items=MAX_SERVICE_SCHEDULER_BATCH,
                            admit_trigger=lambda: self._admit_scheduler_work(generation),
                            claim_guard=lambda: self._require_dispatch_generation(generation),
                        )
                    finally:
                        if self.telemetry is not None:
                            try:
                                self.telemetry.end_scheduler_dispatch(tracked_dispatch)
                            except Exception:
                                pass
            except SchedulerLeaseError:
                pass
            except Exception as error:
                self._record_failure(error)
            self._dispatch_stop.wait(0.2)

    def _poll_deadlines(self) -> None:
        while not self._dispatch_stop.is_set():
            try:
                with self._dispatch_gate_lock:
                    generation = self._recovery_generation
                self._sweep_workflow_deadlines(generation=generation)
            except SchedulerLeaseError:
                pass
            except Exception as error:
                self._record_failure(error)
            self._dispatch_stop.wait(0.2)

    def _admit_dispatch(self) -> bool:
        """Atomically admit one new recurring dispatch before shutdown."""

        with self._dispatch_gate_lock:
            return self._recurring_dispatch_enabled and self._dispatch_enabled

    def _mark_recovery_complete(self) -> None:
        with self._dispatch_gate_lock:
            if not self._dispatch_stop.is_set() and not self._last_error:
                self._recovery_generation += 1
                self._recovery_complete.set()

    def _admit_scheduler_work(self, generation: int) -> bool:
        """Check lease and recovery before admitting scheduled work."""

        with self._dispatch_gate_lock:
            if (not self._dispatch_enabled or self._last_error or not self._recovery_complete.is_set()
                    or generation != self._recovery_generation):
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
        with self._dispatch_gate_lock:
            return bool(self._dispatch_enabled and self._recovery_complete.is_set()
                        and not self._last_error and generation == self._recovery_generation)

    def _require_dispatch_generation(self, generation: int) -> None:
        # Called from the SQLite claim transaction: only check in-memory
        # admission here; ownership is read on that transaction's connection.
        with self._dispatch_gate_lock:
            if (not self._dispatch_enabled or not self._recovery_complete.is_set()
                    or self._last_error or generation != self._recovery_generation):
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
            if generation is not None:
                if not self._admit_scheduler_work(generation):
                    return
            elif force and not self.dispatcher.has_current_lease():
                raise SchedulerLeaseError("scheduler lease was lost before deadline recovery")
            write_guard = self._scheduler_run_write_guard(generation)
            self.dispatcher.control_plane.expire_workflow_deadlines(
                now=datetime.now(timezone.utc).isoformat(), write_guard=write_guard,
            )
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
        if not self.dispatcher.try_acquire():
            return
        try:
            self._recover_after_acquire()
        except SchedulerLeaseError:
            # A competing lease is normal standby, not a permanent fault.
            # Release only our own row so a later heartbeat can try again.
            self.dispatcher.release()
            return
        self._mark_recovery_complete()

    def _recover_after_acquire(self) -> None:
        write_guard = self._scheduler_run_write_guard()
        while True:
            recovered = self.dispatcher.recover_stale_claims(
                max_items=MAX_SERVICE_SCHEDULER_BATCH,
                after_acquire=True,
            )
            if recovered < MAX_SERVICE_SCHEDULER_BATCH:
                break
            if not self.dispatcher.renew():
                raise SchedulerLeaseError("scheduler lease was lost during stale-claim recovery")
        while True:
            _recovered, processed = (
                self.dispatcher.control_plane.recover_interrupted_runs_batch(
                    max_items=MAX_SERVICE_SCHEDULER_BATCH, write_guard=write_guard,
                )
            )
            if processed < MAX_SERVICE_SCHEDULER_BATCH:
                break
            if not self.dispatcher.renew():
                raise SchedulerLeaseError(
                    "scheduler lease was lost during interrupted-run recovery"
                )
        after_run_id = ""
        while True:
            _repaired, processed, next_run_id = (
                self.dispatcher.control_plane.reconcile_interrupted_run_audits_batch(
                    max_items=MAX_SERVICE_SCHEDULER_BATCH,
                    after_run_id=after_run_id,
                    write_guard=write_guard,
                )
            )
            if processed < MAX_SERVICE_SCHEDULER_BATCH:
                break
            if not next_run_id or next_run_id == after_run_id:
                break
            if not self.dispatcher.renew():
                raise SchedulerLeaseError(
                    "scheduler lease was lost during interrupted-run audit reconciliation"
                )
            after_run_id = next_run_id
        self._sweep_workflow_deadlines(force=True)


def serve_runtime_service(
    config: ServiceConfig,
    ready_callback: Optional[Callable[[RuntimeService], None]] = None,
    event_logger=None,
) -> None:
    """Serve until SIGINT/SIGTERM or an explicit graceful shutdown request."""

    service = RuntimeService(config, event_logger=event_logger)
    previous_handlers = _install_signal_handlers(service)
    try:
        service.serve(ready_callback=ready_callback)
    finally:
        _restore_signal_handlers(previous_handlers)


def _install_signal_handlers(service: RuntimeService):
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, lambda _signum, _frame: service.begin_shutdown())
    return previous


def _restore_signal_handlers(previous) -> None:
    if threading.current_thread() is not threading.main_thread():
        return
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def _handler_for(service: RuntimeService):
    class RuntimeRequestHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(REQUEST_SOCKET_TIMEOUT_SECONDS)

        def do_GET(self):
            self._dispatch_request()

        def do_POST(self):
            self._dispatch_request()

        def do_PUT(self):
            self._dispatch_request()

        def do_PATCH(self):
            self._dispatch_request()

        def do_DELETE(self):
            self._dispatch_request()

        def _dispatch_request(self):
            started_at = time.monotonic()
            path = urlsplit(self.path).path
            route = _request_route(self.command, path)
            self._response_status = 500
            self._response_started = False
            admission = service.admit_request(route)
            tracked_request = False
            if admission == "admitted":
                try:
                    tracked_request = service.telemetry.begin_request(route)
                except Exception:
                    # Metrics are best-effort and must never change request
                    # admission or turn a successful handler into a failure.
                    tracked_request = False
            try:
                try:
                    if admission == "draining":
                        self._send_json(
                            503,
                            {"error": "service is draining"},
                            headers={"Retry-After": "1"},
                        )
                    elif admission == "busy":
                        self._send_json(
                            429,
                            {"error": "service concurrency limit reached"},
                            headers={"Retry-After": "1"},
                        )
                    elif self.command == "GET" and path == "/healthz":
                        self._send_json(200, {"service": "skill2workflow", "status": "ok"})
                    elif self.command == "GET" and path == "/readyz":
                        status_code, payload = service.readiness()
                        self._send_json(status_code, payload)
                    elif self.command == "GET" and path == "/metrics":
                        self._handle_metrics()
                    elif self.command == "GET" and path == "/api/v1/control-snapshot":
                        self._handle_control_snapshot()
                    elif self.command == "GET" and path == "/api/v1/workflow-artifacts":
                        self._handle_workflow_artifact_report()
                    elif self.command == "GET" and path == "/api/v1/backup-readiness":
                        self._handle_backup_readiness()
                    elif self.command == "GET" and path == "/api/v1/backup-inventory":
                        self._handle_backup_inventory()
                    elif self.command == "GET" and path == "/api/v1/backup-inventory-pages":
                        self._handle_backup_inventory_page()
                    elif self.command == "POST" and path == "/api/v1/backup-retention-plan":
                        self._handle_backup_retention_plan()
                    elif self.command == "POST" and path == "/api/v1/retention-readiness":
                        self._handle_retention_readiness()
                    elif self.command in {"GET", "POST"} and path == "/api/v1/operational-readiness":
                        self._handle_operational_readiness(check_workspace=self.command == "POST")
                    elif self.command == "GET" and path == "/api/v1/audit-integrity":
                        self._handle_audit_integrity()
                    elif self.command == "GET" and path == "/api/v1/runtime-info":
                        self._handle_runtime_info()
                    elif self.command == "GET" and path == "/api/v1/workflows":
                        self._handle_workflow_inventory()
                    elif self.command == "GET" and _workflow_explanation_parts(path) is not None:
                        self._handle_workflow_explanation(_workflow_explanation_parts(path))
                    elif self.command == "POST" and _workflow_preflight_parts(path) is not None:
                        self._handle_workflow_preflight(_workflow_preflight_parts(path))
                    elif path == _TRIGGER_RECEIPT_PATH or path.startswith(_TRIGGER_RECEIPT_PATH + "/"):
                        self._handle_trigger_lookup(_trigger_lookup_parts(path, _TRIGGER_RECEIPT_PATH))
                    elif path == _TRIGGER_RUN_REVIEW_PATH or path.startswith(_TRIGGER_RUN_REVIEW_PATH + "/"):
                        self._handle_trigger_lookup(_trigger_lookup_parts(path, _TRIGGER_RUN_REVIEW_PATH), find_run=True)
                    elif self.command == "POST" and path == "/api/v1/workflow-release-preflights":
                        self._handle_workflow_release_preflight()
                    elif self.command == "POST" and path == "/api/v1/workflow-release-target-reviews":
                        self._handle_workflow_release_target_review()
                    elif self.command == "POST" and path == "/api/v1/workflow-releases":
                        self._handle_workflow_release()
                    elif self.command == "POST" and path == "/api/v1/workflow-promotions":
                        self._handle_workflow_promotion()
                    elif self.command == "POST" and path == "/api/v1/workflow-deprecations":
                        self._handle_workflow_deprecation()
                    elif self.command == "GET" and _workflow_diff_parts(path) is not None:
                        self._handle_workflow_diff(_workflow_diff_parts(path))
                    elif self.command == "GET" and path == "/api/v1/recurring-schedules":
                        self._handle_recurring_schedule_list()
                    elif self.command == "GET" and _recurring_schedule_update_receipt_id(path):
                        self._handle_recurring_schedule_update_receipt(_recurring_schedule_update_receipt_id(path))
                    elif self.command == "GET" and _recurring_schedule_update(path):
                        self._handle_recurring_schedule_edit_state(_recurring_schedule_update(path))
                    elif self.command == "POST" and path == "/api/v1/recurring-schedules":
                        self._handle_recurring_schedule_create()
                    elif self.command == "PATCH" and _recurring_schedule_patch(path):
                        self._handle_recurring_schedule_patch(
                            _recurring_schedule_patch(path)
                        )
                    elif self.command == "PUT" and _recurring_schedule_update(path):
                        self._handle_recurring_schedule_update(
                            _recurring_schedule_update(path)
                        )
                    elif self.command == "DELETE" and _recurring_schedule_delete(path):
                        self._handle_recurring_schedule_delete(
                            _recurring_schedule_delete(path)
                        )
                    elif self.command == "POST" and _recurring_schedule_action(path):
                        schedule_id, action = _recurring_schedule_action(path)
                        self._handle_recurring_schedule_action(
                            schedule_id,
                            enabled=action == "enable",
                        )
                    elif self.command in {"GET", "POST"} and _recurring_schedule_dispatch_review(path):
                        self._handle_recurring_schedule_dispatch_review(
                            _recurring_schedule_dispatch_review(path),
                            write=self.command == "POST",
                        )
                    elif _recurring_schedule_dispatch_id(path, "run"):
                        self._handle_recurring_dispatch_run_review(_recurring_schedule_dispatch_id(path, "run"))
                    elif self.command == "GET" and _recurring_schedule_dispatch_list(path) is not None:
                        self._handle_recurring_schedule_dispatch_list(
                            _recurring_schedule_dispatch_list(path)
                        )
                    elif self.command == "GET" and _recurring_schedule_dispatch_page(path) is not None:
                        self._handle_recurring_schedule_dispatch_page(
                            _recurring_schedule_dispatch_page(path)
                        )
                    elif self.command == "GET" and (
                        path == "/api/v1/audit-consistency"
                        or _audit_consistency_run_id(path)
                    ):
                        self._handle_audit_consistency(_audit_consistency_run_id(path))
                    elif self.command == "GET" and path == "/api/v1/support-bundle":
                        self._handle_support_bundle()
                    elif self.command == "GET" and path == "/runs":
                        self._handle_run_list()
                    elif self.command == "GET" and path == "/api/v1/runs":
                        self._handle_run_page()
                    elif self.command == "GET" and path == "/api/v1/audit-events":
                        self._handle_audit_event_page()
                    elif self.command == "GET" and _run_detail_id(path):
                        self._handle_run_detail(_run_detail_id(path))
                    elif self.command == "POST" and _resume_run_id(path):
                        self._handle_resume(_resume_run_id(path))
                    elif self.command == "POST" and _cancel_run_id(path):
                        self._handle_cancel(_cancel_run_id(path))
                    else:
                        self._handle_webhook()
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    self.close_connection = True
                except Exception:
                    self._send_internal_error()
            finally:
                if admission == "admitted":
                    try:
                        service.telemetry.end_request(tracked_request)
                    except Exception:
                        pass
                    service._request_admission.release()
                try:
                    service.telemetry.observe_http(route, self._response_status)
                except Exception:
                    pass
                if service.event_logger is not None:
                    try:
                        service.event_logger.request_completed(
                            method=self.command,
                            route=route,
                            status_code=self._response_status,
                            duration_ms=(time.monotonic() - started_at) * 1000,
                        )
                    except Exception:
                        pass

        def _send_internal_error(self) -> None:
            """Return one fixed error without exposing unexpected exception details."""

            self.close_connection = True
            if self._response_started:
                return
            try:
                self._send_json(503, {"error": "service unavailable"})
            except (OSError, ValueError):
                self.close_connection = True

        def _handle_metrics(self):
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "metrics request must not include a body"},
                )
                return
            readiness_status, _ = service.readiness()
            try:
                lease_owned = service.scheduler.dispatcher.has_current_lease()
                payload = service.telemetry.render(
                    service_status=service.status,
                    ready=readiness_status == 200,
                    scheduler_lease_owned=lease_owned,
                    recurring_dispatch_enabled=service.config.recurring_dispatch_enabled,
                )
            except (OSError, sqlite3.Error, ValueError):
                self._send_json(503, {"error": "metrics unavailable"})
                return
            self._send_text(200, payload)

        def _handle_control_snapshot(self):
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "live control snapshot request must not include a body"},
                )
                return
            try:
                snapshot = build_control_snapshot_from_control(
                    service.control_plane,
                    max_items=LIVE_CONTROL_SNAPSHOT_MAX_ITEMS,
                )
                snapshot_size = len(
                    json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
                )
                if snapshot_size > MAX_LIVE_CONTROL_SNAPSHOT_BYTES:
                    raise ValueError("control snapshot exceeds response limit")
            except ValueError:
                self._send_json(503, {"error": "control snapshot unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "control snapshot unavailable"})
                return
            self._send_json(200, snapshot)

        def _handle_run_detail(self, run_id: str):
            """Serve a bounded status projection for one authenticated run."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "run detail request must not include a body"},
                )
                return
            from .run_event_page import EventCursorError, build_event_page, parse_event_query
            try:
                options = parse_event_query(urlsplit(self.path).query)
            except ValueError:
                self._send_json(400, {"error": "invalid run event page query"})
                return
            if options is not None:
                try:
                    page = build_event_page(service.control_plane.executor.store, run_id, **options)
                except FileNotFoundError:
                    self._send_json(404, {"error": "run not found"})
                except EventCursorError:
                    self._send_json(409, {"error": "event cursor outside current run"})
                except (ValueError, OSError, sqlite3.Error, RecursionError):
                    self._send_json(503, {"error": "run event page unavailable"})
                else:
                    self._send_json(200, page, compact=True)
                return
            try:
                sequence = _approval_outcome_query(self.path)
            except ValueError:
                self._send_json(400, {"error": "approval outcome query is invalid"})
                return
            if sequence is not None:
                try:
                    approved = service.control_plane.read_recorded_approval(run_id, sequence)
                except FileNotFoundError:
                    self._send_json(404, {"error": "run not found"})
                    return
                except (ValueError, OSError, sqlite3.Error):
                    self._send_json(503, {"error": "approval outcome unavailable"})
                    return
                self._send_json(200, _approval_outcome_report(run_id, sequence, approved), compact=True)
                return
            try:
                detail = build_run_detail_from_control(
                    service.control_plane,
                    run_id,
                    max_events=MAX_RUN_DETAIL_EVENTS,
                )
                encoded = json.dumps(detail, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RUN_DETAIL_RESPONSE_BYTES:
                    raise ValueError("run detail exceeds response limit")
            except FileNotFoundError:
                self._send_json(404, {"error": "run not found"})
                return
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "run detail unavailable"})
                return
            self._send_json(200, detail)

        def _handle_run_list(self):
            """Serve a bounded, redacted list for run discovery."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(400, {"error": "run list request must not include a body"})
                return
            try:
                payload = build_run_list_from_control(
                    service.control_plane,
                    max_items=MAX_RUN_LIST_ITEMS,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RUN_LIST_RESPONSE_BYTES:
                    raise ValueError("run list exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "run list unavailable"})
                return
            self._send_json(200, payload)

        def _handle_run_page(self):
            """Serve a filtered, cursor-paged redacted run projection."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(400, {"error": "run page request must not include a body"})
                return
            try:
                query = _run_page_query(self.path)
                payload = build_run_page_from_control(
                    service.control_plane,
                    max_items=query["max_items"],
                    cursor=query["cursor"],
                    status=query["status"],
                    workflow_id=query["workflow_id"],
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RUN_PAGE_RESPONSE_BYTES:
                    raise ValueError("run page exceeds response limit")
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "run page unavailable"})
                return
            self._send_json(200, payload)

        def _handle_audit_event_page(self):
            """Serve a bounded, redacted, cursor-paged audit event projection."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "audit event page request must not include a body"},
                )
                return
            try:
                query = _audit_event_page_query(self.path)
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            try:
                payload = build_audit_event_page_from_control(
                    service.control_plane,
                    max_items=query["max_items"],
                    cursor=query["cursor"],
                    workflow_id=query["workflow_id"],
                    workflow_version=query["workflow_version"],
                    run_id=query["run_id"],
                    event_type=query["event_type"],
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_AUDIT_EVENT_LIST_RESPONSE_BYTES:
                    raise ValueError("audit event page exceeds response limit")
            except ValueError:
                self._send_json(503, {"error": "audit event page unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "audit event page unavailable"})
                return
            self._send_json(200, payload)

        def _recurring_operator_write_guard(self):
            # Capture before probing readiness; a recovery racing the probe
            # cannot silently re-admit this request under a new generation.
            guard = service.scheduler.capture_operator_write_guard()
            if service.readiness()[0] == 200:
                return guard
            self._send_json(503, {"error": "service is not ready"})
            return None

        def _handle_recurring_schedule_create(self):
            """Create or replay one authenticated recurring schedule."""

            lease_guard = self._recurring_operator_write_guard()
            if lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_create",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_create",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError("recurring schedule create body must contain schedule")
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"schedule"}
                    or not isinstance(payload.get("schedule"), dict)
                ):
                    raise ValueError("recurring schedule create body must contain schedule")
                definition, created = (
                    service.scheduler.dispatcher.store.add_with_result(
                        payload["schedule"], lease_guard=lease_guard,
                    )
                )
                service.control_plane.record_recurring_schedule_created(
                    str(definition["schedule"]["id"]),
                    created,
                )
                response = build_recurring_schedule_create_response(
                    definition,
                    created=created,
                )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_CREATE_RESPONSE_BYTES:
                    raise ValueError("recurring schedule create exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring schedule create body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except ScheduleTriggerKeyError as error:
                self._send_json(400, {"error": str(error)})
            except ValueError as error:
                message = str(error)
                if "already exists" in message:
                    self._send_json(
                        409,
                        {"error": "recurring schedule already exists"},
                    )
                elif "body must" in message:
                    self._send_json(400, {"error": message})
                else:
                    self._send_json(
                        400,
                        {"error": "recurring schedule definition rejected"},
                    )
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule create unavailable"})

        def _handle_recurring_schedule_list(self):
            """Serve a bounded, redacted recurring-schedule inventory."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "recurring schedule list request must not include a body"},
                )
                return
            try:
                payload = build_recurring_schedule_list_from_store(
                    service.scheduler.dispatcher.store,
                    max_items=MAX_RECURRING_SCHEDULE_LIST_ITEMS,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES:
                    raise ValueError("recurring schedule list exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule list unavailable"})
                return
            self._send_json(200, payload)

        def _handle_recurring_schedule_edit_state(self, schedule_id: str):
            """Serve the revision and cursor without reading trigger values."""
            authenticated, reason = service.authenticator.authenticate(self.headers.get("Authorization", ""))
            if not authenticated:
                if reason == "provider_unavailable":
                    self._send_json(503, {"error": "authentication unavailable"})
                else:
                    self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
                return
            try:
                target = urlsplit(self.path)
                if target.query or target.fragment or _content_length(self) != 0:
                    self._send_json(400, {"error": "recurring schedule edit-state lookup requires an empty request"})
                    return
                report = service.scheduler.dispatcher.store.get_edit_state(schedule_id)
                if report is None:
                    self._send_json(404, {"error": "recurring schedule edit state not found"})
                    return
                if not valid_recurring_schedule_edit_state(report, schedule_id):
                    raise ValueError("recurring schedule edit state is invalid")
                if len(json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES:
                    raise ValueError("recurring schedule edit state exceeds response limit")
                self._send_json(200, report, compact=True)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule edit state unavailable"})

        def _handle_recurring_schedule_update_receipt(self, operation_id: str):
            """Read a recent committed outcome without touching the scheduler lease."""
            authenticated, reason = service.authenticator.authenticate(self.headers.get("Authorization", ""))
            if not authenticated:
                if reason == "provider_unavailable":
                    self._send_json(503, {"error": "authentication unavailable"})
                else:
                    self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
                return
            try:
                target = urlsplit(self.path)
                if target.query or target.fragment or _content_length(self) != 0:
                    self._send_json(400, {"error": "recurring schedule update receipt lookup requires an empty request"})
                    return
                report = service.scheduler.dispatcher.store.get_update_receipt(operation_id)
                if report is None:
                    self._send_json(404, {"error": "recurring schedule update receipt not found"})
                    return
                if len(json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES:
                    raise ValueError("recurring schedule update receipt exceeds response limit")
                self._send_json(200, report, compact=True)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule update receipt unavailable"})

        def _handle_recurring_schedule_update(self, schedule_id: str):
            """Update one recurring definition with a progress CAS guard."""

            lease_guard = self._recurring_operator_write_guard()
            if lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_update",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_update",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError(
                        "recurring schedule update body must contain schedule and expected_next_run_at"
                    )
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) - {"expected_revision", "operation_id"} != {"schedule", "expected_next_run_at"}
                    or not isinstance(payload.get("schedule"), dict)
                    or not isinstance(payload.get("expected_next_run_at"), str)
                    or not payload.get("expected_next_run_at")
                ):
                    raise ValueError(
                        "recurring schedule update body must contain schedule and expected_next_run_at"
                    )
                definition, changed = service.scheduler.dispatcher.store.update_with_result(
                    schedule_id,
                    payload["schedule"],
                    expected_next_run_at=payload["expected_next_run_at"],
                    lease_guard=lease_guard,
                    **_schedule_edit_options(payload),
                )
                service.control_plane.record_recurring_schedule_definition_updated(
                    schedule_id,
                    changed,
                )
                response = build_recurring_schedule_update_response(
                    definition,
                    changed=changed,
                )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_UPDATE_RESPONSE_BYTES:
                    raise ValueError("recurring schedule update exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring schedule update body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except (ScheduleRevisionConflict, ScheduleUpdateOperationConflict) as error:
                self._send_json(409, {"error": str(error)})
            except ScheduleTriggerKeyError as error:
                self._send_json(400, {"error": str(error)})
            except ValueError as error:
                message = str(error)
                if "not found" in message:
                    self._send_json(404, {"error": "recurring schedule not found"})
                elif "precondition failed" in message:
                    self._send_json(
                        409,
                        {"error": "recurring schedule update precondition failed"},
                    )
                elif "body must" in message:
                    self._send_json(400, {"error": message})
                else:
                    self._send_json(
                        400,
                        {"error": "recurring schedule definition rejected"},
                    )
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule update unavailable"})

        def _handle_recurring_schedule_patch(self, schedule_id: str):
            """Patch schedule fields or repair only an unusable trigger key prefix."""

            lease_guard = self._recurring_operator_write_guard()
            if lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_patch",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_patch",
            )
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object) if body else None
                shape_error = {"error": "recurring schedule patch body must contain schedule or "
                                        "repair_key_prefix and expected_next_run_at"}
                if (
                    not isinstance(payload, dict)
                    or not isinstance(payload.get("expected_next_run_at"), str)
                    or not payload.get("expected_next_run_at")
                ):
                    self._send_json(400, shape_error)
                    return
                store = service.scheduler.dispatcher.store
                expected = payload["expected_next_run_at"]
                fields = set(payload) - {"expected_revision", "operation_id"}
                options = _schedule_edit_options(payload)
                if fields == {"repair_key_prefix", "expected_next_run_at"}:
                    definition, changed = store.repair_key_prefix_with_result(
                        schedule_id, payload["repair_key_prefix"], expected_next_run_at=expected,
                        lease_guard=lease_guard, **options,
                    )
                elif fields == {"schedule", "expected_next_run_at"} and isinstance(payload["schedule"], dict):
                    definition, changed = store.patch_with_result(
                        schedule_id, payload["schedule"], expected_next_run_at=expected,
                        lease_guard=lease_guard, **options,
                    )
                else:
                    self._send_json(400, shape_error)
                    return
                service.control_plane.record_recurring_schedule_patched(
                    schedule_id,
                    changed,
                )
                response = build_recurring_schedule_patch_response(
                    definition,
                    changed=changed,
                )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_PATCH_RESPONSE_BYTES:
                    raise ValueError("recurring schedule patch exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring schedule patch body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except (ScheduleKeyRepairConflict, ScheduleRevisionConflict, ScheduleUpdateOperationConflict) as error:
                self._send_json(409, {"error": str(error)})
            except ScheduleTriggerKeyError as error:
                self._send_json(400, {"error": str(error)})
            except ValueError as error:
                message = str(error)
                if message.startswith("recurring schedule not found: "):
                    self._send_json(404, {"error": "recurring schedule not found"})
                elif message == "recurring schedule patch precondition failed":
                    self._send_json(
                        409,
                        {"error": "recurring schedule patch precondition failed"},
                    )
                else:
                    self._send_json(
                        400,
                        {"error": "recurring schedule patch rejected"},
                    )
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule patch unavailable"})

        def _handle_recurring_schedule_delete(self, schedule_id: str):
            """Retire one authenticated recurring schedule safely."""

            lease_guard = self._recurring_operator_write_guard()
            if lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_delete",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_delete",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError(
                        "recurring schedule delete body must contain expected_next_run_at and confirm"
                    )
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) - {"expected_revision"} != {"expected_next_run_at", "confirm"}
                    or not isinstance(payload.get("expected_next_run_at"), str)
                    or not payload.get("expected_next_run_at")
                    or payload.get("confirm") is not True
                ):
                    raise ValueError(
                        "recurring schedule delete body must contain expected_next_run_at and confirm"
                    )
                deleted = service.scheduler.dispatcher.store.delete_with_result(
                    schedule_id,
                    expected_next_run_at=payload["expected_next_run_at"],
                    lease_guard=lease_guard,
                    **_schedule_revision_options(payload),
                )
                service.control_plane.record_recurring_schedule_deleted(
                    schedule_id,
                    deleted,
                )
                response = build_recurring_schedule_delete_response(
                    schedule_id,
                    deleted=deleted,
                )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_DELETE_RESPONSE_BYTES:
                    raise ValueError("recurring schedule delete exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring schedule delete body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except ScheduleRevisionConflict as error:
                self._send_json(409, {"error": str(error)})
            except ValueError as error:
                message = str(error)
                if "not found" in message:
                    self._send_json(404, {"error": "recurring schedule not found"})
                elif "precondition failed" in message:
                    self._send_json(
                        409,
                        {"error": "recurring schedule delete precondition failed"},
                    )
                elif "must be disabled" in message:
                    self._send_json(
                        409,
                        {"error": "recurring schedule must be disabled before deletion"},
                    )
                elif "active dispatch" in message:
                    self._send_json(
                        409,
                        {"error": "recurring schedule has active dispatch"},
                    )
                elif "body must" in message:
                    self._send_json(400, {"error": message})
                else:
                    self._send_json(
                        400,
                        {"error": "recurring schedule deletion rejected"},
                    )
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule delete unavailable"})

        def _handle_recurring_schedule_action(self, schedule_id: str, enabled: bool):
            """Apply one authenticated, idempotent recurring-schedule state change."""

            lease_guard = self._recurring_operator_write_guard()
            if lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_action",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_action",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError(
                        "recurring schedule action body must be an empty JSON object"
                    )
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if not isinstance(payload, dict) or set(payload) - {"expected_next_run_at", "expected_revision", "operation_id"}:
                    raise ValueError(
                        "recurring schedule action body must be an empty JSON object"
                    )
                has_expected_next_run_at = "expected_next_run_at" in payload
                expected_next_run_at = payload.get("expected_next_run_at")
                if has_expected_next_run_at and (
                    not isinstance(expected_next_run_at, str)
                    or not expected_next_run_at
                    or len(expected_next_run_at) > 64
                    or any(
                        ord(char) < 0x20 or ord(char) == 0x7F
                        for char in expected_next_run_at
                    )
                ):
                    raise ValueError(
                        "expected_next_run_at must be a non-empty timestamp"
                    )
                state_kwargs = _schedule_edit_options(payload)
                if has_expected_next_run_at:
                    state_kwargs["expected_next_run_at"] = expected_next_run_at
                definition, changed = service.scheduler.dispatcher.store.set_enabled_with_result(
                    schedule_id,
                    enabled,
                    lease_guard=lease_guard,
                    **state_kwargs,
                )
                service.control_plane.record_recurring_schedule_change(
                    schedule_id,
                    enabled,
                    changed,
                )
                response = {
                    "schema_version": "skill2workflow-recurring-schedule-action-0.1.0",
                    "schedule_id": schedule_id,
                    "enabled": bool(definition["schedule"]["enabled"]),
                    "status": str(definition["schedule"]["status"]),
                    "changed": changed,
                }
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_ACTION_RESPONSE_BYTES:
                    raise ValueError("recurring schedule action exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring schedule action body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except (ScheduleRevisionConflict, ScheduleUpdateOperationConflict) as error:
                self._send_json(409, {"error": str(error)})
            except ScheduleTriggerKeyError as error:
                self._send_json(400, {"error": str(error)})
            except ValueError as error:
                if "recurring schedule not found" in str(error):
                    self._send_json(404, {"error": "recurring schedule not found"})
                elif "precondition failed" in str(error):
                    self._send_json(
                        409,
                        {"error": "recurring schedule action precondition failed"},
                    )
                elif "expected_next_run_at" in str(error):
                    self._send_json(400, {"error": str(error)})
                elif str(error).startswith(("expected_revision must be", "operation_id ")):
                    self._send_json(400, {"error": str(error)})
                elif "body must" in str(error):
                    self._send_json(400, {"error": str(error)})
                else:
                    self._send_json(503, {"error": "recurring schedule action unavailable"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule action unavailable"})

        def _handle_recurring_dispatch_run_review(self, dispatch_id: str):
            """Read claim-time run evidence without changing dispatch state."""
            authenticated, reason = service.authenticator.authenticate(self.headers.get("Authorization", ""))
            if not authenticated:
                if reason == "provider_unavailable":
                    self._send_json(503, {"error": "authentication unavailable"})
                else:
                    self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
                return
            target = urlsplit(self.path)
            if target.query or target.fragment:
                self._send_json(404, {"error": "recurring dispatch run evidence not found"})
                return
            if self.command != "GET":
                self._send_json(405, {"error": "recurring dispatch run lookup requires GET"}, headers={"Allow": "GET"})
                return
            try:
                if _content_length(self) != 0:
                    self._send_json(400, {"error": "recurring dispatch run lookup must not include a body"})
                    return
                binding = service.scheduler.dispatcher.store.lookup_dispatch_trigger_binding(dispatch_id)
                run = service.control_plane.lookup_bound_trigger_run(*binding) if binding is not None else None
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring dispatch run evidence unavailable"})
                return
            if run is None:
                self._send_json(404, {"error": "recurring dispatch run evidence not found"})
                return
            self._send_json(200, {"schema_version": RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION,
                                  "dispatch_id": dispatch_id, "run": run}, compact=True)

        def _handle_recurring_schedule_dispatch_review(
            self,
            dispatch_id: str,
            *,
            write: bool,
        ):
            """Read or persist one explicit review of an uncertain dispatch."""

            lease_guard = self._recurring_operator_write_guard() if write else None
            if write and lease_guard is None:
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "recurring_schedule_dispatch_review",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "recurring_schedule_dispatch_review",
            )
            try:
                if write:
                    body = read_request_body(self)
                    if not body:
                        raise ValueError(
                            "recurring dispatch review body must contain expected_completed_at and outcome"
                        )
                    payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                    if (
                        not isinstance(payload, dict)
                        or set(payload) != {"expected_completed_at", "outcome"}
                        or not isinstance(payload.get("expected_completed_at"), str)
                        or not isinstance(payload.get("outcome"), str)
                    ):
                        raise ValueError(
                            "recurring dispatch review body must contain expected_completed_at and outcome"
                        )
                    review, changed = (
                        service.scheduler.dispatcher.store.review_uncertain_dispatch_with_result(
                            dispatch_id,
                            expected_completed_at=payload["expected_completed_at"],
                            outcome=payload["outcome"],
                            lease_guard=lease_guard,
                        )
                    )
                    service.control_plane.record_recurring_schedule_dispatch_review(
                        dispatch_id,
                        str(review["schedule_id"]),
                        str(review["outcome"]),
                        changed,
                    )
                else:
                    content_length = _content_length(self)
                    if content_length != 0:
                        self._send_json(
                            400,
                            {
                                "error": "recurring dispatch review request must not include a body"
                            },
                        )
                        return
                    review = service.scheduler.dispatcher.store.get_dispatch_review(
                        dispatch_id
                    )
                    changed = False
                response = build_recurring_schedule_dispatch_review_response(
                    review,
                    changed=changed,
                )
                encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES:
                    raise ValueError("recurring dispatch review exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "recurring dispatch review body must be valid JSON"},
                )
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except ValueError as error:
                message = str(error)
                if "not found" in message:
                    self._send_json(404, {"error": "recurring dispatch review not found"})
                elif (
                    "precondition failed" in message
                    or "not uncertain" in message
                    or "already exists" in message
                ):
                    self._send_json(409, {"error": "recurring dispatch review conflict"})
                elif "body must" in message or "outcome must" in message or "timestamp" in message:
                    self._send_json(400, {"error": message})
                else:
                    self._send_json(503, {"error": "recurring dispatch review unavailable"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring dispatch review unavailable"})

        def _handle_recurring_schedule_dispatch_list(self, schedule_id: str):
            """Serve bounded, redacted recurring dispatch evidence."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "recurring schedule dispatch list request must not include a body"},
                )
                return
            try:
                payload = build_recurring_schedule_dispatch_list_from_store(
                    service.scheduler.dispatcher.store,
                    schedule_id=schedule_id,
                    max_items=MAX_RECURRING_SCHEDULE_DISPATCH_LIST_ITEMS,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES:
                    raise ValueError("recurring schedule dispatch list exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule dispatch list unavailable"})
                return
            self._send_json(200, payload)

        def _handle_recurring_schedule_dispatch_page(self, schedule_id: str):
            """Serve a cursor-paged, redacted recurring dispatch projection."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "recurring schedule dispatch page request must not include a body"},
                )
                return
            try:
                query = _recurring_schedule_dispatch_page_query(self.path)
                payload = build_recurring_schedule_dispatch_page_from_store(
                    service.scheduler.dispatcher.store,
                    schedule_id=schedule_id,
                    max_items=query["max_items"],
                    cursor=query["cursor"],
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES:
                    raise ValueError("recurring schedule dispatch page exceeds response limit")
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "recurring schedule dispatch page unavailable"})
                return
            self._send_json(200, payload)

        def _handle_workflow_artifact_report(self):
            """Serve a bounded, value-free workflow artifact report."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "workflow artifact report request must not include a body"},
                )
                return
            try:
                payload = build_workflow_artifact_report_from_control(
                    service.control_plane,
                    max_issues=MAX_REMOTE_WORKFLOW_ARTIFACT_REPORT_ISSUES,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES:
                    raise ValueError("workflow artifact report exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow artifact report unavailable"})
                return
            self._send_json(200, payload)

        def _handle_workflow_inventory(self):
            """Serve bounded published-version metadata without workflow content."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "workflow inventory request must not include a body"},
                )
                return
            try:
                payload = build_workflow_inventory_from_control(
                    service.control_plane,
                    max_items=MAX_WORKFLOW_INVENTORY_ITEMS,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_INVENTORY_RESPONSE_BYTES:
                    raise ValueError("workflow inventory exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow inventory unavailable"})
                return
            self._send_json(200, payload)

        def _handle_workflow_explanation(self, parts):
            """Serve a bounded, side-effect-free explanation of one version."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "workflow explanation request must not include a body"},
                )
                return
            workflow_id, version = parts
            try:
                payload = build_workflow_explanation(
                    service.control_plane.get_workflow(workflow_id, version)
                )
                encoded = json.dumps(
                    payload, ensure_ascii=False, indent=2
                ).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_EXPLANATION_RESPONSE_BYTES:
                    raise ValueError("workflow explanation exceeds response limit")
            except ValueError as error:
                message = str(error).lower()
                if "version not found" in message:
                    self._send_json(404, {"error": "workflow version not found"})
                else:
                    self._send_json(503, {"error": "workflow explanation unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow explanation unavailable"})
                return
            self._send_json(200, payload)

        def _handle_workflow_preflight(self, parts):
            """Serve a bounded trigger preflight without executing the workflow."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object) if body else {}
                if not isinstance(payload, dict) or not set(payload).issubset({"input", "report_version"}):
                    raise ValueError("workflow preflight request must contain an optional input object")
                if "report_version" in payload and payload["report_version"] not in ("0.2.0", "0.3.0"):
                    raise ValueError("unsupported workflow preflight report version")
                input_present = "input" in payload
                if input_present and not isinstance(payload.get("input"), dict):
                    raise ValueError("workflow preflight request input must be an object")
                if input_present and len(payload["input"]) > MAX_WORKFLOW_PREFLIGHT_INPUT_KEYS:
                    raise ValueError("workflow preflight request input has too many properties")
                if input_present:
                    payload["input"] = normalize_preflight_input(payload["input"])
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, OverflowError, RecursionError):
                self._send_json(400, {"error": "workflow preflight request rejected"})
                return
            workflow_id, version = parts
            try:
                workflow, publication_status = service.control_plane.get_workflow_with_publication_status(
                    workflow_id, version,
                )
                request_checks = payload.get("report_version") == "0.3.0"
                report = build_workflow_preflight(
                    workflow,
                    input_value=payload.get("input"),
                    input_present=input_present,
                    http_mapping_checks=payload.get("report_version") == "0.2.0",
                    http_request_checks=request_checks,
                    service_http_allowed_origins=service.connector_runtime.http_allowed_origins if request_checks else None,
                )
                report["workflow"]["status"] = publication_status
                encoded = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_PREFLIGHT_RESPONSE_BYTES:
                    raise ValueError("workflow preflight exceeds response limit")
            except HttpMappingPreflightBudgetError:
                self._send_json(400, {"error": "workflow preflight request rejected"})
                return
            except ValueError as error:
                message = str(error).lower()
                if "version not found" in message:
                    self._send_json(404, {"error": "workflow version not found"})
                else:
                    self._send_json(503, {"error": "workflow preflight unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow preflight unavailable"})
                return
            self._send_json(200, report)

        def _handle_backup_readiness(self):
            """Serve fixed read-only preflight data for an offline backup."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "backup readiness request must not include a body"},
                )
                return
            try:
                payload = build_state_backup_readiness_report(service.config.state_dir)
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_BACKUP_READINESS_RESPONSE_BYTES:
                    raise ValueError("backup readiness exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "backup readiness unavailable"})
                return
            self._send_json(200, payload)

        def _handle_backup_inventory(self):
            """Serve a bounded, redacted inventory of configured backups."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
                query = _backup_inventory_query(self.path)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "backup inventory request must not include a body"},
                )
                return
            parent_dir = service.config.backup_parent_dir
            if parent_dir is None:
                self._send_json(503, {"error": "backup inventory unavailable"})
                return
            try:
                payload = build_remote_backup_inventory(
                    parent_dir,
                    max_items=query["max_items"],
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES:
                    raise ValueError("backup inventory exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "backup inventory unavailable"})
                return
            self._send_json(200, payload)

        def _handle_backup_inventory_page(self):
            """Serve one cursor-paged, redacted inventory of configured backups."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
                query = _backup_inventory_page_query(self.path)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "backup inventory page request must not include a body"},
                )
                return
            parent_dir = service.config.backup_parent_dir
            if parent_dir is None:
                self._send_json(503, {"error": "backup inventory page unavailable"})
                return
            try:
                payload = build_remote_backup_inventory_page(
                    parent_dir,
                    max_items=query["max_items"],
                    cursor=query["cursor"],
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES:
                    raise ValueError("backup inventory page exceeds response limit")
            except ValueError as error:
                if "cursor is invalid" in str(error):
                    self._send_json(400, {"error": "backup inventory page cursor is invalid"})
                else:
                    self._send_json(503, {"error": "backup inventory page unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "backup inventory page unavailable"})
                return
            self._send_json(200, payload)

        def _handle_retention_readiness(self):
            """Serve a policy-bound, read-only retention preflight."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"policy"}
                    or not isinstance(payload.get("policy"), dict)
                ):
                    raise ValueError(
                        "retention readiness request must contain one policy object"
                    )
                policy = normalize_retention_policy(payload["policy"])
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                self._send_json(400, {"error": "retention readiness rejected"})
                return
            try:
                report = build_state_retention_readiness_report(
                    service.config.state_dir,
                    policy,
                )
                encoded = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RETENTION_READINESS_RESPONSE_BYTES:
                    raise ValueError("retention readiness exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "retention readiness unavailable"})
                return
            self._send_json(200, report)

        def _handle_backup_retention_plan(self):
            """Serve a redacted, policy-bound backup expiration plan."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"policy"}
                    or not isinstance(payload.get("policy"), dict)
                ):
                    raise ValueError(
                        "backup retention plan request must contain one policy object"
                    )
                policy = normalize_backup_retention_policy(payload["policy"])
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                self._send_json(400, {"error": "backup retention plan rejected"})
                return
            parent_dir = service.config.backup_parent_dir
            if parent_dir is None:
                self._send_json(503, {"error": "backup retention plan unavailable"})
                return
            try:
                report = build_remote_backup_retention_plan(parent_dir, policy)
                encoded = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES:
                    raise ValueError("backup retention plan exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "backup retention plan unavailable"})
                return
            self._send_json(200, report)

        def _handle_operational_readiness(self, *, check_workspace=False):
            """Serve one aggregate, redacted operator readiness report."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
                if check_workspace:
                    if content_length > MAX_WORKSPACE_READINESS_REQUEST_BYTES:
                        raise WebhookError("operational readiness workspace check is too large", status_code=413)
                    request = json.loads(
                        read_request_body(self).decode("utf-8"), object_pairs_hook=request_json_object,
                    )
                    challenge, expected = validate_workspace_readiness_request(request)
                    include_dispatch = request.get("include_recurring_dispatch", False)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except (ValueError, RecursionError):
                self._send_json(400, {"error": "operational readiness workspace check rejected"})
                return
            if not check_workspace and content_length != 0:
                self._send_json(
                    400,
                    {"error": "operational readiness request must not include a body"},
                )
                return
            try:
                if check_workspace and not service._matches_workspace_readiness(challenge, expected):
                    self._send_json(412, {"error": WORKSPACE_READINESS_MISMATCH})
                    return
                report = build_operational_readiness_report(service)
                if report.get("schema_version") != OPERATIONAL_READINESS_SCHEMA_VERSION:
                    raise ValueError("operational readiness schema is invalid")
                if check_workspace:
                    if not service._matches_workspace_readiness(challenge, expected):
                        self._send_json(412, {"error": WORKSPACE_READINESS_MISMATCH})
                        return
                    report = {
                        "schema_version": WORKSPACE_READINESS_SCHEMA_VERSION,
                        "workspace": "matched",
                        "challenge": challenge,
                        "operational_readiness": report,
                    }
                    if include_dispatch:
                        report["schema_version"] = WORKSPACE_DISPATCH_READINESS_SCHEMA_VERSION
                        report["recurring_dispatch"] = "enabled" if service.config.recurring_dispatch_enabled else "held"
                encoded = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_OPERATIONAL_READINESS_RESPONSE_BYTES:
                    raise ValueError("operational readiness exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "operational readiness unavailable"})
                return
            self._send_json(200, report)

        def _handle_audit_integrity(self):
            """Serve the fixed, payload-free SQLite audit-chain result."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "audit integrity request must not include a body"},
                )
                return
            try:
                payload = service.control_plane.verify_audit_integrity()
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_AUDIT_INTEGRITY_RESPONSE_BYTES:
                    raise ValueError("audit integrity exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "audit integrity unavailable"})
                return
            self._send_json(200, payload)

        def _handle_runtime_info(self):
            """Serve fixed runtime identity and compatibility metadata."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "runtime info request must not include a body"},
                )
                return
            try:
                readiness_status, _ = service.readiness()
                payload = {
                    "schema_version": RUNTIME_INFO_SCHEMA_VERSION,
                    "package_version": __version__,
                    "compatibility_line": "0.1.x",
                    "service_schema_version": SERVICE_SCHEMA_VERSION,
                    "workflow_dsl_schema_version": WORKFLOW_DSL_SCHEMA_VERSION,
                    "storage": service.config.storage,
                    "state_layout_version": inspect_state_layout(
                        service.config.state_dir
                    ),
                    "service_status": service.status,
                    "service_ready": readiness_status == 200,
                    "scheduler_lease_owned": bool(
                        service.scheduler.dispatcher.has_current_lease()
                    ),
                }
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_RUNTIME_INFO_RESPONSE_BYTES:
                    raise ValueError("runtime info exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "runtime info unavailable"})
                return
            self._send_json(200, payload)

        def _handle_workflow_release_preflight(self):
            """Validate one candidate Workflow DSL document without storing it."""

            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or not isinstance(payload.get("workflow"), dict)
                ):
                    raise ValueError(
                        "workflow release preflight request must contain one workflow object"
                    )
                if payload.get("report_version") == "0.2.0":
                    if not set(payload).issubset({"workflow", "input", "report_version"}):
                        raise ValueError("unsupported workflow release preflight field")
                    response = build_workflow_release_request_preflight(
                        payload["workflow"], input_value=payload.get("input"), input_present="input" in payload,
                        service_http_allowed_origins=service.connector_runtime.http_allowed_origins,
                    )
                else:
                    if set(payload) != {"workflow"}:
                        raise ValueError("unsupported workflow release preflight field")
                    response = build_workflow_release_preflight(payload["workflow"])
                    if response.get("schema_version") != WORKFLOW_RELEASE_PREFLIGHT_SCHEMA_VERSION:
                        raise ValueError("workflow release preflight schema is invalid")
                encoded = json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_PREFLIGHT_BYTES:
                    raise ValueError("workflow release preflight exceeds response limit")
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                self._send_json(400, {"error": "workflow release preflight rejected"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow release preflight unavailable"})
            else:
                self._send_json(200, response)

        def _handle_workflow_release_target_review(self):
            """Review one release candidate against the current immutable target."""

            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"workflow"}
                    or not isinstance(payload.get("workflow"), dict)
                ):
                    raise ValueError(
                        "workflow release target review request must contain one workflow object"
                    )
                workflow = payload["workflow"]
                release_preflight = build_workflow_release_preflight(workflow)
                identity = release_preflight["workflow"]
                existing = next(
                    (
                        record
                        for record in service.control_plane.list_workflows()
                        if record.get("workflow_id") == identity["id"]
                        and record.get("version") == identity["version"]
                    ),
                    None,
                )
                response = build_workflow_release_target_review(workflow, existing)
                if (
                    response.get("schema_version")
                    != WORKFLOW_RELEASE_TARGET_REVIEW_SCHEMA_VERSION
                ):
                    raise ValueError("workflow release target review schema is invalid")
                encoded = json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_PREFLIGHT_BYTES:
                    raise ValueError("workflow release target review exceeds response limit")
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                self._send_json(400, {"error": "workflow release target review rejected"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow release target review unavailable"})
            else:
                self._send_json(200, response)

        def _handle_workflow_release(self):
            """Publish one validated immutable workflow through the service."""

            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "workflow_release",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "workflow_release",
            )
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or not set(payload).issubset({"workflow", "expected_candidate_checksum"})
                    or not isinstance(payload.get("workflow"), dict)
                ):
                    raise ValueError("workflow release request must contain one workflow object")
                options = {}
                if "expected_candidate_checksum" in payload:
                    options["expected_candidate_checksum"] = validate_expected_candidate_checksum(
                        payload["expected_candidate_checksum"],
                    )
                record = service.control_plane.publish_workflow(payload["workflow"], **options)
                response = {
                    "schema_version": WORKFLOW_RELEASE_SCHEMA_VERSION,
                    "workflow_id": str(record.get("workflow_id", "")),
                    "version": str(record.get("version", "")),
                    "status": str(record.get("status", "")),
                    "checksum": str(record.get("checksum", "")),
                }
                encoded = json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_RELEASE_RESPONSE_BYTES:
                    raise ValueError("workflow release response exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except WorkflowCandidateMismatch as error:
                self._send_json(412, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, OverflowError, RecursionError) as error:
                if "immutable" in str(error).lower():
                    self._send_json(409, {"error": "workflow version is immutable"})
                else:
                    self._send_json(400, {"error": "workflow publication rejected"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow publication unavailable"})

        def _handle_workflow_promotion(self):
            """Move one stable alias through the authenticated service boundary."""

            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "workflow_promotion",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "workflow_promotion",
            )
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                fields = {
                    "workflow_id",
                    "version",
                    "alias",
                    "expected_current_version",
                }
                if (
                    not isinstance(payload, dict)
                    or set(payload) != fields
                    or any(not isinstance(payload.get(field), str) for field in fields)
                ):
                    raise ValueError("workflow promotion request is malformed")
                if not payload["expected_current_version"]:
                    expected_current_version = ""
                else:
                    expected_current_version = payload["expected_current_version"]
                record = service.control_plane.promote_workflow(
                    payload["workflow_id"],
                    payload["version"],
                    alias=payload["alias"],
                    expected_current_version=expected_current_version,
                )
                aliases = record.get("aliases", [])
                if not isinstance(aliases, list) or payload["alias"] not in aliases:
                    raise ValueError("workflow promotion did not retain alias")
                response = {
                    "schema_version": WORKFLOW_PROMOTION_SCHEMA_VERSION,
                    "workflow_id": str(record.get("workflow_id", "")),
                    "version": str(record.get("version", "")),
                    "alias": payload["alias"],
                    "status": "promoted",
                    "checksum": str(record.get("checksum", "")),
                }
                encoded = json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_PROMOTION_RESPONSE_BYTES:
                    raise ValueError("workflow promotion response exceeds response limit")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except ValueError as error:
                message = str(error).lower()
                if "precondition failed" in message:
                    self._send_json(409, {"error": "workflow alias precondition failed"})
                elif "version not found" in message:
                    self._send_json(404, {"error": "workflow version not found"})
                elif "not published" in message:
                    self._send_json(409, {"error": "workflow version is not published"})
                else:
                    self._send_json(400, {"error": "workflow promotion rejected"})
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, OverflowError, RecursionError):
                self._send_json(400, {"error": "workflow promotion rejected"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow promotion unavailable"})

        def _handle_workflow_deprecation(self):
            """Deprecate one published workflow version through the service."""

            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "workflow_deprecation",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "workflow_deprecation",
            )
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                base_fields = {"workflow_id", "version"}
                cas_fields = base_fields | {"expected_checksum", "expected_aliases"}
                if (
                    not isinstance(payload, dict)
                    or set(payload) not in (base_fields, cas_fields)
                    or any(
                        not isinstance(payload.get(field), str) or not payload.get(field)
                        for field in base_fields
                    )
                ):
                    raise ValueError("workflow deprecation request is malformed")
                expected_checksum = ""
                expected_aliases = None
                if set(payload) == cas_fields:
                    expected_checksum = payload.get("expected_checksum")
                    expected_aliases = payload.get("expected_aliases")
                    if (
                        not isinstance(expected_checksum, str)
                        or len(expected_checksum) != 64
                        or any(
                            char not in "0123456789abcdef"
                            for char in expected_checksum
                        )
                        or not isinstance(expected_aliases, list)
                        or len(expected_aliases) > MAX_WORKFLOW_DEPRECATION_ALIASES
                        or any(
                            not isinstance(alias, str)
                            or not _WORKFLOW_ALIAS_PATTERN.fullmatch(alias)
                            for alias in expected_aliases
                        )
                        or len(set(expected_aliases)) != len(expected_aliases)
                    ):
                        raise ValueError("workflow deprecation request is malformed")
                record = service.control_plane.deprecate_workflow(
                    payload["workflow_id"],
                    payload["version"],
                    expected_checksum=expected_checksum,
                    expected_aliases=expected_aliases,
                )
                response = {
                    "schema_version": WORKFLOW_DEPRECATION_SCHEMA_VERSION,
                    "workflow_id": str(record.get("workflow_id", "")),
                    "version": str(record.get("version", "")),
                    "status": str(record.get("status", "")),
                    "checksum": str(record.get("checksum", "")),
                }
                encoded = json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_DEPRECATION_RESPONSE_BYTES:
                    raise ValueError("workflow deprecation response exceeds response limit")
                if response["status"] != "deprecated":
                    raise ValueError("workflow deprecation did not persist status")
                self._send_json(200, response)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except ValueError as error:
                message = str(error).lower()
                if "precondition failed" in message:
                    self._send_json(409, {"error": "workflow deprecation conflict"})
                elif "version not found" in message:
                    self._send_json(404, {"error": "workflow version not found"})
                else:
                    self._send_json(400, {"error": "workflow deprecation rejected"})
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, OverflowError, RecursionError):
                self._send_json(400, {"error": "workflow deprecation rejected"})
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow deprecation unavailable"})

        def _handle_workflow_diff(self, parts):
            """Serve a bounded, value-free diff of two published versions."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                if _content_length(self) != 0:
                    self._send_json(
                        400,
                        {"error": "workflow diff request must not include a body"},
                    )
                    return
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            workflow_id, from_version, to_version = parts
            try:
                payload = service.control_plane.diff_workflow_versions(
                    workflow_id,
                    from_version,
                    to_version,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_WORKFLOW_DIFF_RESPONSE_BYTES:
                    raise ValueError("workflow diff exceeds response limit")
            except ValueError as error:
                message = str(error).lower()
                if "version not found" in message:
                    self._send_json(404, {"error": "workflow version not found"})
                elif "artifact unavailable" in message:
                    self._send_json(503, {"error": "workflow diff unavailable"})
                else:
                    self._send_json(503, {"error": "workflow diff unavailable"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": "workflow diff unavailable"})
                return
            self._send_json(200, payload)

        def _handle_audit_consistency(self, run_id: str = ""):
            """Serve the bounded, value-free run/audit consistency projection."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "audit consistency request must not include a body"},
                )
                return
            query = urlsplit(self.path).query
            summary_only = not run_id and query == "summary=1"
            page = None
            if query and not summary_only:
                try:
                    if run_id:
                        raise ValueError("audit consistency query is invalid")
                    page = _run_audit_page_query(query)
                except ValueError:
                    self._send_json(400, {"error": "audit consistency query is invalid"})
                    return
            try:
                if page is None:
                    options = {"summary_only": True} if summary_only else {}
                    payload = service.control_plane.inspect_run_audit(run_id=run_id, **options)
                else:
                    payload = service.control_plane.inspect_run_audit_page(**page)
                if summary_only and (not isinstance(payload, dict)
                                     or set(payload) != {"schema_version", "status", "summary"}
                                     or payload["schema_version"] != RUN_AUDIT_SUMMARY_SCHEMA_VERSION):
                    raise ValueError("audit consistency summary schema is invalid")
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                limit = MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES
                if page is not None:
                    limit = MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES
                elif summary_only:
                    limit = MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES
                if len(encoded) > limit:
                    raise ValueError("audit consistency exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "audit consistency unavailable"})
                return
            self._send_json(200, payload, compact=True)

        def _handle_support_bundle(self):
            """Serve one bounded, redacted diagnostic package."""

            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            try:
                content_length = _content_length(self)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            if content_length != 0:
                self._send_json(
                    400,
                    {"error": "support bundle request must not include a body"},
                )
                return
            try:
                readiness_status, _ = service.readiness()
                lease_owned = service.scheduler.dispatcher.has_current_lease()
                payload = build_support_bundle_from_control(
                    service.control_plane,
                    service.telemetry,
                    service_status=service.status,
                    ready=readiness_status == 200,
                    scheduler_lease_owned=lease_owned,
                    storage=service.config.storage,
                )
                encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                if len(encoded) > MAX_SUPPORT_BUNDLE_BYTES:
                    raise ValueError("support bundle exceeds response limit")
            except (ValueError, OSError, sqlite3.Error):
                self._send_json(503, {"error": "support bundle unavailable"})
                return
            self._send_json(200, payload)

        def _handle_trigger_lookup(self, parts, *, find_run=False):
            """Find saved trigger evidence without admitting or replaying execution."""
            label = "trigger run evidence" if find_run else "trigger receipt"
            authenticated, reason = service.authenticator.authenticate(self.headers.get("Authorization", ""))
            if not authenticated:
                if reason == "provider_unavailable":
                    self._send_json(503, {"error": "authentication unavailable"})
                else:
                    self._send_json(401, {"error": "authentication required"}, headers={"WWW-Authenticate": "Bearer"})
                return
            target = urlsplit(self.path)
            if parts is None or target.query or target.fragment:
                self._send_json(404, {"error": f"{label} not found"})
                return
            if self.command != "POST":
                self._send_json(405, {"error": f"{label} lookup requires POST"}, headers={"Allow": "POST"})
                return
            try:
                body = read_request_body(self)
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if not isinstance(payload, dict) or set(payload) != {"source", "idempotency_key", "input"}:
                    raise ValueError("invalid trigger lookup envelope")
                source, key = payload["source"], payload["idempotency_key"]
                if (not isinstance(source, str) or not 1 <= len(source) <= 128
                        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in source)
                        or not isinstance(key, str) or not key or not isinstance(payload["input"], dict)):
                    raise ValueError("invalid trigger lookup envelope")
                payload.update(workflow_id=parts[0], version=parts[1])
                lookup = (service.control_plane.lookup_trigger_run if find_run
                          else service.control_plane.lookup_trigger_receipt)
                evidence = lookup(payload)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
                return
            except TriggerIdempotencyError:
                self._send_json(409, {"error": f"{label} cannot be confirmed"})
                return
            except (ValueError, TypeError, RecursionError, OverflowError):
                self._send_json(400, {"error": f"{label} request rejected"})
                return
            except (OSError, sqlite3.Error):
                self._send_json(503, {"error": f"{label} unavailable"})
                return
            if evidence is None:
                self._send_json(404, {"error": f"{label} not found"})
                return
            # Use the same compact encoding as the bounded SQLite record so
            # a receipt at the byte limit still fits the service client limit.
            self._send_json(200, evidence, compact=True)

        def _handle_webhook(self):
            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            route = _request_route(self.command, urlsplit(self.path).path)
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    route,
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                error_message = (
                    "authentication unavailable"
                    if status_code == 503
                    else "authentication required"
                )
                self._send_json(
                    status_code,
                    {"error": error_message},
                    headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                route,
            )
            try:
                body = read_request_body(self)
                payload = handle_webhook_request(
                    service.control_plane,
                    self.command,
                    self.path,
                    body,
                )
                self._send_json(200, payload)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except TriggerIdempotencyError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except ValueError as error:
                self._send_json(400, {"error": str(error)})

        def _handle_cancel(self, run_id: str):
            execution_guard = service.scheduler.capture_execution_guard()
            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "run_cancel",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "run_cancel",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError("run cancellation body must be an empty JSON object")
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if payload != {}:
                    raise ValueError("run cancellation body must be an empty JSON object")
                with service.control_plane.executor.bind_execution_guard(execution_guard):
                    execution_guard()
                    state = service.control_plane.cancel_published_run(run_id)
                    execution_guard()
                self._send_json(
                    200,
                    {"run_id": run_id, "status": str(state["status"])},
                )
            except FileNotFoundError:
                self._send_json(404, {"error": "run not found"})
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "run cancellation body must be valid JSON"})
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except ValueError as error:
                status_code = (
                    409
                    if any(
                        phrase in str(error)
                        for phrase in (
                            "already completed",
                            "already failed",
                            "already interrupted",
                        )
                    )
                    else 400
                )
                self._send_json(status_code, {"error": str(error)})

        def _handle_resume(self, run_id: str):
            execution_guard = service.scheduler.capture_execution_guard()
            readiness_status, _ = service.readiness()
            if readiness_status != 200:
                self._send_json(503, {"error": "service is not ready"})
                return
            authenticated, reason = service.authenticator.authenticate(
                self.headers.get("Authorization", "")
            )
            if not authenticated:
                service.control_plane.record_ingress_authentication(
                    False,
                    self.command,
                    "run_resume",
                    reason=reason,
                )
                status_code = 503 if reason == "provider_unavailable" else 401
                self._send_json(
                    status_code,
                    {
                        "error": "authentication unavailable"
                        if status_code == 503
                        else "authentication required"
                    },
                    headers={"WWW-Authenticate": "Bearer"}
                    if status_code == 401
                    else None,
                )
                return
            service.control_plane.record_ingress_authentication(
                True,
                self.command,
                "run_resume",
            )
            try:
                body = read_request_body(self)
                if not body:
                    raise ValueError("run resume body must contain approved boolean")
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
                if (
                    not isinstance(payload, dict)
                    or set(payload) not in ({"approved"}, {"approved", "expected_waiting_sequence"})
                    or not isinstance(payload["approved"], bool)
                ):
                    raise ValueError("run resume body must contain approved boolean")
                resume_options = {}
                if 'expected_waiting_sequence' in payload:
                    try:
                        resume_options['expected_waiting_sequence'] = normalize_expected_waiting_sequence(
                            payload['expected_waiting_sequence'])
                    except ValueError:
                        raise ValueError('run resume body must contain approved boolean') from None
                with service.control_plane.executor.bind_execution_guard(execution_guard):
                    execution_guard()
                    state = service.control_plane.resume_published_run(
                        run_id,
                        approved=payload["approved"],
                        **resume_options,
                    )
                    execution_guard()
                # A legacy unbound call can return after repairing the previous
                # gate's audit, without consuming the current gate. Never echo
                # its requested choice as though that choice was recorded.
                if last_recorded_approval(state) is not payload["approved"]:
                    self._send_json(409, {"error": "requested decision not recorded; review the current gate"})
                    return
                self._send_json(
                    200,
                    {
                        "run_id": run_id,
                        "status": str(state["status"]),
                        "approved": payload["approved"],
                    },
                )
            except FileNotFoundError:
                self._send_json(404, {"error": "run not found"})
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    400,
                    {"error": "run resume body must contain approved boolean"},
                )
            except WaitingAuditConflict:
                self._send_json(409, {"error": "waiting run audit requires review"})
            except ExecutionFencedError:
                # A replacement can fence a ticket after an admitted effect.
                # Do not present that as only a stale waiting-gate conflict.
                try:
                    execution_guard()
                except SchedulerLeaseError:
                    self._send_json(503, {"error": "service is not ready"})
                else:
                    self._send_json(409, {"error": "run is not waiting"})
            except SchedulerLeaseError:
                self._send_json(503, {"error": "service is not ready"})
            except ValueError as error:
                if str(error).startswith(f"run {run_id} "):
                    self._send_json(409, {"error": "run is not waiting"})
                else:
                    self._send_json(400, {"error": str(error)})

        def _send_json(self, status_code: int, payload: Dict[str, object], headers=None, *, compact=False) -> None:
            options = {"separators": (",", ":")} if compact else {"indent": 2}
            data = json.dumps(payload, ensure_ascii=False, **options).encode("utf-8")
            self._response_status = status_code
            self._response_started = True
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(str(name), str(value))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

        def _send_text(self, status_code: int, payload: str) -> None:
            data = payload.encode("utf-8")
            self._response_status = status_code
            self._response_started = True
            self.send_response(status_code)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

        def log_message(self, format, *args):
            return

    return RuntimeRequestHandler


def _request_route(method: str, path: str) -> str:
    if method == "GET" and path == "/healthz":
        return "health"
    if method == "GET" and path == "/readyz":
        return "readiness"
    if method == "GET" and path == "/metrics":
        return "metrics"
    if method == "GET" and path == "/api/v1/control-snapshot":
        return "control_snapshot"
    if method == "GET" and path == "/api/v1/workflow-artifacts":
        return "workflow_artifact_report"
    if method == "GET" and path == "/api/v1/backup-readiness":
        return "backup_readiness"
    if method == "GET" and path == "/api/v1/backup-inventory":
        return "backup_inventory"
    if method == "GET" and path == "/api/v1/backup-inventory-pages":
        return "backup_inventory_page"
    if method == "POST" and path == "/api/v1/backup-retention-plan":
        return "backup_retention_plan"
    if method == "POST" and path == "/api/v1/retention-readiness":
        return "retention_readiness"
    if method in {"GET", "POST"} and path == "/api/v1/operational-readiness":
        return "operational_readiness"
    if method == "GET" and path == "/api/v1/audit-integrity":
        return "audit_integrity"
    if method == "GET" and path == "/api/v1/runtime-info":
        return "runtime_info"
    if method == "GET" and path == "/api/v1/workflows":
        return "workflow_inventory"
    if method == "GET" and _workflow_explanation_parts(path) is not None:
        return "workflow_explanation"
    if method == "POST" and _workflow_preflight_parts(path) is not None:
        return "workflow_preflight"
    if method == "POST" and _trigger_lookup_parts(path, _TRIGGER_RECEIPT_PATH) is not None:
        return "trigger_receipt"
    if method == "POST" and _trigger_lookup_parts(path, _TRIGGER_RUN_REVIEW_PATH) is not None:
        return "trigger_run_review"
    if method == "POST" and path == "/api/v1/workflow-release-preflights":
        return "workflow_release_preflight"
    if method == "POST" and path == "/api/v1/workflow-release-target-reviews":
        return "workflow_release_target_review"
    if method == "POST" and path == "/api/v1/workflow-releases":
        return "workflow_release"
    if method == "POST" and path == "/api/v1/workflow-promotions":
        return "workflow_promotion"
    if method == "POST" and path == "/api/v1/workflow-deprecations":
        return "workflow_deprecation"
    if method == "GET" and _workflow_diff_parts(path) is not None:
        return "workflow_diff"
    if method == "GET" and path == "/api/v1/recurring-schedules":
        return "recurring_schedule_list"
    if method == "GET" and _recurring_schedule_update_receipt_id(path):
        return "recurring_schedule_update_receipt"
    if method == "GET" and _recurring_schedule_update(path):
        return "recurring_schedule_edit_state"
    if method == "POST" and path == "/api/v1/recurring-schedules":
        return "recurring_schedule_create"
    if method == "PATCH" and _recurring_schedule_patch(path):
        return "recurring_schedule_patch"
    if method == "PUT" and _recurring_schedule_update(path):
        return "recurring_schedule_update"
    if method == "DELETE" and _recurring_schedule_delete(path):
        return "recurring_schedule_delete"
    if method == "GET" and _recurring_schedule_dispatch_list(path) is not None:
        return "recurring_schedule_dispatch_list"
    if method == "GET" and _recurring_schedule_dispatch_page(path) is not None:
        return "recurring_schedule_dispatch_page"
    if method in {"GET", "POST"} and _recurring_schedule_dispatch_review(path):
        return "recurring_schedule_dispatch_review"
    if method == "GET" and _recurring_schedule_dispatch_id(path, "run"):
        return "recurring_schedule_dispatch_run_review"
    if method == "POST" and _recurring_schedule_action(path):
        return "recurring_schedule_action"
    if method == "GET" and path == "/api/v1/audit-consistency":
        return "audit_consistency"
    if method == "GET" and _audit_consistency_run_id(path):
        return "audit_consistency"
    if method == "GET" and path == "/api/v1/support-bundle":
        return "support_bundle"
    if method == "GET" and path == "/runs":
        return "run_list"
    if method == "GET" and path == "/api/v1/runs":
        return "run_page"
    if method == "GET" and path == "/api/v1/audit-events":
        return "audit_event_list"
    if method == "GET" and _run_detail_id(path):
        return "run_detail"
    if path.startswith("/webhooks/"):
        return "workflow_trigger"
    if method == "POST" and _resume_run_id(path):
        return "run_resume"
    if method == "POST" and _cancel_run_id(path):
        return "run_cancel"
    return "unknown"


def _http_server(host: str, port: int, handler):
    if host == "localhost":
        host = "127.0.0.1"

    class RuntimeHTTPServer(ThreadingHTTPServer):
        daemon_threads = False
        block_on_close = True

        def server_bind(self):
            # Only the bound address is used; reverse DNS must not gate startup.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    if host == "::1":
        class IPv6HTTPServer(RuntimeHTTPServer):
            address_family = socket.AF_INET6

        return IPv6HTTPServer((host, port), handler)
    return RuntimeHTTPServer((host, port), handler)


def _schedule_revision_options(payload: Dict[str, object]) -> Dict[str, object]:
    if "expected_revision" not in payload:
        return {}
    revision = payload["expected_revision"]
    validate_recurring_schedule_revision(revision)
    return {"expected_revision": revision}


def _schedule_edit_options(payload: Dict[str, object]) -> Dict[str, object]:
    options = _schedule_revision_options(payload)
    if "operation_id" in payload:
        operation_id = payload["operation_id"]
        validate_recurring_schedule_update_operation(
            operation_id, options.get("expected_revision"), payload.get("expected_next_run_at"),
        )
        options["operation_id"] = operation_id
    return options


def _recurring_schedule_action(path: str):
    parts = path.split("/")
    if (
        len(parts) != 6
        or parts[:4] != ["", "api", "v1", "recurring-schedules"]
        or parts[5] not in {"enable", "disable"}
    ):
        return None
    schedule_id = _decode_schedule_path_id(parts[4])
    if schedule_id is None:
        return None
    return schedule_id, parts[5]


def _recurring_schedule_update_receipt_id(path: str) -> str:
    prefix = "/api/v1/recurring-schedule-update-receipts/"
    if not path.startswith(prefix):
        return ""
    operation_id = path[len(prefix):]
    try:
        validate_recurring_schedule_update_operation_id(operation_id)
    except ValueError:
        return ""
    return operation_id


def _recurring_schedule_update(path: str):
    parts = path.split("/")
    if (
        len(parts) != 5
        or parts[:4] != ["", "api", "v1", "recurring-schedules"]
    ):
        return ""
    return _decode_schedule_path_id(parts[4]) or ""


def _recurring_schedule_patch(path: str):
    """Return a safe schedule id for the PATCH mutation route."""
    return _recurring_schedule_update(path)


def _recurring_schedule_delete(path: str):
    return _recurring_schedule_update(path)


def _decode_schedule_path_id(segment: str):
    try:
        schedule_id = unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None
    if (
        not schedule_id
        or len(schedule_id) > 128
        or any(not (char.isalnum() or char in {"-", "_", "."}) for char in schedule_id)
    ):
        return None
    return schedule_id


def _recurring_schedule_dispatch_list(path: str):
    if path == "/api/v1/recurring-schedule-dispatches":
        return ""
    parts = path.split("/")
    if (
        len(parts) != 6
        or parts[:4] != ["", "api", "v1", "recurring-schedules"]
        or parts[5] != "dispatches"
    ):
        return None
    return _decode_schedule_path_id(parts[4])


def _recurring_schedule_dispatch_page(path: str):
    if path == "/api/v1/recurring-schedule-dispatch-pages":
        return ""
    parts = path.split("/")
    if (
        len(parts) != 6
        or parts[:4] != ["", "api", "v1", "recurring-schedules"]
        or parts[5] != "dispatch-pages"
    ):
        return None
    return _decode_schedule_path_id(parts[4])


def _recurring_schedule_dispatch_review(path: str):
    """Return a safe dispatch id for the explicit uncertain-review route."""
    return _recurring_schedule_dispatch_id(path, "review")


def _recurring_schedule_dispatch_id(path: str, action: str):
    parts = path.split("/")
    if (
        len(parts) != 6
        or parts[:4] != ["", "api", "v1", "recurring-schedule-dispatches"]
        or parts[5] != action
    ):
        return None
    try:
        dispatch_id = unquote(parts[4], errors="strict")
    except UnicodeDecodeError:
        return None
    if (
        not dispatch_id
        or len(dispatch_id) > 128
        or any(not (char.isalnum() or char in {"-", "_", "."}) for char in dispatch_id)
    ):
        return None
    return dispatch_id


def _cancel_run_id(path: str) -> str:
    return _run_action_id(path, "cancel")


def _resume_run_id(path: str) -> str:
    return _run_action_id(path, "resume")


def _run_detail_id(path: str) -> str:
    parts = path.split("/")
    if len(parts) != 3 or parts[0] or parts[1] != "runs":
        return ""
    run_id = parts[2]
    if (
        not run_id.startswith("run_")
        or len(run_id) > 128
        or any(not (char.isalnum() or char in {"_", "-"}) for char in run_id)
    ):
        return ""
    return run_id


def _approval_outcome_query(request_path: str) -> Optional[int]:
    target = urlsplit(request_path)
    if not re.search(r"(?:^|&)approval_outcome(?:=|&|$)", target.query):
        return None  # Preserve ordinary run-detail queries and responses.
    match = re.fullmatch(r"approval_outcome=([1-9][0-9]{0,9})", target.query)
    if match is None or target.fragment:
        raise ValueError("approval outcome query is invalid")
    return normalize_expected_waiting_sequence(int(match.group(1)))


def _run_page_query(request_path: str) -> Dict[str, object]:
    """Parse the bounded query contract for filtered run discovery."""

    try:
        query = parse_qs(
            urlsplit(str(request_path)).query,
            keep_blank_values=True,
            max_num_fields=8,
        )
    except ValueError as error:
        raise ValueError("run page query is invalid") from error
    allowed = {"cursor", "max_items", "status", "workflow_id"}
    if any(key not in allowed for key in query):
        raise ValueError("run page query contains an unsupported field")

    def one(key: str) -> str:
        values = query.get(key, [""])
        if len(values) != 1:
            raise ValueError(f"run page query field {key} must appear once")
        return str(values[0])

    raw_limit = one("max_items") or "100"
    try:
        max_items = int(raw_limit)
    except (TypeError, ValueError) as error:
        raise ValueError("run page max_items must be an integer") from error
    return {
        "cursor": one("cursor"),
        "max_items": max_items,
        "status": one("status"),
        "workflow_id": one("workflow_id"),
    }


def _audit_event_page_query(request_path: str) -> Dict[str, object]:
    """Parse the bounded query contract for remote audit event pages."""

    try:
        query = parse_qs(
            urlsplit(str(request_path)).query,
            keep_blank_values=True,
            max_num_fields=12,
        )
    except ValueError as error:
        raise ValueError("audit event query is invalid") from error
    allowed = {
        "cursor", "max_items", "workflow_id", "workflow_version", "run_id", "event_type"
    }
    if any(key not in allowed for key in query):
        raise ValueError("audit event query contains an unsupported field")

    def one(key: str) -> str:
        values = query.get(key, [""])
        if len(values) != 1:
            raise ValueError(f"audit event query field {key} must appear once")
        return str(values[0])

    raw_limit = one("max_items") or str(MAX_AUDIT_EVENT_LIST_ITEMS)
    try:
        max_items = int(raw_limit)
    except (TypeError, ValueError) as error:
        raise ValueError("audit event max_items must be an integer") from error
    return {
        "cursor": one("cursor"),
        "max_items": max_items,
        "workflow_id": one("workflow_id"),
        "workflow_version": one("workflow_version"),
        "run_id": one("run_id"),
        "event_type": one("event_type"),
    }


def _recurring_schedule_dispatch_page_query(request_path: str) -> Dict[str, object]:
    """Parse the bounded query contract for cursor-paged dispatch evidence."""

    try:
        query = parse_qs(
            urlsplit(str(request_path)).query,
            keep_blank_values=True,
            max_num_fields=4,
        )
    except ValueError as error:
        raise ValueError("recurring schedule dispatch page query is invalid") from error
    allowed = {"cursor", "max_items"}
    if any(key not in allowed for key in query):
        raise ValueError("recurring schedule dispatch page query contains an unsupported field")

    def one(key: str) -> str:
        values = query.get(key, [""])
        if len(values) != 1:
            raise ValueError(f"recurring schedule dispatch page query field {key} must appear once")
        return str(values[0])

    raw_limit = one("max_items") or str(MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS)
    try:
        max_items = int(raw_limit)
    except (TypeError, ValueError) as error:
        raise ValueError("recurring schedule dispatch page max_items must be an integer") from error
    return {"cursor": one("cursor"), "max_items": max_items}


def _backup_inventory_query(request_path: str) -> Dict[str, object]:
    """Parse the bounded query contract for remote backup inventory."""

    try:
        query = parse_qs(
            urlsplit(str(request_path)).query,
            keep_blank_values=True,
            max_num_fields=2,
        )
    except ValueError as error:
        raise ValueError("backup inventory query is invalid") from error
    if any(key not in {"max_items"} for key in query):
        raise ValueError("backup inventory query contains an unsupported field")
    values = query.get("max_items", [""])
    if len(values) != 1:
        raise ValueError("backup inventory query field max_items must appear once")
    raw_limit = str(values[0]) or str(MAX_REMOTE_BACKUP_INVENTORY_ITEMS)
    try:
        max_items = int(raw_limit)
    except (TypeError, ValueError) as error:
        raise ValueError("backup inventory max_items must be an integer") from error
    if not 1 <= max_items <= MAX_REMOTE_BACKUP_INVENTORY_ITEMS:
        raise ValueError(
            "backup inventory max_items must be an integer from 1 through "
            f"{MAX_REMOTE_BACKUP_INVENTORY_ITEMS}"
        )
    return {"max_items": max_items}


def _backup_inventory_page_query(request_path: str) -> Dict[str, object]:
    """Parse the bounded query contract for cursor-paged backup inventory."""

    try:
        query = parse_qs(
            urlsplit(str(request_path)).query,
            keep_blank_values=True,
            max_num_fields=3,
        )
    except ValueError as error:
        raise ValueError("backup inventory page query is invalid") from error
    allowed = {"max_items", "cursor"}
    if any(key not in allowed for key in query):
        raise ValueError("backup inventory page query contains an unsupported field")

    def one(key: str) -> str:
        values = query.get(key, [""])
        if len(values) != 1:
            raise ValueError(f"backup inventory page query field {key} must appear once")
        return str(values[0])

    raw_limit = one("max_items") or str(MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS)
    try:
        max_items = int(raw_limit)
    except (TypeError, ValueError) as error:
        raise ValueError("backup inventory page max_items must be an integer") from error
    if not 1 <= max_items <= MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS:
        raise ValueError(
            "backup inventory page max_items must be an integer from 1 through "
            f"{MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS}"
        )
    cursor = one("cursor")
    if len(cursor) > 512 or any(
        character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for character in cursor
    ):
        raise ValueError("backup inventory page cursor is invalid")
    return {"max_items": max_items, "cursor": cursor}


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


def _audit_consistency_run_id(path: str) -> str:
    parts = path.split("/")
    if len(parts) != 5 or parts[:3] != ["", "api", "v1"] or parts[3] != "audit-consistency":
        return ""
    run_id = parts[4]
    if (
        not run_id.startswith("run_")
        or len(run_id) > 128
        or any(not (char.isalnum() or char in {"_", "-"}) for char in run_id)
    ):
        return ""
    return run_id


def _workflow_diff_parts(path: str):
    parts = path.split("/")
    if len(parts) != 7 or parts[:4] != ["", "api", "v1", "workflow-diffs"]:
        return None
    values = tuple(unquote(value) for value in parts[4:])
    if any(not value or len(value) > 128 for value in values):
        return None
    if any(
        any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
        for value in values
    ):
        return None
    return values


def _workflow_explanation_parts(path: str):
    parts = path.split("/")
    if len(parts) != 6 or parts[:4] != ["", "api", "v1", "workflow-explanations"]:
        return None
    values = tuple(unquote(value) for value in parts[4:])
    if any(not value or len(value) > 128 for value in values):
        return None
    if any(
        any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
        for value in values
    ):
        return None
    return values


def _workflow_preflight_parts(path: str):
    parts = path.split("/")
    if len(parts) != 6 or parts[:4] != ["", "api", "v1", "workflow-preflights"]:
        return None
    values = tuple(unquote(value) for value in parts[4:])
    if any(not value or len(value) > 128 for value in values):
        return None
    if any(
        any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
        for value in values
    ):
        return None
    return values


def _trigger_lookup_parts(path: str, route: str):
    prefix = route + "/"
    if not path.startswith(prefix):
        return None
    parts = path[len(prefix):].split("/")
    if len(parts) != 2:
        return None
    try:
        values = tuple(unquote(part, errors="strict") for part in parts)
    except UnicodeDecodeError:
        return None
    if any(not 1 <= len(value) <= 128 or any(
        ord(char) < 0x20 or ord(char) == 0x7F or char in "/?#" for char in value
    ) for value in values):
        return None
    return values


def _run_action_id(path: str, action: str) -> str:
    parts = path.split("/")
    if len(parts) != 4 or parts[0] or parts[1] != "runs" or parts[3] != action:
        return ""
    run_id = parts[2]
    if (
        not run_id.startswith("run_")
        or len(run_id) > 128
        or any(not (char.isalnum() or char in {"_", "-"}) for char in run_id)
    ):
        return ""
    return run_id


def _content_length(handler: BaseHTTPRequestHandler) -> int:
    if handler.headers.get("Transfer-Encoding"):
        raise WebhookError("transfer encoding is not supported", status_code=400)
    content_lengths = handler.headers.get_all("Content-Length", [])
    if len(content_lengths) > 1:
        raise WebhookError("multiple content lengths are not supported", status_code=400)
    raw_value = content_lengths[0] if content_lengths else "0"
    try:
        value = int(raw_value)
    except ValueError:
        raise WebhookError("content length must be a non-negative integer", status_code=400)
    if value < 0:
        raise WebhookError("content length must be a non-negative integer", status_code=400)
    if value > MAX_REQUEST_BODY_BYTES:
        raise WebhookError(
            f"request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
            status_code=413,
        )
    return value


def _absolute_path(value, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty absolute path")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{field} must be an absolute path")
    return path
