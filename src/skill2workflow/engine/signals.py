"""Transactionally record one authenticated vote against a particular gate visit."""
import json

from .._deadlines import ACTIVE_CLOCK, NODE_CLOCK, clear_clocks
from ..domain.api import GateVote, RunApproval, TopologyNode
from .._json_values import json_equal
from ..input_schema import validate_trigger_input
from ..storage import ExecutionFencedError, _decode_sqlite_run_state, _upsert_sqlite_state, checked_indexed_event, gate_event_rows
from ..triggers import normalize_trigger_input


def approval_projection(state):
    """Project the gate visit or the exact child visit to follow, without form answers."""
    from ..control_plane import _current_waiting_sequence
    execution = state.get("execution", {})
    sequence = _current_waiting_sequence(state)
    if not sequence or execution.get("wait"):
        return None
    base = {"sequence": sequence, "parent": execution.get("parent_run_id")}
    group = execution.get("group", {})
    if child := group.get("waiting_child"):
        if child in group.get("children", []) and group.get("waiting_sequence"):
            return {**base, "child": child, "child_sequence": group["waiting_sequence"]}
        return None
    nodes = (state.get("workflow") or {}).get("nodes", [])
    node = next((n for n in nodes if isinstance(n, dict) and n.get("id") == state["current_node"]), {})
    if node.get("type") != "human_gate":
        return None
    votes = execution.get("gate_votes", {}).get(str(sequence), {}).get("votes", {})
    declared = {"title": node["id"], **node}
    return {**base, "node": TopologyNode.project(declared).model_dump(exclude_unset=True), "votes_recorded": len(votes)}


def current_approval(store, run_id):
    """Resolve a parent and its active descendants in one relational read snapshot."""
    from ..storage import MAX_SQLITE_RUN_STATE_BYTES
    current, parent, expected, root_sequence = run_id, None, None, None
    with store._connection() as db:
        db.execute("begin")
        for _ in range(17):  # A group can create children up to depth 16.
            row = db.execute("select status,detail_projection_json from run_summaries where run_id=?", (current,)).fetchone()
            if not row:
                if parent is None:
                    raise FileNotFoundError("run not found")
                raise ValueError("child approval is unavailable")
            if row[0] != "waiting":
                break
            projection = json.loads(row[1])
            if "approval" in projection:
                link = projection["approval"]
            else:
                # Pre-upgrade summaries gain the compact gate fields on their next write.
                raw = db.execute("select state_json from runs where run_id=? and length(cast(state_json as blob))<=?",
                                 (current, MAX_SQLITE_RUN_STATE_BYTES)).fetchone()
                if raw is None:
                    raise ValueError("saved gate state unavailable")
                link = approval_projection(_decode_sqlite_run_state(raw[0], db))
            if not link or parent is not None and (link["parent"] != parent or link["sequence"] != expected):
                break
            root_sequence = root_sequence or link["sequence"]
            if "node" in link:
                return RunApproval(run_id=run_id, gate={"node": link["node"], "expected_waiting_sequence": root_sequence,
                                                         "votes_recorded": link["votes_recorded"]})
            parent, current, expected = current, link["child"], link["child_sequence"]
    return RunApproval(run_id=run_id, gate=None)


def recorded_vote(store, run_id, sequence, actor):
    """Read the authenticated actor's ballot for one visit from its indexed event window."""
    vote_sequence, approved = None, None
    with store._snapshot(read_only=True) as db:
        if not db.execute("select 1 from runs where run_id=?", (run_id,)).fetchone():
            raise FileNotFoundError("run not found")
        # A gate admits at most 128 distinct voters. Each event is compact,
        # and the next non-vote event ends this visit.
        rows = gate_event_rows(db, run_id, sequence, sequence + 128, "gate_vote_recorded")
        node_id = None
        for expected, row in enumerate(rows, sequence):
            ordinal, kind = row[:2]
            if ordinal != expected:
                raise ValueError("inconsistent approval event sequence")
            if kind != ("human_gate_waiting" if ordinal == sequence else "gate_vote_recorded"):
                break
            event = checked_indexed_event(row, "invalid approval event", default="")
            if not event["node_id"]:
                raise ValueError("invalid approval event")
            if ordinal == sequence:
                node_id = event["node_id"]
                continue
            if (event["node_id"] != node_id or type(event["waiting_sequence"]) is not int
                    or event["waiting_sequence"] != sequence or type(event["approved"]) is not bool):
                raise ValueError("inconsistent approval vote")
            if event["actor_id"] == actor:
                vote_sequence, approved = ordinal, event["approved"]
                break
    return GateVote(run_id=run_id, actor_id=actor, waiting_event_sequence=sequence,
                    vote_event_sequence=vote_sequence, recorded_approved=approved)


def checked_vote(node, actor, form):
    if not isinstance(actor, str) or not 1 <= len(actor) <= 128:
        raise ValueError("a gate vote requires an authenticated actor")
    quorum = node.get("quorum", {"required": 1, "approvers": [actor]})
    accounts = quorum["approvers"]
    if actor not in accounts:
        raise PermissionError("actor is not an approver at this gate")
    form = normalize_trigger_input({} if form is None else form, "approval form")
    if form and "form_schema" not in node:
        raise ValueError("gate has no declared approval form")
    validate_trigger_input(node.get("form_schema"), form)
    return quorum, form


def record_vote(executor, run_id, node, sequence, actor, approved, form):
    from ..control_plane import _current_waiting_sequence
    quorum, form = checked_vote(node, actor, form)
    accounts = quorum["approvers"]
    if not hasattr(executor.store, "_connection"):
        raise ValueError("durable form approvals require SQLite")
    with executor.store._connection() as db:
        db.execute("begin immediate")
        guard = executor._current_execution_guard()
        if guard is not None:
            guard()
        row = db.execute("select state_json from runs where run_id=?", (run_id,)).fetchone()
        if not row:
            raise FileNotFoundError("run not found")
        state = _decode_sqlite_run_state(row[0], db)
        if _current_waiting_sequence(state) != sequence or state["current_node"] != node["id"]:
            raise ExecutionFencedError("approval gate changed")
        gate = state["execution"].setdefault("gate_votes", {}).setdefault(str(sequence), {"votes": {}})
        votes = gate["votes"]
        vote = {"approved": approved, "form": form}
        if actor in votes:
            if not json_equal(votes[actor], vote):
                raise ValueError("actor has already voted differently")
            return state, gate.get("decision")
        if "decision" in gate:
            raise ValueError("quorum already decided")
        votes[actor] = vote
        yes = sum(v["approved"] for v in votes.values())
        if yes >= quorum["required"]:
            gate["decision"] = True
        elif yes + len(accounts) - len(votes) < quorum["required"]:
            gate["decision"] = False
        executor._event(state, "gate_vote_recorded", node["id"],
                        {"actor_id": actor, "approved": approved, "waiting_sequence": sequence})
        _upsert_sqlite_state(db, state)
        return state, gate.get("decision")


def suspend(executor, state, node, *, retry_ms=None):
    from datetime import datetime
    wait = {"kind": "timer" if retry_ms is not None else node["type"], "sequence": len(state["events"]) + 1}
    if node["type"] == "wait_signal":
        wait["signal"] = node["signal"]
    else:
        wait["due_at"] = datetime.fromisoformat(executor._now()).timestamp() + (node["delay_ms"] if retry_ms is None else retry_ms) / 1000
    state["execution"]["wait"] = wait
    state["status"] = "waiting"
    if retry_ms is None:
        clear_clocks(state, ACTIVE_CLOCK, NODE_CLOCK)
    executor._event(state, "signal_waiting" if node["type"] == "wait_signal" else "timer_waiting", node["id"], wait)
    executor._save(state)
    return state


def _expected_wait(execution, kind, sequence):
    if kind == "timer" and type(sequence) is int and sequence < 0:
        return execution.get("group", {}).get("timer", {})
    return execution.get("wait", {})


def wake(executor, state, kind, sequence, *, signal=None, payload=None, now=None):
    import time
    from .checkpoints import claim
    wait = _expected_wait(state["execution"], kind, sequence)
    if (state["status"] != "waiting" or wait.get("kind") != kind or type(sequence) is not int
            or wait["sequence"] != sequence):
        raise ValueError("run no longer has the expected wait")
    if kind == "wait_signal":
        if wait["signal"] != signal:
            raise ValueError("signal does not match the waiting node")
        payload = normalize_trigger_input(payload, "signal payload")
    elif (time.time() if now is None else now) < wait["due_at"]:
        raise ValueError("timer is not due")
    key = state["current_node"]
    node = executor._node_map(state["workflow"])[key]
    with claim(executor, state):
        codes = ("workflow_timeout", "execution_timeout", "node_timeout") if state["execution"].get("retry") else ("workflow_timeout",)
        if executor._fail_if_expired(state, codes) is not None:
            return state
        background = kind == "timer" and sequence < 0
        if not background:
            del state["execution"]["wait"]
        state["status"] = "running"
        if child_id := wait.get("child_run_id"):
            child = executor.get_run(child_id)
            if child["execution"].get("parent_run_id") != state["run_id"]:
                raise ValueError("child wait is not owned by the parent run")
            child_sequence = wait["child_sequence"]
            if _expected_wait(child["execution"], kind, child_sequence).get("sequence") == child_sequence:
                with executor.bind_execution_guard(executor._child_execution_guard(state["run_id"])):
                    wake(executor, child, kind, child_sequence, signal=signal, payload=payload, now=now)
            if background:
                from .dag_runner import execute_group
                stopped = execute_group(executor, state, node, keep_wait=True)
                return executor._drive(state) if stopped is None else stopped
            executor._event(state, "child_woken", key, {"child_run_id": child_id})
        elif state["execution"].get("retry"):
            executor._event(state, "retry_timer_elapsed", key, {"waiting_sequence": sequence})
        else:
            state["node_results"][key] = {"status": "completed", "execution": "enforced",
                                          "timestamp": executor._now(), "output": payload or {}}
            executor._event(state, "signal_received" if kind == "wait_signal" else "timer_elapsed", key,
                            {"waiting_sequence": sequence})
            if not executor._transition(state, node["on_success"], "next"):
                return state
        executor._save(state)
        return executor._drive(state)
