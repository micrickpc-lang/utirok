from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import settings

MESSAGE_FIELDS = (
    "owner_id", "chat_id", "message_id", "conn_id", "chat_title", "chat_type",
    "sender_id", "sender_name", "sender_username", "ts", "kind",
    "text", "file_id", "file_path", "file_name", "mime", "extra",
)
DELETION_FIELDS = MESSAGE_FIELDS + ("deleted_at",)

MESSAGES_DDL = """
CREATE TABLE messages (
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
CREATE TABLE deletions (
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
CREATE TABLE chats (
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
CREATE INDEX IF NOT EXISTS idx_connections_user ON connections (user_id);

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


def _raw_setting(c: sqlite3.Connection, key: str) -> str | None:
    try:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except sqlite3.DatabaseError:
        return None
    return row[0] if row else None


def _legacy_owner(c: sqlite3.Connection) -> int:
    raw = _raw_setting(c, "owner_id") or str(settings.owner_id or "")
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def _ensure_tables(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)

    columns = _columns(c, "messages")
    if not columns:
        c.execute(MESSAGES_DDL)
    elif "owner_id" not in columns:
        owner = _legacy_owner(c)
        c.execute("ALTER TABLE messages RENAME TO _messages_legacy")
        c.execute(MESSAGES_DDL)
        fields = ", ".join(MESSAGE_FIELDS[1:])
        c.execute(
            f"INSERT OR REPLACE INTO messages (owner_id, {fields}) "
            f"SELECT ?, {fields} FROM _messages_legacy",
            (owner,),
        )
        c.execute("DROP TABLE _messages_legacy")

    columns = _columns(c, "deletions")
    if not columns:
        c.execute(DELETIONS_DDL)
    elif "owner_id" not in columns:
        owner = _legacy_owner(c)
        c.execute("ALTER TABLE deletions RENAME TO _deletions_legacy")
        c.execute(DELETIONS_DDL)
        fields = ", ".join(MESSAGE_FIELDS[1:])
        c.execute(
            f"INSERT OR REPLACE INTO deletions (id, owner_id, {fields}, deleted_at, notified) "
            f"SELECT id, ?, {fields}, deleted_at, notified FROM _deletions_legacy",
            (owner,),
        )
        c.execute("DROP TABLE _deletions_legacy")

    columns = _columns(c, "chats")
    if not columns:
        c.execute(CHATS_DDL)
    elif "owner_id" not in columns:
        owner = _legacy_owner(c)
        c.execute("ALTER TABLE chats RENAME TO _chats_legacy")
        c.execute(CHATS_DDL)
        c.execute(
            "INSERT OR REPLACE INTO chats "
            "(owner_id, chat_id, title, type, username, first_seen, last_seen) "
            "SELECT ?, chat_id, title, type, username, first_seen, last_seen FROM _chats_legacy",
            (owner,),
        )
        c.execute("DROP TABLE _chats_legacy")

    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_owner_ts ON messages (owner_id, ts)")
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_deletions_owner_deleted "
        "ON deletions (owner_id, deleted_at)"
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_deletions_owner_sender "
        "ON deletions (owner_id, sender_id)"
    )


def _migrate_settings(c: sqlite3.Connection) -> None:
    owner = _legacy_owner(c)
    if owner:
        now = int(time.time())
        persona = _raw_setting(c, "persona") or ""
        chat_id = _raw_setting(c, "owner_chat_id")
        c.execute(
            """INSERT INTO users (user_id, username, full_name, chat_id, first_seen, last_seen)
               VALUES (?, NULL, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 full_name=COALESCE(users.full_name, excluded.full_name),
                 chat_id=COALESCE(users.chat_id, excluded.chat_id),
                 last_seen=excluded.last_seen""",
            (owner, persona or None, int(chat_id) if chat_id and chat_id.isdigit() else None, now, now),
        )
        for old, new in (("notify", "notify"), ("save_media", "media")):
            value = _raw_setting(c, old)
            if value is not None:
                c.execute(
                    "INSERT OR IGNORE INTO user_settings (user_id, key, value) VALUES (?,?,?)",
                    (owner, new, value),
                )

        connection_id = _raw_setting(c, "business_connection_id") or ""
        if connection_id:
            c.execute(
                """INSERT OR IGNORE INTO connections
                   (connection_id, user_id, user_chat_id, full_name,
                    is_enabled, can_reply, created_at, updated_at)
                   VALUES (?,?,?,?,1,1,?,?)""",
                (connection_id, owner, int(chat_id) if chat_id and chat_id.isdigit() else None,
                 persona or None, now, now),
            )

    rows = c.execute(
        "SELECT key, value FROM settings "
        "WHERE key LIKE 'disc:%' OR key LIKE 'disc_title:%'"
    ).fetchall()
    for key, value in rows:
        prefix = "disc_title:" if key.startswith("disc_title:") else "disc:"
        rest = key[len(prefix):]
        if not rest or ":" in rest:
            continue
        c.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
            (f"{prefix}{owner}:{rest}", value),
        )
        c.execute("DELETE FROM settings WHERE key=?", (key,))


def init(path: str | Path | None = None) -> None:
    global _conn
    db_path = Path(path) if path else settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn = sqlite3.connect(str(db_path), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _ensure_tables(_conn)
        _migrate_settings(_conn)
        _conn.commit()


def _c() -> sqlite3.Connection:
    if _conn is None:
        init()
    assert _conn is not None
    return _conn


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None


def save_message(data: dict[str, Any]) -> None:
    columns = ",".join(MESSAGE_FIELDS)
    marks = ",".join("?" * len(MESSAGE_FIELDS))
    values = tuple(data.get(f) for f in MESSAGE_FIELDS)
    with _lock:
        c = _c()
        c.execute(
            f"INSERT OR REPLACE INTO messages ({columns}) VALUES ({marks})", values
        )
        c.commit()


def get_message(owner_id: int, chat_id: int, message_id: int) -> dict[str, Any] | None:
    with _lock:
        row = _c().execute(
            "SELECT * FROM messages WHERE owner_id=? AND chat_id=? AND message_id=?",
            (owner_id, chat_id, message_id),
        ).fetchone()
    return dict(row) if row else None


def upsert_chat(owner_id: int, chat_id: int, title: str | None, chat_type: str | None,
                username: str | None, ts: int) -> None:
    with _lock:
        c = _c()
        c.execute(
            """INSERT INTO chats
                 (owner_id, chat_id, title, type, username, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(owner_id, chat_id) DO UPDATE SET
                 title=excluded.title, type=excluded.type, username=excluded.username,
                 last_seen=excluded.last_seen""",
            (owner_id, chat_id, title, chat_type, username, ts, ts),
        )
        c.commit()


def get_chat(owner_id: int, chat_id: int) -> dict[str, Any] | None:
    with _lock:
        row = _c().execute(
            "SELECT * FROM chats WHERE owner_id=? AND chat_id=?", (owner_id, chat_id)
        ).fetchone()
    return dict(row) if row else None


def recent_chats(owner_id: int, limit: int = 12) -> list[dict[str, Any]]:
    with _lock:
        rows = _c().execute(
            "SELECT chat_id, title, type, username, last_seen FROM chats "
            "WHERE owner_id=? ORDER BY last_seen DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def add_deletion(data: dict[str, Any]) -> bool:
    columns = ",".join(DELETION_FIELDS)
    marks = ",".join("?" * len(DELETION_FIELDS))
    values = tuple(data.get(f) for f in DELETION_FIELDS)
    with _lock:
        c = _c()
        cur = c.execute(
            f"INSERT OR IGNORE INTO deletions ({columns}) VALUES ({marks})", values
        )
        c.commit()
        return cur.rowcount > 0


def fetch_deletions(
    owner_id: int | None = None, since: int | None = None, limit: int | None = None
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM deletions"
    where: list[str] = []
    params: list[Any] = []
    if owner_id is not None:
        where.append("owner_id=?")
        params.append(owner_id)
    if since:
        where.append("deleted_at >= ?")
        params.append(since)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY deleted_at DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    with _lock:
        rows = _c().execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def delete_detail(owner_id: int | None = None) -> dict[str, Any]:
    sql = "SELECT COUNT(*) AS n, MAX(deleted_at) AS t FROM deletions"
    params: tuple[Any, ...] = ()
    if owner_id is not None:
        sql += " WHERE owner_id=?"
        params = (owner_id,)
    with _lock:
        row = _c().execute(sql, params).fetchone()
    return {"total": row["n"] or 0, "last": row["t"]}


def stats(owner_id: int | None = None) -> dict[str, int]:
    where = "" if owner_id is None else " WHERE owner_id=?"
    params: tuple[Any, ...] = () if owner_id is None else (owner_id,)
    with _lock:
        c = _c()
        messages = c.execute(f"SELECT COUNT(*) FROM messages{where}", params).fetchone()[0]
        chats = c.execute(f"SELECT COUNT(*) FROM chats{where}", params).fetchone()[0]
        deletions = c.execute(f"SELECT COUNT(*) FROM deletions{where}", params).fetchone()[0]
    return {"messages": messages, "chats": chats, "deletions": deletions}


def mark_notified(owner_id: int, chat_id: int, message_id: int) -> None:
    with _lock:
        c = _c()
        c.execute(
            "UPDATE deletions SET notified=1 "
            "WHERE owner_id=? AND chat_id=? AND message_id=?",
            (owner_id, chat_id, message_id),
        )
        c.commit()


def get_setting(key: str, default: str | None = None) -> str | None:
    with _lock:
        row = _c().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with _lock:
        c = _c()
        c.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        c.commit()


def del_setting(key: str) -> None:
    with _lock:
        c = _c()
        c.execute("DELETE FROM settings WHERE key=?", (key,))
        c.commit()


def settings_prefix(prefix: str) -> dict[str, str]:
    with _lock:
        rows = _c().execute(
            "SELECT key, value FROM settings WHERE key LIKE ?", (prefix + "%",)
        ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def flag(key: str, default: bool = True) -> bool:
    value = get_setting(key)
    if value is None:
        return default
    return value == "1"


def get_pref(user_id: int, key: str, default: str | None = None) -> str | None:
    with _lock:
        row = _c().execute(
            "SELECT value FROM user_settings WHERE user_id=? AND key=?", (user_id, key)
        ).fetchone()
    return row["value"] if row else default


def set_pref(user_id: int, key: str, value: str) -> None:
    with _lock:
        c = _c()
        c.execute(
            "INSERT INTO user_settings (user_id, key, value) VALUES (?,?,?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
            (user_id, key, value),
        )
        c.commit()


def pref_flag(user_id: int, key: str, default: bool = False) -> bool:
    value = get_pref(user_id, key)
    if value is None:
        return default
    return value == "1"


def prefs(user_id: int) -> dict[str, str]:
    with _lock:
        rows = _c().execute(
            "SELECT key, value FROM user_settings WHERE user_id=?", (user_id,)
        ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def upsert_user(user_id: int, username: str | None, full_name: str | None,
                chat_id: int | None = None) -> None:
    now = int(time.time())
    with _lock:
        c = _c()
        c.execute(
            """INSERT INTO users (user_id, username, full_name, chat_id, first_seen, last_seen)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username=COALESCE(excluded.username, users.username),
                 full_name=COALESCE(excluded.full_name, users.full_name),
                 chat_id=COALESCE(excluded.chat_id, users.chat_id),
                 last_seen=excluded.last_seen""",
            (user_id, username, full_name, chat_id, now, now),
        )
        c.commit()


def get_user(user_id: int) -> dict[str, Any] | None:
    with _lock:
        row = _c().execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def first_user_id() -> int | None:
    with _lock:
        row = _c().execute(
            "SELECT user_id FROM users ORDER BY first_seen ASC, user_id ASC LIMIT 1"
        ).fetchone()
    return int(row["user_id"]) if row else None


def users_count() -> int:
    with _lock:
        return int(_c().execute("SELECT COUNT(*) FROM users").fetchone()[0])


def upsert_connection(
    connection_id: str,
    user_id: int,
    user_chat_id: int | None,
    username: str | None,
    full_name: str | None,
    is_enabled: bool,
    can_reply: bool,
    rights: str | None = None,
) -> None:
    now = int(time.time())
    with _lock:
        c = _c()
        c.execute(
            """INSERT INTO connections
                 (connection_id, user_id, user_chat_id, username, full_name,
                  is_enabled, can_reply, rights, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(connection_id) DO UPDATE SET
                 user_id=excluded.user_id,
                 user_chat_id=COALESCE(excluded.user_chat_id, connections.user_chat_id),
                 username=COALESCE(excluded.username, connections.username),
                 full_name=COALESCE(excluded.full_name, connections.full_name),
                 is_enabled=excluded.is_enabled,
                 can_reply=excluded.can_reply,
                 rights=excluded.rights,
                 updated_at=excluded.updated_at""",
            (connection_id, user_id, user_chat_id, username, full_name,
             int(is_enabled), int(can_reply), rights, now, now),
        )
        c.commit()


def get_connection(connection_id: str | None) -> dict[str, Any] | None:
    if not connection_id:
        return None
    with _lock:
        row = _c().execute(
            "SELECT * FROM connections WHERE connection_id=?", (connection_id,)
        ).fetchone()
    return dict(row) if row else None


def connections(user_id: int | None = None, enabled_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM connections"
    where: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        where.append("user_id=?")
        params.append(user_id)
    if enabled_only:
        where.append("is_enabled=1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC"
    with _lock:
        rows = _c().execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def disable_connection(connection_id: str) -> None:
    with _lock:
        c = _c()
        c.execute(
            "UPDATE connections SET is_enabled=0, updated_at=? WHERE connection_id=?",
            (int(time.time()), connection_id),
        )
        c.commit()
