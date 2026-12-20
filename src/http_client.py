"""Disk-cached, rate-limited, retry-aware HTTP JSON client."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "HamelynAuthorEnricher/0.1 (https://github.com/hamelyn; data-pipeline)"
)
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class CacheMissError(RuntimeError):
    """Raised when offline_only is enabled and a requested resource is not cached."""


def _normalize_params(params: dict[str, Any] | None) -> list[tuple[str, Any]]:
    """Convert query params into a deterministic sorted structure for cache hashing."""
    if not params:
        return []

    normalized: list[tuple[str, Any]] = []
    for key in sorted(params.keys()):
        value = params[key]
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            normalized.append((str(key), [str(item) for item in value]))
        else:
            normalized.append((str(key), str(value)))
    return normalized


def build_cache_key(url: str, params: dict[str, Any] | None = None) -> str:
    """Build a deterministic SHA-256 cache key from a URL and query parameters."""
    payload = {
        "url": url,
        "params": _normalize_params(params),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into seconds to wait."""
    if not header_value:
        return None
    stripped = header_value.strip()
    try:
        seconds = float(stripped)
        return max(0.0, min(seconds, 60.0))
    except ValueError:
        pass

    try:
        retry_dt = parsedate_to_datetime(stripped)
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=timezone.utc)
        delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, min(delta, 60.0))
    except (TypeError, ValueError):
        return None


class CachedHttpClient:
    """Thread-safe HTTP JSON client with atomic disk caching, host rate limits, and retries."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_seconds: float = 15.0,
        offline_only: bool = False,
        min_interval_by_host: dict[str, float] | None = None,
        default_min_interval: float = 0.12,
        max_retries: int = 4,
        backoff_base_seconds: float = 0.5,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.offline_only = offline_only
        self.default_min_interval = default_min_interval
        self.min_interval_by_host: dict[str, float] = {
            host.lower(): interval
            for host, interval in (min_interval_by_host or {}).items()
        }
        self.max_retries = max(1, max_retries)
        self.backoff_base_seconds = backoff_base_seconds

        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            self._client = httpx.Client(
                timeout=timeout_seconds,
                headers={
                    "User-Agent": user_agent,
                    "Accept": "application/json",
                },
                follow_redirects=True,
                transport=transport,
            )

        self._stats_lock = threading.Lock()
        self.hits: int = 0
        self.misses: int = 0
        self.errors: int = 0

        self._host_locks_guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last_request: dict[str, float] = {}
        self._cache_stripe_locks: tuple[threading.Lock, ...] = tuple(
            threading.Lock() for _ in range(64)
        )

    def _cache_lock(self, cache_key: str) -> threading.Lock:
        return self._cache_stripe_locks[int(cache_key[:8], 16) & 63]

    def get_stats(self) -> dict[str, int]:
        """Return a snapshot of cache hit, miss, and error counters."""
        with self._stats_lock:
            return {
                "hits": self.hits,
                "misses": self.misses,
                "errors": self.errors,
            }

    def _inc_stat(self, field: str) -> None:
        with self._stats_lock:
            setattr(self, field, getattr(self, field) + 1)

    def _cache_path(self, cache_namespace: str, cache_key: str) -> Path:
        return self.cache_dir / cache_namespace / f"{cache_key}.json"

    def _read_cache(self, path: Path, cache_key: str) -> tuple[bool, Any]:
        """Read a cached entry if present. Returns ``(found, data)``."""
        with self._cache_lock(cache_key):
            if not path.is_file():
                return False, None

            try:
                with path.open("r", encoding="utf-8") as fh:
                    payload = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Ignoring unreadable cache file %s: %s", path, exc)
                return False, None

        if isinstance(payload, dict) and "_status" in payload and "data" in payload:
            return True, payload["data"]
        return True, payload

    def _write_cache_atomic(self, path: Path, cache_key: str, status: int, data: Any) -> None:
        """Persist a JSON cache envelope atomically using a temporary file and os.replace."""
        path.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "_status": status,
            "data": data,
        }
        with self._cache_lock(cache_key):
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=f".{path.stem}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    json.dump(envelope, tmp_file, ensure_ascii=False)
                    tmp_file.flush()

                # Retry briefly on Windows in case an external reader is finishing a read.
                for attempt in range(3):
                    try:
                        os.replace(tmp_path, path)
                        tmp_path = None
                        break
                    except PermissionError:
                        if attempt == 2:
                            raise
                        time.sleep(0.01 * (attempt + 1))
            finally:
                if tmp_path is not None and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

    def _wait_for_host_slot(self, url: str) -> None:
        """Enforce thread-safe per-host minimum interval between outgoing requests."""
        host = urlsplit(url).netloc.lower()
        min_interval = self.min_interval_by_host.get(host, self.default_min_interval)
        if min_interval <= 0:
            return

        with self._host_locks_guard:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock

        with lock:
            now = time.monotonic()
            last = self._host_last_request.get(host)
            if last is not None:
                wait_for = min_interval - (now - last)
                if wait_for > 0:
                    time.sleep(wait_for)
            self._host_last_request[host] = time.monotonic()

    def _backoff_seconds(self, attempt: int, retry_after: str | None = None) -> float:
        parsed_retry_after = _parse_retry_after(retry_after)
        if parsed_retry_after is not None:
            return parsed_retry_after
        if self.backoff_base_seconds <= 0:
            return 0.0
        return float(self.backoff_base_seconds * (2 ** (attempt - 1)))

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        cache_namespace: str = "http",
    ) -> dict[str, Any] | None:
        """Fetch a JSON document from disk cache or over HTTP with retries and caching.

        Returns ``None`` for 404 responses (cached negatively on disk).
        Raises ``CacheMissError`` if ``offline_only=True`` and the key is not cached.
        """
        cache_key = build_cache_key(url, params)
        path = self._cache_path(cache_namespace, cache_key)

        found, cached_data = self._read_cache(path, cache_key)
        if found:
            self._inc_stat("hits")
            return cached_data

        self._inc_stat("misses")
        if self.offline_only:
            raise CacheMissError(
                f"Cache miss in offline_only mode for {url} "
                f"(namespace={cache_namespace}, key={cache_key})"
            )

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._wait_for_host_slot(url)
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = self._backoff_seconds(attempt)
                    logger.warning(
                        "Transient HTTP error for %s (attempt %d/%d): %s; retrying in %.2fs",
                        url,
                        attempt,
                        self.max_retries,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                self._inc_stat("errors")
                raise

            if response.status_code == 404:
                self._write_cache_atomic(path, cache_key, status=404, data=None)
                return None

            if 200 <= response.status_code < 300:
                try:
                    data = response.json()
                except ValueError:
                    self._inc_stat("errors")
                    raise
                self._write_cache_atomic(
                    path,
                    cache_key,
                    status=response.status_code,
                    data=data,
                )
                return data

            if response.status_code in RETRYABLE_STATUS_CODES:
                if attempt < self.max_retries:
                    delay = self._backoff_seconds(
                        attempt,
                        retry_after=response.headers.get("Retry-After"),
                    )
                    logger.warning(
                        "HTTP %d for %s (attempt %d/%d); retrying in %.2fs",
                        response.status_code,
                        url,
                        attempt,
                        self.max_retries,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                self._inc_stat("errors")
                response.raise_for_status()

            self._inc_stat("errors")
            response.raise_for_status()

        self._inc_stat("errors")
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Unexpected retry termination for {url}")

    def close(self) -> None:
        """Close the underlying httpx.Client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> CachedHttpClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
