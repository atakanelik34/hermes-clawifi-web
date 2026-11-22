"""Opt-in check against the real API with your own key. Costs about 2 credits.

CLAWIFI_LIVE=1 CLAWIFI_API_KEY=... pytest tests/test_live.py -m live
"""

from __future__ import annotations

import os

import pytest

from hermes_clawifi_web import ClawifiWebSearchProvider

LIVE_KEY = os.environ.get("CLAWIFI_API_KEY", "") if os.environ.get("CLAWIFI_LIVE") == "1" else ""
pytestmark = [pytest.mark.live, pytest.mark.skipif(not LIVE_KEY, reason="set CLAWIFI_LIVE=1 and CLAWIFI_API_KEY")]


@pytest.fixture(autouse=True)
def _real_key(_isolated_env, monkeypatch):
    monkeypatch.setenv("CLAWIFI_API_KEY", LIVE_KEY)


def test_keyed_search():
    result = ClawifiWebSearchProvider().search("python httpx timeout", limit=5)
    assert result["success"] is True, result
    web = result["data"]["web"]
    assert 1 <= len(web) <= 5
    assert all(row["url"].startswith("http") and row["title"] for row in web)
    assert "note" not in result["data"]  # the keyed REST route answered, not the trial


def test_keyed_extract():
    (entry,) = ClawifiWebSearchProvider().extract(["https://example.com/"])
    assert "error" not in entry, entry
    assert "Example Domain" in entry["title"] + entry["content"]
