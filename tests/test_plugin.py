from __future__ import annotations

import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import hermes_clawifi_web
from hermes_clawifi_web import ClawifiWebSearchProvider
from hermes_clawifi_web.provider import SIGNUP_URL

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "hermes_clawifi_web"


class FakeContext:
    def __init__(self) -> None:
        self.providers: list = []

    def register_web_search_provider(self, provider) -> None:
        self.providers.append(provider)


def test_register_adds_one_clawifi_provider():
    ctx = FakeContext()
    hermes_clawifi_web.register(ctx)
    (provider,) = ctx.providers
    assert isinstance(provider, ClawifiWebSearchProvider)
    assert provider.name == "clawifi"


def test_versions_agree():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == hermes_clawifi_web.__version__
    assert f"version: {hermes_clawifi_web.__version__}\n" in (PACKAGE / "plugin.yaml").read_text(encoding="utf-8")


def test_entry_point_is_declared():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["entry-points"]["hermes_agent.plugins"] == {"web-clawifi": "hermes_clawifi_web"}


def test_manifest_matches_the_bundled_backend_layout():
    yaml = pytest.importorskip("ruamel.yaml")
    manifest = yaml.YAML(typ="safe").load((PACKAGE / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "web-clawifi"
    assert manifest["kind"] == "backend"
    assert manifest["provides_web_providers"] == ["clawifi"]
    (env,) = manifest["requires_env"]  # `hermes plugins install` prompts for it
    assert env["name"] == "CLAWIFI_API_KEY"
    assert env["url"] == SIGNUP_URL
    assert env["secret"] is True


def test_init_source_has_no_marker_that_reroutes_the_plugin():
    """Hermes classifies an entry point by scanning its source: these words would send the plugin to the
    memory, cron or model-provider loaders, which never call register_web_search_provider."""
    source = (PACKAGE / "__init__.py").read_text(encoding="utf-8")
    for marker in ("MemoryProvider", "CronScheduler", "ComputerUseProvider", "ProviderProfile"):
        assert marker not in source


def test_installed_entry_point_resolves_to_register():
    eps = [ep for ep in metadata.entry_points(group="hermes_agent.plugins") if ep.name == "web-clawifi"]
    if not eps:
        pytest.skip("package not installed (run from a checkout with PYTHONPATH=src)")
    assert callable(eps[0].load().register)
