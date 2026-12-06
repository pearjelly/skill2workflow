"""Operator-configured model and MCP endpoints, with per-invocation budgets."""
import json
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .http import request_bytes
from .._json_values import load_bounded_json
from ..agent_protocol import agent_request
from ..connectors import ConnectorExecutionError, _validate_http_destination
from ..input_schema import validate_trigger_input

_NAME = Annotated[str, Field(min_length=1, max_length=128)]
_LIMIT = 1024 * 1024


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: Literal["openai", "anthropic", "openai_compatible", "mcp_http", "mcp_stdio"]
    endpoint: str = ""
    model: str = ""
    credential_handle: str = ""
    max_input_tokens: Annotated[int, Field(gt=0, le=2000000)] = 65536
    max_output_tokens: Annotated[int, Field(gt=0, le=131072)] = 4096
    # Rates in micro-USD per million tokens. Both are operator-supplied.
    input_rate: Annotated[int, Field(ge=0)] = 0
    output_rate: Annotated[int, Field(ge=0)] = 0
    max_cost_microusd: Annotated[int, Field(ge=0)] | None = None
    timeout_ms: Annotated[int, Field(gt=0, le=300000)] = 30000
    tools: dict[_NAME, Literal["read", "side_effect"]] = Field(default_factory=dict)
    command: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check(self):
        if self.provider == "mcp_stdio":
            from pathlib import Path
            if not self.command or not Path(self.command[0]).is_absolute() or self.endpoint:
                raise ValueError("stdio requires an absolute executable")
        else:
            u = urlsplit(self.endpoint)
            if u.username or u.password or u.fragment or u.query or not u.hostname or not (
                    u.scheme == "https" or u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")):
                raise ValueError("adapter endpoint requires HTTPS or explicit loopback HTTP")
            if self.command:
                raise ValueError("HTTP profiles cannot specify a command")
        if self.provider.startswith("mcp_"):
            if not self.tools:
                raise ValueError("MCP profiles require an explicit tool allowlist")
        elif not self.model or not self.credential_handle:
            raise ValueError("model profiles require model and credential_handle")
        if self.max_cost_microusd is not None and (self.input_rate <= 0 or self.output_rate <= 0):
            raise ValueError("cost limits require both token rates")
        return self

    def cost(self, input_tokens, output_tokens):
        return (input_tokens * self.input_rate + output_tokens * self.output_rate + 999999) // 1000000


def load_profiles(path):
    from ..security.safe_io import read_secret_file
    data = load_bounded_json(read_secret_file(path, label="adapter profiles", max_bytes=262144,
                                       oversized_message="adapter profiles exceed limit"))
    if not isinstance(data, dict) or len(data) > 64:
        raise ValueError("invalid adapter profiles")
    return data


def structured_model(profile, instruction, context, schema, credentials):
    text = json.dumps(context, ensure_ascii=False, allow_nan=False)
    anth = profile.provider == "anthropic"
    schema_format = {"type": "json_schema", "schema": schema}
    messages = [{"role": "user", "content": text}]
    payload = {"model": profile.model, "messages": messages}
    if anth:
        payload.update(system=instruction, max_tokens=profile.max_output_tokens, output_config={"format": schema_format})
    else:
        messages.insert(0, {"role": "system", "content": instruction})
        payload.update(max_completion_tokens=profile.max_output_tokens,
                       response_format={"type": "json_schema", "json_schema": {"name": "result", "strict": True, "schema": schema}})
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    # Use UTF-8 byte length plus a framing allowance as a conservative admission bound.
    estimated = len(encoded) + 64
    if (estimated > profile.max_input_tokens or
            profile.max_cost_microusd is not None and profile.cost(estimated, profile.max_output_tokens) > profile.max_cost_microusd):
        raise ConnectorExecutionError("model request exceeds configured budget")
    if credentials is None:
        raise ConnectorExecutionError("model credential unavailable")
    try:
        key = credentials.resolve(profile.credential_handle)
        headers = {"Content-Type": "application/json"}
        if anth:
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        else:
            headers["Authorization"] = "Bearer " + key
        code, _, body = request_bytes("POST", profile.endpoint, headers, encoded, profile.timeout_ms / 1000, _LIMIT)
        if not 200 <= code < 300:
            raise ValueError()
        response = load_bounded_json(body)
        usage = response["usage"]
        if anth:
            if response["stop_reason"] != "end_turn" or len(response["content"]) != 1 or response["content"][0]["type"] != "text":
                raise ValueError()
            output = response["content"][0]["text"]
            sent, used = usage["input_tokens"], usage["output_tokens"]
        else:
            choice, = response["choices"]
            if choice["finish_reason"] != "stop" or choice["message"].get("tool_calls") or choice["message"].get("refusal"):
                raise ValueError()
            output = choice["message"]["content"]
            sent, used = usage["prompt_tokens"], usage["completion_tokens"]
        if type(sent) is not int or type(used) is not int or not 0 <= sent <= profile.max_input_tokens or not 0 <= used <= profile.max_output_tokens:
            raise ValueError()
        cost = profile.cost(sent, used)
        if profile.max_cost_microusd is not None and cost > profile.max_cost_microusd:
            raise ValueError()
        return load_bounded_json(output), {"input_tokens": sent, "output_tokens": used,
                                                                         "cost_microusd": cost}
    except ConnectorExecutionError:
        raise
    except Exception:
        raise ConnectorExecutionError("model request failed or returned an invalid completion") from None


def execute(profile, node, credentials, context, allowed_origins):
    binding = node["connector"]
    if binding.get("kind") != "agent" or node.get("type") != "tool_call":
        raise ConnectorExecutionError("native adapters require an Agent tool_call")
    if profile.endpoint:
        _validate_http_destination(profile.endpoint, allowed_origins)
    try:
        request = agent_request(node, context)
        schema = node["output_schema"]
        if profile.provider.startswith("mcp_"):
            from .mcp import call_tool
            output = call_tool(profile, node, request["context"], context, credentials)
            usage = {}
        else:
            output, usage = structured_model(profile, request["instruction"], request["context"], schema, credentials)
        validate_trigger_input(schema, output)
        return {"status": "completed", "connector": {"id": binding["id"], "kind": "agent"},
                "output": output, "usage": usage, "agent_output_validated": True}
    except ConnectorExecutionError:
        raise
    except Exception:
        raise ConnectorExecutionError("native adapter returned an invalid result") from None
