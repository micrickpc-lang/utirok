from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import ReplyKeyboardBuilder

BTN_HELP = "Помощь"
BTN_FILES = "Файлы"


def main_menu() -> ReplyKeyboardMarkup:
    kb = ReplyKeyboardBuilder()
    kb.row(KeyboardButton(text=BTN_FILES), KeyboardButton(text=BTN_HELP))
    return kb.as_markup(resize_keyboard=True)
