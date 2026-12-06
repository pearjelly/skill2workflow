"""Hash-only links for audit payloads erased by a committed retention batch."""

from itertools import groupby, zip_longest
from operator import itemgetter

import hashlib
import json
import re

from .persistence import read_rows, schema
TYPE = "retention_batch_pruned"


def exists(db):
    return schema.has_table(db, "audit_retention_links")


def initialize(db):
    schema.install(db, schema.RETENTION)


def commitment(rows, *, before=None):
    count = 0
    digest = hashlib.sha256()
    for seq, previous, current in rows:
        if not isinstance(seq, int) or before is not None and seq >= before or not re.fullmatch(r"[0-9a-f]{64}", current) or (
                previous != "" and not re.fullmatch(r"[0-9a-f]{64}", previous)):
            raise ValueError("invalid retained audit link")
        digest.update(f"{seq}:{previous}:{current}\n".encode("ascii"))
        count += 1
    return count, digest.hexdigest()


def valid_receipts(db):
    # Both streams are in receipt order. A missing group, an orphan group,
    # or a link at or beyond its receipt invalidates the commitment.
    with read_rows(db, "select sequence,payload_json from audit_events where event_type=? order by sequence", (TYPE,)) as receipts, \
            read_rows(db, "select receipt,sequence,prev_digest,digest from audit_retention_links order by receipt,sequence") as links:
        for event_row, group in zip_longest(receipts, groupby(links, key=itemgetter(0))):
            if not event_row or not group or event_row[0] != group[0]:
                return False
            try:
                event = json.loads(event_row[1])
                count, digest = commitment((row[1:] for row in group[1]), before=event_row[0])
                if type(event["count"]) is not int or (count, digest) != (event["count"], event["links_sha256"]):
                    return False
            except (KeyError, TypeError, ValueError):
                return False
    return True
