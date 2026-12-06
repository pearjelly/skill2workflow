# skill2workflow

**Compile Agent `SKILL.md` files into controlled, durable workflows.**

`skill2workflow` is an open-source, self-hosted runtime for teams that need
to review and run agent workflows with human approval, durable state and audit
evidence. Compile a Skill into Workflow DSL, inspect it in the visual editor,
and publish an immutable version for execution.

[Quickstart](#fastest-controlled-journey) · [Editor](#use-the-editor) ·
[Documentation](docs/) · [Examples](docs/examples.md) ·
[Contributing](CONTRIBUTING.md) · [Roadmap](ROADMAP.md)

![Workflow editor showing a compiled workflow and its validation results](docs/assets/skill2workflow-editor.jpg)

## What You Can Do

- **Compile and validate:** turn a supported `SKILL.md` into an inspectable
  [Workflow DSL](docs/workflow-dsl-contract.md) artifact.
- **Review visually:** inspect and edit workflows in a bundled topology editor;
  the DSL remains the execution source of truth.
- **Keep a human in control:** pause at approval gates and explicitly approve
  or reject a waiting run.
- **Run durably:** publish immutable versions, persist state in SQLite, and
  inspect runs, audit events and recovery information.
- **Connect deliberately:** configure explicit HTTP actions, input contracts,
  credential handles and runtime policies.

The controlled loop:

```text
SKILL.md -> Skill IR -> Workflow DSL -> Immutable publication
Authenticated service -> Durable run -> Human decision -> Audit / recovery
```

**Status: Self-hosted Beta.** This checkout runs on Python 3.10+.
SQLite is the default for a single service. The PostgreSQL extra supports multiple
replicas. Operators can configure tenant workspaces and role-based access.
After an interrupted external call, the default recovery policy requires operator
review. Replayable operations must declare their side effects.
[Crash recovery](docs/durable-execution.md)
[Deployment guide](docs/service.md) · [Refactor acceptance record](docs/architecture-refactor-status.md)

## Fastest Controlled Journey

The source build requires Python 3.10+, Node 22.12+ and npm. The released wheel
and sdist include the built workspace and need only Python. Choose a new, unused
workspace path. Clone the repository,
install from the checkout, and start the bundled example:

```bash
git clone https://github.com/pearjelly/skill2workflow.git
cd skill2workflow
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements-runtime.txt
python scripts/workspace_assets.py
python -m pip install .
skill2workflow quickstart \
  --root /tmp/skill2workflow-quickstart \
  --port 8080 --format text
```

Use a trusted parent and keep the workspace path stable during setup and
failure cleanup. The bundled example is compiled, published into SQLite and
**stops at a human gate**. It makes no external connector call. The command
never overwrites an existing root and never prints the generated ingress secret.

Ordinary steps and text-only verification nodes record progress; they do not
execute the described work or check results. A hard-gate declaration is also
descriptive: use a human gate to pause for approval and an explicit connector
for an automated action or check. A completed run alone does not prove that
the described business work was done.

The terminal handoff prints commands to inspect the waiting run, compare
[what approval or rejection can release](docs/quickstart.md#see-what-this-gate-can-release),
then decide explicitly and check or start the service. Inspect the redacted
run and review the business request before choosing a decision. For automation,
omit `--format text` to get the existing JSON with `status: "ready_for_review"`,
`run_status: "waiting"` and `operator_commands` arrays. The
[installed controlled quickstart](docs/quickstart.md) covers both formats and
how to get fresh commands for a later gate. After deciding, [find a past gate by run ID](docs/run-detail.md#find-gate-visits-by-run-id) and [trace its attempts](docs/run-detail.md#trace-one-recorded-decision).

Want to see an approval actually release an HTTP request? Run
`skill2workflow rehearse two-stage-http` after installing. The
[interactive walkthrough](docs/examples.md#rehearse-two-approvals-locally) gives you two
decisions and shows what its local receiver got. No API account is needed.
To see why a 200 response can still fail a workflow, try the
[HTTP result-check rehearsal](docs/examples.md#rehearse-an-http-result-check).
For a POST that writes before returning 503, [try a provider-deduplicated retry](docs/examples.md#rehearse-a-post-after-an-ambiguous-response).

To preview your own controlled Skill and non-secret business input, use
another unused absolute root:

```bash
skill2workflow quickstart \
  --root /tmp/skill2workflow-custom \
  --skill /absolute/path/to/SKILL.md \
  --input /absolute/path/to/input.json \
  --port 8080 --dry-run --format text --execution-notes
```

This preview creates no workspace, run or token. Execution notes distinguish
recorded steps from HTTP calls and human decisions; they do not run the workflow.
Remove `--dry-run` and `--execution-notes` only after reviewing the result.
A custom Skill must reach a real human gate before any non-manual connector on
its initial success path; quickstart never inserts approval into an uncontrolled
process. Omit `--input` only when `{}` satisfies the contract and required mappings.

For executable result checks, [declare HTTP JSON assertions](docs/http-json-assertions.md).
For API calls, [declare HTTP actions](docs/skill-http-actions.md) and
[typed trigger inputs](docs/skill-input-contracts.md). Review endpoints,
credential handles and response retention before approval.

## Quickstart

### Installed wheel quickstart

Already have a reviewed wheel? Install it with `python -m pip install /path/to/skill2workflow.whl`
and use the same `quickstart` command above. To try a [bundled Skill](docs/examples.md#preview-a-bundled-skill)
without a checkout or intermediate file, add `--example approval-flow --dry-run`.
For a build that predates the
terminal format, omit `--format text`. See the [complete guide](docs/quickstart.md)
for the non-overwrite boundary, custom input and authenticated second trigger.

### Source-checkout contributor demo

```bash
python3 scripts/demo_bootstrap.py --work-dir /tmp/skill2workflow-demo
```

This **contributor demo automatically resumes its example gate** and resets
its work directory by default. It is not the operator approval journey above.
Use `--no-reset` to keep existing files. See [Contributing](CONTRIBUTING.md)
for tests and [examples](docs/examples.md) for repeatable scenarios, including source Skills you can copy with `skill2workflow example-skill`.
Use a new, empty or previously demo-marked directory; unrelated non-empty
directories and directories already in use are refused before writes.

## Use The Editor

```bash
skill2workflow ui --port 4173
```

Open [the workspace](http://127.0.0.1:4173/web/). Load a bundled example,
select a local SKILL.md or import a saved DSL or LiteGraph file. Edit nodes
and connections in **Topology**, or edit the whole workflow in **Source**.
Choose **Check input** to run a preflight against the draft. Use **Save DSL**
and **Save graph** to download a pair that can be checked by the CLI.
[Open a verified Bundle in the editor](docs/workflow-bundles.md#open-a-received-bundle-in-the-editor).

To see [which Skill lines record progress, wait for approval or attempt a
request](docs/workflow-explanation.md#review-a-skill-before-saving-a-workflow),
run `skill2workflow explain --skill SKILL.md --format text --execution-notes`.
Then use `skill2workflow preflight --skill SKILL.md --http-request-checks --format text`
to check HTTP readiness; neither command needs an intermediate file.
Try the [repair walkthrough](docs/workflow-preflight.md#check-a-skill-before-saving-a-workflow) with a bundled example.
Before publishing, [compare two Skill revisions or saved DSL drafts](docs/authoring.md#compare-two-local-drafts).
For Markdown, `skill2workflow diff --skills before.md after.md --format text`
shows the affected source lines and their dispatch behavior. See [authoring](docs/authoring.md) and [installed UI](docs/installed-ui.md).
Live operational views require an explicit service origin and protected token
file; the token is not sent to the browser.

### Developer verification

From the repository root, run the test suite and compile, validate, and visualize
the approval-flow example.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m skill2workflow.cli compile examples/skills/approval-flow/SKILL.md -o /tmp/skill2workflow-workflow.json
PYTHONPATH=src python3 -m skill2workflow.cli validate /tmp/skill2workflow-workflow.json --format json
PYTHONPATH=src python3 -m skill2workflow.cli visualize /tmp/skill2workflow-workflow.json -o /tmp/skill2workflow-litegraph.json
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and contribution lanes.

## Visual Overview

### Local Control Plane And Audit Trail

![Control-plane snapshot with workflow, run and audit evidence](docs/assets/skill2workflow-control-plane.jpg)

Inspect exported snapshots, or connect the installed UI to one authenticated
service for bounded live inspection and explicit operator actions.

### System Design

![Parser, compiler, editor, executor and control-plane architecture](docs/assets/skill2workflow-system-design.svg)

## Why This Exists

Skills describe how an agent should work. Operational workflows also need
enforced ordering, durable state, approval, retries, versioning and an audit
trail. This project makes those controls explicit and inspectable.

Compilation is conservative. It does not turn arbitrary prose into trusted
business automation or execute embedded shell/code examples. Review inferred
manual steps and use explicit supported declarations for approvals, HTTP calls,
input contracts and versions.

## Current Product Boundary

| Task | Supported path |
| --- | --- |
| Write and review a process | [Skill input contract](docs/skill-input-boundary.md), [authoring](docs/authoring.md), [examples](docs/examples.md) |
| Test business input without running | [Workflow preflight](docs/workflow-preflight.md), including the canonical 1 MiB input limit |
| Publish an edited Skill as a new immutable version | [Skill workflow versions](docs/skill-workflow-versions.md), [workflow releases](docs/workflow-releases.md) |
| Share reviewed local artifacts | [Workflow bundles](docs/workflow-bundles.md) with digest verification, [optional HTTP checks before a run](docs/workflow-bundles.md#require-http-checks-before-creating-a-run), and separate execution consent |
| Deploy one team instance | [Secure service bootstrap](docs/service-bootstrap.md), [go-live checklist](docs/go-live.md), [Docker](docs/docker-self-host.md), [systemd](docs/systemd-service.md) |
| Approve, trigger and schedule | [Human approval](docs/human-approval.md), [triggers](docs/triggers.md), [recurring scheduling](docs/recurring-scheduling.md) |
| Route structured business results | [Decision/data contracts](docs/workflow-dsl-contract.md#decisions-and-data-in-020), [Agent adapter protocol](docs/connectors.md#agent-connector-protocol) |
| Diagnose and recover | [Service Doctor](docs/service-doctor.md), [run detail](docs/run-detail.md), [backup/restore](docs/backup-restore.md), [interrupted recovery](docs/interrupted-recovery.md) |
| Extend integrations safely | [Connectors](docs/connectors.md), [credentials](docs/credential-boundary.md), [runtime policy](docs/runtime-policy.md) |

Store business input in the workspace and keep secrets behind credential handles.
Existing JSON workspaces can be imported into a fresh SQLite directory. Use
`state-upgrade` for a legacy SQLite layout. External calls with uncertain
side effects require operator reconciliation. Public ingress requires a TLS
terminator. [Service guide](docs/service.md) · [Recovery behavior](docs/durable-execution.md)

For a task-oriented route through all features, use the
[documentation guide](docs/README.md); the [complete guide reference](docs/reference.md)
covers individual contracts, command boundaries and evidence.

## Architecture

The approved five layers are:

1. Skill Ingestion / Parser
2. DSL Compiler / Validator
3. LiteGraph Editor
4. Durable Executor
5. Enterprise Control Plane

Published workflow versions are immutable. SQLite or PostgreSQL persists
run checkpoints, events, approvals and audit evidence. The executor uses the
published DSL to choose what runs next. [DSL contract](docs/workflow-dsl-contract.md) ·
[Compatibility policy](docs/workflow-dsl-compatibility.md)

## Repository Layout

```text
src/skill2workflow/   Python runtime and CLI
web/                 Packaged editor and control-plane inspector
examples/            Skills, workflows, connector fixtures and observability
schemas/             Versioned JSON contracts
tests/               Python and editor behavior tests
scripts/             Contributor and release qualification tools
docs/                Task guides, contracts, specs and delivery evidence
CONTRIBUTING.md       Setup, tests and contribution workflow
ROADMAP.md           Current maturity, goals and exit criteria
```

## Roadmap

The project remains in Self-hosted Beta. This checkout adds DSL 0.3, structured
model and MCP adapters, multi-replica execution and an offline topology editor.
The roadmap tracks refactor acceptance and operational qualification.
[Current goals](ROADMAP.md) · [Acceptance record](docs/architecture-refactor-status.md) ·
[Completed loops 1–285](docs/loops/history.md) · [Loop 40 pilot evidence](docs/pilot-evidence/loop-40/)

## Community

Questions and bug reports are welcome in [GitHub Issues](https://github.com/pearjelly/skill2workflow/issues).
See [Support](SUPPORT.md), [Security](SECURITY.md), [Governance](GOVERNANCE.md),
the [Code of Conduct](CODE_OF_CONDUCT.md), and the [Changelog](CHANGELOG.md).

## License

[Apache-2.0](LICENSE).
