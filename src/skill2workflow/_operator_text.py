"""Presentation-only escaping for untrusted identifiers in operator text."""

import json
import unicodedata


def operator_text(value: object) -> str:
    """Make controls visible while preserving ordinary Unicode and DSL values."""
    return "".join(
        json.dumps(char, ensure_ascii=True)[1:-1]
        if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else char
        for char in str(value)
    )
