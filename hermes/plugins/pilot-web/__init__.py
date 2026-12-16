"""pilot-web: Hermes' own web_search and web_extract on this Spark's SearXNG (phase 45).

Ported by hand from rde-agent-kit (render/targets/hermes_web, the rde-web plugin) on 2026-12-16.
Hermes v0.21.5 routes its two web tools to a backend (`web.backend`). The operator's config pins that
backend to this plugin, with `web.keyless_fallback: false`, so Hermes never falls back to a vendor search
or a public free tier. The work is in core.py.

Why not Hermes' bundled `searxng` backend: it cannot read a page, only search.
Installed by phases/58-hermes.sh. Edit the kit, not the copy in the Hermes home.
"""
from __future__ import annotations

import logging
from pathlib import Path

from . import core

NAME = "pilot-web"
log = logging.getLogger(NAME)


def _provider_class():
    from agent.web_search_provider import WebSearchProvider   # Hermes; imported only inside Hermes

    class PilotWebProvider(WebSearchProvider):
        """search and extract of the backend `pilot-web`."""

        def __init__(self, cfg):
            self.cfg = cfg

        @property
        def name(self) -> str:
            return NAME

        @property
        def display_name(self) -> str:
            return "Pilot web (this Spark's SearXNG and page reader)"

        def is_available(self) -> bool:   # no network here: Hermes calls it on every tool listing
            return bool(self.cfg)

        def supports_search(self) -> bool:
            return True

        def supports_extract(self) -> bool:
            return True

        def search(self, query: str, limit: int = 5):
            return core.search(self.cfg, query, limit)

        async def extract(self, urls, **kwargs):   # format/include_raw/max_chars: Hermes cuts the text itself
            return await core.extract(self.cfg, list(urls or []))

        def get_setup_schema(self):
            return {"name": self.display_name, "badge": "local",
                    "tag": "SearXNG and mcp-searxng's page reader on loopback; no key, no vendor",
                    "env_vars": []}

    return PilotWebProvider


def register(ctx) -> None:
    try:
        cfg = core.load_config(Path(__file__).with_name("config.json"))
    except Exception as exc:  # noqa: BLE001 - without a backend the web tools fail closed
        log.error("pilot-web: config.json is not usable, so web_search and web_extract stay off: %s", exc)
        return
    ctx.register_web_search_provider(_provider_class()(cfg))
    log.info("pilot-web: web backend registered (SearXNG %s, reader %s)", cfg["searxng_url"], cfg["reader_url"])
