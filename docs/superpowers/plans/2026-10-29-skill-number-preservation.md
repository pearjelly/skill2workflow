# Preserve Skill JSON Number Intent

## Evidence and direction

The previous iteration fixes response-number comparison and passes 1,958 tests,
plus the isolated wheel and eight real installed HTTP cases. The next source
journey still reproduces a separate loss of author intent: declarations of
`9007199254740993.0`, `0.10000000000000001` and `1e-9999` compile as different
numbers. The shared source JSON reader affects assertion expectations, HTTP
request bodies and trigger-input constraints.

Preserve numeric meaning in new Skill compilations. Keep ordinary integers and
canonically round-trippable floats unchanged. If a decimal would change as a
float but is an integer mathematically, produce its exact integer instead.
Otherwise refuse rather than round or underflow. This is not arbitrary-decimal
DSL support: existing plain JSON DSL readers, direct Python IR, published
artifacts and execution schemas remain unchanged. They cannot recover precision
that was already lost upstream. Browser safe-number restrictions still apply.

## Implementation and acceptance

Reuse the bounded source token and decimal-key comparison. Conversion must not
expand a huge exponent: retain the existing finite-range check and add an
independent 4,096-digit integer expansion guard. Within the existing finite
float range, a converted integer has at most 309 digits. Response parsing stays
separate so a tiny nonzero response remains a valid mismatch against zero.

Keep library declaration error text and all existing HTTP diagnostic versions.
Carry a validated original line privately to one fixed CLI recovery message;
do not echo values, property names, source excerpts, exception text or paths.
The existing HTTP compile endpoint keeps its fixed refusal/generic diagnostic.
No frontend asset, new diagnostic schema, API route or dependency is needed.

Tests precede parser/CLI/package changes. Cover exact positive/negative integer
conversion across all three declaration kinds, ordinary float/type/string
preservation, fractional rounding, underflow, huge exponents, expansion/token
bounds, source line mapping, malformed diagnostic evidence and old generic
diagnostics. Parse, compile, private authoring export and quickstart preview
must refuse before replacing output or creating an artifact/workspace, and
without provider or credential work.

Strengthen the existing real HTTP CLI drill to ten runtime cases plus three
source-precision refusals. The new positive cases compile a literal decimal
large integer, preserve its value/type and match its real response. Refusals
cover assertions, HTTP body and input-schema numbers, retain existing output
and make no request. Require that exact installed result in package
qualification. Use the preceding wheel as a negative control. Run related
tests, fresh package, isolated installed tests, full discovery and hygiene;
do not overlap an external wheel build with full discovery or relax budgets.
Keep the broad goal active; do not dispatch CI, commit, push, tag or release.

## Verified local outcome

New tests first reproduced changed integer expectations, accepted lossy
fractional/underflow values, wrong runtime matching, missing early CLI refusal
and the absent package gate. After implementation, all 153 related source,
compiler, diagnostic, CLI, fixture and qualification tests pass. The nine new
source-number tests also verify the old HTTP compile refusal contract, safe
original lines, unchanged output and absent authoring/quickstart directories.
The installed-runtime suite adds the seven earlier response-number tests.

The source loopback drill passes ten actual GET cases plus three precision
refusals. The preceding response-fixed wheel fails the new source-expectation
gate, so the added checks distinguish this fix from the earlier runtime fix.
The fresh 100-member wheel passes package qualification, SHA-256
`eae9be0459ffd94551fc339ef2efb27e7fddb4ec9011dfb64cf53fc3fa873c26`.
A separate lease-owned consumer byte-matches parser, frontmatter, CLI and HTTP
assertion modules against source, passes all 16 installed numerical tests with
an isolated interpreter, and repeats all ten installed HTTP cases and three
refusals from outside the checkout with source imports disabled.

The existing local Python 3.10.19 runtime passes all 51 related numeric/source
tests. Final standalone Python 3.14 discovery passes all 1,967 tests with zero
failures, errors, skips or diagnostic capture errors under the unchanged
240-second supervisor. The private summary is
`/tmp/skill2workflow-skill-number-preservation-20261029-tests/summary.json`.
The external wheel build completed before full discovery started. Example
secret hygiene, documentation navigation, Python compilation and final diff
checks pass. No UI asset, diagnostic schema, DSL schema, published artifact,
release version or maturity label changed. Python 3.9 and remote CI are not
claimed by these local results; no new CI run or external write was dispatched.
