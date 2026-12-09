from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, ErrorEvent

from . import db
from .config import settings
from .handlers import assistant, business, common, files, groups
from .llm import llm
from .logging_setup import setup as setup_logging
from .session import ResilientSession
from .userbot import userbot

log = logging.getLogger("utirok")

ALLOWED = [
    "message",
    "edited_message",
    "callback_query",
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
    "my_chat_member",
    "chat_member",
]

TOKEN_HELP = """
Токен не задан.

1. Откройте @BotFather в Telegram → /newbot и создайте бота.
2. Скопируйте токен вида 123456789:AA... в файл .env:
   BOT_TOKEN=123456789:AA...
3. В @BotFather включите Bot Settings → Business Mode.
4. Запустите снова: Start Utirok.bat (или .\\start.ps1)
"""


async def apply_branding(bot: Bot) -> None:
    signature = "|".join(
        (settings.bot_name, settings.bot_description, settings.bot_short_description)
    )
    if db.get_setting("branding") == signature:
        return
    try:
        await bot.set_my_name(settings.bot_name)
        log.info("Имя бота обновлено: %s", settings.bot_name)
    except Exception as exc:
        log.warning("Не удалось обновить имя бота: %s", exc)
    try:
        await bot.set_my_description(settings.bot_description)
        await bot.set_my_short_description(settings.bot_short_description)
    except Exception as exc:
        log.warning("Не удалось обновить описание бота: %s", exc)
    db.set_setting("branding", signature)


async def apply_commands(bot: Bot) -> None:
    if db.get_setting("commands_version") == "4":
        return
    private = [
        BotCommand(command="start", description="Статус и меню"),
        BotCommand(command="file", description="Сделать файл: DOCX, PDF, PPTX, XLSX"),
        BotCommand(command="image", description="Сгенерировать картинку локально"),
        BotCommand(command="connect", description="Подключить Telegram Business"),
        BotCommand(command="assistant", description="ИИ-разбор удалённых сообщений"),
        BotCommand(command="disc", description="Автоответы: включить или выключить"),
        BotCommand(command="stats", description="Статистика архива"),
        BotCommand(command="settings", description="Настройки"),
        BotCommand(command="id", description="Мой id и id чата"),
        BotCommand(command="contacts", description="Контакты для интеграции"),
        BotCommand(command="help", description="Помощь"),
    ]
    group = [
        BotCommand(command="ask", description="Спросить локальную модель"),
        BotCommand(command="file", description="Сделать файл: DOCX, PDF, PPTX, XLSX"),
        BotCommand(command="assistant", description="Разбор в личку"),
        BotCommand(command="disc", description="Автоответы в этом чате"),
        BotCommand(command="mute", description="Выключить ответы"),
        BotCommand(command="unmute", description="Включить ответы"),
    ]
    try:
        await bot.set_my_commands(private)
        await bot.set_my_commands(group, scope=BotCommandScopeAllGroupChats())
        db.set_setting("commands_version", "4")
        log.info("Команды бота обновлены")
    except Exception as exc:
        log.warning("Не удалось обновить команды бота: %s", exc)


async def on_startup(bot: Bot) -> None:
    settings.ensure_dirs()
    db.init()

    try:
        me = await bot.me()
        db.set_setting("bot_username", me.username or "")
    except Exception:
        log.warning("Не удалось получить данные бота", exc_info=True)

    await apply_branding(bot)
    await apply_commands(bot)

    ready = await llm.is_ready()
    db.set_setting("last_model_check", time.strftime("%H:%M:%S") if ready else "нет ответа")
    if ready:
        log.info("Модель %s готова", settings.llm_model)
    else:
        log.warning(
            "Модель %s недоступна — проверь, что Ollama запущена", settings.llm_model
        )

    if settings.group_as_owner:
        await userbot.start()

    admin = common.admin_id()
    if admin:
        counts = db.stats(admin)
        try:
            await bot.send_message(
                admin,
                f"{settings.bot_name} запущен\n"
                f"Модель: {'готова' if ready else 'недоступна'} ({settings.llm_model})\n"
                f"Business: {common.connection_status(admin)}\n"
                f"Автоответы: {common.reply_status(admin)}\n"
                f"Архив: {counts['messages']} сообщений, {counts['deletions']} удалений",
            )
        except Exception:
            log.info("Администратор ещё не начинал диалог с ботом — приветствие пропущено")

    users = db.connections(enabled_only=True)
    log.info("Активных Business-подключений: %s", len(users))


async def on_shutdown(bot: Bot) -> None:
    await llm.close()
    await userbot.stop()
    db.close()


async def on_error(event: ErrorEvent, bot: Bot) -> None:
    if isinstance(event.exception, TelegramNetworkError):
        log.warning("Сеть Telegram недоступна: %s", event.exception)
        return
    log.exception("Необработанная ошибка: %s", event.exception)
    update = event.update
    message = getattr(update, "message", None) or getattr(
        getattr(update, "callback_query", None), "message", None
    )
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    if chat_id:
        try:
            await bot.send_message(chat_id, "Ошибка. Попробуйте ещё раз.")
        except Exception:
            pass


def build_bot(use_proxy: bool = True) -> Bot:
    session = ResilientSession(proxy=settings.tg_proxy if use_proxy else None)
    return Bot(
        settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def connect() -> tuple[Bot, object] | None:
    attempts = [True, False] if settings.tg_proxy else [False]
    delay = 5
    tries = 0
    while True:
        tries += 1
        for use_proxy in attempts:
            bot = build_bot(use_proxy)
            try:
                me = await bot.get_me()
                if use_proxy:
                    log.info("Telegram-трафик идёт через прокси %s", settings.tg_proxy)
                elif settings.tg_proxy:
                    log.warning("Прокси недоступен — работаю напрямую")
                if tries > 1:
                    log.info("Связь с Telegram восстановлена")
                return bot, me
            except TelegramUnauthorizedError:
                print("Токен неверный. Проверь BOT_TOKEN в .env (токен от @BotFather).")
                await bot.session.close()
                return None
            except Exception as exc:
                await bot.session.close()
                where = "через прокси" if use_proxy else "напрямую"
                log.warning("Не удалось подключиться %s: %s", where, exc)
        log.warning("Telegram недоступен, повтор через %s сек (нужен интернет/VPN)", delay)
        await asyncio.sleep(delay)
        delay = min(delay + 5, 30)


async def main() -> None:
    setup_logging()

    if not settings.bot_token:
        print(TOKEN_HELP)
        return

    dp = Dispatcher(storage=MemoryStorage())
    dp.include_routers(
        business.router,
        files.router,
        groups.router,
        common.router,
        assistant.router,
    )
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    dp.errors.register(on_error)

    allowed = sorted(set(ALLOWED) | set(dp.resolve_used_update_types()))

    connected = await connect()
    if connected is None:
        return
    bot, me = connected
    log.info(
        "Запуск %s (@%s, id=%s) · обновления: %s",
        settings.bot_name, me.username, me.id, ", ".join(allowed),
    )

    try:
        await dp.start_polling(bot, allowed_updates=allowed)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("\nОстановлено.")
