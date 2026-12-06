"""Workspace selection and authorization for private API keys and OIDC subjects."""
import json
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import anyio
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.responses import JSONResponse

from .identity import bound_identity
from ..domain.api import WorkspaceRole
from ..service_routes import ENDPOINTS, request_route
from .._json_values import request_json_object
from ..security.safe_io import read_secret_file

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_TRACE = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Grant(ConfigModel):
    actor_id: str
    tenant_id: str
    role: WorkspaceRole

    @field_validator("actor_id", "tenant_id")
    @classmethod
    def identifier(cls, name):
        if not _NAME.fullmatch(name):
            raise ValueError("invalid access identity")
        return name


class Key(Grant):
    token_file: Path


class Workspace(ConfigModel):
    state_dir: Path
    credential_dir: Path
    adapters_file: Path | None = None
    notifications_file: Path | None = None


    def service_config(self, parent, tenant_id):
        namespace = parent.postgres_workspace + "/" + tenant_id if parent.storage == "postgres" else ""
        return replace(parent, state_dir=self.state_dir, credential_dir=self.credential_dir,
                       adapters_file=self.adapters_file, notifications_file=self.notifications_file, access_file=None,
                       postgres_workspace=namespace, backup_parent_dir=None, port=0, lark_tenant_access_token=None)


class OIDC(ConfigModel):
    issuer: str
    audience: str
    jwks_file: Path
    subjects: dict[str, Grant]


class Access(ConfigModel):
    workspaces: dict[str, Workspace] = Field(default_factory=dict)
    keys: list[Key] = Field(default_factory=list, max_length=64)
    oidc: OIDC | None = None

    @model_validator(mode="after")
    def references(self):
        names = set(self.workspaces) | {"default"}
        if "default" in self.workspaces or any(not _NAME.fullmatch(n) for n in names):
            raise ValueError("invalid workspace configuration")
        grants = [*self.keys, *(self.oidc.subjects.values() if self.oidc else ())]
        if any(g.tenant_id not in names for g in grants):
            raise ValueError("unknown access workspace")
        paths = [k.token_file for k in self.keys] + ([self.oidc.jwks_file] if self.oidc else [])
        paths += [path for ws in self.workspaces.values() for path in (ws.state_dir, ws.credential_dir)]
        paths += [p for ws in self.workspaces.values() for p in (ws.adapters_file, ws.notifications_file) if p]
        if any(not p.is_absolute() for p in paths):
            raise ValueError("access configuration paths must be absolute")
        return self


def private_json(path):
    raw = read_secret_file(path, label="service access policy", max_bytes=256 * 1024,
                           oversized_message="service access policy is too large")
    return json.loads(raw, object_pairs_hook=request_json_object)


def load_jwks(path):
    try:
        import jwt
    except ImportError:
        raise ValueError("OIDC verification requires the oidc extra") from None
    try:
        data = private_json(path)
        if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
            raise ValueError("invalid key set")
        return jwt.PyJWKSet.from_dict(data)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, jwt.PyJWTError):
        raise ValueError("OIDC verification keys unavailable") from None


@dataclass
class AccessRegistry:
    keys: list
    config: Access

    @classmethod
    def load(cls, runtime):
        return cls.from_config(runtime.config, runtime.authenticator)

    @classmethod
    def from_config(cls, service_config, authenticator):
        from ..service import FileBearerTokenAuthenticator
        config = Access.model_validate(private_json(service_config.access_file)) if service_config.access_file else Access()
        local = Grant(role="admin", actor_id="local-admin", tenant_id="default")
        keys = [(authenticator, local)]
        keys.extend((FileBearerTokenAuthenticator(k.token_file), k) for k in config.keys)
        paths = [service_config.state_dir.resolve(), service_config.credential_dir.resolve()]
        for workspace in config.workspaces.values():
            for path in (workspace.state_dir.resolve(), workspace.credential_dir.resolve()):
                if any(path == p or path.is_relative_to(p) or p.is_relative_to(path) for p in paths):
                    raise ValueError("workspace directories overlap")
                paths.append(path)
        result = cls(keys, config)
        if config.oidc:
            # Refuse startup if verification was configured without the optional dependency.
            load_jwks(config.oidc.jwks_file)
        return result

    async def identify_request(self, authorization):
        # Concurrent requests presenting one credential share one in-flight
        # private-file/JWKS observation. After it settles the next request
        # verifies the provider again, preserving token rotation and expiry.
        import asyncio
        if not hasattr(self, "_inflight"):
            self._inflight = {}
        task = self._inflight.get(authorization)
        if task is None:
            task = asyncio.create_task(anyio.to_thread.run_sync(self.identify, authorization))
            self._inflight[authorization] = task
            task.add_done_callback(lambda _: self._inflight.pop(authorization, None))
        return await asyncio.shield(task)

    def identify(self, authorization):
        grants = []
        reason = "invalid"
        for provider, grant in self.keys:
            ok, message = provider.authenticate(authorization)
            if ok:
                grants.append(grant)
            elif message == "provider_unavailable" or reason != "provider_unavailable":
                reason = message
        if len(grants) == 1:
            return grants[0], ""
        oidc = self.config.oidc
        if not grants and oidc and authorization.startswith("Bearer ") and len(authorization) < 32768:
            import jwt
            try:
                token = authorization[7:]
                header = jwt.get_unverified_header(token)
                try:
                    keys = load_jwks(oidc.jwks_file)
                except ValueError:
                    return None, "provider_unavailable"
                key = keys[header["kid"]]
                claims = jwt.decode(token, key, algorithms=["RS256"], issuer=oidc.issuer, audience=oidc.audience,
                                    options={"require": ["iss", "sub", "exp", "aud"]})
                return oidc.subjects.get(claims["sub"]), "invalid"
            except (ValueError, KeyError, TypeError, jwt.PyJWTError):
                pass
        return None, reason


# A read-only authoring resource may use POST to carry a draft or an input document.
_AUTHORING_READS = {"workflow_preflight", "workflow_release_preflight", "workflow_release_target_review",
                    "graph_export", "graph_import", "workflow_validation", "draft_input_preflight", "skill_compile"}
_ROLE_OPERATIONS = {
    "viewer": _AUTHORING_READS,
    "approver": _AUTHORING_READS | {"run_resume", "submit_resume"},
    "operator": _AUTHORING_READS | {"workflow_trigger", "submit_trigger", "submit_signal", "submit_checkpoint",
                                    "run_cancel", "recurring_schedule_enable", "recurring_schedule_disable"},
}
_ROLE_ROUTES = {role: tuple((ENDPOINTS[name].method, ENDPOINTS[name].pattern) for name in names)
                for role, names in _ROLE_OPERATIONS.items()}


def permitted(grant, method, path):
    if grant.role == "admin" or method in ("GET", "HEAD"):
        return True
    return any(verb == method and pattern.fullmatch(path) for verb, pattern in _ROLE_ROUTES.get(grant.role, ()))


@asynccontextmanager
async def request_identity(scope):
    """Select the workspace before its telemetry and handlers receive the request."""
    app = scope["app"]
    path = scope["path"]
    if path in ("/healthz", "/readyz", "/openapi.json") or path.startswith(("/web/", "/examples/")):
        yield None
        return
    if app.state.runtime.rejects_during_drain(scope["method"], request_route(scope)[0]):
        yield JSONResponse({"error": "service is draining"}, 503, headers={"Retry-After": "1"})
        return
    headers = scope["headers"]
    authorization = [value.decode("latin-1") for name, value in headers if name == b"authorization"]
    grant, reason = await app.state.access.identify_request(authorization[0] if len(authorization) == 1 else "")
    scope["authentication"] = (grant is not None, reason)
    if grant is None:
        # Resource authentication owns the versioned failure response and ingress audit.
        yield None
        return
    scope["tenant_runtime"], scope["workers"] = app.state.workspaces[grant.tenant_id]
    scope["grant"] = grant
    if not permitted(grant, scope["method"], path):
        yield JSONResponse({"error": "permission denied"}, 403)
        return
    trace = next((value.decode("latin-1") for name, value in headers if name == b"traceparent"), "")
    match = _TRACE.fullmatch(trace)
    trace_id = match[1] if match and int(match[1], 16) and int(match[2], 16) else secrets.token_hex(16)
    with bound_identity(tenant_id=grant.tenant_id, actor_id=grant.actor_id, trace_id=trace_id):
        yield None
