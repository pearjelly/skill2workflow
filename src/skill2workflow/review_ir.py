"""Read-only facts from an admitted workflow definition for operator projections."""

import json
from collections import Counter

from ._http_target_review import review_http_target
from .retry_policy import effective_retry_policy


class NodeReview:
    """Preserve declared bindings, including metadata on nodes that never dispatch."""

    def __init__(self, node, policies=None):
        self.node = node
        self.policies = policies
        self.kind = node.get("type")
        binding = node.get("connector")
        self.binding = binding if isinstance(binding, dict) else None
        self.dispatched = self.kind == "tool_call" and self.binding is not None
        self.connector_id = self.binding.get("id") if self.binding else None
        self.http = self.dispatched and self.connector_id in ("http", "http_assert")
        self.raw_request = self.binding.get("request") if self.binding else None
        self.request = self.raw_request if isinstance(self.raw_request, dict) else {}
        self.mappings = self.request.get("input_mapping") or []

    def retry(self):
        return effective_retry_policy(self.node.get("retry"), self.policies)

    def http_target_issue(self):
        return review_http_target(self.raw_request)[0] if self.http else None

    def connector_metadata(self, **fields):
        if self.binding is None:
            return None
        credentials = self.binding.get("credentials")
        return {"id": self.connector_id, "kind": self.binding.get("kind", ""), **fields,
                "credential_handle_count": len(credentials) if isinstance(credentials, list) else 0}


def workflow_identity(workflow):
    return {field: workflow["workflow"][field] for field in ("id", "version", "status")}


def review_safety():
    return {"side_effect_free": True, "connector_calls": False, "credentials_resolved": False, "raw_values_included": False}


def connector_counts(nodes):
    """Count declared metadata separately from dispatchable tool calls."""
    bound = Counter(node["type"] for node in nodes if node["connector"] is not None)
    return {"connector_node_count": sum(bound.values()), "side_effecting_node_count": bound["tool_call"]}


REPORT_INDENT = 2


def report_bytes(report):
    return json.dumps(report, ensure_ascii=False, indent=REPORT_INDENT, allow_nan=False).encode("utf-8")


def require_report_size(size, label, limit):
    if size > limit:
        raise ValueError(f"{label} exceeds {limit} bytes")


def bound_report(report, label, limit):
    require_report_size(len(report_bytes(report)), label, limit)
    return report
