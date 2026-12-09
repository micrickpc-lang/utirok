from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

BTN_ASSISTANT = "Ассистент"
BTN_STATS = "Статистика"
BTN_CONNECT = "Подключить"
BTN_REPLY = "Автоответы"
BTN_SETTINGS = "Настройки"
BTN_HELP = "Помощь"
BTN_CONTACTS = "Контакты"
BTN_FILES = "Файлы"
BTN_IMAGE = "Картинка"


def main_menu() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.row(KeyboardButton(text=BTN_ASSISTANT), KeyboardButton(text=BTN_STATS))
    kb.row(KeyboardButton(text=BTN_CONNECT), KeyboardButton(text=BTN_REPLY))
    kb.row(KeyboardButton(text=BTN_FILES), KeyboardButton(text=BTN_IMAGE))
    kb.row(KeyboardButton(text=BTN_CONTACTS), KeyboardButton(text=BTN_SETTINGS))
    kb.row(KeyboardButton(text=BTN_HELP))
    return kb.as_markup(resize_keyboard=True)


def assistant_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="За всё время", callback_data="asst:all")
    kb.button(text="7 дней", callback_data="asst:7")
    kb.button(text="30 дней", callback_data="asst:30")
    kb.adjust(1, 2)
    return kb.as_markup()


def settings_menu(notify: bool, media: bool, autoreply: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    def mark(flag: bool) -> str:
        return "вкл" if flag else "выкл"

    kb.button(text=f"Уведомления: {mark(notify)}", callback_data="set:notify")
    kb.button(text=f"Медиа в архив: {mark(media)}", callback_data="set:media")
    kb.button(text=f"Автоответы: {mark(autoreply)}", callback_data="set:auto")
    kb.adjust(1)
    return kb.as_markup()


def connect_menu(connected: bool, autoreply: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if connected:
        state = "вкл" if autoreply else "выкл"
        kb.button(text=f"Автоответы: {state}", callback_data="conn:auto")
    kb.button(text="Проверить подключение", callback_data="conn:refresh")
    kb.button(text="Как подключить", callback_data="conn:help")
    kb.adjust(1)
    return kb.as_markup()


def disc_menu(enabled: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(
        text="Выключить автоответы" if enabled else "Включить автоответы",
        callback_data="disc:toggle",
    )
    return kb.as_markup()
