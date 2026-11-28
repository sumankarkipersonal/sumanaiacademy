"""A tiny in-process TTL cache for expensive, read-only aggregates (e.g. admin analytics).

Each gunicorn worker keeps its own copy, which is fine for data that may be a minute
stale. Values are cached per database path so tests (one database each) never share
entries. For multi-server deployments, swap this for Redis behind the same interface.
"""
import threading
import time

from flask import current_app

_lock = threading.Lock()
_store: dict = {}
MAX_ENTRIES = 256


def cached(key, ttl_seconds: int, compute, refresh: bool = False):
    """Return (value, computed_at_epoch). Recomputes when missing, expired or refresh=True."""
    full_key = (current_app.config["DATABASE"], key)
    now = time.time()
    with _lock:
        hit = _store.get(full_key)
    if hit and not refresh and now - hit[1] < ttl_seconds:
        return hit
    value = compute()
    with _lock:
        if len(_store) >= MAX_ENTRIES:
            _store.clear()
        _store[full_key] = (value, now)
    return value, now


def clear() -> None:
    with _lock:
        _store.clear()
