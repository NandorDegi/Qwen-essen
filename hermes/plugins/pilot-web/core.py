"""pilot-web core: the backend of Hermes' own web_search and web_extract on the pilot Spark. No Hermes imports.

Ported by hand from rde-agent-kit (render/targets/hermes_web, the rde-web plugin) on 2026-12-16.
  * search  -> the JSON API of this Spark's SearXNG (phase 45), on loopback.
  * extract -> the page reader of mcp-searxng (tool web_url_read, phase 45), on loopback, over MCP
    streamable HTTP. The reader checks each redirect hop against private addresses after DNS,
    converts HTML to markdown and reads PDFs within its own limits.
Hermes refuses private and secret-bearing URLs before this module sees them, and cuts long pages after
it (web.extract_char_limit). The endpoints come from config.json (phase 58). Only loopback endpoints are
accepted, so a changed config cannot send queries or URLs to another host.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

MAX_RESULTS = 20            # Hermes' other backends cap a search at 20 rows
PROTOCOL = "2025-06-18"     # MCP protocol version sent to the reader (mcp-searxng 2.10.0 accepts it)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
HEAD_SHARE = 0.5            # the page's first H1 must be in this share of the text to cut what is above it
DEFAULTS = {
    "reader_tool": "web_url_read",
    "max_chars": 200_000,   # asked of the reader; Hermes stores the full text and shows a head+tail window
    "search_timeout_s": 15,
    "read_timeout_s": 60,
    "concurrency": 3,       # pages read at the same time (web_extract sends at most 5)
}


class McpError(RuntimeError):
    """The reader answered, but not with a result."""


# ── config ──────────────────────────────────────────────────────────────────────

def _loopback(key: str, url: str) -> str:
    parts = urlsplit(str(url or ""))
    if parts.scheme not in ("http", "https") or (parts.hostname or "") not in LOOPBACK:
        raise ValueError(f"{key} must be an http(s) URL on loopback, not {url!r}")
    return str(url).rstrip("/")


def load_config(path: Path) -> Dict[str, Any]:
    raw = json.loads(Path(path).read_text())
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if not k.startswith("_")}}
    cfg["searxng_url"] = _loopback("searxng_url", raw.get("searxng_url"))
    cfg["reader_url"] = _loopback("reader_url", raw.get("reader_url"))
    for key in ("max_chars", "search_timeout_s", "read_timeout_s", "concurrency"):
        cfg[key] = int(cfg[key])
        if cfg[key] < 1:
            raise ValueError(f"{key} must be 1 or more")
    return cfg


# ── result shapes (the contract of agent/web_search_provider.py in Hermes v0.21.5) ──

def search_ok(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"success": True, "data": {"web": rows}}


def search_fail(error: str) -> Dict[str, Any]:
    return {"success": False, "error": error}


def document(url: str, title: str, content: str) -> Dict[str, Any]:
    return {"url": url, "title": title, "content": content, "raw_content": content,
            "metadata": {"sourceURL": url, "title": title}}


def page_error(url: str, error: str) -> Dict[str, Any]:
    return {"url": url, "title": "", "content": "", "error": error}


# ── search ──────────────────────────────────────────────────────────────────────

def search(cfg: Dict[str, Any], query: str, limit: int = 5, *,
           client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    query = (query or "").strip()
    if not query:
        return search_fail("The search query is empty.")
    try:
        limit = max(1, min(int(limit or 5), MAX_RESULTS))
    except (TypeError, ValueError):
        limit = 5
    own = client is None
    # trust_env=False: a proxy variable in the container must not route a loopback call elsewhere.
    c = client or httpx.Client(timeout=cfg["search_timeout_s"], trust_env=False)
    try:
        r = c.get(f"{cfg['searxng_url']}/search", params={"q": query, "format": "json", "pageno": 1},
                  headers={"Accept": "application/json"})
    except httpx.TimeoutException:
        return search_fail(f"This Spark's SearXNG did not answer in {cfg['search_timeout_s']} s.")
    except httpx.HTTPError as exc:
        return search_fail(f"This Spark's SearXNG is not reachable ({type(exc).__name__}).")
    finally:
        if own:
            c.close()
    if r.status_code != 200:
        return search_fail(f"This Spark's SearXNG answered HTTP {r.status_code}.")
    try:
        data = r.json()
    except ValueError:
        return search_fail("This Spark's SearXNG did not answer with JSON.")
    rows, seen = [], set()
    for hit in data.get("results") or []:
        url = str(hit.get("url") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        rows.append({"title": str(hit.get("title") or ""), "url": url,
                     "description": str(hit.get("content") or ""), "position": len(rows) + 1})
        if len(rows) == limit:
            break
    if not rows:
        silent = sorted({str(e[0]) for e in data.get("unresponsive_engines") or [] if e})
        if silent:
            return search_fail("No results. These search engines did not answer: "
                               f"{', '.join(silent)}. Try other words.")
    return search_ok(rows)


# ── extract: an MCP session with the reader ─────────────────────────────────────

def parse_reply(response: httpx.Response, rpc_id: int) -> Dict[str, Any]:
    """The JSON-RPC message with this id, from a JSON body or a server-sent event stream."""
    if "text/event-stream" in response.headers.get("content-type", ""):
        for block in response.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
            if not data:
                continue
            try:
                msg = json.loads(data)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == rpc_id:
                return msg
        raise McpError("the reader sent no reply in its event stream")
    try:
        msg = response.json()
    except ValueError as exc:
        raise McpError("the reader did not answer with JSON") from exc
    if isinstance(msg, list):
        msg = next((m for m in msg if isinstance(m, dict) and m.get("id") == rpc_id), {})
    if not isinstance(msg, dict) or msg.get("id") != rpc_id:
        raise McpError("the reader sent no reply")
    return msg


class McpSession:
    """One MCP session per web_extract call: initialize, the tool calls, then DELETE."""

    def __init__(self, client: httpx.AsyncClient, url: str):
        self.client, self.url, self.sid, self._next = client, url, None, 0

    def _headers(self, after_init: bool = True) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if after_init:
            h["MCP-Protocol-Version"] = PROTOCOL
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        return h

    async def _post(self, msg: Dict[str, Any], after_init: bool = True) -> httpx.Response:
        r = await self.client.post(self.url, headers=self._headers(after_init), json=msg)
        if r.status_code >= 400:
            raise McpError(f"{msg['method']}: the reader answered HTTP {r.status_code}")
        return r

    async def _request(self, method: str, params: Dict[str, Any], after_init: bool = True) -> Dict[str, Any]:
        self._next += 1
        rpc_id = self._next
        r = await self._post({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}, after_init)
        if method == "initialize":
            self.sid = r.headers.get("mcp-session-id")
        reply = parse_reply(r, rpc_id)
        if "error" in reply:
            err = reply["error"] if isinstance(reply["error"], dict) else {"message": str(reply["error"])}
            raise McpError(f"{method}: {err.get('message') or 'error'}")
        return reply.get("result") or {}

    async def open(self) -> None:
        await self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                           "clientInfo": {"name": "pilot-web", "version": "1.0"}}, after_init=False)
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def call(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return await self._request("tools/call", {"name": tool, "arguments": arguments})

    async def close(self) -> None:
        if not self.sid:
            return
        try:
            await self.client.delete(self.url, headers=self._headers())
        except httpx.HTTPError:
            pass


# ── extract: the page text ──────────────────────────────────────────────────────

_H1 = re.compile(r"^#[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def _plain(text: str) -> str:
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()[:200]


def tidy_markdown(text: str) -> Tuple[str, str]:
    """(title, body). The reader converts the whole page, menus included: when the page's first H1 is
    in the first half of the text, the body starts there. The title is that H1 as plain text."""
    text = "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").split("\n"))
    title = ""
    m = _H1.search(text)
    if m:
        title = _plain(m.group(1))
        if m.start() <= len(text) * HEAD_SHARE:
            text = text[m.start():]
    return title, re.sub(r"\n{3,}", "\n\n", text).strip()


async def _read_one(session: McpSession, cfg: Dict[str, Any], url: str) -> Dict[str, Any]:
    try:
        result = await session.call(cfg["reader_tool"], {"url": url, "maxLength": cfg["max_chars"]})
    except McpError as exc:
        return page_error(url, f"The page reader failed: {exc}.")
    except httpx.TimeoutException:
        return page_error(url, f"The page reader did not finish in {cfg['read_timeout_s']} s.")
    except httpx.HTTPError as exc:
        return page_error(url, f"The page reader is not reachable ({type(exc).__name__}).")
    except Exception as exc:  # noqa: BLE001 - one page's failure must not fail the other pages
        return page_error(url, f"The page reader failed ({type(exc).__name__}).")
    if not isinstance(result, dict):
        return page_error(url, "The page reader sent a result of the wrong shape.")
    text = "\n".join(str(c.get("text") or "") for c in result.get("content") or []
                     if isinstance(c, dict) and c.get("type") == "text").strip()
    if result.get("isError"):
        return page_error(url, text[:500] or "The page reader refused the URL.")
    title, body = tidy_markdown(text)
    if not body:
        return page_error(url, "The page has no readable text.")
    return document(url, title or url, body)


async def extract(cfg: Dict[str, Any], urls: List[str], *,
                  transport: Optional[httpx.AsyncBaseTransport] = None) -> List[Dict[str, Any]]:
    """One result per URL, in order. A failure is an entry with `error`; this never raises."""
    urls = [str(u) for u in urls or []]
    if not urls:
        return []
    timeout = httpx.Timeout(cfg["read_timeout_s"], connect=5)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, transport=transport) as client:
        session = McpSession(client, cfg["reader_url"])
        try:
            await session.open()
        except (McpError, httpx.HTTPError) as exc:
            reason = str(exc) if isinstance(exc, McpError) else type(exc).__name__
            return [page_error(u, f"The page reader is not reachable ({reason}).") for u in urls]
        gate = asyncio.Semaphore(cfg["concurrency"])

        async def one(url: str) -> Dict[str, Any]:
            async with gate:
                return await _read_one(session, cfg, url)

        try:
            return list(await asyncio.gather(*(one(u) for u in urls)))
        finally:
            await session.close()
