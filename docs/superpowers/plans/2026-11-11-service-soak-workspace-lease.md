# Protect service-soak evidence during concurrent runs

The service cutover drill previously resolved the work path before checking
whether it was a symlink, read the marker through links, and removed the whole
directory without coordinating with another running drill. Reuse the existing
smoke-workspace lease with the exact legacy service-soak marker. Hold ownership
through reset, service startup/cutovers, shutdown and evidence publication;
return or print a success only after release. Refuse a busy or linked directory
before starting a service. Preserve the existing 0.1.0 evidence schema, command
arguments, cycle limits, runtime behavior and timeout budgets. This coordinates
cooperating local processes, not older runners or hostile path replacement.

The initial three test-first cases fail before implementation: one failure and
two errors show the missing lease and the linked target reaching a launch
boundary. After implementation, six workspace cases cover target and marker
links, an independent busy process, legacy marker reuse, lifetime ownership and
failure to release. The complete class is required by the isolated installed
gate, with the existing exact-count/no-skip rule. The real local three-cycle
drill passes all ten checks with 18 triggers, 18 persisted runs and four
service starts. The final separately supervised full run passes all 2,126 tests
without failures, errors, skips, timeout or diagnostic capture errors.

Private evidence is under `/tmp/skill2workflow-soak-lease.IWOxoy/`, including
the real soak report and separate initial/final full-test summaries. No
independent wheel build overlapped either full run. These local checks do not
establish production maturity or external-provider behavior, and no release,
push or remote CI dispatch is implied.
