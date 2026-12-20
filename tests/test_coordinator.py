"""Unit tests for src/coordinator.py."""

from __future__ import annotations

import time
import unittest

from src.coordinator import (
    AUTHOR_KEY_PREFIX,
    LOCK_KEY_PREFIX,
    NoOpCoordinator,
    RedisCoordinator,
    build_coordinator,
)


class _FakePipeline:
    def __init__(self, client: FakeRedisClient) -> None:
        self._client = client
        self._ops: list[tuple[str, str, int | None]] = []

    def set(self, key: str, value: str, ex: int | None = None) -> _FakePipeline:
        self._ops.append((key, value, ex))
        return self

    def execute(self) -> list[bool]:
        return [self._client.set(k, v, ex=ex) for k, v, ex in self._ops]


class FakeRedisClient:
    """In-memory fake Redis client supporting TTL, NX/PX locks, pipelines, and Lua release."""

    def __init__(self) -> None:
        self.store: dict[str, tuple[str, float | None]] = {}
        self.closed = False

    def _purge_if_expired(self, key: str) -> None:
        entry = self.store.get(key)
        if entry is None:
            return
        _, expires_at = entry
        if expires_at is not None and time.monotonic() >= expires_at:
            del self.store[key]

    def get(self, key: str) -> str | None:
        self._purge_if_expired(key)
        entry = self.store.get(key)
        return None if entry is None else entry[0]

    def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        px: int | None = None,
        nx: bool = False,
    ) -> bool:
        self._purge_if_expired(key)
        if nx and key in self.store:
            return False
        expires_at: float | None = None
        if px is not None:
            expires_at = time.monotonic() + (px / 1000.0)
        elif ex is not None:
            expires_at = time.monotonic() + float(ex)
        self.store[key] = (value, expires_at)
        return True

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(self)

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        assert numkeys == 1
        key = keys_and_args[0]
        expected_token = keys_and_args[1]
        self._purge_if_expired(key)
        entry = self.store.get(key)
        if entry is not None and entry[0] == expected_token:
            del self.store[key]
            return 1
        return 0

    def close(self) -> None:
        self.closed = True


class FailingRedisClient:
    """Redis double that raises connection errors on every operation."""

    def get(self, key: str) -> str | None:
        raise ConnectionError("Redis unavailable")

    def set(self, key: str, value: str, **kwargs: object) -> bool:
        raise ConnectionError("Redis unavailable")

    def eval(self, script: str, numkeys: int, *args: str) -> int:
        raise ConnectionError("Redis unavailable")

    def close(self) -> None:
        raise ConnectionError("Redis unavailable")


class TestCoordinator(unittest.TestCase):
    def test_noop_coordinator_and_factory(self) -> None:
        coord = build_coordinator(enabled=False, redis_url="redis://localhost:6379/0")
        self.assertIsInstance(coord, NoOpCoordinator)
        self.assertFalse(coord.enabled)
        self.assertIsNone(coord.get_cached_author_id("jorge luis borges"))
        coord.set_cached_author_id(["jorge luis borges"], "auth-1")
        self.assertIsNone(coord.get_cached_author_id("jorge luis borges"))
        with coord.acquire_key_lock("jorge luis borges") as acquired:
            self.assertTrue(acquired)
        coord.close()

    def test_redis_coordinator_cache_set_and_get(self) -> None:
        fake = FakeRedisClient()
        coord = RedisCoordinator(client=fake)
        self.assertTrue(coord.enabled)

        coord.set_cached_author_id(
            ["gabriel garcia marquez", "gabo", ""],
            "author-001",
            ttl_seconds=600,
        )
        self.assertEqual(coord.get_cached_author_id("gabriel garcia marquez"), "author-001")
        self.assertEqual(coord.get_cached_author_id("gabo"), "author-001")
        self.assertIsNone(coord.get_cached_author_id("unknown key"))
        self.assertIn(f"{AUTHOR_KEY_PREFIX}gabo", fake.store)

        coord.close()
        self.assertTrue(fake.closed)

    def test_redis_coordinator_lock_acquire_conflict_and_release(self) -> None:
        fake = FakeRedisClient()
        coord = RedisCoordinator(client=fake)
        key = "j r r tolkien"
        lock_key = f"{LOCK_KEY_PREFIX}{key}"

        with coord.acquire_key_lock(key, ttl_ms=5000, wait_timeout_s=0.1) as first:
            self.assertTrue(first)
            self.assertIsNotNone(fake.get(lock_key))

            # Second contender cannot acquire while first holds the lock.
            with coord.acquire_key_lock(key, ttl_ms=5000, wait_timeout_s=0.05) as second:
                self.assertFalse(second)

        # Released cleanly after context exit; next caller can acquire immediately.
        self.assertIsNone(fake.get(lock_key))
        with coord.acquire_key_lock(key, ttl_ms=5000, wait_timeout_s=0.05) as third:
            self.assertTrue(third)

    def test_redis_coordinator_safe_token_release_does_not_delete_foreign_lock(self) -> None:
        fake = FakeRedisClient()
        coord = RedisCoordinator(client=fake)
        key = "isabel allende"
        lock_key = f"{LOCK_KEY_PREFIX}{key}"

        with coord.acquire_key_lock(key, ttl_ms=5000, wait_timeout_s=0.05) as acquired:
            self.assertTrue(acquired)
            # Simulate lock expiry and re-acquisition by another worker with a different token.
            fake.set(lock_key, "other-worker-token", px=5000)

        # Atomic Lua compare-and-delete must keep the other worker's lock intact.
        self.assertEqual(fake.get(lock_key), "other-worker-token")

    def test_redis_coordinator_graceful_fallback_on_errors(self) -> None:
        coord = RedisCoordinator(client=FailingRedisClient())
        self.assertIsNone(coord.get_cached_author_id("borges"))
        coord.set_cached_author_id(["borges"], "author-42")
        with coord.acquire_key_lock("borges", wait_timeout_s=0.05) as acquired:
            # Fails open so pipeline can still make progress if Redis is unavailable.
            self.assertTrue(acquired)
        coord.close()


if __name__ == "__main__":
    unittest.main()
