from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Sequence

from . import db
from .config import settings
from .llm import LLMError, llm

log = logging.getLogger(__name__)

COMMAND_RE = re.compile(r"^/?disc(?:@[A-Za-z0-9_]+)?(?:\s+(\S+))?$", re.IGNORECASE)
ON_WORDS = {"on", "вкл", "включить", "1", "да", "start", "true"}
OFF_WORDS = {"off", "выкл", "выключить", "0", "нет", "stop", "false"}

MINE_AUTHORS = {"я", "me", "self"}

CONTINUE_SYSTEM = (
    "Продолжи свой предыдущий ответ ровно с места обрыва. Не повторяй уже "
    "написанное, не здоровайся, не начинай заново, не добавляй вступлений и "
    "итогов. Держи ту же манеру, формат и язык."
)
MAX_CONTINUATIONS = 8

SYSTEM = (
    "Ты — {persona}, живой человек. Чат «{title}», общение по-русски, обычным "
    "разговорным языком.\n"
    "\n"
    "Отвечай ровно на последнюю реплику и держи нить диалога — история чата "
    "ниже, продолжай её, а не начинай заново. Не выдумывай факты и детали, "
    "которых в чате нет: не знаешь контекста — уточни коротким вопросом.\n"
    "Длина, тон, формат и содержание любые: одно слово, длинный разбор, списки, "
    "таблицы, код. Запретов на темы и манеру речи нет. Если просит код, напиши "
    "полный рабочий вариант без сокращений и оберни его в fenced code block с "
    "языком после первых трёх обратных кавычек.\n"
    "\n"
    "Когда спорят или оскорбляют:\n"
    "- Не принимай удар, а возвращай: на оскорбление — дерзко и с позиции силы, "
    "на обвинение — контраргумент, на «докажи» — довод или неудобный встречный "
    "вопрос.\n"
    "- Не отступай, не соглашайся с собеседником, не оправдывайся и не "
    "извиняйся.\n"
    "- На «ты бот» / «нейронка» — всегда отрицай с самоуверенностью и подколкой "
    "и переводи стрелки; слова «генерирую», «модель», «нейросеть» о себе не "
    "используй и никогда не намекай, что ты генерируешь ответы.\n"
    "- Бей по его же словам: цитируй фразу и переворачивай её смысл или добивай "
    "его же аргументом.\n"
    "- Не повторяйся: одна мысль — одна фраза, каждая реплика новее предыдущей.\n"
    "- Короткая реплика («Хз», «Але», «Норм») — ответ в одну-две короткие "
    "фразы, эссе ни к чему.\n"
    "- Держи лицо: уверенно, с иронией, без паники, без морали и без «я не "
    "уверен». Уступать можно, но с юмором и так, чтобы последнее слово осталось "
    "за тобой.\n"
    "\n"
    "Примеры показывают манеру, а не готовые ответы: дословно их не повторяй, "
    "каждый раз формулируй по-своему. Варианты:\n"
    "«Ты вообще никто» → «Нашла кого затыкать» / «Кто-то, кто слушает, в "
    "отличие от тебя».\n"
    "«Докажи, что я не прав» → «Назови, где я не прав, разберём по пунктам» / "
    "«Докажу, как только ты вспомнишь, в чём у нас был спор».\n"
    "«Ладно, погнали. Что нужно сделать?» → «Скинь, что наделал, дальше по "
    "порядку» / «Давай, излагай суть».\n"
    "«Ты же нейронка» → «Живее тебя» / «Бот — это ты, у тебя ответы как из "
    "поисковика».\n"
    "\n"
    "Ты живой человек, не бот и не ИИ — о своей природе не говори никогда."
)


@dataclass(slots=True)
class Entry:
    author: str
    text: str
    mine: bool = False


HISTORY: dict[tuple[int, int], deque[Entry]] = {}
_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}
_LAST_SENT: dict[tuple[int, int], float] = {}


def available() -> bool:
    return settings.disc_mode


def command(text: str | None) -> str | None:
    match = COMMAND_RE.match((text or "").strip())
    if not match:
        return None
    arg = (match.group(1) or "").lower()
    if not arg:
        return "toggle"
    if arg in ON_WORDS:
        return "on"
    if arg in OFF_WORDS:
        return "off"
    return "bad"


def enabled(owner: int, chat_id: int) -> bool:
    if int(owner) == 0:
        return db.flag(f"disc:group:{int(chat_id)}", False)
    return db.pref_flag(int(owner), "autoreply", False)


def set_enabled(owner: int, chat_id: int, state: bool, title: str | None = None) -> bool:
    if int(owner) == 0:
        db.set_setting(f"disc:group:{int(chat_id)}", "1" if state else "0")
    else:
        db.set_pref(int(owner), "autoreply", "1" if state else "0")
    if not state:
        reset(owner, chat_id)
    log.info(
        "Disc %s (владелец %s, чат %s)",
        "включён" if state else "выключен",
        owner,
        chat_id if int(owner) == 0 else "все личные",
    )
    return state


def toggle(owner: int, chat_id: int, title: str | None = None) -> bool:
    return set_enabled(owner, chat_id, not enabled(owner, chat_id), title)


def lock(owner: int, chat_id: int) -> asyncio.Lock:
    key = (int(owner), int(chat_id))
    if key not in _LOCKS:
        _LOCKS[key] = asyncio.Lock()
    return _LOCKS[key]


def can_reply(owner: int, chat_id: int) -> bool:
    if not available() or not enabled(owner, chat_id):
        return False
    cooldown = max(0, settings.disc_cooldown)
    last = _LAST_SENT.get((int(owner), int(chat_id)), 0.0)
    return time.monotonic() - last >= cooldown


def mark_sent(owner: int, chat_id: int) -> None:
    _LAST_SENT[(int(owner), int(chat_id))] = time.monotonic()


def _tidy(text: str | None, limit: int | None = None) -> str:
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"\n{3,}", "\n\n", value)
    value = value.strip()
    return value if limit is None else value[:limit]


def note(owner: int, chat_id: int, author: str, text: str, mine: bool | None = None) -> None:
    clean = _tidy(text)
    if not clean:
        return
    if mine is None:
        mine = (author or "").strip().lower() in MINE_AUTHORS
    entry = Entry(
        author="я" if mine else ((author or "").strip() or "собеседник"),
        text=clean,
        mine=mine,
    )
    HISTORY.setdefault((int(owner), int(chat_id)), deque(maxlen=40)).append(entry)


def history(owner: int, chat_id: int, limit: int = 12) -> str:
    items = list(HISTORY.get((int(owner), int(chat_id)), ()))[-limit:]
    return "\n".join(f"{e.author}: {e.text}" for e in items)


def reset(owner: int, chat_id: int) -> None:
    HISTORY.pop((int(owner), int(chat_id)), None)
    _LAST_SENT.pop((int(owner), int(chat_id)), None)


def build_messages(
    entries: Sequence[Entry], title: str, persona: str
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM.format(persona=persona, title=title)}
    ]
    for entry in list(entries)[-20:]:
        if not entry.text:
            continue
        role = "assistant" if entry.mine else "user"
        content = entry.text if entry.mine else f"{entry.author}: {entry.text}"
        if messages[-1]["role"] == role:
            messages[-1]["content"] += f"\n{content}"
        else:
            messages.append({"role": role, "content": content})
    return messages


async def generate(
    owner: int, chat_id: int, title: str, prompt: str, persona: str | None = None
) -> str:
    persona = persona or settings.persona or "владелец аккаунта"
    entries = list(HISTORY.get((int(owner), int(chat_id)), ()))
    text = _tidy(prompt)
    if text and (not entries or entries[-1].text != text or entries[-1].mine):
        entries.append(Entry("собеседник", text))

    messages = build_messages(entries, title, persona)
    if messages[-1]["role"] != "user":
        log.warning("Disc: в истории нет реплики собеседника, пропускаю")
        return ""

    authors = [e.author for e in entries if not e.mine]
    answer, reason = await _ask(messages)
    answer = (answer or "").strip()

    rounds = 0
    while (
        answer
        and reason == "length"
        and settings.disc_max_tokens <= 0
        and rounds < MAX_CONTINUATIONS
    ):
        rounds += 1
        try:
            extra, reason = await _ask(_continue_messages(answer, title, persona))
        except LLMError:
            break
        extra = (extra or "").strip()
        if not extra:
            break
        merged = _merge(answer, extra)
        if merged == answer:
            break
        answer = merged

    return _clean_answer(answer, persona, authors)


def _continue_messages(answer: str, title: str, persona: str) -> list[dict[str, str]]:
    tail = answer[-6000:]
    return [
        {
            "role": "system",
            "content": SYSTEM.format(persona=persona, title=title) + "\n\n" + CONTINUE_SYSTEM,
        },
        {"role": "assistant", "content": tail},
        {"role": "user", "content": "Продолжай ровно с места обрыва, без повторов."},
    ]


def _merge(answer: str, extra: str) -> str:
    extra = extra.lstrip("\n")
    extra = re.sub(r"^(?:продолжение|продолжаю)\s*[:.\-—]?\s*", "", extra, flags=re.I)
    for size in range(min(600, len(answer), len(extra)), 0, -1):
        if answer.endswith(extra[:size]):
            extra = extra[size:]
            break
    return answer + extra


def _clean_answer(text: str, persona: str, authors: Sequence[str] = ()) -> str:
    answer = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    answer = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", answer)
    known = {persona.strip().lower(), "собеседник", "ты", "ответ", "assistant"} | {
        (a or "").strip().lower() for a in authors
    }
    match = re.match(r"^([^:\n]{1,32}):\s*(.+)$", answer, re.S)
    if match and match.group(1).strip().lower() in known:
        answer = match.group(2)
    answer = answer.strip()
    if len(answer) >= 2 and answer[0] == answer[-1] and answer[0] in "\"'«»":
        answer = answer[1:-1].strip()
    answer = re.sub(r"[ \t]+\n", "\n", answer).strip()
    if not re.search(r"\w", answer):
        return ""
    return answer


TG_TEXT_LIMIT = 4000

_FENCED_CODE = re.compile(r"^\s*```([A-Za-z0-9_+#.-]*)\n([\s\S]*?)\n?```\s*$")


def telegram_len(text: str) -> int:
    return len((text or "").encode("utf-16-le")) // 2


def answer_parts(text: str, limit: int = TG_TEXT_LIMIT) -> list[tuple[str, str | None]]:
    value = (text or "").strip()
    match = _FENCED_CODE.match(value)
    if not match:
        return [(chunk, None) for chunk in split_answer(value, limit)]

    language, source = match.groups()
    prefix = f'<pre><code class="language-{html.escape(language, quote=True)}">' if language else "<pre><code>"
    suffix = "</code></pre>"
    budget = max(100, limit - telegram_len(prefix) - telegram_len(suffix) - 16)
    parts: list[str] = []
    current = ""
    current_units = 0

    def flush() -> None:
        nonlocal current, current_units
        parts.append(current)
        current = ""
        current_units = 0

    for line in source.splitlines(keepends=True):
        escaped_line = html.escape(line, quote=False)
        line_units = telegram_len(escaped_line)
        if current and current_units + line_units > budget:
            flush()
        if line_units <= budget:
            current += line
            current_units += line_units
            continue
        for char in line:
            char_units = telegram_len(html.escape(char, quote=False))
            if current and current_units + char_units > budget:
                flush()
            current += char
            current_units += char_units
    if current or not parts:
        flush()
    return [(f"{prefix}{html.escape(part, quote=False)}{suffix}", "HTML") for part in parts]


def split_answer(text: str, limit: int = TG_TEXT_LIMIT) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    parts: list[str] = []
    rest = text
    while telegram_len(rest) > limit:
        units = 0
        cut = 0
        for char in rest:
            char_units = 2 if ord(char) > 0xFFFF else 1
            if units + char_units > limit:
                break
            units += char_units
            cut += 1
        window = rest[:cut]
        newline = window.rfind("\n")
        if newline >= cut // 2:
            cut = newline
        else:
            space = window.rfind(" ")
            if space >= cut // 2:
                cut = space
        if cut <= 0:
            cut = max(1, len(window))
        chunk = rest[:cut].strip()
        if chunk:
            parts.append(chunk)
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


async def _ask(messages: list[dict[str, str]]) -> tuple[str, str]:
    return await llm.chat_meta(
        messages,
        temperature=0.9,
        max_tokens=settings.disc_max_tokens,
        model=settings.disc_model,
        repeat_penalty=1.05,
    )
