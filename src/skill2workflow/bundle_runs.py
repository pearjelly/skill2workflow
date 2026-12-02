"""Value-free handoffs and reviewed decisions for standalone local Bundle runs."""

import os
import re
import sqlite3
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from ._json_values import encode_finite_json
from .executor import LocalExecutor
from .storage import ExecutionFencedError, MAX_EXPECTED_WAITING_SEQUENCE, read_existing_run_state


BUNDLE_RUN_SUMMARY_SCHEMA_VERSION = "skill2workflow-workflow-bundle-summary-0.1.0"


class BundleDecisionInterrupted(KeyboardInterrupt):
    """A cooperative interrupt and the disposition of this invocation's saved checkpoint."""

    def __init__(self, checkpoint):
        super().__init__()
        self.checkpoint = checkpoint


def bundle_run_summary(state: dict) -> dict:
    """Project a value-free result for automation and operator handoff."""

    context = state.get("context")
    bundle_run = context.get("bundle_run") if isinstance(context, dict) else None
    events = state.get("events")
    node_results = state.get("node_results")
    identity = {key: state.get(key) for key in
                ("run_id", "workflow_id", "workflow_version", "status", "current_node")}
    if (not all(isinstance(value, str) and value for value in identity.values())
            or identity["status"] not in {
                "created", "running", "waiting", "completed", "failed", "cancelled", "interrupted"
            }
            or not isinstance(events, list) or not isinstance(node_results, dict)):
        raise ValueError("bundle run summary metadata is unavailable")
    if (not isinstance(bundle_run, dict) or bundle_run.get("bundle_verified") is not True
            or not isinstance(bundle_run.get("side_effects_authorized"), bool)
            or not isinstance(bundle_run.get("bundle_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", bundle_run["bundle_sha256"])):
        raise ValueError("bundle run summary metadata is unavailable")
    try:
        for value in identity.values():
            value.encode("utf-8")
    except UnicodeError:
        raise ValueError("bundle run summary metadata is unavailable") from None
    return {
        "schema_version": BUNDLE_RUN_SUMMARY_SCHEMA_VERSION,
        **identity,
        "event_count": len(events),
        "node_result_count": len(node_results),
        "bundle_run": {
            key: bundle_run[key]
            for key in ("bundle_verified", "side_effects_authorized", "bundle_sha256")
        },
    }


@contextmanager
def _decision_lock(directory):
    """Exclude cooperating decisions in a trusted local evaluation workspace.

    The empty sidecar stays in place. Closing its descriptor releases the OS
    lock even on process exit; deleting a busy path would split the lock.
    """
    path = Path(directory) / ".bundle-decision.lock"
    with ExitStack() as cleanup:
        try:
            try:
                before = path.lstat()
            except FileNotFoundError:
                before = None
            if before and (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1):
                raise ValueError("invalid lock")
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(path, flags, 0o600)
            cleanup.callback(os.close, fd)
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or (before and not os.path.samestat(before, opened))):
                raise ValueError("invalid lock")
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(path.lstat(), opened):
                raise ValueError("changed lock")
        except (OSError, ImportError, ValueError):
            raise ValueError("Bundle decision lock unavailable or busy; inspect the run before retrying") from None
        yield


def _is_saved_human_gate(state, node_id):
    workflow = state.get("workflow")
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    matches = ([node for node in nodes if isinstance(node, dict) and node.get("id") == node_id]
               if isinstance(nodes, list) else [])
    return len(matches) == 1 and matches[0].get("type") == "human_gate"


def _waiting_review_bytes(review, run_id):
    if (not isinstance(review, dict) or review.get("schema_version") != BUNDLE_RUN_SUMMARY_SCHEMA_VERSION
            or review.get("status") != "waiting" or review.get("run_id") != run_id
            or not isinstance(review.get("current_node"), str) or not review["current_node"]
            or type(review.get("event_count")) is not int or not 1 <= review["event_count"] <= MAX_EXPECTED_WAITING_SEQUENCE
            or type(review.get("node_result_count")) is not int or not 0 <= review["node_result_count"] <= review["event_count"]):
        raise ValueError("review must be the waiting Bundle summary for this run")
    # Compare canonical JSON, not dict equality (True == 1 and 2 == 2.0 in Python).
    return encode_finite_json(review, label="Bundle run summary")


def _reviewed_gate(state, reviewed_bytes):
    current = bundle_run_summary(state)
    events = state["events"]
    last = events[-1] if events else None
    if (current["status"] != "waiting" or not isinstance(last, dict)
            or last.get("type") != "human_gate_waiting" or last.get("node_id") != current["current_node"]
            or encode_finite_json(current, label="Bundle run summary") != reviewed_bytes):
        raise ValueError("Bundle run no longer matches the reviewed waiting gate; inspect the run again")
    if not _is_saved_human_gate(state, current["current_node"]):
        raise ValueError("reviewed human gate evidence is unavailable")
    return state


def resume_reviewed_bundle(state_dir, storage, run_id, review, *, approved, credential_provider, connector_runtime,
                           require_ready_http_request=False):
    """Apply one explicit decision to exactly the waiting observation, not a later gate."""
    reviewed = _waiting_review_bytes(review, run_id)

    def read_gate():
        return _reviewed_gate(read_existing_run_state(state_dir, storage, run_id), reviewed)

    read_gate()  # Do not create a sidecar in an unknown workspace or for a stale decision.
    with _decision_lock(state_dir):
        state = read_gate()
        if require_ready_http_request:
            from .gate_preview import require_gate_http_ready

            # The same locked snapshot goes to the executor's claim. A previous
            # preview (or the read before the lock) is not execution evidence.
            try:
                require_gate_http_ready(state["workflow"], review, approved=approved,
                                        saved_input=state["context"].get("input", {}))
            except ValueError as error:
                raise ValueError(f"Decision not submitted: {error}") from None
            except KeyboardInterrupt:
                raise BundleDecisionInterrupted("waiting") from None
        credentials, connectors = credential_provider(), connector_runtime()
        try:
            executor = LocalExecutor(
                state_dir, storage=storage, credential_provider=credentials, connector_runtime=connectors,
                execution_owner="bundle_" + uuid4().hex,
            )
        except (OSError, sqlite3.Error):
            raise ValueError("Bundle decision writer unavailable before submission; inspect the workspace") from None
        try:
            result = executor.resume(run_id, approved=approved, expected_state=state)
        except KeyboardInterrupt:
            # Keep the workspace lock until this writer settles its own checkpoint.
            # A hard kill never reaches here; read-only commands do not infer death.
            try:
                checkpoint = executor.store.finish_interrupted_resume(
                    run_id, executor.execution_owner, expected_state=state, approved=approved,
                )
            except (OSError, ValueError, sqlite3.Error, RecursionError, KeyboardInterrupt):
                checkpoint = "unconfirmed"
            raise BundleDecisionInterrupted(checkpoint) from None
        except ExecutionFencedError:
            raise ValueError("Bundle decision was fenced; inspect the run before retrying") from None
        except (sqlite3.Error, OSError):
            raise ValueError("Bundle decision outcome unconfirmed; add --outcome-only to the original command") from None
        return bundle_run_summary(result)


def preview_reviewed_bundle(state_dir, storage, run_id, review, *, approved, http_request_checks=False, source_hints=None):
    """Use the exact same waiting observation without taking the decision lock."""
    from .gate_preview import build_gate_preview

    reviewed = _waiting_review_bytes(review, run_id)
    state = _reviewed_gate(read_existing_run_state(state_dir, storage, run_id), reviewed)
    return build_gate_preview(state["workflow"], review, approved=approved, http_request_checks=http_request_checks,
                              saved_input=state["context"].get("input", {}) if http_request_checks else None,
                              source_hints=source_hints)


def _recorded_gate_decision(state, review):
    events, sequence, node = state["events"], review["event_count"], review["current_node"]
    if sequence >= len(events):
        return None
    waiting, decision = events[sequence - 1], events[sequence]
    if (not isinstance(waiting, dict) or waiting.get("type") != "human_gate_waiting"
            or not isinstance(decision, dict) or decision.get("type") != "human_gate_resumed"
            or waiting.get("node_id") != node or decision.get("node_id") != node
            or type(decision.get("approved")) is not bool or not _is_saved_human_gate(state, node)):
        return None

    # A later summary has a different node-result count. Reconstruct the count
    # at the observed wait: retries and later visits overwrite a node's result.
    results = set()
    for index in range(sequence - 1):
        event = events[index]
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return None
        if event["type"] in {"run_completed", "run_failed", "run_cancelled", "run_interrupted"}:
            return None
        if event["type"] in {"node_completed", "node_failed", "human_gate_resumed"}:
            result_node = event.get("node_id")
            if not isinstance(result_node, str) or result_node not in state["node_results"]:
                return None
            results.add(result_node)
    return decision["approved"] if len(results) == review["node_result_count"] else None


def read_reviewed_bundle_outcome(state_dir, storage, run_id, review, *, approved):
    """Read the recorded choice at the reviewed occurrence without opening a writer."""
    from .approval_review import _approval_outcome_report

    if type(approved) is not bool:
        raise ValueError("approval outcome requires a boolean decision")
    reviewed = _waiting_review_bytes(review, run_id)
    state = read_existing_run_state(state_dir, storage, run_id)
    # Check all invariant fields and exact JSON types against saved provenance.
    # Only these four fields can change after a valid review.
    original = bundle_run_summary(state)
    for key in ("status", "current_node", "event_count", "node_result_count"):
        original[key] = review[key]
    if encode_finite_json(original, label="Bundle run summary") != reviewed:
        raise ValueError("review does not match the saved Bundle run identity and provenance")
    return _approval_outcome_report(
        run_id, review["event_count"], _recorded_gate_decision(state, review), requested=approved,
    )
