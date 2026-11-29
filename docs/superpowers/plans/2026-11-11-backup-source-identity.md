# Preserve SQLite source identity during offline backup

The scheduler, control and run write guards already freeze normal SQLite
writers. The copy reopened each source by path using create-capable SQLite
connections. A removed file could be recreated before validation failed; a
replacement with the same bytes could be copied without the original lock.
Legacy scheduler synthesis also ignored a scheduler file appearing during
the snapshot.

Record each regular source file identity at preflight. Use explicit existing
read-write URI connections only for locks and read-only URI connections for
copies. Recheck identities around opens and copies, and check the identity
set and state layout before releasing the guards. Refuse an observed change
without publishing a partial output. Keep the stable trusted directory and
offline writer contract; this does not claim protection against deliberate
path exchange or unsupported filesystem operations.

Fault tests cover disappearance after preflight and at both connection
boundaries, byte-identical file replacement, a late legacy scheduler, and a
late layout marker. The focused backup, retention, migration and qualification
suite passed 67 tests. Real-process backup/restore and retention drills passed
eight and seven checks respectively. Documentation navigation and whitespace
checks passed.

The installed-wheel Quickstart passed all 22 checks, and the real legacy
upgrade drill passed all nine checks. Full local discovery passed 2,165 tests
with no failures, errors or skips; the private summary is
`/tmp/skill2workflow-backup-identity-full-20261111/summary.json`. No remote
CI or live provider was used.
