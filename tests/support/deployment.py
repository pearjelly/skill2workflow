"""Real bootstrap files for deployment and systemd contract tests."""
from pathlib import Path

from skill2workflow.service_bootstrap import initialize_service_workspace
from skill2workflow.systemd_service import write_systemd_service_unit


def bootstrapped_config(root, **options):
    return Path(initialize_service_workspace(root, **options)["config_file"])


class UnitWorkspace:
    def __init__(self, parent, *, executable=None, unit_name="skill2workflow.service", script="#!/bin/sh\n", **bootstrap):
        initialized = initialize_service_workspace(parent / "workspace", **bootstrap)
        self.config = Path(initialized["config_file"])
        self.state = Path(initialized["state_dir"])
        self.credentials = Path(initialized["credential_directory"])
        self.executable = executable or parent / "skill2workflow"
        self.executable.parent.mkdir(parents=True, exist_ok=True)
        self.executable.write_text(script, encoding="utf-8")
        self.executable.chmod(0o700)
        self.output = parent / unit_name

    def write(self, output=None, *, user="workflow", executable=None, **options):
        return write_systemd_service_unit(self.config, output or self.output, service_user=user,
                                         executable=executable or self.executable, **options)
