from __future__ import annotations

import logging
from collections import deque

from . import db
from .config import settings

log = logging.getLogger(__name__)

try:
    from telethon import TelegramClient, events
except Exception:
    TelegramClient = None
    events = None


class UserbotBridge:
    def __init__(self) -> None:
        self._client = None
        self._me_id: int | None = None
        self._persona: str = ""
        self._handlers = False
        self._sent: deque[tuple[int, int]] = deque(maxlen=200)

    def _mark_sent(self, message) -> None:
        if message is not None:
            self._sent.append((message.chat_id, message.id))

    def _was_sent_by_us(self, event) -> bool:
        return (event.chat_id, event.message.id) in self._sent

    @property
    def configured(self) -> bool:
        return bool(settings.tg_api_id and settings.tg_api_hash and TelegramClient)

    @property
    def ready(self) -> bool:
        return self._client is not None

    async def start(self) -> bool:
        if not self.configured:
            return False
        if not settings.group_as_owner:
            return False
        if not settings.userbot_session.with_suffix(".session").exists():
            log.warning(
                "Userbot включён, но нет сессии. Запусти: python scripts/userbot_login.py"
            )
            return False
        try:
            self._client = await self._connect(settings.tg_proxy_tuple)
            if self._client is None:
                log.warning("Userbot не авторизован: запусти scripts/userbot_login.py")
                return False
            me = await self._client.get_me()
            self._me_id = me.id if me else None
            self._persona = (
                " ".join(p for p in (getattr(me, "first_name", None), getattr(me, "last_name", None)) if p)
                if me else ""
            )
            self._register_handlers()
            log.info("Userbot готов: сообщения и /disc идут от имени владельца")
            return True
        except Exception:
            log.exception("Не удалось запустить userbot")
            self._client = None
            return False

    async def _connect(self, proxy):
        client = TelegramClient(
            str(settings.userbot_session),
            settings.tg_api_id,
            settings.tg_api_hash,
            proxy=proxy,
        )
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                return None
            return client
        except Exception as exc:
            await client.disconnect()
            if proxy:
                log.warning("Userbot: прокси недоступен (%s), пробую напрямую", exc)
                return await self._connect(None)
            raise

    def _register_handlers(self) -> None:
        if not events or self._handlers or not self._client:
            return
        self._handlers = True

        @self._client.on(events.NewMessage(outgoing=True))
        async def _own_message(event) -> None:
            await self._handle_command(event)

        @self._client.on(events.NewMessage(incoming=True))
        async def _incoming_message(event) -> None:
            await self._handle_reply(event)

    async def _handle_command(self, event) -> None:
        from . import disc

        if not disc.available() or not self._client:
            return
        if self._was_sent_by_us(event):
            return
        cmd = disc.command(event.raw_text)
        if not cmd:
            return
        if self._me_id and event.chat_id == self._me_id:
            return
        if event.is_channel and not event.is_group:
            return
        try:
            chat = await event.get_chat()
        except Exception:
            return
        if getattr(chat, "bot", False):
            return
        if cmd == "bad":
            return

        owner = 0 if event.is_group else (self._me_id or 0)
        title = self._title(chat)
        state = (
            disc.toggle(owner, event.chat_id, title)
            if cmd == "toggle"
            else disc.set_enabled(owner, event.chat_id, cmd == "on", title)
        )
        try:
            await event.delete()
        except Exception:
            log.debug("Не удалось удалить /disc", exc_info=True)
        try:
            await self._client.send_message(
                "me",
                "Автоответы включены." if state else "Автоответы выключены.",
            )
        except Exception:
            log.debug("Не удалось отправить подтверждение в Избранное", exc_info=True)

    async def _handle_reply(self, event) -> None:
        from . import accounts, disc

        owner = 0 if event.is_group else (self._me_id or 0)
        if not self._client or not disc.available() or not disc.enabled(owner, event.chat_id):
            return
        if event.is_channel and not event.is_group:
            return
        if event.is_group and not db.flag(f"group_on:{event.chat_id}", True):
            return
        text = (event.raw_text or "").strip()
        if not text or text.startswith("/"):
            return
        sender = await event.get_sender()
        if sender is None or getattr(sender, "bot", False):
            return
        if getattr(sender, "is_self", False):
            return
        chat = await event.get_chat()
        if getattr(chat, "bot", False):
            return

        name = self._title(sender)
        disc.note(owner, event.chat_id, name, text)

        from . import docgen, imagegen

        image_prompt = imagegen.wants_image(text)
        if image_prompt:
            lock = disc.lock(owner, event.chat_id)
            if lock.locked():
                return
            async with lock:
                disc.mark_sent(owner, event.chat_id)
                await self._client.send_message(event.chat_id, "Готовлю картинку.")
                try:
                    result = await imagegen.generate_image(image_prompt)
                    sent = await self._client.send_photo(
                        event.chat_id, str(result["path"]), caption=image_prompt[:180]
                    )
                    self._mark_sent(sent)
                    try:
                        await self._client.edit_message(sent.chat_id, sent.id, "Картинка готова.")
                    except Exception:
                        pass
                    disc.note(owner, event.chat_id, "я", f"[файл картинка] {image_prompt[:60]}", mine=True)
                except Exception:
                    log.exception("DocGen: не удалось отправить картинку от владельца")
            return

        if docgen.wants_file(text):
            fmt = docgen.detect_format(text) or ""
            prompt = docgen.strip_format(text).strip()
            if fmt in docgen.FORMATS and prompt:
                lock = disc.lock(owner, event.chat_id)
                if lock.locked():
                    return
                async with lock:
                    disc.mark_sent(owner, event.chat_id)
                    try:
                        async with self._client.action(event.chat_id, "document"):
                            result = await docgen.generate_file(prompt, fmt)
                        sent = await self._client.send_file(
                            event.chat_id, str(result.path), caption=result.caption
                        )
                        self._mark_sent(sent)
                        disc.note(owner, event.chat_id, "я", f"[файл {fmt}]", mine=True)
                    except Exception:
                        log.exception("DocGen: не удалось отправить файл от владельца")
                return

        if disc.lock(owner, event.chat_id).locked() or not disc.can_reply(owner, event.chat_id):
            return

        async with disc.lock(owner, event.chat_id):
            disc.mark_sent(owner, event.chat_id)
            persona = (
                accounts.persona(owner)
                if owner
                else (self._persona or settings.persona or "владелец аккаунта")
            )
            try:
                async with self._client.action(event.chat_id, "typing"):
                    answer = await disc.generate(
                        owner, event.chat_id, self._title(chat), text, persona
                    )
            except Exception as exc:
                log.warning("Disc: модель не ответила (%s)", exc)
                return
            if not answer:
                return
            try:
                for chunk, parse_mode in disc.answer_parts(answer):
                    sent = await self._client.send_message(
                        event.chat_id, chunk, parse_mode=(parse_mode or "").lower() or None
                    )
                    self._mark_sent(sent)
                disc.note(owner, event.chat_id, "я", answer, mine=True)
            except Exception:
                log.exception("Disc: не удалось отправить сообщение от владельца")

    @staticmethod
    def _title(entity) -> str:
        if entity is None:
            return "чат"
        title = getattr(entity, "title", None)
        if title:
            return title
        name = " ".join(
            part
            for part in (
                getattr(entity, "first_name", None),
                getattr(entity, "last_name", None),
            )
            if part
        )
        if name:
            return name
        username = getattr(entity, "username", None)
        if username:
            return f"@{username}"
        return str(getattr(entity, "id", "чат"))

    async def send(self, chat_id: int, text: str) -> bool:
        if not self._client:
            return False
        try:
            for chunk, parse_mode in disc.answer_parts(text):
                sent = await self._client.send_message(
                    chat_id, chunk, parse_mode=(parse_mode or "").lower() or None
                )
                self._mark_sent(sent)
            return True
        except Exception:
            log.exception("Userbot: не удалось отправить сообщение")
            return False

    async def stop(self) -> None:
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
            self._handlers = False
            self._sent.clear()


userbot = UserbotBridge()
