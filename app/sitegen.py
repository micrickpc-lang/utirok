from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
import zipfile
from datetime import datetime
from html import escape
from pathlib import Path

from . import webimages
from .config import settings
from .llm import LLMError, llm

log = logging.getLogger(__name__)

PAGES = (
    ("about", "О нас", "about.html"),
    ("services", "Услуги", "services.html"),
    ("gallery", "Галерея", "gallery.html"),
    ("contact", "Контакты", "contact.html"),
)

NAV = (
    ("index.html", "Главная"),
    ("about.html", "О нас"),
    ("services.html", "Услуги"),
    ("gallery.html", "Галерея"),
    ("contact.html", "Контакты"),
)

SCHEMA = (
    '{"title":"Название","tagline":"Слоган","description":"2-3 предложения",'
    '"accent":"#4f8cff","hero_query":"english photo query",'
    '"services":[{"title":"Услуга","text":"Описание"}],'
    '"advantages":[{"title":"Преимущество","text":"Описание"}],'
    '"stats":[{"value":"12","suffix":"+","label":"показатель"}],'
    '"pages":[{"slug":"about","nav":"О нас","title":"Заголовок","lead":"Подзаголовок",'
    '"paragraphs":["абзац"],"bullets":["пункт"],"image_query":"english photo query"}],'
    '"gallery_queries":["english photo query"],'
    '"contacts":{"phone":"+7 ...","email":"mail@site.ru","address":"Город, улица",'
    '"telegram":"@name","hours":"Пн-Пт 10:00-19:00"}}'
)

SYSTEM = (
    "Ты — веб-дизайнер и копирайтер. Сделай контент для полноценного "
    "многостраничного сайта. Верни ТОЛЬКО валидный JSON без markdown, "
    "без пояснений и без текста до/после JSON.\n"
    f"Схема: {SCHEMA}\n"
    "Правила: 5–8 услуг, 4 преимущества, 4 показателя, ровно 6 запросов для галереи. "
    "В pages обязательно добавь 4 страницы со slug about, services, gallery, contact. "
    "На каждой странице 2–4 абзаца и 3–6 пунктов, если это уместно. "
    "image_query и gallery_queries — короткие запросы на английском для поиска фото. "
    "accent — цвет в формате #RRGGBB. Пиши по-русски, живо и по существу запроса. "
    "Не упоминай, что ты ИИ. Не используй markdown и эмодзи."
)


def _text(value, limit: int = 400) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _list(value, limit: int = 12) -> list:
    if isinstance(value, list):
        return value[:limit]
    return []


def _extract_json(text: str) -> dict:
    value = (text or "").strip()
    value = re.sub(r"^```(?:json)?\s*", "", value, flags=re.I)
    value = re.sub(r"\s*```$", "", value)
    start = value.find("{")
    end = value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("нет JSON")
    value = re.sub(r",\s*([}\]])", r"\1", value[start : end + 1])
    data = json.loads(value)
    if not isinstance(data, dict):
        raise ValueError("JSON не объект")
    return data


def _fallback(prompt: str) -> dict:
    topic = _text(prompt, 90) or "Современный проект"
    title = topic[0].upper() + topic[1:]
    return {
        "title": title,
        "tagline": "Просто, понятно и с вниманием к деталям",
        "description": (
            f"{title}. Мы собрали понятный сайт о проекте: что мы делаем, "
            "как проходят этапы работы и как связаться с нами."
        ),
        "accent": "#4f8cff",
        "hero_query": f"{topic} modern",
        "services": [
            {"title": "Консультация", "text": "Обсуждаем задачу, цели и ожидаемый результат."},
            {"title": "Подготовка", "text": "Собираем материалы и составляем понятный план."},
            {"title": "Реализация", "text": "Делаем работу поэтапно и показываем промежуточный результат."},
            {"title": "Поддержка", "text": "Отвечаем на вопросы и помогаем после запуска."},
        ],
        "advantages": [
            {"title": "Понятный процесс", "text": "Вы всегда знаете, что происходит и что будет дальше."},
            {"title": "Внимание к деталям", "text": "Продумываем содержание, структуру и оформление."},
            {"title": "Сроки", "text": "Планируем этапы заранее и держим договорённости."},
            {"title": "Связь", "text": "Остаёмся на связи и отвечаем на вопросы."},
        ],
        "stats": [
            {"value": "5", "suffix": "", "label": "страниц сайта"},
            {"value": "100", "suffix": "%", "label": "адаптивность"},
            {"value": "24", "suffix": "/7", "label": "доступность"},
            {"value": "01", "suffix": "", "label": "понятный процесс"},
        ],
        "pages": [],
        "gallery_queries": [
            f"{topic} photo",
            f"{topic} interior",
            f"{topic} details",
            "modern workspace",
            "city lights",
            "minimal design",
        ],
        "contacts": {},
    }


def _page_defaults(slug: str, site: dict) -> dict:
    title = site["title"]
    if slug == "about":
        return {
            "title": "О нас",
            "lead": f"Коротко о {title.lower()}",
            "paragraphs": [
                f"{title} — это проект, в котором важны понятная подача и аккуратная реализация.",
                "Мы ценим открытый диалог: сначала разбираемся в задаче, затем предлагаем решение и показываем результат.",
            ],
            "bullets": [
                "Обсуждаем цели и детали",
                "Предлагаем понятный план",
                "Показываем промежуточный результат",
                "Помогаем после запуска",
            ],
            "image_query": "team working modern office",
        }
    if slug == "services":
        return {
            "title": "Услуги",
            "lead": "Что можно заказать",
            "paragraphs": [
                "Выберите направление или опишите задачу своими словами — мы предложим подходящий формат.",
            ],
            "bullets": [],
            "image_query": "business meeting modern office",
        }
    if slug == "gallery":
        return {
            "title": "Галерея",
            "lead": "Несколько кадров по теме",
            "paragraphs": [
                "Подборка фотографий помогает показать настроение и детали проекта.",
            ],
            "bullets": [],
            "image_query": "modern design details",
        }
    return {
        "title": "Контакты",
        "lead": "Свяжитесь удобным способом",
        "paragraphs": [
            "Напишите в форме или используйте контакты ниже. Ответим в рабочее время.",
        ],
        "bullets": [],
        "image_query": "city street evening",
    }


def _normalize(spec: dict, prompt: str) -> dict:
    base = _fallback(prompt)
    site = {"title": _text(spec.get("title")) or base["title"]}
    site["title"] = site["title"][:120]
    site["tagline"] = _text(spec.get("tagline"), 200) or base["tagline"]
    site["description"] = _text(spec.get("description"), 600) or base["description"]
    accent = _text(spec.get("accent"), 7).lower()
    site["accent"] = accent if re.fullmatch(r"#[0-9a-f]{6}", accent) else base["accent"]
    site["hero_query"] = _text(spec.get("hero_query"), 120) or base["hero_query"]

    services = []
    for item in _list(spec.get("services"), 8):
        if not isinstance(item, dict):
            continue
        name = _text(item.get("title"), 80)
        text = _text(item.get("text"), 300)
        if name:
            services.append({"title": name, "text": text or "Подробности обсудим при обращении."})
    site["services"] = services or base["services"]

    advantages = []
    for item in _list(spec.get("advantages"), 6):
        if not isinstance(item, dict):
            continue
        name = _text(item.get("title"), 80)
        text = _text(item.get("text"), 300)
        if name:
            advantages.append({"title": name, "text": text})
    site["advantages"] = advantages or base["advantages"]

    stats = []
    for item in _list(spec.get("stats"), 4):
        if not isinstance(item, dict):
            continue
        value = _text(item.get("value"), 12)
        if not value:
            continue
        stats.append(
            {
                "value": value,
                "suffix": _text(item.get("suffix"), 8),
                "label": _text(item.get("label"), 80),
            }
        )
    site["stats"] = stats or base["stats"]

    raw_pages = {}
    for item in _list(spec.get("pages"), 12):
        if isinstance(item, dict):
            slug = _text(item.get("slug"), 30).lower()
            if slug:
                raw_pages[slug] = item
    pages = []
    for slug, nav, _filename in PAGES:
        item = raw_pages.get(slug) or {}
        default = _page_defaults(slug, site)
        paragraphs = [_text(p, 900) for p in _list(item.get("paragraphs"), 6) if _text(p, 900)]
        bullets = [_text(b, 300) for b in _list(item.get("bullets"), 8) if _text(b, 300)]
        pages.append(
            {
                "slug": slug,
                "nav": nav,
                "title": _text(item.get("title"), 140) or default["title"],
                "lead": _text(item.get("lead"), 300) or default["lead"],
                "paragraphs": paragraphs or default["paragraphs"],
                "bullets": bullets or default["bullets"],
                "image_query": _text(item.get("image_query"), 120) or default["image_query"],
            }
        )
    site["pages"] = pages

    gallery = [_text(q, 120) for q in _list(spec.get("gallery_queries"), 8) if _text(q, 120)]
    for item in base["gallery_queries"]:
        if len(gallery) >= 6:
            break
        if item not in gallery:
            gallery.append(item)
    site["gallery_queries"] = gallery[:6]

    contacts = spec.get("contacts") if isinstance(spec.get("contacts"), dict) else {}
    site["contacts"] = {
        key: _text(contacts.get(key), 160)
        for key in ("phone", "email", "address", "telegram", "hours")
        if _text(contacts.get(key), 160)
    }
    return site


async def build_spec(prompt: str) -> dict:
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ]
    try:
        raw = await llm.chat(
            messages,
            temperature=0.55,
            max_tokens=settings.spec_max_tokens,
            repeat_penalty=1.02,
        )
        spec = _extract_json(raw)
    except (LLMError, ValueError, TypeError) as exc:
        log.warning("SiteGen: контент из модели не получен (%s), использую шаблон", exc)
        spec = _fallback(prompt)
    return _normalize(spec, prompt)


def _numbers(site: dict) -> str:
    parts = []
    for index, item in enumerate(site["stats"]):
        value = escape(item["value"])
        suffix = escape(item["suffix"])
        label = escape(item["label"])
        numeric = re.sub(r"[^\d.]", "", item["value"])
        attr = f' data-count="{escape(numeric)}"' if numeric and numeric != item["value"] else ""
        parts.append(
            f'<div class="stat reveal" data-delay="{index * 70}">'
            f'<strong{attr}>{value}<span>{suffix}</span></strong>'
            f'<span class="stat-label">{label}</span></div>'
        )
    return '<div class="stats">' + "".join(parts) + "</div>"


def _picture(image: webimages.WebImage | None, css: str, alt: str, eager: bool = False) -> str:
    if image is not None:
        loading = "eager" if eager else "lazy"
        return (
            f'<img class="{css}" src="assets/img/{escape(image.path.name)}" '
            f'alt="{escape(alt)}" loading="{loading}" decoding="async">'
        )
    return f'<div class="{css} ph" role="img" aria-label="{escape(alt)}"></div>'


def _service_cards(site: dict) -> str:
    cards = []
    for index, item in enumerate(site["services"]):
        cards.append(
            f'<article class="card service-card reveal" data-delay="{index * 60}">'
            f'<span class="card-num">{index + 1:02d}</span>'
            f'<h3>{escape(item["title"])}</h3>'
            f'<p>{escape(item["text"])}</p>'
            '<a class="text-link" href="contact.html">Обсудить <span>→</span></a>'
            "</article>"
        )
    return '<div class="grid services">' + "".join(cards) + "</div>"


def _advantages(site: dict) -> str:
    check = (
        '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" '
        'stroke="currentColor" stroke-width="2"><path d="M20 6 9 17l-5-5"/></svg>'
    )
    items = []
    for index, item in enumerate(site["advantages"]):
        items.append(
            f'<div class="feature reveal" data-delay="{index * 60}">'
            f'<span class="feature-icon">{check}</span>'
            f'<h3>{escape(item["title"])}</h3>'
            f'<p>{escape(item["text"])}</p></div>'
        )
    return '<div class="grid features">' + "".join(items) + "</div>"


def _gallery(site: dict, images: list[webimages.WebImage], limit: int = 6) -> str:
    items = []
    for index in range(limit):
        image = images[index] if index < len(images) else None
        caption = escape(image.title if image else "Подборка по теме")
        if image is not None:
            inner = (
                f'<img src="assets/img/{escape(image.path.name)}" alt="{caption}" '
                'loading="lazy" decoding="async">'
            )
            classes = "gallery-item"
            open_attr = ' data-lightbox="1"'
        else:
            inner = '<div class="ph gallery-ph"></div>'
            classes = "gallery-item placeholder"
            open_attr = ""
        items.append(
            f'<figure class="{classes} reveal" data-delay="{index * 50}"{open_attr}>'
            f"{inner}<figcaption class=\"gallery-caption\">{caption}</figcaption></figure>"
        )
    return '<div class="gallery-grid">' + "".join(items) + "</div>"


def _header(site: dict, active: str) -> str:
    links = []
    for href, label in NAV:
        cls = ' class="active"' if href == active else ""
        links.append(f'<a href="{href}"{cls}>{label}</a>')
    mark = escape(site["title"][:1].upper() or "S")
    return (
        '<header class="site-header" id="header">'
        '<div class="container header-inner">'
        f'<a class="logo" href="index.html"><span class="logo-mark">{mark}</span>'
        f'<span class="logo-text">{escape(site["title"])}</span></a>'
        '<nav class="nav" id="nav">' + "".join(links) + "</nav>"
        '<div class="header-actions">'
        '<button class="icon-btn theme-btn" id="theme" type="button" aria-label="Сменить тему">'
        '<svg class="icon-sun" viewBox="0 0 24 24" width="20" height="20" fill="none" '
        'stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="4"></circle>'
        '<path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2'
        'M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>'
        '<svg class="icon-moon" viewBox="0 0 24 24" width="20" height="20" fill="none" '
        'stroke="currentColor" stroke-width="2"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3'
        'a6.5 6.5 0 0 0 9.8 9.8Z"/></svg>'
        "</button>"
        '<a class="btn btn-small btn-primary hide-mobile" href="contact.html">Связаться</a>'
        '<button class="burger" id="burger" type="button" aria-label="Меню" aria-expanded="false">'
        "<span></span><span></span><span></span></button>"
        "</div></div></header>"
    )


def _contacts(site: dict) -> str:
    contacts = site["contacts"]
    rows = []
    labels = {
        "phone": "Телефон",
        "email": "Email",
        "address": "Адрес",
        "telegram": "Telegram",
        "hours": "Часы работы",
    }
    if contacts.get("phone"):
        rows.append((labels["phone"], contacts["phone"], f"tel:{contacts['phone']}"))
    if contacts.get("email"):
        rows.append((labels["email"], contacts["email"], f"mailto:{contacts['email']}"))
    if contacts.get("telegram"):
        user = contacts["telegram"].lstrip("@")
        rows.append((labels["telegram"], contacts["telegram"], f"https://t.me/{user}"))
    if contacts.get("address"):
        rows.append((labels["address"], contacts["address"], ""))
    if contacts.get("hours"):
        rows.append((labels["hours"], contacts["hours"], ""))
    if not rows:
        rows = [("Связь", "Напишите через форму на этой странице", "#form")]
    cards = []
    for index, (label, value, link) in enumerate(rows):
        body = f'<a href="{escape(link, quote=True)}">{escape(value)}</a>' if link else escape(value)
        cards.append(
            f'<div class="contact-card reveal" data-delay="{index * 60}">'
            f'<span>{escape(label)}</span><strong>{body}</strong></div>'
        )
    return '<div class="contact-cards">' + "".join(cards) + "</div>"


def _footer(site: dict) -> str:
    links = "".join(f'<a href="{href}">{label}</a>' for href, label in NAV[1:])
    year = datetime.now().year
    return (
        '<footer class="site-footer">'
        '<div class="container footer-grid">'
        '<div class="footer-brand">'
        f'<a class="logo" href="index.html"><span class="logo-mark">'
        f'{escape(site["title"][:1].upper() or "S")}</span>'
        f'<span class="logo-text">{escape(site["title"])}</span></a>'
        f'<p>{escape(site["tagline"])}</p></div>'
        f'<nav class="footer-nav">{links}</nav>'
        '<div class="footer-meta">'
        f'<a href="sources.html">Источники фотографий</a>'
        f'<span>© {year} {escape(site["title"])}</span>'
        "</div></div></footer>"
    )


def _layout(site: dict, active: str, title: str, description: str, content: str) -> str:
    return (
        "<!doctype html><html lang=\"ru\" data-theme=\"dark\"><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} — {escape(site['title'])}</title>"
        f'<meta name="description" content="{escape(description, quote=True)}">'
        '<link rel="icon" href="assets/img/favicon.svg" type="image/svg+xml">'
        '<link rel="stylesheet" href="assets/css/style.css">'
        "<script>try{var t=localStorage.getItem('theme');if(t)document.documentElement.dataset.theme=t}catch(e){}</script>"
        "</head><body>"
        f"{_header(site, active)}"
        f"<main>{content}</main>"
        f"{_footer(site)}"
        '<div class="lightbox" id="lightbox" aria-hidden="true">'
        '<button class="lightbox-close" id="lightbox-close" aria-label="Закрыть">×</button>'
        '<img id="lightbox-img" alt="">'
        '<p id="lightbox-caption"></p></div>'
        '<script src="assets/js/main.js"></script></body></html>'
    )


def _page_intro(page: dict) -> str:
    return (
        '<section class="page-hero"><div class="container">'
        f'<span class="eyebrow reveal">{escape(page["nav"])}</span>'
        f'<h1 class="reveal">{escape(page["title"])}</h1>'
        f'<p class="lead reveal">{escape(page["lead"])}</p>'
        "</div></section>"
    )


def _paragraphs(page: dict) -> str:
    return "".join(f'<p class="reveal">{escape(p)}</p>' for p in page["paragraphs"])


def _bullets(page: dict) -> str:
    if not page["bullets"]:
        return ""
    items = "".join(f"<li>{escape(item)}</li>" for item in page["bullets"])
    return f'<ul class="checklist reveal">{items}</ul>'


def _index_page(site: dict, images: dict) -> str:
    page = next(p for p in site["pages"] if p["slug"] == "about")
    gallery = images["gallery"]
    hero = images["hero"]
    content = (
        '<section class="hero">'
        f'<div class="hero-media" id="hero-media">{_picture(hero, "hero-img", site["title"], eager=True)}</div>'
        '<div class="hero-overlay"></div>'
        '<div class="container hero-inner">'
        '<span class="eyebrow reveal">Локальный проект</span>'
        f'<h1 class="reveal" data-delay="60">{escape(site["title"])}</h1>'
        f'<p class="lead reveal" data-delay="120">{escape(site["tagline"])}</p>'
        f'<p class="muted reveal" data-delay="180">{escape(site["description"])}</p>'
        '<div class="hero-actions reveal" data-delay="240">'
        '<a class="btn btn-primary" href="contact.html">Обсудить проект</a>'
        '<a class="btn btn-ghost" href="services.html">Смотреть услуги</a>'
        "</div>"
        f"{_numbers(site)}"
        "</div></section>"
        '<section class="section" id="services"><div class="container">'
        '<div class="section-head reveal"><span class="eyebrow">Что мы делаем</span>'
        "<h2>Услуги и направления</h2>"
        "<p>Коротко о том, с чем можно обратиться.</p></div>"
        f"{_service_cards(site)}</div></section>"
        '<section class="section section-alt"><div class="container">'
        '<div class="section-head reveal"><span class="eyebrow">Почему мы</span>'
        "<h2>Спокойный и понятный процесс</h2>"
        "<p>Без лишней сложности и неожиданностей.</p></div>"
        f"{_advantages(site)}</div></section>"
        '<section class="section"><div class="container split">'
        f'<div class="split-media reveal">{_picture(images["about"], "panel-img", page["title"])}</div>'
        '<div class="split-text reveal" data-delay="100">'
        f'<span class="eyebrow">{escape(page["nav"])}</span>'
        f'<h2>{escape(page["title"])}</h2>'
        f"{_paragraphs(page)}{_bullets(page)}"
        '<a class="btn btn-ghost" href="about.html">Подробнее о нас</a>'
        "</div></div></section>"
        '<section class="section section-alt"><div class="container">'
        '<div class="section-head reveal"><span class="eyebrow">Галерея</span>'
        "<h2>Настроение и детали</h2>"
        "<p>Подборка фотографий по теме проекта.</p></div>"
        f"{_gallery(site, gallery)}"
        '<div class="center reveal"><a class="btn btn-ghost" href="gallery.html">Вся галерея</a></div>'
        "</div></section>"
        '<section class="cta-band"><div class="container cta-inner reveal">'
        "<div><span class=\"eyebrow\">Следующий шаг</span>"
        "<h2>Расскажите о задаче</h2>"
        "<p>Ответим, предложим формат и сроки.</p></div>"
        '<a class="btn btn-primary" href="contact.html">Написать нам</a>'
        "</div></section>"
    )
    return _layout(site, "index.html", site["title"], site["description"], content)


def _about_page(site: dict, images: dict) -> str:
    page = next(p for p in site["pages"] if p["slug"] == "about")
    content = (
        f"{_page_intro(page)}"
        '<section class="section"><div class="container split">'
        f'<div class="split-media reveal">{_picture(images["about"], "panel-img", page["title"])}</div>'
        f'<div class="split-text reveal" data-delay="100">{_paragraphs(page)}'
        f"{_bullets(page)}</div></div>"
        f'<div class="container">{_numbers(site)}</div></section>'
        '<section class="section section-alt"><div class="container">'
        '<div class="section-head reveal"><span class="eyebrow">Принципы</span>'
        "<h2>Как мы работаем</h2></div>"
        f"{_advantages(site)}</div></section>"
        '<section class="cta-band"><div class="container cta-inner reveal">'
        '<div><h2>Хотите обсудить детали?</h2><p>Напишите нам удобным способом.</p></div>'
        '<a class="btn btn-primary" href="contact.html">Связаться</a></div></section>'
    )
    return _layout(site, "about.html", page["title"], page["lead"], content)


def _services_page(site: dict, images: dict) -> str:
    page = next(p for p in site["pages"] if p["slug"] == "services")
    steps = [
        ("Заявка", "Вы описываете задачу и желаемый результат."),
        ("Обсуждение", "Уточняем детали, объём и сроки."),
        ("Работа", "Двигаемся по плану и показываем прогресс."),
        ("Результат", "Передаём готовое и остаёмся на связи."),
    ]
    step_html = "".join(
        f'<div class="step reveal" data-delay="{index * 70}"><h3>{escape(title)}</h3>'
        f"<p>{escape(text)}</p></div>"
        for index, (title, text) in enumerate(steps)
    )
    content = (
        f"{_page_intro(page)}"
        '<section class="section"><div class="container">'
        f'<div class="split-text reveal">{_paragraphs(page)}</div>'
        f"{_service_cards(site)}</div></section>"
        '<section class="section section-alt"><div class="container">'
        '<div class="section-head reveal"><span class="eyebrow">Этапы</span>'
        "<h2>От заявки до результата</h2></div>"
        f'<div class="steps">{step_html}</div></div></section>'
        '<section class="section"><div class="container split reverse">'
        f'<div class="split-media reveal">{_picture(images["services"], "panel-img", page["title"])}</div>'
        '<div class="split-text reveal" data-delay="100">'
        "<span class=\"eyebrow\">Подход</span><h2>Без сюрпризов</h2>"
        "<p>Сначала фиксируем задачу и ожидания, затем показываем промежуточный результат. "
        "Так проще вовремя внести правки и получить то, что нужно.</p>"
        f"{_bullets(page)}</div></div></section>"
        '<section class="cta-band"><div class="container cta-inner reveal">'
        '<div><h2>Нужна консультация?</h2><p>Опишите задачу в двух словах.</p></div>'
        '<a class="btn btn-primary" href="contact.html">Оставить заявку</a></div></section>'
    )
    return _layout(site, "services.html", page["title"], page["lead"], content)


def _gallery_page(site: dict, images: dict) -> str:
    page = next(p for p in site["pages"] if p["slug"] == "gallery")
    content = (
        f"{_page_intro(page)}"
        '<section class="section"><div class="container">'
        f'<div class="split-text reveal">{_paragraphs(page)}</div>'
        f"{_gallery(site, images['gallery'], 6)}"
        '<p class="note reveal">Фотографии взяты из открытых источников. '
        'Авторы и лицензии указаны на странице <a href="sources.html">«Источники»</a>.</p>'
        "</div></section>"
        '<section class="cta-band"><div class="container cta-inner reveal">'
        "<div><h2>Понравился стиль?</h2><p>Обсудим ваш проект.</p></div>"
        '<a class="btn btn-primary" href="contact.html">Связаться</a></div></section>'
    )
    return _layout(site, "gallery.html", page["title"], page["lead"], content)


def _contact_page(site: dict, images: dict) -> str:
    page = next(p for p in site["pages"] if p["slug"] == "contact")
    content = (
        f"{_page_intro(page)}"
        '<section class="section"><div class="container contact-grid">'
        f'<div class="contact-info reveal">{_contacts(site)}'
        '<div class="contact-note"><h3>Как проходит связь</h3>'
        "<p>Опишите задачу в форме. Если удобнее, позвоните или напишите в Telegram.</p></div>"
        "</div>"
        '<div class="contact-form-wrap reveal" data-delay="100">'
        '<form class="form" id="contact-form">'
        '<div class="field"><label for="name">Имя</label>'
        '<input id="name" name="name" type="text" placeholder="Как к вам обращаться" required></div>'
        '<div class="field"><label for="email">Email или телефон</label>'
        '<input id="email" name="email" type="text" placeholder="Для ответа" required></div>'
        '<div class="field"><label for="message">Сообщение</label>'
        '<textarea id="message" name="message" rows="5" placeholder="Коротко о задаче" required></textarea></div>'
        '<button class="btn btn-primary" type="submit">Отправить</button>'
        '<p class="form-status" id="form-status" role="status"></p>'
        "</form></div></div>"
        '<div class="container map-wrap reveal">'
        '<div class="map"><div class="map-grid"></div>'
        '<div class="map-pin"></div><span>Здесь может быть карта</span></div></div>'
        "</section>"
        '<section class="section section-alt"><div class="container split">'
        f'<div class="split-media reveal">{_picture(images["services"], "panel-img", "Контакты")}</div>'
        '<div class="split-text reveal" data-delay="100"><span class="eyebrow">Перед встречей</span>'
        "<h2>Что стоит подготовить</h2>"
        "<p>Короткое описание задачи, примеры или ссылки и желаемые сроки. Этого достаточно, "
        "чтобы начать разговор предметно.</p>"
        f"{_bullets(page)}</div></div></section>"
    )
    return _layout(site, "contact.html", page["title"], page["lead"], content)


def _sources_page(site: dict, images: dict) -> str:
    rows = webimages.credits_html(images["all"])
    if not images["all"]:
        rows = '<p class="muted">Изображения не использовались.</p>'
    content = (
        '<section class="page-hero"><div class="container">'
        '<span class="eyebrow reveal">Библиотека</span>'
        '<h1 class="reveal">Источники фотографий</h1>'
        '<p class="lead reveal">Открытые изображения, использованные на сайте.</p></div></section>'
        '<section class="section"><div class="container">'
        f'<div class="sources reveal">{rows}</div>'
        '<p class="note">Фотографии найдены через Openverse. Лицензии CC0, Public Domain, '
        "CC BY и CC BY-SA. Для повторного использования проверяйте условия по ссылке на источник.</p>"
        "</div></section>"
    )
    return _layout(site, "sources.html", "Источники", "Источники фотографий", content)


CSS = """
:root{--bg:#070b14;--bg2:#0d1424;--card:rgba(255,255,255,.055);--text:#eef2ff;--muted:#9aa7c2;--line:rgba(255,255,255,.12);--accent:#4f8cff;--accent2:#8b5cf6;--accent-soft:rgba(79,140,255,.2);--shadow:0 24px 60px rgba(0,0,0,.35);--radius:18px}
[data-theme=light]{--bg:#f6f8fc;--bg2:#eef2f9;--card:#fff;--text:#101728;--muted:#5b6780;--line:rgba(16,23,40,.12);--accent-soft:rgba(79,140,255,.14);--shadow:0 24px 60px rgba(20,35,70,.12)}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;font-family:"Segoe UI",Roboto,Arial,sans-serif;background:var(--bg);color:var(--text);line-height:1.65;overflow-x:hidden}
body::before{content:"";position:fixed;inset:0;z-index:-2;pointer-events:none;background:radial-gradient(900px 500px at 85% -5%,var(--accent-soft),transparent 60%),radial-gradient(700px 500px at -10% 30%,rgba(139,92,246,.12),transparent 60%)}
a{color:inherit;text-decoration:none}
img{display:block;max-width:100%}
h1,h2,h3{margin:0;line-height:1.15;letter-spacing:-.02em}
p{margin:0}
.container{width:min(1180px,92vw);margin:0 auto}
.muted{color:var(--muted)}
.center{display:flex;justify-content:center;margin-top:34px}
.eyebrow{display:inline-flex;align-items:center;gap:8px;font-size:12px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:var(--accent)}
.eyebrow::before{content:"";width:26px;height:2px;border-radius:2px;background:linear-gradient(90deg,var(--accent),var(--accent2))}
.site-header{position:fixed;inset:0 0 auto;z-index:50;transition:background .3s,border-color .3s,box-shadow .3s;border-bottom:1px solid transparent}
.site-header.scrolled{background:color-mix(in srgb,var(--bg) 82%,transparent);backdrop-filter:blur(18px);border-color:var(--line);box-shadow:0 10px 30px rgba(0,0,0,.16)}
.header-inner{display:flex;align-items:center;justify-content:space-between;gap:18px;height:76px}
.logo{display:inline-flex;align-items:center;gap:12px;font-weight:750;letter-spacing:-.01em}
.logo-mark{width:40px;height:40px;border-radius:12px;display:grid;place-items:center;background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;font-weight:800;box-shadow:0 10px 24px var(--accent-soft)}
.logo-text{max-width:230px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nav{display:flex;gap:26px;align-items:center}
.nav a{position:relative;padding:8px 0;color:var(--muted);font-size:15px;font-weight:500;transition:color .25s}
.nav a::after{content:"";position:absolute;left:0;right:0;bottom:0;height:2px;border-radius:2px;background:linear-gradient(90deg,var(--accent),var(--accent2));transform:scaleX(0);transform-origin:left;transition:transform .3s}
.nav a:hover,.nav a.active{color:var(--text)}
.nav a:hover::after,.nav a.active::after{transform:scaleX(1)}
.header-actions{display:flex;align-items:center;gap:10px}
.icon-btn{width:42px;height:42px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--text);display:grid;place-items:center;cursor:pointer;transition:transform .25s,border-color .25s}
.icon-btn:hover{transform:translateY(-2px);border-color:var(--accent)}
.icon-moon{display:none}
[data-theme=light] .icon-sun{display:none}
[data-theme=light] .icon-moon{display:block}
.burger{display:none;width:42px;height:42px;border-radius:12px;border:1px solid var(--line);background:var(--card);cursor:pointer;padding:10px}
.burger span{display:block;height:2px;border-radius:2px;background:var(--text);margin:4px 0;transition:transform .3s,opacity .3s}
.burger.open span:nth-child(1){transform:translateY(6px) rotate(45deg)}
.burger.open span:nth-child(2){opacity:0}
.burger.open span:nth-child(3){transform:translateY(-6px) rotate(-45deg)}
main{padding-top:76px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:10px;padding:14px 24px;border-radius:999px;border:1px solid transparent;font:inherit;font-weight:650;cursor:pointer;position:relative;overflow:hidden;transition:transform .3s,box-shadow .3s,border-color .3s;white-space:nowrap}
.btn-small{padding:10px 18px;font-size:14px}
.btn-primary{background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;box-shadow:0 14px 34px var(--accent-soft)}
.btn-primary:hover{transform:translateY(-2px);box-shadow:0 20px 44px var(--accent-soft)}
.btn-ghost{border-color:var(--line);background:var(--card);color:var(--text)}
.btn-ghost:hover{transform:translateY(-2px);border-color:var(--accent)}
.btn::after{content:"";position:absolute;inset:0;background:linear-gradient(120deg,transparent,rgba(255,255,255,.35),transparent);transform:translateX(-130%);transition:transform .6s}
.btn:hover::after{transform:translateX(130%)}
.hero{position:relative;min-height:calc(100vh - 76px);display:flex;align-items:center;overflow:hidden;isolation:isolate}
.hero-media{position:absolute;inset:-8%;z-index:-2;overflow:hidden}
.hero-img,.hero-media .ph{width:100%;height:100%;object-fit:cover}
.hero-img{transform:scale(1.05);animation:heroZoom 22s ease-in-out infinite alternate}
.hero-media .ph{background:linear-gradient(120deg,#12203d,#2d1b4f 45%,#0b2b3d);background-size:220% 220%;animation:gradient 14s ease infinite}
.hero-overlay{position:absolute;inset:0;z-index:-1;background:linear-gradient(90deg,rgba(4,8,18,.94),rgba(4,8,18,.62) 52%,rgba(4,8,18,.34)),linear-gradient(0deg,var(--bg),transparent 42%)}
[data-theme=light] .hero-overlay{background:linear-gradient(90deg,rgba(246,248,252,.96),rgba(246,248,252,.72) 55%,rgba(246,248,252,.4)),linear-gradient(0deg,var(--bg),transparent 42%)}
.hero-inner{position:relative;padding:110px 0 80px;max-width:820px}
.hero h1{font-size:clamp(40px,6.4vw,78px);letter-spacing:-.04em;margin:18px 0 16px;text-wrap:balance}
.lead{font-size:clamp(18px,2.1vw,23px);color:var(--text);font-weight:500}
.hero .muted{font-size:17px;max-width:650px;margin-top:14px}
.hero-actions{display:flex;flex-wrap:wrap;gap:14px;margin-top:30px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-top:58px;max-width:760px}
.stat{background:rgba(255,255,255,.055);border:1px solid var(--line);border-radius:16px;padding:18px 16px;backdrop-filter:blur(10px)}
[data-theme=light] .stat{background:rgba(255,255,255,.7)}
.stat strong{display:block;font-size:clamp(26px,3vw,38px);line-height:1;letter-spacing:-.03em}
.stat strong span{font-size:.55em;color:var(--accent)}
.stat-label{display:block;margin-top:8px;font-size:13px;color:var(--muted)}
.section{padding:96px 0;position:relative}
.section-alt{background:linear-gradient(180deg,transparent,var(--bg2) 25%,var(--bg2) 75%,transparent)}
.section-head{max-width:740px;margin-bottom:44px}
.section-head h2{font-size:clamp(30px,4vw,48px);margin:12px 0 12px}
.section-head p{color:var(--muted);font-size:17px}
.grid{display:grid;gap:20px}
.services{grid-template-columns:repeat(3,1fr)}
.features{grid-template-columns:repeat(4,1fr)}
.card{position:relative;background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:28px;transition:transform .35s,border-color .35s,box-shadow .35s;overflow:hidden}
.card:hover{transform:translateY(-6px);border-color:var(--accent);box-shadow:var(--shadow)}
.card-num{display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;border-radius:12px;background:var(--accent-soft);color:var(--accent);font-weight:800;font-size:14px;margin-bottom:18px}
.card h3{font-size:21px;margin-bottom:10px}
.card p{color:var(--muted);font-size:15px}
.text-link{display:inline-flex;gap:8px;margin-top:18px;color:var(--accent);font-weight:650;font-size:14px}
.text-link span{transition:transform .25s}
.text-link:hover span{transform:translateX(4px)}
.feature{padding:26px;border:1px solid var(--line);border-radius:var(--radius);background:var(--card);transition:transform .3s,border-color .3s}
.feature:hover{transform:translateY(-5px);border-color:var(--accent)}
.feature-icon{display:grid;place-items:center;width:44px;height:44px;border-radius:12px;color:var(--accent);background:var(--accent-soft);margin-bottom:16px}
.feature h3{font-size:18px;margin-bottom:8px}
.feature p{color:var(--muted);font-size:14px}
.split{display:grid;grid-template-columns:1.05fr .95fr;gap:56px;align-items:center}
.split.reverse .split-media{order:2}
.split-media{border-radius:24px;overflow:hidden;border:1px solid var(--line);box-shadow:var(--shadow);aspect-ratio:4/3;background:var(--bg2)}
.panel-img,.split-media .ph{width:100%;height:100%;object-fit:cover;transition:transform .7s}
.split-media:hover .panel-img{transform:scale(1.04)}
.split-text h2{font-size:clamp(28px,3.6vw,44px);margin:12px 0 18px}
.split-text p{color:var(--muted);margin-bottom:12px}
.split-text .btn{margin-top:20px}
.ph{background:linear-gradient(135deg,#16233f,#2c1d4a 50%,#123244);background-size:220% 220%;animation:gradient 12s ease infinite}
[data-theme=light] .ph{background:linear-gradient(135deg,#dbe6ff,#e9ddff 50%,#d6f1ff)}
.checklist{list-style:none;padding:0;margin:18px 0 0;display:grid;gap:10px}
.checklist li{position:relative;padding-left:30px;color:var(--muted)}
.checklist li::before{content:"";position:absolute;left:0;top:.55em;width:15px;height:15px;border-radius:50%;border:2px solid var(--accent);box-shadow:0 0 0 4px var(--accent-soft)}
.gallery-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.gallery-item{margin:0;position:relative;aspect-ratio:4/3;border-radius:16px;overflow:hidden;background:var(--bg2);border:1px solid var(--line)}
.gallery-item img{width:100%;height:100%;object-fit:cover;transition:transform .7s}
.gallery-item[data-lightbox]{cursor:zoom-in}
.gallery-item:hover img{transform:scale(1.07)}
.gallery-caption{position:absolute;inset:auto 0 0;padding:26px 16px 14px;font-size:13px;color:#fff;background:linear-gradient(0deg,rgba(0,0,0,.82),transparent);opacity:0;transform:translateY(8px);transition:opacity .35s,transform .35s}
.gallery-item:hover .gallery-caption{opacity:1;transform:none}
.cta-band{padding:80px 0}
.cta-inner{display:flex;align-items:center;justify-content:space-between;gap:30px;padding:42px;border-radius:26px;border:1px solid var(--line);background:linear-gradient(120deg,var(--accent-soft),transparent 40%,rgba(139,92,246,.16)),var(--card);box-shadow:var(--shadow);overflow:hidden;position:relative}
.cta-inner::after{content:"";position:absolute;width:320px;height:320px;right:-80px;top:-120px;border-radius:50%;background:radial-gradient(circle,var(--accent-soft),transparent 70%);pointer-events:none}
.cta-inner h2{font-size:clamp(26px,3vw,38px);margin:10px 0 8px}
.cta-inner p{color:var(--muted)}
.page-hero{padding:110px 0 44px;position:relative;background:radial-gradient(800px 400px at 80% 0,var(--accent-soft),transparent 65%)}
.page-hero h1{font-size:clamp(38px,5.6vw,66px);margin:14px 0 12px;text-wrap:balance}
.page-hero .lead{max-width:700px;color:var(--muted)}
.steps{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;counter-reset:step}
.step{position:relative;padding:26px;border-radius:var(--radius);border:1px solid var(--line);background:var(--card);counter-increment:step}
.step::before{content:counter(step,decimal-leading-zero);display:block;font-size:13px;font-weight:800;letter-spacing:.16em;color:var(--accent);margin-bottom:20px}
.step h3{font-size:18px;margin-bottom:8px}
.step p{color:var(--muted);font-size:14px}
.contact-grid{display:grid;grid-template-columns:.9fr 1.1fr;gap:40px;align-items:start}
.contact-cards{display:grid;gap:12px}
.contact-card{padding:18px 20px;border-radius:14px;border:1px solid var(--line);background:var(--card);display:flex;flex-direction:column;gap:4px}
.contact-card span{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.contact-card strong{font-size:16px;font-weight:600;overflow-wrap:anywhere}
.contact-card a{color:var(--accent)}
.contact-note{margin-top:26px}
.contact-note h3{font-size:18px;margin-bottom:8px}
.contact-note p{color:var(--muted);font-size:14px}
.contact-form-wrap{padding:28px;border-radius:22px;border:1px solid var(--line);background:var(--card);box-shadow:var(--shadow)}
.form{display:grid;gap:16px}
.field{display:grid;gap:7px}
.field label{font-size:13px;font-weight:650;color:var(--muted)}
.field input,.field textarea{width:100%;font:inherit;color:var(--text);background:color-mix(in srgb,var(--bg) 55%,transparent);border:1px solid var(--line);border-radius:12px;padding:13px 15px;transition:border-color .25s,box-shadow .25s}
.field input:focus,.field textarea:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 4px var(--accent-soft)}
.form-status{min-height:22px;font-size:14px;color:var(--accent)}
.map-wrap{margin-top:34px}
.map{position:relative;height:300px;border-radius:22px;border:1px solid var(--line);overflow:hidden;display:grid;place-items:center;background:linear-gradient(135deg,var(--bg2),var(--card))}
.map-grid{position:absolute;inset:0;background-image:linear-gradient(var(--line) 1px,transparent 1px),linear-gradient(90deg,var(--line) 1px,transparent 1px);background-size:42px 42px;opacity:.55;transform:perspective(500px) rotateX(48deg) scale(1.5)}
.map-pin{width:18px;height:18px;border-radius:50% 50% 50% 0;background:var(--accent);transform:rotate(-45deg);box-shadow:0 0 0 8px var(--accent-soft);animation:pulse 2s ease infinite;z-index:1}
.map span{position:absolute;bottom:18px;z-index:2;color:var(--muted);font-size:13px;background:var(--bg);padding:6px 12px;border-radius:999px;border:1px solid var(--line)}
.note{margin-top:22px;color:var(--muted);font-size:14px}
.note a{color:var(--accent)}
.sources ul{list-style:none;padding:0;margin:0;display:grid;gap:10px}
.sources li{padding:14px 16px;border-radius:12px;border:1px solid var(--line);background:var(--card);font-size:14px;overflow-wrap:anywhere}
.sources a{color:var(--accent);font-weight:600}
.site-footer{padding:54px 0 34px;border-top:1px solid var(--line);background:var(--bg2)}
.footer-grid{display:grid;grid-template-columns:1.4fr 1fr 1fr;gap:34px;align-items:start}
.footer-brand p{color:var(--muted);font-size:14px;margin-top:12px;max-width:300px}
.footer-nav{display:grid;gap:8px}
.footer-nav a{color:var(--muted);font-size:14px}
.footer-nav a:hover{color:var(--accent)}
.footer-meta{display:grid;gap:10px;justify-items:start;color:var(--muted);font-size:13px}
.footer-meta a:hover{color:var(--accent)}
.lightbox{position:fixed;inset:0;z-index:100;background:rgba(3,6,14,.94);display:none;place-items:center;padding:30px}
.lightbox.open{display:grid}
.lightbox img{max-width:min(1100px,92vw);max-height:84vh;border-radius:14px;box-shadow:0 30px 80px rgba(0,0,0,.5)}
.lightbox p{position:absolute;bottom:22px;color:#dbe4ff;font-size:14px;max-width:80vw;text-align:center}
.lightbox-close{position:absolute;top:18px;right:22px;width:44px;height:44px;border-radius:50%;border:1px solid rgba(255,255,255,.25);background:rgba(255,255,255,.08);color:#fff;font-size:26px;cursor:pointer}
.reveal{opacity:0;transform:translateY(26px);transition:opacity .7s ease,transform .7s cubic-bezier(.2,.7,.2,1)}
.reveal.visible{opacity:1;transform:none}
@keyframes gradient{0%,100%{background-position:0 50%}50%{background-position:100% 50%}}
@keyframes heroZoom{from{transform:scale(1.04)}to{transform:scale(1.14)}}
@keyframes pulse{0%,100%{box-shadow:0 0 0 6px var(--accent-soft)}50%{box-shadow:0 0 0 14px transparent}}
@media (max-width:1020px){.services{grid-template-columns:repeat(2,1fr)}.features{grid-template-columns:repeat(2,1fr)}.steps{grid-template-columns:repeat(2,1fr)}.stats{grid-template-columns:repeat(2,1fr)}.split,.contact-grid{grid-template-columns:1fr;gap:30px}.split.reverse .split-media{order:0}.footer-grid{grid-template-columns:1fr 1fr}.footer-meta{grid-column:1/-1;grid-auto-flow:column;justify-content:start;gap:18px}}
@media (max-width:820px){.nav{position:fixed;inset:76px 0 auto;flex-direction:column;align-items:flex-start;gap:0;padding:12px 4vw 20px;background:var(--bg);border-bottom:1px solid var(--line);transform:translateY(-120%);transition:transform .35s;visibility:hidden}.nav.open{transform:none;visibility:visible}.nav a{width:100%;padding:12px 0;font-size:17px}.burger{display:block}.hide-mobile{display:none}.gallery-grid{grid-template-columns:repeat(2,1fr)}.section{padding:72px 0}.hero{min-height:0}.hero-inner{padding:90px 0 70px}.cta-inner{flex-direction:column;align-items:flex-start;padding:30px}}
@media (max-width:560px){.services,.features,.steps,.gallery-grid,.stats{grid-template-columns:1fr}.logo-text{max-width:150px}.footer-grid{grid-template-columns:1fr}.hero h1{font-size:clamp(34px,11vw,52px)}.contact-form-wrap{padding:22px}.gallery-item{aspect-ratio:4/3}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;transition-duration:.01ms!important}html{scroll-behavior:auto}}
"""

JS = """
(function(){
  var root=document.documentElement;
  var theme=document.getElementById('theme');
  if(theme){theme.addEventListener('click',function(){
    var next=root.dataset.theme==='dark'?'light':'dark';
    root.dataset.theme=next;
    try{localStorage.setItem('theme',next)}catch(e){}
  })}
  var header=document.getElementById('header');
  var onScroll=function(){
    if(header){header.classList.toggle('scrolled',window.scrollY>18)}
    var media=document.getElementById('hero-media');
    if(media&&!window.matchMedia('(prefers-reduced-motion: reduce)').matches){
      media.style.transform='translateY('+Math.min(90,window.scrollY*.12)+'px)';
    }
  };
  onScroll();
  window.addEventListener('scroll',onScroll,{passive:true});
  var burger=document.getElementById('burger');
  var nav=document.getElementById('nav');
  if(burger&&nav){
    burger.addEventListener('click',function(){
      var open=nav.classList.toggle('open');
      burger.classList.toggle('open',open);
      burger.setAttribute('aria-expanded',open?'true':'false');
    });
    nav.querySelectorAll('a').forEach(function(link){
      link.addEventListener('click',function(){
        nav.classList.remove('open');burger.classList.remove('open');
        burger.setAttribute('aria-expanded','false');
      });
    });
  }
  var items=document.querySelectorAll('.reveal');
  if('IntersectionObserver' in window){
    var io=new IntersectionObserver(function(entries){
      entries.forEach(function(entry){
        if(entry.isIntersecting){
          var delay=parseInt(entry.target.dataset.delay||'0',10);
          entry.target.style.transitionDelay=delay+'ms';
          entry.target.classList.add('visible');
          io.unobserve(entry.target);
        }
      });
    },{threshold:.12});
    items.forEach(function(item){io.observe(item)});
  }else{
    items.forEach(function(item){item.classList.add('visible')});
  }
  var counters=document.querySelectorAll('[data-count]');
  counters.forEach(function(node){
    var target=parseFloat(node.dataset.count);
    if(isNaN(target)){return}
    var suffix=node.querySelector('span')?node.querySelector('span').outerHTML:'';
    var started=false;
    var run=function(){
      if(started){return}started=true;
      var start=performance.now(),duration=1400;
      var tick=function(now){
        var p=Math.min(1,(now-start)/duration);
        var eased=1-Math.pow(1-p,3);
        node.innerHTML=Math.round(target*eased)+suffix;
        if(p<1){requestAnimationFrame(tick)}
      };
      requestAnimationFrame(tick);
    };
    if('IntersectionObserver' in window){
      var co=new IntersectionObserver(function(entries){
        entries.forEach(function(entry){if(entry.isIntersecting){run();co.disconnect()}});
      },{threshold:.4});
      co.observe(node);
    }else{run()}
  });
  var lightbox=document.getElementById('lightbox');
  var lightboxImg=document.getElementById('lightbox-img');
  var lightboxCaption=document.getElementById('lightbox-caption');
  document.querySelectorAll('[data-lightbox]').forEach(function(item){
    item.addEventListener('click',function(){
      var img=item.querySelector('img');
      if(!img||!lightbox){return}
      lightboxImg.src=img.src;
      lightboxImg.alt=img.alt||'';
      if(lightboxCaption){lightboxCaption.textContent=img.alt||''}
      lightbox.classList.add('open');
      lightbox.setAttribute('aria-hidden','false');
    });
  });
  if(lightbox){
    var close=function(){
      lightbox.classList.remove('open');
      lightbox.setAttribute('aria-hidden','true');
    };
    var closeBtn=document.getElementById('lightbox-close');
    if(closeBtn){closeBtn.addEventListener('click',close)}
    lightbox.addEventListener('click',function(event){if(event.target===lightbox){close()}});
    document.addEventListener('keydown',function(event){if(event.key==='Escape'){close()}});
  }
  var form=document.getElementById('contact-form');
  if(form){
    form.addEventListener('submit',function(event){
      event.preventDefault();
      var status=document.getElementById('form-status');
      if(status){status.textContent='Сообщение отправлено. Спасибо!'}
      form.reset();
    });
  }
})();
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _favicon(site: dict) -> str:
    letter = escape(site["title"][:1].upper() or "S")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#4f8cff"/><stop offset="1" stop-color="#8b5cf6"/>'
        "</linearGradient></defs>"
        '<rect width="64" height="64" rx="16" fill="url(#g)"/>'
        f'<text x="32" y="44" text-anchor="middle" fill="#fff" font-family="Arial" '
        f'font-size="34" font-weight="700">{letter}</text></svg>'
    )


def _readme(site: dict) -> str:
    return (
        f"Сайт: {site['title']}\n\n"
        "Как открыть:\n"
        "1. Распакуйте архив в папку.\n"
        "2. Откройте index.html в браузере.\n\n"
        "Страницы:\n"
        "index.html — главная\n"
        "about.html — о нас\n"
        "services.html — услуги\n"
        "gallery.html — галерея\n"
        "contact.html — контакты\n"
        "sources.html — источники фотографий\n\n"
        "Сайт статический: HTML, CSS и JavaScript без внешних библиотек. "
        "Его можно загрузить на любой хостинг.\n"
        "Фотографии взяты из Openverse под свободными лицензиями. "
        "Авторы и лицензии перечислены на странице sources.html.\n"
    )


async def _images(site: dict, folder: Path) -> dict:
    empty = {"hero": None, "about": None, "services": None, "gallery": [], "all": []}
    if not settings.web_images:
        return empty
    about_query = next(p["image_query"] for p in site["pages"] if p["slug"] == "about")
    services_query = next(p["image_query"] for p in site["pages"] if p["slug"] == "services")
    try:
        hero, blocks, gallery = await asyncio.gather(
            webimages.fetch_many(
                [site["hero_query"]], folder, crop=(1600, 900), wide=True, prefix="hero"
            ),
            webimages.fetch_many(
                [about_query, services_query], folder, crop=(1200, 900), prefix="page"
            ),
            webimages.fetch_many(
                site["gallery_queries"], folder, crop=(1000, 1000), prefix="gallery"
            ),
        )
    except Exception:
        log.exception("SiteGen: не удалось скачать фотографии")
        return empty
    found = [item for item in gallery if item is not None]
    all_images = [item for item in [hero[0], *blocks, *found] if item is not None]
    return {
        "hero": hero[0] if hero else None,
        "about": blocks[0] if len(blocks) > 0 else None,
        "services": blocks[1] if len(blocks) > 1 else None,
        "gallery": found,
        "all": all_images,
    }


def _render(site: dict, folder: Path, images: dict) -> None:
    _write(folder / "assets/css/style.css", CSS)
    _write(folder / "assets/js/main.js", JS)
    _write(folder / "assets/img/favicon.svg", _favicon(site))
    _write(folder / "index.html", _index_page(site, images))
    _write(folder / "about.html", _about_page(site, images))
    _write(folder / "services.html", _services_page(site, images))
    _write(folder / "gallery.html", _gallery_page(site, images))
    _write(folder / "contact.html", _contact_page(site, images))
    _write(folder / "sources.html", _sources_page(site, images))
    _write(folder / "README.txt", _readme(site))


def _zip(folder: Path, target: Path, root_name: str) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, f"{root_name}/{path.relative_to(folder).as_posix()}")


async def generate_site(prompt: str) -> object:
    from .docgen import DocGenError, GeneratedFile, _safe_name

    prompt = (prompt or "").strip()
    if not prompt:
        raise DocGenError("не указано, какой сайт нужен")
    site = await build_spec(prompt)
    folder = settings.data_dir / "generated" / f"site-{uuid.uuid4().hex}"
    images = await _images(site, folder / "assets" / "img")
    try:
        await asyncio.to_thread(_render, site, folder, images)
        target = settings.data_dir / "generated" / _safe_name(site["title"], ".zip")
        root_name = f"site-{datetime.now().strftime('%Y%m%d-%H%M')}"
        await asyncio.to_thread(_zip, folder, target, root_name)
    except Exception as exc:
        log.exception("SiteGen: не удалось собрать сайт")
        raise DocGenError(f"не удалось собрать сайт: {exc}") from exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    size = target.stat().st_size
    caption = (
        f"{site['title'][:180]}\n"
        f"Сайт · 6 страниц · {max(1, round(size / 1024))} КБ"
    )
    return GeneratedFile(path=target, filename=target.name, mime="application/zip", caption=caption)
