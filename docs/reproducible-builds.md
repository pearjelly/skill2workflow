# Reproducible Release Builds

Loop 150 adds a small, dependency-free proof for the release wheel. It builds
the current checkout twice in a fresh virtual environment, with the same fixed
build inputs, and requires both the wheel bytes and the release manifest to be
identical.

## Evidence command

```bash
python3 scripts/reproducible_build.py \
  --work-dir /tmp/skill2workflow-reproducible-build
```

The command creates an isolated build environment, installs the minimum
packaging toolchain, and invokes `pip wheel --no-deps --no-build-isolation`
twice.

Each invocation uses a fresh setuptools build directory and a fresh output
directory. You need not delete `build/lib` from your checkout. Two matching
wheels are not sufficient on their own: the runtime module names must match
`src/skill2workflow`, and each module and shipped UI, schema or example file
must match its current source. A deleted module left over in an old build,
a missing new module, or stale asset bytes cannot earn new evidence. Both
builds still use the real checkout; setuptools may refresh its package metadata.
Keep the source stable while the command runs.

For an offline build, [prepare and check the build tools](release-artifact-qualification.md#check-build-tools-before-an-offline-run)
and keep `SKILL2WORKFLOW_BUILD_WHEELHOUSE` exported for this command. Both
release gates then select pip and setuptools from the same trusted local
wheels. Neither wheel build consults an index, the pip cache, or user pip
configuration. The fixed seed, timestamp and locale still apply. The evidence
file does not disclose the wheelhouse path or make a toolchain authenticity
claim.

The temporary environment follows `python -m venv` platform defaults: POSIX
uses links to preserve standalone Python loader-relative library paths;
Windows keeps copies. It does not enable system site packages. Keep the base
interpreter stable while the builds run. This changes neither the required
wheel inventory nor the equality/evidence contract, and does not bypass
environment failures.

Each build receives the same value-free environment:

- `SOURCE_DATE_EPOCH=946684800` (2000-01-01T00:00:00Z by default)
- `PYTHONHASHSEED=0`
- `TZ=UTC`
- `LC_ALL=C` and `LANG=C`

Use `--source-date-epoch` to review another Unix timestamp between 1970 and
2100.

Choose a new or empty dedicated directory outside the checkout. A default
rerun resets it only if it still has this gate's exact
`.skill2workflow-reproducible-build-smoke` marker. An unmarked directory
from an older version, a package-smoke directory, a symlink, and a repository
or home ancestor are refused. Keep old results and choose a fresh path
instead of adding a marker manually.

The gate holds an exclusive local lease through both builds, comparison and
the evidence write. If another run owns it, wait or choose a different
directory; do not remove the lock. With `--no-reset`, existing files are
kept and the run refuses to start if a managed output (`build-1`, `build-2`,
`build-venv`, `isolated` or `reproducible-build.json`) already exists.
Refusal leaves earlier results intact. Treat a successful command exit, not
the presence of an evidence file, as confirmation that this run finished.
As with package smoke, keep the directory and its parent stable; the lease
coordinates participating local runners, not untrusted writers.

Each wheel build uses a fresh backend directory and output directory. Both
package qualification and the reproducibility check compare packaged Python
modules, UI assets and examples with the checkout by path, size and SHA-256.

For offline builds, set the absolute `SKILL2WORKFLOW_BUILD_WHEELHOUSE` path as
described in the [offline build-tool check](release-artifact-qualification.md#check-build-tools-before-an-offline-run).
Both builds use that wheel directory and the same fixed build environment.

## Public evidence

On success the command writes `reproducible-build.json` with schema
`skill2workflow-reproducible-build-0.1.0`. It contains the fixed source date,
the wheel filename, archive SHA-256, member count, the two-build comparison,
and the build environment. It never contains source contents, credentials,
workflow input, or private state. The file is written atomically with mode
`0644`.

The evidence is a review companion, not a signature. A reviewer can rerun the
command, compare the recorded archive digest, and inspect the corresponding
`release-artifact-manifest.json` and SPDX SBOM from package qualification.

## Release integration

The default release preflight runs this check after the isolated package smoke.
The CI `artifact-gates` job repeats it on Python 3.14. Contributors can run the
same command locally before opening a release or packaging change.

## Boundary

This proves byte equality for two builds of one checkout under one fixed
toolchain and environment. It does not sign artifacts, attest a source commit,
verify every operating system or Python implementation, compare independent
builders, upload to a registry, or claim hosted supply-chain security. Those
controls remain separate release decisions.
