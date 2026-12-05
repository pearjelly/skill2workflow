"""Serve the dependency-free static authoring and control-plane UI."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import socketserver
import stat
import sysconfig
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from .artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ._json_values import request_json_object
from .compiler import compile_ir_to_workflow, summarize_skill_compile, validate_workflow_structured
from .control_plane import normalize_expected_waiting_sequence
from .dashboard import MAX_LIVE_SNAPSHOT_BYTES
from .live_snapshot import fetch_live_control_snapshot
from .parser import MAX_SKILL_FILE_BYTES, parse_skill_text
from .frontmatter import skill_compile_diagnostic
from .preflight import MAX_WORKFLOW_PREFLIGHT_BYTES, build_workflow_preflight
from .triggers import MAX_TRIGGER_INPUT_BYTES, normalize_trigger_input
from .service import read_service_bearer_token
from .service_client import (
    MAX_SERVICE_ACTION_RESPONSE_BYTES,
    MAX_OPERATIONAL_READINESS_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS,
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_REQUEST_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_EXPLANATION_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_DIFF_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_RELEASE_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_DEPRECATION_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_DEPRECATION_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_INVENTORY_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_PROMOTION_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_PROMOTION_RESPONSE_BYTES,
    MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES,
    MAX_REMOTE_TRIGGER_REQUEST_BYTES,
    MAX_SERVICE_PROBE_RESPONSE_BYTES,
    MAX_SUPPORT_BUNDLE_RESPONSE_BYTES,
    ServiceActionError,
    fetch_audit_events,
    fetch_recurring_schedule_list,
    fetch_recurring_schedule_dispatch_page,
    post_recurring_schedule_dispatch_review,
    fetch_run_detail,
    fetch_run_page,
    fetch_operational_readiness,
    fetch_support_bundle,
    fetch_service_probe,
    fetch_workflow_inventory,
    fetch_workflow_explanation,
    fetch_workflow_diff,
    fetch_workflow_preflight,
    post_workflow_release,
    post_workflow_release_preflight,
    post_workflow_release_target_review,
    post_workflow_promotion,
    post_workflow_deprecation,
    post_workflow_trigger,
    post_run_resume,
    post_run_cancel,
    service_endpoint,
)


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_DATA_ROOT = Path("share") / "skill2workflow"
# Keep this inventory equal to the release's public UI set, not CLI-only data.
UI_STATIC_FILES = frozenset({
    "web/app.js", "web/control.css", "web/control.html", "web/control.js",
    "web/editor-helper.js", "web/editor-json.js", "web/index.html", "web/input-review.js", "web/styles.css",
    "web/vendor/litegraph-0.7.18/LICENSE", "web/vendor/litegraph-0.7.18/README.md",
    "web/vendor/litegraph-0.7.18/litegraph.css",
    "web/vendor/litegraph-0.7.18/litegraph.min.js",
    "examples/control-plane-snapshot.json",
    "examples/workflows/approval-flow.litegraph.json",
    "examples/workflows/approval-flow.workflow.json",
    "examples/workflows/customer-service-escalation.litegraph.json",
    "examples/workflows/customer-service-escalation.workflow.json",
    "examples/workflows/http-connector.litegraph.json",
    "examples/workflows/http-connector.workflow.json",
    "examples/workflows/http-action-flow.litegraph.json",
    "examples/workflows/http-action-flow.workflow.json",
    "examples/workflows/http-operation-retry.litegraph.json",
    "examples/workflows/http-operation-retry.workflow.json",
    "examples/workflows/operations-analysis.litegraph.json",
    "examples/workflows/operations-analysis.workflow.json",
    "examples/workflows/risk-review.litegraph.json",
    "examples/workflows/risk-review.workflow.json",
    "examples/workflows/risk-routing.litegraph.json",
    "examples/workflows/risk-routing.workflow.json",
    "examples/workflows/sales-follow-up.litegraph.json",
    "examples/workflows/sales-follow-up.workflow.json",
    "examples/workflows/two-stage-http.litegraph.json",
    "examples/workflows/two-stage-http.workflow.json",
})
_MAX_UI_ASSET_BYTES = 8 * 1024 * 1024
_LIVE_SNAPSHOT_PATH = "/api/v1/control-snapshot"
_LIVE_SNAPSHOT_MAX_RESPONSE_BYTES = MAX_LIVE_SNAPSHOT_BYTES
_SERVICE_PROBE_PATH = "/api/v1/service-probe"
_SERVICE_PROBE_MAX_RESPONSE_BYTES = MAX_SERVICE_PROBE_RESPONSE_BYTES
_OPERATIONAL_READINESS_PATH = "/api/v1/operational-readiness"
_OPERATIONAL_READINESS_MAX_RESPONSE_BYTES = MAX_OPERATIONAL_READINESS_RESPONSE_BYTES
_WORKFLOW_INVENTORY_PATH = "/api/v1/workflows"
_WORKFLOW_INVENTORY_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_INVENTORY_RESPONSE_BYTES
_WORKFLOW_EXPLANATION_PREFIX = "/api/v1/workflow-explanations/"
_WORKFLOW_EXPLANATION_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_EXPLANATION_RESPONSE_BYTES
_WORKFLOW_DIFF_PREFIX = "/api/v1/workflow-diffs/"
_WORKFLOW_DIFF_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_DIFF_RESPONSE_BYTES
_WORKFLOW_PREFLIGHT_PREFIX = "/api/v1/workflow-preflights/"
_WORKFLOW_PREFLIGHT_MAX_REQUEST_BYTES = min(16, MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES)
_WORKFLOW_PREFLIGHT_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES
_WORKFLOW_RELEASE_PATH = "/api/v1/workflow-releases"
_WORKFLOW_RELEASE_MAX_REQUEST_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES
_WORKFLOW_RELEASE_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_RESPONSE_BYTES
_WORKFLOW_RELEASE_PREFLIGHT_PATH = "/api/v1/workflow-release-preflights"
_WORKFLOW_RELEASE_PREFLIGHT_MAX_REQUEST_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES
_WORKFLOW_RELEASE_PREFLIGHT_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES
_WORKFLOW_RELEASE_TARGET_REVIEW_PATH = "/api/v1/workflow-release-target-reviews"
_WORKFLOW_RELEASE_TARGET_REVIEW_MAX_REQUEST_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_REQUEST_BYTES
_WORKFLOW_RELEASE_TARGET_REVIEW_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_RELEASE_PREFLIGHT_RESPONSE_BYTES
_WORKFLOW_EMPTY_TRIGGER_PATH = "/api/v1/workflow-empty-triggers"
_WORKFLOW_EMPTY_TRIGGER_MAX_REQUEST_BYTES = 512
_WORKFLOW_EMPTY_TRIGGER_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_WORKFLOW_INPUT_PREFLIGHT_PATH = "/api/v1/workflow-input-preflights"
_WORKFLOW_INPUT_PREFLIGHT_MAX_REQUEST_BYTES = MAX_REMOTE_WORKFLOW_PREFLIGHT_REQUEST_BYTES
_WORKFLOW_INPUT_PREFLIGHT_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_PREFLIGHT_RESPONSE_BYTES
_WORKFLOW_INPUT_TRIGGER_PATH = "/api/v1/workflow-input-triggers"
_WORKFLOW_INPUT_TRIGGER_MAX_REQUEST_BYTES = MAX_REMOTE_TRIGGER_REQUEST_BYTES
_WORKFLOW_INPUT_TRIGGER_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_WORKFLOW_PROMOTION_PATH = "/api/v1/workflow-promotions"
_WORKFLOW_PROMOTION_MAX_REQUEST_BYTES = min(512, MAX_REMOTE_WORKFLOW_PROMOTION_REQUEST_BYTES)
_WORKFLOW_PROMOTION_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_PROMOTION_RESPONSE_BYTES
_WORKFLOW_DEPRECATION_PATH = "/api/v1/workflow-deprecations"
_WORKFLOW_DEPRECATION_MAX_REQUEST_BYTES = min(512, MAX_REMOTE_WORKFLOW_DEPRECATION_REQUEST_BYTES)
_WORKFLOW_DEPRECATION_MAX_RESPONSE_BYTES = MAX_REMOTE_WORKFLOW_DEPRECATION_RESPONSE_BYTES
_WORKFLOW_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
_SUPPORT_BUNDLE_PATH = "/api/v1/support-bundle"
_SUPPORT_BUNDLE_MAX_RESPONSE_BYTES = MAX_SUPPORT_BUNDLE_RESPONSE_BYTES
_LIVE_RESUME_PREFIX = "/api/v1/runs/"
_LIVE_RESUME_SUFFIX = "/resume"
_LIVE_RESUME_MAX_REQUEST_BYTES = 128
_LIVE_CANCEL_SUFFIX = "/cancel"
_LIVE_CANCEL_MAX_REQUEST_BYTES = 16
_LIVE_RUN_DETAIL_PREFIX = "/api/v1/runs/"
_LIVE_RUN_DETAIL_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_LIVE_RUN_PAGE_PATH = "/api/v1/run-page"
_LIVE_RUN_PAGE_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_LIVE_RUN_PAGE_MAX_ITEMS = 100
_LIVE_AUDIT_PAGE_PATH = "/api/v1/audit-page"
_LIVE_AUDIT_PAGE_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_LIVE_AUDIT_PAGE_MAX_ITEMS = 100
_LIVE_SCHEDULE_LIST_PATH = "/api/v1/recurring-schedules"
_LIVE_SCHEDULE_LIST_MAX_RESPONSE_BYTES = MAX_SERVICE_ACTION_RESPONSE_BYTES
_LIVE_SCHEDULE_DISPATCH_PAGE_PREFIX = "/api/v1/recurring-schedule-dispatch-pages/"
_LIVE_SCHEDULE_DISPATCH_PAGE_MAX_ITEMS = MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS
_LIVE_SCHEDULE_DISPATCH_PAGE_MAX_RESPONSE_BYTES = MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES
_LIVE_SCHEDULE_DISPATCH_REVIEW_PREFIX = "/api/v1/recurring-schedule-dispatch-reviews/"
_LIVE_SCHEDULE_DISPATCH_REVIEW_MAX_REQUEST_BYTES = min(
    512,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_REQUEST_BYTES,
)
_LIVE_SCHEDULE_DISPATCH_REVIEW_MAX_RESPONSE_BYTES = MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES
_SKILL_COMPILE_PATH = "/api/v1/skill-compiles"
_SKILL_COMPILE_MAX_REQUEST_BYTES = MAX_SKILL_FILE_BYTES + 1024
_SKILL_COMPILE_MAX_RESPONSE_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES
_LOCAL_WORKFLOW_VALIDATION_PATH = "/api/v1/workflow-validations"
_LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION = "skill2workflow-local-workflow-validation-0.1.0"
_LOCAL_WORKFLOW_VALIDATION_MAX_REQUEST_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES + 1024
_LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES = 32 * 1024
_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS = 100
_LOCAL_WORKFLOW_VALIDATION_CODE_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
_DRAFT_INPUT_PREFLIGHT_PATH = "/api/v1/draft-input-preflights"
_DRAFT_MAPPING_MEDIA = "application/vnd.skill2workflow.draft-mapping-review.v1+json"
_DRAFT_INPUT_PREFLIGHT_MAX_REQUEST_BYTES = MAX_WORKFLOW_ARTIFACT_BYTES + MAX_TRIGGER_INPUT_BYTES + 1024


def _draft_preflight_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _draft_preflight_constant(_value):
    raise ValueError("nonfinite JSON")


def _local_workflow_validation_error(error: object) -> dict:
    """Return one fixed, value-free compiler validation finding."""

    if not isinstance(error, dict):
        return {"code": "workflow_invalid"}
    code = error.get("code")
    finding = {
        "code": (
            code
            if isinstance(code, str)
            and _LOCAL_WORKFLOW_VALIDATION_CODE_PATTERN.fullmatch(code)
            else "workflow_invalid"
        )
    }
    path = error.get("path")
    if (
        isinstance(path, list)
        and len(path) >= 2
        and path[0] == "nodes"
        and isinstance(path[1], int)
        and not isinstance(path[1], bool)
        and 0 <= path[1] <= 100_000
    ):
        finding["node_index"] = path[1]
    return finding


def find_ui_root() -> Path:
    """Return the repository or installed data root containing the UI assets."""

    candidates = [
        Path(__file__).resolve().parents[2],
        Path(sysconfig.get_path("data")) / _DATA_ROOT,
    ]
    seen = set()
    for candidate in candidates:
        candidate = candidate.resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        web_root = candidate / "web"
        examples_root = candidate / "examples"
        if (
            web_root.is_dir()
            and (web_root / "index.html").is_file()
            and (web_root / "control.html").is_file()
            and (web_root / "control.js").is_file()
            and (examples_root / "control-plane-snapshot.json").is_file()
            and (examples_root / "workflows").is_dir()
        ):
            return candidate
    raise ValueError(
        "skill2workflow UI assets are unavailable; install the complete package "
        "or run from a source checkout"
    )


def _read_ui_asset(root: Path, relative: str) -> bytes:
    """Read only one declared regular asset through no-follow descriptors."""

    if relative not in UI_STATIC_FILES or not getattr(os, "O_NOFOLLOW", 0):
        raise ValueError("UI asset unavailable")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_flags = flags | os.O_DIRECTORY
    descriptors = []
    try:
        descriptors.append(os.open(root, directory_flags))
        parts = relative.split("/")
        for part in parts[:-1]:
            descriptors.append(os.open(part, directory_flags, dir_fd=descriptors[-1]))
        descriptor = os.open(parts[-1], flags, dir_fd=descriptors[-1])
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_UI_ASSET_BYTES:
                raise ValueError("UI asset unavailable")
            body = stream.read(_MAX_UI_ASSET_BYTES + 1)
            if len(body) > _MAX_UI_ASSET_BYTES:
                raise ValueError("UI asset unavailable")
            return body
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def serve_ui(
    host: str = "127.0.0.1",
    port: int = 4173,
    *,
    once: bool = False,
    ready_callback: Optional[Callable[[ThreadingHTTPServer], None]] = None,
    service_url: Optional[str] = None,
    auth_token_file: Optional[Path] = None,
) -> None:
    """Serve the UI, optionally adding fixed authenticated live routes.

    Static mode never accesses runtime state. Live mode is opt-in and keeps the
    Bearer token server-side: the browser can request only the fixed documented
    snapshot, diagnostics, and confirmation-protected operator-action paths,
    while the UI process reads the owner-only token file per request.
    """

    if str(host).lower() not in _LOOPBACK_HOSTS:
        raise ValueError("UI server must bind to a loopback host")
    if str(host).lower() == "localhost":
        host = "127.0.0.1"
    if (service_url is None) != (auth_token_file is None):
        raise ValueError("live UI mode requires both --service-url and --auth-token-file")
    if service_url is not None:
        service_endpoint(service_url, _LIVE_SNAPSHOT_PATH)
        read_service_bearer_token(Path(auth_token_file))
    root = find_ui_root()

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def send_head(self):
            # Both static GET and inherited HEAD enter this exact admission path.
            try:
                parsed = urlsplit(self.path)
                if parsed.scheme or parsed.netloc or parsed.fragment:
                    raise ValueError("UI asset unavailable")
                path = parsed.path
                if path in {"/", "/web"}:
                    self.send_response(307)
                    self.send_header("Location", "/web/")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    return None
                if path == "/web/":
                    path = "/web/index.html"
                relative = path[1:] if path.startswith("/") else ""
                body = _read_ui_asset(root, relative)
            except (OSError, ValueError, TypeError, NotImplementedError, AttributeError):
                self._write_json(404, {"error": "UI asset is not available"})
                return None
            self.send_response(200)
            self.send_header("Content-Type", self.guess_type(relative))
            if relative == "web/index.html":
                self.send_header("X-Skill2workflow-Editor-Helpers", "local-v1")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return io.BytesIO(body)

        def do_GET(self):
            try:
                parsed = urlsplit(self.path)
            except ValueError:
                self._write_json(404, {"error": "UI asset is not available"})
                return
            if parsed.path == _LIVE_RUN_PAGE_PATH:
                try:
                    cursor = _parse_live_run_page_cursor(parsed.query)
                except ValueError:
                    self._write_json(404, {"error": "run page path is not available"})
                    return
                self._serve_live_run_page(cursor)
                return
            if parsed.path == _LIVE_AUDIT_PAGE_PATH:
                try:
                    cursor = _parse_live_audit_page_cursor(parsed.query)
                except ValueError:
                    self._write_json(404, {"error": "audit page path is not available"})
                    return
                self._serve_live_audit_page(cursor)
                return
            if parsed.path == _LIVE_SCHEDULE_LIST_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "schedule list path is not available"})
                    return
                self._serve_live_schedule_list()
                return
            if parsed.path.startswith(_LIVE_SCHEDULE_DISPATCH_PAGE_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "schedule dispatch page path is not available"},
                    )
                    return
                references = _parse_live_schedule_dispatch_page_path(parsed.path)
                if references is None:
                    self._write_json(
                        404,
                        {"error": "schedule dispatch page path is not available"},
                    )
                    return
                self._serve_live_schedule_dispatch_page(*references)
                return
            if parsed.path.startswith(_LIVE_RUN_DETAIL_PREFIX):
                run_id = parsed.path[len(_LIVE_RUN_DETAIL_PREFIX) :]
                if parsed.query or not _is_safe_live_run_id(run_id):
                    self._write_json(
                        404,
                        {"error": "run detail path is not available"},
                    )
                    return
                self._serve_live_run_detail(run_id)
                return
            if self.path == _LIVE_SNAPSHOT_PATH:
                self._serve_live_snapshot()
                return
            if self.path.startswith(_LIVE_SNAPSHOT_PATH + "?"):
                self._write_json(
                    404,
                    {"error": "live control snapshot path does not accept query parameters"},
                )
                return
            if self.path == _SERVICE_PROBE_PATH:
                self._serve_service_probe()
                return
            if self.path.startswith(_SERVICE_PROBE_PATH + "?"):
                self._write_json(
                    404,
                    {"error": "service probe path does not accept query parameters"},
                )
                return
            if self.path == _OPERATIONAL_READINESS_PATH:
                self._serve_operational_readiness()
                return
            if self.path.startswith(_OPERATIONAL_READINESS_PATH + "?"):
                self._write_json(
                    404,
                    {"error": "operational readiness path does not accept query parameters"},
                )
                return
            if self.path == _WORKFLOW_INVENTORY_PATH:
                self._serve_workflow_inventory()
                return
            if self.path.startswith(_WORKFLOW_INVENTORY_PATH + "?"):
                self._write_json(
                    404,
                    {"error": "workflow inventory path does not accept query parameters"},
                )
                return
            if parsed.path.startswith(_WORKFLOW_EXPLANATION_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow explanation path is not available"},
                    )
                    return
                references = _parse_live_workflow_explanation_path(parsed.path)
                if references is None:
                    self._write_json(
                        404,
                        {"error": "workflow explanation path is not available"},
                    )
                    return
                self._serve_workflow_explanation(*references)
                return
            if parsed.path.startswith(_WORKFLOW_DIFF_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow diff path is not available"},
                    )
                    return
                references = _parse_live_workflow_diff_path(parsed.path)
                if references is None:
                    self._write_json(
                        404,
                        {"error": "workflow diff path is not available"},
                    )
                    return
                self._serve_workflow_diff(*references)
                return
            if self.path == _SUPPORT_BUNDLE_PATH:
                self._serve_support_bundle()
                return
            if self.path.startswith(_SUPPORT_BUNDLE_PATH + "?"):
                self._write_json(
                    404,
                    {"error": "support bundle path does not accept query parameters"},
                )
                return
            super().do_GET()

        def do_POST(self):
            parsed = urlsplit(self.path)
            if parsed.path == _DRAFT_INPUT_PREFLIGHT_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "draft input preflight path is not available"})
                    return
                self._serve_draft_input_preflight()
                return
            if parsed.path == _SKILL_COMPILE_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "skill compile path is not available"})
                    return
                self._serve_local_skill_compile()
                return
            if parsed.path == _LOCAL_WORKFLOW_VALIDATION_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "workflow validation path is not available"})
                    return
                self._serve_local_workflow_validation()
                return
            if parsed.path == _WORKFLOW_INPUT_PREFLIGHT_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "workflow input preflight path is not available"})
                    return
                self._serve_live_workflow_input_preflight()
                return
            if parsed.path == _WORKFLOW_INPUT_TRIGGER_PATH:
                if parsed.query:
                    self._write_json(404, {"error": "workflow input trigger path is not available"})
                    return
                self._serve_live_workflow_input_trigger()
                return
            if parsed.path == _WORKFLOW_EMPTY_TRIGGER_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow empty trigger path is not available"},
                    )
                    return
                self._serve_live_workflow_empty_trigger()
                return
            if parsed.path == _WORKFLOW_RELEASE_PREFLIGHT_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow release preflight path is not available"},
                    )
                    return
                self._serve_live_workflow_release_preflight()
                return
            if parsed.path == _WORKFLOW_RELEASE_TARGET_REVIEW_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow release target review path is not available"},
                    )
                    return
                self._serve_live_workflow_release_target_review()
                return
            if parsed.path == _WORKFLOW_RELEASE_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow publication path is not available"},
                    )
                    return
                self._serve_live_workflow_release()
                return
            if parsed.path == _WORKFLOW_PROMOTION_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow promotion path is not available"},
                    )
                    return
                self._serve_live_workflow_promotion()
                return
            if parsed.path == _WORKFLOW_DEPRECATION_PATH:
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow deprecation path is not available"},
                    )
                    return
                self._serve_live_workflow_deprecation()
                return
            if parsed.path.startswith(_LIVE_SCHEDULE_DISPATCH_REVIEW_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "schedule dispatch review path is not available"},
                    )
                    return
                dispatch_id = _parse_live_schedule_dispatch_review_path(parsed.path)
                if dispatch_id is None:
                    self._write_json(
                        404,
                        {"error": "schedule dispatch review path is not available"},
                    )
                    return
                self._serve_live_schedule_dispatch_review(dispatch_id)
                return
            if parsed.path.startswith(_WORKFLOW_PREFLIGHT_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "workflow preflight path is not available"},
                    )
                    return
                references = _parse_live_workflow_preflight_path(parsed.path)
                if references is None:
                    self._write_json(
                        404,
                        {"error": "workflow preflight path is not available"},
                    )
                    return
                self._serve_workflow_preflight(*references)
                return
            if parsed.path.startswith(_LIVE_RESUME_PREFIX):
                if parsed.query:
                    self._write_json(
                        404,
                        {"error": "run action path is not available"},
                    )
                    return
                suffix = (
                    _LIVE_RESUME_SUFFIX
                    if parsed.path.endswith(_LIVE_RESUME_SUFFIX)
                    else _LIVE_CANCEL_SUFFIX
                    if parsed.path.endswith(_LIVE_CANCEL_SUFFIX)
                    else ""
                )
                if not suffix:
                    self._write_json(
                        404,
                        {"error": "run action path is not available"},
                    )
                    return
                run_id = parsed.path[len(_LIVE_RESUME_PREFIX) : -len(suffix)]
                if not _is_safe_live_run_id(run_id):
                    self._write_json(
                        404,
                        {"error": "run action path is not available"},
                    )
                    return
                if suffix == _LIVE_RESUME_SUFFIX:
                    self._serve_live_resume(run_id)
                else:
                    self._serve_live_cancel(run_id)
                return
            self.send_error(404)

        def _serve_live_snapshot(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "live control snapshot is not configured"})
                return
            try:
                snapshot = fetch_live_control_snapshot(
                    configured_service_url,
                    token_file,
                )
                body = json.dumps(
                    snapshot,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_SNAPSHOT_MAX_RESPONSE_BYTES:
                    raise ValueError("live control snapshot unavailable")
            except Exception:
                self._write_json(503, {"error": "live control snapshot unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_service_probe(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            if configured_service_url is None:
                self._write_json(404, {"error": "service probe is not configured"})
                return
            try:
                probe = fetch_service_probe(configured_service_url)
                body = json.dumps(
                    probe,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _SERVICE_PROBE_MAX_RESPONSE_BYTES:
                    raise ValueError("service probe unavailable")
            except Exception:
                self._write_json(503, {"error": "service probe unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_operational_readiness(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "operational readiness is not configured"})
                return
            try:
                report = fetch_operational_readiness(configured_service_url, token_file)
                body = json.dumps(
                    report,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _OPERATIONAL_READINESS_MAX_RESPONSE_BYTES:
                    raise ValueError("operational readiness unavailable")
            except Exception:
                self._write_json(503, {"error": "operational readiness unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_workflow_inventory(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow inventory is not configured"})
                return
            try:
                inventory = fetch_workflow_inventory(configured_service_url, token_file)
                body = json.dumps(
                    inventory,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _WORKFLOW_INVENTORY_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow inventory unavailable")
            except Exception:
                self._write_json(503, {"error": "workflow inventory unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_workflow_explanation(self, workflow_id, version):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow explanation is not configured"})
                return
            try:
                explanation = fetch_workflow_explanation(
                    configured_service_url,
                    token_file,
                    workflow_id,
                    version,
                )
                body = json.dumps(
                    explanation,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _WORKFLOW_EXPLANATION_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow explanation unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                else:
                    self._write_json(503, {"error": "workflow explanation unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow explanation unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_workflow_diff(self, workflow_id, from_version, to_version):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow diff is not configured"})
                return
            try:
                diff = fetch_workflow_diff(
                    configured_service_url,
                    token_file,
                    workflow_id,
                    from_version,
                    to_version,
                )
                body = json.dumps(
                    diff,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _WORKFLOW_DIFF_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow diff unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                else:
                    self._write_json(503, {"error": "workflow diff unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow diff unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_workflow_preflight(self, workflow_id, version):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow preflight is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(
                    400,
                    {"error": "workflow preflight body must be an empty JSON object"},
                )
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(
                    400,
                    {"error": "workflow preflight body must be an empty JSON object"},
                )
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(
                    400,
                    {"error": "workflow preflight body must be an empty JSON object"},
                )
                return
            if content_length > _WORKFLOW_PREFLIGHT_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow preflight body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(
                    400,
                    {"error": "workflow preflight body must be an empty JSON object"},
                )
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if payload != {}:
                self._write_json(
                    400,
                    {"error": "workflow preflight body must be an empty JSON object"},
                )
                return
            try:
                report = fetch_workflow_preflight(
                    configured_service_url,
                    token_file,
                    workflow_id,
                    version,
                    input_present=False,
                )
                response_body = json.dumps(
                    report,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_PREFLIGHT_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow preflight unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                else:
                    self._write_json(503, {"error": "workflow preflight unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow preflight unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_support_bundle(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "support bundle is not configured"})
                return
            try:
                bundle = fetch_support_bundle(configured_service_url, token_file)
                body = json.dumps(
                    bundle,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _SUPPORT_BUNDLE_MAX_RESPONSE_BYTES:
                    raise ValueError("support bundle unavailable")
            except Exception:
                self._write_json(503, {"error": "support bundle unavailable"})
                return
            self._write_json(
                200,
                body,
                content_type="application/json",
                content_disposition='attachment; filename="skill2workflow-support-bundle.json"',
            )

        def _serve_live_run_detail(self, run_id):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "run detail is not configured"})
                return
            try:
                detail = fetch_run_detail(configured_service_url, token_file, run_id)
                body = json.dumps(
                    detail,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_RUN_DETAIL_MAX_RESPONSE_BYTES:
                    raise ValueError("run detail unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "run not found"})
                else:
                    self._write_json(503, {"error": "run detail unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "run detail unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_live_run_page(self, cursor):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "run page is not configured"})
                return
            try:
                page = fetch_run_page(
                    configured_service_url,
                    token_file,
                    max_items=_LIVE_RUN_PAGE_MAX_ITEMS,
                    cursor=cursor,
                )
                body = json.dumps(
                    page,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_RUN_PAGE_MAX_RESPONSE_BYTES:
                    raise ValueError("run page unavailable")
            except Exception:
                self._write_json(503, {"error": "run page unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_live_audit_page(self, cursor):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "audit page is not configured"})
                return
            try:
                page = fetch_audit_events(
                    configured_service_url,
                    token_file,
                    max_items=_LIVE_AUDIT_PAGE_MAX_ITEMS,
                    cursor=cursor,
                )
                body = json.dumps(
                    page,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_AUDIT_PAGE_MAX_RESPONSE_BYTES:
                    raise ValueError("audit page unavailable")
            except Exception:
                self._write_json(503, {"error": "audit page unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_live_schedule_list(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "schedule list is not configured"})
                return
            try:
                page = fetch_recurring_schedule_list(
                    configured_service_url,
                    token_file,
                )
                body = json.dumps(
                    page,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_SCHEDULE_LIST_MAX_RESPONSE_BYTES:
                    raise ValueError("schedule list unavailable")
            except Exception:
                self._write_json(503, {"error": "schedule list unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_live_schedule_dispatch_page(self, schedule_id, cursor):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "schedule dispatch page is not configured"})
                return
            try:
                page = fetch_recurring_schedule_dispatch_page(
                    configured_service_url,
                    token_file,
                    schedule_id=schedule_id,
                    max_items=_LIVE_SCHEDULE_DISPATCH_PAGE_MAX_ITEMS,
                    cursor=cursor,
                )
                body = json.dumps(
                    page,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(body) > _LIVE_SCHEDULE_DISPATCH_PAGE_MAX_RESPONSE_BYTES:
                    raise ValueError("schedule dispatch page unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "schedule not found"})
                else:
                    self._write_json(503, {"error": "schedule dispatch page unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "schedule dispatch page unavailable"})
                return
            self._write_json(200, body, content_type="application/json")

        def _serve_live_schedule_dispatch_review(self, dispatch_id):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "schedule dispatch review is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(
                    400,
                    {"error": "dispatch review body must contain expected timestamp and outcome"},
                )
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(
                    400,
                    {"error": "dispatch review body must contain expected timestamp and outcome"},
                )
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(
                    400,
                    {"error": "dispatch review body must contain expected timestamp and outcome"},
                )
                return
            if content_length > _LIVE_SCHEDULE_DISPATCH_REVIEW_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "dispatch review body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(
                    400,
                    {"error": "dispatch review body must contain expected timestamp and outcome"},
                )
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"expected_completed_at", "outcome"}
                or not isinstance(payload.get("expected_completed_at"), str)
                or not isinstance(payload.get("outcome"), str)
                or not payload.get("expected_completed_at")
                or len(payload["expected_completed_at"]) > 64
                or any(
                    ord(char) < 0x20 or ord(char) == 0x7F
                    for char in payload["expected_completed_at"]
                )
                or payload["outcome"] not in {
                    "effect_confirmed",
                    "effect_not_observed",
                    "no_conclusion",
                }
            ):
                self._write_json(
                    400,
                    {"error": "dispatch review body must contain expected timestamp and outcome"},
                )
                return
            try:
                review = post_recurring_schedule_dispatch_review(
                    configured_service_url,
                    token_file,
                    dispatch_id,
                    expected_completed_at=payload["expected_completed_at"],
                    outcome=payload["outcome"],
                )
                response_body = json.dumps(
                    review,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _LIVE_SCHEDULE_DISPATCH_REVIEW_MAX_RESPONSE_BYTES:
                    raise ValueError("dispatch review unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "dispatch review not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "dispatch review conflict"})
                else:
                    self._write_json(503, {"error": "dispatch review unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "dispatch review unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_input_preflight(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow input preflight is not configured"})
                return
            payload = self._read_live_workflow_input_body(
                _WORKFLOW_INPUT_PREFLIGHT_MAX_REQUEST_BYTES,
                {"workflow_id", "version", "input"},
                "workflow input preflight",
            )
            if payload is None:
                return
            try:
                response = fetch_workflow_preflight(
                    configured_service_url,
                    token_file,
                    payload["workflow_id"],
                    payload["version"],
                    input_value=payload["input"],
                    input_present=True,
                )
                response_body = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(response_body) > _WORKFLOW_INPUT_PREFLIGHT_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow input preflight unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow input preflight rejected"})
                elif error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow input preflight body is too large"})
                else:
                    self._write_json(503, {"error": "workflow input preflight unavailable"})
                return
            except (TypeError, ValueError):
                self._write_json(400, {"error": "workflow input preflight rejected"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow input preflight unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_local_skill_compile(self):
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "skill compile body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "skill compile body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "skill compile body is malformed"})
                return
            if content_length > _SKILL_COMPILE_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "skill compile body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "skill compile body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) not in ({"skill_markdown"}, {"skill_markdown", "diagnostics"},
                                        {"skill_markdown", "diagnostics", "diagnostic_version"})
                or not isinstance(payload.get("skill_markdown"), str)
                or not isinstance(payload.get('diagnostics', False), bool)
                or ('diagnostic_version' in payload and
                    (payload.get('diagnostics') is not True or payload['diagnostic_version'] not in ('0.2.0', '0.3.0', '0.4.0', '0.5.0', '0.6.0')))
            ):
                self._write_json(400, {"error": "skill compile body is malformed"})
                return
            try:
                ir = parse_skill_text(payload["skill_markdown"], source_path="SKILL.md")
                workflow = compile_ir_to_workflow(ir)
                if validate_workflow_structured(workflow):
                    raise ValueError("compiled workflow is invalid")
                response_body = json.dumps(
                    {
                        "workflow": workflow,
                        "review": summarize_skill_compile(ir, workflow),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _SKILL_COMPILE_MAX_RESPONSE_BYTES:
                    raise ValueError("compiled workflow is too large")
            except (TypeError, ValueError, UnicodeEncodeError) as error:
                rejected = {"error": "skill compile rejected"}
                if payload.get('diagnostics') is True:
                    rejected['diagnostic'] = skill_compile_diagnostic(
                        error, extended=payload.get('diagnostic_version') == '0.2.0',
                        http_extended=payload.get('diagnostic_version') == '0.3.0',
                        target_extended=payload.get('diagnostic_version') == '0.4.0',
                        comment_extended=payload.get('diagnostic_version') == '0.5.0',
                        number_extended=payload.get('diagnostic_version') == '0.6.0')
                self._write_json(400, rejected)
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_draft_input_preflight(self):
            rejected = {"error": "draft input preflight rejected"}
            lengths = self.headers.get_all("Content-Length", [])
            if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
                self._write_json(400, rejected)
                return
            try:
                length = int(lengths[0])
            except (TypeError, ValueError):
                length = -1
            if length < 0:
                self._write_json(400, rejected)
                return
            if length > _DRAFT_INPUT_PREFLIGHT_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "draft input preflight body is too large"})
                return
            raw = self.rfile.read(length)
            try:
                if len(raw) != length:
                    raise ValueError("incomplete JSON")
                payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_draft_preflight_object,
                                     parse_constant=_draft_preflight_constant)
                if (not isinstance(payload, dict) or 'workflow' not in payload
                        or set(payload) - {'workflow', 'input', 'report_version'}
                        or ('report_version' in payload and payload['report_version'] not in ('0.2.0', '0.3.0'))):
                    raise ValueError("invalid envelope")
                workflow = payload['workflow']
                encoded = json.dumps(workflow, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
                if len(encoded) > MAX_WORKFLOW_ARTIFACT_BYTES:
                    raise ValueError("workflow too large")
                supplied = normalize_trigger_input(payload.get('input', {}))
                json.dumps(supplied, ensure_ascii=False, allow_nan=False)
                accepts = (part.strip().lower() for value in self.headers.get_all('Accept', []) for part in value.split(','))
                indices = [] if 'report_version' in payload and _DRAFT_MAPPING_MEDIA in accepts else None
                report = build_workflow_preflight(workflow, supplied, input_present='input' in payload,
                                                  http_mapping_checks=payload.get('report_version') == '0.2.0',
                                                  http_request_checks=payload.get('report_version') == '0.3.0',
                                                  mapping_indices=indices)
                response = json.dumps(report, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
                if len(response) > MAX_WORKFLOW_PREFLIGHT_BYTES:
                    raise ValueError("report too large")
                if indices is not None:
                    # At most 64 integers (0..1999) or null, plus fixed JSON framing.
                    response = b'{"report":' + response + b',"mapping_indices":' + json.dumps(
                        indices, separators=(',', ':')).encode('ascii') + b'}'
                    if len(response) > MAX_WORKFLOW_PREFLIGHT_BYTES + 512:
                        raise ValueError("mapping review too large")
            except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
                self._write_json(400, rejected)
                return
            self._write_json(200, response, content_type=_DRAFT_MAPPING_MEDIA if indices is not None else "application/json")

        def _serve_local_workflow_validation(self):
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow validation body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow validation body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow validation body is malformed"})
                return
            if content_length > _LOCAL_WORKFLOW_VALIDATION_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow validation body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow validation body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                payload = None
            if not isinstance(payload, dict) or set(payload) != {"workflow"}:
                self._write_json(400, {"error": "workflow validation body is malformed"})
                return
            try:
                errors = validate_workflow_structured(payload["workflow"])
                safe_errors = [
                    _local_workflow_validation_error(error)
                    for error in errors[:_LOCAL_WORKFLOW_VALIDATION_MAX_ERRORS]
                ]
                response_body = json.dumps(
                    {
                        "schema_version": _LOCAL_WORKFLOW_VALIDATION_SCHEMA_VERSION,
                        "valid": not errors,
                        "error_count": len(errors),
                        "errors": safe_errors,
                        "truncated": len(errors) > len(safe_errors),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _LOCAL_WORKFLOW_VALIDATION_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow validation result is too large")
            except (TypeError, ValueError, OverflowError, RecursionError):
                self._write_json(400, {"error": "workflow validation rejected"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_input_trigger(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow input trigger is not configured"})
                return
            payload = self._read_live_workflow_input_body(
                _WORKFLOW_INPUT_TRIGGER_MAX_REQUEST_BYTES,
                {"workflow_id", "version", "idempotency_key", "input"},
                "workflow input trigger",
                require_idempotency_key=True,
            )
            if payload is None:
                return
            try:
                response = post_workflow_trigger(
                    configured_service_url,
                    token_file,
                    payload["workflow_id"],
                    payload["version"],
                    idempotency_key=payload["idempotency_key"],
                    source="live-ui",
                    trigger_input=payload["input"],
                )
                response_body = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(response_body) > _WORKFLOW_INPUT_TRIGGER_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow input trigger unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow input trigger rejected"})
                elif error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "workflow input trigger idempotency conflict"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow input trigger body is too large"})
                else:
                    self._write_json(503, {"error": "workflow input trigger unavailable"})
                return
            except (TypeError, ValueError):
                self._write_json(400, {"error": "workflow input trigger rejected"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow input trigger unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _read_live_workflow_input_body(
            self,
            max_request_bytes,
            expected_fields,
            action,
            *,
            require_idempotency_key=False,
        ):
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": f"{action} body is malformed"})
                return None
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": f"{action} body is malformed"})
                return None
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": f"{action} body is malformed"})
                return None
            if content_length > max_request_bytes:
                self._write_json(413, {"error": f"{action} body is too large"})
                return None
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": f"{action} body is malformed"})
                return None
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != expected_fields
                or not _is_safe_workflow_ref(payload.get("workflow_id"), allow_empty=False)
                or not _is_safe_workflow_ref(payload.get("version"), allow_empty=False)
                or not isinstance(payload.get("input"), dict)
                or (require_idempotency_key and not isinstance(payload.get("idempotency_key"), str))
            ):
                self._write_json(400, {"error": f"{action} body is malformed"})
                return None
            return payload

        def _serve_live_workflow_empty_trigger(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow empty trigger is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            if content_length > _WORKFLOW_EMPTY_TRIGGER_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow empty trigger body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"workflow_id", "version", "idempotency_key"}
                or not _is_safe_workflow_ref(payload.get("workflow_id"), allow_empty=False)
                or not _is_safe_workflow_ref(payload.get("version"), allow_empty=False)
                or not isinstance(payload.get("idempotency_key"), str)
            ):
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            try:
                response = post_workflow_trigger(
                    configured_service_url,
                    token_file,
                    payload["workflow_id"],
                    payload["version"],
                    idempotency_key=payload["idempotency_key"],
                    source="live-ui",
                    trigger_input={},
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_EMPTY_TRIGGER_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow empty trigger unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow empty trigger rejected"})
                elif error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "workflow empty trigger idempotency conflict"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow empty trigger body is too large"})
                else:
                    self._write_json(503, {"error": "workflow empty trigger unavailable"})
                return
            except (TypeError, ValueError):
                self._write_json(400, {"error": "workflow empty trigger body is malformed"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow empty trigger unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_release_preflight(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow release preflight is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow release preflight body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow release preflight body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow release preflight body is malformed"})
                return
            if content_length > _WORKFLOW_RELEASE_PREFLIGHT_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow release preflight body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow release preflight body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"workflow"}
                or not isinstance(payload.get("workflow"), dict)
            ):
                self._write_json(400, {"error": "workflow release preflight body is malformed"})
                return
            try:
                response = post_workflow_release_preflight(
                    configured_service_url,
                    token_file,
                    payload["workflow"],
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_RELEASE_PREFLIGHT_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow release preflight unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow release preflight rejected"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow release preflight body is too large"})
                else:
                    self._write_json(503, {"error": "workflow release preflight unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow release preflight unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_release_target_review(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow release target review is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow release target review body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow release target review body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow release target review body is malformed"})
                return
            if content_length > _WORKFLOW_RELEASE_TARGET_REVIEW_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow release target review body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow release target review body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"workflow"}
                or not isinstance(payload.get("workflow"), dict)
            ):
                self._write_json(400, {"error": "workflow release target review body is malformed"})
                return
            try:
                response = post_workflow_release_target_review(
                    configured_service_url,
                    token_file,
                    payload["workflow"],
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_RELEASE_TARGET_REVIEW_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow release target review unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow release target review rejected"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow release target review body is too large"})
                else:
                    self._write_json(503, {"error": "workflow release target review unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow release target review unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_release(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow publication is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow publication body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow publication body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow publication body is malformed"})
                return
            if content_length > _WORKFLOW_RELEASE_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow publication body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow publication body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"workflow"}
                or not isinstance(payload.get("workflow"), dict)
            ):
                self._write_json(400, {"error": "workflow publication body is malformed"})
                return
            try:
                response = post_workflow_release(
                    configured_service_url,
                    token_file,
                    payload["workflow"],
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_RELEASE_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow publication unavailable")
            except ServiceActionError as error:
                if error.status_code == 400:
                    self._write_json(400, {"error": "workflow publication rejected"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "workflow version is immutable"})
                elif error.status_code == 413:
                    self._write_json(413, {"error": "workflow publication body is too large"})
                else:
                    self._write_json(503, {"error": "workflow publication unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow publication unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_promotion(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow promotion is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow promotion body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow promotion body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow promotion body is malformed"})
                return
            if content_length > _WORKFLOW_PROMOTION_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow promotion body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow promotion body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) != {
                    "workflow_id",
                    "version",
                    "alias",
                    "expected_current_version",
                }
                or any(not isinstance(payload.get(field), str) for field in payload)
                or payload.get("alias") != "production"
                or not _is_safe_workflow_ref(payload.get("workflow_id"), allow_empty=False)
                or not _is_safe_workflow_ref(payload.get("version"), allow_empty=False)
                or not _is_safe_workflow_ref(payload.get("expected_current_version"), allow_empty=True)
            ):
                self._write_json(400, {"error": "workflow promotion body is malformed"})
                return
            try:
                response = post_workflow_promotion(
                    configured_service_url,
                    token_file,
                    payload["workflow_id"],
                    payload["version"],
                    alias="production",
                    expected_current_version=payload["expected_current_version"],
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_PROMOTION_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow promotion unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "workflow promotion conflict"})
                else:
                    self._write_json(503, {"error": "workflow promotion unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow promotion unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_workflow_deprecation(self):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "workflow deprecation is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(400, {"error": "workflow deprecation body is malformed"})
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(400, {"error": "workflow deprecation body is malformed"})
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(400, {"error": "workflow deprecation body is malformed"})
                return
            if content_length > _WORKFLOW_DEPRECATION_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "workflow deprecation body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(400, {"error": "workflow deprecation body is malformed"})
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload)
                != {"workflow_id", "version", "expected_checksum", "expected_aliases"}
                or not _is_safe_workflow_ref(payload.get("workflow_id"), allow_empty=False)
                or not _is_safe_workflow_ref(payload.get("version"), allow_empty=False)
                or not isinstance(payload.get("expected_checksum"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", payload.get("expected_checksum", ""))
                or not isinstance(payload.get("expected_aliases"), list)
                or len(payload["expected_aliases"]) > 16
                or any(
                    not isinstance(alias, str)
                    or not _WORKFLOW_ALIAS_PATTERN.fullmatch(alias)
                    for alias in payload["expected_aliases"]
                )
                or len(set(payload["expected_aliases"]))
                != len(payload["expected_aliases"])
            ):
                self._write_json(400, {"error": "workflow deprecation body is malformed"})
                return
            try:
                response = post_workflow_deprecation(
                    configured_service_url,
                    token_file,
                    payload["workflow_id"],
                    payload["version"],
                    expected_checksum=payload["expected_checksum"],
                    expected_aliases=payload["expected_aliases"],
                )
                response_body = json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if len(response_body) > _WORKFLOW_DEPRECATION_MAX_RESPONSE_BYTES:
                    raise ValueError("workflow deprecation unavailable")
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "workflow version not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "workflow deprecation conflict"})
                else:
                    self._write_json(503, {"error": "workflow deprecation unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "workflow deprecation unavailable"})
                return
            self._write_json(200, response_body, content_type="application/json")

        def _serve_live_resume(self, run_id):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "human gate is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(
                    400,
                    {"error": "human gate decision body must contain approved boolean"},
                )
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(
                    400,
                    {"error": "human gate decision body must contain approved boolean"},
                )
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(
                    400,
                    {"error": "human gate decision body must contain approved boolean"},
                )
                return
            if content_length > _LIVE_RESUME_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "human gate decision body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(
                    400,
                    {"error": "human gate decision body must contain approved boolean"},
                )
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if (
                not isinstance(payload, dict)
                or set(payload) not in ({"approved"}, {"approved", "expected_waiting_sequence"})
                or not isinstance(payload.get("approved"), bool)
            ):
                self._write_json(
                    400,
                    {"error": "human gate decision body must contain approved boolean"},
                )
                return
            resume_options = {}
            if 'expected_waiting_sequence' in payload:
                try:
                    resume_options['expected_waiting_sequence'] = normalize_expected_waiting_sequence(
                        payload['expected_waiting_sequence'])
                except ValueError:
                    self._write_json(400, {"error": "human gate decision body must contain approved boolean"})
                    return
            try:
                result = post_run_resume(
                    configured_service_url,
                    token_file,
                    run_id,
                    approved=payload["approved"],
                    **resume_options,
                )
            except ServiceActionError as error:
                if error.status_code == 400 and resume_options:
                    self._write_json(400, {"error": "guarded human gate decision was refused"})
                elif error.status_code == 404:
                    self._write_json(404, {"error": "run not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "run is not waiting"})
                else:
                    self._write_json(503, {"error": "human gate decision unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "human gate decision unavailable"})
                return
            self._write_json(200, result)

        def _serve_live_cancel(self, run_id):
            configured_service_url = getattr(self.server, "live_service_url", None)
            token_file = getattr(self.server, "live_auth_token_file", None)
            if configured_service_url is None or token_file is None:
                self._write_json(404, {"error": "run cancellation is not configured"})
                return
            if self.headers.get("Transfer-Encoding"):
                self._write_json(
                    400,
                    {"error": "run cancellation body must be an empty JSON object"},
                )
                return
            content_lengths = self.headers.get_all("Content-Length", [])
            if len(content_lengths) != 1:
                self._write_json(
                    400,
                    {"error": "run cancellation body must be an empty JSON object"},
                )
                return
            try:
                content_length = int(content_lengths[0])
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self._write_json(
                    400,
                    {"error": "run cancellation body must be an empty JSON object"},
                )
                return
            if content_length > _LIVE_CANCEL_MAX_REQUEST_BYTES:
                self._write_json(413, {"error": "run cancellation body is too large"})
                return
            body = self.rfile.read(content_length)
            if len(body) != content_length:
                self._write_json(
                    400,
                    {"error": "run cancellation body must be an empty JSON object"},
                )
                return
            try:
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if payload != {}:
                self._write_json(
                    400,
                    {"error": "run cancellation body must be an empty JSON object"},
                )
                return
            try:
                result = post_run_cancel(configured_service_url, token_file, run_id)
            except ServiceActionError as error:
                if error.status_code == 404:
                    self._write_json(404, {"error": "run not found"})
                elif error.status_code == 409:
                    self._write_json(409, {"error": "run cannot be cancelled"})
                else:
                    self._write_json(503, {"error": "run cancellation unavailable"})
                return
            except Exception:
                self._write_json(503, {"error": "run cancellation unavailable"})
                return
            self._write_json(200, result)

        def _write_json(
            self,
            status,
            payload,
            *,
            content_type="application/json",
            content_disposition=None,
        ):
            if isinstance(payload, dict):
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            else:
                body = bytes(payload)
            self.send_response(int(status))
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_disposition:
                self.send_header("Content-Disposition", content_disposition)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

    class NoReverseDns:
        def server_bind(self):
            # HTTPServer normally resolves the bound address back to a name;
            # the UI does not need that lookup to serve loopback requests.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    class SingleUiServer(NoReverseDns, HTTPServer):
        pass

    class ThreadedUiServer(NoReverseDns, ThreadingHTTPServer):
        pass

    handler = partial(QuietHandler, directory=str(root))
    server_class = SingleUiServer if once else ThreadedUiServer
    if host == "::1":
        class IPv6UiServer(server_class):
            address_family = socket.AF_INET6

        server_class = IPv6UiServer
    server = server_class((host, int(port)), handler)
    server.live_service_url = service_url
    server.live_auth_token_file = Path(auth_token_file) if auth_token_file else None
    try:
        if ready_callback:
            ready_callback(server)
        if once:
            server.handle_request()
        else:
            server.serve_forever()
    finally:
        server.server_close()


def _is_safe_live_run_id(value: str) -> bool:
    """Accept only the ASCII run identifiers used by the fixed live route."""

    return bool(
        value.startswith("run_")
        and 5 <= len(value) <= 128
        and all(char.isascii() and (char.isalnum() or char in {"_", "-"}) for char in value)
    )


def _parse_live_workflow_explanation_path(path: str):
    """Accept exactly two safe, encoded Workflow reference components."""

    return _parse_live_workflow_reference_path(path, _WORKFLOW_EXPLANATION_PREFIX)


def _parse_live_schedule_dispatch_page_path(path: str):
    """Accept a schedule id and optional fixed-safe dispatch cursor."""

    if not path.startswith(_LIVE_SCHEDULE_DISPATCH_PAGE_PREFIX):
        return None
    suffix = path[len(_LIVE_SCHEDULE_DISPATCH_PAGE_PREFIX) :]
    parts = suffix.split("/")
    if len(parts) not in {1, 2} or any(not part for part in parts):
        return None
    values = tuple(unquote(part) for part in parts)
    schedule_id = values[0]
    if (
        not schedule_id
        or len(schedule_id) > 128
        or not all(char.isalnum() or char in {"-", "_", "."} for char in schedule_id)
    ):
        return None
    cursor = values[1] if len(values) == 2 else ""
    if cursor and (
        len(cursor) > 512
        or not all(
            char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
            for char in cursor
        )
    ):
        return None
    return schedule_id, cursor


def _parse_live_schedule_dispatch_review_path(path: str):
    """Accept exactly one safe dispatch id for the protected review action."""

    if not path.startswith(_LIVE_SCHEDULE_DISPATCH_REVIEW_PREFIX):
        return None
    suffix = path[len(_LIVE_SCHEDULE_DISPATCH_REVIEW_PREFIX) :]
    if not suffix or "/" in suffix:
        return None
    dispatch_id = unquote(suffix)
    if (
        not dispatch_id
        or len(dispatch_id) > 128
        or not all(char.isalnum() or char in {"-", "_", "."} for char in dispatch_id)
    ):
        return None
    return dispatch_id


def _is_safe_workflow_ref(value, *, allow_empty):
    """Match the service workflow-reference boundary for fixed UI bodies."""

    if not isinstance(value, str) or len(value) > 128:
        return False
    if not allow_empty and not value:
        return False
    return not any(
        ord(char) < 0x20 or ord(char) == 0x7F or char in {"/", "?", "#"}
        for char in value
    )


def _parse_live_workflow_preflight_path(path: str):
    """Accept exactly two safe, encoded Workflow references for preflight."""

    return _parse_live_workflow_reference_path(path, _WORKFLOW_PREFLIGHT_PREFIX)


def _parse_live_workflow_diff_path(path: str):
    """Accept exactly three safe, encoded Workflow diff references."""

    return _parse_live_workflow_reference_path(
        path,
        _WORKFLOW_DIFF_PREFIX,
        component_count=3,
    )


def _parse_live_workflow_reference_path(path: str, prefix: str, *, component_count: int = 2):
    if not path.startswith(prefix):
        return None
    suffix = path[len(prefix) :]
    parts = suffix.split("/")
    if len(parts) != component_count or any(not part for part in parts):
        return None
    values = tuple(unquote(part) for part in parts)
    if any(
        not value
        or len(value) > 128
        or any(
            ord(char) < 0x20
            or ord(char) == 0x7F
            or char in {"/", "?", "#"}
            for char in value
        )
        for value in values
    ):
        return None
    return values


def _parse_live_run_page_cursor(query: str) -> str:
    """Accept one opaque run cursor within the service's 512-character bound."""

    if not query:
        return ""
    try:
        values = parse_qs(query, keep_blank_values=True, strict_parsing=True)
    except ValueError as error:
        raise ValueError("run page query is invalid") from error
    if set(values) != {"cursor"} or len(values["cursor"]) != 1:
        raise ValueError("run page query is invalid")
    cursor = values["cursor"][0]
    if (
        not cursor
        or len(cursor) > 512
        or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for char in cursor)
    ):
        raise ValueError("run page cursor is invalid")
    return cursor


def _parse_live_audit_page_cursor(query: str) -> str:
    """Accept only one opaque cursor for the fixed live audit-page proxy."""

    if not query:
        return ""
    try:
        values = parse_qs(query, keep_blank_values=True, strict_parsing=True)
    except ValueError as error:
        raise ValueError("audit page query is invalid") from error
    if set(values) != {"cursor"} or len(values["cursor"]) != 1:
        raise ValueError("audit page query is invalid")
    cursor = values["cursor"][0]
    if (
        not cursor
        or len(cursor) > 128
        or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for char in cursor)
    ):
        raise ValueError("audit page cursor is invalid")
    return cursor
