from __future__ import annotations

import logging
from typing import Any

from . import db
from .config import settings

log = logging.getLogger(__name__)


def touch_user(user: Any, chat_id: int | None = None) -> int:
    if user is None:
        return 0
    user_id = int(user.id)
    db.upsert_user(
        user_id,
        getattr(user, "username", None),
        getattr(user, "full_name", None),
        chat_id,
    )
    return user_id


def user(user_id: int) -> dict[str, Any] | None:
    return db.get_user(user_id)


def display_name(user_id: int) -> str:
    row = db.get_user(user_id) or {}
    return row.get("full_name") or row.get("username") or f"id {user_id}"


def persona(user_id: int) -> str:
    value = db.get_pref(user_id, "persona")
    if value:
        return value
    row = db.get_user(user_id) or {}
    return row.get("full_name") or settings.persona or "владелец аккаунта"


def set_persona(user_id: int, value: str) -> None:
    value = (value or "").strip()[:80]
    if value:
        db.set_pref(user_id, "persona", value)


def link(event: Any) -> dict[str, Any]:
    owner = touch_user(event.user, getattr(event, "user_chat_id", None))
    rights = getattr(event, "rights", None)
    rights_text = None
    if rights is not None:
        try:
            rights_text = rights.model_dump_json(exclude_none=True)
        except Exception:
            rights_text = str(rights)
    db.upsert_connection(
        connection_id=event.id,
        user_id=owner,
        user_chat_id=getattr(event, "user_chat_id", None),
        username=getattr(event.user, "username", None),
        full_name=getattr(event.user, "full_name", None),
        is_enabled=bool(event.is_enabled),
        can_reply=bool(getattr(rights, "can_reply", True)) if rights is not None else True,
        rights=rights_text,
    )
    for row in db.connections(owner, enabled_only=True):
        if row["connection_id"] != event.id:
            db.disable_connection(row["connection_id"])
            log.info(
                "Старое подключение %s заменено на %s", row["connection_id"], event.id
            )
    if not db.get_pref(owner, "persona"):
        set_persona(owner, getattr(event.user, "full_name", "") or "")
    log.info("Business-подключение %s → пользователь %s", event.id, owner)
    return db.get_connection(event.id) or {}


def unlink(connection_id: str) -> int | None:
    row = db.get_connection(connection_id)
    db.disable_connection(connection_id)
    log.info("Business-подключение %s отключено", connection_id)
    return int(row["user_id"]) if row else None


def connection(connection_id: str | None) -> dict[str, Any] | None:
    return db.get_connection(connection_id)


def connection_owner(connection_id: str | None) -> int | None:
    row = db.get_connection(connection_id)
    return int(row["user_id"]) if row else None


def active(user_id: int) -> dict[str, Any] | None:
    rows = db.connections(user_id, enabled_only=True)
    return rows[0] if rows else None


def active_connection_id(user_id: int) -> str | None:
    row = active(user_id)
    return row["connection_id"] if row else None


def is_connected(user_id: int) -> bool:
    return active(user_id) is not None


def notify_chat(user_id: int) -> int | None:
    row = active(user_id) or {}
    chat_id = row.get("user_chat_id") or (db.get_user(user_id) or {}).get("chat_id")
    return int(chat_id) if chat_id else None


def connected_users() -> list[int]:
    seen: list[int] = []
    for row in db.connections(enabled_only=True):
        user_id = int(row["user_id"])
        if user_id not in seen:
            seen.append(user_id)
    return seen


def flag(user_id: int, key: str, default: bool) -> bool:
    return db.pref_flag(user_id, key, default)


def set_flag(user_id: int, key: str, value: bool) -> None:
    db.set_pref(user_id, key, "1" if value else "0")
