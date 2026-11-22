"""Clawifi (https://clawifi.dev) web search + page reading for Hermes Agent.

``web_search``  -> ``POST /search/free`` (ranked results: url, title, snippet).
``web_extract`` -> ``POST /fetch`` per URL (page or PDF as Markdown).

Env: ``CLAWIFI_API_KEY`` (a free account has 1,000 credits a month, https://clawifi.dev/signup)
and ``CLAWIFI_API_BASE`` (optional, for self-hosted Clawifi).

Without a key the REST API answers 401. Clawifi's keyless trial lives on its hosted MCP endpoint
(``POST /mcp``, one stateless JSON-RPC ``tools/call``): 12 calls a minute and 50 a day per address,
3 search results per call. This provider uses it when Clawifi is the selected backend and no key is
set, the way Hermes' Tavily backend does opt-in keyless. ``is_available()`` stays key-only, so Hermes
never auto-selects the trial over another backend. ``web.keyless_fallback: false`` turns it off.

Only Hermes' public plugin surface is imported (``agent.web_search_provider``), so this
package does not depend on the layout of Hermes' bundled ``plugins.web`` helpers.
"""

from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from agent.web_search_provider import WebSearchProvider

from ._version import __version__

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.clawifi.dev"
KEY_ENV = "CLAWIFI_API_KEY"
BASE_ENV = "CLAWIFI_API_BASE"
SIGNUP_URL = "https://clawifi.dev/signup?utm_source=hermes&utm_medium=integration&utm_campaign=hermes-plugin"
USER_AGENT = f"hermes-clawifi-web/{__version__}"

SEARCH_LIMIT_CAP = 20  # Hermes caps every backend at 20 results; the API itself takes up to 50
QUERY_MAX_CHARS = 500  # POST /search/free rejects longer queries with 422
SEARCH_TIMEOUT_S = 30.0
FETCH_TIMEOUT_S = 30  # sent as timeout_seconds; past it the API answers 504 at 0 credits
FETCH_HTTP_TIMEOUT_S = 45.0
EXTRACT_WORKERS = 2  # the Free plan allows 2 calls in flight; a third answers 429
KEYLESS_SEARCH_CAP = 3  # the keyless trial returns at most 3 results per search
KEYLESS_NOTE = "Clawifi keyless trial (12 calls a minute, 50 a day, 3 results per search)."

MISSING_KEY_ERROR = (
    f"{KEY_ENV} is not set. Create a free Clawifi account (1,000 credits a month) at "
    "https://clawifi.dev/signup and add the key to ~/.hermes/.env."
)

# content_status values that mean the page itself gave nothing to read (each costs 0 credits).
_UNREADABLE = {
    "blocked": "the page is behind a challenge, CAPTCHA or sign-in gate",
    "needs_javascript": "the page needs a browser to render (JavaScript shell)",
    "not_found": "the page says it was not found",
}


def _env(name: str) -> str:
    """Config-aware lookup (os.environ, then ~/.hermes/.env) when Hermes offers it."""
    try:
        from agent.web_search_provider import get_provider_env
    except ImportError:  # older Hermes: plain environment only
        return os.getenv(name, "").strip()
    return get_provider_env(name)


def _interrupted() -> bool:
    try:
        from tools.interrupt import is_interrupted
    except ImportError:
        return False
    try:
        return bool(is_interrupted())
    except Exception:
        return False


def _keyless_allowed() -> bool:
    """Hermes' ``web.keyless_fallback`` switch (default on). Never raises, no network."""
    try:
        from hermes_cli.config import load_config

        web = load_config().get("web") or {}
        return bool(web.get("keyless_fallback", True))
    except Exception:
        return True


def _api_base() -> str:
    return (_env(BASE_ENV) or DEFAULT_API_BASE).rstrip("/")


def _headers(api_key: str) -> dict[str, str]:
    # No user identifiers: the key authenticates, the User-Agent names this integration only.
    if not api_key:  # keyless trial: the MCP endpoint wants both media types in Accept
        return {"Accept": "application/json, text/event-stream", "User-Agent": USER_AGENT}
    return {"Authorization": f"Bearer {api_key}", "Accept": "application/json", "User-Agent": USER_AGENT}


def _error_detail(response: httpx.Response) -> str:
    """Readable message for a >=400 answer. Clawifi sends ``{"detail", "error": {"message", ...}}``."""
    message = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        if not message and isinstance(body.get("detail"), str):
            message = body["detail"]
    message = message or (response.text or "").strip()[:300] or "no details"
    status = response.status_code
    if status == 401:
        return f"Clawifi rejected the API key (HTTP 401: {message}). Check {KEY_ENV}; keys are at {SIGNUP_URL}"
    if status == 402:
        return f"Clawifi credits are used up (HTTP 402: {message}). See https://clawifi.dev/pricing"
    if status == 429:
        wait = response.headers.get("Retry-After")
        suffix = f" Retry after {wait} s." if wait else ""
        return f"Clawifi rate limit reached (HTTP 429: {message}).{suffix}"
    return f"HTTP {status}: {message}"


def _first_error(payload: dict[str, Any]) -> str:
    """Message of the first entry in a 200 envelope's ``errors`` list, or ""."""
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict):
            return str(first.get("message") or first.get("code") or "")
        return str(first)
    return ""


def _search_fail(error: str) -> dict[str, Any]:
    return {"success": False, "error": error}


def _page_error(url: str, error: str) -> dict[str, Any]:
    return {"url": url, "title": "", "content": "", "error": error}


def _normalize_search(payload: dict[str, Any]) -> dict[str, Any]:
    """Map a ``POST /search/free`` answer to Hermes' search envelope."""
    rows = payload.get("results")
    if not isinstance(rows, list):
        rows = []
    if payload.get("success") is False and not rows:
        return _search_fail(f"Clawifi search failed: {_first_error(payload) or 'no results'}")
    web = [
        {
            "title": str(row.get("title") or ""),
            "url": str(row.get("url") or ""),
            "description": str(row.get("snippet") or ""),
            "position": index + 1,
        }
        for index, row in enumerate(r for r in rows if isinstance(r, dict) and r.get("url"))
    ]
    return {"success": True, "data": {"web": web}}


def _normalize_page(requested_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Map a ``POST /fetch`` envelope to one Hermes extract entry."""
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    content = str(data.get("content_markdown") or data.get("content_text") or "")
    status = str(payload.get("content_status") or "ok")
    if payload.get("success") is False and not content:
        return _page_error(requested_url, f"Clawifi fetch failed: {_first_error(payload) or 'no content'}")
    if status in _UNREADABLE:  # any text here is the challenge or the 404 page, not the content asked for
        return _page_error(requested_url, f"Clawifi could not read the page: {_UNREADABLE[status]}")
    if not content:
        return _page_error(requested_url, "Clawifi returned no text for this page")
    title = str(data.get("title") or "")
    metadata: dict[str, Any] = {"sourceURL": requested_url, "title": title, "content_status": status}
    for key in ("published_at", "modified_at", "language"):
        if data.get(key):
            metadata[key] = data[key]
    return {
        "url": str(data.get("url") or requested_url),
        "title": title,
        "content": content,
        "raw_content": content,
        "metadata": metadata,
    }


class ClawifiWebSearchProvider(WebSearchProvider):
    """Clawifi search + extract provider (keyed, or the keyless trial when selected without a key)."""

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport  # tests pass httpx.MockTransport; None = real network

    @property
    def name(self) -> str:
        return "clawifi"

    @property
    def display_name(self) -> str:
        return "Clawifi"

    def is_available(self) -> bool:
        return bool(_env(KEY_ENV))

    def is_keyless_available(self) -> bool:
        return _keyless_allowed()

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return True

    def _post(self, client: httpx.Client, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        """POST JSON and return the parsed body. ValueError carries a ready-to-show message."""
        response = client.post(f"{_api_base()}{path}", json=payload, timeout=timeout)
        if response.status_code >= 400:
            raise ValueError(_error_detail(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise ValueError("Clawifi answered with a body that is not JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("Clawifi answered with an unexpected JSON shape")
        return body

    def _call_tool(self, client: httpx.Client, tool: str, arguments: dict[str, Any], timeout: float) -> dict[str, Any]:
        """Keyless trial: one stateless JSON-RPC ``tools/call`` on the hosted MCP endpoint. Returns the
        tool's JSON answer (the same envelope the REST route sends); ValueError carries the message."""
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        body = self._post(client, "/mcp", rpc, timeout)
        if isinstance(body.get("error"), dict):
            raise ValueError(str(body["error"].get("message") or "MCP error"))
        result = body.get("result")
        if not isinstance(result, dict):
            raise ValueError("Clawifi answered with an unexpected JSON shape")
        text = ""
        content = result.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = str(content[0].get("text") or "")
        if result.get("isError"):  # limit reached, or the tool needs a key; the text says which
            raise ValueError(
                f"{text or 'the keyless trial refused the call'} Set {KEY_ENV} for full access: {SIGNUP_URL}"
            )
        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            try:
                payload = json.loads(text)
            except ValueError as exc:
                raise ValueError("Clawifi answered with a body that is not JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("Clawifi answered with an unexpected JSON shape")
        return payload

    def _client(self, api_key: str) -> httpx.Client:
        return httpx.Client(headers=_headers(api_key), transport=self._transport)

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        try:
            if _interrupted():
                return _search_fail("Interrupted")
            api_key = _env(KEY_ENV)
            if not api_key and not _keyless_allowed():
                return _search_fail(MISSING_KEY_ERROR)
            query = (query or "").strip()
            if not query:
                return _search_fail("Clawifi search needs a non-empty query")
            try:
                max_results = min(max(1, int(limit)), SEARCH_LIMIT_CAP)
            except (TypeError, ValueError):
                max_results = 5
            logger.info("Clawifi search: '%s' (limit=%d)", query, max_results)
            payload = {"query": query[:QUERY_MAX_CHARS], "max_results": max_results}
            with self._client(api_key) as client:
                if api_key:
                    return _normalize_search(self._post(client, "/search/free", payload, SEARCH_TIMEOUT_S))
                payload["max_results"] = min(max_results, KEYLESS_SEARCH_CAP)
                result = _normalize_search(self._call_tool(client, "search_free", payload, SEARCH_TIMEOUT_S))
                if result.get("success"):
                    result["data"]["note"] = f"{KEYLESS_NOTE} Set {KEY_ENV} for more: {SIGNUP_URL}"
                return result
        except ValueError as exc:
            return _search_fail(f"Clawifi search failed: {exc}")
        except httpx.HTTPError as exc:
            logger.warning("Clawifi search error: %s", exc)
            return _search_fail(f"Could not reach Clawifi: {exc}")
        except Exception as exc:  # the contract is "never raise": Hermes shows the envelope to the model
            logger.warning("Clawifi search error: %s", exc)
            return _search_fail(f"Clawifi search failed: {exc}")

    def _fetch_one(self, client: httpx.Client, url: str, keyed: bool = True) -> dict[str, Any]:
        if _interrupted():
            return {"url": url, "title": "", "error": "Interrupted"}
        try:
            if keyed:
                payload = {"url": url, "timeout_seconds": FETCH_TIMEOUT_S}
                body = self._post(client, "/fetch", payload, FETCH_HTTP_TIMEOUT_S)
            else:
                body = self._call_tool(client, "fetch_url", {"url": url}, FETCH_HTTP_TIMEOUT_S)
            return _normalize_page(url, body)
        except ValueError as exc:
            return _page_error(url, f"Clawifi fetch failed: {exc}")
        except httpx.HTTPError as exc:
            return _page_error(url, f"Could not reach Clawifi: {exc}")
        except Exception as exc:
            logger.warning("Clawifi extract error for %s: %s", url, exc)
            return _page_error(url, f"Clawifi fetch failed: {exc}")

    def extract(self, urls: list[str], **kwargs: Any) -> list[dict[str, Any]]:
        """One entry per requested URL, in request order. Per-URL failures carry ``error``; nothing is raised.
        ``kwargs`` (``format``, ...) are accepted and ignored: Clawifi returns Markdown."""
        urls = [str(u) for u in (urls or [])]
        if not urls:
            return []
        if _interrupted():
            return [{"url": u, "title": "", "error": "Interrupted"} for u in urls]
        try:
            api_key = _env(KEY_ENV)
        except Exception as exc:
            return [_page_error(u, f"Clawifi fetch failed: {exc}") for u in urls]
        if not api_key and not _keyless_allowed():
            return [_page_error(u, MISSING_KEY_ERROR) for u in urls]
        keyed = bool(api_key)
        logger.info("Clawifi %sextract: %d URL(s)", "" if keyed else "keyless ", len(urls))
        with self._client(api_key) as client:
            if len(urls) == 1:
                return [self._fetch_one(client, urls[0], keyed)]
            with ThreadPoolExecutor(max_workers=min(EXTRACT_WORKERS, len(urls))) as pool:
                return list(pool.map(lambda u: self._fetch_one(client, u, keyed), urls))

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "Clawifi",
            "badge": "free · key optional",
            "tag": "Web search + page and PDF reading as Markdown. Keyless trial; a free key has 1,000 credits/month.",
            "env_vars": [
                {
                    "key": KEY_ENV,
                    "prompt": "Clawifi API key (optional: a keyless trial works without)",
                    "url": SIGNUP_URL,
                }
            ],
        }
