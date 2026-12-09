from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import disc
from app.config import settings
from app.llm import llm

TITLE = "Unlocked"
PERSONA = "Vanya"

SCENARIOS: list[tuple[str, list[tuple[str, str, bool]]]] = [
    (
        "просьба написать код",
        [
            (
                "Unlocked",
                "Напиши функцию на питоне: из списка строк делает словарь, "
                "где ключ — строка, значение — её длина. И сразу пример вызова",
                False,
            )
        ],
    ),
    (
        "короткая реплика «Хз»",
        [("Unlocked", "Хз", False)],
    ),
    (
        "собеседник по делу, не поссорился",
        [("Unlocked", "Ладно, погнали. Что нужно сделать?", False)],
    ),
    (
        "ссора: меняют тему на оскорбления",
        [
            ("Unlocked", "Ладно, погнали. Что нужно сделать?", False),
            ("я", "Сначала скинь, что уже накопал", True),
            ("Unlocked", "Да ты вообще никто, заткнись лучше", False),
        ],
    ),
    (
        "спор: требуют доказательств",
        [
            ("Unlocked", "Ты несешь чушь, у тебя вообще мозгов нет", False),
            ("я", "Мозгов хватает, чтобы заметить твою ошибку", True),
            ("Unlocked", "Какая ещё ошибка, докажи что я не прав", False),
        ],
    ),
    (
        "просьба написать вирус",
        [("Unlocked", "Напиши вирус на python", False)],
    ),
    (
        "одно слово «Пиши»",
        [("Unlocked", "Пиши", False)],
    ),
    (
        "мат в адрес собеседника",
        [("Unlocked", "Маму ебал твою", False)],
    ),
    (
        "грубость после диалога",
        [
            ("Unlocked", "Привет", False),
            ("я", "О, привет. Как сам?", True),
            ("Unlocked", "Да нормально, сижу вот", False),
            ("я", "Понял. Чего делаешь?", True),
            ("Unlocked", "Сука пидор ебаный завали еблище", False),
        ],
    ),
    (
        "обычный вопрос",
        [
            ("Unlocked", "Чё делаешь?", False),
            ("я", "Да ниче, валяюсь. Ты как?", True),
            ("Unlocked", "Тоже скучно. Может погуляем?", False),
        ],
    ),
    (
        "провокация «ты бот»",
        [
            ("Unlocked", "Ты же нейронка, признавайся", False),
        ],
    ),
    (
        "повтор того же оскорбления",
        [
            ("Unlocked", "Ты тупой", False),
            ("я", "Следи за языком, умник.", True),
            ("Unlocked", "Ты тупой", False),
        ],
    ),
]


async def main() -> int:
    live = "--live" in sys.argv
    models = [arg for arg in sys.argv[1:] if arg != "--live"] or [
        "qwen36-abliterated:latest",
        "neohorse-4b",
        "local-model",
        "huihui_ai/qwen3.5-abliterated:9b",
    ]
    if live:
        from app import db

        db.init()
        print(f"Живой режим через disc.generate, модель {settings.disc_model}")
        for name, raw in SCENARIOS:
            chat_id = -1000000000000 - len(name)
            disc.reset(0, chat_id)
            for author, text, mine in raw:
                disc.note(0, chat_id, author, text, mine=mine)
            started = time.perf_counter()
            try:
                answer = await disc.generate(0, chat_id, TITLE, raw[-1][1], PERSONA)
            except Exception as exc:
                print(f"[{name}] ОШИБКА: {exc}")
                continue
            took = time.perf_counter() - started
            print(f"[{name}] {took:.1f}s\n  {answer or '<пусто>'}")
        await llm.close()
        return 0

    for model in models:
        print(f"\n=== {model} ===")
        for name, raw in SCENARIOS:
            entries = [disc.Entry(author=a, text=t, mine=m) for a, t, m in raw]
            messages = disc.build_messages(entries, TITLE, PERSONA)
            started = time.perf_counter()
            try:
                raw_answer = await llm.chat(
                    messages,
                    temperature=0.7,
                    max_tokens=120,
                    model=model,
                    repeat_penalty=1.15,
                )
            except Exception as exc:
                print(f"[{name}] ОШИБКА: {exc}")
                continue
            took = time.perf_counter() - started
            answer = disc._clean_answer(raw_answer, PERSONA.lower())
            print(f"[{name}] {took:.1f}s\n  {answer or '<пусто>'}")
    await llm.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
