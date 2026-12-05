# Review actual node behavior before creating a first workspace

## Evidence and product boundary

Quickstart text preview reports input/mapping readiness and node types, but
does not explain which nodes only record progress. The existing `explain
--execution-notes` provides that static distinction only after the user has
compiled a separate Workflow DSL artifact. This adds avoidable steps to the
first source-first review, especially when descriptive verification could be
mistaken for a real business check.

Add only the explicit `quickstart --dry-run --format text --execution-notes`
path. Reuse existing built-in node notes and the exact compilation used for
input corrections. Show the notes after readiness without repeating a second
plan. No new executor semantics, provider capability, service route, dependency
or visual design is introduced. The approved runtime-first, compile-before-run
direction and Workflow DSL authority remain unchanged.

## Acceptance

- Distinguish recorded instructions/text verification, human gates, HTTP
  actions and HTTP JSON assertions using existing execution semantics.
- Read and compile source once even if the accepted file is replaced before
  rendering. Required-field guidance and notes refer to that same workflow.
- Keep default JSON, plain text preview, existing schema-context helper,
  ready/blocked exits, normal initialization and approval behavior unchanged.
- Reject other flag combinations before file/dependency loading. A preview
  creates no workspace/run/token, makes no request, resolves no credential and
  emits no decision commands.
- Omit raw instruction/request/input/credential content; preserve and escape
  the existing workflow/node review metadata. Reject combined text over 64 KiB
  before printing a partial result.
- A 100-step ready source whose displayed text fits must not be refused merely
  because an unprinted JSON explanation would exceed its separate report cap.
  Retain DSL validation, the 1,000-node/2,000-edge work bounds and the actual
  text limits; ordinary `explain` keeps its existing JSON/plan limits.
- Qualify new whole-class checks against the actual installed wheel, minimum
  Python 3.9, native Quickstart and the complete supervised test suite without
  loosening deadlines, skipping cases or substituting source for installed code.

## Implementation and qualification

Tests first reproduce the missing CLI option, the absence of a notes-only
renderer, and missing installed test membership. The bundled example contains
recording steps and a human gate, not a real verification node; the custom
fixture separately covers descriptive verification and an HTTP assertion.
The implementation preserves that distinction rather than adding a claimed
business capability to the bundled example.

An initial installed-wheel and 22-check native pass preceded the scale review.
That review reproduced refusal of a 100-step ready preview due to an unused
JSON plan. New tests first failed at that exact boundary. Notes-only rendering
now shares graph validation and work bounds, but does not construct the unused
report. ASCII, multibyte UTF-8 and exact-limit composition cases retain the
64 KiB printed-output bound without partial output.

Final-source qualification passes 125 related source tests and 72 tests under
Python 3.9.6. A fresh final-source wheel passes package qualification, including
all six Quickstart execution-review cases and the whole existing execution-note
class, followed by all 22 native Quickstart checks. Installed `quickstart.py`,
`cli.py` and `explain.py` byte-match the final source.

The final wheel has 109 manifest members and SHA-256
`2050a308c3be765466dd896425e1b052a8902319b9d6c8f3d363334e81f03fde`.
Its manifest is
`/tmp/skill2workflow-quickstart-execution-review.5hp308/native-final/package/release-artifact-manifest.json`.
An isolated `python -I` invocation from outside the repository previews the
checked-in HTTP action Skill with non-secret synthetic input, showing READY,
the human wait, HTTP action, JSON assertion and recording-only delivery. The
unused destination remains absent afterward. This is static review evidence,
not an executed request or a provider-result claim.

Standalone complete discovery passes all 2,478 tests with zero failures,
errors, skips, capture errors or truncation. The original 240-second supervisor
returns status zero without timing out; no limits or qualification membership
were weakened. Its private summary is
`/tmp/skill2workflow-quickstart-execution-review.5hp308/full-final/summary.json`.
Documentation navigation and whitespace checks pass. The earlier installed
pass is retained separately, not substituted for final-source qualification.
No remote CI, release or maturity promotion is claimed by this local first-use
improvement; the broad project goal remains active.
