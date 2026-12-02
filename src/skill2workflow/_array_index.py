"""Bounded list-index decoding shared by runtime and input preflight."""

import unicodedata
from typing import Optional


def bounded_array_index(token: str, length: int) -> Optional[int]:
    """Resolve decimal digits without building an arbitrarily large integer.

    Preserve the runtime's existing leading-zero and Unicode decimal-digit
    behavior. Other digit-like characters are not valid Python integers.
    """
    if length <= 0 or not token.isdecimal():
        return None
    index = 0
    for character in token:
        index = index * 10 + unicodedata.decimal(character)
        if index >= length:
            return None
    return index
