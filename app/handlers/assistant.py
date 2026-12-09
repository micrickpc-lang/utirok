from __future__ import annotations

import logging
import time

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from .. import accounts, db
from ..analytics import PERIODS, analyze, build_messages, render
from ..keyboards import BTN_ASSISTANT, assistant_menu
from ..llm import LLMError, llm
from ..config import settings

log = logging.getLogger(__name__)
router = Router(name="assistant")


@router.message(Command("assistant"), F.chat.type == "private")
@router.message(F.text == BTN_ASSISTANT, F.chat.type == "private")
async def ask_period(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    await message.answer(
        "Ассистент\n\nЗа какой период разобрать удалённые сообщения?",
        reply_markup=assistant_menu(),
    )
    log.debug("Ассистент запрошен пользователем %s", user_id)


async def build_report(owner_id: int, period: str) -> str:
    days = PERIODS.get(period)
    since = int(time.time()) - days * 86400 if days else None
    rows = [
        row for row in db.fetch_deletions(owner_id, since)
        if row.get("sender_id") != owner_id
    ]
    report = analyze(rows, period)

    ai_text: str | None = None
    if report["total"]:
        try:
            ai_text = await llm.chat(build_messages(report), temperature=0.35, max_tokens=450)
        except LLMError as exc:
            log.warning("ИИ-разбор не удался: %s", exc)
            ai_text = (
                "Модель недоступна, ниже только цифры. "
                f"Проверьте Ollama и модель {settings.llm_model}."
            )
    return render(report, ai_text)


async def send_report(bot: Bot, user_id: int, period: str = "all") -> bool:
    if not user_id:
        return False
    text = await build_report(user_id, period)
    try:
        await bot.send_message(user_id, text)
        return True
    except Exception:
        log.exception("Не удалось отправить отчёт пользователю %s", user_id)
        return False


async def send_report_to_owner(bot: Bot, period: str = "all") -> bool:
    from .common import admin_id

    return await send_report(bot, admin_id(), period)


@router.callback_query(F.data.startswith("asst:"))
async def analyze_cb(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    period = cb.data.split(":", 1)[1]
    if period not in PERIODS:
        await cb.answer("Неизвестный период", show_alert=True)
        return
    await cb.answer()
    try:
        await cb.message.edit_text("Считаю удаления.")
    except Exception:
        pass
    text = await build_report(user_id, period)
    try:
        await cb.message.edit_text(text)
    except Exception:
        try:
            await cb.message.answer(text)
        except Exception:
            log.exception("Не удалось отправить отчёт")
