"""Wire format shared by the operator inventory cursors."""
import base64
import json
import re


def encode_cursor(fields):
    data = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def decode_cursor(token, *, keys, label, limit=512):
    if not isinstance(token, str) or not 0 < len(token) <= limit or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise ValueError(f"{label} cursor is invalid")
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        fields = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{label} cursor is invalid") from error
    if not isinstance(fields, dict) or fields.keys() != keys:
        raise ValueError(f"{label} cursor is invalid")
    return fields
