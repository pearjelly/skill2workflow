# Bind backup reports to verified manifests

Creation and verification used to reopen `manifest.json` for their report.
The red tests observed a successful publication reported as failure after
the second read was refused, and a verification report returning an
artifact count that was never verified. Inventory and verification also
read arbitrarily large manifests and could accept repeated keys or let an
invalid layout type or out-of-range timestamp abort an entire inventory.

Share one owner-only, regular-file manifest reader between verification,
restore, and both inventory routes. Check the opened file identity and
metadata before and after a bounded read. Refuse oversized input before
decoding, including files growing during the read, and make the open
nonblocking if a FIFO replaces the file. Decode strict UTF-8 JSON with
unique keys and bounded integer conversion. A selected invalid backup
does not abort the inventory. Write new manifests incrementally within
the same 16 MiB ceiling. Creation prepares its report before publication
and verification reports the manifest it actually checked.

The limit is on manifest metadata, not SQLite files or total backup size.
This is not a cross-file snapshot of backups being modified concurrently.
Manifest and state schema versions, Workflow DSL, and the normal output
structure are unchanged.

The focused state suite passed 81 tests. The authenticated inventory and
package qualification tests passed 25 tests. Linux container verification
passed 47 tests, and the malformed JSON, open-replacement, and growth
regressions also passed on Python 3.9. Earlier current-layout and legacy
backup sets were each verified and restored with the new reader. The
backup/restore, retention, and upgrade service drills passed all 8, 7, and
9 checks, respectively. Documentation navigation and whitespace checks
passed. No remote CI or live provider was used.

Full local discovery passed all 2,180 tests, including the installed-wheel
Quickstart, with no failures, errors, or skips. The private run summary is
`/tmp/skill2workflow-manifest-full-20261111/summary.json`.
