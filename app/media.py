from __future__ import annotations

import logging
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, Message

from .config import settings
from .formatting import deletion_caption, deletion_plain

log = logging.getLogger(__name__)

_EXT = {
    "photo": ".jpg",
    "video": ".mp4",
    "video_note": ".mp4",
    "voice": ".ogg",
    "audio": ".mp3",
    "sticker": ".webp",
    "animation": ".mp4",
    "document": ".bin",
}


def describe(message: Message) -> dict:
    kind = message.content_type or "other"
    text = (message.text or message.caption or "").strip()
    file_id = file_name = mime = None
    size = 0

    if kind == "photo" and message.photo:
        f = message.photo[-1]
        file_id, size = f.file_id, f.file_size or 0
    elif kind == "video" and message.video:
        v = message.video
        file_id, file_name, mime, size = v.file_id, v.file_name, v.mime_type, v.file_size or 0
    elif kind == "video_note" and message.video_note:
        v = message.video_note
        file_id, size = v.file_id, v.file_size or 0
    elif kind == "voice" and message.voice:
        v = message.voice
        file_id, mime, size = v.file_id, v.mime_type, v.file_size or 0
    elif kind == "audio" and message.audio:
        a = message.audio
        file_id, file_name, mime, size = a.file_id, a.file_name, a.mime_type, a.file_size or 0
    elif kind == "document" and message.document:
        d = message.document
        file_id, file_name, mime, size = d.file_id, d.file_name, d.mime_type, d.file_size or 0
    elif kind == "sticker" and message.sticker:
        s = message.sticker
        file_id, size = s.file_id, s.file_size or 0
    elif kind == "animation" and message.animation:
        a = message.animation
        file_id, file_name, mime, size = a.file_id, a.file_name, a.mime_type, a.file_size or 0
    elif kind == "location" and message.location:
        loc = message.location
        text = text or f"Локация: {loc.latitude:.5f}, {loc.longitude:.5f}"
    elif kind == "contact" and message.contact:
        c = message.contact
        text = text or f"Контакт: {c.first_name or ''} {c.last_name or ''} · {c.phone_number or ''}"
    elif kind == "poll" and message.poll:
        text = text or f"Опрос: {message.poll.question}"
    elif kind == "dice" and message.dice:
        text = text or f"Кубик: {message.dice.value}"
    elif kind == "venue" and message.venue:
        text = text or f"Место: {message.venue.title} — {message.venue.address or ''}"

    return {
        "kind": kind,
        "text": text,
        "file_id": file_id,
        "file_name": file_name,
        "mime": mime,
        "size": size or 0,
    }


async def download(
    bot: Bot, owner_id: int, chat_id: int, message_id: int, info: dict,
    save: bool | None = None,
) -> str | None:
    file_id = info.get("file_id")
    if not file_id or not (settings.save_media if save is None else save):
        return None
    size = info.get("size") or 0
    if size and size > settings.max_media_mb * 1024 * 1024:
        log.info("Пропуск медиа: слишком большое (%s байт)", size)
        return None
    ext = Path(info.get("file_name") or "").suffix.lower()
    if not ext or len(ext) > 8:
        ext = _EXT.get(info.get("kind") or "", ".bin")
    dest = settings.media_dir / f"{int(owner_id)}_{chat_id}_{message_id}{ext}"
    try:
        await bot.download(file_id, destination=dest)
        return str(dest)
    except Exception:
        log.warning("Не удалось скачать медиа %s", file_id, exc_info=True)
        return None


def _ref(row: dict) -> FSInputFile | str | None:
    path = row.get("file_path")
    if path and Path(path).exists():
        return FSInputFile(path)
    return row.get("file_id")


async def _send_media(bot: Bot, chat_id: int, kind: str, ref, caption: str) -> bool:
    cap = caption[:1024]
    if kind == "photo":
        await bot.send_photo(chat_id=chat_id, photo=ref, caption=cap)
    elif kind == "video":
        await bot.send_video(chat_id=chat_id, video=ref, caption=cap)
    elif kind == "animation":
        await bot.send_animation(chat_id=chat_id, animation=ref, caption=cap)
    elif kind == "voice":
        await bot.send_voice(chat_id=chat_id, voice=ref, caption=cap)
    elif kind == "audio":
        await bot.send_audio(chat_id=chat_id, audio=ref, caption=cap)
    elif kind == "document":
        await bot.send_document(chat_id=chat_id, document=ref, caption=cap)
    elif kind == "video_note":
        await bot.send_video_note(chat_id=chat_id, video_note=ref)
        await bot.send_message(chat_id=chat_id, text=cap)
    elif kind == "sticker":
        await bot.send_sticker(chat_id=chat_id, sticker=ref)
        await bot.send_message(chat_id=chat_id, text=cap)
    else:
        return False
    return True


async def send_deleted(bot: Bot, chat_id: int, row: dict, deleted_at: int) -> bool:
    caption = deletion_caption(row, deleted_at, 1024)
    kind = row.get("kind") or "other"
    ref = _ref(row)
    if ref is not None:
        try:
            if await _send_media(bot, chat_id, kind, ref, caption):
                return True
        except Exception:
            log.warning("Медиа не отправилось (%s), пробую по file_id", kind, exc_info=True)
            if isinstance(ref, FSInputFile) and row.get("file_id"):
                try:
                    if await _send_media(bot, chat_id, kind, row["file_id"], caption):
                        return True
                except Exception:
                    log.warning("Повторная отправка не удалась", exc_info=True)
    try:
        await bot.send_message(chat_id=chat_id, text=deletion_plain(row, deleted_at))
        return True
    except Exception:
        log.exception("Не удалось отправить уведомление")
        return False
