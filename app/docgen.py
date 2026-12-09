from __future__ import annotations

import asyncio
import csv
import json
import logging
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .config import settings
from .llm import LLMError, llm

log = logging.getLogger(__name__)


FORMATS: dict[str, dict[str, str]] = {
    "site": {"ext": ".zip", "mime": "application/zip", "label": "Сайт"},
    "docx": {
        "ext": ".docx",
        "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "label": "Word",
    },
    "pdf": {"ext": ".pdf", "mime": "application/pdf", "label": "PDF"},
    "pptx": {
        "ext": ".pptx",
        "mime": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "label": "PowerPoint",
    },
    "xlsx": {
        "ext": ".xlsx",
        "mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "label": "Excel",
    },
    "csv": {"ext": ".csv", "mime": "text/csv", "label": "CSV"},
    "txt": {"ext": ".txt", "mime": "text/plain", "label": "Текст"},
    "md": {"ext": ".md", "mime": "text/markdown", "label": "Markdown"},
    "json": {"ext": ".json", "mime": "application/json", "label": "JSON"},
    "html": {"ext": ".html", "mime": "text/html", "label": "HTML"},
}

ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("site", ("сайт", "сайтик", "лендинг", "веб-сайт", "вебсайт", "website", "web site", "landing page", "landing")),
    ("pptx", ("pptx", "пптх", "ппт", "powerpoint", "презентац", "слайд")),
    ("xlsx", ("xlsx", "xls", "excel", "эксель", "таблиц")),
    ("pdf", ("pdf", "пдф")),
    ("docx", ("docx", "doc", "word", "ворд", "докс", "документ")),
    ("csv", ("csv",)),
    ("json", ("json",)),
    ("html", ("html",)),
    ("md", ("markdown",)),
    ("txt", ("txt", "текстовый файл")),
)

FILE_VERBS = re.compile(
    r"(?iu)\b(сделай|создай|сгенерируй|подготовь|оформи|сформируй|напиши|"
    r"скинь|пришли|отправь|нужен|нужна|нужно|хочу|"
    r"make|create|generate|build|prepare|send)\b"
)

_SITE_ALIASES = next(aliases for fmt, aliases in ALIASES if fmt == "site")
_PRESENTATION_RE = re.compile(r"(?iu)(презентац|слайд|pptx|пптх|ппт|powerpoint)")

_FILE_COMMAND = re.compile(r"^/?file(?:@[A-Za-z0-9_]+)?(?:\s+(.*))?$", re.I | re.S)

class DocGenError(RuntimeError):
    pass


@dataclass(slots=True)
class GeneratedFile:
    path: Path
    filename: str
    mime: str
    caption: str

    @property
    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0


def _alias_match(lowered: str, alias: str) -> bool:
    if alias.isascii() and alias.isalnum():
        return re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", lowered) is not None
    return alias in lowered


def detect_format(text: str | None) -> str | None:
    lowered = (text or "").lower().replace("ё", "е")
    if any(_alias_match(lowered, alias) for alias in _SITE_ALIASES) and not _PRESENTATION_RE.search(lowered):
        return "site"
    for fmt, aliases in ALIASES:
        if fmt == "site":
            continue
        for alias in aliases:
            if _alias_match(lowered, alias):
                return fmt
    return None


def _leading_format(text: str) -> tuple[str, int] | None:
    lowered = text.lower().replace("ё", "е")
    for fmt, aliases in ALIASES:
        for alias in aliases:
            if not lowered.startswith(alias):
                continue
            end = len(alias)
            if not alias.isascii():
                while end < len(lowered) and lowered[end].isalpha():
                    end += 1
            tail = lowered[end:]
            if alias.isascii() and alias.isalnum() and tail[:1].isascii() and tail[:1].isalpha():
                continue
            if not tail or tail[0] in " \t\n:—-.,":
                return fmt, end
    return None


def strip_format(text: str | None) -> str:
    value = (text or "").strip()
    match = _FILE_COMMAND.match(value)
    if match:
        value = (match.group(1) or "").strip()
    leading = _leading_format(value)
    if leading:
        value = value[leading[1]:].lstrip(" \t\n:—-.,")
    return value


def wants_file(text: str | None) -> bool:
    value = (text or "").strip()
    if not value:
        return False
    if _FILE_COMMAND.match(value):
        return True
    if detect_format(value) is None:
        return False
    if FILE_VERBS.search(value):
        return True
    return _leading_format(value) is not None and len(value.split()) > 1


_SCHEMA_DOC = (
    '{"title": "Заголовок", "subtitle": "Подзаголовок (можно пустым)", '
    '"sections": [{"heading": "Раздел", "paragraphs": ["абзац"], '
    '"bullets": ["пункт"], "table": {"columns": ["Колонка"], '
    '"rows": [["значение"]]}}]}'
)
_SCHEMA_PPTX = (
    '{"title": "Заголовок", "subtitle": "Подзаголовок (можно пустым)", '
    '"accent": "#4f8cff", "cover_query": "english photo query", '
    '"slides": [{"title": "Слайд", "bullets": ["пункт"], "notes": "заметки", '
    '"image_query": "english photo query"}]}'
)
_SCHEMA_TABLE = (
    '{"title": "Заголовок", "columns": ["Колонка 1", "Колонка 2"], '
    '"rows": [["значение 1", "значение 2"]]}'
)
_SCHEMA_JSON = '{"title": "Заголовок", "data": {"ключ": "значение"}}'


def _system_prompt(fmt: str) -> str:
    if fmt == "pptx":
        schema = _SCHEMA_PPTX
        detail = (
            "Сделай 6–12 слайдов. На каждом 3–6 коротких пунктов, без простыней текста. "
            "Первый слайд — титульный, последний — выводы. "
            "В image_query и cover_query дай 2–4 английских слова для поиска фото по теме."
        )
    elif fmt in {"xlsx", "csv"}:
        schema = _SCHEMA_TABLE
        detail = (
            "Сделай осмысленную таблицу: 3–8 колонок и 10–30 строк данных. "
            "Числа пиши числами, если это уместно."
        )
    elif fmt == "json":
        schema = _SCHEMA_JSON
        detail = "В поле data верни произвольный валидный JSON, который просили."
    else:
        schema = _SCHEMA_DOC
        detail = (
            "Сделай 4–10 разделов. В каждом 2–5 абзацев или 3–7 пунктов списка. "
            "Если уместна таблица — добавь её в раздел."
        )
    return (
        "Ты — движок генерации документов. Верни ТОЛЬКО валидный JSON без "
        "markdown-обёртки, без пояснений и без текста до/после JSON.\n"
        f"Схема: {schema}\n"
        f"{detail}\n"
        "Пиши по-русски, содержательно и по существу запроса. Не упоминай, что ты ИИ. "
        "В тексте не используй markdown-разметку, только обычные абзацы и переносы строк."
    )


async def build_spec(prompt: str, fmt: str) -> dict:
    messages = [
        {"role": "system", "content": _system_prompt(fmt)},
        {"role": "user", "content": (prompt or "").strip() or "Сделай документ на свободную тему."},
    ]
    try:
        raw = await llm.chat(
            messages,
            temperature=0.4,
            max_tokens=settings.spec_max_tokens,
            repeat_penalty=1.02,
        )
    except LLMError as exc:
        raise DocGenError(f"модель недоступна: {exc}") from exc
    if not raw.strip():
        raise DocGenError("модель вернула пустой ответ")
    try:
        spec = _extract_json(raw)
    except (ValueError, TypeError) as exc:
        log.warning("DocGen: не удалось разобрать JSON, делаю текстовый фолбэк: %s", exc)
        spec = _spec_from_text(raw, fmt)
    return _normalize(spec, fmt)


def _extract_json(text: str) -> dict:
    value = (text or "").strip()
    value = re.sub(r"^```(?:json)?\s*", "", value, flags=re.I)
    value = re.sub(r"\s*```$", "", value)
    start = value.find("{")
    end = value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("в ответе нет JSON-объекта")
    value = value[start : end + 1]
    value = re.sub(r",\s*([}\]])", r"\1", value)
    data = json.loads(value)
    if not isinstance(data, dict):
        raise ValueError("JSON — не объект")
    return data


def _spec_from_text(text: str, fmt: str) -> dict:
    value = (text or "").strip()
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    title = lines[0][:120] if lines else "Документ"
    body = lines[1:] if len(lines) > 1 else lines
    paragraphs = [line for line in body if not line.startswith(("-", "•", "*"))]
    bullets = [line.lstrip("-•* ").strip() for line in body if line.startswith(("-", "•", "*"))]
    if fmt == "pptx":
        return {
            "title": title,
            "slides": [{"title": title, "bullets": (bullets or paragraphs)[:6]}],
        }
    if fmt in {"xlsx", "csv", "json"}:
        raise DocGenError("модель вернула не JSON, файл не собран")
    return {
        "title": title,
        "sections": [{"heading": "", "paragraphs": paragraphs, "bullets": bullets}],
    }


def _as_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _normalize(spec: dict, fmt: str) -> dict:
    title = _as_text(spec.get("title")) or "Документ"
    spec["title"] = title[:200]
    spec["subtitle"] = _as_text(spec.get("subtitle"))[:300]

    if fmt == "json":
        if "data" not in spec:
            data = {
                key: value
                for key, value in spec.items()
                if key not in {"title", "subtitle"}
            }
            spec["data"] = data or {"text": spec["subtitle"] or title}
        return spec

    if fmt in {"xlsx", "csv"}:
        columns = [_as_text(c) for c in (spec.get("columns") or []) if _as_text(c)]
        rows = []
        for row in spec.get("rows") or []:
            if isinstance(row, dict):
                rows.append([_as_text(row.get(c, "")) for c in columns])
            elif isinstance(row, (list, tuple)):
                rows.append([_as_text(c) for c in row])
        if not columns and rows:
            columns = [f"Колонка {i + 1}" for i in range(max(len(r) for r in rows))]
        if not columns:
            columns = ["Колонка 1"]
        spec["columns"] = columns
        spec["rows"] = [row + [""] * (len(columns) - len(row)) for row in rows]
        return spec

    if fmt == "pptx":
        accent = _as_text(spec.get("accent")).lower()
        spec["accent"] = accent if re.fullmatch(r"#[0-9a-f]{6}", accent) else "#4f8cff"
        spec["cover_query"] = _as_text(spec.get("cover_query"))[:120]
        slides = []
        for slide in spec.get("slides") or []:
            if not isinstance(slide, dict):
                continue
            bullets = [_as_text(b) for b in (slide.get("bullets") or []) if _as_text(b)]
            slides.append(
                {
                    "title": _as_text(slide.get("title")) or title,
                    "bullets": bullets or [_as_text(slide.get("text"))],
                    "notes": _as_text(slide.get("notes")),
                    "image_query": _as_text(slide.get("image_query"))[:120],
                }
            )
        if not slides:
            slides = [{"title": title, "bullets": [spec["subtitle"] or "Содержание"], "notes": ""}]
        spec["slides"] = slides
        return spec

    sections = []
    for section in spec.get("sections") or []:
        if not isinstance(section, dict):
            continue
        paragraphs = [_as_text(p) for p in (section.get("paragraphs") or []) if _as_text(p)]
        bullets = [_as_text(b) for b in (section.get("bullets") or []) if _as_text(b)]
        table = section.get("table")
        if isinstance(table, dict):
            columns = [_as_text(c) for c in (table.get("columns") or []) if _as_text(c)]
            rows = [
                [_as_text(c) for c in row]
                for row in (table.get("rows") or [])
                if isinstance(row, (list, tuple))
            ]
            table = {"columns": columns, "rows": rows} if columns else None
        else:
            table = None
        if paragraphs or bullets or table:
            sections.append(
                {
                    "heading": _as_text(section.get("heading")),
                    "paragraphs": paragraphs,
                    "bullets": bullets,
                    "table": table,
                }
            )
    if not sections:
        text = _as_text(spec.get("text")) or spec["subtitle"] or title
        sections = [{"heading": "", "paragraphs": [text], "bullets": [], "table": None}]
    spec["sections"] = sections
    return spec


def _safe_name(title: str, ext: str) -> str:
    base = re.sub(r"[^\w\s.-]+", "", title or "", flags=re.UNICODE)
    base = re.sub(r"\s+", " ", base).strip(" .-_")[:70] or "document"
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return f"{stamp}-{base}-{uuid.uuid4().hex[:4]}{ext}"


def _table_rows(section: dict) -> list[list[str]]:
    table = section.get("table") or {}
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    if not columns:
        return []
    return [columns, *rows]


def _write_docx(path: Path, spec: dict) -> None:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    styles = doc.styles
    try:
        styles["Normal"].font.name = "Calibri"
        styles["Normal"].font.size = Pt(11)
    except KeyError:
        pass

    doc.add_heading(spec["title"], level=0)
    if spec.get("subtitle"):
        doc.add_paragraph(spec["subtitle"])

    for section in spec["sections"]:
        if section.get("heading"):
            doc.add_heading(section["heading"], level=1)
        for paragraph in section.get("paragraphs") or []:
            doc.add_paragraph(paragraph)
        for bullet in section.get("bullets") or []:
            doc.add_paragraph(bullet, style="List Bullet")
        rows = _table_rows(section)
        if rows:
            width = max(len(row) for row in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c in range(width):
                    table.cell(r, c).text = row[c] if c < len(row) else ""
    doc.save(path)


def _pdf_fonts() -> tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for regular, bold in candidates:
        if Path(regular).exists():
            try:
                pdfmetrics.registerFont(TTFont("DocFont", regular))
                bold_name = "DocFont"
                if Path(bold).exists():
                    pdfmetrics.registerFont(TTFont("DocFont-Bold", bold))
                    bold_name = "DocFont-Bold"
                return "DocFont", bold_name
            except Exception:
                log.debug("DocGen: не удалось подключить шрифт %s", regular, exc_info=True)
    return "Helvetica", "Helvetica-Bold"


def _write_pdf(path: Path, spec: dict) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = _pdf_fonts()
    title_style = ParagraphStyle(
        "DocTitle", fontName=bold, fontSize=22, leading=27, spaceAfter=10
    )
    subtitle_style = ParagraphStyle(
        "DocSubtitle", fontName=regular, fontSize=12, leading=16,
        textColor="#555555", spaceAfter=14,
    )
    heading_style = ParagraphStyle(
        "DocHeading", fontName=bold, fontSize=15, leading=19, spaceBefore=12, spaceAfter=6
    )
    body_style = ParagraphStyle(
        "DocBody", fontName=regular, fontSize=11, leading=15, spaceAfter=6
    )
    bullet_style = ParagraphStyle(
        "DocBullet", fontName=regular, fontSize=11, leading=15, leftIndent=14, spaceAfter=3
    )

    def para(text: str, style) -> Paragraph:
        safe = xml_escape(str(text)).replace("\n", "<br/>")
        return Paragraph(safe, style)

    story = [para(spec["title"], title_style)]
    if spec.get("subtitle"):
        story.append(para(spec["subtitle"], subtitle_style))

    for section in spec["sections"]:
        if section.get("heading"):
            story.append(para(section["heading"], heading_style))
        for paragraph in section.get("paragraphs") or []:
            story.append(para(paragraph, body_style))
        for bullet in section.get("bullets") or []:
            story.append(para(f"• {bullet}", bullet_style))
        rows = _table_rows(section)
        if rows:
            width = max(len(row) for row in rows)
            data = [[para(row[c] if c < len(row) else "", body_style) for c in range(width)] for row in rows]
            table = Table(data, repeatRows=1, hAlign="LEFT")
            table.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.5, "#999999"),
                        ("BACKGROUND", (0, 0), (-1, 0), "#eeeeee"),
                        ("FONTNAME", (0, 0), (-1, 0), bold),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 4),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ]
                )
            )
            story.extend([Spacer(1, 0.2 * cm), table, Spacer(1, 0.3 * cm)])

    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title=spec["title"],
    )
    doc.build(story)


def _pptx_color(value: str, default: str = "4F8CFF") -> str:
    value = (value or "").lstrip("#")
    return value.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", value) else default


def _pptx_alpha(shape, opacity: float) -> None:
    try:
        from lxml import etree
        from pptx.oxml.ns import qn

        solid = shape._element.spPr.solidFill
        color = solid.find(qn("a:srgbClr"))
        if color is None:
            return
        node = etree.SubElement(color, qn("a:alpha"))
        node.set("val", str(int(max(0.0, min(1.0, opacity)) * 100000)))
    except Exception:
        pass


def _pptx_box(slide, left, top, width, height, color, opacity: float = 1.0, shape=None):
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    kind = shape or MSO_SHAPE.RECTANGLE
    box = slide.shapes.add_shape(kind, Inches(left), Inches(top), Inches(width), Inches(height))
    box.fill.solid()
    box.fill.fore_color.rgb = RGBColor.from_string(color)
    box.line.fill.background()
    box.shadow.inherit = False
    if opacity < 1.0:
        _pptx_alpha(box, opacity)
    return box


def _pptx_text(slide, value, left, top, width, height, size=18, color="0F172A",
               bold=False, align=None, font="Arial", spacing=1.12):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = 0
    frame.margin_right = 0
    frame.margin_top = 0
    frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.TOP
    paragraph = frame.paragraphs[0]
    paragraph.alignment = align or PP_ALIGN.LEFT
    paragraph.line_spacing = spacing
    run = paragraph.add_run()
    run.text = str(value)
    run.font.name = font
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)
    return box


def _pptx_bullets(slide, values, left, top, width, height, size=18, color="334155"):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = 0
    frame.margin_right = 0
    frame.margin_top = 0
    frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.TOP
    for index, value in enumerate(values[:7]):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.LEFT
        paragraph.line_spacing = 1.15
        paragraph.space_after = Pt(10)
        run = paragraph.add_run()
        run.text = "•  " + str(value)
        run.font.name = "Arial"
        run.font.size = Pt(size)
        run.font.color.rgb = RGBColor.from_string(color)
    return box


def _pptx_picture(slide, path: str | None, left, top, width, height) -> bool:
    from pptx.util import Inches

    if not path:
        return False
    try:
        slide.shapes.add_picture(path, Inches(left), Inches(top), Inches(width), Inches(height))
        return True
    except Exception:
        return False


def _write_pptx(path: Path, spec: dict) -> None:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    accent = _pptx_color(spec.get("accent", "#4f8cff"))
    dark = "0B1224"
    titles = spec.get("slides") or []
    total = len(titles) + 1
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    cover = prs.slides.add_slide(blank)
    _pptx_box(cover, 0, 0, 13.333, 7.5, dark)
    has_cover = _pptx_picture(cover, spec.get("cover_image"), 0, 0, 13.333, 7.5)
    if has_cover:
        overlay = _pptx_box(cover, 0, 0, 13.333, 7.5, "040816", 0.58)
    for left, top, size, opacity in [(-1.1, -1.4, 3.6, 0.16), (11.2, 4.9, 3.4, 0.12)]:
        circle = _pptx_box(cover, left, top, size, size, accent, opacity, MSO_SHAPE.OVAL)
    _pptx_box(cover, 0.78, 1.52, 1.25, 0.07, accent)
    _pptx_text(cover, "ПРЕЗЕНТАЦИЯ", 0.78, 1.16, 6.0, 0.35, 11, accent, True)
    title = str(spec.get("title") or "")[:120]
    _pptx_text(cover, title, 0.78, 1.9, 10.6, 2.1, 46 if len(title) < 44 else 38, "FFFFFF", True)
    subtitle = str(spec.get("subtitle") or "")[:220]
    if subtitle:
        _pptx_text(cover, subtitle, 0.78, 4.25, 9.4, 1.4, 20, "D7E1F5")
    _pptx_text(cover, "Материалы подготовлены автоматически", 0.78, 6.72, 7.0, 0.35, 10, "9AA7C2")

    for index, item in enumerate(titles):
        slide = prs.slides.add_slide(blank)
        _pptx_box(slide, 0, 0, 13.333, 7.5, "F8FAFC")
        _pptx_box(slide, 0, 0, 0.22, 7.5, accent)
        _pptx_text(slide, f"{index + 1:02d} / {total:02d}", 0.78, 0.48, 3.0, 0.32, 10, accent, True)
        slide_title = str(item.get("title") or spec.get("title") or "")[:130]
        _pptx_text(slide, slide_title, 0.78, 0.86, 5.95, 1.35, 30 if len(slide_title) < 56 else 24, "0F172A", True)
        _pptx_box(slide, 0.78, 2.16, 0.92, 0.06, accent)
        bullets = item.get("bullets") or []
        size = 18 if len(bullets) <= 4 else 16
        _pptx_bullets(slide, bullets, 0.78, 2.48, 5.95, 4.15, size, "334155")
        _pptx_box(slide, 6.98, 0.95, 5.58, 5.58, "E2E8F0")
        if not _pptx_picture(slide, item.get("image_path"), 6.86, 0.83, 5.58, 5.58):
            _pptx_box(slide, 6.86, 0.83, 5.58, 5.58, accent, 0.13, MSO_SHAPE.ROUNDED_RECTANGLE)
            _pptx_text(slide, f"{index + 1:02d}", 8.42, 2.55, 2.4, 1.4, 74, accent, True, PP_ALIGN.CENTER)
            _pptx_text(slide, "Иллюстрация", 8.42, 4.05, 2.4, 0.4, 13, "64748B", False, PP_ALIGN.CENTER)
        _pptx_box(slide, 0.78, 6.9, 11.78, 0.012, "D8E0EC")
        _pptx_text(slide, str(spec.get("title") or "")[:64], 0.78, 7.0, 8.0, 0.3, 9, "64748B")
        _pptx_text(slide, str(index + 2), 11.9, 7.0, 0.65, 0.3, 9, "64748B", False, PP_ALIGN.RIGHT)
        notes = str(item.get("notes") or "").strip()
        if notes:
            slide.notes_slide.notes_text_frame.text = notes

    credits = [str(item) for item in (spec.get("image_credits") or []) if str(item).strip()]
    if credits:
        slide = prs.slides.add_slide(blank)
        _pptx_box(slide, 0, 0, 13.333, 7.5, dark)
        _pptx_box(slide, 0.78, 1.22, 1.25, 0.07, accent)
        _pptx_text(slide, "Источники фотографий", 0.78, 1.45, 11.0, 0.9, 34, "FFFFFF", True)
        lines = "\n".join(f"•  {line[:170]}" for line in credits[:9])
        _pptx_text(slide, lines, 0.78, 2.55, 11.8, 3.9, 11, "C9D5EA", spacing=1.25)
        _pptx_text(slide, "Openverse · CC0, Public Domain, CC BY, CC BY-SA", 0.78, 6.7, 10.0, 0.35, 10, "8FA1BD")

    prs.save(path)


def _write_xlsx(path: Path, spec: dict) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", "", spec["title"])[:31] or "Таблица"

    columns = spec["columns"]
    ws.append(columns)
    for row in spec["rows"]:
        ws.append(row)

    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    for index, column in enumerate(columns, 1):
        values = [str(column), *[str(row[index - 1]) for row in spec["rows"] if index - 1 < len(row)]]
        width = max((len(value) for value in values), default=10)
        ws.column_dimensions[get_column_letter(index)].width = min(50, max(10, width + 2))

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(path)


def _write_csv(path: Path, spec: dict) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(spec["columns"])
        writer.writerows(spec["rows"])


def _plain_document(spec: dict) -> str:
    lines = [spec["title"]]
    if spec.get("subtitle"):
        lines += ["", spec["subtitle"]]
    for section in spec["sections"]:
        lines.append("")
        if section.get("heading"):
            lines += [section["heading"], ""]
        for paragraph in section.get("paragraphs") or []:
            lines += [paragraph, ""]
        for bullet in section.get("bullets") or []:
            lines.append(f"• {bullet}")
        rows = _table_rows(section)
        if rows:
            lines.append("")
            for row in rows:
                lines.append(" | ".join(row))
    return "\n".join(lines).strip() + "\n"


def _write_txt(path: Path, spec: dict) -> None:
    path.write_text(_plain_document(spec), encoding="utf-8")


def _write_md(path: Path, spec: dict) -> None:
    lines = [f"# {spec['title']}"]
    if spec.get("subtitle"):
        lines += ["", f"*{spec['subtitle']}*"]
    for section in spec["sections"]:
        lines.append("")
        if section.get("heading"):
            lines += [f"## {section['heading']}", ""]
        for paragraph in section.get("paragraphs") or []:
            lines += [paragraph, ""]
        for bullet in section.get("bullets") or []:
            lines.append(f"- {bullet}")
        rows = _table_rows(section)
        if rows:
            lines.append("")
            lines.append("| " + " | ".join(rows[0]) + " |")
            lines.append("| " + " | ".join("---" for _ in rows[0]) + " |")
            for row in rows[1:]:
                lines.append("| " + " | ".join(row) + " |")
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def _write_html(path: Path, spec: dict) -> None:
    body = [f"<h1>{xml_escape(spec['title'])}</h1>"]
    if spec.get("subtitle"):
        body.append(f"<p class='subtitle'>{xml_escape(spec['subtitle'])}</p>")
    for section in spec["sections"]:
        if section.get("heading"):
            body.append(f"<h2>{xml_escape(section['heading'])}</h2>")
        for paragraph in section.get("paragraphs") or []:
            body.append(f"<p>{xml_escape(paragraph).replace(chr(10), '<br>')}</p>")
        if section.get("bullets"):
            body.append("<ul>" + "".join(f"<li>{xml_escape(b)}</li>" for b in section["bullets"]) + "</ul>")
        rows = _table_rows(section)
        if rows:
            head = "".join(f"<th>{xml_escape(c)}</th>" for c in rows[0])
            rest = "".join(
                "<tr>" + "".join(f"<td>{xml_escape(c)}</td>" for c in row) + "</tr>"
                for row in rows[1:]
            )
            body.append(f"<table><thead><tr>{head}</tr></thead><tbody>{rest}</tbody></table>")
    document = (
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
        f"<title>{xml_escape(spec['title'])}</title>"
        "<style>body{font-family:Arial,sans-serif;max-width:900px;margin:40px auto;"
        "line-height:1.6;color:#222}h1{font-size:32px}h2{margin-top:28px}"
        "table{border-collapse:collapse;width:100%}th,td{border:1px solid #bbb;"
        "padding:6px;text-align:left}th{background:#eee}.subtitle{color:#666}</style>"
        f"</head><body>{''.join(body)}</body></html>"
    )
    path.write_text(document, encoding="utf-8")


def _write_json(path: Path, spec: dict) -> None:
    payload = spec.get("data", spec)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


_BUILDERS = {
    "docx": _write_docx,
    "pdf": _write_pdf,
    "pptx": _write_pptx,
    "xlsx": _write_xlsx,
    "csv": _write_csv,
    "txt": _write_txt,
    "md": _write_md,
    "html": _write_html,
    "json": _write_json,
}


async def _attach_pptx_images(spec: dict, prompt: str) -> Path | None:
    if not settings.web_images:
        return None
    from . import webimages

    folder = settings.data_dir / "generated" / f"ppt-img-{uuid.uuid4().hex}"
    slides = spec.get("slides") or []
    queries = [
        slide.get("image_query") or f"{prompt} {slide.get('title') or ''}".strip()
        for slide in slides[:10]
    ]
    cover_query = spec.get("cover_query") or prompt
    try:
        cover_result, slide_results = await asyncio.gather(
            webimages.fetch_many(
                [cover_query], folder, crop=(1600, 900), wide=True, prefix="cover"
            ),
            webimages.fetch_many(
                queries, folder, crop=(1100, 1100), prefix="slide"
            ),
        )
    except Exception:
        log.exception("DocGen: не удалось скачать фото для презентации")
        shutil.rmtree(folder, ignore_errors=True)
        return None
    cover = cover_result[0] if cover_result else None
    if cover is not None:
        spec["cover_image"] = str(cover.path)
    credits = []
    for slide, image in zip(slides, slide_results):
        if image is None:
            continue
        slide["image_path"] = str(image.path)
        credits.append(image.credit)
    if cover is not None:
        credits.insert(0, cover.credit)
    spec["image_credits"] = credits
    return folder


def cleanup(max_age_hours: int = 48) -> None:
    folder = settings.data_dir / "generated"
    if not folder.exists():
        return
    cutoff = time.time() - max_age_hours * 3600
    for item in folder.glob("*"):
        try:
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink()
        except OSError:
            pass


async def generate_file(prompt: str, fmt: str) -> GeneratedFile:
    fmt = (fmt or "").lower()
    if fmt not in FORMATS:
        raise DocGenError(f"неизвестный формат: {fmt}")
    prompt = strip_format(prompt).strip()
    if not prompt:
        raise DocGenError("не указано, что должно быть в файле")
    if fmt == "site":
        from . import sitegen

        return await sitegen.generate_site(prompt)

    spec = await build_spec(prompt, fmt)
    folder = settings.data_dir / "generated"
    folder.mkdir(parents=True, exist_ok=True)
    cleanup()

    tmp_dir: Path | None = None
    if fmt == "pptx":
        tmp_dir = await _attach_pptx_images(spec, prompt)

    filename = _safe_name(spec["title"], FORMATS[fmt]["ext"])
    path = folder / filename
    builder = _BUILDERS[fmt]
    try:
        await asyncio.to_thread(builder, path, spec)
    except Exception as exc:
        log.exception("DocGen: не удалось собрать %s", fmt)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise DocGenError(f"не удалось собрать файл: {exc}") from exc
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    size = path.stat().st_size
    caption = (
        f"{spec['title'][:180]}\n"
        f"{FORMATS[fmt]['label']} · {max(1, round(size / 1024))} КБ"
    )
    return GeneratedFile(path=path, filename=filename, mime=FORMATS[fmt]["mime"], caption=caption)


def formats_help() -> str:
    rows = [
        ("site", "многостраничный сайт (ZIP)"),
        ("docx", "Word-документ"),
        ("pdf", "PDF"),
        ("pptx", "презентация PowerPoint"),
        ("xlsx", "таблица Excel"),
        ("csv", "таблица CSV"),
        ("txt", "обычный текст"),
        ("md", "Markdown"),
        ("json", "JSON"),
        ("html", "HTML-страница"),
    ]
    return "\n".join(f"• <code>{fmt}</code> — {label}" for fmt, label in rows)
