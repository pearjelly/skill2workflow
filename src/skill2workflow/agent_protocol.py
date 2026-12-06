"""Provider-independent Agent data handoff and structured output contracts."""

import copy

from .domain.expr import valid_data_pointer
from .domain.pointers import from_tokens, tokens
from .input_schema import validate_input_schema_contract

AGENT_PROTOCOL_VERSION = "skill2workflow-agent-0.1.0"
MCP_PROTOCOL = "mcp"


_AGENT_FIELDS = {"connector", "instruction", "requires", "output_schema"}
_MCP_FIELDS = ("tool", "arguments", "argument_paths", "approval_gate")
_ALLOWED_FIELDS = _AGENT_FIELDS.union(_MCP_FIELDS)


def _step_reference(ref):
    return (type(ref) is int and ref > 0) or (isinstance(ref, str) and ref.strip())


def skill_agent_config(config):
    if (not isinstance(config, dict)
            or not _AGENT_FIELDS <= config.keys() <= _ALLOWED_FIELDS
            or not isinstance(config["connector"], str) or not config["connector"].strip()
            or config["connector"] in {"http", "http_assert", "manual"}
            or not isinstance(config["instruction"], str) or not config["instruction"].strip()
            or not isinstance(config["requires"], list)
            or any(not _step_reference(ref) for ref in config["requires"])
            or validate_input_schema_contract(config["output_schema"])):
        raise ValueError("Invalid Skill step annotation")
    if config.keys() != _AGENT_FIELDS:
        tool = config.get("tool")
        arguments = config.get("arguments", {})
        paths = config.get("argument_paths", {})
        if (not isinstance(tool, str) or not tool.strip() or len(tool) > 128
                or not isinstance(arguments, dict) or not isinstance(paths, dict)
                or arguments.keys() & paths.keys()
                or not all(valid_data_pointer(path) for path in paths.values())
                or ("approval_gate" in config and not _step_reference(config["approval_gate"]))):
            raise ValueError("Invalid Skill step annotation")
    return copy.deepcopy(config)


def compile_agent_binding(node, config, resolve, gates):
    """Resolve Skill references while retaining the Agent's explicit data boundary."""
    node["requires"] = [resolve(ref) for ref in config["requires"]]
    if "tool" not in config:
        return False
    binding = node["connector"]
    binding["protocol"] = MCP_PROTOCOL
    for field in _MCP_FIELDS:
        if field in config:
            binding[field] = copy.deepcopy(config[field])
    if "approval_gate" in binding:
        gate = resolve(binding["approval_gate"])
        if gate not in gates:
            raise ValueError("Invalid Skill step reference")
        binding["approval_gate"] = gate
    for name, path in binding.get("argument_paths", {}).items():
        if path.startswith("/nodes/"):
            parts = tokens(path)
            parts[1] = resolve(parts[1])
            if parts[1] not in node["requires"]:
                raise ValueError("Invalid Skill step reference")
            resolved = from_tokens(parts)
            if not valid_data_pointer(resolved):
                raise ValueError("Invalid Skill step annotation")
            binding["argument_paths"][name] = resolved
    return True


def agent_node_errors(node, index, schema_version):
    errors = []
    def error(code, message, field):
        errors.append({"code": code, "message": message, "path": ["nodes", index, field], "severity": "error"})
    if schema_version not in ("0.2.0", "0.3.0"):
        error("agent_schema_version", "agent connectors require Workflow DSL 0.2.0", "connector")
    binding = node.get("connector")
    if isinstance(binding, dict) and binding.get("protocol") == MCP_PROTOCOL:
        if schema_version != "0.3.0":
            error("agent_mcp_schema_version", "explicit MCP connectors require Workflow DSL 0.3.0", "connector")
        tool = binding.get("tool")
        if not isinstance(tool, str) or not tool.strip() or len(tool) > 128:
            error("agent_mcp_tool_invalid", "explicit MCP connectors require a tool name", "connector")
    if node.get("type") != "tool_call":
        error("agent_node_type", "agent connectors require a tool_call node", "type")
    action = node.get("action")
    if (not isinstance(action, dict) or action.get("kind") != "agent_instruction"
            or not isinstance(action.get("instruction"), str) or not action["instruction"].strip()):
        error("agent_instruction_missing", "agent requires an instruction", "action")
    requires = node.get("requires", [])
    if (not isinstance(requires, list) or any(not isinstance(value, str) or not value for value in requires)
            or (isinstance(requires, list) and all(isinstance(value, str) for value in requires) and len(set(requires)) != len(requires))):
        error("agent_requires_invalid", "agent requires must contain unique node ids", "requires")
    errors.extend(validate_input_schema_contract(node.get("output_schema"), ["nodes", index, "output_schema"]))
    return errors


def agent_request(node, context):
    """Expose only trigger input and declared successful output dependencies."""
    context = context if isinstance(context, dict) else {}
    available = context.get("nodes", {})
    selected = {}
    for dependency in node.get("requires", []):
        if dependency not in available or not isinstance(available[dependency], dict) or "output" not in available[dependency]:
            raise ValueError("agent required output is unavailable")
        selected[dependency] = {"output": copy.deepcopy(available[dependency]["output"])}
    return {"instruction": node["action"]["instruction"], "context": {
        "input": copy.deepcopy(context.get("input", {})), "nodes": selected,
    }}
