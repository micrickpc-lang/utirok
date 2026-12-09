from __future__ import annotations

import asyncio
import logging

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import TelegramMethod
from aiogram.types import TelegramObject

log = logging.getLogger(__name__)

RETRY_MARKERS = (
    "cannot connect",
    "clientconnector",
    "connect call failed",
    "server disconnected",
    "server closed the connection",
    "connection reset",
    "connection aborted",
    "temporary failure in name resolution",
    "name or service not known",
    "getaddrinfo failed",
)


class ResilientSession(AiohttpSession):
    def __init__(self, proxy=None, attempts: int = 3, **kwargs) -> None:
        super().__init__(proxy=proxy, **kwargs)
        self._attempts = max(1, attempts)
        self._connector_init["ttl_dns_cache"] = 60
        self._connector_init["use_dns_cache"] = True

    async def make_request(
        self,
        bot,
        method: TelegramMethod[TelegramObject],
        timeout: int | None = None,
    ):
        last: TelegramNetworkError | None = None
        for attempt in range(self._attempts):
            try:
                return await super().make_request(bot, method, timeout)
            except TelegramNetworkError as exc:
                text = str(exc).lower()
                if attempt + 1 >= self._attempts or not any(
                    marker in text for marker in RETRY_MARKERS
                ):
                    raise
                last = exc
                log.warning(
                    "Сеть недоступна (%s), повтор %s/%s",
                    type(exc).__name__, attempt + 1, self._attempts - 1,
                )
                await asyncio.sleep(0.8 * (attempt + 1))
        if last is not None:
            raise last
