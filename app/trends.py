from __future__ import annotations

import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime

from . import websearch
from .websearch import _curl

log = logging.getLogger(__name__)

TOPIC_RE = re.compile(
    r"(?iu)\b(мем\w*|тренд\w*|тикток\w*|tiktok\w*|вирусн\w*|виральн\w*|"
    r"рекомендац\w*|лайфхак\w*|челлендж\w*|смешн\w*|забавн\w*|хайп\w*)\b"
)

SLUG_RE = re.compile(r'href="(/memes/[a-z0-9\-]+)"')
SCRIPT_KEY = "__UNIVERSAL_DATA_FOR_REHYDRATION__"


def wants_trends(text: str) -> bool:
    return bool(TOPIC_RE.search(text or ""))


def _google_trends(text: str) -> list[str]:
    if not text:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    out: list[str] = []
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        if title:
            out.append(title)
        if len(out) >= 12:
            break
    return out


def _scope(text: str) -> dict:
    index = text.find(SCRIPT_KEY) if text else -1
    if index < 0:
        return {}
    start = text.find(">", index)
    end = text.find("</script>", start)
    if start < 0 or end < 0:
        return {}
    try:
        data = json.loads(text[start + 1:end])
    except ValueError:
        return {}
    scope = data.get("__DEFAULT_SCOPE__")
    return scope if isinstance(scope, dict) else {}


def _plays(value) -> str:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return ""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f} млн просмотров"
    if count >= 1_000:
        return f"{count / 1_000:.0f} тыс. просмотров"
    return f"{count} просмотров"


async def _google(geo: str) -> list[str]:
    text = await _curl(f"https://trends.google.com/trending/rss?geo={geo}", timeout=15)
    return _google_trends(text or "")


async def _tiktok() -> list[dict]:
    text = await _curl("https://www.tiktok.com/trending", timeout=18)
    if not text:
        return []
    scope = _scope(text)
    video = scope.get("webapp.foryou.video")
    items = video.get("itemList") if isinstance(video, dict) else None
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        desc = (item.get("desc") or "").strip()
        if not desc:
            continue
        author = ((item.get("author") or {}).get("uniqueId")) or ""
        plays = _plays((item.get("stats") or {}).get("playCount"))
        stamp = item.get("createTime")
        when = ""
        try:
            when = datetime.fromtimestamp(int(stamp)).strftime("%d.%m.%Y")
        except (TypeError, ValueError, OSError):
            pass
        line = f"@{author}: {desc}" if author else desc
        if plays:
            line += f" ({plays}"
            line += f", {when})" if when else ")"
        elif when:
            line += f" ({when})"
        out.append({"text": line, "url": f"https://www.tiktok.com/@{author.lstrip('@')}" if author else "https://www.tiktok.com/trending"})
        if len(out) >= 6:
            break
    return out


async def _kym() -> list[str]:
    text = await _curl("https://knowyourmeme.com/memes/popular", timeout=18)
    if not text:
        return []
    out: list[str] = []
    for link in SLUG_RE.findall(text):
        if "page" in link:
            continue
        name = link.rsplit("/", 1)[-1].replace("-", " ").strip()
        if name and name not in out:
            out.append(name)
        if len(out) >= 12:
            break
    return out


async def context() -> tuple[str, list[dict]]:
    ru, us, tiktok, memes, news = await asyncio.gather(
        _google("RU"),
        _google("US"),
        _tiktok(),
        _kym(),
        websearch.search("вирусные мемы и тренды тикток сегодня", 4),
    )
    blocks: list[str] = []
    sources: list[dict] = [
        {"title": "Trending now", "url": "https://www.tiktok.com/trending", "snippet": ""},
        {"title": "Popular memes", "url": "https://knowyourmeme.com/memes/popular", "snippet": ""},
    ]
    if ru:
        blocks.append("Тренды поиска Google в России:\n" + ", ".join(ru))
    if us:
        blocks.append("Тренды поиска Google в США:\n" + ", ".join(us))
    if tiktok:
        lines = "\n".join(f"- {entry['text']}" for entry in tiktok)
        blocks.append(f"Трендовые ролики TikTok:\n{lines}")
        sources.extend({"title": entry["text"][:80], "url": entry["url"], "snippet": ""} for entry in tiktok)
    if memes:
        blocks.append("Популярные мемы (KnowYourMeme):\n" + ", ".join(memes))
    for item in news:
        blocks.append(f"Новости: {item['title']}\n{item['url']}\n{item['snippet']}")
    sources.extend(news)
    return "\n\n".join(blocks), sources
