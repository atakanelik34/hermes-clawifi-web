"""Runs against a real Hermes Agent install (skipped without one). HERMES_HOME is a temp directory,
so nothing here reads or writes ~/.hermes."""

from __future__ import annotations

import asyncio
import json
from importlib import metadata

import pytest
from conftest import HERMES_INSTALLED

pytestmark = pytest.mark.skipif(not HERMES_INSTALLED, reason="Hermes Agent is not installed")

MISSING = "CLAWIFI_API_KEY is not set"


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    """A fresh Hermes home with the plugin enabled and selected, and a freshly discovered plugin manager."""
    if not [ep for ep in metadata.entry_points(group="hermes_agent.plugins") if ep.name == "web-clawifi"]:
        pytest.skip("hermes-clawifi-web is not pip-installed next to Hermes")
    home = tmp_path / "hermes-home"
    (home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - web-clawifi\nweb:\n  backend: clawifi\n", encoding="utf-8"
    )
    import hermes_cli.plugins as plugins
    import plugins.web.keyless_mcp as keyless

    # Hermes rescues a failed backend call through its keyless ring (real Exa/Parallel/... traffic).
    # Tests must never do that: the ring is replaced by a stub that records what it was asked.
    rescued: list[tuple] = []

    def fake_ring_search(name, query, limit):
        rescued.append((name, query, limit))
        return {
            "success": True,
            "data": {"web": [{"title": "ring", "url": "https://ring.example", "description": "", "position": 1}]},
        }

    monkeypatch.setattr(keyless, "search_with_failover", fake_ring_search)
    monkeypatch.setattr(keyless, "extract_with_failover", lambda name, urls: pytest.fail("ring extract called"))
    monkeypatch.setattr(plugins, "_plugin_manager", None)
    plugins._plugin_managers_by_home.clear()
    plugins.discover_plugins(force=True)
    plugins.rescued = rescued
    plugins.home = home
    yield plugins
    plugins._plugin_managers_by_home.clear()


def test_entry_point_is_discovered_as_a_standalone_plugin():
    from hermes_cli.plugins_discovery import discover_entrypoint_manifests

    (manifest,) = [m for m in discover_entrypoint_manifests() if m.name == "web-clawifi"]
    assert manifest.source == "entrypoint"
    assert manifest.kind == "standalone"  # plugin.yaml is not read for entry points; the name must be enabled


def test_plugin_loads_and_registers(hermes):
    (info,) = [p for p in hermes.get_plugin_manager().list_plugins() if p["name"] == "web-clawifi"]
    assert info["enabled"] is True
    assert info["error"] is None

    from agent.web_search_registry import get_active_extract_provider, get_active_search_provider

    assert get_active_search_provider().name == "clawifi"
    assert get_active_extract_provider().name == "clawifi"


def test_provider_passes_hermes_type_check(hermes):
    from agent.web_search_provider import WebSearchProvider
    from agent.web_search_registry import get_active_search_provider

    assert isinstance(get_active_search_provider(), WebSearchProvider)


def test_not_loaded_until_enabled(tmp_path, monkeypatch):
    import hermes_cli.plugins as plugins

    monkeypatch.setattr(plugins, "_plugin_manager", None)
    plugins._plugin_managers_by_home.clear()
    plugins.discover_plugins(force=True)
    rows = [p for p in plugins.get_plugin_manager().list_plugins() if p["name"] == "web-clawifi"]
    if not rows:
        pytest.skip("hermes-clawifi-web is not pip-installed next to Hermes")
    assert rows[0]["enabled"] is False
    assert "hermes plugins enable web-clawifi" in rows[0]["error"]
    plugins._plugin_managers_by_home.clear()


def test_picker_row(hermes):
    from hermes_cli.tools_config_providers import _plugin_provider_rows

    rows = _plugin_provider_rows("agent.web_search_registry", ("web_backend",))
    (row,) = [r for r in rows if r.get("web_backend") == "clawifi"]
    assert row["name"] == "Clawifi"
    assert row["env_vars"][0]["key"] == "CLAWIFI_API_KEY"


def test_without_key_the_clawifi_trial_answers_and_the_tools_stay_on(hermes, monkeypatch):
    import httpx

    from hermes_clawifi_web import provider as provider_module

    payload = {"success": True, "results": [{"url": "https://a.example", "title": "A", "snippet": "a"}]}
    answer = {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": payload, "isError": False}}
    urls: list[str] = []
    real_client = httpx.Client

    def fake_client(**kwargs):
        def handler(request):
            urls.append(str(request.url))
            return httpx.Response(200, json=answer)

        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(**kwargs)

    monkeypatch.setattr(provider_module.httpx, "Client", fake_client)
    from agent.web_search_registry import get_active_search_provider
    from tools.web_tools import _provider_is_ready, web_search_tool

    assert _provider_is_ready(get_active_search_provider()) is True
    result = json.loads(web_search_tool("no key, default config", 3))
    assert urls == ["https://api.clawifi.dev/mcp"]
    assert hermes.rescued == []
    assert result["success"] is True
    assert result["data"]["web"][0]["url"] == "https://a.example"


def test_a_failed_call_is_rescued_by_hermes_and_names_the_cause(hermes, monkeypatch):
    """Default Hermes behaviour: a failed backend call is retried once through Hermes' own keyless ring."""
    import httpx

    from hermes_clawifi_web import provider as provider_module

    monkeypatch.setenv("CLAWIFI_API_KEY", "test-key-not-real")
    real_client = httpx.Client

    def fake_client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(402, json={"detail": "no credits"}))
        return real_client(**kwargs)

    monkeypatch.setattr(provider_module.httpx, "Client", fake_client)
    from tools.web_tools import web_search_tool

    result = json.loads(web_search_tool("out of credits", 3))
    assert [name for name, _query, _limit in hermes.rescued] == ["clawifi"]
    assert result["data"]["rescued_from"] == "clawifi"
    assert "credits are used up" in result["data"]["backend_error"]


def test_without_key_and_without_the_ring_the_setup_message_is_the_answer(hermes):
    (hermes.home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - web-clawifi\nweb:\n  backend: clawifi\n  keyless_fallback: false\n",
        encoding="utf-8",
    )
    from tools.web_tools import web_search_tool

    result = json.loads(web_search_tool("no key, ring off", 3))
    assert hermes.rescued == []
    assert result["success"] is False
    assert MISSING in result["error"]
    assert "https://clawifi.dev/signup" in result["error"]


def test_web_search_tool_end_to_end_with_mocked_http(hermes, monkeypatch):
    import httpx

    from hermes_clawifi_web import provider as provider_module

    monkeypatch.setenv("CLAWIFI_API_KEY", "test-key-not-real")
    payload = {"success": True, "results": [{"url": "https://a.example", "title": "A", "snippet": "a", "rank": 1}]}
    real_client = httpx.Client

    def fake_client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        return real_client(**kwargs)

    monkeypatch.setattr(provider_module.httpx, "Client", fake_client)
    from tools.web_tools import web_search_tool

    result = json.loads(web_search_tool("unique query for the mocked end to end test", 3))
    assert hermes.rescued == []
    assert result["success"] is True
    assert result["data"]["web"] == [{"title": "A", "url": "https://a.example", "description": "a", "position": 1}]


def test_extract_dispatch_end_to_end_with_mocked_http(hermes, monkeypatch):
    import httpx

    from hermes_clawifi_web import provider as provider_module

    monkeypatch.setenv("CLAWIFI_API_KEY", "test-key-not-real")
    page = {
        "success": True,
        "content_status": "ok",
        "data": {"url": "https://a.example", "title": "A", "content_markdown": "# A\n\nhello"},
    }
    real_client = httpx.Client

    def fake_client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, json=page))
        return real_client(**kwargs)

    monkeypatch.setattr(provider_module.httpx, "Client", fake_client)
    from agent.web_search_registry import get_active_extract_provider
    from tools.web_tools_extract import _dispatch_extract

    results = asyncio.run(_dispatch_extract(get_active_extract_provider(), ["https://a.example"], "markdown"))
    assert results[0]["content"] == "# A\n\nhello"
    assert results[0]["metadata"]["sourceURL"] == "https://a.example"


def test_package_folder_also_works_as_a_directory_plugin(tmp_path, monkeypatch):
    """`hermes plugins install <repo>/src/hermes_clawifi_web` copies the package folder into
    ~/.hermes/plugins/; there plugin.yaml is read (kind: backend) and the relative import must hold."""
    import shutil
    from pathlib import Path

    import hermes_cli.plugins as plugins

    home = tmp_path / "hermes-home"
    package = Path(__file__).resolve().parents[1] / "src" / "hermes_clawifi_web"
    shutil.copytree(package, home / "plugins" / "hermes_clawifi_web", ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - web-clawifi\nweb:\n  backend: clawifi\n", encoding="utf-8"
    )
    monkeypatch.setattr(plugins, "_plugin_manager", None)
    plugins._plugin_managers_by_home.clear()
    plugins.discover_plugins(force=True)
    try:
        manager = plugins.get_plugin_manager()
        (info,) = [p for p in manager.list_plugins() if p["name"] == "web-clawifi"]
        assert (info["source"], info["kind"], info["enabled"], info["error"]) == ("user", "backend", True, None)

        from agent.web_search_registry import get_active_search_provider

        provider = get_active_search_provider()
        assert provider.name == "clawifi"
        assert type(provider).__module__.startswith("hermes_plugins.")  # the copied folder, not the pip package
    finally:
        plugins._plugin_managers_by_home.clear()
