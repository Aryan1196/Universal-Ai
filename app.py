"""Universal AI Terminal Assistant Flask application."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from flask import Flask, Response, make_response, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from prompts import SYSTEM_INSTRUCTION

logger = logging.getLogger("universal_ai")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

# Matches shell heredoc starters like:
#   cat > file.c <<'EOF'
#   cat <<EOF
#   tee out.txt <<"END"
_HEREDOC_START_RE = re.compile(
    r"""(?:^|\s)(?:cat|tee|bash|sh)\b.*<<(-?)\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?\s*$"""
    r"""|<<(-?)\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*$"""
)

_OUTER_FENCE_START_RE = re.compile(r"^```[A-Za-z0-9_+-]*\s*$")


class GlobalDailyLimiter:
    """Thread- and process-safe UTC daily request counter backed by SQLite."""

    def __init__(self, limit: int, db_path: str) -> None:
        self.limit = limit
        self.db_path = db_path
        self._lock = threading.Lock()
        self._memory_counts: dict[str, int] = {}
        self._use_memory_fallback = False
        self._init_db()

    def _init_db(self) -> None:
        try:
            with sqlite3.connect(self.db_path, timeout=5.0) as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS daily_usage (
                        usage_date TEXT PRIMARY KEY,
                        request_count INTEGER NOT NULL
                    )
                    """
                )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("SQLite daily limiter unavailable (%s); falling back to memory.", type(exc).__name__)
            self._use_memory_fallback = True

    @staticmethod
    def _today_utc() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def try_acquire(self) -> tuple[bool, int]:
        """Attempt to reserve one global daily request slot.

        Returns:
            (allowed, current_count_after_operation)
        """
        today = self._today_utc()
        if self._use_memory_fallback:
            return self._try_acquire_memory(today)

        with self._lock:
            try:
                with sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        "SELECT request_count FROM daily_usage WHERE usage_date = ?",
                        (today,),
                    ).fetchone()
                    current = int(row[0]) if row else 0
                    if current >= self.limit:
                        conn.execute("ROLLBACK")
                        return False, current

                    new_count = current + 1
                    conn.execute(
                        """
                        INSERT INTO daily_usage (usage_date, request_count)
                        VALUES (?, ?)
                        ON CONFLICT(usage_date) DO UPDATE SET request_count = excluded.request_count
                        """,
                        (today, new_count),
                    )
                    conn.execute("COMMIT")
                    return True, new_count
            except sqlite3.Error as exc:
                logger.warning("SQLite daily limiter error (%s); using memory fallback.", type(exc).__name__)
                self._use_memory_fallback = True
                return self._try_acquire_memory(today)

    def _try_acquire_memory(self, today: str) -> tuple[bool, int]:
        with self._lock:
            current = self._memory_counts.get(today, 0)
            if current >= self.limit:
                return False, current
            new_count = current + 1
            self._memory_counts = {today: new_count}
            return True, new_count


def strip_outer_markdown_fence(text: str) -> str:
    """Remove a single outer Markdown code fence if the model emitted one."""
    stripped = text.strip("\r\n")
    lines = stripped.splitlines()
    if len(lines) >= 2 and _OUTER_FENCE_START_RE.match(lines[0].strip()) and lines[-1].strip() == "```":
        inner = "\n".join(lines[1:-1])
        return inner
    return stripped


def has_unclosed_heredoc(text: str) -> bool:
    """Return True if a shell heredoc block is opened without a matching closing delimiter."""
    pending_delimiter: str | None = None
    strip_tabs = False

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if pending_delimiter is not None:
            candidate = line.lstrip("\t") if strip_tabs else line
            if candidate == pending_delimiter:
                pending_delimiter = None
                strip_tabs = False
            continue

        match = _HEREDOC_START_RE.search(line)
        if match:
            if match.group(2) is not None:
                strip_tabs = match.group(1) == "-"
                pending_delimiter = match.group(2)
            elif match.group(4) is not None:
                strip_tabs = match.group(3) == "-"
                pending_delimiter = match.group(4)

    return pending_delimiter is not None


def _extract_finish_reason(response: Any) -> str:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return ""
    reason = getattr(candidates[0], "finish_reason", None)
    return str(reason).upper() if reason is not None else ""


def _extract_response_text(response: Any) -> str:
    try:
        text = getattr(response, "text", None)
    except (ValueError, AttributeError):
        return ""
    if text:
        return str(text)

    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return ""
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []
    collected = [getattr(part, "text", "") for part in parts if getattr(part, "text", None)]
    return "".join(collected)


def _plain_response(body: str, status: int = 200, no_cache: bool = True) -> Response:
    response = make_response(body, status)
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if no_cache:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


def _is_quota_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    message = str(getattr(exc, "message", "") or "").upper()
    return code == 429 or "RESOURCE_EXHAUSTED" in status or "QUOTA" in message


def _is_overloaded_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    return code == 503 or "UNAVAILABLE" in status


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name or "timedout" in name


def create_app(
    config: Config | None = None,
    genai_client: Any | None = None,
    daily_limiter: GlobalDailyLimiter | None = None,
) -> Flask:
    """Create and configure the Flask application."""
    cfg = config or Config.from_env()
    app = Flask(__name__)

    if cfg.trusted_proxy_count > 0:
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app,
            x_for=cfg.trusted_proxy_count,
            x_proto=1,
            x_host=1,
            x_prefix=1,
        )

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        storage_uri=cfg.rate_limit_storage_uri,
        headers_enabled=True,
    )

    global_limiter = daily_limiter or GlobalDailyLimiter(
        limit=cfg.global_daily_request_limit,
        db_path=cfg.daily_limit_db_path,
    )

    client_lock = threading.Lock()
    client_holder: dict[str, Any] = {"client": genai_client}

    def get_genai_client() -> Any:
        if client_holder["client"] is not None:
            return client_holder["client"]
        with client_lock:
            if client_holder["client"] is None:
                retry_attempts = 1 if cfg.gemini_fallback_model else 2
                client_holder["client"] = genai.Client(
                    api_key=cfg.gemini_api_key,
                    http_options=types.HttpOptions(
                        timeout=cfg.request_timeout_seconds * 1000,
                        retry_options=types.HttpRetryOptions(attempts=retry_attempts),
                    ),
                )
        return client_holder["client"]

    @app.get("/")
    @limiter.exempt
    def index() -> Response:
        return _plain_response("Universal AI is running!\n", status=200, no_cache=False)

    @app.get("/health")
    @limiter.exempt
    def health() -> tuple[dict[str, Any], int]:
        return {
            "status": "ok",
            "model": cfg.gemini_model,
            "api_key_configured": bool(cfg.gemini_api_key),
        }, 200

    @app.get("/ask")
    @limiter.limit(f"{cfg.rate_limit_per_minute} per minute;{cfg.rate_limit_per_day} per day")
    def ask() -> Response:
        question = request.args.get("q")
        if question is None or not question.strip():
            logger.info("GET /ask status=400 reason=empty_query")
            return _plain_response("Error: Missing or empty query parameter 'q'.\n", status=400)

        if len(question) > cfg.max_input_length:
            logger.info("GET /ask status=413 reason=input_too_long length=%d", len(question))
            return _plain_response(
                f"Error: Query exceeds maximum allowed length of {cfg.max_input_length} characters.\n",
                status=413,
            )

        if not cfg.gemini_api_key and client_holder["client"] is None:
            logger.error("GET /ask status=503 reason=missing_api_key")
            return _plain_response(
                "Error: Server configuration incomplete. GEMINI_API_KEY is not configured.\n",
                status=503,
            )

        allowed, _ = global_limiter.try_acquire()
        if not allowed:
            logger.warning("GET /ask status=429 reason=global_daily_limit")
            return _plain_response(
                "Error: Global daily request limit reached. Please try again tomorrow.\n",
                status=429,
            )

        try:
            client = get_genai_client()
            gen_config = types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                max_output_tokens=cfg.max_output_tokens,
                temperature=cfg.gemini_temperature,
            )
            try:
                gemini_response = client.models.generate_content(
                    model=cfg.gemini_model,
                    contents=question,
                    config=gen_config,
                )
            except Exception as exc:
                should_fallback = (
                    cfg.gemini_fallback_model
                    and cfg.gemini_fallback_model != cfg.gemini_model
                    and (
                        (isinstance(exc, genai_errors.APIError) and _is_overloaded_error(exc))
                        or _is_timeout_error(exc)
                    )
                )
                if should_fallback:
                    logger.warning(
                        "Primary model %s failed (%s); retrying with fallback %s",
                        cfg.gemini_model,
                        type(exc).__name__,
                        cfg.gemini_fallback_model,
                    )
                    gemini_response = client.models.generate_content(
                        model=cfg.gemini_fallback_model,
                        contents=question,
                        config=gen_config,
                    )
                else:
                    raise
        except genai_errors.APIError as exc:
            if _is_quota_error(exc):
                logger.warning("GET /ask status=429 reason=gemini_quota_exhausted")
                return _plain_response(
                    "Error: Gemini API free-tier quota exhausted. Please try again later.\n",
                    status=429,
                )
            if _is_overloaded_error(exc):
                logger.warning("GET /ask status=503 reason=gemini_overloaded")
                return _plain_response(
                    "Error: Gemini model is temporarily overloaded. Please try again.\n",
                    status=503,
                )
            code = getattr(exc, "code", None)
            if code in (408, 504):
                logger.warning("GET /ask status=504 reason=gemini_timeout")
                return _plain_response(
                    "Error: Gemini API request timed out. Please try again.\n",
                    status=504,
                )
            logger.error("GET /ask status=502 reason=gemini_api_error code=%s", code)
            return _plain_response(
                "Error: Upstream Gemini API request failed. Please try again.\n",
                status=502,
            )
        except Exception as exc:
            if _is_timeout_error(exc):
                logger.warning("GET /ask status=504 reason=request_timeout")
                return _plain_response(
                    "Error: Gemini API request timed out. Please try again.\n",
                    status=504,
                )
            logger.exception("GET /ask status=500 reason=unexpected_error type=%s", type(exc).__name__)
            return _plain_response("Error: Internal server error.\n", status=500)

        finish_reason = _extract_finish_reason(gemini_response)
        if "MAX_TOKENS" in finish_reason:
            logger.warning("GET /ask status=502 reason=truncated_max_tokens")
            return _plain_response(
                "Error: Response was truncated at the output token limit and cannot be returned safely.\n",
                status=502,
            )

        raw_text = _extract_response_text(gemini_response)
        if not raw_text.strip():
            logger.warning("GET /ask status=502 reason=empty_model_response finish=%s", finish_reason)
            return _plain_response(
                "Error: Empty response received from Gemini API.\n",
                status=502,
            )

        cleaned = strip_outer_markdown_fence(raw_text)
        if not cleaned.strip():
            logger.warning("GET /ask status=502 reason=empty_after_sanitize")
            return _plain_response(
                "Error: Empty response received from Gemini API.\n",
                status=502,
            )

        if has_unclosed_heredoc(cleaned):
            logger.warning("GET /ask status=502 reason=unclosed_heredoc")
            return _plain_response(
                "Error: Incomplete command block detected (unclosed heredoc). Please retry.\n",
                status=502,
            )

        if not cleaned.endswith("\n"):
            cleaned += "\n"

        logger.info("GET /ask status=200 chars=%d", len(cleaned))
        return _plain_response(cleaned, status=200)

    @app.errorhandler(429)
    def handle_rate_limit(_err: Any) -> Response:
        logger.warning("GET %s status=429 reason=per_ip_rate_limit", request.path)
        return _plain_response(
            "Error: Rate limit exceeded. Please wait before sending more requests.\n",
            status=429,
        )

    @app.errorhandler(404)
    def handle_not_found(_err: Any) -> Response:
        return _plain_response("Error: Endpoint not found.\n", status=404)

    @app.errorhandler(405)
    def handle_method_not_allowed(_err: Any) -> Response:
        return _plain_response("Error: Method not allowed.\n", status=405)

    return app


app = create_app()

if __name__ == "__main__":
    runtime_config = Config.from_env()
    app.run(host="0.0.0.0", port=runtime_config.port, debug=False)
