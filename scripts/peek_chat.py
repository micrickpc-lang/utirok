from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings


async def main() -> int:
    if len(sys.argv) < 2:
        print("usage: peek_chat.py <chat_id> [limit]")
        return 2
    chat_id = int(sys.argv[1])
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 10

    from telethon import TelegramClient

    client = TelegramClient(
        str(settings.userbot_session),
        settings.tg_api_id,
        settings.tg_api_hash,
        proxy=settings.tg_proxy_tuple,
    )
    await client.connect()
    try:
        async for message in client.iter_messages(chat_id, limit=limit):
            text = (message.message or "").replace("\n", " ")[:100]
            stamp = message.date.strftime("%d.%m %H:%M:%S") if message.date else "?"
            print(f"{message.id} | out={message.out} | from={message.sender_id} | {stamp} | {text}")
    finally:
        await client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
