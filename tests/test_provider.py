from __future__ import annotations

import json

import httpx
import pytest
from conftest import load_fixture

from hermes_clawifi_web import ClawifiWebSearchProvider, __version__
from hermes_clawifi_web import provider as provider_module


def make(handler):
    """Provider wired to a mock transport, plus the list of requests it received."""
    seen: list[httpx.Request] = []

    def _record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return ClawifiWebSearchProvider(transport=httpx.MockTransport(_record)), seen


def body(request: httpx.Request) -> dict:
    return json.loads(request.content)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("CLAWIFI_API_KEY", "test-key-not-real")


@pytest.fixture
def no_keyless(monkeypatch):
    """Hermes config has web.keyless_fallback: false."""
    monkeypatch.setattr(provider_module, "_keyless_allowed", lambda: False)


def rpc_result(payload: dict, *, structured: bool = True, is_error: bool = False) -> dict:
    result: dict = {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": is_error}
    if structured:
        result["structuredContent"] = payload
    return {"jsonrpc": "2.0", "id": 1, "result": result}


# --- identity and availability -------------------------------------------------
def test_identity_and_capabilities():
    provider = ClawifiWebSearchProvider()
    assert provider.name == "clawifi"
    assert provider.display_name == "Clawifi"
    assert provider.supports_search() and provider.supports_extract()
    assert provider.is_keyless_available() is True


def test_keyless_follows_the_hermes_switch(no_keyless):
    assert ClawifiWebSearchProvider().is_keyless_available() is False


def test_is_available_follows_the_key(monkeypatch):
    provider = ClawifiWebSearchProvider()
    assert provider.is_available() is False
    monkeypatch.setenv("CLAWIFI_API_KEY", "  ")
    assert provider.is_available() is False
    monkeypatch.setenv("CLAWIFI_API_KEY", "test-key-not-real")
    assert provider.is_available() is True


def test_setup_schema_prompts_for_the_key():
    schema = ClawifiWebSearchProvider().get_setup_schema()
    assert schema["name"] == "Clawifi"
    (env_var,) = schema["env_vars"]
    assert env_var["key"] == "CLAWIFI_API_KEY"
    assert env_var["url"] == provider_module.SIGNUP_URL


# --- search ---------------------------------------------------------------------
def test_search_without_key_makes_no_request(no_keyless):
    provider, seen = make(lambda request: httpx.Response(500))
    result = provider.search("anything")
    assert result == {"success": False, "error": provider_module.MISSING_KEY_ERROR}
    assert "https://clawifi.dev/signup" in result["error"]
    assert seen == []


def test_search_request_shape(key):
    provider, seen = make(lambda request: httpx.Response(200, json={"success": True, "results": []}))
    assert provider.search("  agent memory  ", limit=7) == {"success": True, "data": {"web": []}}
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://api.clawifi.dev/search/free"
    assert body(request) == {"query": "agent memory", "max_results": 7}
    assert request.headers["Authorization"] == "Bearer test-key-not-real"
    assert request.headers["User-Agent"] == f"hermes-clawifi-web/{__version__}"
    assert "@" not in request.headers["User-Agent"]


@pytest.mark.parametrize(("limit", "sent"), [(0, 1), (-3, 1), (5, 5), (20, 20), (50, 20), ("x", 5)])
def test_search_limit_is_clamped(key, limit, sent):
    provider, seen = make(lambda request: httpx.Response(200, json={"success": True, "results": []}))
    provider.search("q", limit=limit)
    assert body(seen[0])["max_results"] == sent


def test_search_truncates_long_queries(key):
    provider, seen = make(lambda request: httpx.Response(200, json={"success": True, "results": []}))
    provider.search("a" * 900)
    assert len(body(seen[0])["query"]) == 500


def test_search_empty_query_makes_no_request(key):
    provider, seen = make(lambda request: httpx.Response(500))
    assert provider.search("   ")["success"] is False
    assert seen == []


def test_search_maps_the_live_response_shape(key):
    """Fixture recorded from the hosted service on 2026-11-23 (public results, no account data)."""
    live = load_fixture("search_free.live.json")
    provider, _ = make(lambda request: httpx.Response(200, json=live))
    result = provider.search("python httpx timeout", limit=3)
    assert result["success"] is True
    web = result["data"]["web"]
    assert len(web) == len(live["results"]) > 0
    for index, (row, source) in enumerate(zip(web, live["results"], strict=True)):
        assert list(row) == ["title", "url", "description", "position"]
        assert row == {
            "title": source["title"],
            "url": source["url"],
            "description": source["snippet"],
            "position": index + 1,
        }
        assert row["url"].startswith("http")


def test_search_tolerates_null_fields_and_skips_rows_without_url(key):
    payload = {
        "success": True,
        "results": [
            {"url": "https://a.example", "title": None, "snippet": None, "rank": 4},
            {"title": "no url"},
            "garbage",
            {"url": "https://b.example", "title": "B", "snippet": "b"},
        ],
    }
    provider, _ = make(lambda request: httpx.Response(200, json=payload))
    assert provider.search("q")["data"]["web"] == [
        {"title": "", "url": "https://a.example", "description": "", "position": 1},
        {"title": "B", "url": "https://b.example", "description": "b", "position": 2},
    ]


def test_search_success_false_envelope_is_a_failure(key):
    payload = {"success": False, "results": [], "errors": [{"code": "x", "message": "every engine failed"}]}
    provider, _ = make(lambda request: httpx.Response(200, json=payload))
    assert provider.search("q") == {"success": False, "error": "Clawifi search failed: every engine failed"}


@pytest.mark.parametrize(
    ("status", "headers", "needle"),
    [
        (401, {}, "rejected the API key"),
        (402, {}, "credits are used up"),
        (429, {"Retry-After": "12"}, "Retry after 12 s."),
        (422, {}, "HTTP 422: search_free request is invalid"),
    ],
)
def test_search_http_errors_are_readable(key, status, headers, needle):
    error = {"detail": "x", "error": {"code": "c", "message": "search_free request is invalid"}}
    provider, _ = make(lambda request: httpx.Response(status, json=error, headers=headers))
    result = provider.search("q")
    assert result["success"] is False
    assert needle in result["error"]
    assert "test-key-not-real" not in result["error"]


def test_search_non_json_and_transport_errors_never_raise(key):
    provider, _ = make(lambda request: httpx.Response(200, text="<html>"))
    assert "not JSON" in provider.search("q")["error"]
    provider, _ = make(lambda request: httpx.Response(502, text="bad gateway"))
    assert "HTTP 502: bad gateway" in provider.search("q")["error"]

    def boom(request):
        raise httpx.ConnectError("no route")

    provider, _ = make(boom)
    assert provider.search("q") == {"success": False, "error": "Could not reach Clawifi: no route"}


def test_api_base_override(key, monkeypatch):
    monkeypatch.setenv("CLAWIFI_API_BASE", "http://localhost:8000/")
    provider, seen = make(lambda request: httpx.Response(200, json={"success": True, "results": []}))
    provider.search("q")
    assert str(seen[0].url) == "http://localhost:8000/search/free"


def test_search_respects_interrupt(key, monkeypatch):
    monkeypatch.setattr(provider_module, "_interrupted", lambda: True)
    provider, seen = make(lambda request: httpx.Response(500))
    assert provider.search("q") == {"success": False, "error": "Interrupted"}
    assert seen == []


# --- extract --------------------------------------------------------------------
def page(url: str, markdown: str = "# Title\n\nBody", **extra) -> dict:
    return {
        "success": True,
        "content_status": "ok",
        "data": {"url": url, "title": "Title", "content_markdown": markdown, "content_text": "Title Body"},
        "errors": [],
        **extra,
    }


def test_extract_without_key_reports_every_url(no_keyless):
    provider, seen = make(lambda request: httpx.Response(500))
    result = provider.extract(["https://a.example", "https://b.example"])
    assert [r["url"] for r in result] == ["https://a.example", "https://b.example"]
    assert all(r["error"] == provider_module.MISSING_KEY_ERROR for r in result)
    assert seen == []


def test_extract_empty_list():
    assert ClawifiWebSearchProvider().extract([]) == []


def test_extract_maps_a_page(key):
    provider, seen = make(lambda request: httpx.Response(200, json=page("https://a.example/final")))
    (entry,) = provider.extract(["https://a.example"], format="markdown", unknown_kwarg=1)
    (request,) = seen
    assert str(request.url) == "https://api.clawifi.dev/fetch"
    assert body(request) == {"url": "https://a.example", "timeout_seconds": 30}
    assert request.headers["User-Agent"] == f"hermes-clawifi-web/{__version__}"
    assert entry == {
        "url": "https://a.example/final",
        "title": "Title",
        "content": "# Title\n\nBody",
        "raw_content": "# Title\n\nBody",
        "metadata": {"sourceURL": "https://a.example", "title": "Title", "content_status": "ok"},
    }
    assert "error" not in entry


def test_extract_maps_the_sdk_fixture_and_falls_back_to_text(key):
    """The SDK contract fixture has content_text only (no content_markdown)."""
    fixture = load_fixture("fetch.success.json")
    provider, _ = make(lambda request: httpx.Response(200, json=fixture))
    (entry,) = provider.extract(["https://example.com/"])
    assert entry["content"] == "Example Domain" == entry["raw_content"]
    assert entry["title"] == "Example Domain"
    assert entry["metadata"]["content_status"] == "thin"


def test_extract_keeps_request_order_and_isolates_failures(key):
    def handler(request):
        url = body(request)["url"]
        if "bad" in url:
            return httpx.Response(504, json={"error": {"message": "fetch_timeout"}})
        return httpx.Response(200, json=page(url, markdown=f"content of {url}"))

    urls = [f"https://{name}.example" for name in ("a", "bad", "c", "d", "e", "f")]
    provider, seen = make(handler)
    result = provider.extract(urls)
    assert [r["url"] for r in result] == urls
    assert len(seen) == len(urls)
    assert result[1] == {
        "url": "https://bad.example",
        "title": "",
        "content": "",
        "error": "Clawifi fetch failed: HTTP 504: fetch_timeout",
    }
    assert [r["content"] for i, r in enumerate(result) if i != 1] == [f"content of {u}" for u in urls if "bad" not in u]


@pytest.mark.parametrize(
    ("status", "needle"),
    [("blocked", "sign-in gate"), ("needs_javascript", "needs a browser"), ("not_found", "not found")],
)
def test_extract_unreadable_pages_become_errors(key, status, needle):
    payload = {"success": True, "content_status": status, "data": {"url": "https://a.example", "title": "T"}}
    provider, _ = make(lambda request: httpx.Response(200, json=payload))
    (entry,) = provider.extract(["https://a.example"])
    assert needle in entry["error"]
    assert entry["content"] == ""


def test_extract_never_returns_challenge_text_as_content(key):
    """A blocked page usually still has text (the challenge page); it must not reach the model as content."""
    provider, _ = make(lambda request: httpx.Response(200, json=page("https://a.example", content_status="blocked")))
    (entry,) = provider.extract(["https://a.example"])
    assert "sign-in gate" in entry["error"]
    assert entry["content"] == ""


def test_extract_keeps_a_thin_page(key):
    provider, _ = make(lambda request: httpx.Response(200, json=page("https://a.example", content_status="thin")))
    (entry,) = provider.extract(["https://a.example"])
    assert "error" not in entry
    assert entry["metadata"]["content_status"] == "thin"


def test_extract_failure_envelopes_and_transport_errors(key):
    failed = {"success": False, "data": {}, "errors": [{"code": "blocked", "message": "robots.txt disallows"}]}
    provider, _ = make(lambda request: httpx.Response(200, json=failed))
    assert provider.extract(["https://a.example"])[0]["error"] == "Clawifi fetch failed: robots.txt disallows"

    provider, _ = make(lambda request: httpx.Response(200, json={"success": True, "data": {}}))
    assert provider.extract(["https://a.example"])[0]["error"] == "Clawifi returned no text for this page"

    def boom(request):
        raise httpx.ReadTimeout("slow")

    provider, _ = make(boom)
    assert provider.extract(["https://a.example"])[0]["error"] == "Could not reach Clawifi: slow"


def test_extract_carries_dates_when_present(key):
    payload = page("https://a.example")
    payload["data"].update({"published_at": "2026-03-04", "modified_at": None, "language": "en"})
    provider, _ = make(lambda request: httpx.Response(200, json=payload))
    metadata = provider.extract(["https://a.example"])[0]["metadata"]
    assert metadata["published_at"] == "2026-03-04"
    assert metadata["language"] == "en"
    assert "modified_at" not in metadata


def test_extract_respects_interrupt(key, monkeypatch):
    monkeypatch.setattr(provider_module, "_interrupted", lambda: True)
    provider, seen = make(lambda request: httpx.Response(500))
    (entry,) = provider.extract(["https://a.example"])
    assert entry == {"url": "https://a.example", "title": "", "error": "Interrupted"}
    assert seen == []


# --- keyless trial (hosted MCP endpoint, used only without a key) -----------------
def test_keyless_search_calls_the_mcp_tool():
    live = load_fixture("search_free.live.json")
    provider, seen = make(lambda request: httpx.Response(200, json=rpc_result(live)))
    result = provider.search("python httpx timeout", limit=10)
    (request,) = seen
    assert str(request.url) == "https://api.clawifi.dev/mcp"
    assert "Authorization" not in request.headers
    assert request.headers["Accept"] == "application/json, text/event-stream"
    assert request.headers["User-Agent"] == f"hermes-clawifi-web/{__version__}"
    assert body(request) == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "search_free", "arguments": {"query": "python httpx timeout", "max_results": 3}},
    }
    assert result["success"] is True
    assert [row["url"] for row in result["data"]["web"]] == [row["url"] for row in live["results"]]
    assert "keyless trial" in result["data"]["note"]


def test_keyless_search_reads_text_content_when_structured_is_missing():
    payload = {"success": True, "results": [{"url": "https://a.example", "title": "A", "snippet": "a"}]}
    provider, _ = make(lambda request: httpx.Response(200, json=rpc_result(payload, structured=False)))
    assert provider.search("q")["data"]["web"][0]["url"] == "https://a.example"


def test_keyless_limit_error_points_at_the_key():
    answer = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": "Keyless daily limit reached: 50 calls a day per address."}],
        },
    }
    provider, _ = make(lambda request: httpx.Response(200, json=answer))
    error = provider.search("q")["error"]
    assert "Keyless daily limit reached" in error
    assert "CLAWIFI_API_KEY" in error and "https://clawifi.dev/signup" in error


def test_keyless_rpc_error_and_sign_in_challenge():
    rpc_error = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Unknown tool"}}
    provider, _ = make(lambda request: httpx.Response(200, json=rpc_error))
    assert provider.search("q") == {"success": False, "error": "Clawifi search failed: Unknown tool"}
    provider, _ = make(lambda request: httpx.Response(401, json={"detail": "sign in"}))
    assert "HTTP 401" in provider.search("q")["error"]


def test_keyless_extract_calls_fetch_url():
    provider, seen = make(lambda request: httpx.Response(200, json=rpc_result(page("https://a.example"))))
    (entry,) = provider.extract(["https://a.example"])
    assert body(seen[0])["params"] == {"name": "fetch_url", "arguments": {"url": "https://a.example"}}
    assert "Authorization" not in seen[0].headers
    assert entry["content"] == "# Title\n\nBody"


def test_a_key_always_wins_over_the_trial(key):
    provider, seen = make(lambda request: httpx.Response(200, json={"success": True, "results": []}))
    provider.search("q")
    assert str(seen[0].url).endswith("/search/free")
