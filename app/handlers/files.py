from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .. import docgen, imagegen
from ..keyboards import (
    BTN_ASSISTANT,
    BTN_CONNECT,
    BTN_CONTACTS,
    BTN_FILES,
    BTN_HELP,
    BTN_IMAGE,
    BTN_REPLY,
    BTN_SETTINGS,
    BTN_STATS,
)

log = logging.getLogger(__name__)
router = Router(name="files")

MENU_TEXTS = {
    BTN_ASSISTANT,
    BTN_CONNECT,
    BTN_CONTACTS,
    BTN_FILES,
    BTN_HELP,
    BTN_IMAGE,
    BTN_REPLY,
    BTN_SETTINGS,
    BTN_STATS,
}


class FileRequest(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        return docgen.wants_file(message.text) or imagegen.wants_image(message.text) is not None


FORMAT_ORDER = ("docx", "pdf", "pptx", "xlsx", "csv", "txt", "md", "json", "html")
FORMAT_TITLES = {
    "docx": "Word",
    "pdf": "PDF",
    "pptx": "Презентация",
    "xlsx": "Excel",
    "csv": "CSV",
    "txt": "Текст",
    "md": "Markdown",
    "json": "JSON",
    "html": "HTML",
}


class FileStates(StatesGroup):
    waiting = State()


def _formats_keyboard():
    kb = InlineKeyboardBuilder()
    for fmt in FORMAT_ORDER:
        kb.button(text=FORMAT_TITLES[fmt], callback_data=f"file:{fmt}")
    kb.adjust(2, 2, 2, 2, 1)
    return kb.as_markup()


def _file_help() -> str:
    return (
        "Генерация файлов\n\n"
        "/file pdf отчёт о поездке\n"
        "/file docx договор аренды\n"
        "/file pptx презентация про кошек\n"
        "/file xlsx таблица расходов\n\n"
        "Можно без команды: «сделай презентацию про космос».\n\n"
        "Форматы:\n" + docgen.formats_help()
    )


async def _start_choice(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Что сделать?\nВыберите формат или напишите: /file pdf запрос",
        reply_markup=_formats_keyboard(),
    )


async def generate_and_send_image(
    bot: Bot, chat_id: int, prompt: str, caption: str | None = None
) -> bool:
    prompt = (prompt or "").strip()
    if not prompt:
        return False
    status = await bot.send_message(chat_id, "Готовлю картинку.")
    try:
        result = await imagegen.generate_image(prompt)
        await bot.send_photo(
            chat_id=chat_id,
            photo=FSInputFile(result["path"], filename="utirok.png"),
            caption=caption or prompt[:180],
            parse_mode=None,
        )
        try:
            await status.edit_text("Картинка готова.")
        except Exception:
            pass
        return True
    except Exception as exc:
        log.exception("Files: не удалось сгенерировать картинку")
        try:
            await status.edit_text(f"Не получилось: {exc}")
        except Exception:
            pass
        return False


async def _generate_and_send_image(message: Message, prompt: str) -> None:
    if not prompt:
        await message.answer("Опишите, что нарисовать.")
        return
    await generate_and_send_image(message.bot, message.chat.id, prompt)


async def _build_and_send(
    message: Message, fmt: str, prompt: str, state: FSMContext | None = None
) -> None:
    if state is not None:
        await state.clear()
    if fmt not in docgen.FORMATS:
        await message.answer("Неизвестный формат. " + _file_help())
        return
    prompt = docgen.strip_format(prompt).strip()
    if not prompt:
        await message.answer(
            "Напишите, что должно быть в файле:\n"
            "/file pdf инструкция по установке"
        )
        return

    label = docgen.FORMATS[fmt]["label"]
    status = await message.answer(f"Готовлю {label}.")
    try:
        await message.bot.send_chat_action(message.chat.id, "upload_document")
        result = await docgen.generate_file(prompt, fmt)
        await message.answer_document(
            FSInputFile(result.path, filename=result.filename),
            caption=result.caption,
            parse_mode=None,
        )
        try:
            await status.edit_text(f"{label} готов.")
        except Exception:
            pass
    except docgen.DocGenError as exc:
        await status.edit_text(f"Не получилось: {exc}")
    except Exception as exc:
        log.exception("Files: не удалось отправить файл")
        try:
            await status.edit_text(f"Ошибка: {exc}")
        except Exception:
            pass


@router.message(Command("file", "файл"))
async def cmd_file(message: Message, command: CommandObject, state: FSMContext) -> None:
    args = (command.args or "").strip() if command else ""
    if not args:
        if message.chat.type == "private":
            await _start_choice(message, state)
        else:
            await message.answer("Использование: /file pdf запрос\n" + _file_help())
        return
    fmt = docgen.detect_format(args)
    if not fmt:
        await message.answer(
            "Не понял формат. Укажите его первым словом:\n"
            "/file pdf запрос\n\n" + _file_help()
        )
        return
    prompt = docgen.strip_format(args)
    if not prompt:
        if message.chat.type != "private":
            await message.answer("Добавьте запрос: /file " + fmt + " что сделать")
            return
        await state.set_state(FileStates.waiting)
        await state.update_data(fmt=fmt)
        await message.answer(
            f"Формат: {docgen.FORMATS[fmt]['label']}.\n"
            "Напишите, что должно быть в файле."
        )
        return
    await _build_and_send(message, fmt, prompt, state)


@router.message(F.text == BTN_FILES, F.chat.type == "private")
async def btn_files(message: Message, state: FSMContext) -> None:
    await _start_choice(message, state)


@router.message(F.text == BTN_IMAGE, F.chat.type == "private")
async def btn_image(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(FileStates.waiting)
    await state.update_data(fmt="image")
    await message.answer(
        "Картинка\nОпишите, что нарисовать: /image кот в скафандре на Луне"
    )


@router.message(Command("image", "img", "картинка", "картинки"))
async def cmd_image(message: Message, command: CommandObject) -> None:
    prompt = (command.args or "").strip()
    if not prompt:
        await message.answer(
            "Генерация картинок\n"
            "/image кот в скафандре на Луне\n\n"
            "Модель: локальная Stable Diffusion."
        )
        return
    await _generate_and_send_image(message, prompt)


@router.callback_query(F.data.startswith("file:"))
async def choose_format(cb: CallbackQuery, state: FSMContext) -> None:
    fmt = (cb.data or "").split(":", 1)[1]
    if fmt not in docgen.FORMATS:
        await cb.answer("Неизвестный формат", show_alert=True)
        return
    await state.set_state(FileStates.waiting)
    await state.update_data(fmt=fmt)
    await cb.answer()
    try:
        await cb.message.edit_text(
            f"{docgen.FORMATS[fmt]['label']}\n\n"
            "Напишите, что должно быть в файле."
        )
    except Exception:
        await cb.message.answer(
            f"Формат: {docgen.FORMATS[fmt]['label']}. Напишите, что должно быть в файле."
        )


@router.message(FileStates.waiting, F.chat.type == "private", F.text.in_(MENU_TEXTS))
async def menu_while_waiting(message: Message, state: FSMContext) -> None:
    await state.clear()
    raise SkipHandler


@router.message(FileStates.waiting, F.chat.type == "private", F.text, ~F.text.startswith("/"))
async def on_prompt(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    fmt = data.get("fmt") or "docx"
    if fmt == "image":
        await _generate_and_send_image(message, message.text or "")
        return
    await _build_and_send(message, fmt, message.text or "", state)


@router.message(Command("cancel"), FileStates.waiting)
async def cancel_file(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Отменено. /file — заново.")


@router.message(F.chat.type == "private", FileRequest())
async def on_private_request(message: Message, state: FSMContext) -> None:
    prompt = imagegen.wants_image(message.text)
    if prompt:
        await _generate_and_send_image(message, prompt)
        return
    fmt = docgen.detect_format(message.text)
    if not fmt:
        return
    await _build_and_send(message, fmt, message.text or "", state)


async def send_generated(
    bot,
    chat_id: int,
    prompt: str,
    fmt: str,
    *,
    business_connection_id: str | None = None,
    reply_to_message_id: int | None = None,
) -> bool:
    prompt = docgen.strip_format(prompt).strip()
    if not prompt or fmt not in docgen.FORMATS:
        return False
    try:
        action_kwargs = (
            {"business_connection_id": business_connection_id}
            if business_connection_id
            else {}
        )
        await bot.send_chat_action(chat_id, "upload_document", **action_kwargs)
    except Exception:
        pass
    try:
        result = await docgen.generate_file(prompt, fmt)
        kwargs = {
            "chat_id": chat_id,
            "document": FSInputFile(result.path, filename=result.filename),
            "caption": result.caption,
            "parse_mode": None,
        }
        if business_connection_id:
            kwargs["business_connection_id"] = business_connection_id
        elif reply_to_message_id:
            kwargs["reply_to_message_id"] = reply_to_message_id
        await bot.send_document(**kwargs)
        return True
    except Exception:
        log.exception("Files: не удалось собрать/отправить %s", fmt)
        return False


def wants(message_text: str | None) -> tuple[str, str] | None:
    if not docgen.wants_file(message_text):
        return None
    fmt = docgen.detect_format(message_text)
    if not fmt:
        return None
    prompt = docgen.strip_format(message_text).strip()
    return (fmt, prompt) if prompt else None
