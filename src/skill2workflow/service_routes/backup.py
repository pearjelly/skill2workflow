"""Read-only backup and retention resources."""

from .. import service as service_module
from ..api.transport import admitted, projection, read_contract
from ..domain import resources
from ..domain.requests import OPERATIONS


class BackupRoutes:
    @admitted(empty="backup readiness request must not include a body")
    @projection(resources.BACKUP_READINESS)
    def _handle_backup_readiness(self):
        return service_module.build_state_backup_readiness_report(self.runtime_service.config.state_dir)

    def _backup_directory(self, label):
        path = self.runtime_service.config.backup_parent_dir
        if path is None:
            raise service_module.WebhookError(f"{label} unavailable", status_code=503)
        return path

    def _inventory(self, label, query_reader, build):
        content_length = service_module._content_length(self)
        try:
            query = query_reader(self.path)
        except ValueError as error:
            raise service_module.WebhookError(str(error), status_code=400) from error
        if content_length:
            raise service_module.WebhookError(f"{label} request must not include a body", status_code=400)
        return build(self._backup_directory(label), **query)

    @admitted()
    @projection(resources.BACKUPS)
    def _handle_backup_inventory(self):
        return self._inventory("backup inventory", service_module._backup_inventory_query,
                               service_module.build_remote_backup_inventory)

    @admitted()
    @projection(resources.BACKUP_PAGE)
    def _handle_backup_inventory_page(self):
        try:
            return self._inventory("backup inventory page", service_module._backup_inventory_page_query,
                                   service_module.build_remote_backup_inventory_page)
        except ValueError as error:
            if "cursor is invalid" in str(error):
                raise service_module.WebhookError("backup inventory page cursor is invalid", status_code=400) from error
            raise

    def _read_policy(self, operation, normalize):
        contract = OPERATIONS[operation]
        try:
            request = read_contract(self, contract.request, "expected one policy object")
            return normalize(request["policy"])
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            raise service_module.WebhookError(f"{contract.label} rejected", status_code=400) from error

    @admitted()
    @projection(OPERATIONS["retention_readiness"])
    def _handle_retention_readiness(self):
        policy = self._read_policy("retention_readiness", service_module.normalize_retention_policy)
        return service_module.build_state_retention_readiness_report(
            self.runtime_service.backend or self.runtime_service.config.state_dir, policy,
        )

    @admitted()
    @projection(OPERATIONS["backup_retention_plan"])
    def _handle_backup_retention_plan(self):
        policy = self._read_policy("backup_retention_plan", service_module.normalize_backup_retention_policy)
        return service_module.build_remote_backup_retention_plan(self._backup_directory("backup retention plan"), policy)
