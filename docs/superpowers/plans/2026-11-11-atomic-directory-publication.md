# Publish verified state without replacing another destination

Backup, restore, retention and upgrade all rejected occupied destinations at
preflight but used a replacing rename after verification. Four fault tests
created an empty destination at that late boundary. Before the fix, every
operation incorrectly reported success and replaced it.

Use one atomic no-replacement directory rename on the same filesystem at each
commit point. Keep the early check for fast feedback, but do not depend on it
for correctness. If the destination is occupied, preserve it and report the
same conflict as at preflight; on unsupported platforms or filesystems, refuse
publication. Keep the trusted, stable destination-parent and offline source
requirements. This is not a power-loss durability guarantee and does not
change backup manifests, SQLite layouts, or Workflow DSL.

The Linux [rename manual](https://man7.org/linux/man-pages/man2/renameat2.2.html)
specifies the no-replacement flag and filesystem support requirement. The
macOS [rename manual](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/rename.2)
documents the exclusive flag. A Windows host uses Python's
[existing-target refusal](https://docs.python.org/3.9/library/os.html#os.rename)
in `os.rename`; Windows was not part of this validation.

The tests check that the competing directory's inode and contents are unchanged
and the staged result is cleaned up. An upgrade conflict retains the separately
verified pre-upgrade backup. Additional tests exercise file and dangling
symlink conflicts, two publishers racing for the same name, complete publication,
and a path-free CLI failure when the filesystem cannot provide the guarantee.
The four operation-level regressions are also part of installed-wheel testing.

Local checks: all 74 focused tests passed in the Debian Linux container before
the additional CLI fault case was added. The nine new tests passed on macOS
with Python 3.9 and in an unprivileged Linux container on tmpfs. Real-process
backup/restore, retention, and legacy upgrade drills passed all 8, 7, and 9
checks respectively. Documentation navigation and whitespace checks passed.

Full local discovery passed all 2,174 tests, including the installed-wheel
Quickstart, with no failures, errors or skips. The private run summary is
`/tmp/skill2workflow-directory-publication-full-20261111/summary.json`. No
remote CI, live provider, or release was used.
