# Unambiguous JSON at fresh HTTP admission

## Scope

Close the discrepancy between strict raw CLI/file admission and HTTP requests:
duplicate object fields, including equal or escaped-equivalent names, must be
rejected before a service operation, local compilation/validation or UI proxy
forwarding can interpret the last value as authoritative. Preserve each route's
existing malformed-JSON response and authentication/readiness/body limits.

Use the existing unique-object rule with a transport-specific malformed-JSON
exception so every route retains its fixed error vocabulary. Leave the already
strict draft preflight parser unchanged. Preserve all valid JSON value types,
numeric behavior, independent scopes, Unicode, Workflow DSL, request/response
versions and historical storage readers. No runtime dependency, UI presentation,
automatic recovery, remote dispatch, release or maturity change.

## Acceptance and verification

Add regression tests before implementation: direct Webhook no-trigger rejection;
actual authenticated approval refusal with the gate still waiting and a single
corrected decision; actual service trigger/release/preflight no-business-write
rejection; real local helper/proxy no-forwarding rejection and corrected-file
validation; valid types/scope fidelity; imported-module HTTP reader inventory.
Require this complete class in isolated installed-wheel qualification.

Run the related service/Webhook/UI/JSON/package tests on the primary interpreter
and actual Python 3.9. Run one fresh native 22-check installed Quickstart, then
full discovery under the existing 240-second supervisor without overlapping a
standalone build. Keep original failures separate from corrected passes. Run
documentation, secret-hygiene and diff checks. Record observed scope, not a
general security, remote CI or Production Baseline completion claim.

## Evidence

Private evidence root: `/tmp/skill2workflow-http-json.NUuvz1/`.
The first seven-case red run retains 27 failures and one assertion-path error:
the old decoder actually consumes the contradictory approval, making the later
corrected-decision lookup fail. Split that lookup into explicit status/result
assertions before implementation. The corrected red-assertions run retains 28
failures, zero errors/skips, no capture error/truncation. It proves last-value
approval, trigger, publication and proxy behavior; the reader inventory finds
30 unguarded HTTP JSON reads.

Add a transport hook that delegates to the existing unique-object rule and
raises source-free JSONDecodeError for the existing malformed-body handlers.
Wire all 30 reads; leave service configuration, historical-state and the already
strict draft-input reader untouched. No branch's operation rules are changed.
The first post-fix group exposes a mistaken new test expectation: trigger
normalization already sorts keys. Check raw decode order separately and retain
canonical trigger ordering rather than changing production. Add a direct
source-free exception check. All eight focused tests then pass (seven new
methods plus the strengthened installed-membership case).

The primary runtime passes 252 related service/Webhook/UI/JSON/package cases.
Actual CPython 3.9.24 passes 53 related cases, including the complete new HTTP
class and installed-membership guard. Both interpreters compile the changed
runtime, qualification and test files. Documentation navigation, example secret
hygiene and diff checks pass.

Fresh native Quickstart in quickstart/ passes all 22 checks. Its original
60-second package supervisor reports return code zero, zero stderr bytes and
no capture error/truncation. The wheel's complete installed HTTP test class is
mandatory, not optional or skipped; all four affected installed runtime modules
byte-match source. No standalone wheel build overlaps full discovery.

Full discovery in full-test-diagnostics/ terminates with status zero and
timed_out=false under the original 240-second supervisor. Its authoritative
summary records all 2,071 tests passing, with zero failures, errors, skips,
expected failures, unexpected successes, capture errors or truncation and an
empty failure log. Original red evidence remains separate. No owned runtime,
helper, upstream fixture, package or full-test process remains live.

This scoped request-admission hardening is complete. The broader product goal
stays active and project maturity stays Self-hosted Beta. These are local
synthetic and installed-package results, not remote CI, a release, real-team
operating evidence or a general security/Production Baseline certification.
