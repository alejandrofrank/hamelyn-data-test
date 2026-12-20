"""Application configuration loaded from environment variables.

Zero third-party dependencies so this module can be imported safely anywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path

DEFAULT_USER_AGENT = (
    "HamelynAuthorEnrichment/1.0 "
    "(https://github.com/hamelyn-data-test; contact: data-engineering@example.com)"
)


def _parse_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"Invalid boolean environment value: {raw!r}")


def _parse_int(raw: str | None, *, default: int, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    value = int(raw.strip())
    if value < minimum:
        raise ValueError(f"Expected integer >= {minimum}, got {value}")
    return value


def _parse_float(raw: str | None, *, default: float, minimum: float = 0.1) -> float:
    if raw is None or not raw.strip():
        return default
    value = float(raw.strip())
    if value < minimum:
        raise ValueError(f"Expected float >= {minimum}, got {value}")
    return value


def _build_default_database_url(env: Mapping[str, str]) -> str:
    user = env.get("POSTGRES_USER", "").strip() or "hamelyn"
    password = env.get("POSTGRES_PASSWORD", "").strip() or "hamelyn"
    host = env.get("POSTGRES_HOST", "").strip() or "localhost"
    port = env.get("POSTGRES_PORT", "").strip() or "5432"
    db = env.get("POSTGRES_DB", "").strip() or "hamelyn_authors"
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings for the author enrichment pipeline."""

    database_url: str = "postgresql://hamelyn:hamelyn@localhost:5432/hamelyn_authors"
    redis_enabled: bool = False
    redis_url: str = "redis://localhost:6379/0"
    http_cache_dir: Path = Path(".cache/http")
    user_agent: str = DEFAULT_USER_AGENT
    api_concurrency: int = 4
    request_timeout_seconds: float = 20.0
    offline_only: bool = False
    input_csv_path: Path = Path("data/raw/authors_seed.csv")
    output_dir: Path = Path("data/processed")
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        """Build a Settings instance from environment variables (defaults to os.environ)."""
        env = os.environ if environ is None else environ

        database_url = env.get("DATABASE_URL", "").strip() or _build_default_database_url(env)
        redis_enabled = _parse_bool(env.get("REDIS_ENABLED"), default=False)
        redis_url = env.get("REDIS_URL", "").strip() or "redis://localhost:6379/0"
        http_cache_dir = Path(env.get("HTTP_CACHE_DIR", "").strip() or ".cache/http")
        user_agent = env.get("USER_AGENT", "").strip() or DEFAULT_USER_AGENT
        api_concurrency = _parse_int(env.get("API_CONCURRENCY"), default=4, minimum=1)
        request_timeout_seconds = _parse_float(
            env.get("REQUEST_TIMEOUT_SECONDS"),
            default=20.0,
            minimum=0.1,
        )
        offline_only = _parse_bool(env.get("OFFLINE_ONLY"), default=False)
        input_csv_path = Path(
            env.get("INPUT_CSV_PATH", "").strip() or "data/raw/authors_seed.csv"
        )
        output_dir = Path(env.get("OUTPUT_DIR", "").strip() or "data/processed")
        log_level = (env.get("LOG_LEVEL", "").strip() or "INFO").upper()

        return cls(
            database_url=database_url,
            redis_enabled=redis_enabled,
            redis_url=redis_url,
            http_cache_dir=http_cache_dir,
            user_agent=user_agent,
            api_concurrency=api_concurrency,
            request_timeout_seconds=request_timeout_seconds,
            offline_only=offline_only,
            input_csv_path=input_csv_path,
            output_dir=output_dir,
            log_level=log_level,
        )
