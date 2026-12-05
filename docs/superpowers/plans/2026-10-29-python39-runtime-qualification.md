# Real supported-floor runtime qualification

## Basis and observed failure

The current project advertises Python >=3.9 and a 3.9/3.14 CI matrix. Recent
local changes pass the primary runtime and real 3.10, but Python 3.9 AST parsing
is not execution evidence. Install a managed interpreter into a new private
temporary directory without changing system/default Python or adding project
runtime dependencies. This loop is backend/build qualification, not UI work.

CPython 3.9.24 on macOS 27.2 arm64 runs the source CLI, OpenSSL and SQLite, but
the original native Quickstart immediately fails during build-venv ensurepip.
Retain the original failure in
`/tmp/skill2workflow-python39.WiuEF7/quickstart/package-diagnostics/` (return code
one, 1,655 stderr bytes, no timeout/capture error/truncation). Do not equate it
with earlier package timeouts or the historical unexplained child failure.

The captured traceback identifies ensurepip's child SIGABRT. Direct execution
of that same copied venv interpreter, even a trivial isolated print command,
reports dyld cannot load @executable_path/../lib/libpython3.9.dylib: that relative
library is absent in the venv. Base-interpreter ensurepip --version succeeds.
The same interpreter's standard python -m venv creates a linked environment and
both pip setup and isolated execution succeed. The stdlib CLI explicitly defaults
symlinks=True on POSIX and False on Windows, while raw EnvBuilder defaults False.

## Test-first fix

Strengthen both existing mocked build journeys to record constructor options.
Package qualification must create two environments with pip/clear and the
platform link choice; reproducible build must use the same choice. Both tests
fail before implementation. Add explicit symlinks=(os.name != 'nt') to the three
constructors, matching the platform CLI default without system packages.
No alternate interpreter fallback, shared-library copying, skipped check,
deadline enlargement or package/DSL/report version change.

Actual Python 3.9 passes all 65 related package/reproducible/concurrency/
Quickstart-supervision/diagnostic cases after the build fix. Corrected native
Quickstart in quickstart-final passes all 22 checks, with return code zero,
zero stderr bytes and no capture error/truncation under the original deadline.
Retain the failed original directory; this pass does not erase it.

## Runtime defect found by the real floor suite

The first actual 3.9 full discovery completes all 2,063 cases without timeout,
but records three failures and three errors in retention/cancellation/CLI
retained-copy paths. Retain full-test-diagnostics-39/ and its 4,904-byte failure
log. The URI-valued run attachment is treated as a literal filename because
its writable parent connection does not request URI handling. This tested
SQLite 3.50.4 has no USE_URI compile option; the primary 3.51.3 build does, which
had hidden the missing flag. The existing readonly planning connections already
enable URI mode and are not changed.

Add a test-first direct purge guard using reserved/Unicode directory names,
checking explicit uri=True, exact escaped mode=ro attachment and a refused
write to the attached run table. Add installed membership assertions for that
case and three existing copy/ledger-disposal cases. Both new guards fail before
the fix. Set uri=True on the writable purge parent connection only. Preserve
all source-copy, policy, eligibility, read-only attachment and publication rules.
The first positive assertion incorrectly omits a fixture's recent failed run;
correct the expected preserved rows (waiting plus recent failed), not production
eligibility. No check is skipped or deadline changed.

Fresh native qualification in quickstart-retention-final passes all 22 checks,
including the four new installed retention cases, under the original deadline
with zero stderr bytes/capture errors/truncation. The relevant 3.9 group passes
34 checks, and its primary-runtime counterpart passes 35. Corrected full 3.9
discovery in full-test-diagnostics-39-final passes all 2,064 tests with status
zero, no timeout, failures, errors, skips, unexpected successes, truncation or
capture errors. Its failure log is empty. The earlier failed full run remains
separate; this is not a rerun of unchanged code or an enlarged budget.

## Additional real-floor qualification

After that full run terminates, actual 3.9 fixed-epoch builds compare equal
across 101 members, with wheel SHA-256
b618aab79810867c8b3892d3578d0016315f70d402db3c5c5d2aa1a1b969d148
in reproducible-39/reproducible-build.json. Bounded service-soak-39 passes three
cycles, 18 unique triggers and four clean cutovers, including SQLite continuity,
replay/conflict checks, audit integrity/consistency and zero stderr. The owned
interrupted-39 drill commits one controlled local provider effect, fences the
execution, preserves the waiting run, makes zero successor calls and performs
no automatic retry; all nine checks pass. This is bounded local evidence, not
general exactly-once or sustained real-team operation.

The system/default Python stays 3.14.2; the managed 3.9 interpreter and all
evidence remain inside the private temporary parent. Primary-runtime native
Quickstart in quickstart-314 passes all 22 checks under the original deadline,
with zero stderr bytes/capture errors/truncation. Both installed retention
modules byte-match final source. Its fixed-epoch pair in reproducible-314 also
matches across 101 members, with SHA-256
62fb9eac8d72eda886efe68cc38a13b505fe7eb09bcc4d0212b7bc94672d6742.

The two runtime pairs are not claimed byte-identical across toolchains: direct
member inspection finds only WHEEL generator metadata and its RECORD entry
differ (setuptools 82.0.1 versus 84.2.1); all package, data and METADATA member
payloads match. The fixed-toolchain reproducibility boundary remains unchanged.
Primary full discovery in full-test-diagnostics-314 completes all 2,064 tests
with zero failures, errors, skips, expected failures or unexpected successes.
The original supervisor has terminated; its retained summary reports passed,
no capture error or truncation, and an empty failure log. All standalone builds
terminated before full discovery began. Existing failed and intermediate
passes stay separate; no original task was replaced or deadline enlarged.

## Limits

This is one observed interpreter/build/host combination, not all Python 3.9
distributions, Linux CI, Windows qualification, upstream security maintenance
or a Production Baseline maturity claim. Linked build environments depend on
the base interpreter remaining available and stable. Existing process-group,
capture, no-skip, exact-count, installation and source-isolation guards remain;
runtime or filesystem failure remains a failure. The broad product goal stays
active, with no commit, remote CI dispatch or release authorized by this loop.
