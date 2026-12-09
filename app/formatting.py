from __future__ import annotations

from datetime import datetime
from html import escape

KIND_LABELS = {
    "text": "Текст",
    "photo": "Фото",
    "video": "Видео",
    "video_note": "Кружок",
    "voice": "Голосовое",
    "audio": "Аудио",
    "document": "Файл",
    "sticker": "Стикер",
    "animation": "GIF",
    "poll": "Опрос",
    "location": "Локация",
    "contact": "Контакт",
    "dice": "Кубик",
    "venue": "Место",
    "other": "Другое",
}

CHAT_TYPES = {
    "private": "личный чат",
    "group": "группа",
    "supergroup": "супергруппа",
    "channel": "канал",
}


def esc(value: object) -> str:
    return escape("" if value is None else str(value), quote=False)


def kind_label(kind: str | None) -> str:
    return KIND_LABELS.get(kind or "other", KIND_LABELS["other"])


def chat_label(chat_type: str | None) -> str:
    return CHAT_TYPES.get(chat_type or "", chat_type or "")


def fmt_ts(ts: int | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(int(ts)).strftime("%d.%m.%Y %H:%M:%S")


def truncate(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _fit(prefix: str, text: str, limit: int) -> str:
    text = (text or "").strip()
    if not text:
        return prefix
    budget = limit - len(prefix) - 4
    if budget < 40:
        return prefix
    cut = text
    block = f"«{esc(cut)}»"
    while len(block) > budget and len(cut) > 20:
        cut = cut[: max(20, len(cut) - max(10, len(cut) // 8))]
        block = f"«{esc(cut)}…»"
    if len(block) > budget:
        return prefix
    return f"{prefix}\n\n{block}"


def deletion_caption(row: dict, deleted_at: int, limit: int = 1024) -> str:
    name = esc(row.get("sender_name") or "Неизвестный")
    username = row.get("sender_username")
    sender_id = row.get("sender_id")
    who = f"<b>{name}</b>"
    meta = []
    if username:
        meta.append(f"@{esc(username)}")
    if sender_id:
        meta.append(f"id <code>{sender_id}</code>")
    if meta:
        who += " · " + " · ".join(meta)

    head = [
        "<b>Удалённое сообщение</b>",
        who,
        f"Чат: <b>{esc(row.get('chat_title') or '—')}</b> ({esc(chat_label(row.get('chat_type')))})",
        f"Тип: {kind_label(row.get('kind'))}",
        f"Отправлено: {fmt_ts(row.get('ts'))}",
        f"Удалено: {fmt_ts(deleted_at)}",
    ]
    return _fit("\n".join(head), row.get("text") or "", limit)


def deletion_plain(row: dict, deleted_at: int) -> str:
    body = row.get("text") or kind_label(row.get("kind"))
    return (
        "Удалённое сообщение\n"
        f"От: {row.get('sender_name') or 'Неизвестный'}\n"
        f"Чат: {row.get('chat_title') or '—'} ({chat_label(row.get('chat_type'))})\n"
        f"Отправлено: {fmt_ts(row.get('ts'))}\n"
        f"Удалено: {fmt_ts(deleted_at)}\n\n"
        f"{body}"
    )
