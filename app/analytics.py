from __future__ import annotations

import re
from collections import Counter
from datetime import datetime

from .formatting import esc, kind_label, truncate

PERIODS: dict[str, int | None] = {"all": None, "7": 7, "30": 30}
PERIOD_LABELS = {
    "all": "всё время",
    "7": "последние 7 дней",
    "30": "последние 30 дней",
}

PROFANE = re.compile(
    r"нахуй|хуй|хуя|хуе|хуё|пизд|бля|блят|еб[аоё]н|ебат|ебу|долбо[её]б|у[её]б|"
    r"пидор|пидорас|гандон|мраз|твар|шлюх|мудак|мудил|коз[её]л|сук[аи]|"
    r"заткнись|тупой|тупая|тупые|идиот|дебил|кретин|дурак|дура\b|ненавижу|"
    r"бесит|достал|надоел|отстань|пош[её]л ты|трахал|завали",
    re.I,
)
SEVERE = re.compile(
    r"сдохни|сдохнуть|убью|прибью|убить тебя|зарежу|повесься|чтоб ты сдох", re.I
)
KIND = re.compile(
    r"спасиб|пожалуйст|любл|любим|обнима|скуча|молодец|умниц|лучш|крут|"
    r"доброе утро|спокойной ночи|береги себя|целую|❤|😊|🥰|😘|🤗|💋|☀",
    re.I,
)

AI_SYSTEM = (
    "Ты — аналитик переписок в Telegram. По статистике удалённых сообщений ты делаешь "
    "короткий живой разбор. Опирайся только на приведённые данные, не выдумывай факты и имена. "
    "Это личные чаты владельца бота: не называй собеседников ботами, спамерами или рекламой, "
    "не придумывай, о чём они переписывались, и не пересказывай примеры — цитируй их только как есть. "
    "Если данных мало, честно скажи, что выводы осторожные. "
    "Пиши по-русски, простым языком, 6–10 строк, без markdown-таблиц и без вступлений вроде «Конечно»."
)


def _scores(texts: list[str]) -> dict[str, float]:
    profane = severe = kind = 0
    caps = excl = 0
    total = 0
    for text in texts:
        profane += len(PROFANE.findall(text))
        severe += len(SEVERE.findall(text))
        kind += len(KIND.findall(text))
        caps += sum(1 for word in text.split() if len(word) >= 4 and word.isupper())
        excl += text.count("!")
        total += len(text)
    n = max(1, len(texts))
    caps_rate = caps / max(1.0, total / 100.0)
    aggr = (profane + severe * 2.5) / n * 8 + caps_rate * 1.5 + (excl / n) * 0.5
    return {
        "aggr": round(min(10.0, aggr), 1),
        "kind": round(min(10.0, kind / n * 8), 1),
    }


def analyze(rows: list[dict], period: str = "all") -> dict:
    total = len(rows)
    users: dict[int, dict] = {}
    kinds: Counter = Counter()
    ts_min = ts_max = None

    for row in rows:
        uid = row.get("sender_id") or 0
        kinds[row.get("kind") or "other"] += 1
        user = users.get(uid)
        if user is None:
            user = users[uid] = {
                "id": uid,
                "name": row.get("sender_name") or "Без имени",
                "username": row.get("sender_username"),
                "count": 0,
                "kinds": Counter(),
                "texts": [],
                "night": 0,
            }
        user["count"] += 1
        user["kinds"][row.get("kind") or "other"] += 1
        text = (row.get("text") or "").strip()
        if text:
            user["texts"].append(text)
        ts = int(row.get("ts") or 0)
        if ts:
            if 0 <= datetime.fromtimestamp(ts).hour < 6:
                user["night"] += 1
            ts_min = ts if ts_min is None else min(ts_min, ts)
            ts_max = ts if ts_max is None else max(ts_max, ts)

    out: list[dict] = []
    for user in users.values():
        scores = _scores(user["texts"])
        user["share"] = round(100 * user["count"] / total, 1) if total else 0.0
        user["avg_len"] = (
            int(sum(len(t) for t in user["texts"]) / len(user["texts"])) if user["texts"] else 0
        )
        user["aggr"] = scores["aggr"]
        user["kind"] = scores["kind"]
        user["samples"] = [truncate(t.replace("\n", " "), 150) for t in user["texts"][:5]]
        out.append(user)

    out.sort(key=lambda u: (-u["count"], u["name"].lower()))
    top = out[0] if out else None
    aggr = _best(out, "aggr")
    kind = _best(out, "kind")

    return {
        "total": total,
        "period": PERIOD_LABELS.get(period, period),
        "users": out,
        "kinds": kinds,
        "ts_min": ts_min,
        "ts_max": ts_max,
        "top_counter": top,
        "most_aggressive": aggr,
        "most_kind": kind,
    }


def _best(users: list[dict], key: str) -> dict | None:
    pool = [u for u in users if u["count"] >= 2 and u[key] >= 0.5]
    return max(pool, key=lambda u: u[key]) if pool else None


def build_messages(report: dict) -> list[dict[str, str]]:
    lines = [
        f"Всего удалённых сообщений: {report['total']}. Собеседников: {len(report['users'])}.",
        f"Период: {report['period']}.",
        "",
        "Данные по собеседникам:",
    ]
    for i, user in enumerate(report["users"][:6], 1):
        kinds = ", ".join(f"{k}×{v}" for k, v in user["kinds"].most_common())
        handle = f" @{user['username']}" if user.get("username") else ""
        lines.append(
            f"{i}. {user['name']}{handle} — {user['count']} удалений ({user['share']}%); "
            f"типы: {kinds}; средняя длина {user['avg_len']} симв.; "
            f"ночью {user['night']}; агрессия {user['aggr']}/10; доброта {user['kind']}/10"
        )
        for sample in user["samples"][:4]:
            lines.append(f"   пример: «{sample}»")

    facts = []
    top = report.get("top_counter")
    if top:
        facts.append(
            f"- Чаще всех удаляет: {top['name']} — {top['count']} из {report['total']} ({top['share']}%)."
        )
    if report.get("most_aggressive"):
        user = report["most_aggressive"]
        facts.append(f"- Самый агрессивный по лексике: {user['name']} — {user['aggr']}/10.")
    if report.get("most_kind"):
        user = report["most_kind"]
        facts.append(f"- Самый добрый по лексике: {user['name']} — {user['kind']}/10.")
    if facts:
        lines += ["", "Ключевые факты (посчитаны автоматически, доверяй им):"] + facts

    lines += [
        "",
        "Напиши разбор: 1) кто чаще удаляет и что это значит; 2) кто агрессивнее и почему; "
        "3) кто добрее и почему; 4) короткий общий вывод. Без воды.",
    ]
    return [
        {"role": "system", "content": AI_SYSTEM},
        {"role": "user", "content": "\n".join(lines)},
    ]


def render(report: dict, ai_text: str | None = None) -> str:
    if not report["total"]:
        return (
            "Ассистент\n\nУдалённых сообщений нет.\n"
            "Подключите Business, и бот начнёт собирать удалённое."
        )

    lines = ["Ассистент: разбор удалённых", ""]
    lines.append(
        f"Всего удалено: {report['total']} · "
        f"собеседников: {len(report['users'])}"
    )
    if report.get("period"):
        lines.append(f"Период: {esc(report['period'])}")

    top = report.get("top_counter")
    if top:
        lines.append(f"Чаще удаляет: {esc(top['name'])} — {top['count']} ({top['share']}%)")
    if report.get("most_aggressive"):
        user = report["most_aggressive"]
        lines.append(f"Агрессивнее: {esc(user['name'])} ({user['aggr']}/10)")
    if report.get("most_kind"):
        user = report["most_kind"]
        lines.append(f"Добрее: {esc(user['name'])} ({user['kind']}/10)")

    lines += ["", "По собеседникам:"]
    for user in report["users"][:8]:
        kinds = ", ".join(f"{kind_label(k)} {v}" for k, v in user["kinds"].most_common(3))
        lines.append(
            f"{esc(user['name'])} — {user['count']} ({user['share']}%) · {kinds} · "
            f"агрессия {user['aggr']} · доброта {user['kind']}"
        )

    if ai_text:
        lines += ["", "Разбор:", esc(ai_text)]

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "…"
    return text
