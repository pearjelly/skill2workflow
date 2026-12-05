# Separate current planning from completed delivery records

## Evidence and scope

The roadmap had 8,702 lines. Completed Loop 56–260 details appeared beneath
`Active Loop`, while completed Loop 261–285 details, completion matrices and
delivery-time exclusions appeared beneath `Rolling Loop Queue`. Current
planning occupied 8,580 lines before the actual `Delivery History` heading.
This contradicted the approved current-first roadmap information architecture
and made old scope snapshots look like prospective work.

Keep the same roadmap file and its evidence. Move completed detail, matrices,
scope snapshots, unnumbered follow-up records and the long Production Baseline
evolution into six explicitly labeled history disclosures. Put actual current
status, gates, active-loop status, selection rules and the capability baseline
first. Add direct navigation, and distinguish delivery-time exclusions from
the current supported contract.

This is documentation organization, not a new product direction. Do not change
loop completion, release or maturity claims, Workflow DSL, runtime behavior,
specifications or dependencies. Keep all existing public heading anchors and
all historical text/links, including existing worktree changes.

## Acceptance

- Current planning ends before history within 160 lines and contains no
  completed numbered-loop heading or completion row.
- Completed numbered detail and summary rows belong inside the history
  disclosures, not the active loop or selection queue.
- All 245 preexisting public anchors remain, with valid roadmap links. The
  standard documentation checker includes root ROADMAP as a required fourth
  entrypoint, not just as a reachable target.
- Compare the seven moved content blocks and all completion rows against a
  pre-edit snapshot, not just selected phrases or the committed HEAD.
- Verify the actual GFM-to-HTML rendering keeps six default-closed disclosures,
  all 230 numbered detail headings inside them, and current policy outside.
- Preserve historical specialist tests; run all documentation tests, Python
  3.9 structural checks, documentation navigation and complete discovery.

## Evidence

The new tests first reproduce 8,580 planning lines and no explicit history
disclosures. After reorganization, current planning occupies 117 lines.
All 25 final structure/roadmap/navigation tests pass, including under Python 3.9.6,
and the specialist `*docs.py` discovery passes 153 tests.

The original seven history blocks are retained exactly after trimming boundary
newlines; their SHA-256 values, all 326 original completion rows, 245 public
anchors and valid links are recorded in
`/tmp/skill2workflow-roadmap-structure.UIV9Dx/preservation-report.json`.
The source snapshot SHA-256 is
`268ec9afa14cfb1b6de71231bb8438626a019c628af4e55c1c70a3f3369dd7bd`;
it captures the actual pre-edit worktree, not just HEAD. Pandoc's GFM-to-HTML
output confirms six default-closed disclosures, all 230 numbered detail
headings inside them, all previous anchors, and ten unfolded current sections.

The first ordinary complete discovery reaches the unchanged 240-second
supervisor limit and exits 124 without a summary. Its empty failure log is not
a pass and does not establish the cause of the timeout. This evidence remains
under `/tmp/skill2workflow-roadmap-structure.UIV9Dx/full/`.
A temporary timing driver then also timed out, but it lacked a multiprocessing
entry guard. Its re-entry caused five WAL child EOF errors, so that run is
invalid qualification evidence and is not attributed to a project regression.
The script, bounded progress and failure log remain under the same evidence
root (`trace_full_tests.py`, `trace-progress.jsonl`, `full-traced/`). The guarded
replacement first passes all five affected real-WAL cases without errors.
Its complete unchanged discovery also reaches the 240-second limit, with no
recorded failure and no summary; the last recorded cases are in trigger-run
review. This result is retained in `full-guarded-full/` and
`trace-progress-guarded-full.jsonl`, not marked passing.

A separate read-count experiment confirms that one navigation query reads the
large roadmap 11 times, because new in-page links repeatedly reparse it. Tests
first reproduce repeated reads and protect fresh results after file changes.
The checker now shares document, visible-text and anchor parsing only within
each operation, preserving error checks and freshness across operations. The
same query keeps the same route while reducing roadmap reads from 11 to one
and total document reads from 349 to 160. The final specialist documentation
run passes all 153 tests in 4.318 seconds locally. Read counts establish
avoidable work; the elapsed samples do not prove the entire cause of the
original timeout.

Final ordinary discovery, using the original diagnostic driver rather than
the temporary timing wrapper, passes all 2,486 tests with zero failures,
errors, skips, capture errors or truncation. The unchanged 240-second
supervisor returns status zero without a timeout; no test or limit was removed.
Its private summary is
`/tmp/skill2workflow-roadmap-structure.UIV9Dx/full-final/summary.json`.
The earlier timeouts and invalid temporary diagnostic remain separate evidence,
not erased by this pass. Preservation/rendered-structure, documentation navigation
and whitespace checks pass. No remote CI, release or maturity advance is claimed.
The broad project goal remains active, and maturity remains Self-hosted Beta.
