# Make local ingress-token rotation exclusive and diagnosable

A real contender process could publish while the first rotation was paused
between its last identity check and rename. Both operations then returned
success. A same-inode rewrite during generation was also overwritten, and
an occupied temporary name could be deleted even though this invocation had
not created it. A post-rename sync error was indistinguishable from refusal
before publication.

Acquire a nonblocking advisory lock on the checked private directory
descriptor before reading or generating a token. Use that descriptor for
temporary creation, publication, cleanup, and sync; there is no separate
lock file or unlocked fallback. The advisory lock only serializes cooperating
rotations on a supported local filesystem. See the
[Linux flock manual](https://man7.org/linux/man-pages/man2/flock.2.html)
and [macOS flock manual](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/flock.2).

Check original file metadata before publication and admit only new token
values whose encoded file fits the existing reader limit. Refuse occupied
temporary names without removing them. When replacement already happened
but sync or path verification failed, state that distinction in the fixed
diagnostic. The success result, ingress protocol, Workflow DSL, and state
layout are unchanged.

The real cross-process test verifies immediate conflict with no state change
by the contender, then successful rotation after release. Faults cover
same-inode edits, an occupied temporary name, unreadable output size,
directory sync failure, parent change at publication, and unsupported
locking. The focused suite passed 69 tests, macOS Python 3.9 passed the
32 bootstrap tests, and the unprivileged Linux suite passed 40 rotation
and secret-read tests. All six real local security drill checks passed.
The seven rotation cases are included in installed-wheel qualification.
Documentation and whitespace checks passed.

Full local discovery passed all 2,208 tests, including the installed-wheel
Quickstart, with no failures, errors, or skips. The private summary is
`/tmp/skill2workflow-token-rotation-lock-full-20261111/summary.json`.
No remote CI, real credentials, or deployment were used.
