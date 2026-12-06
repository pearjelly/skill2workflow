# Workflow Documentation Reference

Use the [task guide](README.md) to start, deploy or diagnose a workflow.
This alphabetical reference lists public top-level guides; implementation plans
and delivery history remain in the [loop archive](loops/history.md).
Current priorities are in [the roadmap](../ROADMAP.md).

- [Architecture refactor plan](architecture-refactor-10x-plan.md) and [qualification results](architecture-refactor-status.md)
- [Audit Event Boundary](audit-event-boundary.md)
- [Authenticated Human-Gate Decisions](human-approval.md)
- [Authenticated Ingress And Production Credentials](security-boundary.md)
- [Authenticated Live Operator Snapshot](live-control-snapshot.md)
- [Authenticated Redacted Support Bundle](support-bundle.md)
- [Authenticated Run Detail](run-detail.md)
- [Authenticated Run List](run-list.md)
- [Authoring Workflows](authoring.md)
- [Bounded Local Audit Evidence Export](audit-evidence.md)
- [CLI JSON Input Boundary](cli-input-boundary.md)
- [Connector Runtime](connectors.md)
- [Durable execution, approvals and recovery](durable-execution.md)
- [Controlled Lark/Feishu Live Pilot Runbook](controlled-live-pilot.md)
- [Controlled Pilot Deferral Review](controlled-pilot-deferral-review.md)
- [Credential Boundary And Secret Hygiene](credential-boundary.md)
- [Data Retention And Disposal](data-retention.md)
- [Declare HTTP Actions In A Skill](skill-http-actions.md)
- [Declare Trigger Inputs In A Skill](skill-input-contracts.md)
- [Deployment Service Probe](service-probe.md)
- [Documentation Guide](README.md)
- [Durable Cooperative Run Cancellation](cancellation.md)
- [Durable Recurring Scheduling](recurring-scheduling.md)
- [Executable HTTP JSON Assertions](http-json-assertions.md)
- [External Connector Fixture Loading Boundary](external-connector-loading-boundary.md)
- [External Connector Result Boundary](external-connector-result-boundary.md)
- [First Product Connector Candidate](first-product-connector-candidate.md)
- [Grafana Dashboard](grafana-dashboard.md)
- [Installed Controlled Quickstart](quickstart.md)
- [Installed Static UI](installed-ui.md)
- [Improvement Report Implementation](improvement-implementation.md)
- [Interrupted Run Recovery](interrupted-recovery.md)
- [Iterate A Skill As A New Workflow Version](skill-workflow-versions.md)
- [Lark/Feishu Live Connector Readiness Review](lark-live-connector-readiness.md)
- [Lark/Feishu Live Connector Validation](lark-live-connector-validation.md)
- [Linux systemd Supervision](systemd-service.md)
- [Local Credential File Boundary](credential-file-boundary.md)
- [Local JSON Control-Index Boundary](json-control-index-boundary.md)
- [Local JSON Run-State Boundary](json-run-state-boundary.md)
- [Local Trigger API](triggers.md)
- [Local Workflow Inventory](local-workflow-inventory.md)
- [Operational Readiness Doctor](service-doctor.md)
- [Pilot Playbook](pilot-playbook.md)
- [Production Baseline Evidence Bundle](production-baseline-evidence.md)
- [Prometheus Alert Rules](prometheus-alerts.md)
- [Published Artifact Integrity](published-artifact-integrity.md)
- [Published Workflow Artifact Read Boundary](published-artifact-read-boundary.md)
- [Release Artifact Manifest](release-artifact-manifest.md)
- [Release Artifact Qualification](release-artifact-qualification.md)
- [Release Artifact SPDX SBOM](release-artifact-sbom.md)
- [Release Process](release-process.md)
- [Reproducible Release Builds](reproducible-builds.md)
- [Reviewable Workflow Releases](workflow-releases.md)
- [Run Audit Consistency](run-audit-consistency.md)
- [Runtime service API](api-reference.md)
- [Runtime Observability](observability.md)
- [Runtime Policy And Recovery](runtime-policy.md)
- [Runtime Service Configuration Boundary](service-config-boundary.md)
- [Secure Service Bootstrap](service-bootstrap.md)
- [Self-hosted Runtime Service](service.md)
- [Service Ingress-Token Rotation](service-token-rotation.md)
- [Service Soak And Cutover Evidence](service-soak.md)
- [Single-Instance Go-Live Checklist](go-live.md)
- [Single-Service Docker Self-Hosting](docker-self-host.md)
- [SKILL.md Input Boundary](skill-input-boundary.md)
- [SQLite Audit Integrity](audit-integrity.md)
- [SQLite Run-State Boundary](sqlite-run-state-boundary.md)
- [SQLite Trigger Ledger Response Boundary](sqlite-trigger-ledger-boundary.md)
- [SQLite Workflow Registry Record Boundary](sqlite-workflow-record-boundary.md)
- [Stability Boundaries](stability.md)
- [State Upgrade And Migration](upgrade-migration.md)
- [Verified Backup And Restore](backup-restore.md)
- [Workflow Artifact Consistency](workflow-artifacts.md)
- [Workflow Bundles](workflow-bundles.md)
- [Workflow DSL Compatibility](workflow-dsl-compatibility.md)
- [Workflow DSL Contract](workflow-dsl-contract.md)
- [Workflow Examples](examples.md)
- [Workflow Explanation](workflow-explanation.md)
- [Workflow trigger preflight](workflow-preflight.md)

## Command reference

Run these from the repository root. CLI state defaults to SQLite. Migrate
historical JSON state with `state import-json --state-dir SOURCE --output-dir NEW`. Demo and
smoke scripts run from the checkout and are excluded from runtime wheels.

- Tests: `PYTHONPATH=src python3 -m unittest discover -s tests -v`
- Parse: `PYTHONPATH=src python3 -m skill2workflow.cli parse examples/skills/approval-flow/SKILL.md`
- Compile: `PYTHONPATH=src python3 -m skill2workflow.cli compile examples/skills/approval-flow/SKILL.md -o /tmp/skill2workflow-workflow.json`
- Validate: `PYTHONPATH=src python3 -m skill2workflow.cli validate /tmp/skill2workflow-workflow.json`
- Structured validate: `PYTHONPATH=src python3 -m skill2workflow.cli validate /tmp/skill2workflow-workflow.json --format json`
- Visualize: `PYTHONPATH=src python3 -m skill2workflow.cli visualize /tmp/skill2workflow-workflow.json -o /tmp/skill2workflow-litegraph.json`
- Write-back: `PYTHONPATH=src python3 -m skill2workflow.cli write-back /tmp/skill2workflow-workflow.json /tmp/skill2workflow-litegraph.json -o /tmp/skill2workflow-edited-workflow.json`
- Validate HTTP connector example: `PYTHONPATH=src python3 -m skill2workflow.cli validate examples/workflows/http-connector.workflow.json --format json`
- Visualize HTTP connector example: `PYTHONPATH=src python3 -m skill2workflow.cli visualize examples/workflows/http-connector.workflow.json -o examples/workflows/http-connector.litegraph.json`
- Example fixture sync: `PYTHONPATH=src python3 -m unittest tests.test_examples -v`
- Installed UI preview: `skill2workflow ui --port 4173`, then open `http://127.0.0.1:4173/web/`; add `--service-url` and `--auth-token-file` to connect the workspace to the live service
- Secure service bootstrap: `PYTHONPATH=src python3 -m skill2workflow.cli service-init --root /tmp/skill2workflow-service --port 8080`
- Rotate service ingress token: `PYTHONPATH=src python3 -m skill2workflow.cli service-token-rotate --config /tmp/skill2workflow-runtime/config/service.json`
- Installed controlled quickstart: `PYTHONPATH=src python3 -m skill2workflow.cli quickstart --root /tmp/skill2workflow-quickstart --port 8080`
- Service Doctor: `PYTHONPATH=src python3 -m skill2workflow.cli service-doctor --config /tmp/skill2workflow-runtime/config/service.json`
- systemd unit: `PYTHONPATH=src python3 -m skill2workflow.cli systemd-unit --config /tmp/skill2workflow-runtime/config/service.json --output /tmp/skill2workflow.service --service-user skill2workflow --executable /usr/local/bin/skill2workflow`
- Run with SQLite storage: `PYTHONPATH=src python3 -m skill2workflow.cli run /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-sqlite-state --storage sqlite`
- Run with local credential file: `PYTHONPATH=src python3 -m skill2workflow.cli run /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-state --credential-file /tmp/skill2workflow-credentials.json`
- Publish: `PYTHONPATH=src python3 -m skill2workflow.cli publish /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-control`
- Publish with SQLite storage: `PYTHONPATH=src python3 -m skill2workflow.cli publish /tmp/skill2workflow-workflow.json --state-dir /tmp/skill2workflow-control-sqlite --storage sqlite`
- Run published: `PYTHONPATH=src python3 -m skill2workflow.cli run-published workflow_approval_flow --version 0.1.0 --state-dir /tmp/skill2workflow-control`
- Run published with SQLite storage: `PYTHONPATH=src python3 -m skill2workflow.cli run-published workflow_approval_flow --version 0.1.0 --state-dir /tmp/skill2workflow-control-sqlite --storage sqlite`
- Trigger published: `PYTHONPATH=src python3 -m skill2workflow.cli trigger workflow_approval_flow --version 0.1.0 --state-dir /tmp/skill2workflow-control --source local-cli --idempotency-key example-001 --input /tmp/skill2workflow-trigger-input.json`
- Add schedule: `PYTHONPATH=src python3 -m skill2workflow.cli schedule-add /tmp/skill2workflow-schedule.json --state-dir /tmp/skill2workflow-control`
- List schedules: `PYTHONPATH=src python3 -m skill2workflow.cli schedules --state-dir /tmp/skill2workflow-control`
- Run due schedules: `PYTHONPATH=src python3 -m skill2workflow.cli schedule-run-due --state-dir /tmp/skill2workflow-control --now 2026-07-06T00:00:00Z`
- Local webhook server: `PYTHONPATH=src python3 -m skill2workflow.cli webhook-server --state-dir /tmp/skill2workflow-control --host 127.0.0.1 --port 8080`
- Resume published: `PYTHONPATH=src python3 -m skill2workflow.cli resume-published <run_id> --state-dir /tmp/skill2workflow-control`
- Cancel published: `PYTHONPATH=src python3 -m skill2workflow.cli cancel-run <run_id> --state-dir /tmp/skill2workflow-control --storage sqlite`
- Control runs: `PYTHONPATH=src python3 -m skill2workflow.cli control-runs --state-dir /tmp/skill2workflow-control`
- Control run detail: `PYTHONPATH=src python3 -m skill2workflow.cli control-run <run_id> --state-dir /tmp/skill2workflow-control`
- Remote workflow inventory: `PYTHONPATH=src python3 -m skill2workflow.cli service-workflows --service-url http://127.0.0.1:8080 --auth-token-file /run/secrets/skill2workflow-ingress-token`
- Audit: `PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control`
- Filter audit: `PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --run-id <run_id> --event-type run_completed`
- Filter connector audit: `PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --run-id <run_id> --event-type connector_completed`
- Filter retry audit: `PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control --event-type node_retrying`
- Audit with SQLite storage: `PYTHONPATH=src python3 -m skill2workflow.cli audit --state-dir /tmp/skill2workflow-control-sqlite --storage sqlite`
- Connectors: `PYTHONPATH=src python3 -m skill2workflow.cli connectors --state-dir /tmp/skill2workflow-control`
- Control snapshot: `PYTHONPATH=src python3 -m skill2workflow.cli control-snapshot --state-dir /tmp/skill2workflow-control -o /tmp/skill2workflow-control-snapshot.json`
- First-run demo: `python3 scripts/demo_bootstrap.py --work-dir /tmp/skill2workflow-demo`
- Pilot smoke: `python3 scripts/pilot_playbook_smoke.py --work-dir /tmp/skill2workflow-pilot`
- Controlled Lark pilot: `python3 archive/lark-pilot/controlled_lark_pilot.py --help`
- Controlled Lark preflight: `python3 archive/lark-pilot/controlled_lark_pilot.py preflight --input /tmp/skill2workflow-private-case.json`
- State upgrade plan: `PYTHONPATH=src python3 -m skill2workflow.cli state-upgrade-plan --state-dir /tmp/skill2workflow-legacy-state`
- State upgrade: `PYTHONPATH=src python3 -m skill2workflow.cli state-upgrade --state-dir /tmp/skill2workflow-legacy-state --backup-dir /tmp/skill2workflow-pre-upgrade-backup --output-dir /tmp/skill2workflow-upgraded-state`
- State upgrade smoke: `python3 scripts/state_upgrade_smoke.py --work-dir /tmp/skill2workflow-state-upgrade-loop45`
- Observability smoke: `python3 scripts/observability_smoke.py --work-dir /tmp/skill2workflow-observability-loop46`
- Retention smoke: `python3 scripts/retention_smoke.py --work-dir /tmp/skill2workflow-retention-loop47`
- Cancellation smoke: `python3 scripts/cancellation_smoke.py --work-dir /tmp/skill2workflow-cancellation-loop48`
- Interrupted recovery smoke: `python3 scripts/interrupted_recovery_smoke.py --work-dir /tmp/skill2workflow-interrupted-loop49`
- Schedule smoke: `python3 scripts/schedule_smoke.py --work-dir /tmp/skill2workflow-schedule-loop29`
- Package smoke: `python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke`
- Service Doctor smoke: `python3 scripts/service_doctor_smoke.py --work-dir /tmp/skill2workflow-service-doctor`
- systemd supervision smoke: `python3 scripts/systemd_service_smoke.py --work-dir /tmp/skill2workflow-systemd-service`
- Linux Docker service smoke: `python3 scripts/docker_service_smoke.py`
- Secret hygiene: `python3 scripts/secret_hygiene.py examples/workflows`
- Reproducible wheel: `python3 scripts/reproducible_build.py --work-dir /tmp/skill2workflow-reproducible-build` (use a separate dedicated directory).
- Offline package tools (optional): export `SKILL2WORKFLOW_BUILD_WHEELHOUSE` as the absolute path to the trusted pip/setuptools wheel directory, then run `python3 scripts/package_smoke.py --check-build-tools "$SKILL2WORKFLOW_BUILD_WHEELHOUSE"` before discovery, package smoke or reproducible build.
- Editable install (after the [one-time source workspace preparation](../CONTRIBUTING.md)): `python3 -m venv /tmp/skill2workflow-venv && /tmp/skill2workflow-venv/bin/python -m pip install --upgrade pip "setuptools>=77.0.1" && /tmp/skill2workflow-venv/bin/python -m pip install --no-build-isolation -e .`
- Installed CLI smoke: `/tmp/skill2workflow-venv/bin/skill2workflow validate examples/workflows/approval-flow.workflow.json --format json`
- Release preflight dry-run: `PYTHONPATH=src python3 scripts/release_preflight.py --version 0.1.0 --notes docs/releases/v0.1.0.md --dry-run --skip-git`
- Production baseline evidence: `python3 scripts/production_baseline_smoke.py --work-dir /tmp/skill2workflow-production-baseline`
- Release notes: `docs/releases/v0.1.0.md`

- Skill corpus gate: `python3 scripts/skill_corpus_benchmark.py --min-accuracy 1 --max-false-human-gates 0 --min-enforced-ratio 0.25`
- Quality gates (development environment): `ruff check src scripts tests` and `mypy`
- Schema conformance (development environment): `PYTHONPATH=src python3 -m unittest tests.test_schema_conformance -v`
- Installed Agent drill: `python3 scripts/agent_connector_smoke.py --executable /tmp/skill2workflow-package-smoke/venv/bin/skill2workflow`

### Offline workspace and Python client

Open `/web/` on the loopback UI to load an example, a local Workflow DSL file
or a SKILL.md. The topology editor writes transitions and edges together.
Choose the DSL version before adding a parallel group or timer. Check the test
input, review the immutable target checksum and publish from the same draft.
The Control plane tab opens a published run, resumes its event stream from the
last displayed sequence and follows it until a terminal event. The workspace
reads the current role from `GET /api/v1/workspace-access`. Viewers can inspect
a waiting gate, approvers can submit the form and operators can cancel the run.
Choose **Edit form as JSON** to include additional properties or paste nested
arrays and objects. The token file stays on the local proxy. The Source tab edits
the full DSL. Open an exported LiteGraph file to recover
its embedded workflow and compatible graph edits.

Prepare a source checkout once with the locked Python runtime and Node 22.12+
before previewing or packaging it. `--offline` uses a populated npm cache.

```sh
python scripts/workspace_assets.py
```

The installed wheel can export its complete OpenAPI 3.1 document without contacting a running service:

```sh
python -m skill2workflow.api > openapi.json
```

CI publishes the same standalone document as the `skill2workflow-openapi` artifact. Its SHA-256 is recorded in `schemas/openapi.sha256`.

### Standalone JSON Schemas

Download `skill2workflow-contracts` from the [CI run for your checkout](https://github.com/pearjelly/skill2workflow/actions/workflows/ci.yml), or export the complete set locally after installing the locked runtime dependencies.

```sh
python scripts/export_contracts.py --output-directory /tmp/skill2workflow-contracts
```

Each standalone contract retains its versioned `*.schema.json` filename, `$id`, and local definitions. The exporter derives the Workflow DSL, API response, backup, retention, schedule, layout, and workflow diff schemas from the runtime models. `schemas/standalone.sha256` records the digest of the sorted filename and SHA-256 inventory checked by `python scripts/export_contracts.py --check`. The Workflow DSL 0.1 schema, service configuration, and offline snapshot also have checked-in copies. Run `python scripts/export_contracts.py` to materialize the three Workflow DSL schemas under `schemas/`, or add `--output-directory schemas` for the complete set.

The frontend build, type check, test and development commands regenerate TypeScript types from the exported OpenAPI document. Run `npm run dev --prefix web` alongside the local UI to rebuild the served assets as you edit. The wheel includes the application, its independently cached Preact/Dagre module and local dependency licenses.

The Python client takes the service origin and owner-only bearer file. Durable
submissions return a job receipt by default. Passing `wait_ms` can return the
finished operation's receipt within that time budget.

```python
from pathlib import Path
from skill2workflow.client import WorkflowClient
from skill2workflow.domain.api import Trigger

client = WorkflowClient("http://127.0.0.1:8080", Path("secrets/ingress.token"))
job = client.trigger("workflow_approval_flow", "0.1.0",
                     Trigger(input={}, idempotency_key="review-001"))
print(client.job(job.job_id).status)
```

`client.explain(workflow_id, version)` returns the execution summary for a published version. Use `client.explanation_page(workflow_id, version, node_page=1)` to inspect twenty nodes at a time. Pass its `workflow_checksum` as `expected_checksum` on later pages to bind the read to the same document.

`client.preflight(workflow_id, version, input=example, report_version="0.3.0")` checks the input against the published workflow and the service's HTTP request policy. `client.diff(workflow_id, old_version, new_version)` compares two published versions. `client.promote` accepts an expected current alias version, and `client.deprecate` accepts the observed checksum and alias list. Both return typed receipts.

Use `review = client.review_publication(workflow)` to read the target and candidate checksum. Publish the reviewed candidate with `client.publish(workflow, expected_candidate_checksum=review.candidate_checksum)`. The resulting receipt includes its immutable revision and checksum.

Read the current schedule with `observed = client.schedule(schedule_id)`. Pass that observation to `client.patch_schedule(observed, changes)`, `client.update_schedule(observed, definition)`, `client.set_schedule_enabled(observed, enabled)`, or `client.delete_schedule(observed)`. Each mutation checks the observed configuration revision and next run time. For a guarded edit with an `operation_id`, use `client.schedule_receipt(operation_id)` to confirm the recorded outcome.


### Workspace filter benchmark

With the web development dependencies installed and local Chrome available,
run `node scripts/bench_workspace.mjs 2a432eb` from the repository root.
The benchmark uploads the same 400-run offline fixture into both application
versions in one Chromium process. It alternates seven paired trials after two
warmups. First key to verified result includes a fixed 8 ms gap between
characters. Last key to result and input to next animation frame measure
render timing separately. Chromium's main-thread and script counters report
CPU work during the interaction. The command prints all trial results as JSON.
For a separate diagnostic run, add `--observe-dom`. Its
`last_key_to_matching_dom_ms` measures from the final keydown to observing
the unique matching DOM row. The frame timings still use the next animation
frame where the row can be drawn.
