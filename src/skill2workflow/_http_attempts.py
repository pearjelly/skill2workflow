"""Explain recorded HTTP retry attempts without copying arbitrary event data."""

import re
from collections import deque


# Fixed messages raised by built-in checks before dispatch. Do not classify
# unknown credential/transport/read failures as proof the request was not sent.
LOCAL_REQUEST_ERRORS = (
    "http connector requires connector.request", "http connector request.url must be http:// or https://",
    "http connector request URL is not in allowed_origins", "http connector request URL is not in service http_allowed_origins",
    "http assertion configuration is invalid",
)
_CONNECTOR_PHASE = {
    "connector_started": "running", "connector_failed": "failed", "connector_completed": "completed",
}
_UNAVAILABLE = "Earlier attempt details unavailable or inconsistent."


def _failure(kind, error):
    if isinstance(error, str):
        if kind == "http" and re.fullmatch(r"HTTP [45][0-9]{2}", error):
            return "HTTP " + error[-3:]
        if error in LOCAL_REQUEST_ERRORS:
            return "local request configuration was refused"
        if kind == "http_assert":
            label = {
                "http assertion did not match": "JSON assertion did not match",
                "http assertion response is invalid": "response was not valid assertion JSON",
                "http assertion request failed": "assertion request failed",
            }.get(error)
            if label:
                return label + "; response code not recorded"
    return "cause not confirmed by saved evidence"


class ConnectorVisit:
    """Match connector and retry events within one recorded node visit."""
    def __init__(self, kind):
        self.kind = kind
        self.attempt = 0
        self.phase = "new"
        self.failure = None
        self.prior = deque(maxlen=3)

    def observe(self, event):
        if self.phase == "inconsistent":
            return
        tag, n = event["type"], event.get("attempt")
        if tag in _CONNECTOR_PHASE:
            if (event.get("connector_id") != self.kind or type(n) is not int
                    or event.get("connector_status") != _CONNECTOR_PHASE[tag]):
                self.phase = "inconsistent"
                return
            if tag == "connector_started" and self.phase in ("new", "retrying") and n == self.attempt + 1:
                if self.attempt:
                    self.prior.append((self.attempt, self.failure))
                self.attempt, self.phase, self.failure = n, "started", None
                return
            if tag != "connector_started" and self.phase == "started" and n == self.attempt:
                self.phase = "failed" if tag == "connector_failed" else "completed"
                if self.phase == "failed":
                    self.failure = _failure(self.kind, event.get("error"))
                return
        elif tag == "node_retrying":
            next_attempt = event.get("next_attempt")
            if (self.phase == "failed" and type(n) is int and n == self.attempt and
                    type(next_attempt) is int and next_attempt == n + 1):
                self.phase = "retrying"
                return
        elif tag in ("node_failed", "node_completed"):
            if tag == "node_" + self.phase and self.phase in ("failed", "completed") and (
                    "attempt" not in event or (type(n) is int and n == self.attempt)):
                self.phase = tag
                return
        else:
            return
        self.phase = "inconsistent"

    def details(self, row):
        count = row["attempts"]
        if count is not None and count > 1:
            success = row["outcome"] in ("response_received", "assertion_matched")
            if self.attempt != count or self.phase != ("node_completed" if success else "node_failed"):
                return [_UNAVAILABLE]
        elif row["outcome"] != "unconfirmed" or self.phase not in ("started", "failed", "retrying", "completed"):
            return []
        lines = []
        omitted = self.attempt - 1 - len(self.prior)
        if omitted:
            lines.append(f"{omitted} earlier failed attempt{'s' if omitted != 1 else ''} omitted.")
        lines.extend(f"attempt {n} failed: {reason}" for n, reason in self.prior)
        if self.phase in ("started", "completed"):
            lines.append(f"attempt {self.attempt} started; final node result unconfirmed")
        elif self.phase in ("failed", "retrying"):
            suffix = "; retry scheduled, no later start recorded" if self.phase == "retrying" else "; final node result unconfirmed"
            lines.append(f"attempt {self.attempt} failed: {self.failure}" + suffix)
        return lines


def attempt_details(rows, events, starts=None):
    """Correlate only the latest visit. Never join a prior visit to an open one."""
    selected = {row["node_id"]: row for row in rows if (row["attempts"] or 0) > 1 or row["outcome"] == "unconfirmed"}
    if not selected:
        return {}
    visits = {}
    if starts is None:
        history = events
    else:
        # All earlier visits predate the latest saved start of every selected node.
        first = min((starts[n] for n in selected if n in starts), default=len(events))
        history = (events[index] for index in range(first, len(events)))
    for event in history:
        node = event.get("node_id")
        if not isinstance(node, str) or node not in selected:
            continue
        if event["type"] == "node_started":
            visits[node] = ConnectorVisit(selected[node]["connector"])
        elif node in visits:
            visits[node].observe(event)
    return {node: (visits[node].details(row) if node in visits else ([_UNAVAILABLE] if row["attempts"] else []))
            for node, row in selected.items()}
