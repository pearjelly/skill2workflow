"""Wire contract for the self-hosted service configuration."""
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, ValidationError, field_validator, model_validator
from typing_extensions import TypeAliasType

from .api import APIModel
from ..connectors import MAX_HTTP_ALLOWED_ORIGINS, normalize_http_allowed_origins
from ..credentials import validate_lark_tenant_access_token_config


def absolute(value):
    if "\x00" in value or not Path(value).is_absolute():
        raise ValueError("expected an absolute path")
    return value


Absolute = Annotated[str, Field(min_length=1), AfterValidator(absolute)]
Handle = TypeAliasType("credentialHandle", Annotated[str, Field(
    min_length=1, max_length=128, pattern="^[A-Za-z]", json_schema_extra={"not": {"pattern": "[^A-Za-z0-9_.-]"}})])
POSTGRES_FIELDS = ("postgres_dsn_file", "postgres_workspace")


class Listener(APIModel):
    host: Literal["127.0.0.1", "::1", "localhost"]
    port: Annotated[int, Field(ge=0, le=65535)]


class Database(APIModel):
    model_config = ConfigDict(json_schema_extra={"allOf": [{
        "if": {"properties": {"storage": {"const": "postgres"}}},
        "then": {"required": list(POSTGRES_FIELDS)},
        "else": {"not": {"anyOf": [{"required": [key]} for key in POSTGRES_FIELDS]}},
    }]})
    state_dir: Absolute
    storage: Literal["sqlite", "postgres"]
    backup_parent_dir: Absolute = Field(default_factory=str)
    adapters_file: Absolute = Field(default_factory=str)
    notifications_file: Absolute = Field(default_factory=str)
    postgres_dsn_file: Absolute = Field(default_factory=str)
    postgres_workspace: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")] = Field(default_factory=str)
    http_allowed_origins: Annotated[list[Annotated[str, Field(min_length=1)]],
                                    Field(min_length=1, max_length=MAX_HTTP_ALLOWED_ORIGINS,
                                          json_schema_extra={"uniqueItems": True})] = Field(default_factory=list)
    worker_concurrency: Annotated[int, Field(ge=1, le=256)] = 128
    recurring_dispatch_enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def storage_fields(cls, data):
        if isinstance(data, dict):
            fields = set(POSTGRES_FIELDS).intersection(data)
            if data.get("storage") == "postgres" and len(fields) != len(POSTGRES_FIELDS):
                raise ValueError("PostgreSQL storage requires postgres_dsn_file and postgres_workspace")
            if data.get("storage") == "sqlite" and fields:
                raise ValueError("PostgreSQL settings require PostgreSQL storage")
        return data

    @field_validator("http_allowed_origins")
    @classmethod
    def origins(cls, values):
        return list(normalize_http_allowed_origins(values))


class Ingress(APIModel):
    provider: Literal["bearer_token_file"]
    token_file: Absolute
    access_file: Absolute = Field(default_factory=str)


class LarkTenantToken(APIModel):
    handle: Handle
    app_id: Annotated[str, Field(min_length=1, max_length=256, json_schema_extra={"not": {"pattern": "[\\r\\n\\u0000]"}})]
    app_secret_handle: Handle

    @model_validator(mode="after")
    def references(self):
        validate_lark_tenant_access_token_config(**self.model_dump())
        return self


class Credentials(APIModel):
    provider: Literal["directory"]
    directory: Absolute
    lark_tenant_access_token: LarkTenantToken | None = None


class ServiceDocument(APIModel):
    schema_version: Literal["skill2workflow-service-0.2.0"]
    service: Listener
    runtime: Database
    auth: Ingress
    credentials: Credentials

    @classmethod
    def read(cls, payload):
        try:
            return cls.model_validate(payload)
        except ValidationError as error:
            issue = error.errors(include_input=False, include_url=False)[0]
            path = issue["loc"][:2]
            if path[:1] == ("runtime",) and len(path) == 1 and issue["type"] == "value_error":
                raise ValueError(str(issue["ctx"]["error"])) from None
            fixed = {("runtime", "recurring_dispatch_enabled"): "service runtime.recurring_dispatch_enabled must be a boolean",
                     ("credentials", "lark_tenant_access_token"): "service credentials.lark_tenant_access_token is invalid",
                     ("service", "host"): "service host must be an explicit loopback address behind the external TLS boundary",
                     ("service", "port"): "service port must be an integer from 0 through 65535",
                     ("runtime", "worker_concurrency"): "runtime.worker_concurrency must be an integer from 1 through 256",
                     ("runtime", "storage"): "service runtime.storage must be sqlite or postgres",
                     ("runtime", "http_allowed_origins"): "service runtime.http_allowed_origins must contain valid, distinct HTTP origins"}
            if path in fixed:
                raise ValueError(fixed[path]) from None
            # Unknown field names and submitted values can contain credentials.
            if len(path) == 2 and path[0] in cls.model_fields:
                section = cls.model_fields[path[0]].annotation
                if path[1] in getattr(section, "model_fields", {}):
                    raise ValueError(f"invalid service config field {path[0]}.{path[1]}") from None
            raise ValueError("invalid service config: check schema_version and the declared service, runtime, auth and credentials fields") from None
