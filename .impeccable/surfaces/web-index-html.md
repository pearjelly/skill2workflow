---
version: 1
slug: "web-index-html"
primary_target: "web/index.html"
related_targets: ["web/app.js","web/input-review.js","web/styles.css","web/control.html","web/control.css"]
---

# Workflow Editor — Operate

## Keep the draft when the compiler only generated a step

Show the zero-authored-step result beside **Compile SKILL**, without replacing
the graph or its test input. The safe keyboard action is **Keep current draft**;
**Replace with generated step** explicitly consumes that same result. The older
dirty-draft confirmation still applies when starting a compile. Verified both
choices, unfinished HTTP input, and the correction path in the installed editor;
both buttons fit at 1280, 640 and 390 px.

## Stage a local test input

Keep **Load input file** beside **Test input JSON**, not among the workflow
imports or check buttons. The native picker fills the existing textarea; it
never runs a check. A failed selection keeps the current text. Any line number
in file feedback refers to the selected file, not the text that was kept.
Use the panel's existing live status and secondary button styling; keep the
picker usable by keyboard and let the label and action wrap at narrow widths.

## Return to an unfinished inspector field

**Go to unfinished field** belongs with Validation and appears only while a
node has invalid pending input. Return to the selected node's first failing
control, or the next affected node if the selection has no error. Keep the
typed text intact and put the fixed correction beside the control, with an
accessible error association. The URL keeps its own live guidance. Navigation
is not a save or a request.

Verified in the installed editor at 1280, 640 and 390 px: keyboard activation
returned to Body JSON after deselection, correction cleared the error, and
the exported DSL passed CLI validation with only the reviewed request changed.
The existing secondary button and field feedback styles were sufficient.

## Recover missing graph request fields

Keep review separate from mutation. Validation's **Review incomplete HTTP
request** selects the node; its inspector names omitted standard fields but
does not repeat their values or extension names. **Restore missing fields
from DSL** changes only that node's absent top-level request fields. The
keyboard returns to its URL, and normal validation still applies. No new
color, modal or font is needed for this recovery path.

Installed browser verification at 1280, 640 and 390 px: the action and hint
fit without page-width overflow. Restoring a missing body and input mapping
kept the draft URL; the downloaded DSL matched the source apart from that
intentional URL edit and passed CLI validation.

## Explicit local request review (2026-11-27)

Keep the live missing-URL hint and basic input check independent. The
secondary **Check HTTP requests** button in the Workflow input panel checks
the draft, including input mappings and locally declared origin policy. Use
the existing status and issue list, naming the node rather than echoing input
or request values. Changing the draft invalidates the result.

Each static request finding has a native **Inspect** button, described by
that finding. It selects by DSL node ID; repeated titles include the ID in
the label. Use the existing secondary button style and keep assertion
destinations read-only. Inspection is navigation, not a fix or a rerun.

The installed Chrome journey used Sales Follow-Up: input passed, keyboard
request review named the unconfigured CRM node, editing its URL cleared the
result, and rechecking passed without contacting the target. Panel text fit
at 1280, 640 and 390 px; no new style or design suppression was needed. The
browser observed only local resources, including an unrelated favicon 404.

## Installed HTTP draft acceptance (2026-11-27)

With the original Chrome connection restored, the installed editor passed the
missing → corrected → missing interaction, keyboard URL focus, invalid JSON
retention across node selection and explicit discard/reload of the unchanged
HTTP Connector example. The notice wrapped without horizontal overflow at
1280, 640 and 390 px. Keep the verified local Avenir stack and even 1px notice
borders; neither finding requires a suppression. The
[reproduction steps and observed measurements](../../docs/superpowers/plans/2026-11-21-editor-http-acceptance-handoff.md)
supersede the earlier blocked handoff. No additional visual correction was needed.

## Control-console observed-gate decisions

Require matching loaded run evidence before enabling the existing approval and
rejection buttons. Name the reviewed waiting-event ordinal in the existing
status and confirmation, not a new card or input. Loading/missing/inconsistent
evidence asks the operator to Load Live; a refused guarded request directs
compatibility and outcome review, never automatic unguarded retry. Preserve
unknown-outcome, cancellation, keyboard focus, local typography, semantic
colors and the incumbent control layout. No new assets, global design repair
or suppression. Harden/polish and craft floor apply, with one final wide,
390px and intermediate inspection batch and at most one correction round.

The initial installed 1280x720 page loads real synthetic run evidence and exposes
reviewed event #3. Attempting the native-confirmation path stalls in the in-app controller;
standard-browser session observation also times out. No rendered stale-decision
refusal/recovery, narrow review, console-log or zoom pass is claimed at that point. The
test service shows no extra decision/effect and exits cleanly. Automated source
and installed checks pass; the interrupted real interaction review remains
recorded in the console-approval-precondition plan, not silently waived.
Final full discovery passes 2,101 cases with zero failures/errors/skips and an
empty diagnostic log; all 408 Node cases and native 22-check Quickstart pass.
The final control-module/HTML scan is clean, with no new ignore. These passes
do not by themselves replace the interrupted real interaction review.

After the user confirms restored input, the same installed assets pass the
recovered real interaction batch. A summary/detail gate mismatch disables
decisions; Load Live/reselection restores reviewed event #9. Native Chrome
confirmation submits a stale #3 decision and receives Run changed with all
actions fenced. Fresh review permits an explicit rejection; dismissing its
native confirmation makes no decision. Normal approval on another run performs
only effect_one and waits at the next gate. No confirmation override or guard
downgrade is used. Keyboard Enter/Tab, visible focus, status association and
6.68:1 supporting-text contrast are verified. Native 1280/390/640 in-app views
and Chrome 1746/390 views have no page-width overflow or captured warning/error.
The synthetic captures are under the plan's private visual/ directory. True
200% zoom is not claimed. Both viewport overrides, owned tabs and the fixture
are cleaned up. No visual correction or new ignore is required. Final in-thread
finish disposition: this scoped console refinement is qualified and complete;
the broad product goal and Self-hosted Beta maturity are unchanged.

## Unambiguous raw JSON refusal and correction

Refuse duplicate object fields in raw imports, examples, compile replies and
HTTP headers/body edits before graph/application. Keep the incumbent toolbar
alert and field-validation surfaces, local fonts, semantic colors and controls.
Fixed text says to keep one declaration per field without echoing names,
values or filenames. Preserve active drafts, staged Skills and unfinished
fields; stale refusals must not repaint a newer import. Corrected unique JSON
uses the existing recovery path, with no new layout, raster or global identity.

Impeccable harden/polish and craft floor govern this narrow Operate correction.
One bounded installed rejection/recovery inspection batch covers desktop,
mobile and intermediate layouts with at most one correction round. No new
suppression, global design-file repair or unrelated refactor is intended.

The completed installed batch confirms a repeated-field import preserves the
seven-node draft, a corrected file passes keyboard DSL validation, and repeated
HTTP body fields block Save Graph without changing the last applied request.
Pending raw text survives node changes; explicit correction passes validation.
Native 1280x720, 390x844 and 640x900 views show no page-width overflow; incumbent
12px/18px red feedback wraps in the white header. No console warnings/errors
or additional visual fixes. Captures are under
`/tmp/skill2workflow-editor-unique-json.mPCYXe/` (synthetic QA only); no true
200% magnification claim. In-thread finish disposition: ship this narrow fix.
All 402 Node checks, the actual installed 30-case recovery/module drill and
native 22-check Quickstart pass. One manual scan is clean; no new ignore.
Temporary viewports, tab and preview are cleaned up. Full discovery passes all
2,063 tests with zero failures, errors or skips under the original supervisor;
documentation navigation and diff checks pass.

## Opt-in detailed HTTP input mapping check

Add one native, default-off checkbox to the existing Workflow input panel:
Also check HTTP mapping details. Keep the incumbent local UI fonts, 14px
control text, semantic colors and compact disclosure layout. Its short hint
names query types, body conflicts and mapped size, never endpoint readiness.
Use the existing 0.2.0 report only on opt-in; basic requests remain unchanged.
Mode changes invalidate old/pending results, document replacement turns the
option off, and wrong-version reports never produce a ready result. Fixed
per-node corrections remain text-only and exclude submitted values.

This is scoped Operate hardening/polish, not redesign. No new assets, global
design files, hidden execution authority, provider calls, credential access or
write-back fields. Verify the complete correction path, keyboard focus and
desktop/mobile/intermediate wrapping in one bounded batch with at most one
correction round; finish in-thread without spawning unrelated work.

The installed path verifies basic ready, keyboard opt-in with immediate result
invalidation, detailed query block and corrected detailed ready. Native
1280x720, 390x844 and 640x900 views wrap without page overflow; checkbox text
is 14px and keyboard outline 2px solid. No console warnings/errors or further
visual correction is needed. Captures are under
`/tmp/skill2workflow-editor-http-checks.m5BHTt/` (synthetic QA only, not shipping
imagery). No actual 200% zoom is claimed. In-thread finish disposition: ship
this scoped refinement. All 396 Node tests, 24 installed helper/module checks,
22 native Quickstart checks and 2,056 full tests pass. One manual UI scan is
clean, with no added ignore. Temporary viewport, tab and preview are cleaned up.

## Graph-field error compatibility

Keep the existing validation list and status pill. Seven new fixed graph-field
codes now render through the incumbent humanized-code pattern instead of the
unknown-code fallback. Source-free backend findings still contain only codes
and optional checked node ordinals. Unknown codes, invalid ordinals, response
limits, current-draft fencing and failed-save download refusal remain intact.
No CSS, markup, control, factual copy, font, motion or layout change is added.

Impeccable harden/polish and craft-floor govern this scoped Operate correction.
The strict compiler/editor inventory test is retained: error construction uses
literal codes, not a dynamic-code exception to the test. All 388 Node checks,
the actual installed browser-module recovery drill and the final native
22-check Quickstart pass. The earlier 2,012-test discovery fails the strict
inventory check; its evidence is retained, not superseded by a native pass.

The bounded installed-browser batch verifies a real array-valued edge-id
refusal, blocked Save DSL, corrected-file import and keyboard revalidation to
Workflow valid. Native 1280x720, 390x844 and 640x900 views have no page-width
overflow. Existing notice text remains 13px/19.5px, Avenir, 5.75:1 contrast and
even 1px borders. Captures are in `/tmp/skill2workflow-graph-shapes.CCJKMQ/`:
`graph-shape-desktop.png`, `graph-shape-mobile.png`, `graph-shape-640.png` and
`graph-shape-corrected.png`. These are synthetic QA captures, not shipping
imagery. No true 200% zoom or browser-download completion is claimed.

In-thread finish review: the scoped diagnosis/refusal/recovery path is complete,
preserves the incumbent world and needs no further visual changes. One manual
detector pass over the changed editor script returns `[]`; no ignores are added.
No captured console warning/error, global design-file repair or new asset is
introduced. Temporary viewports are reset, the tab closed and owned previews
stopped. Final full discovery passes all 2,012 tests with zero failures, errors,
skips, truncation or capture errors under the original 240-second supervisor;
the earlier failed run stays separate. See
`docs/superpowers/plans/2026-10-29-graph-field-admission.md` for authoritative
qualification and retained failure records.

## Numeric compile recovery — rendered path verified

Use the existing inline compile feedback for a source-free precision reason,
original declaration line and next edit, preserving layout, approved fonts,
status semantics, graph ownership and stale-result fencing. The optional
preference question has no reply. Preserve the existing inline recommendation.
The editor now extends trusted-generic negotiation through opt-in diagnostic
0.6.0 without changing the deadline, raw-source boundary, graph ownership,
prior-version compatibility or public result envelopes.

Earlier Chrome creation and inventory attempts timed out with controller
resets. A separate owned in-app browser now connects successfully, and the
current editor was inspected before UI editing. Clarify/Operate/polish guidance
and craft-floor were read. The one batched desktop/mobile/intermediate review
on the new installed wheel verifies all three declaration failures (lines 2/2/1),
retained old graph and corrected-source compilation with review and hidden error.
The 1280x720, 390x844 and 640x900 captures beneath
`/tmp/skill2workflow-number-ui.aIaPJq/` show 12px/18px existing local Avenir
feedback, 6.56:1 contrast, role=alert/atomic and no page-width overflow. This is
synthetic QA evidence, not shipping imagery or proof of true 200% zoom.

In-thread finish review: the scoped inline recovery needs no material visual
fix, replacement world or extra action. Keep the native controls, existing
supporting copy hierarchy and accessible error association. Six new Node cases
pass with all 387 editor checks; 109 related Python checks and the installed
30-case API/CLI/browser-module drill pass. Initial full qualification fails one
of 1,990 tests at the unchanged package deadline; a subsequent run passes
Quickstart but exposes the immediate-exit overflow fixture's cleanup race.
Those failures remain in the plan. After bounded independent qualification
overlap and fixture-only cleanup correction, final full discovery passes all
1,993 tests with zero failures/errors/skips/capture errors under the unchanged
240-second supervisor; native Quickstart passes all 22 checks. The scoped inline
recovery is complete. This is local qualification, not remote CI/release status.
The automatic design hook is enabled, so its policy
requires no extra manual scan. No new design ignore or global design-file repair
was added. Temporary viewport overrides were reset, the owned tab closed and
the preview stopped. The detailed boundary and export/zoom limits are in
`docs/superpowers/plans/2026-10-29-number-compile-diagnostic.md`.

## Final current-draft HTTP recovery confirmation

The real installed editor exposed a local state defect: after configuring an
initially empty URL, clearing it while another field prevented an atomic apply
could compare equal to the old inspector snapshot and leave a stale success
notice. The correction reads the current selected/pending URL for the advisory
instead of treating snapshot equality as presence. It does not rewrite the
snapshot, change request editing/reversion, apply invalid fields or relax export.
Two regression tests fail before the correction and pass afterward, including
repeated correction/clearing, navigation retention and unchanged source DSL.

Finish review: the scoped inline recovery is functionally complete. Preserve
the established editor/sidebar and the user's approved local Avenir typography
and even 1px notice borders; no additional visual-world, layout or copy redesign
was introduced. No findings were suppressed, and none remain from the reported
font/side-tab pair. The single final detector pass over app/index/styles and
control HTML/CSS returns `[]`. No global design files or ignore rules were added.

All 381 Node tests pass. A fresh 100-member wheel, SHA-256
`a2d7e4ce95cfcebe0d4fb2f201db163a23c9f97bad4e1da38332df0d0b661b79`,
passes package qualification and the installed compile-recovery drill. Its five
affected editor/control assets byte-match source, and all 23 selected-node and
HTTP-navigation tests pass against those actual installed assets.
The final standalone Python discovery passes all 1,950 tests with zero skips,
failures, errors or diagnostic capture errors under the unchanged 240-second
supervisor. Its private summary is
`/tmp/skill2workflow-node-execution-ui.hSpcT8/full-test-diagnostics/summary.json`.
This is local verification, not a claim that a pending remote CI task finished.
The documentation checker and final whitespace/diff check also pass.

The bounded confirmation round on that wheel verifies pending-invalid,
corrected and cleared URL states in Chrome. The missing warning and navigation
action return immediately after clearing; the literal fragment URL survives
correction. Captures beneath
`/tmp/skill2workflow-node-execution-ui.hSpcT8/visual/` are
`final-http-desktop.jpg` (native 1746 x 979), `final-http-mobile.jpg`
(390 x 844), and `final-http-640.jpg` (640 x 900). All three have no page-width
overflow. The notice uses 1px on all four sides. No console warning/error was
captured. These are synthetic QA images, not shipping raster assets. Temporary
viewport overrides were reset and the owned loopback preview was stopped.
True 200% magnification remains unqualified; narrow reflow is not a zoom claim.

The original CI attempt for `03aa8d1` later completed with all seven jobs
successful and no rerun (GitHub Actions run `40440630343`, attempt 1). A fresh
source-preview check after restored browser input confirms clearing, correction,
literal fragment preservation, pending-error guidance, Enter-to-URL focus, and
successful DSL validation after restoring the existing HTTP Connector example.
The 1280px, 640px and 390px layouts have equal borders and no page-width
overflow, and the editor reports no console warnings or errors. The separate
example-switch click timed out in the preview, so replacement is covered by
the passing automated regression rather than claimed as a new browser pass.
The loopback preview was stopped; the existing design findings remain fixed
without adding any suppression.

Follow-up Chrome acceptance also completes the previously timed-out example
switch: the native draft-discard confirmation is accepted on the synthetic
draft, the old notice clears, and the existing HTTP Connector example passes
DSL validation. Enter focuses the URL, clearing it restores the warning even
with invalid body JSON, and correcting both fields preserves a literal URL
fragment. At 1280, 640 and 390 CSS pixels the notice retains even 1px borders
without page-width overflow; the console shares the local Avenir stack without
web fonts. The preview logged only a missing optional favicon; the feature
made no outbound HTTP request. The detector reports no findings or new
suppression. All 225 focused editor tests and 33 Python checks pass.

## Selected-node execution behavior

Keep the current editor and add one wrapping, read-only sentence beneath Type.
Explain the built-in recording-only steps and text verification, human decision
waits, connector attempts and terminal tracking. Use source DSL identity/type/
connector concordance before offering a specific explanation; graph-only or
mismatched selections receive fixed recovery instead. This view does not run,
publish, validate request readiness, reveal values or alter graph/DSL exports.

The user was offered lightweight inline guidance, a disclosure, or review-only;
no reply has arrived. Proceed with the minimal inline recommendation, preserving
existing factual copy, controls, layout, fonts and semantic colors. Use the
incumbent 12px/1.5 supporting text, no card, accent strip, animation or new action.
Associate the Type field with a polite atomic status; clear it on deselection,
and do not re-announce unchanged guidance on unrelated edits. Pending invalid
fields remain pending and never become evidence of execution readiness.

Verification is bounded: complete code and behavior tests first, then one
desktop/mobile/intermediate inspection batch, at most one correction round,
one mechanical detector pass and an in-thread finish review. Do not create
missing global PRODUCT.md or DESIGN.md as a side effect of this narrow change.

The completed inline-note review verifies ordinary step, human-gate and
verification selections, clear/hide on deselection, Type-field description and
visible keyboard focus. Native desktop, 390px and 640px captures are retained
under the same visual evidence directory (`desktop-step.jpg`,
`desktop-human.jpg`, `desktop-verification.jpg`, `verification-detail.jpg`,
`mobile-verification.jpg`, `reflow-640.jpg`). Supporting text is 12px/18px and
has 5.03:1 contrast against its white panel. It wraps without page overflow.
Pending HTTP errors coexist with the note without being applied or described
as execution readiness. The in-thread finish review found no further material
visual fixes; the only functional correction from the first batch is recorded
above. No additional polishing round or new detector suppression is needed.

## HTTP fragment guidance and approved presentation refinement

The current missing-request check treats whitespace in an unsent URL fragment
as present, while still warning on a missing host, uppercase scheme, whitespace
before the fragment, or CR/LF/NUL metadata controls. Preserve source and exported
literal URLs. Pending invalid inspector fields remain pending; this advisory
check does not validate or execute requests and does not alter Workflow DSL.

The user explicitly confirmed including font and notice styling in this round
(2026-10-28). Use the same local-first Avenir Next/Avenir UI stack in the editor
and control console, with Windows, Linux and CJK fallbacks and no downloaded
font assets. Preserve the 16px body, compact role scale, code fonts, layout and
native controls. Validation notices use even 1px status borders, the existing
semantic text/background colors and 1.5 line height instead of a 3px left strip.
No font or notice finding was suppressed; no new detector ignore was added.

Bounded local verification: all 369 Node tests, 171 related Python tests,
26 installed-editor tests and the real installed loopback fragment test pass.
The installed app, HTML and both changed stylesheets byte-match source.
Chrome inspection confirms 1px borders on every side and 16px UI body text,
no page-width overflow at 1746px, 640px and 390px in the editor, and 1746px and
390px in the console. Status text contrast is at least 4.5:1. Desktop/mobile
captures are `/tmp/skill2workflow-http-feedback-desktop-20261028.jpg`,
`/tmp/skill2workflow-http-feedback-mobile-20261028.jpg`,
`/tmp/skill2workflow-control-type-desktop-20261028.jpg` and
`/tmp/skill2workflow-control-type-mobile-20261028.jpg`; these are synthetic QA
evidence, not shipping imagery. True 200% magnification is not claimed.
The final recovery confirmation also checks that invalid Body JSON keeps an
entered fragment URL pending, correction removes the warning without rewriting
the URL, and clearing it restores the warning. Its recovery capture is
`/tmp/skill2workflow-http-feedback-success-desktop-20261028.jpg`; the narrow
notice presentation is shown in the earlier mobile feedback capture above.

The standalone full Python run (before the two presentation tests were added)
ran 1,865 tests with one quickstart package-qualification timeout at its existing
60-second bound. A separate timed package qualification passed in 58.257 seconds;
that result does not clear the failed full-suite verdict or prove its cause.
No timeout, qualification membership or release gate was relaxed. The resulting
98-file wheel SHA-256 is
`a321171cbd22ed3dc6c98c093c7633a2f0349afe1c0af08d7acf7d74032fa958`.

Subsequent non-visual CLI startup work defers execution/service imports until
argument parsing succeeds. With the existing qualification checks and deadlines
unchanged, a fresh standalone full Python run passes all 1,871 tests in 150.923
seconds, including the formerly failing installed quickstart test. A separate
22-check installed quickstart drill and all four startup regressions against
that installed wheel also pass. This follow-up changes no editor presentation
or DSL behavior; the earlier timeout remains historical evidence, not the
current full-suite verdict.

## HTTP request recovery navigation

Extend the current draft-aware HTTP notice with one native **Find missing HTTP
request** button. Preserve the incumbent neutral/blue editor, existing notice
copy and canvas/sidebar layout. The action selects and centers the next current
missing request, brings a distant overview to readable scale, and focuses URL
(or read-only Workflow ID for a source-identity mismatch). Pending invalid
fields survive navigation; no request, credential read, DSL mutation or node
movement occurs. Hide the action when no request is missing. Retain native
keyboard activation, visible focus, narrow-screen wrapping and the existing
draft/load ownership rules. This was scoped Operate recovery, not a visual
redesign. The later explicit font/notice approval is recorded above.

Local confirmation (2026-10-28): the actual pinned-vendor navigation suite
passes all eight cases; all 366 Node tests and 23 installed editor tests pass.
Installed app/index/styles byte-match source. Chrome confirms mouse/Enter
activation, URL focus, correction/hide and clear/restore, visible 2px focus,
14px action text and no horizontal overflow at native 1746px, 640px and 390px.
Desktop/mobile review captures are `/tmp/skill2workflow-http-navigation-desktop.jpg`
and `/tmp/skill2workflow-http-navigation-mobile.jpg`; these are synthetic QA
evidence, not shipping imagery. True 200% magnification is not claimed.
The standalone full Python suite passes all 1,864 tests. An earlier run that
overlapped a second wheel build hit the existing 60-second quickstart package
wait; no cause is claimed or time limit expanded. At that navigation checkpoint,
global design files and inherited font/alert findings were unchanged; no new
ignore was added.

## Current hardening (Loop 283)

Coordinate JSON reads, example responses/fallbacks and Skill staging/compilation
so only the latest unchanged authoring intent may replace or repaint the draft.
The optional scope question has no reply; retain the incumbent world and follow
`docs/superpowers/plans/2026-10-23-current-draft-load-ownership.md`.

## Direction contract (Loop 283)

THESIS: The draft on screen belongs to the author's latest action, not the
slowest old request. Preserve newer work and discard obsolete results.

OWN-WORLD: Keep the white/neutral, blue-accent system-sans editor, native
controls, semantic status pill and existing wrapping inline feedback.

STORY: Choose JSON, an example or a Skill; change your mind or edit while it
loads. The newer choice/edit wins. Correct a current JSON error and retry.

FIRST VIEWPORT: Toolbar above the existing graph/sidebar. Reuse the normally
hidden inline feedback beneath it for current JSON recovery; keep active graph
validation separate. No new panel, control, layout, CSS or source preview.

FORM: Code-led local hardening; seed key not applicable, no comp/new world,
imagery or motion. Signature behavior is cross-source current-intent ownership.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

Absent global design documents are pre-existing drift, not permission to repair.

### Completed-hardening evidence (Loop 283)

The implemented change in `web/app.js` coordinates JSON reads, example fetches
and response-body parsing, and Skill staging/compilation under current authoring
intent. `web/index.html` associates Load JSON and Load Example with the existing
inline feedback. `web/styles.css`, the toolbar/canvas/inspector composition,
native controls and visual vocabulary are unchanged. This is a local hardening
of the incumbent Operate surface, not a new visual world or execution capability.

Keep these surface-local ownership and recovery rules:

- **Latest choice owns immediately:** a JSON, example or Skill selection takes
  ownership before its bytes arrive. Revision and operation-identity guards
  discard obsolete success, failure, body parsing and embedded-example fallback
  results. Abort obsolete example/compile work when supported; revision fencing
  still protects example loading when `AbortController` is unavailable. Only the
  owning unavailable example may install the existing embedded fallback.
- **Edits and snapshots outrank imports:** even an uncommitted inspector input
  invalidates pending work. Connection changes invalidate it too; serialized
  graph/DSL snapshots detect layout and other changes before a result can
  replace the draft. A direct document replacement also abandons pending work.
  Discarding an obsolete result must not repaint status, feedback or validation.
- **Stage, then explicitly compile:** choosing a Skill abandons earlier JSON or
  example work without compiling it. Choosing another document immediately
  cancels an older compile, including while the new file is still being read.
  New selections and document replacement clear staged Skill text, so an older
  source cannot silently remain available for compilation. Explicit Compile
  SKILL and the existing compile-review/diagnostic boundary remain intact.
- **Current failure, adjacent recovery:** a current JSON read or parse failure
  keeps the active graph and its validation list, while the existing status pill
  says “JSON load failed”. Reuse the normally hidden, atomic alert beneath the
  toolbar for the fixed instruction: “Could not load JSON. Choose a valid
  Workflow DSL or LiteGraph JSON file and try again.” Choosing a valid corrected
  document clears the message; JSON and example controls join the existing
  Skill controls' `aria-describedby` association.
- **No source echo or visual expansion:** feedback uses `textContent`, not raw
  parser/network errors, private source excerpts, selected filenames or response
  bodies. The existing red supporting text, 75ch measure, anywhere wrapping and
  canvas resizing accommodate recovery. Preserve the white/neutral, blue-accent
  frame, 340px desktop inspector, 900px stacked breakpoint and local horizontal
  toolbar scrolling. No panel, control, CSS, motion, image or global token is
  added. DSL authority, export, validation, runtime, publication and credentials
  retain their existing boundaries.

The real delayed loopback example check started its old request at
`1792689065.329822`, loaded the newer JSON at `1792689066.114` and finished the
old response at `1792689077.341155`; the newer graph remained on screen. Visual
evidence under `.impeccable/review/loop283/` is `race-current.jpg` (actual
1280 × 720 viewport after the race), `current-error.jpg` (actual viewport,
current JSON failure), `desktop-error.jpg` (1440 × 1000),
`mobile-error-full.jpg` (390px, retained valid graph), `mobile-long-full.jpg`
(390px, long synthetic filename not echoed and visible Fit keyboard focus),
`reflow-640-full.jpg` (640px, narrow reflow and focus), and
`recovered-desktop.jpg` (1440 × 1000, corrected import with feedback gone).
The builder, fresh finish reviewer and this fresh documenter independently
opened all seven captures. They preserve the desktop/sidebar and narrow/stacked
layout, with wrapping recovery separate from active-graph validation. These are
synthetic review captures, not shipping raster assets; no concept comp, new
imagery or raster provenance obligation is introduced.

True 200% browser/text magnification remains **unqualified**. The attempted
shortcut left actual viewport, device-pixel ratio and feedback font size
unchanged; the 640px capture demonstrates reflow only. The fresh independent
finish reviewer, `loop283_finish_reviewer`, returned **SHIP** in the required
five sections, with no material fixes, explicitly treating this qualification
gap as non-blocking for unchanged CSS and the bounded incumbent feedback row.
The reviewer independently passed all 27 recovery/ownership checks.

The main loop reports the final source gates passed: 1,483 Python tests
(107.576 seconds), 64 Node tests and whole-repository secret hygiene. The fresh
isolated wheel passed with 96 members (SHA-256
`4f87962fcd948821c6c4f7eb234ee9bce1e5da8bbaf42a2ca1df6065d24ef27f`).
The installed editor's `app.js` and `index.html` byte-matched final source. A
separate installed qualifier served that actual editor/vendor and passed all
27 mandatory `--browser-module-tests` checks (12 recovery plus 15 ownership),
alongside ten compile cases, four diagnostic cases, two legacy-helper cases and
two CLI cases. The latest ownership suite also rejected the old installed
pre-optional-cancellation editor as a negative control, demonstrating that the
served-module check does not substitute current source. These are local
qualification gates only; remote feature CI, release preflight and loop-closure
CI are not claimed complete here.

The detector ran once. Its inherited Inter finding and actual graph-canvas grid
advisory are not introduced or canonized by this hardening. `PRODUCT.md`,
`DESIGN.md` and `.impeccable/design.json` remain absent and untouched as
pre-existing drift; the finish wording does not authorize global design repair.

## Current clarification (Loop 281)

Explain safe compile refusals with a known reason, original line when available
and a concrete next edit/reselect/recompile action. Keep the existing draft and
discard stale results after selection/draft changes. No preference reply has
arrived; use the narrow non-executing scope in
`docs/superpowers/plans/2026-10-22-skill-compile-recovery.md`.

THESIS: Make a rejected Skill recoverable without guessing or exposing source.

OWN-WORLD: Preserve the incumbent neutral/white, blue-accent system-sans editor,
native controls, semantic feedback and existing wrapping validation list.

STORY: Choose a Skill, compile, read a safe reason/line, correct the local file,
reselect and explicitly compile again; failure never replaces the active draft.

FIRST VIEWPORT: Keep the canvas/sidebar and narrow stacked layout. Compile
remains in the toolbar; a normally hidden, wrapping inline error directly below
the toolbar makes recovery visible immediately. It is text, not a modal, new
panel or source preview; active-graph validation remains in its own inspector.

FORM: Code-led local clarification, seed key not applicable. No comp, imagery,
motion or new system tokens. Signature behavior is current-source-only feedback.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

Missing global design documents are pre-existing drift and remain untouched.

### Completed-clarification evidence (Loop 281)

The implemented change in `web/app.js`, `web/index.html` and `web/styles.css`
puts a normally hidden compile-feedback row directly below the toolbar. Known
frontmatter refusals now explain the problem, an approximate original line when
available, and how to edit, reselect and explicitly compile again. A refusal
does not replace the active draft or overwrite its separate validation list.
This is an ordinary clarification of the incumbent Operate surface, not a new
visual world, global token system or execution capability.

Keep these surface-local recovery rules:

- **Evidence before specificity:** the editor explicitly requests diagnostics
  and maps only the finite, versioned duplicate-field, invalid-frontmatter and
  unsupported-form categories to fixed copy. A line is shown only when it is a
  safe integer within the selected source's line count; “near line” communicates
  its approximate nature. Diagnostic bodies are bounded to 1 KiB and decoded
  as strict UTF-8 before validation. Unknown, malformed, oversized or unsupported
  evidence stays generic; older/static helpers receive fixed availability or
  update guidance, not a fabricated source diagnosis.
- **No source echo:** render feedback with `textContent`. Never repeat private
  keys, rejected values, source excerpts, paths, raw response bodies or exception
  messages. The next action is to correct the local file, choose it again and
  compile explicitly, not to expose source in a new panel.
- **Current selection, current draft:** abort, selection/revision and serialized
  draft-snapshot guards discard late file reads and compile success/failure
  after selection or draft changes. Reselecting or loading another document
  clears old feedback; corrected successful compilation replaces the draft and
  removes the refusal. Failure keeps active-graph validation independent.
- **Adjacent text, not another panel:** associate Choose SKILL.md and Compile
  SKILL with the feedback through `aria-describedby`; use an atomic `role="alert"`
  for the result. Preserve native controls, the white/neutral and blue-accent
  frame, and the existing status pill. The plain error row reuses semantic
  danger (`#b42318`), 12px supporting text with 18px line height, a 75ch maximum
  measure and anywhere wrapping. Its measured contrast against white is 6.57:1.
  It adds no card, accent stripe, imagery, motion, shadow or global token.
- **Make room for the message:** showing or hiding feedback resizes the actual
  graph canvas below the header. Keep the incumbent 340px desktop inspector
  and 900px stacked breakpoint; long recovery copy wraps without document-level
  overflow at 390px and 640px. Horizontal toolbar scrolling remains local.
  Validation, export, runtime and DSL authority remain unchanged.

Visual evidence under `.impeccable/review/loop281/` is `desktop-full.jpg`
(1440 × 1000, duplicate-field refusal), `current-full.jpg` (actual 1280 × 720
viewport, the same refusal), `mobile-full.jpg` (390px, duplicate refusal and
valid active graph), `mobile-long-full.jpg` (390px, longer unsupported-form
guidance and visible Fit keyboard focus), `reflow-640-full.jpg` (640px, long
guidance), and `corrected-desktop.jpg` (real corrected upload success, with the
old feedback gone). The builder and fresh reviewer opened all six; this
documentation pass independently opened all six and checked the desktop/sidebar,
narrow/stacked layout and corrected state. These synthetic-Skill captures are
review evidence, not shipping raster assets; no raster provenance or concept
comp is introduced.

True 200% browser/text magnification remains **unqualified**. The attempted
Super-plus shortcut left the actual viewport at 1280 × 720, device-pixel ratio
at 1, visual scale at 1 and feedback text at 12px. Only the in-app browser and
MCP Apps were available, without a usable zoom capability. The 640px capture
proves narrow reflow, not magnification. The fresh independent finish reviewer
returned **SHIP** in the five required sections (`persistence`, `fidelity`,
`ceiling`, `material_fixes`, `keep`), with no material fixes. The reviewer
explicitly treated this gap as non-blocking for the bounded wrapping feedback
row and unchanged control typography, not as a zoom pass, and independently
passed all 12 recovery module tests.

The main loop reports 1,468 Python tests passed (102.324 seconds), 49 Node tests
passed, and isolated-wheel qualification passed with 95 members (SHA-256
`ee00054793bf83a18d8ee7efff37e62d4b61f374eb4821c22cfc5ef39c278427`). A
separate installed `--browser-module-tests` run supplied four actual backend
reports and passed all 12 recovery tests; 392 baseline acceptance/output
differential cases remained unchanged. These are local qualification gates
only; feature CI, release preflight and closure CI are not claimed complete.

The detector ran exactly once; its `detector.json` records inherited Inter and
validation thick-border warnings plus the actual graph-canvas grid advisory.
None is introduced or canonized by this change. `PRODUCT.md`, `DESIGN.md` and
`.impeccable/design.json` remain absent and untouched as pre-existing drift.
The finish wording above does not authorize creating global design artifacts
or repairing that drift during this narrow refinement.

## Prior clarification (Loop 279)

Explain the existing backend input rejection reasons beside Test input JSON.
Use payload-relative paths, declared types and safe schema constraints; never
repeat rejected values or undeclared input keys. Unknown evidence stays generic.
Preserve all current layout, check-only boundaries, stale-result invalidation
and exports. No preference reply has arrived; use this narrow non-mutating scope.
Acceptance: `docs/superpowers/plans/2026-10-22-input-check-explanations.md`.

THESIS: Turn a blocked input check into a specific, safe next edit.

OWN-WORLD: Preserve the incumbent white/neutral, blue-accent system-sans editor,
native disclosures and existing semantic feedback colors.

STORY: Check a payload, read the reason and declared location, correct JSON,
then explicitly recheck; readiness still never means execution or authorization.

FIRST VIEWPORT: Keep the existing canvas/sidebar and narrow stacked layout.
Explanations wrap in the existing issue list immediately below Check input.

FORM: Code-led copy clarification, seed key not applicable. No new world,
controls, layout, images or motion; current source is the visual authority.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

Preserve missing global PRODUCT.md/DESIGN.md as pre-existing drift, not new work.

### Completed-clarification evidence (Loop 279)

The shipped change is confined to explanation and report-evidence handling in
`web/input-review.js`; `web/index.html`, `web/styles.css`, the graph/sidebar
composition and the existing controls are unchanged. The issue list below
Check input now turns supported backend schema reasons into a next edit instead
of showing the old undifferentiated `input / field` rejection. This is an
ordinary refinement of the incumbent Operate surface, not a new visual system.

Keep these surface-local explanation rules:

- **Declared evidence, specific edit:** required-field guidance is backed by
  the declared parent's `required` list; type guidance uses fixed JSON-type
  language from the declared schema. String-length and numeric bounds appear
  only for compatible types and finite, safely representable constraints.
  Enum failures direct the author to Full input schema without copying values.
- **Payload-relative location:** omit the report's leading `input` segment and
  show a quoted JSON pointer, escaping `~` as `~0` and `/` as `~1`; root guidance
  names the input object. Nested properties and array items resolve through the
  declared contract, not through submitted values.
- **Unknown keys stay private:** undeclared-property guidance names only its
  declared parent object, never the rejected key. Rejected values, arbitrary
  backend messages and unknown reason codes are not repeated. Missing,
  unsupported or inconsistent explanation evidence uses the fixed fallback:
  “Input does not match the contract. Review Full input schema.” Malformed or
  internally inconsistent reports are rejected by the existing safe-error path.
- **Check, correct, explicitly recheck:** the raw-JSON request, ephemeral test
  input, stale-result invalidation, abort/revision/snapshot protections and
  existing mapping diagnostics retain their contracts. The change does not
  run or publish a workflow, resolve credentials, alter exports or establish
  provider availability. Ready still means schema/mapping readiness only.
- **Text within the existing frame:** explanations use `textContent` and the
  existing wrapping issue-list rules. Preserve the current white/neutral
  inspector, blue action, semantic red/green feedback, 6px controls, 12px
  supporting text, monospace JSON and native disclosures; no markup, CSS,
  raster, motion or token vocabulary is added.

Visual evidence under `.impeccable/review/loop279/` includes
`desktop-top.jpg` (1440 × 1000, primary desktop header and diagnostic),
`current-full.png` (actual 1280 × 720 viewport), `mobile-full.png`
(390 × 2358), `mobile-long-full.png` (390 × 2604, long declared field), and
`reflow-640-full.png` (640 × 2445, narrow reflow). `desktop-full.png` and
`desktop.jpg` are earlier scrolled supplemental desktop views, not substitutes
for the top-of-page evidence. The builder opened all captures; this
documentation pass independently opened the primary desktop, actual viewport,
long mobile and 640px views. They retain the desktop sidebar and narrow stacked
layout, with the new diagnostic wrapping beside the existing check boundary.
These synthetic-input captures are review evidence, not shipping raster assets;
no new asset provenance is required. The scoped code-led refinement did not
introduce a concept comp or a new QUALITY BAR artifact.

True 200% browser/text magnification remains **unqualified**: the attempted
native Super-plus shortcut had no observed effect. The 640px capture proves
narrow reflow only and must not be described as magnification evidence. The
fresh independent finish reviewer, `loop279_finish_reviewer`, returned **SHIP**
in the required five-section review with no material fixes, explicitly treating
this qualification gap as non-blocking for the unchanged-CSS, JavaScript-copy-only
scope. That reviewer decoded the required captures and independently passed
all 15 input-review module tests.

The main loop also reports 1,445 Python tests passed (100.778 seconds), 37 Node
tests passed, isolated-wheel qualification passed with 94 members, and a separate installed
`--browser-module-tests` run passing eight real backend reports and all module
checks. The ordinary source real-report test body runs only when its fixture
environment is supplied; the installed qualification supplies actual reports.
These are local gates, not a claim that remote feature/release or roadmap-closure
CI has completed.

The once-run `detector.json` reports inherited Inter use and an advisory for the
actual graph canvas grid; neither is newly introduced or canonized as a rule.
`PRODUCT.md`, `DESIGN.md` and `.impeccable/design.json` remain absent and untouched
as pre-existing documentation drift. The finish wording above does not authorize
inventing global design artifacts or repairing that drift during this refinement.

## Prior extension (Loop 275)

Add workflow-level input review and a local draft preflight before the existing
node parameters. Preserve the canvas, node editing, HTTP inspection, download
contracts and light system-sans/blue language. No new world or runtime authority.
The user was offered contract-plus-preflight versus contract-only; no further
preference has arrived, so implementation follows the non-mutating combined path.
Acceptance: `docs/superpowers/plans/2026-10-22-editor-input-preflight.md`.

## Direction contract

THESIS: Let an author see the required input and check a candidate payload while
staying beside the draft graph, without turning validation into execution.

OWN-WORLD: Inherit white/neutral form surfaces, the existing blue action and
semantic feedback colors, system sans labels, 6px controls and native disclosure.

STORY: Open Workflow input, review declared fields or the absent-contract note,
check non-secret JSON, correct a named field/mapping, then export the unchanged
draft. Loading another workflow clears the test payload and old result.

FIRST VIEWPORT: Keep the graph at left on desktop and the scrolling inspector
at right. Workflow input leads the inspector before Node; a declared contract
opens it. On mobile/actual 810px width it follows the existing graph and wraps
all names. Check input sits directly below its labeled textarea and above the
live result, not in a modal or the already crowded toolbar.

FORM: Code-led local extension of the incumbent Operate surface. No concept
seed applies (seed key: not applicable); no visual-world replacement, imagery,
animation or global token change. Signature interaction is stale-result
invalidation on edits/replacement, followed by explicit recheck.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

This ordinary extension preserves incumbent design files; missing global
PRODUCT.md/DESIGN.md is pre-existing drift, not permission to invent either.

### Completed-extension evidence (Loop 275)

The implemented disclosure in `web/index.html` leads the Node inspector, with
declared field/type/required text, a nested read-only schema, labeled test JSON,
adjacent Check input/Clear input actions, and a polite live status. Its visible
boundary copy distinguishes checking from execution, publication, credential
resolution and provider availability. This is an extension of the incumbent
Operate component language, not a new design system.

Source comparison: `web/styles.css` retains its root palette, incumbent sans
stack, 340px desktop inspector and 900px single-column breakpoint. The new panel
reuses white/neutral fields, blue accent and semantic green/red feedback, 6px
controls, 12px supporting text and monospace JSON. Its 14px native summary,
wrapping names, flexible action row and visible blue focus outlines fit the
existing inspector. No global token, display-face, shadow or motion vocabulary
is introduced.

Preserve these surface-local rules:

- **Contract before parameters:** keep workflow input ahead of Node, opened for
  a declared schema; no-schema and graph-only sources get explicit explanations.
- **Check, never run:** keep Check input beside the ephemeral JSON field and its
  boundary copy. Ready describes schema and required mapping-source readiness
  only, never authorization or provider success.
- **Recheck after change:** `web/input-review.js` invalidates results on input
  edits, clear, document replacement and editor changes; abort/revision and
  snapshot checks prevent stale readiness. `web/app.js` supplies the validated,
  synchronized current draft rather than making the graph a new authority.
- **Private draft, explicit availability:** reset clears input on document
  replacement; exports remain separate from the panel state. Static hosting
  explains the installed helper requirement instead of presenting a pass.
- **Text, not markup:** field names, issue paths and mapping sources render as
  text; long content wraps within the existing responsive inspector.

Visual evidence is the existing native-viewport capture set under
`.impeccable/review/loop275/`: `desktop.png`, `mobile.png`, `mobile-input.png`,
`user-811.png` and `user-input.png`. Desktop, mobile-input and current-width
input captures were inspected during documentation; they show the graph and
input panel retaining their desktop/sidebar and narrow/stacked relationships.
These are synthetic-input review captures, not shipping product raster assets.
The finish-review handoff reports **ship**, with no material fixes. Native
viewport captures plus complementary scrolled input views are the scoped
evidence; the unavailable full-page browser API is not claimed as exercised.

No actual system drift is introduced by this extension. The once-run
`detector.json` records inherited Inter and validation-list side-stripe warnings
and the actual-canvas grid advisory; none becomes a new reusable design rule.
`PRODUCT.md`, `DESIGN.md` and `.impeccable/design.json` remain absent and untouched
as pre-existing documentation drift. This documentation check does not claim
completion of the main loop's Python, CI or release qualification gates.

## Current hardening (Loop 271)

Keep Save Graph exports compatible with strict CLI write-back by materializing
actual live titles, including registered defaults. Do not invent replacement
text for blank titles or relax identity/topology checks. Synchronize pending
parameter edits before serialization in both DSL-backed and graph-only modes. Preserve the existing
editor world and all HTTP inspection behavior. Save feedback must distinguish a
completed graph export from validation alone. This is a scoped harden → polish
correction, with no visual redesign or global context rewrite. Acceptance:
`docs/superpowers/plans/2026-10-22-graph-export-titles.md`.

## Prior hardening (Loop 270)

Preserve configured versus omitted HTTP fields when inspecting, editing, and
saving a node. Unchanged controls must not create a body, headers, method, or
request object. Apply changed fields atomically; reverting restores the selected
baseline. Errors explain explicit reset values. Existing assertion review,
write-back permissions, and the incumbent light/system-sans/blue visual language
remain authoritative. Follow the scoped harden → polish playbooks; this is a
behavioral correction, not a new surface or visual world. Current acceptance:
`docs/superpowers/plans/2026-10-22-http-inspector-roundtrip.md`.

## Prior extension (Loop 268)

## Scope

The editor currently hides HTTP request fields for `http_assert` nodes.
Add a read-only review above the ordinary node fields: method/endpoint,
typed JSON expectations, success/failure destinations from the source DSL,
and expandable complete connector configuration. Selection changes clear the
review. Plain HTTP editing and all write-back permissions retain their contract.
No endpoint requests, credential resolution, new graph authority, or runtime
semantics are introduced.

## Direction contract

THESIS: Let an operator review why this node allows or blocks progress at the
moment they select it. The selected node's actual criteria lead the panel.

OWN-WORLD: Preserve the incumbent light editor, blue accent, neutral form
surfaces, system sans, 6px controls, and standard details disclosure.

STORY: Select a result-check node, read the endpoint and every expected JSON
value, then follow the named match/mismatch destinations. Expand configuration
only when reviewing headers, mappings, or credential handles.

FIRST VIEWPORT: Existing graph at left and inspector at right on desktop;
the new review leads the inspector before generic fields. At narrow widths
it follows the graph in the incumbent single-column layout. Long values wrap.

FORM: Scoped Operate-mode extension of the existing inspector. No concept seed
or new visual world; the existing surface is authoritative. Selection reveals
the review immediately; there is no decorative motion or new primary action.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

This is an ordinary extension: preserve existing design-system files and use
the incumbent code as visual evidence; no new global visual identity is approved.

## Acceptance

Execute the renderer against real-shaped fixtures and DOM stubs: typed scalar
values and hostile strings render as text, not markup; selecting another node
clears stale data; rendering never mutates bindings. Browser verification uses
an imported synthetic Skill, node selection, read-only controls, and unchanged
DSL export. Capture desktop, mobile, and actual viewport in one inspection
batch, with at most one correction round. Finish review and documentation
follow the Impeccable workflow. Full package/CI gates close the loop.

```bash
node --test tests/test_assertion_inspector.cjs
PYTHONPATH=src python3 -m unittest discover -s tests -q
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-loop268
```
