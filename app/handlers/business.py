from __future__ import annotations

import logging
import time

from aiogram import Bot, Router
from aiogram.types import BusinessConnection, BusinessMessagesDeleted, Message

from .. import accounts, db, disc, imagegen
from ..archive import chat_title, remember
from ..config import settings
from ..keyboards import main_menu
from ..llm import LLMError
from ..media import send_deleted
from ..userbot import userbot
from .common import admin_id
from .files import generate_and_send_image, send_generated, wants as file_wants

log = logging.getLogger(__name__)
router = Router(name="business")

MAX_ALERTS = 10
ROW_FIELDS = (
    "owner_id", "chat_id", "message_id", "conn_id", "chat_title", "chat_type",
    "sender_id", "sender_name", "sender_username", "ts", "kind",
    "text", "file_id", "file_path", "file_name", "mime", "extra",
)


@router.business_connection()
async def on_connection(event: BusinessConnection, bot: Bot) -> None:
    if not event.is_enabled:
        owner = accounts.unlink(event.id)
        log.info("Business connection отключён: %s", event.id)
        if owner:
            chat_id = accounts.notify_chat(owner) or owner
            try:
                await bot.send_message(
                    chat_id,
                    "Business отключён. Архив и автоответы остановлены. "
                    "Подключить снова: /connect.",
                )
            except Exception:
                log.debug("Не смог сообщить об отключении Business", exc_info=True)
        return

    conn = accounts.link(event)
    owner = int(conn["user_id"])
    log.info("Business connection включён: %s (owner %s)", event.id, owner)

    name = accounts.display_name(owner)
    try:
        await bot.send_message(
            event.user_chat_id,
            f"Business подключён.\nАккаунт: {name}.\n\n"
            "Сообщения из личных чатов сохраняются. Удалённые приходят сюда.\n"
            "Автоответы: кнопка «Автоответы».",
            reply_markup=main_menu(),
        )
    except Exception:
        log.warning("Не смог написать владельцу при подключении", exc_info=True)


async def _handle_disc(message: Message, bot: Bot, conn: dict) -> None:
    owner = int(conn["user_id"])
    chat_id = message.chat.id
    title = chat_title(message.chat)
    text = (message.text or "").strip()
    from_owner = bool(message.from_user and message.from_user.id == owner)

    if from_owner:
        return
    if not disc.available() or not text or text.startswith("/"):
        return
    if not disc.enabled(owner, chat_id):
        return
    if userbot.ready and owner == admin_id():
        return

    name = (message.from_user.full_name if message.from_user else None) or "собеседник"
    disc.note(owner, chat_id, name, text)
    connection_id = message.business_connection_id or conn["connection_id"]

    image_prompt = imagegen.wants_image(text)
    if image_prompt:
        lock = disc.lock(owner, chat_id)
        if lock.locked():
            return
        async with lock:
            disc.mark_sent(owner, chat_id)
            if await generate_and_send_image(
                bot, chat_id, image_prompt, caption=image_prompt[:180]
            ):
                disc.note(owner, chat_id, "я", f"[файл картинка] {image_prompt[:60]}", mine=True)
        return

    request = file_wants(text)
    if request:
        lock = disc.lock(owner, chat_id)
        if lock.locked():
            return
        async with lock:
            disc.mark_sent(owner, chat_id)
            fmt, prompt = request
            if await send_generated(
                bot,
                chat_id,
                prompt,
                fmt,
                business_connection_id=connection_id,
            ):
                disc.note(owner, chat_id, "я", f"[файл {fmt}]", mine=True)
        return

    lock = disc.lock(owner, chat_id)
    if lock.locked() or not disc.can_reply(owner, chat_id):
        return

    async with lock:
        disc.mark_sent(owner, chat_id)
        try:
            await bot.send_chat_action(
                chat_id, "typing", business_connection_id=connection_id
            )
        except Exception:
            log.debug("Disc: не удалось показать typing", exc_info=True)
        try:
            answer = await disc.generate(
                owner, chat_id, title, text, accounts.persona(owner)
            )
        except LLMError as exc:
            log.warning("Disc: модель недоступна: %s", exc)
            return
        if not answer:
            return
        disc.note(owner, chat_id, "я", answer, mine=True)

        for chunk, parse_mode in disc.answer_parts(answer):
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    business_connection_id=connection_id,
                    parse_mode=parse_mode,
                )
            except Exception:
                log.exception("Disc: не удалось отправить ответ в личный чат")
                break


def _is_service_chat(bot: Bot, chat, user=None) -> bool:
    if getattr(chat, "id", None) == bot.id:
        return True
    username = (getattr(chat, "username", None) or "").lower()
    if username.endswith("bot"):
        return True
    return bool(user is not None and getattr(user, "is_bot", False))


def _resolve(event_connection_id: str | None) -> dict | None:
    return accounts.connection(event_connection_id)


@router.business_message()
async def on_business_message(message: Message, bot: Bot) -> None:
    conn = _resolve(message.business_connection_id)
    if not conn:
        log.warning("Business-сообщение без подключения: chat=%s", message.chat.id)
        return
    if _is_service_chat(bot, message.chat, message.from_user):
        return
    owner = int(conn["user_id"])
    if message.chat.id == (conn.get("user_chat_id") or owner):
        return

    try:
        await remember(
            bot, message, owner,
            accounts.flag(owner, "media", settings.save_media),
        )
    except Exception:
        log.exception("Не удалось сохранить сообщение в архив")
    try:
        await _handle_disc(message, bot, conn)
    except Exception:
        log.exception("Ошибка в disc-режиме бизнес-чата")


@router.edited_business_message()
async def on_edited_business_message(message: Message, bot: Bot) -> None:
    conn = _resolve(message.business_connection_id)
    if conn and _is_service_chat(bot, message.chat, message.from_user):
        return
    owner = int(conn["user_id"]) if conn else admin_id()
    try:
        await remember(
            bot, message, owner,
            accounts.flag(owner, "media", settings.save_media) if owner else settings.save_media,
        )
    except Exception:
        log.exception("Не удалось обновить отредактированное сообщение")


@router.deleted_business_messages()
async def on_deleted(event: BusinessMessagesDeleted, bot: Bot) -> None:
    if _is_service_chat(bot, event.chat):
        return
    now = int(time.time())
    conn = accounts.connection(event.business_connection_id)
    owner = int(conn["user_id"]) if conn else admin_id()
    target = (
        int(conn["user_chat_id"]) if conn and conn.get("user_chat_id") else owner
    )
    notify = (
        accounts.flag(owner, "notify", settings.notify_on_delete)
        if owner else db.flag("notify", settings.notify_on_delete)
    )
    ids = list(event.message_ids)

    sent = 0
    for message_id in ids[:MAX_ALERTS]:
        cached = db.get_message(owner, event.chat.id, message_id)
        if cached:
            row = {key: cached.get(key) for key in ROW_FIELDS}
        else:
            row = {
                "owner_id": owner,
                "chat_id": event.chat.id,
                "message_id": message_id,
                "conn_id": event.business_connection_id,
                "chat_title": chat_title(event.chat),
                "chat_type": event.chat.type,
                "sender_id": None,
                "sender_name": "Неизвестный",
                "sender_username": None,
                "ts": 0,
                "kind": "other",
                "text": "Текст недоступен: бот не видел это сообщение.",
                "file_id": None,
                "file_path": None,
                "file_name": None,
                "mime": None,
                "extra": None,
            }

        row["owner_id"] = owner
        row["deleted_at"] = now
        row["notified"] = 0
        if not db.add_deletion(row):
            continue

        if cached and cached.get("sender_id") == owner:
            db.mark_notified(owner, row["chat_id"], row["message_id"])
            continue

        if notify and target and event.chat.id != target:
            if await send_deleted(bot, target, row, now):
                db.mark_notified(owner, row["chat_id"], row["message_id"])
                sent += 1

    rest = len(ids) - MAX_ALERTS
    if rest > 0 and sent and target:
        try:
            await bot.send_message(
                target, f"Ещё удалённых сообщений: {rest}."
            )
        except Exception:
            pass
