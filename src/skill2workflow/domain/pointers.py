"""JSON Pointer lookup shared by decisions, HTTP mappings and preflight."""
from .._array_index import bounded_array_index

MISSING = object()


def tokens(pointer):
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer.split("/")[1:]]


def from_tokens(parts):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def lookup(document, pointer, *, mapping=False):
    if pointer == "" and not mapping:
        return document
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return MISSING
    current = document
    for token in tokens(pointer):
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list):
            # Legacy HTTP input mappings admit leading zeroes and decimal digits.
            if not mapping and (not token.isascii() or len(token) > 9 or (len(token) > 1 and token[0] == "0")):
                return MISSING
            index = bounded_array_index(token, len(current))
            if index is None:
                return MISSING
            current = current[index]
        else:
            return MISSING
    return current


def mapping_value(document, pointer):
    return lookup(document, pointer, mapping=True)
