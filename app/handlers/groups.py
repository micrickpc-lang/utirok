from __future__ import annotations

import logging
import re
from collections import deque

from aiogram import Bot, F, Router
from aiogram.types import ChatMemberUpdated, FSInputFile, Message

from .. import accounts, db, disc, docgen, imagegen
from ..config import settings
from ..llm import LLMError, llm
from ..userbot import userbot
from .assistant import send_report
from .common import admin_id
from .files import _generate_and_send_image

log = logging.getLogger(__name__)
router = Router(name="groups")

GROUPS = {"group", "supergroup"}
GROUP_OWNER = 0
HISTORY: dict[int, deque[str]] = {}

GROUP_SYSTEM = (
    "Ты пишешь сообщения в групповом чате Telegram от имени {persona}, "
    "по-русски, в стиле обычного человека. Отвечай на заданный вопрос и делай "
    "ровно то, что просят: длина, тон, формат и содержание могут быть любыми — "
    "можно коротко, можно длинно и подробно, можно списками и кодом. "
    "Не упоминай, что ты бот или ИИ."
)


def _history(chat_id: int) -> deque[str]:
    if chat_id not in HISTORY:
        HISTORY[chat_id] = deque(maxlen=16)
    return HISTORY[chat_id]


def _name(user) -> str:
    if not user:
        return "кто-то"
    return user.full_name or user.username or str(user.id)


def _enabled(chat_id: int) -> bool:
    return db.flag(f"group_on:{chat_id}", settings.group_mode)


@router.my_chat_member(F.chat.type.in_(GROUPS))
async def on_bot_added(event: ChatMemberUpdated, bot: Bot) -> None:
    if event.new_chat_member.status not in {"member", "administrator"}:
        return
    try:
        await bot.send_message(
            event.chat.id,
            "Локальный помощник.\n"
            "Упомяните меня или ответьте на сообщение.\n"
            "/ask <вопрос> — спросить напрямую.\n"
            "/disc — автоответы в этом чате.\n"
            "/mute — выключить ответы.",
        )
    except Exception:
        log.warning("Не смог поздороваться в группе", exc_info=True)


async def _generate(chat_id: int, prompt: str) -> str:
    persona = accounts.persona(admin_id()) if admin_id() else settings.persona
    history = "\n".join(list(_history(chat_id))[-10:])
    messages = [
        {"role": "system", "content": GROUP_SYSTEM.format(persona=persona or "владелец аккаунта")},
        {
            "role": "user",
            "content": f"Последние сообщения чата:\n{history}\n\nОтветь на: {prompt}",
        },
    ]
    return await llm.chat(messages, temperature=0.9, max_tokens=settings.disc_max_tokens)


async def _handle_disc_command(message: Message, bot: Bot, cmd: str) -> None:
    if userbot.ready:
        return
    if not disc.available():
        await message.reply("Автоответы выключены в .env.")
        return
    if cmd == "bad":
        await message.reply("Использование: /disc [on|off]")
        return

    title = message.chat.title or str(message.chat.id)
    if cmd == "toggle":
        state = disc.toggle(GROUP_OWNER, message.chat.id, title)
    else:
        state = disc.set_enabled(GROUP_OWNER, message.chat.id, cmd == "on", title)

    try:
        await message.delete()
    except Exception:
        pass
    await bot.send_message(
        message.chat.id,
        "Автоответы включены." if state else "Автоответы выключены.",
    )


async def _send_file(message: Message, bot: Bot, text: str) -> bool:
    if not docgen.wants_file(text):
        return False
    fmt = docgen.detect_format(text)
    prompt = docgen.strip_format(text).strip()
    if not fmt or not prompt:
        return False
    try:
        await bot.send_chat_action(message.chat.id, "upload_document")
        result = await docgen.generate_file(prompt, fmt)
    except docgen.DocGenError as exc:
        await message.reply(f"Не получилось собрать файл: {exc}")
        return True
    except Exception:
        log.exception("Files: ошибка генерации в группе")
        return True
    try:
        await message.reply_document(
            FSInputFile(result.path, filename=result.filename),
            caption=result.caption,
            parse_mode=None,
        )
    except Exception:
        log.exception("Files: не удалось отправить файл в группу")
    return True


async def _disc_reply(message: Message, bot: Bot, text: str) -> None:
    chat_id = message.chat.id
    lock = disc.lock(GROUP_OWNER, chat_id)
    if text.startswith("/") or lock.locked() or not disc.can_reply(GROUP_OWNER, chat_id):
        return
    title = message.chat.title or str(chat_id)
    persona = accounts.persona(admin_id()) if admin_id() else settings.persona
    async with lock:
        disc.mark_sent(GROUP_OWNER, chat_id)
        image_prompt = imagegen.wants_image(text)
        if image_prompt:
            await _generate_and_send_image(message, image_prompt)
            return
        if await _send_file(message, bot, text):
            return
        try:
            await bot.send_chat_action(chat_id, "typing")
        except Exception:
            log.debug("Disc: не удалось показать typing", exc_info=True)
        try:
            answer = await disc.generate(GROUP_OWNER, chat_id, title, text, persona)
        except LLMError as exc:
            log.warning("Disc: модель недоступна: %s", exc)
            return
        if not answer:
            return
        disc.note(GROUP_OWNER, chat_id, "я", answer, mine=True)
        for chunk, parse_mode in disc.answer_parts(answer):
            await message.reply(chunk, parse_mode=parse_mode)


@router.message(F.chat.type.in_(GROUPS))
async def on_group_message(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.is_bot:
        return
    text = (message.text or message.caption or "").strip()
    _history(message.chat.id).append(f"{_name(message.from_user)}: {text or '[медиа]'}")
    if not userbot.ready and disc.enabled(GROUP_OWNER, message.chat.id):
        disc.note(GROUP_OWNER, message.chat.id, _name(message.from_user), text or "[медиа]")

    if not text:
        return
    lowered = text.lower()

    cmd = disc.command(text)
    if cmd:
        await _handle_disc_command(message, bot, cmd)
        return

    if lowered.startswith("/mute"):
        db.set_setting(f"group_on:{message.chat.id}", "0")
        await message.reply("Ответы выключены. /unmute — включить.")
        return
    if lowered.startswith("/unmute"):
        db.set_setting(f"group_on:{message.chat.id}", "1")
        await message.reply("Ответы включены.")
        return

    if lowered.startswith("/assistant"):
        await message.reply("Отчёт пришлю в личку.")
        ok = await send_report(bot, message.from_user.id, "all")
        if not ok:
            await message.reply("Напишите /start в личке со мной.")
        return

    if (
        disc.available()
        and disc.enabled(GROUP_OWNER, message.chat.id)
        and _enabled(message.chat.id)
        and not text.startswith("/")
    ):
        if not userbot.ready:
            await _disc_reply(message, bot, text)
        return

    me = await bot.me()
    mention = f"@{me.username}".lower()
    replied = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id == me.id
    )

    if lowered.startswith("/ask"):
        prompt = text[4:].strip()
    elif mention in lowered or replied:
        prompt = re.sub(re.escape(f"@{me.username}"), "", text, flags=re.I).strip()
    else:
        return

    if not prompt:
        await message.reply("Напишите: /ask ваш вопрос")
        return
    if not _enabled(message.chat.id):
        return

    image_prompt = imagegen.wants_image(prompt)
    if image_prompt:
        await _generate_and_send_image(message, image_prompt)
        return

    if await _send_file(message, bot, prompt):
        return

    try:
        await bot.send_chat_action(message.chat.id, "typing")
        answer = await _generate(message.chat.id, prompt)
    except LLMError as exc:
        await message.reply(f"Модель недоступна: {exc}")
        return

    answer = (answer or "").strip()
    if not answer:
        return

    sent = False
    if settings.group_as_owner and userbot.ready:
        sent = await userbot.send(message.chat.id, answer)
        if sent:
            return
    if not sent:
        for chunk, parse_mode in disc.answer_parts(answer):
            await message.reply(chunk, parse_mode=parse_mode)
