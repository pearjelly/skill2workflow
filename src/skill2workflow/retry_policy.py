"""Resolve the two independent retry overrides for execution and static review."""

from typing import Dict


MAX_RETRY_BACKOFF_MS = 60_000


def effective_retry_policy(retry: object, policies: object) -> Dict[str, int]:
    defaults = policies.get("default_retry") if isinstance(policies, dict) else None

    def setting(key: str) -> int:
        value = retry.get(key) if isinstance(retry, dict) else None
        if value is None and isinstance(defaults, dict):
            value = defaults.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    return {"max_attempts": setting("max_attempts"),
            "backoff_ms": min(setting("backoff_ms"), MAX_RETRY_BACKOFF_MS)}
