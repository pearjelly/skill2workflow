# Refresh guarded local commands at each approval gate

Quickstart emits guarded argv for the first gate. After a decision returned
`waiting`, operators had to find the next event ordinal in the redacted
detail and manually substitute it into a command. Reusing the initial command
is correctly fenced, but that did not provide a simple recovery path.

`approval-review` reads the existing SQLite compact snapshot without
initialization. It reports the run and current node, offers redacted
inspection, and emits approval and rejection commands only when the latest
bounded evidence contains a matching, unsuperseded waiting event. Its absolute
ordinal is shared by both commands; no decision is made by the review.
POSIX shell commands are quoted, and JSON provides exact argv for tooling.
Paths unsafe to show in a shell command require the JSON mode. The report
does not include input, connector results, tokens, or raw errors.

Use local decision commands only with the service stopped. The authenticated
service path, Workflow DSL, Quickstart result, SQLite layout, and prior CLI
outputs are unchanged. This is not a new ownership or concurrency guarantee.

The command tests verify no state writes, a later gate with ordinal above
the returned tail length, stale or missing evidence, and correct shell
quoting. The real loopback two-stage example now retrieves its fresh second
decision from the command: review sends no HTTP request, first-gate commands
are fenced at the second gate, and only explicit approval sends the second
POST. The alternate rejection path sends no second POST.

The focused macOS suite passed 66 tests; the final command and loopback
checks passed separately. Python 3.9 passed the five command cases, and
Linux passed eleven focused cases. Documentation, example secret hygiene,
and whitespace checks passed. The full review class and the two-stage
fixture are admitted to the existing installed-wheel qualification.

The actual CLI produced copyable instructions for a workspace path with
spaces. Full local discovery passed all 2,189 tests, including the installed
Quickstart, with no failures, errors, or skips. The private summary is
`/tmp/skill2workflow-approval-review-full-20261111/summary.json`. No remote
CI, deployment, or real provider was used.
