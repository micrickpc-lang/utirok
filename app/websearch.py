from __future__ import annotations

import asyncio
import html
import logging
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

log = logging.getLogger(__name__)

CURL = shutil.which("curl.exe") or shutil.which("curl")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
TIMEOUT = 20
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
SCRIPT_RE = re.compile(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", re.S | re.I)


async def _curl(url: str, *, timeout: int = TIMEOUT) -> str | None:
    if not CURL:
        return None
    cmd = [
        CURL, "-sS", "-L", "--max-time", str(timeout), "-A", UA,
        "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-H", "Accept-Language: ru-RU,ru;q=0.9,en;q=0.8",
        url,
    ]
    try:
        proc = await asyncio.to_thread(
            subprocess.run, cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout + 8,
        )
    except Exception as exc:
        log.debug("WebSearch: %s (%s)", url[:80], exc)
        return None
    out = proc.stdout or ""
    return out if proc.returncode == 0 and out.strip() else None


def _clean(fragment: str) -> str:
    text = SCRIPT_RE.sub(" ", fragment)
    text = TAG_RE.sub(" ", text)
    return SPACE_RE.sub(" ", html.unescape(text)).strip()


def _item(title: str, url: str, snippet: str) -> dict | None:
    title = _clean(title)[:160]
    url = (url or "").strip()
    snippet = _clean(snippet)[:400]
    if not title or not url.startswith(("http://", "https://")):
        return None
    return {"title": title, "url": url, "snippet": snippet}


def _rss(text: str, limit: int) -> list[dict]:
    out: list[dict] = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return out
    for node in root.iter("item"):
        item = _item(
            node.findtext("title") or "",
            node.findtext("link") or "",
            node.findtext("description") or "",
        )
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _ddg(text: str, limit: int) -> list[dict]:
    links = re.findall(
        r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', text, re.S | re.I
    )
    snippets = re.findall(
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', text, re.S | re.I
    )
    out: list[dict] = []
    for index, (href, title) in enumerate(links):
        url = href
        if "uddg=" in href:
            query = parse_qs(urlparse(href).query)
            url = unquote((query.get("uddg") or [href])[0])
        snippet = snippets[index] if index < len(snippets) else ""
        item = _item(title, url, snippet)
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _mojeek(text: str, limit: int) -> list[dict]:
    blocks = re.findall(
        r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>(.*?)(?=<li|</ul)', text, re.S | re.I
    )
    out: list[dict] = []
    for href, title, tail in blocks:
        if "mojeek.com" in href:
            continue
        item = _item(title, href, tail[:600])
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _tokens(query: str) -> list[str]:
    return [t for t in re.split(r"[^\w]+", query.lower(), flags=re.UNICODE) if len(t) >= 3]


def _score(item: dict, tokens: list[str]) -> int:
    blob = f"{item['title']} {item['snippet']}".lower()
    return sum(1 for token in tokens if token in blob)


async def _fetch(url: str, parser, limit: int) -> list[dict]:
    text = await _curl(url, timeout=18)
    if not text:
        return []
    try:
        return parser(text, limit)
    except Exception as exc:
        log.debug("WebSearch: разбор не удался (%s)", exc)
        return []


async def search(query: str, limit: int = 5) -> list[dict]:
    query = (query or "").strip()
    if not query:
        return []
    limit = max(1, min(10, limit))
    encoded = quote_plus(query)
    engines = (
        (f"https://www.bing.com/news/search?q={encoded}&format=rss", _rss),
        (f"https://news.google.com/rss/search?q={encoded}&hl=ru&gl=RU&ceid=RU:ru", _rss),
        (f"https://www.bing.com/search?q={encoded}&format=rss&count=8", _rss),
        (f"https://html.duckduckgo.com/html/?q={encoded}", _ddg),
        (f"https://www.mojeek.com/search?q={encoded}", _mojeek),
    )
    tokens = _tokens(query)
    packs = await asyncio.gather(
        *(_fetch(url, parser, limit + 5) for url, parser in engines)
    )
    merged: list[dict] = []
    seen: set[str] = set()
    for found in packs:
        for item in found:
            key = item["url"].split("#", 1)[0].rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            bonus = 0.0 if "news.google.com" in item["url"] else 0.5
            item["score"] = _score(item, tokens) + bonus
            merged.append(item)
    if not merged:
        return []
    need = 2 if len(tokens) >= 3 else 1
    scored = [item for item in merged if item["score"] >= need]
    if not scored:
        return []
    scored.sort(
        key=lambda item: (item["score"], "news.google.com" not in item["url"]),
        reverse=True,
    )
    return [{k: v for k, v in item.items() if k != "score"} for item in scored[:limit]]


async def read_page(url: str, limit: int = 3500) -> str:
    text = await _curl(url, timeout=18)
    if not text:
        return ""
    body = text
    match = re.search(r"<body[^>]*>(.*)</body>", text, re.S | re.I)
    if match:
        body = match.group(1)
    cleaned = _clean(body)
    return cleaned[:limit]


def build_context(results: list[dict]) -> str:
    lines = []
    for index, item in enumerate(results, 1):
        lines.append(f"[{index}] {item['title']}\n{item['url']}\n{item['snippet']}".strip())
    return "\n\n".join(lines)


def sources_line(results: list[dict]) -> str:
    if not results:
        return ""
    parts = [f"{index}. {item['title']} — {item['url']}" for index, item in enumerate(results, 1)]
    return "Источники:\n" + "\n".join(parts)
