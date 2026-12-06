"""Local credential provider boundary."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import threading
import time
from pathlib import Path
from typing import Dict
import urllib.request

from .adapters.http import request_bytes
from .security.safe_io import read_secret_file

MAX_AUTH_TOKEN_BYTES = 16 * 1024
MAX_DIRECTORY_CREDENTIAL_BYTES = 64 * 1024
MAX_CREDENTIAL_FILE_BYTES = 2 * 1024 * 1024
LARK_TENANT_ACCESS_TOKEN_URL = (
    "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
)
LARK_TENANT_ACCESS_TOKEN_TIMEOUT_SECONDS = 5.0
_CREDENTIAL_HANDLE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}\Z")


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


class CredentialResolutionError(Exception):
    """Raised when a credential handle cannot be resolved."""


def _require_credential_handle(value: object, label: str) -> str:
    if not isinstance(value, str) or not _CREDENTIAL_HANDLE.fullmatch(value):
        raise ValueError(f"{label} is invalid")
    return value


class StaticCredentialProvider:
    """Resolve credential handles from an in-memory mapping."""

    def __init__(self, credentials: Dict[str, str]):
        self._credentials = _validate_credentials(credentials)

    def resolve(self, handle: str) -> str:
        handle = str(handle or "")
        if handle not in self._credentials:
            raise CredentialResolutionError(f"credential handle not found: {handle}")
        return self._credentials[handle]


class DirectoryCredentialProvider:
    """Resolve credential handles from separately mounted files on every use."""

    _HANDLE = _CREDENTIAL_HANDLE

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        if not self.directory.is_absolute():
            raise ValueError("credential directory must be an absolute path")
        if not self.is_ready():
            raise ValueError(
                "credential directory must be a private non-symlink directory"
            )

    def is_ready(self) -> bool:
        try:
            details = self.directory.lstat()
        except OSError:
            return False
        return bool(
            stat.S_ISDIR(details.st_mode)
            and not stat.S_ISLNK(details.st_mode)
            and not (stat.S_IMODE(details.st_mode) & 0o077)
        )

    def resolve(self, handle: str) -> str:
        handle_text = str(handle or "")
        if not self._HANDLE.fullmatch(handle_text):
            raise CredentialResolutionError(f"credential handle is invalid: {handle_text}")
        try:
            value = _read_directory_credential(self.directory, handle_text)
        except (OSError, UnicodeDecodeError, ValueError):
            raise CredentialResolutionError(
                f"credential handle not found: {handle_text}"
            ) from None
        if value.endswith("\r\n"):
            value = value[:-2]
        elif value.endswith("\n"):
            value = value[:-1]
        if not value:
            raise CredentialResolutionError(
                f"credential handle not found: {handle_text}"
            )
        return value


class LarkTenantAccessTokenCredentialProvider:
    """Derive one approved Feishu token without retaining provider credentials.

    The source provider remains responsible for secure private App Secret
    reads.  This narrow wrapper reserves its source handle and exposes only
    the configured public target handle to connector execution.
    """

    def __init__(
        self,
        source_provider,
        *,
        handle: str,
        app_id: str,
        app_secret_handle: str,
        token_transport=None,
    ):
        self.source_provider = source_provider
        configuration = validate_lark_tenant_access_token_config(
            handle=handle,
            app_id=app_id,
            app_secret_handle=app_secret_handle,
        )
        self.handle = configuration["handle"]
        self.app_id = configuration["app_id"]
        self.app_secret_handle = configuration["app_secret_handle"]
        self.token_transport = token_transport
        self._lock = threading.Lock()
        self._cached_token = ""
        self._source_digest = b""
        self._expires_at = 0.0

    def is_ready(self) -> bool:
        checker = getattr(self.source_provider, "is_ready", None)
        return bool(checker()) if callable(checker) else True

    def resolve(self, handle: str) -> str:
        requested_handle = str(handle or "")
        if requested_handle == self.app_secret_handle:
            raise CredentialResolutionError(
                f"credential handle not found: {requested_handle}"
            )
        if requested_handle != self.handle:
            return self.source_provider.resolve(requested_handle)
        try:
            with self._lock:
                app_secret = self.source_provider.resolve(self.app_secret_handle)
                digest = hashlib.sha256(app_secret.encode()).digest()
                now = time.monotonic()
                if self._source_digest == digest and now < self._expires_at:
                    return self._cached_token
                self._cached_token = ""
                self._expires_at = 0.0
                token, lifetime = _issue_lark_tenant_access_token(
                    self.app_id, app_secret, token_transport=self.token_transport,
                )
                if lifetime > 5:
                    self._cached_token = token
                    self._source_digest = digest
                    self._expires_at = now + min(60, lifetime - 5)
                return token
        except (CredentialResolutionError, OSError, UnicodeDecodeError, ValueError):
            raise CredentialResolutionError(
                f"credential handle not found: {requested_handle}"
            ) from None


def validate_lark_tenant_access_token_config(
    *, handle: object, app_id: object, app_secret_handle: object
) -> Dict[str, str]:
    """Validate the non-secret static part of the narrow Feishu provider."""

    target = _require_credential_handle(handle, "lark tenant token handle")
    source = _require_credential_handle(
        app_secret_handle,
        "lark tenant token app_secret_handle",
    )
    if target == source:
        raise ValueError("lark tenant token handle and app_secret_handle must differ")
    if not isinstance(app_id, str) or not app_id or len(app_id.encode("utf-8")) > 256:
        raise ValueError("lark tenant token app_id is invalid")
    if "\r" in app_id or "\n" in app_id or "\x00" in app_id:
        raise ValueError("lark tenant token app_id is invalid")
    return {"handle": target, "app_id": app_id, "app_secret_handle": source}


def _issue_lark_tenant_access_token(
    app_id: str,
    app_secret: str,
    *,
    token_transport=None,
) -> tuple[str, int]:
    """Exchange private App credentials directly for one in-memory token."""

    from .connectors import ConnectorCancelled

    payload = json.dumps(
        {"app_id": app_id, "app_secret": app_secret},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    try:
        if token_transport is None:
            status, _, raw = request_bytes("POST", LARK_TENANT_ACCESS_TOKEN_URL, {**headers, "Accept-Encoding": "identity"}, payload,
                                           LARK_TENANT_ACCESS_TOKEN_TIMEOUT_SECONDS, MAX_DIRECTORY_CREDENTIAL_BYTES)
            if not 200 <= status < 300:
                raise ValueError("unexpected token response status")
        else:
            request = urllib.request.Request(LARK_TENANT_ACCESS_TOKEN_URL, data=payload, headers=headers, method="POST")
            response = token_transport(request, LARK_TENANT_ACCESS_TOKEN_TIMEOUT_SECONDS)
            try:
                raw = response.read(MAX_DIRECTORY_CREDENTIAL_BYTES + 1)
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
    except ConnectorCancelled:
        raise
    except Exception:
        raise ValueError("lark tenant token exchange failed") from None
    if not isinstance(raw, bytes) or len(raw) > MAX_DIRECTORY_CREDENTIAL_BYTES:
        raise ValueError("lark tenant token exchange failed")
    try:
        decoded = json.loads(raw.decode("utf-8"))
        token = decoded.get("tenant_access_token")
    except (AttributeError, TypeError, UnicodeDecodeError, ValueError):
        raise ValueError("lark tenant token exchange failed") from None
    if (
        not isinstance(decoded, dict)
        or type(decoded.get("code")) is not int
        or decoded.get("code") != 0
        or not isinstance(token, str)
        or not token
    ):
        raise ValueError("lark tenant token exchange failed")
    lifetime = decoded.get("expire")
    return token, lifetime if type(lifetime) is int else 0


def _read_directory_credential(directory: Path, handle: str) -> str:
    return read_secret_file(
        directory / handle,
        label="credential file",
        max_bytes=MAX_DIRECTORY_CREDENTIAL_BYTES,
        oversized_message="credential file exceeds size limit",
        private_parent=True,
    ).decode("utf-8")


def load_credential_file(path: Path) -> StaticCredentialProvider:
    """Load local credentials from a JSON file."""

    raw = _read_credential_file_payload(path)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("credential file is unavailable") from error
    if not isinstance(payload, dict):
        raise ValueError("credential file must be a JSON object")
    credentials = payload.get("credentials", {})
    if not isinstance(credentials, dict):
        raise ValueError("credentials must be an object")
    return StaticCredentialProvider(credentials)


def _read_credential_file_payload(path: Path) -> bytes:
    """Read one bounded local credential map without following path races."""

    return read_secret_file(
        path,
        label="credential file",
        max_bytes=MAX_CREDENTIAL_FILE_BYTES,
        oversized_message=f"credential file exceeds {MAX_CREDENTIAL_FILE_BYTES} bytes",
        owner_only=False,
    )


def _validate_credentials(credentials: Dict[str, str]) -> Dict[str, str]:
    if not isinstance(credentials, dict):
        raise ValueError("credentials must be an object")

    normalized: Dict[str, str] = {}
    for handle, value in credentials.items():
        handle_text = str(handle)
        if not handle_text:
            raise ValueError("credential handles must be non-empty strings")
        if not isinstance(value, str):
            raise ValueError("credential values must be strings")
        normalized[handle_text] = value
    return normalized
