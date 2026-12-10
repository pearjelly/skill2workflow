"""Bounded declarative predicates over persisted input and node outputs."""
import math
import re
from functools import lru_cache

from .graph import declared_routes, is_route_label
from .pointers import lookup as json_pointer_value, MISSING, tokens
from ..http_assertions import json_scalar_equal


def valid_data_pointer(path):
    if not isinstance(path, str):
        return False
    if len(path.encode("utf-8")) > 1024 or path.count("/") > 32 or re.search(r"~(?![01])", path):
        return False
    return bool(path == "/input" or path.startswith("/input/")
                or re.fullmatch(r"/nodes/[^/]+/output(?:/.*)?", path))


@lru_cache(maxsize=128)
def _matcher(pattern):
    # pydantic-core uses the linear-time Rust regex engine. Lookarounds and
    # backreferences are refused at admission.
    from pydantic_core import SchemaValidator, SchemaError, core_schema

    try:
        return SchemaValidator(core_schema.str_schema(pattern=pattern))
    except SchemaError:
        return None


def _number(value):
    return type(value) is int or type(value) is float and math.isfinite(value)


def _scalar(value):
    return value is None or type(value) in (bool, str) or _number(value)


def operand_rules(extended):
    """Describe each version's published operand and its stricter runtime admission."""
    scalar = {"type": ["string", "number", "boolean", "null"]}
    rules = {
        "equals": (scalar, _scalar),
        "in": ({"type": "array", "minItems": 1, "items": scalar},
               lambda value: isinstance(value, list) and bool(value) and all(map(_scalar, value))),
        "exists": ({"type": "boolean"}, lambda value: type(value) is bool),
        "gt": ({"type": "number"}, _number),
        "lt": ({"type": "number"}, _number),
    }
    if extended:
        rules.update({
            "contains": (scalar, _scalar),
            "matches": ({"type": "string", "minLength": 1, "maxLength": 256},
                        lambda value: isinstance(value, str) and 0 < len(value.encode()) <= 256 and _matcher(value) is not None),
            "len": ({"type": "integer", "minimum": 0}, lambda value: type(value) is int and value >= 0),
        })
    return rules


OPERATORS = set(operand_rules(False))
_VALIDATORS = {name: validate for name, (_, validate) in operand_rules(True).items()}


def expression_atoms(condition, *, extended=True, depth=0, budget=None):
    """Yield validated atoms. Bound both the depth and the total predicate count."""
    if budget is None:
        budget = [64]
    budget[0] -= 1
    if depth > 12 or budget[0] < 0 or not isinstance(condition, dict):
        raise ValueError("decision condition is invalid")
    if extended and len(condition) == 1:
        operator, children = next(iter(condition.items()))
        if operator == "not":
            children = [children]
        elif operator not in {"and", "or"} or not isinstance(children, list) or not children:
            raise ValueError("decision condition is invalid")
        for child in children:
            yield from expression_atoms(child, depth=depth + 1, budget=budget)
        return
    if valid_data_pointer(condition.get("path")) and len(condition) == 2:
        operator, = condition.keys() - {"path"}
        validate = _VALIDATORS.get(operator)
        if validate and (extended or operator in OPERATORS) and validate(condition[operator]):
            yield condition
            return
    raise ValueError("decision condition is invalid")


def condition_matches(condition, context):
    if "and" in condition:
        return all(condition_matches(child, context) for child in condition["and"])
    if "or" in condition:
        return any(condition_matches(child, context) for child in condition["or"])
    if "not" in condition:
        return not condition_matches(condition["not"], context)
    value = json_pointer_value(context, condition["path"])
    if "contains" in condition:
        item = condition["contains"]
        if isinstance(value, list):
            return any(json_scalar_equal(member, item) for member in value)
        return isinstance(value, (dict, str)) and isinstance(item, str) and item in value
    if "matches" in condition:
        return isinstance(value, str) and _matcher(condition["matches"]).isinstance_python(value)
    if "len" in condition:
        return isinstance(value, (str, list, dict)) and len(value) == condition["len"]
    if "exists" in condition:
        return (value is not MISSING) == condition["exists"]
    if value is MISSING:
        return False
    if "equals" in condition:
        return json_scalar_equal(value, condition["equals"])
    if "in" in condition:
        return any(json_scalar_equal(value, item) for item in condition["in"])
    if type(value) not in (int, float):
        return False
    return value > condition["gt"] if "gt" in condition else value < condition["lt"]


def guard_errors(workflow, node_ids, *, decision_routes=None):
    """Validate enforced guards while preserving description-only declarations."""
    guards = {}
    routes = dict(decision_routes or {})
    errors = []

    def issue(code, path):
        errors.append({"code": code, "message": "workflow guard is invalid", "path": path, "severity": "error"})

    def check(condition, path):
        try:
            for atom in expression_atoms(condition):
                parts = tokens(atom["path"])
                if parts[0] == "nodes" and parts[1] not in node_ids:
                    issue("decision_source_missing", path)
        except ValueError:
            issue("guard_condition_invalid", path)

    for i, guard in enumerate(workflow.get("guards", [])):
        if guard["id"] in guards:
            issue("duplicate_guard_id", ["guards", i, "id"])
        guards[guard["id"]] = guard
        if "when" in guard:
            check(guard["when"], ["guards", i, "when"])
    for i, node in enumerate(workflow["nodes"]):
        guard = node.get("guard")
        if isinstance(guard, str):
            if "when" not in guards.get(guard, {}):
                issue("guard_reference_invalid", ["nodes", i, "guard"])
        elif guard is not None:
            check(guard, ["nodes", i, "guard"])
    for i, edge in enumerate(workflow["edges"]):
        if edge.get("condition") is not None:
            check(edge["condition"], ["edges", i, "condition"])
            label = edge.get("label")
            if is_route_label(label):
                source = edge["from"]
                if source not in routes:
                    routes[source] = dict(declared_routes(node_ids[source]))
                if routes[source].get(label) != edge["to"]:
                    issue("guard_edge_label_invalid", ["edges", i, "label"])
    return errors
