# Checked regular-file CLI JSON reads

## Basis and evidence

The preceding source-admission loop makes verified progress with all 2,028
tests and the native 22-check Quickstart passing. Source errors no longer
initialize publication state, but the shared JSON reader still performs a
path size check followed by a blocking `Path.open`. A FIFO with no writer,
or a regular file swapped for a FIFO after stat, can hang a command indefinitely.
Existing one-shot schedule reads already check regular files and use optional
nonblocking open; preserve their separate contract rather than changing them.

This backend-only loop hardens shared CLI JSON source arguments. No frontend
skill, new runtime dependency, stdin mode, DSL field or execution rule is needed.
Keep ordinary files, regular-file symlinks, exact 8 MiB inputs, UTF-8 and JSON
types compatible. Previously accepted non-regular source paths now refuse;
document that tightening explicitly rather than claiming universal compatibility.

## Test-first proof

The first ten new reader methods plus the existing growth regression run
before the reader changes: 11 failed assertions and one error. Four isolated
CLI children (validate, JSON/SQLite publication, and post-stat substitution)
time out after three seconds on real FIFOs; subprocess.run kills/reaps them.
Directory/device diagnostics and observed replacement/read/fd checks also fail.
Ordinary/symlink input and the exact limit provide positive controls.

Three additional methods and the installed-membership regression run before
implementation and produce six failed assertions: over-limit growth while
reading, path removal, descriptor tracking across success and decoder failures,
and missing gate membership. The existing growth regression is changed first
from a mocked Path.open stream to a real write immediately after the initial
stat, preserving its behavior across the old and new reader implementations.

## Implementation and scope

The shared reader checks file kind and size, opens read-only with optional
O_NONBLOCK/O_BINARY, checks the actual descriptor's kind/size/identity, and
reads at most max+1 bytes in bounded chunks. It checks descriptor/path metadata
afterward (device, inode, size, mtime_ns), refuses observed changes with fixed
text, and always closes the descriptor before decoding. Oversize checks keep
the existing fixed size message and priority. Source symlinks still follow a
regular target; this is not the stricter no-symlink published-artifact reader.

Require the entire 13-case class in installed qualification. Keep exact-count,
no-skip, original deadlines and all existing cases. Initial related source
CLI/package/startup/publication/concurrency checks pass all 193 tests; a further
42 reader/metadata/graph/DSL/example checks pass after redundant-guard cleanup.
Actual Python 3.10.19 passes 62 file/publication/package/startup/concurrency
checks. Compilation and Python 3.9 CLI grammar pass; grammar is not an actual
Python 3.9 runtime qualification. Documentation navigation and diff checks pass.

Native installed Quickstart in `/tmp/skill2workflow-cli-json-files.Hj1YS3/quickstart/`
passes all 22 checks, including the entire 13-case file class without skips.
Its private package summary records a pass, return code zero, zero stderr
bytes, no capture error and no truncation under the original 60-second package
deadline. The installed CLI byte-matches current source. Its actual console
executable, run outside the repository with PYTHONPATH removed, immediately
refuses a real FIFO publication with exit code one and the fixed regular-file
message, leaving the requested SQLite state path absent.

Full discovery in `full-test-diagnostics/` passes all 2,041 tests with zero
failures, errors, skips, unexpected successes, truncation or capture errors.
The original 240-second supervisor returns status zero without timeout, and
the retained failure log is empty. It starts after native qualification finishes,
without another wheel build in parallel. Completed private evidence is
`/tmp/skill2workflow-cli-json-files.Hj1YS3/full-test-diagnostics/summary.json`.
The standalone synthetic FIFO is removed after verification. Final documentation
navigation and diff checks pass. All prior failure records stay at their
original locations; this local pass does not establish remote CI completion.
The scoped file-read loop is complete and the broad product goal remains active.

## Limits

Nonblocking named-pipe behavior depends on platform support. These tests run on
supported POSIX qualification hosts and retain the existing no-skip gate.
Regular-file I/O can still block on filesystem/kernel behavior. Metadata checks
observe changes, not a lock or hostile-writer-proof snapshot; a writer can act
after the final check or deliberately restore metadata. No general I/O deadline,
ownership policy, no-follow policy or transaction is added. Other source readers,
direct runtime APIs, remote API bodies and publication cleanup keep their own
existing boundaries. The broad product goal remains active.
