# Exact HTTP Assertion Numbers

## Evidence and scope

The preceding iteration corrected live draft HTTP feedback, with 1,950 Python
and 381 Node tests passing and installed-editor verification. A new local
runtime reproduction demonstrates a more consequential gap in the approved
executable assertion contract: binary floating-point parsing can make distinct
JSON decimal values equal and incorrectly admit the success transition.
`9007199254740993.0` passes an expectation of `9007199254740992`,
`0.10000000000000001` passes `0.1`, and `1e-9999` passes zero.

Correct response-number comparison only. Preserve the current Workflow DSL
schema, published artifacts, source-annotation parsing, ordinary HTTP connector,
GET-only assertion binding, retry/failure routing and value-free outcome.
An expectation supplied as a Python float means the decimal number in its
canonical JSON representation, not its hidden binary fraction. Mathematically
equal decimal, integer and exponent forms must still match; booleans remain
distinct from numbers.

## Implementation boundary

Keep response fractional/exponent tokens as private bounded text during JSON
parsing. Compare normalized sign, significant digits and decimal scale only for
the selected scalar assertions, without constructing powers of ten or expanding
extremely small exponents. Integer tokens remain exact integers. Preserve the
128-character numeric-token bound and existing nonfinite/overflow refusals.
The source parser continues to receive ordinary JSON ints/floats through its
existing loader; private response tokens never reach workflow artifacts,
connector output, durable state or audit records. No dependency, network
permission, API route or UI control is added.

## Acceptance

Tests precede runtime and packaging changes. Cover positive/negative rounding,
fractional precision, underflow, very long exponents, equal decimal/exponent
forms, signed zero, subnormal values, exact length boundaries, type separation,
unchanged source-annotation types, and failure/successor suppression in JSON and
SQLite persistence. All mismatches retain the fixed error and discard values.

Extend the existing real loopback CLI drill from two to eight cases, including
matching and mismatching numbers. Compile/validate must make no HTTP request;
each run makes exactly one GET, and `show` confirms the identical persisted
result without a new request. The qualified wheel must pass all eight cases
outside the checkout with source imports disabled. A prior installed wheel is
the negative control, not a substitute for current installed evidence.

Run related tests, the full Python suite, package qualification and secret
hygiene sequentially where build contention would distort existing budgets.
Keep the broad product goal active and Self-hosted Beta maturity unchanged.
No remote CI rerun, commit, push, release, tag or live provider action is implied.

## Verified local outcome

The new tests first reproduced eight rounded/underflow false matches and both
JSON/SQLite successor-admission failures. The strengthened package contract also
refused the previous two-case result before its implementation changed.
After correction, all 140 related connector/executor/assertion tests pass.
The numeric suite includes 160 comparisons against an independent Decimal
oracle, exact boundary/equivalent-number cases, source-type preservation and
both durable storage paths. Source fixtures remain unchanged and valid.

The updated real loopback CLI drill passes all eight source cases. Against the
preceding wheel it fails the comparison/transition gate, demonstrating that the
new qualification does not silently accept the old defect. A fresh 100-member
wheel passes package qualification, SHA-256
`f2d762e86494a014a43b32825f060d5d9fb74c13fa720d08d324279d805be171`.
A separate lease-owned installed check byte-matches the numerical runtime
module against source, passes all seven numerical tests with the isolated
interpreter, and passes all eight actual installed-CLI HTTP cases from outside
the checkout with source imports disabled.

The final standalone full Python discovery passes all 1,958 tests, with no
failures, errors, skips or diagnostic capture errors, under the existing
240-second supervisor. Its private result is
`/tmp/skill2workflow-http-exact-numbers-20261028-tests/summary.json`.
The package build finished before this full discovery began; no external wheel
build overlapped it. Documentation navigation, whitespace checks, Python
compilation and example secret hygiene pass. No runtime dependency, schema,
release version, maturity label or UI asset changed in this correction.
These are local Python 3.14 results, not new Python 3.9 or remote CI evidence;
no such run, remote write, release or tag was dispatched.
