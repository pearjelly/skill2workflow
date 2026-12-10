"""Bounded query contracts used by resource handlers and OpenAPI."""
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from ..domain.inventory import MAX_REMOTE_BACKUP_INVENTORY_ITEMS, MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS
from ..domain.explanation_page import MAX_PAGE_GRAPH_NODES, PAGE_SIZE
from ..dashboard import MAX_AUDIT_EVENT_LIST_ITEMS, MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS, MAX_RUN_PAGE_ITEMS


@dataclass(frozen=True)
class PageQuery:
    label: str
    max_items: int
    max_fields: int
    filters: tuple[str, ...] = ()
    check_limit: bool = False
    check_cursor: bool = False
    client_cursor: tuple[int, str] | None = None

    def client_parameters(self, values):
        """Build the bounded typed SDK query using the same limits and filter names."""
        if values.keys() - {"max_items", *self.filters}:
            raise ValueError(f"{self.label} query contains an unsupported field")
        limit = values.get("max_items", self.max_items)
        if type(limit) is not int or not 1 <= limit <= self.max_items:
            raise ValueError(f"max_items must be an integer from 1 through {self.max_items}")
        if self.client_cursor:
            size, label = self.client_cursor
            cursor = values.get("cursor", "")
            if not isinstance(cursor, str) or len(cursor) > size or not re.fullmatch(r"[A-Za-z0-9_-]*", cursor):
                raise ValueError(f"cursor must be a safe {label} cursor")
        return {"max_items": limit, **{key: str(values[key]) for key in self.filters if values.get(key)}}

    def parse(self, path):
        try:
            fields = parse_qs(urlsplit(str(path)).query, keep_blank_values=True, max_num_fields=self.max_fields)
        except ValueError as error:
            raise ValueError(f"{self.label} query is invalid") from error
        if fields.keys() - {"max_items", *self.filters}:
            raise ValueError(f"{self.label} query contains an unsupported field")

        def one(key):
            values = fields.get(key, [""])
            if len(values) != 1:
                raise ValueError(f"{self.label} query field {key} must appear once")
            return values[0]

        raw = one("max_items")
        try:
            limit = int(raw) if raw else self.max_items
        except ValueError as error:
            raise ValueError(f"{self.label} max_items must be an integer") from error
        if self.check_limit and not 1 <= limit <= self.max_items:
            raise ValueError(f"{self.label} max_items must be an integer from 1 through {self.max_items}")
        result = {key: one(key) for key in self.filters}
        if self.check_cursor and not re.fullmatch(r"[A-Za-z0-9_-]{0,512}", result["cursor"]):
            raise ValueError(f"{self.label} cursor is invalid")
        return {"max_items": limit, **result}

    def parameters(self):
        fields = {"max_items": {"type": "integer", "minimum": 1, "maximum": self.max_items, "default": self.max_items}}
        fields.update({key: {"type": "string"} for key in self.filters})
        if self.check_cursor:
            fields["cursor"].update(maxLength=512, pattern="^[A-Za-z0-9_-]*$")
        return [{"name": key, "in": "query", "required": False, "schema": schema} for key, schema in fields.items()]


class ExplanationQuery:
    max_page = MAX_PAGE_GRAPH_NODES // PAGE_SIZE

    @classmethod
    def client_parameters(cls, page, checksum):
        if type(page) is not int or not 1 <= page <= cls.max_page:
            raise ValueError("invalid explanation page")
        fields = {"node_page": page}
        if checksum is not None:
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise ValueError("invalid explanation checksum")
            fields["expected_checksum"] = checksum
        return fields

    @classmethod
    def parse(cls, path):
        query = urlsplit(path).query
        if not query:
            return None
        fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if fields.keys() - {"node_page", "expected_checksum"} or any(len(values) != 1 for values in fields.values()):
            raise ValueError("invalid explanation query")
        page = fields.get("node_page", [""])[0]
        checksum = fields.get("expected_checksum", [None])[0]
        if not re.fullmatch(r"[1-9][0-9]{0,2}", page):
            raise ValueError("invalid explanation page")
        options = cls.client_parameters(int(page), checksum)
        return {"page": options["node_page"], "expected_checksum": options.get("expected_checksum")}

    @classmethod
    def parameters(cls):
        return [{"name": "node_page", "in": "query", "required": False,
                 "schema": {"type": "integer", "minimum": 1, "maximum": cls.max_page}},
                {"name": "expected_checksum", "in": "query", "required": False,
                 "schema": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}]


RUN_PAGE = PageQuery("run page", MAX_RUN_PAGE_ITEMS, 8, ("cursor", "status", "workflow_id"))
AUDIT_PAGE = PageQuery("audit event", MAX_AUDIT_EVENT_LIST_ITEMS, 12,
                       ("cursor", "workflow_id", "workflow_version", "run_id", "event_type"), client_cursor=(128, "audit event"))
DISPATCH_PAGE = PageQuery("recurring schedule dispatch page", MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_ITEMS, 4, ("cursor",),
                          client_cursor=(512, "recurring dispatch page"))
BACKUPS = PageQuery("backup inventory", MAX_REMOTE_BACKUP_INVENTORY_ITEMS, 2, check_limit=True)
BACKUP_PAGE = PageQuery("backup inventory page", MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS, 3, ("cursor",),
                        check_limit=True, check_cursor=True, client_cursor=(512, "remote backup inventory page"))

PAGED_ROUTES = {
    "workflow_explanation": ExplanationQuery,
    "run_page": RUN_PAGE,
    "audit_event_list": AUDIT_PAGE,
    "all_dispatch_pages": DISPATCH_PAGE,
    "recurring_schedule_dispatch_page": DISPATCH_PAGE,
    "backup_inventory": BACKUPS,
    "backup_inventory_page": BACKUP_PAGE,
}
