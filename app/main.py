from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent

from . import db
from .config import settings
from .handlers import chat
from .llm import llm
from .logging_setup import setup as setup_logging
from .session import ResilientSession

log = logging.getLogger("utirok")

TOKEN_HELP = """
Токен не задан.

1. Откройте @BotFather в Telegram → /newbot и создайте бота.
2. Скопируйте токен вида 123456789:AA... в файл .env:
   BOT_TOKEN=123456789:AA...
3. Запустите снова: Start Utirok.bat (или .\\start.ps1)
"""


async def apply_commands(bot: Bot) -> None:
    if db.get_setting("commands_version") == "5":
        return
    commands = [
        BotCommand(command="start", description="Статус и меню"),
        BotCommand(command="file", description="Сделать файл: DOCX, PDF, PPTX, XLSX"),
        BotCommand(command="site", description="Сделать многостраничный сайт"),
        BotCommand(command="web", description="Ответить с поиском в интернете"),
        BotCommand(command="trends", description="Тренды: мемы, тикток, новости"),
        BotCommand(command="clear", description="Очистить историю диалога"),
        BotCommand(command="help", description="Помощь"),
    ]
    try:
        await bot.set_my_commands(commands)
        db.set_setting("commands_version", "6")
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

    await apply_commands(bot)

    ready = await llm.is_ready()
    db.set_setting("last_model_check", time.strftime("%H:%M:%S") if ready else "нет ответа")
    if ready:
        log.info("Модель %s готова", settings.llm_model)
    else:
        log.warning("Модель %s недоступна — проверь, что Ollama запущена", settings.llm_model)

    owner = db.owner_id() or db.first_user_id()
    if owner:
        try:
            await bot.send_message(
                owner,
                f"{settings.bot_name} запущен\n"
                f"Модель: {'готова' if ready else 'недоступна'} ({settings.llm_model})\n"
                f"Поиск в интернете: {'включён' if settings.web_search else 'выключен'}",
            )
        except Exception:
            log.info("Владелец ещё не начинал диалог с ботом — приветствие пропущено")


async def on_shutdown(bot: Bot) -> None:
    await llm.close()
    db.close()


async def on_error(event: ErrorEvent, bot: Bot) -> None:
    if isinstance(event.exception, TelegramNetworkError):
        log.warning("Сеть Telegram недоступна: %s", event.exception)
        return
    log.exception("Необработанная ошибка: %s", event.exception)
    message = getattr(event.update, "message", None)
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
    dp.include_routers(chat.router)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    dp.errors.register(on_error)

    allowed = sorted(set(dp.resolve_used_update_types()))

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
