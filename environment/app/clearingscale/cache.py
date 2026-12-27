from __future__ import annotations

import json
from typing import Any, Callable


def estimate_payload_bytes(value: Any) -> int:
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    return len(json.dumps(value, default=str, separators=(",", ":")).encode("utf-8"))


class BoundedSnapshotCache:
    """Baseline v1 cache: unbounded dictionary without LRU, byte cap, TTL, or Single-Flight."""

    def __init__(
        self,
        max_entries: int = 128,
        max_bytes: int = 262_144,
        ttl_sec: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl_sec = ttl_sec
        self._store: dict[str, Any] = {}
        self.hits = 0
        self.misses = 0

    @property
    def current_bytes(self) -> int:
        return sum(estimate_payload_bytes(k) + estimate_payload_bytes(v) for k, v in self._store.items())

    def __len__(self) -> int:
        return len(self._store)

    def get(self, key: str) -> Any | None:
        if key in self._store:
            self.hits += 1
            return self._store[key]
        self.misses += 1
        return None

    def put(self, key: str, value: Any) -> None:
        self._store[key] = value

    def get_or_load(self, key: str, loader: Callable[[], Any]) -> Any:
        val = self.get(key)
        if val is not None:
            return val
        loaded = loader()
        self.put(key, loaded)
        return loaded
