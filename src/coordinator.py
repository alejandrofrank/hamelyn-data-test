"""Distributed cache and singleflight lock coordination for pipeline workers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import logging
import time
from typing import Any, ContextManager
import uuid

logger = logging.getLogger(__name__)

AUTHOR_KEY_PREFIX = "hamelyn:author:norm:"
LOCK_KEY_PREFIX = "hamelyn:lock:norm:"

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
""".strip()


class Coordinator(ABC):
    """Abstract interface for cross-worker author ID caching and key locking."""

    enabled: bool

    @abstractmethod
    def get_cached_author_id(self, norm_key: str) -> str | None:
        """Look up a previously resolved author ID by normalized key."""

    @abstractmethod
    def set_cached_author_id(
        self,
        norm_keys: Iterable[str],
        author_id: str,
        ttl_seconds: int = 3600,
    ) -> None:
        """Associate one or more normalized keys with a resolved author ID."""

    @abstractmethod
    def acquire_key_lock(
        self,
        norm_key: str,
        ttl_ms: int = 15000,
        wait_timeout_s: float = 5.0,
    ) -> ContextManager[bool]:
        """Acquire a singleflight lock for a normalized key; yields True if acquired."""

    @abstractmethod
    def close(self) -> None:
        """Release any underlying connection resources."""

    def __enter__(self) -> Coordinator:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class NoOpCoordinator(Coordinator):
    """Zero-dependency local coordinator that disables distributed cache and locks."""

    enabled: bool = False

    def get_cached_author_id(self, norm_key: str) -> str | None:
        return None

    def set_cached_author_id(
        self,
        norm_keys: Iterable[str],
        author_id: str,
        ttl_seconds: int = 3600,
    ) -> None:
        return None

    @contextmanager
    def acquire_key_lock(
        self,
        norm_key: str,
        ttl_ms: int = 15000,
        wait_timeout_s: float = 5.0,
    ) -> Iterator[bool]:
        yield True

    def close(self) -> None:
        return None


class RedisCoordinator(Coordinator):
    """Redis-backed distributed author cache and atomic singleflight lock coordinator."""

    enabled: bool = True

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/0",
        *,
        client: Any | None = None,
    ) -> None:
        self.redis_url = redis_url
        if client is not None:
            self._client = client
        else:
            try:
                import redis  # type: ignore[import-not-found]
            except ImportError as exc:
                raise ImportError(
                    "The 'redis' package is required for RedisCoordinator. "
                    "Install it with: pip install redis"
                ) from exc

            self._client = redis.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )

    def get_cached_author_id(self, norm_key: str) -> str | None:
        if not norm_key:
            return None
        redis_key = f"{AUTHOR_KEY_PREFIX}{norm_key}"
        try:
            value = self._client.get(redis_key)
        except Exception as exc:
            logger.warning("Redis GET failed for key %s: %s", redis_key, exc)
            return None

        if value is None:
            return None
        if isinstance(value, bytes):
            return value.decode("utf-8")
        return str(value)

    def set_cached_author_id(
        self,
        norm_keys: Iterable[str],
        author_id: str,
        ttl_seconds: int = 3600,
    ) -> None:
        keys = [k for k in norm_keys if k]
        if not keys or not author_id:
            return

        try:
            if hasattr(self._client, "pipeline"):
                pipe = self._client.pipeline()
                for norm_key in keys:
                    pipe.set(f"{AUTHOR_KEY_PREFIX}{norm_key}", author_id, ex=ttl_seconds)
                pipe.execute()
            else:
                for norm_key in keys:
                    self._client.set(
                        f"{AUTHOR_KEY_PREFIX}{norm_key}",
                        author_id,
                        ex=ttl_seconds,
                    )
        except Exception as exc:
            logger.warning(
                "Redis SET failed for author_id=%s (%d keys): %s",
                author_id,
                len(keys),
                exc,
            )

    @contextmanager
    def acquire_key_lock(
        self,
        norm_key: str,
        ttl_ms: int = 15000,
        wait_timeout_s: float = 5.0,
    ) -> Iterator[bool]:
        if not norm_key:
            yield True
            return

        lock_key = f"{LOCK_KEY_PREFIX}{norm_key}"
        token = uuid.uuid4().hex
        deadline = time.monotonic() + max(0.0, wait_timeout_s)
        backoff = 0.02
        acquired = False
        redis_failed = False

        while True:
            try:
                acquired = bool(self._client.set(lock_key, token, nx=True, px=ttl_ms))
            except Exception as exc:
                logger.warning("Redis lock acquire failed for %s: %s", lock_key, exc)
                redis_failed = True
                break

            if acquired:
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            time.sleep(min(backoff, remaining))
            backoff = min(backoff * 1.5, 0.2)

        try:
            yield True if redis_failed else acquired
        finally:
            if acquired:
                try:
                    self._client.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
                except Exception as exc:
                    logger.warning("Redis lock release failed for %s: %s", lock_key, exc)

    def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception as exc:
                logger.warning("Redis close failed: %s", exc)


def build_coordinator(enabled: bool, redis_url: str) -> Coordinator:
    """Build either a RedisCoordinator or a NoOpCoordinator depending on configuration."""
    if not enabled:
        return NoOpCoordinator()
    return RedisCoordinator(redis_url=redis_url)
