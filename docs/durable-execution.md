# Durable workflow execution

Choose `schema_version: "0.3.0"` to use structured nodes in the Workflow DSL. Each transition still has a corresponding `edges` entry. Publish the exact workflow version before triggering it through the service.

| Node | Required fields | Execution |
| --- | --- | --- |
| `parallel` | `branches`, `on_success` | Start each listed node in a child run. Every successful branch stops before the shared `on_success` node. The parent executes the join once. Optional `max_concurrency` defaults to 16 and accepts 1 through 64. |
| `for_each` | `items`, `body`, `max_items`, `max_concurrency`, `on_success` | Resolve a JSON pointer such as `/input/records`. Admit at most 1,024 items and 64 concurrent children. Each child receives `input.item` and its zero-based `input.index`. Joined outputs retain input order. |
| `sub_workflow` | `workflow_id`, `version`, `on_success` | Run a verified published version with the parent input. Nested runs persist their parent run ID. |
| `wait_signal` | `signal`, `on_success` | Wait for an authenticated callback with the matching name and waiting sequence. The callback's JSON object becomes the node output. |
| `timer` | `delay_ms`, `on_success` | Save a UTC deadline. A service worker claims the due timer across restarts. See [how the worker waits for deadlines](recurring-scheduling.md#cron-calendars). |
| `human_gate` | Existing approval transitions | Optional `form_schema` validates submitted form data against the input-schema subset. Optional `quorum` specifies `required` and a list of distinct `approvers` by authenticated actor ID. |

A parallel group persists all child run IDs before starting external work. Its result contains `child_run_ids` for inspecting each branch. Groups accept an optional `on_failure` transition. A group without that transition fails when a child fails. A flow can declare a compensation on a completed step, for example `"compensation": {"workflow_id": "undo_reservation", "version": "1"}`. On failure the runtime invokes the published compensating workflows in reverse completion order and records each result.

When every suspended child in a group is waiting on a timer, the parent wakes the earliest deadline first. A parent that fails after a join can compensate work completed by successful children. Each compensation receives the input of the child that completed the step, including that iteration's `input.item` for `for_each`. On recovery, a completed compensation is reused from its recorded run ID.

For a recoverable connector operation, declare `side_effect` as `none` or `idempotent`. The declaration is a promise about the operation. An idempotent provider call should derive its idempotency token from the durable run ID and node ID. When a worker loses its lease, another worker can resume a replayable trigger from its saved node and reuse completed children. The default `unknown` keeps an interrupted external operation available for operator review. The CLI command `skill2workflow resume-from-checkpoint RUN_ID --state-dir DIR` accepts a fenced, replayable SQLite run. DSL 0.3 connector retry backoff uses a durable timer and releases the execution slot between attempts.

## Inspect a run in the workspace

Open a run in Monitor and select a topology node to filter the recent event window. Select an event to hold that position while the service continues streaming. Choose **Follow latest event** to return to the current node. The selected event stays visible in the replay position if it rolls out of the recent window.

## Service requests

Send `POST /api/v1/triggers/{workflow_id}/{version}` with a JSON object. The response carries a reserved `run_id`, a `job_id` and a `Location` header. Poll that location for job status. Add `?wait_ms=3000` to wait up to three seconds for the result. The service accepts a maximum wait of 30 seconds.

Read `GET /api/v1/runs/{run_id}/approval` or call `WorkflowClient.approval(run_id)` for the active gate. The response includes its node, form schema, quorum, vote count and the waiting sequence to submit. A parent run waiting on a child exposes the child's gate and the parent's sequence. Other waits and settled runs return `gate: null`.

Send `POST /api/v1/runs/{run_id}/resume` with `approved`, the optional `form`, and `expected_waiting_sequence`. The service derives the voter from the authenticated principal. One actor can vote once per gate visit. An identical retry returns the same job. On a decision, accepted forms are available at `node_results[gate_id].output.forms` and `context.approvals[gate_id]` in the run that owns the gate.

For a signal, send `POST /api/v1/runs/{run_id}/signals` with a body such as `{"signal":"release","payload":{"ticket":42},"expected_waiting_sequence":5}`. Read the waiting event's sequence from `GET /api/v1/runs/{run_id}/events/stream`. Send `POST /api/v1/runs/{run_id}/resume-from-checkpoint` with `{}` for an interrupted replayable checkpoint. Both endpoints support bounded waiting and job polling.

The service CLI reads the same active gate and prints commands bound to its waiting sequence. For a form, save a JSON object in the named file. Review reads only the declared form schema and vote count. Each voter runs the displayed command with their own bearer file.

```sh
skill2workflow remote approval-review "$RUN_ID" --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE" --form-file answers.json
skill2workflow remote resume "$RUN_ID" --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE" --expected-waiting-sequence 5 --form-file answers.json
```

Add `--reject` to cast a negative vote. A quorum receipt reports `votes_recorded` and the collective `decision` once reached. For a signal wait, take the sequence from its `signal_waiting` event. The commands also accept `--wait-ms` from 0 through 30000. Use the returned job ID to poll an outstanding submission.

After a form or quorum submission, append `--outcome-only` to the same command to check your vote. The service looks up the authenticated actor and the original waiting event. This read works before or after the collective decision and does not open the form file. It returns `recorded`, `different_decision`, or `unconfirmed`. The equivalent SDK call is `client.vote(run_id, waiting_sequence)`. The HTTP resource is `GET /api/v1/runs/{run_id}/approval-votes/{waiting_sequence}`.

```sh
skill2workflow remote signal "$RUN_ID" --signal release --payload-file signal.json --expected-waiting-sequence 9 --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE" --wait-ms 3000
skill2workflow remote resume-from-checkpoint "$RUN_ID" --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE"
skill2workflow remote job "$JOB_ID" --service-url "$SERVICE_URL" --auth-token-file "$TOKEN_FILE"
```

Service configuration `runtime.worker_concurrency` limits active jobs per workspace. Its default is 128, with a supported range of 1 through 256. Jobs in one service process share a branch pool with room for the larger of 64 threads and the configured job concurrency. Each group's `max_concurrency` also applies. A nested group can use its parent's branch thread and borrow available threads from the same pool.

Run `python scripts/bench_service.py --check` to exercise independent HTTP trigger admissions, reads and cancellations against 100 active slow provider calls, plus four concurrent 100 ms HTTP branches. The command prints measured timings and returns a failing exit code when a gate is missed.


The approval preview follows decision routes, parallel branches and bounded iteration bodies.
It identifies child workflows and possible compensations by the invoking node. Their HTTP
requests belong to separate published definitions. A request to verify every HTTP call
before approving requires those references to be reviewed separately.
