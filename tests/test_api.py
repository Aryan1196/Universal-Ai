"""API endpoint, security, rate-limit, and Gemini error-handling tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors

from app import GlobalDailyLimiter, create_app
from config import Config


def _make_config(tmp_path, **overrides) -> Config:
    defaults = dict(
        gemini_api_key="test-key-never-real",
        gemini_model="gemini-3.5-flash-lite",
        gemini_fallback_model="gemini-3.7-flash",
        max_input_length=12000,
        max_output_tokens=8192,
        rate_limit_per_minute=10,
        rate_limit_per_day=100,
        global_daily_request_limit=100,
        port=10000,
        request_timeout_seconds=60,
        gemini_temperature=0.2,
        rate_limit_storage_uri="memory://",
        daily_limit_db_path=str(tmp_path / "daily_quota.sqlite3"),
        trusted_proxy_count=1,
    )
    defaults.update(overrides)
    return Config(**defaults)


def _mock_response(text: str, finish_reason: str = "STOP") -> SimpleNamespace:
    candidate = SimpleNamespace(finish_reason=finish_reason)
    return SimpleNamespace(text=text, candidates=[candidate])


def _make_client(return_text: str = "mkdir -p DPOS_Regdno/DPOSass1/dir1", finish_reason: str = "STOP") -> MagicMock:
    client = MagicMock()
    client.models.generate_content.return_value = _mock_response(return_text, finish_reason=finish_reason)
    return client


def test_root_and_health_endpoints_do_not_call_gemini(tmp_path) -> None:
    client = _make_client()
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    test_client = app.test_client()

    root_res = test_client.get("/")
    assert root_res.status_code == 200
    assert root_res.mimetype == "text/plain"
    assert root_res.get_data(as_text=True).strip() == "Universal AI is running!"

    health_res = test_client.get("/health")
    assert health_res.status_code == 200
    assert health_res.get_json()["status"] == "ok"
    assert health_res.get_json()["model"] == "gemini-3.5-flash-lite"
    client.models.generate_content.assert_not_called()


def test_ask_returns_utf8_plain_text_and_no_cache_headers(tmp_path) -> None:
    expected = (
        "if [ -e process.c ]; then\n"
        "    echo \"Error: process.c already exists.\" >&2\n"
        "else\n"
        "cat > process.c <<'EOF'\n"
        "#include <stdio.h>\n"
        "#include <unistd.h>\n\n"
        "int main(void)\n"
        "{\n"
        "    fork();\n"
        "    return 0;\n"
        "}\n"
        "EOF\n"
        "gcc process.c -o process && ./process\n"
        "fi"
    )
    client = _make_client(expected)
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    test_client = app.test_client()

    res = test_client.get("/ask", query_string={"q": "Write a C program using fork"})
    assert res.status_code == 200
    assert res.headers["Content-Type"].startswith("text/plain; charset=utf-8")
    assert "no-store" in res.headers["Cache-Control"]
    assert res.headers["Pragma"] == "no-cache"
    body = res.get_data(as_text=True)
    assert "```" not in body
    assert "    fork();" in body
    assert body.endswith("\n")


def test_ask_strips_outer_markdown_fence(tmp_path) -> None:
    client = _make_client("```bash\nmkdir -p dir1/dir2\n```")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "Create dir1/dir2"})
    assert res.status_code == 200
    assert res.get_data(as_text=True) == "mkdir -p dir1/dir2\n"


def test_ask_supports_special_characters_and_multiline_questions(tmp_path) -> None:
    query = (
        "Explain & trace:\n"
        "int a = (1 << 2) + 3; // quotes: \"hello\" 'world' [0] {a} $\n"
        "What is 2 + 2?"
    )
    client = _make_client("Value is 7 and 2 + 2 = 4.")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": query})
    assert res.status_code == 200
    assert "7" in res.get_data(as_text=True)
    call_kwargs = client.models.generate_content.call_args.kwargs
    assert call_kwargs["contents"] == query
    assert call_kwargs["model"] == "gemini-3.5-flash-lite"


def test_ask_supports_theory_and_general_purpose_questions(tmp_path) -> None:
    client = _make_client("A zombie process has terminated, but its exit status has not yet been reaped by wait().")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "What is a zombie process?"})
    assert res.status_code == 200
    assert "zombie process" in res.get_data(as_text=True)


@pytest.mark.parametrize("query_params", [{}, {"q": ""}, {"q": "   \n\t  "}])
def test_ask_rejects_empty_questions(tmp_path, query_params) -> None:
    client = _make_client()
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string=query_params)
    assert res.status_code == 400
    assert res.mimetype == "text/plain"
    client.models.generate_content.assert_not_called()


def test_ask_rejects_excessively_long_question(tmp_path) -> None:
    client = _make_client()
    cfg = _make_config(tmp_path, max_input_length=50)
    app = create_app(config=cfg, genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "x" * 51})
    assert res.status_code == 413
    assert "50" in res.get_data(as_text=True)
    client.models.generate_content.assert_not_called()


def test_ask_missing_api_key_returns_503(tmp_path) -> None:
    cfg = _make_config(tmp_path, gemini_api_key="")
    app = create_app(config=cfg, genai_client=None)
    res = app.test_client().get("/ask", query_string={"q": "pwd"})
    assert res.status_code == 503
    assert "GEMINI_API_KEY" in res.get_data(as_text=True)


def test_ask_detects_truncated_max_tokens_response(tmp_path) -> None:
    client = _make_client("cat > main.c <<'EOF'\n#include <stdio.h>", finish_reason="MAX_TOKENS")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "Write a huge C program"})
    assert res.status_code == 502
    assert "truncated" in res.get_data(as_text=True).lower()


def test_ask_detects_unclosed_heredoc_response(tmp_path) -> None:
    client = _make_client("cat > main.c <<'EOF'\n#include <stdio.h>\nint main(void) {")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "Write a C program"})
    assert res.status_code == 502
    assert "incomplete" in res.get_data(as_text=True).lower()


def test_ask_handles_empty_gemini_response(tmp_path) -> None:
    client = _make_client("   ")
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "ls"})
    assert res.status_code == 502
    assert "empty" in res.get_data(as_text=True).lower()


def test_ask_handles_gemini_quota_exhaustion(tmp_path) -> None:
    client = MagicMock()
    err = genai_errors.APIError(429, {"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}, None)
    client.models.generate_content.side_effect = err
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "ls"})
    assert res.status_code == 429
    assert "quota" in res.get_data(as_text=True).lower()


def test_ask_handles_gemini_api_error_without_leaking_secrets(tmp_path) -> None:
    client = MagicMock()
    err = genai_errors.APIError(500, {"error": {"message": "Backend failure", "status": "INTERNAL"}}, None)
    client.models.generate_content.side_effect = err
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "ls"})
    assert res.status_code == 502
    body = res.get_data(as_text=True)
    assert "test-key-never-real" not in body
    assert "Upstream Gemini API" in body


def test_ask_handles_timeout_error(tmp_path) -> None:
    client = MagicMock()
    client.models.generate_content.side_effect = TimeoutError("Timed out")
    app = create_app(config=_make_config(tmp_path, gemini_fallback_model=""), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "ls"})
    assert res.status_code == 504
    assert "timed out" in res.get_data(as_text=True).lower()


def test_ask_falls_back_on_503_overload_and_returns_503_if_all_overloaded(tmp_path) -> None:
    overloaded = genai_errors.APIError(
        503, {"error": {"message": "High demand", "status": "UNAVAILABLE"}}, None
    )
    client = MagicMock()
    client.models.generate_content.side_effect = [overloaded, _mock_response("pwd")]
    app = create_app(config=_make_config(tmp_path), genai_client=client)
    res = app.test_client().get("/ask", query_string={"q": "pwd"})
    assert res.status_code == 200
    assert res.get_data(as_text=True) == "pwd\n"
    assert client.models.generate_content.call_count == 2

    client_all_503 = MagicMock()
    client_all_503.models.generate_content.side_effect = overloaded
    app_503 = create_app(config=_make_config(tmp_path), genai_client=client_all_503)
    res_503 = app_503.test_client().get("/ask", query_string={"q": "pwd"})
    assert res_503.status_code == 503
    assert "overloaded" in res_503.get_data(as_text=True).lower()


def test_per_ip_rate_limit_and_proxy_fix(tmp_path) -> None:
    client = _make_client("pwd")
    cfg = _make_config(tmp_path, rate_limit_per_minute=2, rate_limit_per_day=10)
    app = create_app(config=cfg, genai_client=client)
    test_client = app.test_client()

    ip1_headers = {"X-Forwarded-For": "203.0.113.10"}
    ip2_headers = {"X-Forwarded-For": "203.0.113.20"}

    assert test_client.get("/ask", query_string={"q": "pwd"}, headers=ip1_headers).status_code == 200
    assert test_client.get("/ask", query_string={"q": "pwd"}, headers=ip1_headers).status_code == 200
    limited = test_client.get("/ask", query_string={"q": "pwd"}, headers=ip1_headers)
    assert limited.status_code == 429
    assert limited.mimetype == "text/plain"

    # Different forwarded client IP still succeeds
    assert test_client.get("/ask", query_string={"q": "pwd"}, headers=ip2_headers).status_code == 200


def test_global_daily_request_limit(tmp_path) -> None:
    client = _make_client("date")
    cfg = _make_config(tmp_path, global_daily_request_limit=2, rate_limit_per_minute=50)
    daily_limiter = GlobalDailyLimiter(limit=2, db_path=cfg.daily_limit_db_path)
    app = create_app(config=cfg, genai_client=client, daily_limiter=daily_limiter)
    test_client = app.test_client()

    assert test_client.get("/ask", query_string={"q": "date"}).status_code == 200
    assert test_client.get("/ask", query_string={"q": "date"}).status_code == 200
    blocked = test_client.get("/ask", query_string={"q": "date"})
    assert blocked.status_code == 429
    assert "global daily" in blocked.get_data(as_text=True).lower()
    assert client.models.generate_content.call_count == 2
