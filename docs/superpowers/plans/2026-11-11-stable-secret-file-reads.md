# Reject changes observed during token and credential reads

The previous ingress reader checked a descriptor at open but did not
recheck it or the path after reading. In a threaded loopback service,
replacing the token after the first read allowed the old token to authorize
a guarded decision. The directory and local credential readers also had
post-open gaps. A regular file switched to a FIFO between inspection and
open could block all three readers.

Use the same bounded regular-file reader for ingress (including service
clients), execution-time directory values, and the explicit local JSON
credential map. Open with no-follow and nonblocking flags where available,
compare file identity and metadata, and recheck the descriptor and path
after reading. For the directory provider, open relative to the validated
directory descriptor where supported and recheck its identity. Directory
timestamps are not used: rotation of a different handle does not interrupt
reads of an unchanged file. Preserve all three limits and the existing
owner-only policy; local evaluation maps gain no permission requirement.

After the fix, the in-flight decision returns a compact 503 without a
connector effect or state transition. A later request with the old token
returns 401, and an explicit guarded decision with the new token succeeds.
A service client detecting local replacement sends no request. Tests also
cover FIFO replacement, in-place rewrite, chmod, directory replacement,
and an exact max-plus-one growth read. This does not roll back requests
that finished authentication before rotation, change bearer formats,
or provide full revocation synchronization.

The focused macOS suite passed 84 tests before adding the client no-send
case; all eight final regression tests and all 21 Python 3.9 credential
tests passed. The final unprivileged Linux run passed 25 focused cases.
The real local security drill passed all six checks,
including both normal rotation paths, secret-free audit, and shutdown.
Installed-wheel qualification includes the entire regression class.
Documentation and whitespace checks passed.

Full local discovery passed all 2,201 tests, including the installed-wheel
Quickstart, with no failures, errors, or skips. The private summary is
`/tmp/skill2workflow-secret-file-reads-full-20261111/summary.json`. No remote
CI, credential provider, or deployment was used.
