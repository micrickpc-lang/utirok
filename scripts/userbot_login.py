from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings


async def main() -> None:
    if not settings.tg_api_id or not settings.tg_api_hash:
        print("Укажи TG_API_ID и TG_API_HASH в .env (получить: https://my.telegram.org/apps)")
        return
    try:
        from telethon import TelegramClient
    except ImportError:
        print(r"Установи telethon: .venv\Scripts\python -m pip install telethon")
        return

    settings.ensure_dirs()
    client = TelegramClient(
        str(settings.userbot_session),
        settings.tg_api_id,
        settings.tg_api_hash,
        proxy=settings.tg_proxy_tuple,
    )
    await client.start()
    me = await client.get_me()
    await client.disconnect()
    print(f"Готово: {me.first_name} (@{me.username}, id {me.id})")
    print("Теперь в .env: GROUP_AS_OWNER=true (ответы в группах от твоего имени)")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nОтменено.")
