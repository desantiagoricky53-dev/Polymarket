"""Redis state store for dashboard. Falls back to in-memory dict."""

from __future__ import annotations
import json, logging
from typing import Any, Optional
import config

log = logging.getLogger(__name__)
_redis = None
_fallback: dict[str, str] = {}


def _get_redis():
    global _redis
    if _redis is not None:
        return _redis
    try:
        import redis
        _redis = redis.from_url(config.REDIS_URL, decode_responses=True)
        _redis.ping()
        return _redis
    except Exception:
        return None


def put(key: str, value: Any, ttl: int = 3600) -> None:
    data = json.dumps(value, default=str)
    r = _get_redis()
    if r:
        try:
            r.setex(key, ttl, data)
            return
        except Exception:
            pass
    _fallback[key] = data


def get(key: str) -> Optional[Any]:
    r = _get_redis()
    if r:
        try:
            raw = r.get(key)
            return json.loads(raw) if raw else None
        except Exception:
            pass
    raw = _fallback.get(key)
    return json.loads(raw) if raw else None


def append_to_list(key: str, value: Any, max_len: int = 500) -> None:
    existing = get(key) or []
    existing.append(value)
    if len(existing) > max_len:
        existing = existing[-max_len:]
    put(key, existing, ttl=86400)
