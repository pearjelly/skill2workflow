"""Publish the typed Workflow DSL with the versioned conditional JSON grammar."""
from ..input_schema import INPUT_KEYWORD_GROUPS, INPUT_SCHEMA_MAX_ENUM_ITEMS, INPUT_SCHEMA_MAX_PROPERTIES
from .dsl import model_for
from .node_types import workflow_node_types


def ref(name):
    return {"$ref": f"#/$defs/{name}"}


def required_field(name, schema):
    return {"required": [name], "properties": {name: schema}}


def shape(**properties):
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def has_any(names):
    return {"anyOf": [{"required": [name]} for name in names]}


def node_rules(version):
    transitions = ["on_success", "on_failure", "on_fallback"]
    terminal = {"enum": ["end", "failure"]}
    def when_type(condition, then):
        return {"if": required_field("type", condition), "then": then}

    rules = [
        when_type({"not": {"enum": ["end", "failure", "decision"]}}, {"required": ["on_success"]}),
        when_type(terminal, {"not": has_any(transitions)}),
        when_type({"const": "human_gate"}, {"required": ["on_failure"]}),
        when_type({"const": "tool_call"}, {"required": ["connector"]}),
        {"if": {"required": ["on_fallback"]}, "then": {"properties": {"type": {"const": "tool_call"}}}},
        {"if": required_field("connector", required_field("id", {"const": "http_assert"})),
         "then": {"properties": {"type": {"const": "tool_call"}}}},
    ]
    if version != "0.1.0":
        instruction = {"type": "object", "required": ["kind", "instruction"], "properties": {
            "kind": {"const": "agent_instruction"}, "instruction": {"type": "string", "minLength": 1}}}
        rules += [
            when_type({"const": "decision"}, {"required": ["branches", "default"], "not": has_any(transitions + ["connector"])}),
            {"if": required_field("connector", required_field("kind", {"const": "agent"})),
             "then": {"required": ["action", "output_schema"], "properties": {
                 "type": {"const": "tool_call"}, "action": instruction,
                 "requires": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True}}}},
        ]
    return rules


def input_definitions():
    nested = ref("input_schema_node")
    common = {
        "properties": {"type": "object", "additionalProperties": nested, "maxProperties": INPUT_SCHEMA_MAX_PROPERTIES,
                       "propertyNames": {"minLength": 1, "maxLength": 128}},
        "required": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "additionalProperties": {"type": "boolean"},
        "enum": {"type": "array", "minItems": 1, "maxItems": INPUT_SCHEMA_MAX_ENUM_ITEMS},
    }
    root = {"type": "object", "additionalProperties": False, "required": ["type"],
            "properties": {"type": {"const": "object"}, **common}}
    child = {**root, "properties": {
        **common, "type": {"enum": [kind for kinds, _ in INPUT_KEYWORD_GROUPS for kind in kinds]},
        "items": nested, "minLength": {"type": "integer", "minimum": 0},
        "maxLength": {"type": "integer", "minimum": 0, "maximum": 1048576},
        "minimum": {"type": "number"}, "maximum": {"type": "number"}},
        "allOf": [{"if": has_any(keywords), "then": {"properties": {"type": {"enum": list(kinds)}}}}
                  for kinds, keywords in INPUT_KEYWORD_GROUPS if keywords]}
    return {"input_schema": root, "input_schema_node": child}


def condition_schema(extended):
    path = {"type": "string", "maxLength": 1024, "pattern": "^(/input(?:/.*)?|/nodes/[^/]+/output(?:/.*)?)$",
            "not": {"pattern": "~(?![01])"}}
    scalar = {"type": ["string", "number", "boolean", "null"]}
    operands = {"equals": scalar, "in": {"type": "array", "minItems": 1, "items": scalar},
                "exists": {"type": "boolean"}, "gt": {"type": "number"}, "lt": {"type": "number"}}
    if extended:
        operands.update(contains=scalar, matches={"type": "string", "minLength": 1, "maxLength": 256},
                        len={"type": "integer", "minimum": 0})
    variants = [shape(**{"path": path, operator: operand}) for operator, operand in operands.items()]
    if extended:
        child = ref("decision_condition")
        variants.append(shape(**{"not": child}))
        variants.extend(shape(**{op: {"type": "array", "minItems": 1, "maxItems": 63, "items": child}})
                        for op in ("and", "or"))
    return {"oneOf": variants}


def share_node_fields(definitions):
    """Factor identical inherited Pydantic fields into a local standalone definition."""
    variants = [definitions[item["$ref"].split("/")[-1]] for item in definitions["node"]["oneOf"]]
    common = {key: value for key, value in variants[0]["properties"].items()
              if all(variant["properties"].get(key) == value for variant in variants[1:])}
    required = [key for key in common if all(key in variant["required"] for variant in variants)]
    definitions["node_fields"] = {"type": "object", "properties": common, "required": required}
    for variant in variants:
        variant["allOf"] = [ref("node_fields"), *variant.get("allOf", ())]
        variant["properties"] = {key: value for key, value in variant["properties"].items() if key not in common}
        variant["required"] = [key for key in variant["required"] if key not in required]


def workflow_schema(version):
    schema = model_for(version).model_json_schema(by_alias=True)
    defs = schema.pop("$defs")
    aliases = {"Node": "node", "Metadata": "workflow_metadata", "Edge": "edge", "Connector": "connector_binding",
               "Request": "connector_request", "Guard": "guard", "RetryPolicy": "retry_policy", "Policy": "policies",
               "DecisionBranch": "decision_branch"}
    def rename(item):
        if isinstance(item, list):
            return [rename(x) for x in item]
        if isinstance(item, dict):
            return {key: rename(value) for key, value in item.items()}
        if isinstance(item, str) and item.startswith("#/$defs/"):
            name = item.split("/")[-1]
            return ref(aliases.get(name, name))["$ref"]
        return item

    schema = rename(schema)
    defs = {aliases.get(name, name): rename(value) for name, value in defs.items()}
    defs.update(input_definitions())
    schema["properties"]["input_schema"] = ref("input_schema")
    # Preserve the published inline JSON pointers into assertion and mapping fields.
    connector = defs["connector_binding"]
    connector["properties"]["assertions"]["items"] = defs.pop("Assertion")
    defs["connector_request"]["properties"]["input_mapping"]["items"] = defs.pop("InputMapping")
    connector["allOf"] = [
        {"if": required_field("id", {"enum": ["http", "http_assert"]}), "then": {"required": ["request"]}},
        {"if": required_field("id", {"const": "http_assert"}), "then": {"required": ["assertions"], "properties": {
            "request": {"not": {"required": ["body"]}, "properties": {"method": {"const": "GET"},
                        "response_mode": {"const": "full"}, "input_mapping": {"items": {"properties": {
                            "to": {"pattern": "^/query/[^/]+$"}}}}}}}}},
    ]
    if version == "0.3.0":
        defs["node"] = schema["properties"]["nodes"]["items"]
        schema["properties"]["nodes"]["items"] = ref("node")
        defs["ToolNode"]["properties"]["output_schema"] = ref("input_schema")
        defs["HumanGateNode"]["properties"]["form_schema"] = ref("input_schema")
        share_node_fields(defs)
    elif version == "0.1.0":
        defs["node"]["properties"]["type"]["enum"] = workflow_node_types()[version]
    else:
        defs["node"]["properties"].update(branches={"type": "array", "minItems": 1, "items": ref("decision_branch")},
                                         default={"type": "string", "minLength": 1}, output_schema=ref("input_schema"))
    if version != "0.1.0":
        defs["decision_condition"] = condition_schema(version == "0.3.0")
        defs["decision_branch"] = shape(when=ref("decision_condition"), to={"type": "string", "minLength": 1})
    defs["node"]["allOf"] = node_rules(version)
    return {**schema, "title": "skill2workflow Workflow DSL", "$defs": defs, "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"https://skill2workflow.dev/schemas/workflow-{version}.json"}
