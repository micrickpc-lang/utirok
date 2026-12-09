from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import random
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from PIL import Image, ImageOps

log = logging.getLogger(__name__)

OPENVERSE_URL = "https://api.openverse.org/v1/images/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "Utirok/1.0 (https://github.com/micrickpc-lang/utirok)"
BROWSER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
CURL = shutil.which("curl.exe") or shutil.which("curl")
LICENSES = "cc0,pdm,by,by-sa"
MAX_BYTES = 18 * 1024 * 1024
MIN_BYTES = 12 * 1024
TIMEOUT = aiohttp.ClientTimeout(total=40, sock_connect=15)

Image.MAX_IMAGE_PIXELS = 90_000_000
_OPENVERSE_BLOCKED_UNTIL = 0.0


@dataclass(slots=True)
class WebImage:
    path: Path
    title: str
    creator: str
    license: str
    source: str
    query: str

    @property
    def credit(self) -> str:
        author = self.creator or "неизвестный автор"
        return f"{self.title or self.query} — {author}, {self.license} — {self.source}"


def _clean(value) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _license_label(item: dict) -> str:
    key = _clean(item.get("license")).lower()
    version = _clean(item.get("license_version"))
    if key in {"cc0", "pdm"}:
        return "CC0" if key == "cc0" else "Public Domain"
    label = "CC " + key.upper().replace("-", " ")
    return f"{label} {version}".strip()


def _wide_ok(width: int, height: int, wide: bool) -> bool:
    if width < 720 or height < 420:
        return False
    return width / max(height, 1) >= 1.25 if wide else True


def _normalize_meta(item: dict, wide: bool) -> dict | None:
    url = _clean(item.get("url"))
    width = int(item.get("width") or 0)
    height = int(item.get("height") or 0)
    if not url.lower().startswith(("http://", "https://")):
        return None
    if not _wide_ok(width, height, wide):
        return None
    return {
        "url": url,
        "width": width,
        "height": height,
        "title": _clean(item.get("title"))[:120],
        "creator": _clean(item.get("creator"))[:120],
        "license": _clean(item.get("license"))[:60],
        "source": _clean(item.get("source") or url)[:300],
    }


async def _openverse_json(params: dict) -> dict | None:
    global _OPENVERSE_BLOCKED_UNTIL
    if time.time() < _OPENVERSE_BLOCKED_UNTIL:
        return None
    if not CURL:
        return None
    url = OPENVERSE_URL + "?" + urlencode(params)
    cmd = [
        CURL,
        "-sS",
        "-f",
        "-L",
        "--max-time",
        "35",
        "-A",
        BROWSER_AGENT,
        "-H",
        "Accept: application/json",
        url,
    ]
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
        )
    except Exception:
        _OPENVERSE_BLOCKED_UNTIL = time.time() + 300
        return None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        _OPENVERSE_BLOCKED_UNTIL = time.time() + 300
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        _OPENVERSE_BLOCKED_UNTIL = time.time() + 300
        return None
    return data if isinstance(data, dict) else None


async def _search_openverse(session: aiohttp.ClientSession, query: str, limit: int, wide: bool) -> list[dict]:
    params = {
        "q": query,
        "page_size": max(8, min(20, limit * 2)),
        "license": LICENSES,
        "mature": "false",
    }
    if wide:
        params["aspect_ratio"] = "wide"
        params["size"] = "large"
    data = await _openverse_json(params)
    if data is None:
        return []
    metas = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        meta = _normalize_meta(
            {
                "url": item.get("url"),
                "width": item.get("width"),
                "height": item.get("height"),
                "title": item.get("title"),
                "creator": item.get("creator"),
                "license": _license_label(item),
                "source": item.get("foreign_landing_url") or item.get("url"),
            },
            wide,
        )
        if meta:
            metas.append(meta)
    metas.sort(key=lambda item: item["width"], reverse=True)
    random.shuffle(metas[:6])
    return metas


async def _search_commons(session: aiohttp.ClientSession, query: str, limit: int, wide: bool) -> list[dict]:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": "6",
        "gsrlimit": str(max(10, limit * 2)),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "1600",
    }
    try:
        async with session.get(COMMONS_URL, params=params, timeout=TIMEOUT) as resp:
            if resp.status != 200:
                return []
            data = await resp.json(content_type=None)
    except Exception:
        return []
    pages = (data.get("query") or {}).get("pages") or {}
    metas = []
    for page in pages.values():
        if not isinstance(page, dict):
            continue
        info = (page.get("imageinfo") or [{}])[0]
        mime = _clean(info.get("mime")).lower()
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        meta = _normalize_meta(
            {
                "url": info.get("thumburl") or info.get("url"),
                "width": info.get("thumbwidth") or info.get("width"),
                "height": info.get("thumbheight") or info.get("height"),
                "title": re.sub(r"^File:", "", _clean(page.get("title"))),
                "creator": (info.get("extmetadata") or {}).get("Artist", {}).get("value"),
                "license": (info.get("extmetadata") or {}).get("LicenseShortName", {}).get("value"),
                "source": info.get("descriptionurl") or info.get("url"),
            },
            wide,
        )
        if meta:
            metas.append(meta)
    random.shuffle(metas)
    return metas


async def _search(session: aiohttp.ClientSession, query: str, limit: int, wide: bool) -> list[dict]:
    metas = await _search_openverse(session, query, limit, wide)
    if metas:
        return metas
    return await _search_commons(session, query, limit, wide)


def _pick(metas: list[dict]) -> dict | None:
    return random.choice(metas[:5]) if metas else None


async def _read(session: aiohttp.ClientSession, url: str) -> bytes | None:
    async with session.get(url, timeout=TIMEOUT, allow_redirects=True) as resp:
        if resp.status != 200:
            return None
        kind = (resp.headers.get("Content-Type") or "").lower()
        if kind and not kind.startswith("image/"):
            return None
        buf = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            buf.extend(chunk)
            if len(buf) > MAX_BYTES:
                return None
        return bytes(buf) if len(buf) >= MIN_BYTES else None


def _prepare(raw: bytes, dest: Path, crop: tuple[int, int] | None) -> bool:
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            if img.width < 640 or img.height < 360:
                return False
            image = img.convert("RGB")
        if crop:
            image = ImageOps.fit(image, crop, method=Image.Resampling.LANCZOS)
        elif max(image.size) > 1800:
            image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        dest.parent.mkdir(parents=True, exist_ok=True)
        image.save(dest, "JPEG", quality=88, optimize=True, progressive=True)
        return dest.stat().st_size > MIN_BYTES
    except Exception:
        return False


async def fetch(
    query: str,
    dest: Path,
    *,
    session: aiohttp.ClientSession,
    crop: tuple[int, int] | None = None,
    wide: bool = False,
    limit: int = 8,
) -> WebImage | None:
    query = _clean(query)
    if not query:
        return None
    try:
        metas = await _search(session, query, limit, wide)
    except Exception as exc:
        log.debug("WebImages: ошибка поиска %r (%s)", query, exc)
        return None
    tried: set[str] = set()
    while metas:
        item = _pick(metas)
        if item is None:
            break
        url = item["url"]
        if not url or url in tried:
            metas = [m for m in metas if m["url"] != url]
            continue
        tried.add(url)
        try:
            raw = await _read(session, url)
        except Exception:
            raw = None
        if raw and _prepare(raw, dest, crop):
            return WebImage(
                path=dest,
                title=item["title"] or query,
                creator=item["creator"],
                license=item["license"] or "свободная лицензия",
                source=item["source"] or url,
                query=query,
            )
        metas = [m for m in metas if m["url"] != url]
    return None


async def fetch_many(
    queries: list[str],
    folder: Path,
    *,
    crop: tuple[int, int] | None = None,
    prefix: str = "img",
    wide: bool = False,
    concurrency: int = 2,
) -> list[WebImage | None]:
    folder.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(max(1, concurrency))
    headers = {"User-Agent": USER_AGENT, "Accept": "image/*,*/*"}
    results: list[WebImage | None] = [None] * len(queries)
    async with aiohttp.ClientSession(headers=headers) as session:
        async def run(index: int, query: str) -> None:
            async with semaphore:
                results[index] = await fetch(
                    query,
                    folder / f"{prefix}-{index + 1}.jpg",
                    session=session,
                    crop=crop,
                    wide=wide,
                )
                await asyncio.sleep(0.2)
        await asyncio.gather(*(run(i, q) for i, q in enumerate(queries)))
    return results


async def one(query: str, folder: Path, *, crop=None, wide: bool = False, prefix: str = "img") -> WebImage | None:
    result = await fetch_many([query], folder, crop=crop, wide=wide, prefix=prefix)
    return result[0] if result else None


def credits_html(images: list[WebImage]) -> str:
    rows = []
    seen = set()
    for image in images:
        if image is None or image.source in seen:
            continue
        seen.add(image.source)
        rows.append(
            "<li><a href=\"{url}\" target=\"_blank\" rel=\"noopener\">{title}</a>"
            " — {author} · {license}</li>".format(
                url=html.escape(image.source, quote=True),
                title=html.escape(image.title or image.query),
                author=html.escape(image.creator or "неизвестный автор"),
                license=html.escape(image.license),
            )
        )
    return "<ul class=\"credits\">" + "".join(rows) + "</ul>"
