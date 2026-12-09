from __future__ import annotations

from aiogram import Bot
from aiogram.types import Message

from . import db
from .media import describe, download


def chat_title(chat) -> str:
    if chat.title:
        return chat.title
    name = " ".join(p for p in (chat.first_name, chat.last_name) if p)
    if name:
        return name
    if chat.username:
        return f"@{chat.username}"
    return str(chat.id)


async def remember(bot: Bot, message: Message, owner_id: int, save_media: bool | None = None) -> dict:
    info = describe(message)
    chat = message.chat
    sender = message.from_user
    title = chat_title(chat)
    path = await download(
        bot, owner_id, chat.id, message.message_id, info, save_media
    )
    ts = int(message.date.timestamp()) if message.date else 0

    data = {
        "owner_id": int(owner_id),
        "chat_id": chat.id,
        "message_id": message.message_id,
        "conn_id": message.business_connection_id,
        "chat_title": title,
        "chat_type": chat.type,
        "sender_id": sender.id if sender else None,
        "sender_name": (sender.full_name if sender else None) or title,
        "sender_username": sender.username if sender else None,
        "ts": ts,
        "kind": info["kind"],
        "text": info["text"],
        "file_id": info["file_id"],
        "file_path": path,
        "file_name": info["file_name"],
        "mime": info["mime"],
        "extra": None,
    }
    db.upsert_chat(owner_id, chat.id, title, chat.type, chat.username, ts)
    db.save_message(data)
    return data
