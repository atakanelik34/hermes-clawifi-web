"""Test setup. With Hermes installed the real ABC is used; without it a minimal stand-in of
``agent.web_search_provider`` is injected so the unit tests run in a plain virtualenv."""

from __future__ import annotations

import abc
import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def _hermes_installed() -> bool:
    try:
        return importlib.util.find_spec("agent.web_search_provider") is not None
    except (ImportError, ValueError):
        return False


HERMES_INSTALLED = _hermes_installed()

if not HERMES_INSTALLED:

    class _WebSearchProvider(abc.ABC):
        @property
        @abc.abstractmethod
        def name(self) -> str: ...

        @property
        def display_name(self) -> str:
            return self.name

        @abc.abstractmethod
        def is_available(self) -> bool: ...

        def is_keyless_available(self) -> bool:
            return False

        def supports_search(self) -> bool:
            return True

        def supports_extract(self) -> bool:
            return False

    agent_pkg = types.ModuleType("agent")
    agent_pkg.__path__ = []  # type: ignore[attr-defined]
    provider_mod = types.ModuleType("agent.web_search_provider")
    provider_mod.WebSearchProvider = _WebSearchProvider  # type: ignore[attr-defined]
    provider_mod.get_provider_env = lambda name: os.getenv(name, "").strip()  # type: ignore[attr-defined]
    sys.modules["agent"] = agent_pkg
    sys.modules["agent.web_search_provider"] = provider_mod


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """No test reads the developer's real key, Hermes home or network settings."""
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    monkeypatch.delenv("CLAWIFI_API_BASE", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    (tmp_path / "hermes-home").mkdir()
