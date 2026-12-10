"""Bounded SQL projections shared by the SQLite and PostgreSQL stores."""
from contextlib import contextmanager


def validate_limit(value, maximum, label, *, through="through"):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{label} must be an integer from 1 {through} {maximum}")


@contextmanager
def read_snapshot(connection):
    """Keep a multi-query read consistent and preserve an enclosing transaction."""
    own = not connection.in_transaction
    if own:
        connection.execute("begin")
    try:
        yield connection
    finally:
        if own:
            connection.rollback()


def status_counts(connection, table, predicates=(), values=(), buckets=()):
    """Count the entire filtered population, retaining empty public status buckets."""
    counts = dict.fromkeys(buckets, 0)
    query = f"select status, count(*) from {table}{_where(predicates)} group by status order by status"
    for status, count in connection.execute(query, values):
        name = str(status)
        key = "other" if buckets and name not in counts else name
        counts[key] = counts.get(key, 0) + int(count)
    return counts


def _where(predicates):
    return " where " + " and ".join(predicates) if predicates else ""


def public_window(items, total, limit, **continuation):
    return {"max_items": limit, "total": total, "returned": len(items),
            **(continuation or {"truncated": len(items) < total})}


def inventory_metadata(items, total, counts, limit, **continuation):
    """Describe the full population and the selected rows for list and cursor inventories."""
    summary = {"total": total, "status_counts": counts}
    return summary, public_window(items, total, limit, **continuation)


def status_inventory(version, collection, items, *, total, counts, limit, **scope):
    """Build a bounded inventory after its caller applies the appropriate field disclosure rules."""
    summary, window = inventory_metadata(items, total, counts, limit)
    return {"schema_version": version, **scope, collection: items, "summary": summary, "window": window}


def status_page(connection, *, table, columns, order, limit, before, label, decode,
                filters=(), join="", buckets=()):
    """Seek on a timestamp and unique ID. SQL identifiers come from the calling store."""
    keys = [field.rsplit(".", 1)[-1] for field in order]
    cursor = tuple(str(value or "") for value in before)
    if bool(cursor[0]) != bool(cursor[1]):
        raise ValueError(f"{label} page cursor must contain {keys[0]} and {keys[1]}")
    predicates = [f"{field} = ?" for field, value in filters if value]
    values = [str(value) for _, value in filters if value]
    with read_snapshot(connection):
        counts = status_counts(connection, table, predicates, values, buckets)
        sort_columns = ", ".join(order)
        if cursor[0]:
            predicates.append(f"({sort_columns}) < (?, ?)")
            values.extend(cursor)
        records = connection.execute(
            f"select {columns}, {sort_columns} from {table} {join}{_where(predicates)} "
            f"order by {order[0]} desc, {order[1]} desc limit ?",
            [*values, limit + 1],
        ).fetchall()
    selected = records[:limit]
    has_more = len(records) > limit
    next_cursor = dict(zip(keys, map(str, selected[-1][-2:]), strict=True)) if has_more else None
    return {
        "total": sum(counts.values()),
        "status_counts": counts,
        "items": [decode(row) for row in reversed(selected)],
        "has_more": has_more,
        "next_cursor": next_cursor,
    }
