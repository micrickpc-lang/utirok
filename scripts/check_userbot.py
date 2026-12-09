from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings


async def main() -> int:
    session = settings.userbot_session.with_suffix(".session")
    if not session.exists():
        print("NO_SESSION: сначала выполни scripts/userbot_login.py")
        return 1
    if not settings.tg_api_id or not settings.tg_api_hash:
        print("NO_CREDENTIALS: заполни TG_API_ID/TG_API_HASH в .env")
        return 1

    from telethon import TelegramClient

    client = TelegramClient(
        str(settings.userbot_session),
        settings.tg_api_id,
        settings.tg_api_hash,
        proxy=settings.tg_proxy_tuple,
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("NOT_AUTHORIZED: сессия есть, но вход не завершён")
            return 2
        me = await client.get_me()
        print(f"AUTHORIZED {me.first_name} @{me.username} id={me.id}")
        return 0
    finally:
        await client.disconnect()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
