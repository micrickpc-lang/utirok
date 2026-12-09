from __future__ import annotations

import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.request import urlopen


def _resolve_root() -> Path:
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent
    base = Path(sys.executable).resolve().parent
    for candidate in (base, base.parent, *base.parents):
        if (candidate / "data" / "bot.db").exists() or (candidate / "start.ps1").exists():
            return candidate
    return base


ROOT = _resolve_root()
DB = ROOT / "data" / "bot.db"
LOG_FILE = ROOT / "logs" / "utirok.log"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
_WCA_ACCENT_POLICY = 19
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_DWMSBT_TRANSIENTWINDOW = 3


def _apply_native_glass(window: tk.Tk) -> bool:
    if sys.platform != "win32":
        return False
    try:
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()

        class AccentPolicy(ctypes.Structure):
            _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int),
                        ("color", ctypes.c_uint), ("animation", ctypes.c_int)]

        class CompositionData(ctypes.Structure):
            _fields_ = [("attribute", ctypes.c_int), ("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]

        policy = AccentPolicy(_ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, 0xD010141C, 0)
        data = CompositionData(_WCA_ACCENT_POLICY, ctypes.addressof(policy), ctypes.sizeof(policy))
        ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))
        backdrop = ctypes.c_int(_DWMSBT_TRANSIENTWINDOW)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(backdrop), ctypes.sizeof(backdrop)
        )
        return True
    except (AttributeError, OSError):
        return False


def _alive(widget: tk.Misc | None) -> bool:
    try:
        return widget is not None and bool(widget.winfo_exists())
    except tk.TclError:
        return False


def _time(value: object, with_seconds: bool = False) -> str:
    if not value:
        return "—"
    try:
        fmt = "%H:%M:%S" if with_seconds else "%d.%m.%Y %H:%M"
        return datetime.fromtimestamp(int(value)).strftime(fmt)
    except (TypeError, ValueError, OSError):
        return str(value)


def _short(value: object, size: int = 86) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def _read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = (ROOT / ".env").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _mask_secret(value: str) -> str:
    if not value:
        return "—"
    return f"задан ({len(value)} символов)"


def ollama_exe() -> str | None:
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(Path(program_files) / "Ollama" / "ollama.exe")
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return shutil.which("ollama")


class AdminApp(tk.Tk):
    BG = "#0B0F15"
    SIDEBAR = "#0E131C"
    CARD = "#141A24"
    CARD_ALT = "#181F2B"
    BORDER = "#253044"
    TEXT = "#F1F5FA"
    MUTED = "#8290A6"
    BLUE = "#3FA8E8"
    BLUE_SOFT = "#173B55"
    GREEN = "#27C78B"
    RED = "#EF476F"
    PURPLE = "#8A6BE8"

    def __init__(self) -> None:
        super().__init__()
        self.title("TG Control Panel — Администрирование")
        self.geometry("1240x780")
        self.minsize(1040, 650)
        self.configure(bg=self.BG)
        self._glass = False
        self._selected_user: int | None = None
        self._detail_window: tk.Toplevel | None = None
        self._active_page = "overview"
        self._closing = False
        self._restoring_selection = False
        self._refresh_job: str | None = None
        self._refresh_future = None
        self._refresh_running = False
        self._refresh_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="admin-refresh")
        self._log_pos: int | None = None
        self._build_styles()
        self._build_shell()
        self.after(80, self._enable_glass)
        self.refresh()

    def destroy(self) -> None:
        self._closing = True
        if self._refresh_job:
            try:
                self.after_cancel(self._refresh_job)
            except tk.TclError:
                pass
            self._refresh_job = None
        self._refresh_executor.shutdown(wait=False, cancel_futures=True)
        super().destroy()

    def _build_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background=self.BG)
        style.configure("Sidebar.TFrame", background=self.SIDEBAR)
        style.configure("Card.TFrame", background=self.CARD)
        style.configure("TLabel", background=self.BG, foreground=self.TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=self.BG, foreground=self.MUTED, font=("Segoe UI", 9))
        style.configure("CardLabel.TLabel", background=self.CARD, foreground=self.MUTED, font=("Segoe UI", 9))
        style.configure("CardValue.TLabel", background=self.CARD, foreground=self.TEXT, font=("Segoe UI", 25, "bold"))
        style.configure("CardText.TLabel", background=self.CARD, foreground=self.TEXT, font=("Segoe UI", 10, "bold"))
        style.configure("PageTitle.TLabel", background=self.BG, foreground=self.TEXT, font=("Segoe UI", 20, "bold"))
        style.configure("Section.TLabel", background=self.CARD, foreground=self.TEXT, font=("Segoe UI", 11, "bold"))
        style.configure("SidebarTitle.TLabel", background=self.SIDEBAR, foreground=self.TEXT, font=("Segoe UI", 11, "bold"))
        style.configure("SidebarMuted.TLabel", background=self.SIDEBAR, foreground=self.MUTED, font=("Segoe UI", 8))
        style.configure("Accent.TButton", background=self.BLUE, foreground="#07121C", borderwidth=0,
                        focusthickness=0, padding=(13, 8), font=("Segoe UI", 9, "bold"))
        style.map("Accent.TButton", background=[("active", "#6EC4F2")])
        style.configure("Danger.TButton", background="#401B2A", foreground="#FF6684", borderwidth=0,
                        focusthickness=0, padding=(13, 8), font=("Segoe UI", 9, "bold"))
        style.map("Danger.TButton", background=[("active", "#60243A")])
        style.configure("Quiet.TButton", background=self.CARD_ALT, foreground=self.TEXT, borderwidth=0,
                        focusthickness=0, padding=(11, 8), font=("Segoe UI", 9))
        style.map("Quiet.TButton", background=[("active", "#253044")])
        style.configure("Treeview", background=self.CARD, fieldbackground=self.CARD,
                        foreground=self.TEXT, borderwidth=0, rowheight=36, font=("Segoe UI", 9))
        style.map("Treeview", background=[("selected", "#23445F")], foreground=[("selected", "#FFFFFF")])
        style.configure("Treeview.Heading", background=self.CARD_ALT, foreground=self.MUTED,
                        borderwidth=0, font=("Segoe UI", 8, "bold"))
        style.configure("Vertical.TScrollbar", background=self.CARD_ALT, troughcolor=self.CARD,
                        borderwidth=0, arrowsize=11)

    def _card(self, parent: tk.Misc, padding: int = 0) -> tuple[tk.Frame, tk.Frame]:
        outer = tk.Frame(parent, bg=self.BORDER)
        inner = tk.Frame(outer, bg=self.CARD)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        if padding:
            body = tk.Frame(inner, bg=self.CARD)
            body.pack(fill="both", expand=True, padx=padding, pady=padding)
        else:
            body = inner
        return outer, body

    def _build_shell(self) -> None:
        self.sidebar = ttk.Frame(self, style="Sidebar.TFrame", width=220, padding=(16, 18))
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        brand = ttk.Frame(self.sidebar, style="Sidebar.TFrame")
        brand.pack(fill="x", pady=(0, 28))
        tk.Label(brand, text="✈", bg="#1D8AC7", fg="white", font=("Segoe UI", 13, "bold"),
                 width=2, pady=3).pack(side="left")
        ttk.Label(brand, text="TG Control Panel", style="SidebarTitle.TLabel").pack(side="left", padx=(9, 0))
        tk.Label(self.sidebar, text="ЛОКАЛЬНАЯ СИСТЕМА", bg=self.SIDEBAR, fg=self.MUTED,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 10))

        self.nav_buttons: dict[str, tk.Button] = {}
        nav = [("overview", "▦   Обзор"), ("activity", "▣   Активность"),
               ("users", "♧   Пользователи"), ("model", "▱   Локальный ИИ")]
        for key, label in nav:
            button = tk.Button(self.sidebar, text=label, command=lambda k=key: self.show_page(k),
                               anchor="w", bg=self.SIDEBAR, fg="#9CB2CC", activebackground="#173B55",
                               activeforeground="#D9F0FF", relief="flat", borderwidth=0,
                               font=("Segoe UI", 10), padx=12, pady=10)
            button.pack(fill="x", pady=2)
            self.nav_buttons[key] = button
        tk.Frame(self.sidebar, bg=self.BORDER, height=1).pack(fill="x", pady=20)
        tk.Label(self.sidebar, text="СИСТЕМА", bg=self.SIDEBAR, fg=self.MUTED,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 10))
        settings = tk.Button(self.sidebar, text="⚙   Настройки", command=lambda: self.show_page("settings"),
                             anchor="w", bg=self.SIDEBAR, fg="#9CB2CC", activebackground="#173B55",
                             activeforeground="#D9F0FF", relief="flat", borderwidth=0,
                             font=("Segoe UI", 10), padx=12, pady=10)
        settings.pack(fill="x", pady=2)
        self.nav_buttons["settings"] = settings

        footer = tk.Frame(self.sidebar, bg=self.CARD, highlightbackground=self.BORDER, highlightthickness=1)
        footer.pack(side="bottom", fill="x", pady=(20, 0))
        self.footer_bot = tk.Label(footer, text="Telegram-бот     ● Проверка", bg=self.CARD, fg="#86A3C1",
                                   anchor="w", font=("Segoe UI", 8), padx=10, pady=7)
        self.footer_bot.pack(fill="x")
        self.footer_model = tk.Label(footer, text="ИИ-движок        ● Проверка", bg=self.CARD, fg="#86A3C1",
                                     anchor="w", font=("Segoe UI", 8), padx=10, pady=8)
        self.footer_model.pack(fill="x")

        self.content = tk.Frame(self, bg=self.BG)
        self.content.pack(side="left", fill="both", expand=True)
        self.show_page("overview")

    def _topbar(self, title: str, subtitle: str) -> tk.Frame:
        top = tk.Frame(self.content, bg=self.BG)
        top.pack(fill="x", padx=26, pady=(24, 14))
        left = tk.Frame(top, bg=self.BG)
        left.pack(side="left")
        tk.Label(left, text=title, bg=self.BG, fg=self.TEXT, font=("Segoe UI", 21, "bold")).pack(anchor="w")
        tk.Label(left, text=subtitle, bg=self.BG, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))
        self.clock = tk.Label(top, text="", bg=self.CARD, fg="#AFC2D8", font=("Cascadia Mono", 9), padx=12, pady=8)
        self.clock.pack(side="right", pady=3)
        return top

    def _button_row(self, parent: tk.Misc) -> None:
        row = tk.Frame(parent, bg=self.CARD)
        row.pack(fill="x", pady=(16, 0))
        ttk.Button(row, text="■  Остановить", command=self.stop_bot, style="Danger.TButton").pack(side="left", padx=(0, 9))
        ttk.Button(row, text="⟳  Перезапуск", command=self.restart_bot, style="Quiet.TButton").pack(side="left")

    def _build_overview(self) -> None:
        self._topbar("Обзор системы", "Управление локальным сервером Telegram-бота и модулем автоответов")
        page = tk.Frame(self.content, bg=self.BG)
        page.pack(fill="both", expand=True, padx=26, pady=(0, 22))
        page.rowconfigure(2, weight=1)
        page.columnconfigure(0, weight=1)
        page.columnconfigure(1, weight=1)

        bot_outer, bot_card = self._card(page, 18)
        bot_outer.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 12))
        tk.Label(bot_card, text="Telegram-бот", bg=self.CARD, fg=self.TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.bot_state = tk.Label(bot_card, text="Проверка…", bg=self.CARD, fg=self.MUTED, font=("Cascadia Mono", 9))
        self.bot_state.pack(anchor="w", pady=(4, 0))
        tk.Frame(bot_card, bg=self.BORDER, height=1).pack(fill="x", pady=14)
        self.bot_meta = tk.Label(bot_card, text="Long Polling  ·  MTProto", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9))
        self.bot_meta.pack(anchor="w")
        self._button_row(bot_card)

        model_outer, model_card = self._card(page, 18)
        model_outer.grid(row=0, column=1, sticky="nsew", padx=(8, 0), pady=(0, 12))
        tk.Label(model_card, text="Локальная ИИ-модель", bg=self.CARD, fg=self.TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.model_state = tk.Label(model_card, text="Проверка…", bg=self.CARD, fg=self.MUTED, font=("Cascadia Mono", 9))
        self.model_state.pack(anchor="w", pady=(4, 0))
        tk.Frame(model_card, bg=self.BORDER, height=1).pack(fill="x", pady=14)
        self.model_meta = tk.Label(model_card, text="Ollama  ·  127.0.0.1:11434", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9))
        self.model_meta.pack(anchor="w")
        row = tk.Frame(model_card, bg=self.CARD)
        row.pack(fill="x", pady=(16, 0))
        ttk.Button(row, text="■  Остановить", command=self.stop_model, style="Danger.TButton").pack(side="left", padx=(0, 9))
        ttk.Button(row, text="Запустить", command=self.start_model, style="Quiet.TButton").pack(side="left")

        metrics = tk.Frame(page, bg=self.BG)
        metrics.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        for i in range(4):
            metrics.columnconfigure(i, weight=1)
        self.metric_labels: dict[str, tk.Label] = {}
        for i, (key, title, accent) in enumerate((("users", "Активные пользователи", self.GREEN),
                                                    ("captured", "Перехвачено за 24ч", self.BLUE),
                                                    ("deleted", "Удалено за 24ч", self.PURPLE),
                                                    ("load", "Состояние сервера", self.MUTED))):
            outer, card = self._card(metrics, 14)
            outer.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 5, 5 if i < 3 else 0))
            tk.Label(card, text=title, bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
            value = tk.Label(card, text="—", bg=self.CARD, fg=self.TEXT, font=("Segoe UI", 23, "bold"))
            value.pack(anchor="w", pady=(8, 0))
            tk.Label(card, text="локальные данные", bg=self.CARD, fg=accent, font=("Segoe UI", 8)).pack(anchor="w")
            self.metric_labels[key] = value

        activity_outer, activity_card = self._card(page, 0)
        activity_outer.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(0, 12))
        activity_header = tk.Frame(activity_card, bg=self.CARD, padx=14, pady=12)
        activity_header.pack(fill="x")
        tk.Label(activity_header, text="Мониторинг активности", bg=self.CARD, fg=self.TEXT,
                 font=("Segoe UI", 11, "bold")).pack(side="left")
        tk.Label(activity_header, text="●", bg=self.CARD, fg=self.GREEN, font=("Segoe UI", 10)).pack(side="left", padx=7)
        ttk.Button(activity_header, text="Все", style="Quiet.TButton", command=lambda: self.show_page("activity")).pack(side="right")
        frame = tk.Frame(activity_card, bg=self.CARD)
        frame.pack(fill="both", expand=True)
        self.activity = ttk.Treeview(frame, columns=("time", "user", "kind", "message"), show="headings", height=7)
        for col, title, width in (("time", "Время", 90), ("user", "Пользователь", 150), ("kind", "Событие", 150), ("message", "Описание", 520)):
            self.activity.heading(col, text=title)
            self.activity.column(col, width=width, anchor="w")
        self.activity.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.activity.yview)
        scroll.pack(side="right", fill="y")
        self.activity.configure(yscrollcommand=scroll.set)

        console_outer, console_card = self._card(page, 0)
        console_outer.grid(row=3, column=0, columnspan=2, sticky="ew")
        header = tk.Frame(console_card, bg=self.CARD, padx=14, pady=8)
        header.pack(fill="x")
        tk.Label(header, text="▹  Консоль сервера (utirok.log)", bg=self.CARD, fg="#9CB2CC", font=("Cascadia Mono", 9)).pack(side="left")
        ttk.Button(header, text="Очистить", style="Quiet.TButton", command=self._clear_console).pack(side="right")
        self.console = tk.Text(console_card, height=6, bg="#0A0D12", fg="#A9BED5", insertbackground=self.TEXT,
                               relief="flat", borderwidth=0, font=("Cascadia Mono", 8), padx=12, pady=8)
        self.console.pack(fill="x")
        self._log_pos = None

    def _build_users(self) -> None:
        self._topbar("Пользователи", "Полный доступ к локальным профилям, подключениям и архиву")
        holder = tk.Frame(self.content, bg=self.BG)
        holder.pack(fill="both", expand=True, padx=26, pady=(0, 24))
        outer, card = self._card(holder, 0)
        outer.pack(fill="both", expand=True)
        columns = ("name", "id", "last", "connections")
        self.users_table = ttk.Treeview(card, columns=columns, show="headings", selectmode="browse")
        for col, title, width in (("name", "Пользователь", 260), ("id", "Telegram ID", 150), ("last", "Последняя активность", 190), ("connections", "Подключения", 140)):
            self.users_table.heading(col, text=title)
            self.users_table.column(col, width=width, anchor="w")
        self.users_table.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(card, orient="vertical", command=self.users_table.yview)
        scroll.pack(side="right", fill="y")
        self.users_table.configure(yscrollcommand=scroll.set)
        self.users_table.bind("<<TreeviewSelect>>", self._user_selected)

    def _build_activity(self) -> None:
        self._topbar("Активность", "Последние события архива и удалённых сообщений")
        holder = tk.Frame(self.content, bg=self.BG)
        holder.pack(fill="both", expand=True, padx=26, pady=(0, 24))
        outer, card = self._card(holder, 0)
        outer.pack(fill="both", expand=True)
        columns = ("time", "kind", "user", "chat", "message")
        self.activity_table = ttk.Treeview(card, columns=columns, show="headings")
        for col, title, width in (("time", "Время", 120), ("kind", "Событие", 100),
                                  ("user", "Отправитель", 150), ("chat", "Чат", 180), ("message", "Сообщение", 560)):
            self.activity_table.heading(col, text=title)
            self.activity_table.column(col, width=width, anchor="w")
        self.activity_table.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(card, orient="vertical", command=self.activity_table.yview)
        scroll.pack(side="right", fill="y")
        self.activity_table.configure(yscrollcommand=scroll.set)

    def _build_model(self) -> None:
        self._topbar("Локальный ИИ", "Управление локальным сервером модели Ollama")
        holder = tk.Frame(self.content, bg=self.BG)
        holder.pack(fill="both", expand=True, padx=26, pady=(0, 24))
        outer, card = self._card(holder, 18)
        outer.pack(fill="both", expand=True)
        tk.Label(card, text="Ollama · 127.0.0.1:11434", bg=self.CARD, fg=self.TEXT,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.model_page_state = tk.Label(card, text="Проверка…", bg=self.CARD, fg=self.MUTED,
                                         font=("Cascadia Mono", 10))
        self.model_page_state.pack(anchor="w", pady=(6, 0))
        tk.Frame(card, bg=self.BORDER, height=1).pack(fill="x", pady=14)
        self.model_page_meta = tk.Label(card, text="", bg=self.CARD, fg=self.MUTED,
                                        font=("Segoe UI", 9), justify="left")
        self.model_page_meta.pack(anchor="w")
        self.model_page_tags = tk.Label(card, text="", bg=self.CARD, fg=self.MUTED,
                                        font=("Segoe UI", 9), justify="left")
        self.model_page_tags.pack(anchor="w", pady=(6, 0))
        row = tk.Frame(card, bg=self.CARD)
        row.pack(fill="x", pady=(18, 0))
        ttk.Button(row, text="■  Остановить", command=self.stop_model, style="Danger.TButton").pack(side="left", padx=(0, 9))
        ttk.Button(row, text="Запустить", command=self.start_model, style="Quiet.TButton").pack(side="left")

    def _build_settings(self) -> None:
        self._topbar("Настройки", "Параметры локального сервиса из .env (секреты скрыты)")
        holder = tk.Frame(self.content, bg=self.BG)
        holder.pack(fill="both", expand=True, padx=26, pady=(0, 24))
        outer, card = self._card(holder, 18)
        outer.pack(fill="both", expand=True)
        env = _read_env()
        keys = ("LLM_MODEL", "LLM_NUM_CTX", "LLM_TIMEOUT", "DISC_MAX_TOKENS", "PERSONA",
                "OWNER_ID", "TG_API_ID", "TG_PROXY", "BOT_TOKEN", "TG_API_HASH")
        secret_words = ("TOKEN", "SECRET", "HASH", "PASSWORD", "KEY")
        lines = []
        for key in keys:
            value = env.get(key, "")
            if any(word in key for word in secret_words):
                shown = _mask_secret(value)
            else:
                shown = value or "—"
            lines.append(f"{key:<18} {shown}")
        text = tk.Text(card, bg=self.CARD, fg=self.TEXT, relief="flat", borderwidth=0,
                       font=("Cascadia Mono", 9), padx=4, pady=4, wrap="word")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        row = tk.Frame(card, bg=self.CARD)
        row.pack(fill="x", pady=(12, 0))
        ttk.Button(row, text="Открыть .env", style="Quiet.TButton",
                   command=lambda: self._open_path(ROOT / ".env")).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="Открыть логи", style="Quiet.TButton",
                   command=lambda: self._open_path(ROOT / "logs")).pack(side="left")

    def _open_path(self, path: Path) -> None:
        try:
            if not path.exists():
                messagebox.showinfo("Не найдено", f"{path} отсутствует.")
                return
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror("Ошибка", str(exc))

    def show_page(self, page: str) -> None:
        if self._closing:
            return
        self._active_page = page
        for child in self.content.winfo_children():
            child.destroy()
        for key, button in self.nav_buttons.items():
            button.configure(bg=self.BLUE_SOFT if key == page else self.SIDEBAR,
                             fg="#D9F0FF" if key == page else "#9CB2CC")
        if page == "overview":
            self._build_overview()
        elif page == "users":
            self._build_users()
        elif page == "activity":
            self._build_activity()
        elif page == "model":
            self._build_model()
        else:
            self._build_settings()
        self.refresh()

    def _enable_glass(self) -> None:
        self._glass = _apply_native_glass(self)

    def _hidden_startup(self) -> subprocess.STARTUPINFO:
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        return startup

    def _run_powershell(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", *args],
            cwd=str(ROOT), startupinfo=self._hidden_startup(), creationflags=CREATE_NO_WINDOW,
            capture_output=True, text=True, timeout=30,
        )

    def run_script(self, name: str, *args: str) -> None:
        out = ROOT / "logs" / "admin-control.log"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            with out.open("a", encoding="utf-8") as stream:
                subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                     "-File", str(ROOT / name), *args],
                    cwd=str(ROOT), startupinfo=self._hidden_startup(),
                    creationflags=CREATE_NO_WINDOW,
                    stdout=stream, stderr=stream,
                )
            self._log_console(f"[ADMIN] {name} запущен в фоне")
        except OSError as exc:
            self._log_console(f"[ERROR] {exc}")
            messagebox.showerror("Ошибка запуска", str(exc))

    def start_bot(self) -> None:
        self.run_script("start.ps1")

    def stop_bot(self) -> None:
        self.run_script("stop.ps1")

    def restart_bot(self) -> None:
        self._log_console("[ADMIN] Перезапуск: останавливаю бота…")
        try:
            self._run_powershell("-File", str(ROOT / "stop.ps1"))
        except (OSError, subprocess.SubprocessError) as exc:
            self._log_console(f"[ERROR] stop.ps1: {exc}")
            return
        self._log_console("[ADMIN] Запускаю заново…")
        self.run_script("start.ps1")

    def start_model(self) -> None:
        if self._ollama_info()[0]:
            self._log_console("[ADMIN] Ollama уже запущена")
            return
        exe = ollama_exe()
        if not exe:
            messagebox.showerror("Ollama", "Исполняемый файл Ollama не найден.")
            return
        try:
            subprocess.Popen([exe, "serve"], cwd=str(ROOT), startupinfo=self._hidden_startup(),
                             creationflags=CREATE_NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            messagebox.showerror("Ollama", str(exc))
            return
        self._log_console("[ADMIN] Ollama запущена в фоне")

    def stop_model(self) -> None:
        if not self._ollama_info()[0]:
            self._log_console("[ADMIN] Ollama уже остановлена")
            return
        query = ("Get-CimInstance Win32_Process -Filter \"Name='ollama.exe'\" | "
                 "Where-Object { $_.CommandLine -like '*serve*' } | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        try:
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                 "-Command", query],
                cwd=str(ROOT), startupinfo=self._hidden_startup(),
                creationflags=CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            messagebox.showerror("Ollama", str(exc))
            return
        self._log_console("[ADMIN] Ollama остановлена")

    def _log_console(self, line: str) -> None:
        console = getattr(self, "console", None)
        if _alive(console):
            console.insert("end", f"[{datetime.now():%H:%M:%S}] {line}\n")
            console.see("end")

    def _clear_console(self) -> None:
        console = getattr(self, "console", None)
        if _alive(console):
            console.delete("1.0", "end")
        try:
            size = LOG_FILE.stat().st_size
            with LOG_FILE.open("rb") as stream:
                start = max(0, size - 16384)
                stream.seek(start)
                data = stream.read()
            cut = data.rfind(b"\n")
            self._log_pos = start + cut + 1 if cut >= 0 else size
        except OSError:
            self._log_pos = 0

    def _db(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(DB), timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON")
        return con

    def refresh(self) -> None:
        if self._closing:
            return
        if self._refresh_running:
            return
        if self._refresh_job:
            try:
                self.after_cancel(self._refresh_job)
            except tk.TclError:
                pass
            self._refresh_job = None
        self._refresh_running = True
        self._refresh_future = self._refresh_executor.submit(self._collect_snapshot)
        self._refresh_job = self.after(120, self._poll_refresh)

    def _poll_refresh(self) -> None:
        if self._closing:
            return
        future = self._refresh_future
        if future is None or not future.done():
            self._refresh_job = self.after(150, self._poll_refresh)
            return
        self._refresh_running = False
        try:
            snapshot = future.result()
        except Exception as exc:
            self._log_console(f"[REFRESH] {exc}")
            snapshot = None
        if snapshot is not None:
            self._apply_snapshot(snapshot)
        if not self._closing:
            self._refresh_job = self.after(5000, self.refresh)

    def _collect_snapshot(self) -> dict:
        now = int(datetime.now().timestamp())
        model_online, model_version, model_tags = self._ollama_info()
        snapshot = {
            "bot": self._bot_reachable(),
            "model": model_online,
            "model_version": model_version,
            "model_tags": model_tags,
            "users": 0,
            "captured": 0,
            "deleted": 0,
            "chats": 0,
            "activity": [],
            "events": [],
            "user_rows": [],
        }
        if not DB.exists():
            return snapshot
        try:
            with self._db() as con:
                snapshot["users"] = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                snapshot["captured"] = con.execute("SELECT COUNT(*) FROM messages WHERE ts >= ?", (now - 86400,)).fetchone()[0]
                snapshot["deleted"] = con.execute("SELECT COUNT(*) FROM deletions WHERE deleted_at >= ?", (now - 86400,)).fetchone()[0]
                snapshot["chats"] = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
                snapshot["activity"] = [dict(row) for row in con.execute(
                    "SELECT deleted_at, sender_name, kind, chat_title, text FROM deletions ORDER BY deleted_at DESC LIMIT 12"
                ).fetchall()]
                archived = [dict(row, event="Архив") for row in con.execute(
                    "SELECT ts, sender_name, chat_title, chat_id, text FROM messages ORDER BY ts DESC LIMIT 80"
                ).fetchall()]
                removed = [dict(row, event="Удалено") for row in con.execute(
                    "SELECT deleted_at AS ts, sender_name, chat_title, chat_id, text FROM deletions ORDER BY deleted_at DESC LIMIT 80"
                ).fetchall()]
                events = archived + removed
                events.sort(key=lambda item: item.get("ts") or 0, reverse=True)
                snapshot["events"] = events[:120]
                snapshot["user_rows"] = [dict(row) for row in con.execute(
                    "SELECT u.user_id, COALESCE(u.full_name, u.username, 'Без имени') AS name, u.last_seen, "
                    "COUNT(DISTINCT c.connection_id) AS connections FROM users u "
                    "LEFT JOIN connections c ON c.user_id=u.user_id GROUP BY u.user_id ORDER BY u.last_seen DESC"
                ).fetchall()]
        except sqlite3.Error as exc:
            snapshot["error"] = str(exc)
        return snapshot

    def _apply_snapshot(self, snapshot: dict) -> None:
        bot_online = snapshot["bot"]
        model_online = snapshot["model"]

        if _alive(getattr(self, "clock", None)):
            self.clock.configure(text=f"Время сервера: {datetime.now():%H:%M:%S}")
        if _alive(getattr(self, "bot_state", None)):
            self.bot_state.configure(text="●  Запущен" if bot_online else "■  Остановлен",
                                     fg=self.GREEN if bot_online else self.RED)
        if _alive(getattr(self, "model_state", None)):
            self.model_state.configure(text="●  Активна" if model_online else "■  Остановлена",
                                       fg=self.GREEN if model_online else self.RED)
        if _alive(getattr(self, "footer_bot", None)):
            self.footer_bot.configure(text=f"Telegram-бот     {'● Активен' if bot_online else '■ Остановлен'}",
                                      fg=self.GREEN if bot_online else self.RED)
        if _alive(getattr(self, "footer_model", None)):
            self.footer_model.configure(text=f"ИИ-движок        {'● Активен' if model_online else '■ Остановлен'}",
                                        fg=self.GREEN if model_online else self.RED)

        metric_labels = getattr(self, "metric_labels", None)
        if metric_labels:
            values = {
                "users": str(snapshot["users"]),
                "captured": str(snapshot["captured"]),
                "deleted": str(snapshot["deleted"]),
                "load": f"{snapshot['chats']} чатов",
            }
            for key, label in metric_labels.items():
                if _alive(label):
                    label.configure(text=values[key])

        activity = getattr(self, "activity", None)
        if _alive(activity):
            activity.delete(*activity.get_children())
            for row in snapshot["activity"]:
                activity.insert("", "end", values=(
                    _time(row["deleted_at"], True), row["sender_name"] or "—", "Удалённое сообщение",
                    _short(f"{row['chat_title'] or 'чат'} · {row['text'] or row['kind']}")))

        activity_table = getattr(self, "activity_table", None)
        if _alive(activity_table):
            activity_table.delete(*activity_table.get_children())
            for row in snapshot["events"]:
                activity_table.insert("", "end", values=(
                    _time(row["ts"], True), row.get("event", "—"), row["sender_name"] or "—",
                    row["chat_title"] or str(row["chat_id"]), _short(row["text"], 120)))

        users_table = getattr(self, "users_table", None)
        if _alive(users_table):
            selected = str(self._selected_user) if self._selected_user else None
            self._restoring_selection = True
            try:
                users_table.delete(*users_table.get_children())
                for row in snapshot["user_rows"]:
                    iid = str(row["user_id"])
                    users_table.insert("", "end", iid=iid, values=(
                        row["name"], iid, _time(row["last_seen"]), row["connections"]))
                    if iid == selected:
                        users_table.selection_set(iid)
            finally:
                self._restoring_selection = False

        if _alive(getattr(self, "model_page_state", None)):
            self.model_page_state.configure(
                text="●  Сервер Ollama запущен" if model_online else "■  Сервер Ollama остановлен",
                fg=self.GREEN if model_online else self.RED,
            )
        if _alive(getattr(self, "model_page_meta", None)):
            configured = _read_env().get("LLM_MODEL", "—")
            version = snapshot.get("model_version") or "—"
            self.model_page_meta.configure(text=f"Настроенная модель: {configured}\nВерсия Ollama: {version}")
        if _alive(getattr(self, "model_page_tags", None)):
            tags = snapshot.get("model_tags") or []
            self.model_page_tags.configure(text="Загруженные модели: " + (", ".join(tags[:8]) if tags else "—"))

        if snapshot.get("error"):
            self._log_console(f"[DB] {snapshot['error']}")
        self._load_log_tail()

    def _load_log_tail(self) -> None:
        console = getattr(self, "console", None)
        if not _alive(console):
            return
        try:
            size = LOG_FILE.stat().st_size
        except OSError:
            return
        if self._log_pos is None:
            try:
                with LOG_FILE.open("rb") as stream:
                    start = max(0, size - 16384)
                    stream.seek(start)
                    data = stream.read()
            except OSError:
                return
            cut = data.rfind(b"\n")
            self._log_pos = start + cut + 1 if cut >= 0 else start
            text = data[: cut + 1].decode("utf-8", "replace") if cut >= 0 else ""
            tail = text.splitlines()[-8:]
            if tail:
                console.insert("end", "\n".join(tail) + "\n")
                console.see("end")
            return
        if size < self._log_pos:
            self._log_pos = max(0, size - 16384)
        if size == self._log_pos:
            return
        try:
            with LOG_FILE.open("rb") as stream:
                stream.seek(self._log_pos)
                data = stream.read()
        except OSError:
            return
        cut = data.rfind(b"\n")
        if cut < 0:
            return
        consumed = data[: cut + 1]
        self._log_pos += len(consumed)
        text = consumed.decode("utf-8", "replace")
        if text:
            console.insert("end", text)
            console.see("end")

    def _user_selected(self, _event: object = None) -> None:
        if self._restoring_selection:
            return
        table = getattr(self, "users_table", None)
        if not _alive(table):
            return
        selected = table.selection()
        if not selected:
            return
        user_id = int(selected[0])
        if user_id == self._selected_user and _alive(self._detail_window):
            self._detail_window.lift()
            return
        self._selected_user = user_id
        self._show_user(user_id)

    def _show_user(self, user_id: int) -> None:
        if not DB.exists():
            return
        try:
            with self._db() as con:
                user = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
                connections = con.execute("SELECT * FROM connections WHERE user_id=? ORDER BY updated_at DESC", (user_id,)).fetchall()
                prefs = con.execute("SELECT key, value FROM user_settings WHERE user_id=? ORDER BY key", (user_id,)).fetchall()
                chats = con.execute("SELECT * FROM chats WHERE owner_id=? ORDER BY last_seen DESC LIMIT 100", (user_id,)).fetchall()
                stats = con.execute("SELECT (SELECT COUNT(*) FROM messages WHERE owner_id=?) messages, (SELECT COUNT(*) FROM deletions WHERE owner_id=?) deletions, (SELECT COUNT(*) FROM chats WHERE owner_id=?) chats", (user_id, user_id, user_id)).fetchone()
                recent = con.execute("SELECT sender_name, chat_title, kind, text, deleted_at FROM deletions WHERE owner_id=? ORDER BY deleted_at DESC LIMIT 12", (user_id,)).fetchall()
        except sqlite3.Error as exc:
            messagebox.showerror("Ошибка базы", str(exc))
            return
        if not user:
            return

        if _alive(self._detail_window):
            self._detail_window.destroy()
        detail = tk.Toplevel(self)
        self._detail_window = detail
        detail.title(f"Пользователь · {user['full_name'] or user_id}")
        detail.geometry("760x620")
        detail.configure(bg=self.BG)
        self._enable_child_glass(detail)
        body = tk.Frame(detail, bg=self.CARD)
        body.pack(fill="both", expand=True, padx=18, pady=18)
        text = tk.Text(body, bg=self.CARD, fg=self.TEXT, relief="flat", borderwidth=0,
                       font=("Cascadia Mono", 9), padx=14, pady=14, wrap="word")
        text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        lines = [
            "PROFILE",
            f"Name: {user['full_name'] or '—'}",
            f"Username: @{user['username']}" if user['username'] else "Username: —",
            f"Telegram ID: {user_id}",
            f"First seen: {_time(user['first_seen'])}",
            f"Last seen: {_time(user['last_seen'])}",
            "",
            "ASSISTANT DATA",
            f"Archived messages: {stats['messages']}",
            f"Deleted messages: {stats['deletions']}",
            f"Known chats: {stats['chats']}",
        ]
        lines += [f"Preference · {row['key']}: {row['value']}" for row in prefs]
        lines += ["", "BUSINESS CONNECTIONS"]
        lines += [f"• {row['full_name'] or row['username'] or 'Account'} · {'enabled' if row['is_enabled'] else 'disabled'} · can_reply={row['can_reply']}" for row in connections] or ["• No Business connections recorded"]
        lines += ["", "KNOWN CHATS"] + [f"• {row['title'] or row['username'] or row['chat_id']} · {row['type'] or 'private'} · last={_time(row['last_seen'])}" for row in chats]
        lines += ["", "RECENT DELETED RECORDS"] + [f"• {_time(row['deleted_at'])} · {row['sender_name'] or 'Unknown'} · {row['kind']}: {_short(row['text'], 220)}" for row in recent]
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

    def _enable_child_glass(self, child: tk.Toplevel) -> None:
        self.after(60, lambda: _apply_native_glass(child))

    @staticmethod
    def _reachable(url: str) -> bool:
        try:
            with urlopen(url, timeout=1) as response:
                return response.status == 200
        except Exception:
            return False

    def _bot_reachable(self) -> bool:
        try:
            query = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
                     "Where-Object { $_.CommandLine -like '*app.main*' } | Select-Object -First 1")
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", query],
                capture_output=True, text=True, creationflags=CREATE_NO_WINDOW, timeout=10,
            )
            return bool(result.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            return False

    def _ollama_info(self) -> tuple[bool, str, list[str]]:
        version = ""
        tags: list[str] = []
        try:
            with urlopen("http://127.0.0.1:11434/api/version", timeout=1) as response:
                if response.status == 200:
                    version = str(json.loads(response.read().decode("utf-8")).get("version", ""))
        except Exception:
            pass
        if version:
            try:
                with urlopen("http://127.0.0.1:11434/api/tags", timeout=1) as response:
                    if response.status == 200:
                        payload = json.loads(response.read().decode("utf-8"))
                        tags = [str(item.get("name", "")) for item in payload.get("models", [])]
            except Exception:
                pass
        return bool(version), version, [tag for tag in tags if tag]

    def _model_reachable(self) -> bool:
        return self._ollama_info()[0]


if __name__ == "__main__":
    AdminApp().mainloop()
