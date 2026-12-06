"""Hash-only links for audit payloads erased by a committed retention batch."""

import hashlib
import json
import re

from .persistence import schema
TYPE = "retention_batch_pruned"


def exists(db):
    return schema.has_table(db, "audit_retention_links")


def initialize(db):
    schema.install(db, schema.RETENTION)


def commitment(rows):
    count = 0
    digest = hashlib.sha256()
    for seq, previous, current in rows:
        if not isinstance(seq, int) or not re.fullmatch(r"[0-9a-f]{64}", current) or (
                previous != "" and not re.fullmatch(r"[0-9a-f]{64}", previous)):
            raise ValueError("invalid retained audit link")
        digest.update(f"{seq}:{previous}:{current}\n".encode("ascii"))
        count += 1
    return count, digest.hexdigest()


def valid_receipts(db):
    if db.execute("""select 1 from audit_retention_links l left join audit_events a on a.sequence=l.receipt
                     where l.sequence>=l.receipt or a.event_type is null or a.event_type!=? limit 1""", (TYPE,)).fetchone():
        return False
    for receipt, payload in db.execute("select sequence,payload_json from audit_events where event_type=?", (TYPE,)):
        try:
            event = json.loads(payload)
            count, digest = commitment(db.execute(
                "select sequence,prev_digest,digest from audit_retention_links where receipt=? order by sequence",
                (receipt,),
            ))
            if not count or type(event["count"]) is not int or (count, digest) != (event["count"], event["links_sha256"]):
                return False
        except (KeyError, TypeError, ValueError):
            return False
    return True
