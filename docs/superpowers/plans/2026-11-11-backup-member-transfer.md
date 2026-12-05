# Verify and restore only declared backup members

Restore used path-based copy after validating the backup. With the old
implementation, a byte-identical link introduced after verification could
be followed at either the file or parent directory. The verifier opened
members without binding the actual file to the pre-read check. Its directory
walk also ignored unexpected empty directories, dangling links, and FIFOs.
The fault tests reproduced these failures before the changes.

Open declared members read-only through checked descriptors. Where supported,
open each parent relative to its already-open directory without following
links. Require regular, owner-only files; check their identity before and
after reading. Stream at most the declared length, then use a one-byte probe
to detect growth without copying the byte. Restore independently checks the
staged size and digest and runs normal SQLite and workflow checks before
publication. Verification visits only the directory tree implied by the
manifest and rejects the first undeclared or incompatible entry.

This does not make a concurrently edited backup an atomic snapshot.
Operators still need a stable, protected backup directory. No backup schema,
Workflow DSL, SQLite layout, or release version changed.

The macOS focused suite passed 108 tests. The unprivileged Linux container
suite passed 86 tests, and the five focused transfer regressions passed on
macOS Python 3.9. Previous current and legacy backups both restored with the
new reader. The backup/restore, retention, and upgrade service drills passed
all 8, 7, and 9 checks respectively. The regression tests are included in
installed-wheel qualification. Documentation and whitespace checks passed.

Full local discovery passed all 2,184 tests, including the installed-wheel
Quickstart, with no failures, errors, or skips. The private summary is
`/tmp/skill2workflow-member-transfer-full-20261111/summary.json`. No remote CI
or live provider was used.
