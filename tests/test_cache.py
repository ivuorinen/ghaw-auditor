"""Tests for cache module."""

import sqlite3
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from ghaw_auditor.cache import Cache


def test_cache_initialization(tmp_path: Path) -> None:
    """Test cache can be initialized."""
    cache = Cache(tmp_path / "cache")
    assert cache.cache_dir.exists()
    cache.close()


def test_cache_set_get(tmp_path: Path) -> None:
    """Test cache set and get."""
    cache = Cache(tmp_path / "cache")

    cache.set("test_key", "test_value")
    value = cache.get("test_key")

    assert value == "test_value"
    cache.close()


def test_cache_make_key() -> None:
    """Test cache key generation."""
    cache = Cache()

    key1 = cache.make_key("part1", "part2", "part3")
    key2 = cache.make_key("part1", "part2", "part3")
    key3 = cache.make_key("different", "parts")

    assert key1 == key2
    assert key1 != key3
    cache.close()


def test_cache_clear(tmp_path: Path) -> None:
    """Test cache clear."""
    cache = Cache(tmp_path / "cache")

    # Add some values
    cache.set("key1", "value1")
    cache.set("key2", "value2")

    # Verify they exist
    assert cache.get("key1") == "value1"
    assert cache.get("key2") == "value2"

    # Clear cache
    cache.clear()

    # Verify values are gone
    assert cache.get("key1") is None
    assert cache.get("key2") is None

    cache.close()


def test_cache_entries_expire(tmp_path: Path) -> None:
    """An entry past its TTL reads as absent."""
    cache = Cache(tmp_path / "cache")

    cache.set("short", "value", ttl=1)
    with patch("ghaw_auditor.cache.time.time", return_value=time.time() + 5):
        assert cache.get("short") is None
    assert cache.get("missing") is None

    cache.close()


def test_cache_persists_across_instances(tmp_path: Path) -> None:
    """Values survive closing and reopening the same directory."""
    first = Cache(tmp_path / "cache")
    first.set("k", "v")
    first.close()

    second = Cache(tmp_path / "cache")
    assert second.get("k") == "v"
    second.close()


def test_cache_directory_is_owner_only(tmp_path: Path) -> None:
    """The cache directory is not writable by other users (umask permitting less only)."""
    cache = Cache(tmp_path / "cache")

    assert stat.S_IMODE((tmp_path / "cache").stat().st_mode) & 0o077 == 0
    cache.close()


def test_cache_never_deserializes_stored_bytes(tmp_path: Path) -> None:
    """A row planted directly in the database comes back as inert text.

    diskcache would unpickle a row stored in pickle mode (CVE-2025-69872); here
    the stored value is only ever returned as the string that was written.
    """
    cache = Cache(tmp_path / "cache")
    payload = "cos\nsystem\n(S'echo pwned'\ntR."
    # A connection's `with` block only commits; closing() is what closes it.
    with closing(sqlite3.connect(tmp_path / "cache" / "cache.sqlite3")) as db, db:
        db.execute("INSERT INTO cache VALUES (?, ?, ?)", ("planted", payload, time.time() + 60))

    assert cache.get("planted") == payload
    cache.close()


def test_expired_rows_are_deleted_when_the_cache_opens(tmp_path: Path) -> None:
    """Superseded entries are removed, not only hidden, so the file stops growing with every scan."""
    cache = Cache(tmp_path / "cache")
    cache.set("superseded", "old manifest", ttl=-1)
    cache.set("current", "new manifest")
    cache.close()

    reopened = Cache(tmp_path / "cache")

    assert [row[0] for row in reopened._db.execute("SELECT key FROM cache")] == ["current"]
    reopened.close()


def test_cache_is_safe_across_threads(tmp_path: Path) -> None:
    """The resolver shares one Cache across worker threads."""
    cache = Cache(tmp_path / "cache")

    def work(i: int) -> str | None:
        cache.set(f"k{i}", f"v{i}")
        return cache.get(f"k{i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(work, range(100))) == [f"v{i}" for i in range(100)]
    cache.close()
