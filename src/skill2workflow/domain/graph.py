"""Named DSL transitions shared by the compiler, editor and execution engine."""

_NAMED_TRANSITIONS = (("next", "on_success"), ("failure", "on_failure"), ("fallback", "on_fallback"))
TRANSITION_FIELDS = tuple(field for _, field in _NAMED_TRANSITIONS)


def decision_routes(node):
    if node.get("type") != "decision":
        return []
    branches = node.get("branches")
    routes = [(f"branch_{index}", branch["to"])
              for index, branch in enumerate(branches if isinstance(branches, list) else ())
              if isinstance(branch, dict) and isinstance(branch.get("to"), str)]
    if isinstance(node.get("default"), str):
        routes.append(("default", node["default"]))
    return routes


def child_routes(node):
    if node.get("type") == "parallel" and isinstance(node.get("branches"), list):
        return [(f"parallel_{index}", target) for index, target in enumerate(node["branches"]) if isinstance(target, str)]
    if node.get("type") == "for_each" and isinstance(node.get("body"), str):
        return [("body", node["body"])]
    return []


def child_entries(node):
    return [target for _, target in child_routes(node)]


def branch_findings(node, nodes, successors, edges):
    """Verify that child paths can join, stay disjoint and have declared edges."""
    parallel = node["type"] == "parallel"
    field = "branches" if parallel else "body"
    targets = child_entries(node)
    if parallel:
        declared = node.get(field)
        if (not isinstance(declared, list) or len(targets) != len(declared)
                or len(set(targets)) != len(targets) or len(targets) > 64):
            yield field, "parallel_branches_invalid"

    previous = set()
    join = node.get("on_success")
    for entry in targets:
        pending, visited = [entry], set()
        while pending:
            current = pending.pop()
            if current == join or current in visited:
                continue
            visited.add(current)
            if current not in nodes or nodes[current]["type"] == "end":
                yield field, "dag_join_unreachable"
                break
            if nodes[current]["type"] != "failure":
                pending.extend(successors[current])
        branch = {key for key in visited if key in nodes and nodes[key]["type"] != "failure"}
        if previous.intersection(branch):
            yield "branches", "dag_branches_overlap"
        previous.update(branch)
    if not targets or any(target not in nodes or target == join for target in targets):
        yield field, "dag_entry_invalid"
    if any((node["id"], target) not in edges for target in targets):
        yield field, "transition_edge_missing"


def declared_routes(node):
    kind = node.get("type")
    if kind == "decision":
        return decision_routes(node)
    routes = [(label, target) for label, field in _NAMED_TRANSITIONS if (target := node.get(field))]
    if kind in ("parallel", "for_each"):
        routes.extend(child_routes(node))
    return routes


def is_route_label(label):
    return isinstance(label, str) and (label in {"next", "failure", "fallback", "default", "body"}
                                      or label.startswith(("branch_", "parallel_")))


class WorkflowGraph:
    """Read-only execution indexes shared by branches running the same definition."""

    def __init__(self, workflow):
        self.workflow = workflow
        self.nodes = {node["id"]: node for node in workflow.get("nodes", ())}
        self.guards = {}
        self._conditions = {}
        if workflow.get("schema_version") == "0.3.0":
            self.guards = {guard["id"]: guard["when"] for guard in workflow.get("guards", ()) if "when" in guard}
            for edge in workflow["edges"]:
                if edge.get("condition") is not None:
                    key = edge["from"], edge["to"]
                    self._conditions.setdefault(key, []).append((edge.get("label"), edge["condition"]))

    def conditions(self, source, target, port):
        for label, condition in self._conditions.get((source, target), ()):
            if label == port or not is_route_label(label):
                yield condition
