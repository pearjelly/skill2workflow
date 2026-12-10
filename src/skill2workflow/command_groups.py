"""Hierarchical spellings select the same argparse command and options as legacy callers."""
import argparse


_GROUPS = {
    "workflows": {
        "list": "workflows", "show": "workflow", "publish": "publish", "promote": "promote",
        "deprecate": "deprecate", "diff": "workflow-diff", "artifacts": "workflow-artifacts",
        "trigger": "trigger", "run": "run-published",
    },
    "runs": {"list": "runs", "show": "show", "start": "run", "resume": "resume-published",
             "cancel": "cancel-run", "review": "approval-review", "checkpoint": "resume-from-checkpoint"},
    "schedules": {"list": "schedules", "create": "schedule-add", "enable": "schedule-enable",
                  "disable": "schedule-disable", "dispatches": "schedule-dispatches",
                  "run-due": "schedule-run-due", "review": "schedule-dispatch-review",
                  "show-review": "schedule-dispatch-review-get"},
    "skills": {verb: verb for verb in ("parse", "compile", "validate", "explain", "preflight",
                                       "rehearse", "visualize", "write-back", "diff", "accept-draft")},
    "bundles": {verb: "bundle-" + verb for verb in ("create", "verify", "export-dsl", "explain",
                                                   "publish", "diff", "preflight", "run")},
    "state": {"backup": "backup", "restore": "restore", "backup-list": "backup-list",
              "backup-verify": "backup-verify", "backup-readiness": "backup-readiness",
              **{verb: "state-" + verb for verb in ("upgrade", "upgrade-plan", "retention-plan", "retention-apply", "import-json", "export-json")}},
    "service": {"start": "service", **{verb: "service-" + verb for verb in
                ("init", "doctor", "token-rotate", "probe", "wait", "go-live-check", "runtime-info")}},
    "remote": {verb: "service-" + verb for verb in (
        "trigger", "show", "resume", "cancel", "job", "signal", "resume-from-checkpoint", "runs", "run-page", "run-events", "approval-review",
        "audit-events", "audit-consistency", "audit-integrity", "runtime-info", "support-bundle",
        "workflows", "workflow-diff", "workflow-publish", "workflow-deprecate", "workflow-promote",
        "workflow-preflight", "workflow-explain", "workflow-release-preflight", "workflow-release-target-review",
        "recurring-schedules", "recurring-schedule-get", "recurring-schedule-add", "recurring-schedule-update",
        "recurring-schedule-patch", "recurring-schedule-delete", "recurring-dispatches",
        "backup-readiness", "backup-inventory", "backup-retention-plan", "retention-readiness")},
}


def grouped_arguments(argv):
    if not argv or argv[0] not in _GROUPS:
        return argv
    group = argv[0]
    actions = _GROUPS[group]
    if len(argv) > 1 and argv[1] in actions:
        return [actions[argv[1]], *argv[2:]]
    if (len(argv) > 1 and argv[1] in ("-h", "--help")) or (len(argv) == 1 and group not in ("runs", "workflows", "service", "schedules")):
        parser = argparse.ArgumentParser(prog=f"skill2workflow {group}")
        parser.add_argument("operation", choices=list(actions))
        parser.parse_args(["--help"])
    return argv


GROUP_HELP = "Command groups: " + ", ".join(_GROUPS) + ". Use GROUP --help for operations."
