from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .config import settings as _settings

log = logging.getLogger("utirok")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
WORKER = SCRIPTS_DIR / "image_worker.py"
IMAGES_DIRNAME = "images"
DEFAULT_IMAGE_MODEL = "dreamshaper-8"

IMAGE_MODES: dict[str, str] = {
    "default": DEFAULT_IMAGE_MODEL,
    "dreamshaper": DEFAULT_IMAGE_MODEL,
    "realistic": "realistic-vision-v51",
    "anime": "anything-v5",
}

IMAGE_VERBS: tuple[str, ...] = (
    "нарисуй",
    "нарисуйте",
    "нарисуем",
    "нарисовать",
    "нарисовал",
    "нарисовала",
    "нарисовали",
    "изобрази",
    "изобразите",
    "изображение",
    "перерисуй",
    "пересоздай",
    "сгенерируй",
    "генерируй",
    "рисуй",
    "рисует",
    "рисунок",
    "draw",
    "artwork",
)


def image_lock() -> asyncio.Lock:
    global _IMAGE_LOCK
    if _IMAGE_LOCK is None:
        _IMAGE_LOCK = asyncio.Lock()
    return _IMAGE_LOCK


_IMAGE_LOCK: asyncio.Lock | None = None


def image_dir() -> Path:
    return _settings.data_dir / IMAGES_DIRNAME


def image_model_path(model: str | None = None) -> Path:
    key = (model or image_model_name()).split(":")[0].strip().lower()
    return image_dir() / key


def image_model_name(mode: str | None = None) -> str:
    key = (mode or "default").strip().lower()
    return IMAGE_MODES.get(key, DEFAULT_IMAGE_MODEL)


def available() -> bool:
    try:
        import diffusers
        import torch
    except Exception:
        return False
    return image_model_path(image_model_name()).is_dir()


def _compile_image_re() -> re.Pattern[str]:
    unique = sorted({v for v in IMAGE_VERBS if len(v) >= 2}, key=len, reverse=True)
    return re.compile(r"\b(?:%s)\b" % "|".join(re.escape(v) for v in unique), re.IGNORECASE)


_IMAGE_RE = _compile_image_re()


def wants_image(text: str | None) -> str | None:
    value = (text or "").strip()
    if not value:
        return None
    if not _IMAGE_RE.search(value):
        return None
    cleaned = value
    for verb in IMAGE_VERBS:
        cleaned = re.sub(r"(?i)\b" + re.escape(verb) + r"\b", " ", cleaned)
    prompt = re.sub(r"\s+", " ", cleaned).strip(" ,.;:!?«»\"'‘’()[]{}#*&_/\\-–—\n\r\t")
    return prompt or None


async def unload_ollama() -> None:
    url = _settings.ollama_url
    try:
        import aiohttp

        async with aiohttp.ClientSession() as session:
            async with session.get(url + "/api/ps") as response:
                if response.status != 200:
                    return
                data = await response.json()
            for model in data.get("models") or []:
                name = model.get("model") or model.get("name") or ""
                if not name:
                    continue
                try:
                    async with session.post(
                        url + "/api/generate",
                        json={"model": name, "keep_alive": 0},
                    ) as response:
                        await response.json()
                except Exception:
                    pass
    except Exception as exc:
        log.debug("ImageGen: не удалось выгрузить Ollama (%s)", exc)


async def generate_image(
    prompt: str,
    model: str = DEFAULT_IMAGE_MODEL,
    steps: int = 25,
    width: int = 512,
    height: int = 512,
    seed: int = -1,
    timeout: int = 900,
) -> dict:
    if not available():
        raise RuntimeError(
            f"Генерация картинок недоступна: нет модели {image_model_path(image_model_name())}"
        )
    async with image_lock():
        await unload_ollama()
        out_dir = image_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"img-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}.png"
        model_dir = str(image_model_path(model))
        cmd = [
            sys.executable,
            str(WORKER),
            "--prompt",
            prompt,
            "--out",
            str(target),
            "--steps",
            str(steps),
            "--width",
            str(width),
            "--height",
            str(height),
            "--seed",
            str(seed),
            "--model",
            image_model_name(model),
        ]
        log.info("ImageGen: генерация картинки %s (%s)", prompt, model_dir)
        target_str = str(target)
        result: dict = {"ok": False, "error": "не запускался"}
        try:
            proc = await asyncio.wait_for(
                asyncio.to_thread(
                    subprocess.run,
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                ),
                timeout=timeout + 120,
            )
            out = proc.stdout or ""
            result = {"ok": False, "error": proc.stderr or out}
            for line in reversed([ln.strip() for ln in out.splitlines() if ln.strip()]):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("ok"):
                        result = parsed
                        break
                except ValueError:
                    continue
            if not result.get("ok"):
                raise RuntimeError(str(result.get("error") or "worker не вернул успех"))
            path = Path(str(result.get("path") or target))
            return {
                "ok": True,
                "path": str(path),
                "prompt": prompt,
                "bytes": path.stat().st_size if path.exists() else 0,
            }
        except Exception as exc:
            log.exception("ImageGen: ошибка генерации")
            raise RuntimeError(f"генерация картинки не удалась: {exc}") from exc
        finally:
            if not result.get("ok"):
                try:
                    Path(target_str).unlink(missing_ok=True)
                except Exception:
                    pass
