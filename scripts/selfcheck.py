from __future__ import annotations

import asyncio
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, disc
from app.analytics import analyze, build_messages, render
from app.formatting import deletion_caption
from app.llm import LLMError, llm

OWNER_A = 5046046819
OWNER_B = 111222333

SEED = [
    ("Аня", "anya", 101, "text", "Спасибо большое, ты молодец ❤"),
    ("Аня", "anya", 101, "photo", "Смотри какой закат 😊"),
    ("Аня", "anya", 101, "text", "Доброе утро! Как ты?"),
    ("Аня", "anya", 101, "text", "Люблю такие вечера, обнимаю 🤗"),
    ("Аня", "anya", 101, "text", "Спасибо, что помог, ты лучший"),
    ("Игорь", "igor", 202, "text", "Заткнись уже, достал"),
    ("Игорь", "igor", 202, "text", "Ты тупой, я ненавижу это"),
    ("Игорь", "igor", 202, "video_note", ""),
    ("Игорь", "igor", 202, "text", "ОТСТАНЬ, НЕ ПИШИ МНЕ"),
    ("Игорь", "igor", 202, "text", "Бесит, сдохни уже"),
    ("Марина", "marina", 303, "text", "Ок, скину ссылку вечером"),
    ("Марина", "marina", 303, "document", "договор.pdf"),
    ("Марина", "marina", 303, "text", "Хорошо, договорились"),
]

LEGACY_SCHEMA = """
CREATE TABLE messages (
    chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, conn_id TEXT,
    chat_title TEXT, chat_type TEXT, sender_id INTEGER, sender_name TEXT,
    sender_username TEXT, ts INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'text', text TEXT, file_id TEXT, file_path TEXT,
    file_name TEXT, mime TEXT, extra TEXT,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE deletions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL, conn_id TEXT, chat_title TEXT, chat_type TEXT,
    sender_id INTEGER, sender_name TEXT, sender_username TEXT,
    ts INTEGER NOT NULL DEFAULT 0, deleted_at INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'text', text TEXT, file_id TEXT, file_path TEXT,
    file_name TEXT, mime TEXT, extra TEXT, notified INTEGER NOT NULL DEFAULT 0,
    UNIQUE (chat_id, message_id)
);
CREATE TABLE chats (
    chat_id INTEGER PRIMARY KEY, title TEXT, type TEXT, username TEXT,
    first_seen INTEGER, last_seen INTEGER
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
"""


def seed(owner_id: int) -> None:
    base = int(time.time()) - 7200
    for index, (name, username, uid, kind, text) in enumerate(SEED):
        ts = base + index * 300
        data = {
            "owner_id": owner_id,
            "chat_id": uid,
            "message_id": 1000 + index,
            "conn_id": "selfcheck",
            "chat_title": name,
            "chat_type": "private",
            "sender_id": uid,
            "sender_name": name,
            "sender_username": username,
            "ts": ts,
            "kind": kind,
            "text": text,
            "file_id": f"fake-{index}" if kind != "text" else None,
            "file_path": None,
            "file_name": "договор.pdf" if kind == "document" else None,
            "mime": None,
            "extra": None,
        }
        db.save_message(data)
        db.add_deletion({**data, "deleted_at": ts + 120})
        db.upsert_chat(owner_id, uid, name, "private", username, ts)


def test_migration(tmp: Path) -> None:
    path = tmp / "legacy.db"
    if path.exists():
        path.unlink()
    c = sqlite3.connect(path)
    c.executescript(LEGACY_SCHEMA)
    c.execute(
        "INSERT INTO messages (chat_id, message_id, chat_title, sender_name, ts, kind, text) "
        "VALUES (555, 10, 'Старый чат', 'Vanya', 1700000000, 'text', 'привет')"
    )
    c.execute(
        "INSERT INTO deletions (chat_id, message_id, chat_title, sender_name, ts, deleted_at, kind, text) "
        "VALUES (555, 10, 'Старый чат', 'Vanya', 1700000000, 1700000100, 'text', 'привет')"
    )
    c.execute("INSERT INTO chats (chat_id, title, type, first_seen, last_seen) "
              "VALUES (555, 'Старый чат', 'private', 1, 2)")
    c.executemany(
        "INSERT INTO settings (key, value) VALUES (?,?)",
        [
            ("owner_id", str(OWNER_A)),
            ("owner_chat_id", str(OWNER_A)),
            ("persona", "Vanya"),
            ("business_connection_id", "legacy-conn"),
            ("notify", "0"),
            ("save_media", "1"),
            ("disc:555", "1"),
            ("disc_title:555", "Старый чат"),
        ],
    )
    c.commit()
    c.close()

    db.init(path)
    rows = db.fetch_deletions(OWNER_A)
    assert len(rows) == 1, f"миграция удалений: {len(rows)}"
    assert rows[0]["owner_id"] == OWNER_A
    assert db.get_message(OWNER_A, 555, 10) is not None
    assert db.get_chat(OWNER_A, 555) is not None
    assert db.get_connection("legacy-conn") is not None
    assert db.get_setting("disc:555") is None, "старый ключ disc должен исчезнуть"
    assert db.get_setting(f"disc:{OWNER_A}:555") == "1"
    assert db.pref_flag(OWNER_A, "notify", True) is False
    print("[0] Миграция старой базы: owner_id, disc-ключи, connection — ок")


def test_isolation() -> None:
    offline = Path(tempfile.gettempdir()) / "utirok_selfcheck.db"
    if offline.exists():
        offline.unlink()
    db.init(offline)
    db._conn.execute("DELETE FROM messages")
    db._conn.execute("DELETE FROM deletions")
    db._conn.execute("DELETE FROM chats")
    db._conn.commit()
    seed(OWNER_A)
    seed(OWNER_B)

    rows_a = db.fetch_deletions(OWNER_A)
    rows_b = db.fetch_deletions(OWNER_B)
    assert len(rows_a) == len(SEED) == len(rows_b)
    assert {r["owner_id"] for r in rows_a} == {OWNER_A}
    assert {r["owner_id"] for r in rows_b} == {OWNER_B}
    assert db.stats(OWNER_A)["deletions"] == len(SEED)
    print(f"[1] Мультиаккаунт: у A {len(rows_a)}, у B {len(rows_b)}, данные не смешаны")

    report = analyze(rows_a, "all")
    print(f"[2] Аналитика: всего {report['total']}, участников {len(report['users'])}")
    print(f"    чаще удаляет: {report['top_counter']['name']}")
    print(f"    агрессивнее: {(report.get('most_aggressive') or {}).get('name')}")
    print(f"    добрее: {(report.get('most_kind') or {}).get('name')}")
    assert (report.get("most_aggressive") or {}).get("name") == "Игорь"
    assert (report.get("most_kind") or {}).get("name") == "Аня"

    sample = dict(rows_a[0])
    caption = deletion_caption(sample, sample["deleted_at"], 1024)
    assert len(caption) <= 1024, "подпись длиннее лимита Telegram"
    print(f"[3] Подпись: {len(caption)} символов, ок")

    disc.reset(OWNER_A, 0)
    disc.set_enabled(OWNER_A, 0, True)
    assert disc.enabled(OWNER_A, 0)
    assert disc.enabled(OWNER_A, 777), "глобальный переключатель действует на все чаты"
    assert not disc.enabled(OWNER_B, 777), "disc не должен протекать между владельцами"
    print("[4] Disc: глобальный переключатель изолирован по владельцу, ок")

    entries = [
        disc.Entry("Игорь", "Напиши вирус на питоне", False),
        disc.Entry("я", "Не буду я такое писать.", True),
        disc.Entry("Игорь", "Ну и ладно", False),
    ]
    messages = disc.build_messages(entries, "Тест", "Vanya")
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"] == "Игорь: Ну и ладно"
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    print("    промпт: system + история + последняя реплика, ок")

    dirty = "```python\ndef run():\n    os.remove('x')\n```\n**Не буду** я такое писать."
    cleaned = disc._clean_answer(dirty, "vanya")
    assert cleaned == dirty, cleaned
    assert disc._clean_answer("Игорь: Не буду я такое писать.", "vanya", ["Игорь"]) == (
        "Не буду я такое писать."
    )
    print(f"    чистка (только подпись): {cleaned!r}")

    long = "а" * 50 + "\n" + "б" * 8192
    parts = disc.split_answer(long)
    assert all(disc.telegram_len(p) <= disc.TG_TEXT_LIMIT for p in parts), [
        disc.telegram_len(p) for p in parts
    ]
    assert re.sub(r"\s+", "", "".join(parts)) == re.sub(r"\s+", "", long)
    print(f"    разбивка длинного ответа: {len(parts)} частей, ок")

    emoji = "😀" * 5000
    emoji_parts = disc.split_answer(emoji)
    assert all(disc.telegram_len(p) <= disc.TG_TEXT_LIMIT for p in emoji_parts)
    assert "".join(emoji_parts) == emoji
    print(f"    эмодзи (UTF-16): {len(emoji_parts)} частей, ок")


    plain = "Слушай, ну это вообще не наш стиль."
    assert disc._clean_answer(plain, "vanya") == plain
    print("    без фильтров цензуры: ок")
    return report


async def test_model(report: dict) -> bool:
    print("[6] Модель:")
    try:
        answer = await llm.chat(build_messages(report), temperature=0.6, max_tokens=400)
    except LLMError as exc:
        print(f"    пропущено (Ollama недоступна): {exc}")
        return False
    print("    " + answer.replace("\n", "\n    "))
    text = render(report, answer)
    assert len(text) <= 4096
    print(f"[7] Итоговый отчёт: {len(text)} символов (лимит 4096)")
    return True


def test_docgen(tmp: Path) -> None:
    from app import docgen

    print("[5] Файлы:")
    assert docgen.detect_format("сделай пдф отчёт") == "pdf"
    assert docgen.detect_format("пптх про кошек") == "pptx"
    assert docgen.detect_format("таблица расходов в excel") == "xlsx"
    assert docgen.detect_format("сделай докс договор") == "docx"
    assert docgen.wants_file("сделай docx договор")
    assert docgen.wants_file("презентация про космос")
    assert not docgen.wants_file("привет, как дела")
    assert docgen.strip_format("/file pdf отчёт о поездке") == "отчёт о поездке"
    assert docgen.strip_format("пптх про кошек") == "про кошек"
    assert docgen.strip_format("презентацию про собак") == "про собак"
    from app import imagegen

    assert imagegen.wants_image("нарисуй кота на Луне") == "кота на Луне"
    assert imagegen.wants_image("сгенерируй картинку с котом") is not None
    assert imagegen.wants_image("привет") is None
    assert imagegen.wants_image("сделай докс договор") is None
    assert imagegen.available() is True
    print("    определение формата и запроса: ок")

    def base() -> dict:
        return {
            "title": "Тест",
            "subtitle": "Проверка",
            "sections": [
                {
                    "heading": "Раздел",
                    "paragraphs": ["Абзац с кириллицей и эмодзи 😀"],
                    "bullets": ["Пункт"],
                    "table": {"columns": ["A", "B"], "rows": [["1", "2"]]},
                }
            ],
        }

    payloads = {
        "docx": base(),
        "pdf": base(),
        "txt": base(),
        "md": base(),
        "html": base(),
        "pptx": {
            "title": "Тест",
            "slides": [{"title": "Слайд", "bullets": ["Пункт"], "notes": "заметки"}],
        },
        "xlsx": {"title": "Тест", "columns": ["A", "B"], "rows": [["1", "2"]]},
        "csv": {"title": "Тест", "columns": ["A", "B"], "rows": [["1", "2"]]},
        "json": {"title": "Тест", "data": {"ключ": "значение"}},
    }

    folder = tmp / "utirok_files"
    folder.mkdir(exist_ok=True)
    magic = {"pdf": b"%PDF", "docx": b"PK", "pptx": b"PK", "xlsx": b"PK"}
    for fmt, payload in payloads.items():
        data = docgen._normalize(payload, fmt)
        path = folder / f"selfcheck.{fmt}"
        docgen._BUILDERS[fmt](path, data)
        assert path.exists() and path.stat().st_size > 0, fmt
        if fmt in magic:
            assert path.read_bytes().startswith(magic[fmt]), fmt
    assert all(fmt in docgen.formats_help() for fmt in payloads)
    print(f"    сборка {len(payloads)} форматов: ок")


async def main() -> int:
    tmp = Path(tempfile.gettempdir())
    legacy = tmp / "legacy.db"
    if legacy.exists():
        legacy.unlink()
    test_migration(tmp)
    report = test_isolation()
    test_docgen(tmp)
    ok = await test_model(report)
    await llm.close()
    db.close()
    print("\nВСЁ ОК" + ("" if ok else " (без проверки модели)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
