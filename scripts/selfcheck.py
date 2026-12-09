from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, docgen, trends, websearch
from app.config import settings
from app.handlers import chat
from app.llm import LLMError, llm

USER_A = 1001
USER_B = 2002


def test_db(tmp: Path) -> None:
    print("[0] База:")
    path = tmp / "selfcheck.db"
    path.unlink(missing_ok=True)
    db.init(path)

    db.set_setting("sample", "value")
    assert db.get_setting("sample") == "value"
    db.del_setting("sample")
    assert db.get_setting("sample") is None

    db.touch_user(USER_A, USER_A, "anya", "Аня")
    db.touch_user(USER_B, USER_B, "igor", "Игорь")
    for index, text in enumerate(["привет", "как дела", "хорошо"], start=1):
        db.save_dialog(USER_A, USER_A, index, "user" if index % 2 else "assistant", text)
    db.save_dialog(USER_B, USER_B, 1, "user", "секрет")

    history_a = db.history(USER_A, USER_A)
    history_b = db.history(USER_B, USER_B)
    assert [text for _, text in history_a] == ["привет", "как дела", "хорошо"], history_a
    assert [text for _, text in history_b] == ["секрет"], history_b
    assert history_a[0][0] == "user" and history_a[1][0] == "assistant"

    db.drop_history(USER_A, USER_A)
    assert db.history(USER_A, USER_A) == []
    assert db.history(USER_B, USER_B) == [("user", "секрет")]

    stats = db.stats(USER_A)
    assert stats["messages"] == 0 and stats["chats"] == 1
    print(f"    история изолирована по пользователям, ок")

    long = "а" * 50 + "\n" + "б" * 8192
    parts = chat.split_answer(long)
    assert all(len(part) <= 4000 for part in parts), [len(part) for part in parts]
    assert "".join(parts).replace("\n", "") == long.replace("\n", "")
    emoji = "😀" * 3000
    assert all(len(part) <= 4000 for part in chat.split_answer(emoji))
    print(f"    разбивка ответа: {len(parts)} частей, ок")

    assert chat.needs_search("какой курс доллара сегодня")
    assert chat.needs_search("когда выходит следующий iPhone?")
    assert not chat.needs_search("привет, как дела")
    assert not chat.needs_search("сделай договор аренды")
    print("    поиск включается только для вопросов, ок")

    assert trends.wants_trends("какие мемы сейчас в тренде")
    assert trends.wants_trends("что сейчас в тиктоке")
    assert not trends.wants_trends("привет, как дела")
    assert not trends.wants_trends("сделай договор аренды")
    print("    тренды определяются по запросу, ок")


def test_files(tmp: Path) -> None:
    print("[1] Файлы:")
    assert docgen.detect_format("сделай пдф отчёт") == "pdf"
    assert docgen.detect_format("пптх про кошек") == "pptx"
    assert docgen.detect_format("сделай сайт для кофейни") == "site"
    assert docgen.detect_format("презентация про сайт") == "pptx"
    assert docgen.wants_file("сделай договор в word")
    assert docgen.wants_file("скинь таблицу расходов в excel")
    assert not docgen.wants_file("привет, как дела")
    assert docgen.strip_format("/file pdf отчёт о поездке") == "отчёт о поездке"
    print("    определение формата: ок")

    base = {
        "title": "Тест",
        "subtitle": "Проверка",
        "sections": [
            {
                "heading": "Раздел",
                "paragraphs": ["Абзац с кириллицей 😀"],
                "bullets": ["Пункт"],
                "table": {"columns": ["A", "B"], "rows": [["1", "2"]]},
            }
        ],
    }
    payloads = {
        "docx": base,
        "pdf": base,
        "txt": base,
        "md": base,
        "html": base,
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
    assert all(fmt in docgen.formats_help() for fmt in (*payloads, "site"))
    print(f"    сборка {len(payloads)} форматов: ок")

    from app import sitegen

    site = sitegen._normalize(sitegen._fallback("сайт для кофейни"), "сайт для кофейни")
    site_dir = folder / "site"
    sitegen._render(site, site_dir, {"hero": None, "about": None, "services": None, "gallery": [], "all": []})
    pages = sorted(p.name for p in site_dir.glob("*.html"))
    assert pages == [
        "about.html",
        "contact.html",
        "gallery.html",
        "index.html",
        "services.html",
        "sources.html",
    ], pages
    index = (site_dir / "index.html").read_text(encoding="utf-8")
    assert all(page in index for page in pages if page != "index.html")
    assert (site_dir / "assets" / "css" / "style.css").stat().st_size > 4000
    print("    сайт: 6 страниц, стили и скрипты: ок")


async def test_web() -> None:
    print("[2] Поиск в интернете:")
    if not settings.web_search:
        print("    выключен в .env")
        return
    results = await websearch.search("курс доллара к рублю сегодня", 4)
    if not results:
        print("    пропущено (поисковики недоступны)")
        return
    for item in results[:3]:
        print(f"    {item['title'][:56]} · {item['url'][:56]}")
    page = await websearch.read_page(results[0]["url"], limit=600)
    print(f"    страница: {len(page)} символов")

    text, sources = await trends.context()
    print(f"    тренды: {len(text)} символов, {len(sources)} источников")
    assert text and sources


async def test_model() -> bool:
    print("[3] Модель:")
    try:
        answer = await llm.chat(
            [
                {"role": "system", "content": "Отвечай коротко."},
                {"role": "user", "content": "Скажи одно слово: ок"},
            ],
            temperature=0.2,
            max_tokens=40,
        )
    except LLMError as exc:
        print(f"    пропущено (Ollama недоступна): {exc}")
        return False
    print(f"    ответ: {answer[:80]}")
    assert answer.strip()
    return True


async def main() -> int:
    tmp = Path(tempfile.gettempdir())
    test_db(tmp)
    test_files(tmp)
    await test_web()
    ok = await test_model()
    await llm.close()
    db.close()
    print("\nВСЁ ОК" + ("" if ok else " (без проверки модели)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
