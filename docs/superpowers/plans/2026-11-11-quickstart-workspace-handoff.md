# Retain the first-run workspace identity through Quickstart

Quickstart used to close the service bootstrap's directory descriptor and
open a new descriptor by name before publishing the bundled/custom workflow.
Replacing the root at that handoff let a later failure delete an unrelated
replacement. Moving the root after the initial run also produced a success
report with paths pointing at the wrong workspace. Temporary-directory
fixtures reproduced both outcomes. Ctrl+C bypassed the existing cleanup path.

Keep one provisioning context and the original directory descriptor through
service setup, publication and initial run. Compare the pin with the identity
observed at creation; never authorize cleanup using a mismatched pin. Check
the path at phase boundaries and before returning success. Handle an
interrupt during provisioning with the same conservative cleanup, returning
130 and adding the existing fixed warning when ownership or cleanup cannot
be confirmed. Keep the first-run no-effect approval boundary, result schemas,
normal arguments, and public Python signatures unchanged.

Acceptance verifies a replacement at the descriptor open, at the bootstrap
handoff and after a real local waiting run. It also checks interruption with
and without a usable pin, failure preservation and descriptor closure.
Qualification runs those cases against installed code. This is an observed
identity fence, not an atomic directory publication or a defense against
hostile concurrent renames; keep using a trusted, stable parent.

Before the correction, the handoff test lost its unrelated-data canary, the
post-run test returned exit zero, and the interrupt escaped the CLI. The
focused source suites passed 121 tests after the fix. Python 3.9.6 passed 71
bootstrap/preview/approval checks plus four targeted Quickstart checks. A
separate process receiving a real SIGINT during publication exited 130 with
empty stdout, fixed stderr, and the still-owned temporary workspace removed.

Supervised full discovery passed all 2,273 tests, including installed
Quickstart and wheel qualification, without failures, errors, skips,
capture errors, or timeout under the unchanged 240-second deadline. The
private summary is
`/tmp/skill2workflow-quickstart-workspace-handoff-full-20261111/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI,
release, or maturity change is claimed.
