from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path

from .config import settings

log = logging.getLogger(__name__)

APP_VERSION = "6"

MESSAGES_DDL = """
CREATE TABLE IF NOT EXISTS messages (
    owner_id        INTEGER NOT NULL DEFAULT 0,
    chat_id         INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    conn_id         TEXT,
    chat_title      TEXT,
    chat_type       TEXT,
    sender_id       INTEGER,
    sender_name     TEXT,
    sender_username TEXT,
    ts              INTEGER NOT NULL DEFAULT 0,
    kind            TEXT NOT NULL DEFAULT 'text',
    text            TEXT,
    file_id         TEXT,
    file_path       TEXT,
    file_name       TEXT,
    mime            TEXT,
    extra           TEXT,
    PRIMARY KEY (owner_id, chat_id, message_id)
)
"""

DELETIONS_DDL = """
CREATE TABLE IF NOT EXISTS deletions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id        INTEGER NOT NULL DEFAULT 0,
    chat_id         INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    conn_id         TEXT,
    chat_title      TEXT,
    chat_type       TEXT,
    sender_id       INTEGER,
    sender_name     TEXT,
    sender_username TEXT,
    ts              INTEGER NOT NULL DEFAULT 0,
    deleted_at      INTEGER NOT NULL DEFAULT 0,
    kind            TEXT NOT NULL DEFAULT 'text',
    text            TEXT,
    file_id         TEXT,
    file_path       TEXT,
    file_name       TEXT,
    mime            TEXT,
    extra           TEXT,
    notified        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (owner_id, chat_id, message_id)
)
"""

CHATS_DDL = """
CREATE TABLE IF NOT EXISTS chats (
    owner_id   INTEGER NOT NULL DEFAULT 0,
    chat_id    INTEGER NOT NULL,
    title      TEXT,
    type       TEXT,
    username   TEXT,
    first_seen INTEGER,
    last_seen  INTEGER,
    PRIMARY KEY (owner_id, chat_id)
)
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    full_name  TEXT,
    chat_id    INTEGER,
    first_seen INTEGER,
    last_seen  INTEGER
);

CREATE TABLE IF NOT EXISTS connections (
    connection_id TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    user_chat_id  INTEGER,
    username      TEXT,
    full_name     TEXT,
    is_enabled    INTEGER NOT NULL DEFAULT 1,
    can_reply     INTEGER NOT NULL DEFAULT 1,
    rights        TEXT,
    created_at    INTEGER NOT NULL DEFAULT 0,
    updated_at    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

_conn: sqlite3.Connection | None = None
_lock = threading.RLock()


def _columns(c: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
    except sqlite3.DatabaseError:
        return set()


def _connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    return c


def _reset_legacy(db_path: Path) -> None:
    if not db_path.exists():
        return
    try:
        conn = sqlite3.connect(db_path, timeout=8)
        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "settings" in tables:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key='app_version'"
                ).fetchone()
                if row and row[0] == APP_VERSION:
                    return
            if "deletions" not in tables:
                return
            count = conn.execute("SELECT COUNT(*) FROM deletions").fetchone()[0]
            if count:
                backup = db_path.with_name("bot-v1-backup.db")
                if not backup.exists():
                    target = sqlite3.connect(backup, timeout=8)
                    try:
                        conn.backup(target)
                    finally:
                        target.close()
                for table in ("messages", "deletions", "chats"):
                    conn.execute(f"DELETE FROM {table}")
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('app_version', ?)",
                (APP_VERSION,),
            )
            conn.commit()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        log.warning("db: старая база не переписана: %s", exc)


def init(path: str | Path | None = None) -> None:
    global _conn
    db_path = Path(path) if path else settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _reset_legacy(db_path)
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except sqlite3.Error:
                pass
            _conn = None
        conn = _connect(db_path)
        conn.executescript(SCHEMA)
        conn.executescript(MESSAGES_DDL)
        conn.executescript(DELETIONS_DDL)
        conn.executescript(CHATS_DDL)
        for table, ddl in (("messages", MESSAGES_DDL), ("deletions", DELETIONS_DDL), ("chats", CHATS_DDL)):
            if "owner_id" not in _columns(conn, table):
                conn.execute(f"ALTER TABLE {table} ADD COLUMN owner_id INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_owner_ts ON messages (owner_id, ts)")
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('app_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (APP_VERSION,),
        )
        conn.commit()
        _conn = conn


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except sqlite3.Error:
                pass
            _conn = None


def _c() -> sqlite3.Connection:
    if _conn is None:
        init()
    assert _conn is not None
    return _conn


def get_setting(key: str, default: str | None = None) -> str | None:
    try:
        row = _c().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    with _lock:
        _c().execute(
            "INSERT INTO settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        _c().commit()


def del_setting(key: str) -> None:
    with _lock:
        _c().execute("DELETE FROM settings WHERE key=?", (key,))
        _c().commit()


def flag(key: str, default: bool = True) -> bool:
    raw = get_setting(key)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "on", "да"}


def owner_id() -> int:
    if settings.owner_id:
        return settings.owner_id
    raw = get_setting("owner_id")
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def set_owner(user_id: int) -> None:
    if not owner_id():
        set_setting("owner_id", str(user_id))


def first_user_id() -> int | None:
    try:
        row = _c().execute("SELECT user_id FROM users ORDER BY first_seen LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def touch_user(user_id: int, chat_id: int, username: str | None = None, full_name: str | None = None) -> None:
    now = int(time.time())
    with _lock:
        _c().execute(
            """INSERT INTO users (user_id, username, full_name, chat_id, first_seen, last_seen)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username=excluded.username,
                 full_name=COALESCE(excluded.full_name, users.full_name),
                 chat_id=excluded.chat_id,
                 last_seen=excluded.last_seen""",
            (user_id, username, full_name, chat_id, now, now),
        )
        _c().execute(
            """INSERT INTO chats (owner_id, chat_id, title, type, username, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(owner_id, chat_id) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 title=COALESCE(excluded.title, chats.title)""",
            (owner_id() or user_id, chat_id, full_name, "private", username, now, now),
        )
        _c().commit()


def save_dialog(owner_id_: int, chat_id: int, message_id: int, role: str, text: str, ts: int | None = None) -> None:
    with _lock:
        _c().execute(
            """INSERT OR REPLACE INTO messages
               (owner_id, chat_id, message_id, sender_id, sender_name, chat_title, chat_type,
                ts, kind, text)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                owner_id_,
                chat_id,
                message_id,
                owner_id_ if role == "user" else 0,
                "user" if role == "user" else "bot",
                "Диалог",
                "private",
                ts or int(time.time()),
                "text",
                (text or "")[:4000],
            ),
        )
        _c().commit()


def history(owner_id_: int, chat_id: int, limit: int | None = None) -> list[tuple[str, str]]:
    limit = limit or settings.history_limit
    try:
        rows = _c().execute(
            """SELECT sender_name, text FROM messages
               WHERE owner_id=? AND chat_id=? AND text IS NOT NULL
               ORDER BY ts DESC, message_id DESC LIMIT ?""",
            (owner_id_, chat_id, limit),
        ).fetchall()
    except sqlite3.Error:
        return []
    out: list[tuple[str, str]] = []
    for row in reversed(list(rows)):
        role = "assistant" if row[0] == "bot" else "user"
        text = (row[1] or "").strip()
        if text:
            out.append((role, text))
    return out


def drop_history(owner_id_: int, chat_id: int) -> None:
    with _lock:
        _c().execute("DELETE FROM messages WHERE owner_id=? AND chat_id=?", (owner_id_, chat_id))
        _c().commit()


def stats(owner_id_: int | None = None) -> dict[str, int]:
    oid = owner_id() if owner_id_ is None else owner_id_
    result = {"messages": 0, "chats": 0, "deletions": 0}
    try:
        c = _c()
        result["messages"] = int(
            c.execute("SELECT COUNT(*) FROM messages WHERE owner_id=?", (oid,)).fetchone()[0]
        )
        result["chats"] = int(
            c.execute("SELECT COUNT(*) FROM chats WHERE owner_id=?", (oid,)).fetchone()[0]
        )
        result["deletions"] = int(
            c.execute("SELECT COUNT(*) FROM deletions WHERE owner_id=?", (oid,)).fetchone()[0]
        )
    except sqlite3.Error:
        pass
    return result


def row_count(table: str) -> int:
    try:
        return int(_c().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error:
        return 0
