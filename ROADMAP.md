# Roadmap

## Current maturity

**Self-hosted Beta.** The checkout requires Python 3.10+ and includes unreleased
changes since the published `v0.1.0` package. Production Baseline qualification
requires sustained operating evidence from a deployment.

The compiler translates Agent Skills into Workflow DSL, the execution contract. The bundled workspace edits that DSL
and uses the same authenticated service API as the CLI. The approved architecture
plan and its measured acceptance criteria are linked below.

## Available now

- DSL `0.1.0` and `0.2.0` remain supported. DSL `0.3.0` adds parallel branches,
  bounded iteration, sub-workflows, compensation, signals, timers and approval forms.
  [Durable execution](docs/durable-execution.md)
- Operators can configure structured model adapters and allowlisted MCP tools.
  Assisted compilation creates a draft for checksum-bound review.
  [Connectors](docs/connectors.md)
- SQLite stores workflow revisions, checkpoints, audit events and schedules in one
  WAL database. JSON exchange and copy-on-write migration serve existing workspaces.
  The PostgreSQL extra supports multiple service replicas.
  [Service guide](docs/service.md)
- The offline workspace supports topology editing, input preflight, publication,
  live events and approval decisions. [Installed workspace](docs/installed-ui.md)

## Next goals

The active refactor still has code-size, coverage and end-to-end CI time gates.
The acceptance record lists the measurements and reproducible commands.
[Approved refactor plan](docs/architecture-refactor-10x-plan.md) ·
[Acceptance record](docs/architecture-refactor-status.md)

| Goal | Exit criteria |
| --- | --- |
| Runtime qualification | Meet every performance, compatibility and size gate in the approved plan. |
| Broader Skill coverage | At least 40 licensed Skills, 100% expected type accuracy, zero false human gates and 65% enforced coverage, with independent expectations. |
| Live provider qualification | Run a fixed business task set with real provider credentials, structured results, failed-output handling and recovery. |
| Production Baseline | Collect 30 consecutive days of team operating evidence, including incidents, restart and backup/restore. |

## Evidence and history

Delivery loops 1–285 are preserved in the [history archive](docs/loops/history.md).
The [improvement ledger](docs/improvement-implementation.md) records T0–T14,
tests and installed-artifact evidence. The [task guide](docs/README.md),
[API reference](docs/api-reference.md) and [command reference](docs/reference.md#command-reference)
are the current contributor and operator entry points.

Changes to published Workflow DSL require compatibility tests or a reviewed, versioned migration.
