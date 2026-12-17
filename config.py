"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _parse_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}, got {value}.")
    return value


def _parse_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}, got {value}.")
    return value


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration for Universal AI."""

    gemini_api_key: str
    gemini_model: str
    gemini_fallback_model: str
    max_input_length: int
    max_output_tokens: int
    rate_limit_per_minute: int
    rate_limit_per_day: int
    global_daily_request_limit: int
    port: int
    request_timeout_seconds: int
    gemini_temperature: float
    rate_limit_storage_uri: str
    daily_limit_db_path: str
    trusted_proxy_count: int

    @classmethod
    def from_env(cls) -> "Config":
        """Build a Config instance from environment variables."""
        default_db = str(Path(tempfile.gettempdir()) / "universal_ai_daily_quota.sqlite3")
        db_path = os.environ.get("DAILY_LIMIT_DB_PATH", "").strip() or default_db

        return cls(
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=os.environ.get("GEMINI_MODEL", "").strip() or "gemini-3.7-flash",
            gemini_fallback_model=os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite").strip(),
            max_input_length=_parse_int("MAX_INPUT_LENGTH", 12000, minimum=1),
            max_output_tokens=_parse_int("MAX_OUTPUT_TOKENS", 8192, minimum=64),
            rate_limit_per_minute=_parse_int("RATE_LIMIT_PER_MINUTE", 10, minimum=1),
            rate_limit_per_day=_parse_int("RATE_LIMIT_PER_DAY", 100, minimum=1),
            global_daily_request_limit=_parse_int("GLOBAL_DAILY_REQUEST_LIMIT", 100, minimum=1),
            port=_parse_int("PORT", 10000, minimum=1),
            request_timeout_seconds=_parse_int("REQUEST_TIMEOUT_SECONDS", 60, minimum=5),
            gemini_temperature=_parse_float("GEMINI_TEMPERATURE", 0.2, minimum=0.0),
            rate_limit_storage_uri=os.environ.get("RATE_LIMIT_STORAGE_URI", "").strip() or "memory://",
            daily_limit_db_path=db_path,
            trusted_proxy_count=_parse_int("TRUSTED_PROXY_COUNT", 1, minimum=0),
        )
