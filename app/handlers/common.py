from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from .. import accounts, db, disc
from ..config import settings
from ..formatting import esc, fmt_ts
from ..keyboards import (
    BTN_ASSISTANT,
    BTN_CONNECT,
    BTN_CONTACTS,
    BTN_HELP,
    BTN_REPLY,
    BTN_SETTINGS,
    BTN_STATS,
    connect_menu,
    disc_menu,
    main_menu,
    settings_menu,
)
from ..userbot import userbot

router = Router(name="common")


def admin_id() -> int:
    if settings.owner_id:
        return settings.owner_id
    raw = db.get_setting("owner_id")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return db.first_user_id() or 0


def is_admin(user_id: int | None) -> bool:
    current = admin_id()
    return bool(current) and user_id == current


def claim_admin(user_id: int) -> None:
    if not admin_id():
        db.set_setting("owner_id", str(user_id))


def bot_username() -> str:
    return db.get_setting("bot_username") or "этого бота"


def _account_name(row: dict) -> str:
    name = row.get("full_name") or "аккаунт"
    if row.get("username"):
        name += f" (@{row['username']})"
    return name


def connection_status(user_id: int) -> str:
    rows = db.connections(user_id, enabled_only=True)
    if not rows:
        return "не подключён"
    if len(rows) == 1:
        return esc(_account_name(rows[0]))
    names = ", ".join(esc(_account_name(row)) for row in rows[:3])
    return f"{len(rows)} подключения: {names}"


def reply_status(user_id: int) -> str:
    if not disc.available():
        return "выключено в .env"
    return "включены" if accounts.flag(user_id, "autoreply", False) else "выключены"


def status_text(user_id: int) -> str:
    counts = db.stats(user_id)
    last = db.get_setting("last_model_check") or "не проверялась"
    return (
        f"Business: {connection_status(user_id)}\n"
        f"Архив: {counts['messages']} сообщений из {counts['chats']} чатов\n"
        f"Удалений: {counts['deletions']}\n"
        f"Автоответы: {reply_status(user_id)}\n"
        f"Модель: {esc(settings.llm_model)} ({esc(last)})"
    )


@router.message(CommandStart(), F.chat.type == "private")
async def cmd_start(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    claim_admin(user_id)
    text = (
        f"{esc(settings.bot_name)}: локальный помощник для Telegram.\n\n"
        "Храню сообщения из личных чатов и присылаю удалённые.\n\n"
        + status_text(user_id)
        + "\n\nПодключение: /connect\n"
        "Автоответы: кнопка «Автоответы».\n"
        "Файлы и картинки: /file и /image."
    )
    await message.answer(text, reply_markup=main_menu())


@router.message(Command("help", "помощь"), F.chat.type == "private")
@router.message(F.text == BTN_HELP, F.chat.type == "private")
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды\n"
        "/start — статус и меню\n"
        "/connect — подключить Business\n"
        "/assistant — разбор удалённых\n"
        "/disc — автоответы\n"
        "/file — сделать файл\n"
        "/image — сгенерировать картинку\n"
        "/stats — статистика\n"
        "/settings — настройки\n"
        "/contacts — контакты\n"
        "/id — id пользователя и чата\n"
        "/whoami — сведения о подключении\n\n"
        "В группе: /ask <вопрос>, /disc, /mute, /unmute.",
        reply_markup=main_menu(),
    )


@router.message(Command("contacts", "контакты"), F.chat.type == "private")
@router.message(F.text == BTN_CONTACTS, F.chat.type == "private")
async def cmd_contacts(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    rows = db.recent_chats(user_id, 100)
    if not rows:
        await message.answer(
            "Список пуст. Подключите Business и откройте нужные чаты.",
            reply_markup=main_menu(),
        )
        return
    lines = ["Контакты и чаты", ""]
    for row in rows:
        title = esc(row.get("title") or row.get("username") or str(row["chat_id"]))
        username = f" · @{esc(row['username'])}" if row.get("username") else ""
        kind = row.get("type") or "private"
        lines.append(f"{title}{username} · {esc(kind)} · {row['chat_id']}")
    await message.answer("\n".join(lines), reply_markup=main_menu())


@router.message(Command("id"), F.chat.type == "private")
async def cmd_id(message: Message) -> None:
    user_id = message.from_user.id
    await message.answer(
        f"Ваш id: {user_id}\n"
        f"Id чата: {message.chat.id}"
        + ("\nАдминистратор бота." if is_admin(user_id) else "")
    )


@router.message(Command("whoami"), F.chat.type == "private")
async def cmd_whoami(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    await message.answer(
        f"{esc(accounts.display_name(user_id))}\n"
        f"Id: {user_id}\n\n" + status_text(user_id),
        reply_markup=main_menu(),
    )


def connect_text(user_id: int) -> str:
    rows = db.connections(user_id, enabled_only=True)
    if rows:
        return (
            "Business подключён.\n"
            f"Аккаунт: {esc(_account_name(rows[0]))}\n"
            f"Автоответы: {reply_status(user_id)}\n\n"
            "Бот видит личные чаты и может отвечать от Вашего имени."
        )
    return (
        "Business не подключён.\n\n"
        "1. Оформите Telegram Premium.\n"
        "2. Настройки → Telegram Business → Автоматизация чатов.\n"
        f"3. Подключите @{esc(bot_username())}.\n"
        "4. Разрешите доступ к перепискам и отправке."
    )


@router.message(Command("connect", "подключить"), F.chat.type == "private")
@router.message(F.text == BTN_CONNECT, F.chat.type == "private")
async def cmd_connect(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    await message.answer(
        connect_text(user_id),
        reply_markup=connect_menu(
            bool(db.connections(user_id, enabled_only=True)),
            accounts.flag(user_id, "autoreply", False),
        ),
    )


@router.callback_query(F.data == "conn:refresh")
async def refresh_connection(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    accounts.touch_user(cb.from_user, cb.message.chat.id)
    connected = bool(db.connections(user_id, enabled_only=True))
    try:
        await cb.message.edit_text(
            connect_text(user_id),
            reply_markup=connect_menu(connected, accounts.flag(user_id, "autoreply", False)),
        )
    except Exception:
        pass
    await cb.answer("Подключено" if connected else "Не подключено")


@router.callback_query(F.data == "conn:help")
async def help_connection(cb: CallbackQuery) -> None:
    await cb.answer()
    await cb.message.answer(
        "Подключение Business\n\n"
        "1. Настройки → Telegram Business.\n"
        "2. Автоматизация чатов.\n"
        f"3. Подключите @{esc(bot_username())}.\n"
        "4. Разрешите доступ к сообщениям и отправке.\n\n"
        "Нужен Telegram Premium и свежая версия приложения."
    )


@router.callback_query(F.data == "conn:auto")
async def toggle_autoreply(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    if not disc.available():
        await cb.answer("Автоответы выключены в .env", show_alert=True)
        return
    if not db.connections(user_id, enabled_only=True):
        await cb.answer("Сначала подключите Business", show_alert=True)
        return

    state = disc.set_enabled(user_id, 0, not accounts.flag(user_id, "autoreply", False))
    note = "Автоответы включены" if state else "Автоответы выключены"

    try:
        if (cb.data or "") == "set:auto":
            await cb.message.edit_reply_markup(
                reply_markup=settings_menu(
                    accounts.flag(user_id, "notify", settings.notify_on_delete),
                    accounts.flag(user_id, "media", settings.save_media),
                    state,
                )
            )
        else:
            await cb.message.edit_text(
                connect_text(user_id),
                reply_markup=connect_menu(True, state),
            )
    except Exception:
        pass
    await cb.answer(note)


def _disc_panel(user_id: int):
    on = disc.enabled(user_id, 0)
    if not disc.available():
        mode = "выключено в .env"
    elif userbot.ready:
        mode = "от Вашего имени (userbot)"
    elif db.connections(user_id, enabled_only=True):
        mode = "от Вашего имени (Business)"
    else:
        mode = "от имени бота"

    limit = (
        "без лимита"
        if settings.disc_max_tokens <= 0
        else f"~{settings.disc_max_tokens} токенов"
    )
    text = (
        "Автоответы\n\n"
        f"Состояние: {'включены' if on else 'выключены'}\n"
        f"Режим: {mode}\n"
        f"Пауза: {settings.disc_cooldown} сек\n"
        f"Длина ответа: {limit}"
    )
    return text, disc_menu(on)


@router.message(Command("disc"), F.chat.type == "private")
@router.message(F.text == BTN_REPLY, F.chat.type == "private")
async def cmd_disc(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    text, markup = _disc_panel(user_id)
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("disc:"))
async def disc_callback(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    if (cb.data or "") != "disc:toggle":
        await cb.answer()
        return
    if not disc.available():
        await cb.answer("Автоответы выключены в .env", show_alert=True)
        return
    state = disc.toggle(user_id, 0)
    text, markup = _disc_panel(user_id)
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass
    await cb.answer("Автоответы включены" if state else "Автоответы выключены")


@router.message(Command("stats"), F.chat.type == "private")
@router.message(F.text == BTN_STATS, F.chat.type == "private")
async def cmd_stats(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    detail = db.delete_detail(user_id)
    await message.answer(
        "Статистика\n\n"
        + status_text(user_id)
        + f"\nПоследнее удаление: {fmt_ts(detail['last'])}"
    )


@router.message(Command("settings"), F.chat.type == "private")
@router.message(F.text == BTN_SETTINGS, F.chat.type == "private")
async def cmd_settings(message: Message) -> None:
    user_id = accounts.touch_user(message.from_user, message.chat.id)
    await message.answer(
        "Настройки\n\n"
        "Уведомления — присылать удалённые сообщения.\n"
        "Медиа — сохранять фото и видео в архив.\n"
        "Автоответы — отвечать от Вашего имени.\n\n"
        f"Подключение: {connection_status(user_id)}",
        reply_markup=settings_menu(
            accounts.flag(user_id, "notify", settings.notify_on_delete),
            accounts.flag(user_id, "media", settings.save_media),
            accounts.flag(user_id, "autoreply", False),
        ),
    )


@router.callback_query(F.data.startswith("set:"))
async def toggle_setting(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    name = cb.data.split(":", 1)[1]
    if name == "auto":
        await toggle_autoreply(cb)
        return
    if name not in {"notify", "media"}:
        await cb.answer()
        return
    if name == "notify":
        current = accounts.flag(user_id, "notify", settings.notify_on_delete)
    else:
        current = accounts.flag(user_id, "media", settings.save_media)
    accounts.set_flag(user_id, name, not current)
    try:
        await cb.message.edit_reply_markup(
            reply_markup=settings_menu(
                accounts.flag(user_id, "notify", settings.notify_on_delete),
                accounts.flag(user_id, "media", settings.save_media),
                accounts.flag(user_id, "autoreply", False),
            )
        )
    except Exception:
        pass
    await cb.answer("Выключено" if current else "Включено")
