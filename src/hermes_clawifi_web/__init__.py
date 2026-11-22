"""Clawifi web search + page reading backend for Hermes Agent.

Loaded by Hermes through the ``hermes_agent.plugins`` entry point (pip install) or as a
directory plugin (``~/.hermes/plugins/web/clawifi/``). The import is relative so both work.
"""

from __future__ import annotations

from ._version import __version__
from .provider import ClawifiWebSearchProvider

__all__ = ["ClawifiWebSearchProvider", "__version__", "register"]


def register(ctx) -> None:
    """Plugin entry point: called once by Hermes at load time."""
    ctx.register_web_search_provider(ClawifiWebSearchProvider())
