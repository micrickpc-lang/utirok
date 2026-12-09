from __future__ import annotations

import asyncio
import json
import logging
import re

import aiohttp

from .config import settings

log = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think(?:ing)?>.*?(?:</think(?:ing)?>|$)", re.S | re.I)
_JUNK = ("<|im_start|>", "<|im_end|>", "<|endoftext|>", "<|start_header_id|>", "<|end_header_id|>")


class LLMError(RuntimeError):
    pass


def clean(text: str | None) -> str:
    value = _THINK_RE.sub("", text or "")
    for junk in _JUNK:
        value = value.replace(junk, "")
    value = value.strip()
    if value.startswith("```") and value.endswith("```"):
        value = value.strip("`").strip()
    return value


class LLMClient:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=settings.llm_timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def models(self) -> list[str]:
        session = await self._http()
        async with session.get(f"{settings.ollama_url}/api/tags") as resp:
            body = await resp.text()
            if resp.status != 200:
                raise LLMError(f"ollama /api/tags -> {resp.status}: {body[:200]}")
        data = json.loads(body)
        return [m.get("name", "") for m in data.get("models", [])]

    async def is_ready(self) -> bool:
        try:
            names = await self.models()
        except Exception as exc:
            log.warning("Модель недоступна: %s", exc)
            return False
        wanted = settings.llm_model.split(":")[0]
        return any(name.split(":")[0] == wanted for name in names)

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.6,
        max_tokens: int = 600,
        num_ctx: int | None = None,
        model: str | None = None,
        repeat_penalty: float = 1.05,
    ) -> str:
        content, _reason = await self.chat_meta(
            messages, temperature, max_tokens, num_ctx, model, repeat_penalty
        )
        return content

    async def chat_meta(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.6,
        max_tokens: int = 600,
        num_ctx: int | None = None,
        model: str | None = None,
        repeat_penalty: float = 1.05,
    ) -> tuple[str, str]:
        wanted = model or settings.llm_model
        try:
            return await self._chat_once(
                messages, temperature, max_tokens, num_ctx, wanted, repeat_penalty
            )
        except LLMError as exc:
            if wanted != settings.llm_model and "404" in str(exc):
                log.warning("Модель %s не найдена, использую %s", wanted, settings.llm_model)
                return await self._chat_once(
                    messages, temperature, max_tokens, num_ctx,
                    settings.llm_model, repeat_penalty,
                )
            raise

    async def _chat_once(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        num_ctx: int | None,
        model: str,
        repeat_penalty: float,
    ) -> tuple[str, str]:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "think": False,
            "options": {
                "temperature": temperature,
                "top_p": 0.9,
                "repeat_penalty": repeat_penalty,
                "num_ctx": num_ctx or settings.llm_num_ctx,
                "num_predict": max_tokens if max_tokens > 0 else -1,
            },
        }
        session = await self._http()
        async with self._lock:
            try:
                async with session.post(
                    f"{settings.ollama_url}/api/chat", json=payload
                ) as resp:
                    body = await resp.text()
                    if resp.status != 200:
                        raise LLMError(f"ollama /api/chat -> {resp.status}: {body[:300]}")
            except asyncio.TimeoutError as exc:
                raise LLMError("модель не ответила вовремя") from exc
            except aiohttp.ClientError as exc:
                raise LLMError(f"Ollama недоступна: {exc}") from exc
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise LLMError("некорректный ответ Ollama") from exc
        content = (data.get("message") or {}).get("content") or ""
        if not clean(content):
            content = (data.get("message") or {}).get("thinking") or ""
        if not clean(content):
            raise LLMError("модель вернула пустой ответ")
        reason = (data.get("done_reason") or "").lower()
        if not reason:
            reason = "stop" if data.get("done") else ""
        return clean(content), reason


llm = LLMClient()
