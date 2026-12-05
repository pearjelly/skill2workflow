# Make the first service-start check actionable and restart-accurate

Quickstart already hands off an exact Service Doctor command. Its JSON codes
require a guide lookup, and its raw bind probe disagrees with the runtime's
listener options. A real loopback connection closed by the server reproduced
`address_unavailable` from Doctor while the runtime could already listen again.
The raw bind probe also did not test whether the socket could enter listening
state and handled `localhost` differently from runtime startup.

Use the shared runtime listener setup for a brief bind-and-listen probe. Close
it without accepting connections, creating runtime state, contacting a
provider, or acquiring the lease. Keep the advisory scope; the probe neither
reserves the port nor proves live readiness. Keep the report schema, fixed
codes and exit statuses. The running-service gate still skips only this probe.

Offer a fixed, value-free `--format text` checklist and use it in the terminal
Quickstart handoff. Give next steps for configuration, permissions, unavailable
inputs, invalid state and busy ports without displaying a configured path,
token, or raw exception. Keep existing JSON and its exact Quickstart argv by
default. No Workflow DSL or service API change is needed.

Acceptance includes real active-port and restart evidence, simulated listen
failure with socket cleanup, text/JSON exit parity, no workspace mutation,
and a successful Doctor invocation from the printed Quickstart command. The
installed gate exercises the same cases and both console output formats.

The platform check used macOS system Python 3.9.6 with SQLite 3.54.0. The
15 Doctor and Quickstart tests passed. The separate running-service gate
intermittently failed: five of 16 repeated trials were not ready after the
local Doctor passed with `bind` skipped. Each failed trial reported a
scheduler `OperationalError` with `disk i/o error`. This is consistent with
the documented local SQLite issue; this run did not capture an extended
SQLite error code or establish its underlying cause. No checks were bypassed.

The focused source and documentation suite passed 60 tests. Full supervised
discovery on Python 3.14.2 passed all 2,310 tests, including installed-wheel
qualification, with no failures, errors, skips, or timeout under the existing
240-second deadline. The local full-suite summary is
`/tmp/skill2workflow-service-doctor-terminal-full-20261112/summary.json`.
Documentation navigation and whitespace checks passed. No remote CI run,
release, or maturity change is claimed.
