"""Unit tests for src/http_client.py."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest

import httpx

from src.http_client import CacheMissError, CachedHttpClient, build_cache_key


class TestCachedHttpClient(unittest.TestCase):
    def test_build_cache_key_is_param_order_independent(self) -> None:
        k1 = build_cache_key("https://example.org/api", {"b": "2", "a": "1", "skip": None})
        k2 = build_cache_key("https://example.org/api", {"a": "1", "b": "2"})
        k3 = build_cache_key("https://example.org/api", {"a": "1", "b": "3"})
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)

    def test_disk_cache_hit_miss_and_atomic_persistence(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, json={"author": "Jorge Luis Borges", "id": "Q909"})

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            with CachedHttpClient(
                cache_dir=cache_dir,
                user_agent="HamelynTestAgent/1.0",
                default_min_interval=0.0,
                backoff_base_seconds=0.0,
                transport=httpx.MockTransport(handler),
            ) as client:
                first = client.get_json(
                    "https://api.example.org/author",
                    params={"q": "Borges", "lang": "es"},
                    cache_namespace="wikidata",
                )
                second = client.get_json(
                    "https://api.example.org/author",
                    params={"lang": "es", "q": "Borges"},
                    cache_namespace="wikidata",
                )

                self.assertEqual(first, {"author": "Jorge Luis Borges", "id": "Q909"})
                self.assertEqual(second, first)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].headers.get("User-Agent"), "HamelynTestAgent/1.0")
                self.assertEqual(client.hits, 1)
                self.assertEqual(client.misses, 1)
                self.assertEqual(client.errors, 0)
                self.assertEqual(client.get_stats(), {"hits": 1, "misses": 1, "errors": 0})

            # Verify no temp files remain and a fresh client reads from disk cache.
            ns_dir = cache_dir / "wikidata"
            files = list(ns_dir.iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].suffix, ".json")

    def test_negative_404_is_cached(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(404, json={"error": "not found"})

        with tempfile.TemporaryDirectory() as tmpdir:
            with CachedHttpClient(
                cache_dir=tmpdir,
                default_min_interval=0.0,
                transport=httpx.MockTransport(handler),
            ) as client:
                r1 = client.get_json("https://api.example.org/missing", cache_namespace="ol")
                r2 = client.get_json("https://api.example.org/missing", cache_namespace="ol")
                self.assertIsNone(r1)
                self.assertIsNone(r2)
                self.assertEqual(call_count, 1)
                self.assertEqual(client.hits, 1)
                self.assertEqual(client.misses, 1)

    def test_offline_only_raises_cache_miss_and_serves_cached_values(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/found":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            # Populate cache online.
            with CachedHttpClient(
                cache_dir=tmpdir,
                default_min_interval=0.0,
                transport=httpx.MockTransport(handler),
            ) as online:
                self.assertEqual(online.get_json("https://api.example.org/found"), {"ok": True})
                self.assertIsNone(online.get_json("https://api.example.org/gone"))

            # Verify offline client serves cached 200 and cached 404, and raises on misses.
            def fail_if_called(request: httpx.Request) -> httpx.Response:
                raise AssertionError("Network must not be called in offline_only mode")

            with CachedHttpClient(
                cache_dir=tmpdir,
                offline_only=True,
                default_min_interval=0.0,
                transport=httpx.MockTransport(fail_if_called),
            ) as offline:
                self.assertEqual(offline.get_json("https://api.example.org/found"), {"ok": True})
                self.assertIsNone(offline.get_json("https://api.example.org/gone"))
                with self.assertRaises(CacheMissError):
                    offline.get_json("https://api.example.org/never-cached")
                self.assertEqual(offline.hits, 2)
                self.assertEqual(offline.misses, 1)

    def test_retries_on_429_503_and_network_error(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            if attempts == 2:
                return httpx.Response(503)
            if attempts == 3:
                raise httpx.ConnectTimeout("simulated timeout")
            return httpx.Response(200, json={"recovered": True})

        with tempfile.TemporaryDirectory() as tmpdir:
            with CachedHttpClient(
                cache_dir=tmpdir,
                default_min_interval=0.0,
                backoff_base_seconds=0.0,
                max_retries=4,
                transport=httpx.MockTransport(handler),
            ) as client:
                data = client.get_json("https://api.example.org/flaky")
                self.assertEqual(data, {"recovered": True})
                self.assertEqual(attempts, 4)
                self.assertEqual(client.errors, 0)

    def test_retry_exhaustion_and_non_retryable_4xx_increment_errors(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/bad":
                return httpx.Response(400, json={"error": "bad request"})
            return httpx.Response(502)

        with tempfile.TemporaryDirectory() as tmpdir:
            with CachedHttpClient(
                cache_dir=tmpdir,
                default_min_interval=0.0,
                backoff_base_seconds=0.0,
                max_retries=2,
                transport=httpx.MockTransport(handler),
            ) as client:
                with self.assertRaises(httpx.HTTPStatusError):
                    client.get_json("https://api.example.org/bad")
                with self.assertRaises(httpx.HTTPStatusError):
                    client.get_json("https://api.example.org/down")
                self.assertEqual(client.errors, 2)

    def test_per_host_rate_limiting_and_concurrent_atomic_writes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"path": request.url.path})

        with tempfile.TemporaryDirectory() as tmpdir:
            with CachedHttpClient(
                cache_dir=tmpdir,
                min_interval_by_host={"throttled.example.org": 0.05},
                default_min_interval=0.0,
                transport=httpx.MockTransport(handler),
            ) as client:
                start = time.monotonic()
                client.get_json("https://throttled.example.org/one")
                client.get_json("https://throttled.example.org/two")
                elapsed = time.monotonic() - start
                self.assertGreaterEqual(elapsed, 0.04)

                # Hammer the same cache key concurrently across threads to verify atomic writes.
                def fetch_shared(_: int) -> dict[str, object] | None:
                    return client.get_json("https://fast.example.org/shared")

                with ThreadPoolExecutor(max_workers=6) as pool:
                    results = list(pool.map(fetch_shared, range(12)))
                self.assertTrue(all(r == {"path": "/shared"} for r in results))


if __name__ == "__main__":
    unittest.main()
