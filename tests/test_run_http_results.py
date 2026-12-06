"""Recover useful HTTP evidence without sharing the workflow or provider payloads."""

import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.credentials import StaticCredentialProvider
from skill2workflow.executor import LocalExecutor
from skill2workflow.rehearsal import _FixtureHandler, _serving
from skill2workflow.rehearsal_action import _action_plan, _task_receiver
from skill2workflow.storage import read_existing_run_state
from tests.test_approval_review import _invoke


PRIVATE = "private-result-canary"


def _retried_events(errors, node="review"):
    """A visit with failed attempts, ending just after the next start."""
    events = [{"type": "node_started", "node_id": node}]
    for n in range(1, len(errors) + 2):
        ref = {"node_id": node, "connector_id": "http", "attempt": n}
        events.append({**ref, "type": "connector_started", "connector_status": "running"})
        if n <= len(errors):
            events.extend([{**ref, "type": "connector_failed", "connector_status": "failed", "error": errors[n-1]},
                           {"node_id": node, "type": "node_retrying", "attempt": n, "next_attempt": n+1}])
    return events


class RunHttpResultTests(TestCase):
    def test_show_http_text_reads_old_visits_once_with_retry_evidence(self):
        class TracedEvents(list):
            reads = 0

            def __iter__(self):
                for index in range(len(self)):
                    yield self[index]

            def __reversed__(self):
                for index in reversed(range(len(self))):
                    yield self[index]

            def __getitem__(self, index):
                if index == 0:
                    self.reads += 1
                return super().__getitem__(index)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = self.state("http")
            state["events"] = [{"type": "node_completed", "node_id": "earlier"}] + _retried_events(["HTTP 503"])
            executor = LocalExecutor(root)
            self.addCleanup(executor.store._runtime.close)
            executor.store.save(state)
            saved = read_existing_run_state(root, "sqlite", state["run_id"])
            history = TracedEvents(saved["events"])
            with patch("skill2workflow.storage.read_existing_run_state", return_value={**saved, "events": history}):
                code, shown, err = _invoke(["show", state["run_id"], "--state-dir", tmp, "--http-results", "--format", "text"])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("attempt 1 failed: HTTP 503", shown)
            self.assertEqual(history.reads, 1)
            history[0] = {"type": None}
            with patch("skill2workflow.storage.read_existing_run_state", return_value={**saved, "events": history}):
                code, shown, err = _invoke(["show", state["run_id"], "--state-dir", tmp, "--http-results", "--format", "text"])
            self.assertEqual((code, shown), (1, ""))
            self.assertIn("HTTP run result evidence is unavailable", err)

    def test_read_actual_stored_action_and_assertion_without_replaying_or_leaking(self):
        for storage in ("json", "sqlite"):
            for ready in (True, False):
                with self.subTest(storage=storage, ready=ready), TemporaryDirectory() as temp, \
                        _task_receiver(PRIVATE, "in-memory-test-only", ready) as (origin, received):
                    root = Path(temp)
                    workflow, (_, post, check, _) = _action_plan(origin)
                    executor = LocalExecutor(root, storage=storage, connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]),
                                             credential_provider=StaticCredentialProvider({"task_api_token": "in-memory-test-only"}))
                    run = executor.run(workflow, context={"input": {"record_id": PRIVATE, "title": "Example task"}})
                    run_id = run["run_id"]
                    args = ["show", run_id, "--storage", storage, "--state-dir", temp, "--http-results"]
                    code, before, err = _invoke(args)
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual([r["outcome"] for r in json.loads(before)["nodes"]], ["no_result", "no_result"])
                    executor.resume(run_id, approved=True)
                    saved = read_existing_run_state(root, storage, run_id)
                    with patch("skill2workflow.cli.LocalExecutor", side_effect=AssertionError), \
                            patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError):
                        code, out, err = _invoke(args)
                        self.assertEqual((code, err), (0, ""))
                        report = json.loads(out)
                        self.assertEqual(report["nodes"], [
                            {"node_id": post, "connector": "http", "outcome": "response_received", "http_status": 201, "attempts": 1},
                            {"node_id": check, "connector": "http_assert",
                             "outcome": "assertion_matched" if ready else "assertion_mismatch", "http_status": 200, "attempts": 1},
                        ])
                        self.assertEqual(report["run_status"], "completed" if ready else "failed")
                        self.assertEqual(report["schema_version"], "skill2workflow-run-http-results-0.1.0")
                        schema_path = Path(__file__).resolve().parents[1] / "schemas/run-http-results-0.1.0.schema.json"
                        schema = json.loads(schema_path.read_text(encoding="utf-8"))
                        self.assertEqual(schema["properties"]["schema_version"]["const"], report["schema_version"])
                        self.assertEqual(set(schema["required"]), set(report))
                        self.assertEqual(set(schema["properties"]["nodes"]["items"]["required"]), set(report["nodes"][0]))
                        code, shown, err = _invoke([*args, "--format", "text"])
                        self.assertEqual((code, err), (0, ""))
                        self.assertIn("HTTP 201", shown)
                        self.assertIn("HTTP 200", shown)
                        self.assertIn("assertion matched" if ready else "assertion did not match", shown)
                        for value in (PRIVATE, "in-memory-test-only", origin, "/tasks", "task_api_token", "Example task"):
                            self.assertNotIn(value, out + shown)
                    self.assertEqual(read_existing_run_state(root, storage, run_id), saved)
                    self.assertEqual(received, ["POST /tasks", "GET /tasks/status"])

    def test_real_http_error_invalid_json_and_pre_dispatch_refusal_are_distinct(self):
        for response, refuse, expected, codes in [
                (503, False, ["response_received", "http_error"], [201, 503]),
                (200, False, ["response_received", "invalid_assertion_response"], [201, 200]),
                (200, True, ["local_request_refused", "no_result"], [None, None])]:
            requests = []

            class Handler(_FixtureHandler):
                def do_POST(self, requests=requests):
                    self.bounded_json()
                    requests.append("POST")
                    self.reply(201)

                def do_GET(self, requests=requests, response=response):
                    requests.append("GET")
                    self.reply(response, PRIVATE.encode("ascii"))

            with self.subTest(expected=expected), TemporaryDirectory() as temp, _serving(Handler) as origin:
                workflow, _ = _action_plan(origin)
                executor = LocalExecutor(Path(temp), storage="sqlite",
                    connector_runtime=ConnectorRuntime(http_allowed_origins=["https://other.invalid" if refuse else origin]),
                    credential_provider=StaticCredentialProvider({"task_api_token": "in-memory-test-only"}))
                run = executor.run(workflow, context={"input": {"record_id": PRIVATE, "title": "Example task"}})
                executor.resume(run["run_id"], approved=True)
                code, out, err = _invoke(["show", run["run_id"], "--http-results", "--state-dir", temp, "--storage", "sqlite"])
                self.assertEqual((code, err), (0, ""))
                rows = json.loads(out)["nodes"]
                self.assertEqual([r["outcome"] for r in rows], expected)
                self.assertEqual([r["http_status"] for r in rows], codes)
                self.assertEqual(requests, [] if refuse else ["POST", "GET"])
                self.assertNotIn(PRIVATE, out)

    def test_fixed_outcomes_for_failure_and_incomplete_evidence(self):
        from skill2workflow.run_http_results import build_run_http_results
        for kind, status, output, error, outcome, http_status in [
                ("http", "failed", {"status_code": 503, "body": PRIVATE}, "HTTP 503", "http_error", 503),
                ("http_assert", "failed", {"status_code": 503, "assertion_count": 1, "matched": False},
                 "http assertion request failed", "http_error", 503),
                ("http_assert", "failed", {"status_code": 200, "assertion_count": 1, "matched": False},
                 "http assertion response is invalid", "invalid_assertion_response", 200),
                ("http", "failed", {}, "http connector request URL is not in allowed_origins", "local_request_refused", None),
                ("http", "failed", {}, PRIVATE, "no_response_recorded", None),
                ("http_assert", "completed", {"status_code": True, "matched": 1}, "", "unconfirmed", None),
                ("http_assert", "failed", {"status_code": 200, "matched": False, "assertion_count": 1},
                 PRIVATE, "unconfirmed", None)]:
            with self.subTest(kind=kind, outcome=outcome):
                state = self.state(kind)
                state["node_results"]["review"] = {"status": status, "connector": {"id": kind}, "attempts": 1,
                                                  "output": output, "error": error}
                row = build_run_http_results(state)["nodes"][0]
                self.assertEqual((row["outcome"], row["http_status"]), (outcome, http_status))
                self.assertNotIn(PRIVATE, json.dumps(row))

    def test_recovered_http_and_assertion_show_their_own_prior_failure_without_replay(self):
        for storage in ("json", "sqlite"):
            calls = []

            class Provider(_FixtureHandler):
                def do_POST(self, calls=calls):
                    self.bounded_json()
                    code = 503 if not calls else 201
                    calls.append(("POST", code))
                    self.reply(code, PRIVATE.encode())

                def do_GET(self, calls=calls):
                    ready = any(method == "GET" for method, _ in calls)
                    calls.append(("GET", 200))
                    self.reply(200, b'{"ready":true}' if ready else b'{"ready":false}')

            with self.subTest(storage=storage), TemporaryDirectory() as temp, _serving(Provider) as origin:
                workflow, (_, post, check, _) = _action_plan(origin)
                for node in workflow["nodes"]:
                    if node["id"] in (post, check):
                        node["retry"] = {"max_attempts": 1, "backoff_ms": 1}
                backoffs = []
                args = []
                executor = LocalExecutor(Path(temp), storage=storage, connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]),
                                         credential_provider=StaticCredentialProvider({"task_api_token": "retry-test-only"}),
                                         sleeper=lambda _, args=args, backoffs=backoffs: backoffs.append(_invoke([*args, "--format", "text"])))
                run = executor.run(workflow, context={"input": {"record_id": PRIVATE, "title": "Example task"}})
                args.extend(["show", run["run_id"], "--http-results", "--state-dir", temp, "--storage", storage])
                executor.resume(run["run_id"], approved=True)
                self.assertEqual(len(backoffs), 2)
                for code, snapshot, err in backoffs:
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn("retry scheduled, no later start recorded", snapshot)
                    self.assertNotIn("attempt 2 started", snapshot)
                before = read_existing_run_state(Path(temp), storage, run["run_id"])
                code, text, err = _invoke([*args, "--format", "text"])
                self.assertEqual((code, err), (0, ""))
                self.assertIn("attempt 1 failed: HTTP 503", text)
                self.assertIn("attempt 1 failed: JSON assertion did not match; response code not recorded", text)
                self.assertIn("HTTP 201", text)
                self.assertIn("HTTP 200; JSON assertion matched", text)
                self.assertIn("before replaying", text)
                code, raw, err = _invoke(args)
                self.assertEqual((code, err), (0, ""))
                for row in json.loads(raw)["nodes"]:
                    self.assertEqual(set(row), {"node_id", "connector", "outcome", "http_status", "attempts"})
                    self.assertEqual(row["attempts"], 2)
                self.assertNotIn("503", raw.split('"nodes":')[1])
                for value in (origin, PRIVATE, "/tasks", "task_api_token", "retry-test-only"):
                    self.assertNotIn(value, text + raw)
                self.assertEqual(calls, [("POST", 503), ("POST", 201), ("GET", 200), ("GET", 200)])
                self.assertEqual(read_existing_run_state(Path(temp), storage, run["run_id"]), before)

    def test_bounded_attempt_detail_is_scoped_to_one_visit_and_never_echoes_error_strings(self):
        from skill2workflow.run_http_results import build_run_http_results, render_run_http_results
        state = self.state("http")
        state["events"] = _retried_events(["HTTP 500", "HTTP 501", "HTTP 502", "HTTP 503", "HTTP 504 " + PRIVATE])
        def render():
            return render_run_http_results(build_run_http_results(state), events=state["events"])

        text = render()
        self.assertIn("2 earlier failed attempts omitted.", text)
        self.assertNotIn("HTTP 500", text)
        self.assertIn("attempt 3 failed: HTTP 502", text)
        self.assertIn("attempt 4 failed: HTTP 503", text)
        self.assertIn("attempt 5 failed: cause not confirmed", text)
        self.assertNotIn(PRIVATE, text)
        self.assertIn("attempt 6 started; final node result unconfirmed", text)
        state["events"].extend(_retried_events([]))
        fresh = render()
        self.assertIn("attempt 1 started; final node result unconfirmed", fresh)
        self.assertNotIn("attempt 6", fresh)
        self.assertNotIn("HTTP 503", fresh)

    def test_ambiguous_or_legacy_retry_history_does_not_invent_a_prior_status(self):
        from skill2workflow.run_http_results import build_run_http_results, render_run_http_results
        state = self.state("http")
        state["node_results"]["review"] = {"status": "failed", "connector": {"id": "http"}, "attempts": 2,
                                          "output": {"status_code": 429}, "error": "HTTP 429", "last_error": PRIVATE}
        trace = _retried_events(["HTTP 503"])
        trace += [{"node_id": "review", "type": "connector_failed", "attempt": 2, "connector_id": "http",
                   "connector_status": "failed", "error": "HTTP 429"},
                  {"node_id": "review", "type": "node_failed", "attempt": 2}]
        state["events"] = trace
        def render():
            return render_run_http_results(build_run_http_results(state), events=state["events"])

        self.assertIn("attempt 1 failed: HTTP 503", render())
        for events in ([], trace[1:], trace[:1] + trace[2:], trace[:3] + trace[2:],
                       [*trace[:2], {**trace[2], "attempt": True}, *trace[3:]],
                       [*trace[:2], {**trace[2], "connector_id": "external"}, *trace[3:]],
                       [*trace[:3], {**trace[3], "next_attempt": 3}, *trace[4:]],
                       [*trace[:-1], {**trace[-1], "attempt": 3}]):
            state["events"] = events
            text = render()
            self.assertIn("Earlier attempt details unavailable or inconsistent.", text)
            self.assertIn("HTTP 429", text)
            self.assertNotIn("HTTP 503", text)
            self.assertNotIn(PRIVATE, text)

    def test_long_attempt_details_cannot_crowd_node_summaries_out_of_the_text_report(self):
        from skill2workflow.run_http_results import build_run_http_results, render_run_http_results
        state = self.state("http")
        state["workflow"]["nodes"] = []
        for i in range(300):
            node = f"review_{i:03d}"
            state["workflow"]["nodes"].append({"id": node, "type": "tool_call", "connector": {"id": "http"}})
            state["events"].extend(_retried_events([PRIVATE] * 4, node))
        text = render_run_http_results(build_run_http_results(state), events=state["events"])
        self.assertLessEqual(len(text.encode()), 64 * 1024)
        self.assertIn("Attempt details omitted to fit the report limit.", text)
        self.assertEqual(text.count("(http): latest node outcome is unconfirmed"), 300)
        self.assertNotIn(PRIVATE, text)

    def test_new_unfinished_visit_never_looks_like_an_earlier_success(self):
        from skill2workflow.run_http_results import build_run_http_results, render_run_http_results
        node = "review\u202e"
        state = self.state("http", node)
        state["node_results"][node] = {"status": "completed", "connector": {"id": "http"}, "attempts": 2,
            "last_error": PRIVATE, "output": {"status_code": 201}}
        state["events"] = [{"type": t, "node_id": node} for t in
                           ("node_started", "connector_started", "connector_failed", "node_retrying",
                            "connector_started", "connector_completed", "node_completed")]
        complete = build_run_http_results(state)
        self.assertEqual(complete["nodes"][0]["attempts"], 2)
        self.assertEqual(complete["nodes"][0]["outcome"], "response_received")
        self.assertIn(r"review\u202e", render_run_http_results(complete))
        self.assertNotIn("\u202e", render_run_http_results(complete))
        state["events"].append({"type": "node_started", "node_id": node})
        state["events"].append({"type": "connector_started", "node_id": node})
        for status in ("running", "interrupted", "cancelled"):
            state["status"] = status
            row = build_run_http_results(state)["nodes"][0]
            self.assertEqual((row["outcome"], row["http_status"], row["attempts"]), ("unconfirmed", None, None))

    def test_unavailable_or_oversized_evidence_is_not_an_empty_success(self):
        from skill2workflow.run_http_results import build_run_http_results
        state = self.state("http")
        for bad in (None, {**state, "workflow": {}}, {**state, "node_results": []}, {**state, "events": [None]},
                    {**state, "workflow": {"nodes": state["workflow"]["nodes"] * 2}}):
            with self.assertRaises(ValueError):
                build_run_http_results(bad)
        large = copy.deepcopy(state)
        large["workflow"]["nodes"] = [{"id": str(i) + "x" * 140, "type": "tool_call", "connector": {"id": "http"}}
                                     for i in range(600)]
        with self.assertRaisesRegex(ValueError, "limit"):
            build_run_http_results(large)
        with TemporaryDirectory() as temp:
            missing = Path(temp) / "missing"
            args = ["show", "run_absent", "--state-dir", str(missing), "--storage", "sqlite"]
            self.assertEqual(_invoke([*args, "--http-results"])[:2], (1, ""))
            self.assertFalse(missing.exists())
            for flags in (["--bundle-summary", "--http-results"], ["--format", "text"]):
                with self.assertRaises(SystemExit) as exc:
                    _invoke([*args, *flags])
                self.assertEqual(exc.exception.code, 2)

    @staticmethod
    def state(kind, node="review"):
        return {"run_id": "run_demo", "status": "failed", "node_results": {}, "events": [],
                "workflow": {"nodes": [
                    {"id": node, "type": "tool_call", "connector": {"id": kind}},
                    {"id": PRIVATE, "type": "step", "connector": {"id": "http"}},
                ]}}
