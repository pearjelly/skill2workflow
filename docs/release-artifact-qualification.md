# Release Artifact Qualification

Loop 50 turns installability into release evidence. The qualification builds a
real wheel from the source tree, installs that wheel into a separate virtual
environment, and runs the installed product from a directory outside the
repository.

## Evidence Command

```bash
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke
```

The command creates two isolated environments:

- `build-venv` contains the packaging toolchain and builds exactly one
  `skill2workflow-*.whl` artifact;
- `venv` installs only that wheel with `--no-index --no-deps` and runs the
  installed console script.

Runtime checks execute under `PYTHONNOUSERSITE=1` with `PYTHONPATH` removed.
They run from `isolated/`, not from the checkout, and verify package metadata,
workflow validation, production-module imports, and help for the minimum
release command set: publish/run, service, recurring dispatch, backup/restore,
state upgrade, retention, cancellation, and operator snapshot export.
The installed command set also includes the protected `service-resume`,
`service-cancel`, redacted `service-show`, bounded `service-runs`, bounded
`service-run-page`, bounded
`service-audit-events`, bounded
`service-recurring-schedules`, bounded `service-recurring-dispatches`, bounded
`service-workflow-artifacts`, bounded `service-backup-readiness`, bounded
`service-backup-inventory`, bounded `service-backup-inventory-page`, bounded
`service-backup-retention-plan`, bounded
`service-retention-readiness`, bounded
`service-operational-readiness`, bounded
`service-probe`, bounded `service-wait`, bounded `service-audit-integrity`, bounded
`service-runtime-info`, protected
`service-workflow-release-preflight`, protected `service-workflow-publish`, protected
`service-workflow-promote`, protected
`service-workflows`, protected
`service-workflow-diff`, protected
`service-workflow-deprecate`, protected
`service-trigger`, protected
`service-schedule-enable`, `service-schedule-disable`,
`service-recurring-schedule-add`, `service-recurring-schedule-update`,
`service-recurring-schedule-delete`, and
owner-only `service-support-bundle` operator
clients.

The qualification also copies the public approval-flow `SKILL.md` fixture into
`isolated/` and invokes the installed `compile --output … --review` command.
It requires the output file to validate as Workflow DSL and requires the review
to have the exact source-free schema, bounded non-negative counters, and only
the documented finite notice codes. It does not retain or print Skill source,
resolve credentials, publish, or execute a workflow.

It also runs installed `authoring-export` into a fresh private local directory.
Qualification requires the exact four-file artifact set (Workflow DSL,
LiteGraph view, source-free review, and checksum manifest), validates the
exported Workflow DSL, and confirms no `SKILL.md` is copied. This remains a
local authoring operation: it does not publish, execute, or resolve a
credential.

The installed `authoring-verify` command must then accept the exported set
with its exact value-free verification result.
The installed `authoring-bundle` command must create and the normal
`bundle-verify` command must accept the resulting portable Bundle.

The installed process-section compilation drill requires both CLI and local UI
compilation to keep the top-level Skill identity and decode a folded description
despite nested metadata with colliding names. It verifies original step source
lines, gates and resulting DSL validation as well; module imports or source
markers alone do not qualify frontmatter compatibility.

The installed compile-recovery drill additionally requires ten actual CLI/API
cases: four finite diagnostic refusals, two exact legacy refusals, invalid
opt-in rejection, corrected API success, and refused/corrected CLI compilation.
It checks no-store, source-free bounded evidence and absence of API filesystem
effects. Incomplete evidence fails the package gate. The artifact CI separately
runs `scripts/skill_compile_recovery_smoke.py --executable … --browser-module-tests`
to render all four actual installed reports through the served editor and
pinned vendor modules. No source-backend substitution or silent skip qualifies
that installed path; Node remains development tooling only.

The same mandatory installed `--browser-module-tests` flag also executes
`tests/test_draft_load_ownership.cjs` against those actual served app/vendor
bytes. It requires latest JSON/example/Skill intent, late body/error/fallback
suppression, immediate cross-source invalidation, uncommitted-form and layout
edit fencing, current JSON recovery and the no-fetch-cancellation fallback.
An older installed module that lacks the ownership behavior must fail this gate
even when the source module passes; source markers are not qualification.

The mandatory installed `scripts/preflight_input_boundary_smoke.py` journey
compiles and publishes through the selected CLI, accepts exact-limit ASCII and
multibyte input, rejects over-limit/expanded canonical input, checks Bundle
parity and preserves run/audit inventory after refused work. An exact-limit
trigger must reach its human gate. All eight checks must pass with source
imports disabled; no help-marker or partial report qualifies this boundary.

The mandatory installed `scripts/skill_version_smoke.py` drill requires ten
actual path checks for source-declared Workflow versions: default/explicit CLI
compilation, two verified authoring sets, backed-up repair with preview, Bundle
diff, two-version publication, immutable-conflict preservation, version-pinned
waiting/approved/rejected runs, custom quickstart, the local editor compile
route, and invalid-source refusal without output creation. All commands run
outside the checkout with source imports disabled. Every check must be exactly
true; incomplete evidence or truthy placeholders fail package qualification.
It uses synthetic manual steps only and makes no provider/credential call.

The installed command set also includes `ui`. The qualification starts it with
its fixed public asset inventory and requires a separate ten-case static-boundary
drill. That drill creates a synthetic private neighbor in the disposable wheel
installation, proves GET/HEAD exclude it, checks fixed refusals and editor
redirects, and removes the neighbor afterward. The selected installed CLI runs
outside the checkout with source imports disabled. Incomplete refusal evidence
fails the package gate.

The installed draft-input drill requires all eight schema-reason codes and
paths alongside its original five input/module cases. In the release-artifact
CI job, `--browser-module-tests` additionally requires Node regressions against
the installed helper's served `input-review.js` and its real reports. A source
module marker alone cannot qualify the error explanations. Node is development
qualification tooling; ordinary Python-only installation remains unchanged.

The qualification also starts the installed `ui` with
the source checkout unavailable, fetches `/web/index.html`, and checks that the
static editor, interactive control script, and example assets were carried into
the wheel's data area.
It then starts a second once-only installed UI process and submits the copied
public Workflow DSL to its fixed local validation route, requiring the exact
valid, value-free validation result and `no-store` response.

Before the command checks, the smoke runs the installed console script's
`--version` flag and requires an exact match with the wheel metadata. This
keeps support reports and upgrade checks tied to the artifact that is actually
being executed.

The installed command set also includes local `service-token-rotate`; package
qualification runs it against the generated bootstrap workspace and verifies
that the new token is usable while neither token value appears in command
output.

The qualification also starts a strict loopback fixture and makes the installed
`control-snapshot` command perform one authenticated live fetch. It verifies the
fixed endpoint, protected token-file path, bounded schema, empty standard output,
and owner-only `0600` artifact from outside the source checkout. It also runs
the installed `systemd-unit` command against a fixed-port copy of the secure
bootstrap configuration, checking the generated unit's permissions, journal
output directives, state-only write path, sandboxing, and secret redaction.

The wheel is also passed through `scripts/release_manifest.py`. The
qualification writes `release-artifact-manifest.json` under its work directory
and reports the archive SHA-256, member SHA-256 hashes, member count, and
manifest status. The manifest is a public, value-free integrity companion; see
[`release-artifact-manifest.md`](release-artifact-manifest.md) for the schema
and independent verification sequence.

The same qualified wheel is passed through `scripts/release_sbom.py`. The
qualification writes `release-artifact-sbom.json` with an SPDX 2.3 package,
one SHA-256 entry per wheel member, and `CONTAINS` relationships. Its document
comment binds the SBOM to the archive SHA-256, and the generator inherits the
manifest's fail-closed private-content and zero-runtime-dependency boundary;
see [`release-artifact-sbom.md`](release-artifact-sbom.md).

The release path also runs `scripts/reproducible_build.py`. It builds the
checkout twice with a fixed `SOURCE_DATE_EPOCH`, compares the wheel bytes and
release manifests, and writes `reproducible-build.json` as public evidence;
see [`reproducible-builds.md`](reproducible-builds.md) for the exact inputs and
review boundary.

Before installation, the qualification opens the wheel itself. It requires
the byte-for-byte official Apache-2.0 license under the single `dist-info`
directory, pinned by SHA-256, verifies the name, version, license expression,
and Python compatibility metadata, and allows only the `skill2workflow`
package, its `dist-info` content, and the exact packaged UI/example data area.
It rejects private or state artifacts
such as Pilot evidence, secret directories, SQLite databases, tokens, keys,
JSONL state, bytecode, and unexpected top-level trees.

The inspected METADATA also carries canonical Homepage, Documentation,
Repository, Issues, Changelog, and Security project URLs plus classifiers for
Python 3.9 through 3.14. The CI matrix proves the supported floor and current
stable endpoint; the classifiers make the same compatibility intent visible
to package-index users, while the extra links expose release history and the
private vulnerability-reporting policy directly from the package record.

An editable install remains useful for development, but it is not release
artifact evidence because imports may still resolve from the checkout.

## Check build tools before an offline run

On a connected machine with the target Python version, download trusted binary
wheels for the two build tools. Keep this directory separate from the smoke
and reproducibility work directories.

```bash
wheels="$HOME/.cache/skill2workflow/build-wheels"
python3 -m pip download --only-binary=:all: --no-deps --dest "$wheels" "pip>=23.1" "setuptools>=77.0.1"
```

Copy the wheels to the offline host. Set the absolute path there and check it
with the interpreter that will run qualification.

```bash
export SKILL2WORKFLOW_BUILD_WHEELHOUSE="$HOME/.cache/skill2workflow/build-wheels"
python3 scripts/package_smoke.py --check-build-tools "$SKILL2WORKFLOW_BUILD_WHEELHOUSE"
```

The check installs pip and setuptools into a temporary environment, runs
`pip check`, imports the backend and prints the installed versions as JSON.
Keep the variable exported for package qualification, the Quickstart smoke
test or reproducible builds. These pip operations use only the selected local
wheels, with package indexes, pip configuration and caching disabled. Missing
or incompatible wheels cause a failure. Unset the variable to use the default
build-tool installation.

## Release Preflight

`scripts/release_preflight.py` includes the wheel qualification in its default
verification commands. The release pull-request workflow watches the package
smoke, packaging tests, release tests, metadata, and release inputs so those
changes cannot bypass artifact verification.

The package metadata classifier is aligned with the documented Self-hosted
Beta maturity. The package version and Workflow DSL compatibility line remain
unchanged until a separately approved release is prepared.

## Boundary

This qualification does not upload a package, create a tag, publish a GitHub
Release, sign an artifact, attest a source commit, compare independent
builders, or certify every supported operating system and Python version. The
manifest, SPDX SBOM, and fixed-epoch reproducibility evidence are public
integrity/inventory/review companions, not signatures, trusted key
attestations, or registry publication.
