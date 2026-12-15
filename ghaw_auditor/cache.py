"""Caching layer for GitHub API responses."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from pathlib import Path

from platformdirs import user_cache_dir

logger = logging.getLogger(__name__)


class Cache:
    """TTL cache for GitHub API strings (ref SHAs, manifest text) in sqlite3.

    Values are stored as TEXT and read back as TEXT, with no deserialization
    step. This replaced diskcache, whose `get` unpickles any row stored in
    pickle mode (CVE-2025-69872, no fixed release): anyone able to write the
    cache directory could run code as the auditing user. The directory is
    created owner-only (0o700) for the same reason.

    One connection is shared by the resolver's worker threads, so every
    statement runs under a lock.
    """

    def __init__(self, cache_dir: str | Path | None = None, ttl: int = 3600) -> None:
        """Open (creating if needed) the cache database in cache_dir.

        Expired rows are deleted on open. A resolved SHA is part of each manifest
        key, so every new release of an action adds rows while the superseded
        ones only expire and are never read again; diskcache culled them during
        writes, and without this the file grew with every scan. Once per run is
        enough for a CLI, and the table is small enough to scan without an index.
        """
        self.cache_dir = Path(cache_dir) if cache_dir is not None else Path(user_cache_dir("ghaw-auditor"))
        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ttl = ttl
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.cache_dir / "cache.sqlite3", check_same_thread=False)
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL)"
            )
            self._db.execute("DELETE FROM cache WHERE expires <= ?", (time.time(),))

    def get(self, key: str) -> str | None:
        """Return the cached string for key, or None when absent or expired."""
        with self._lock:
            row = self._db.execute("SELECT value, expires FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None or row[1] <= time.time():
            return None
        value: str = row[0]
        return value

    def set(self, key: str, value: str, ttl: int | None = None) -> None:
        """Store a string under key for ttl seconds (default: the cache TTL)."""
        expires = time.time() + (ttl or self.ttl)
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires) VALUES (?, ?, ?)", (key, value, expires)
            )

    def make_key(self, *parts: str) -> str:
        """Generate cache key from parts."""
        combined = ":".join(str(p) for p in parts)
        return hashlib.sha256(combined.encode()).hexdigest()

    def clear(self) -> None:
        """Clear all cache entries."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM cache")

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            self._db.close()
