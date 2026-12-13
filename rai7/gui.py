"""The small, local rAi7 workstation console.

Run with ``python3 -m rai7.gui``.  No web server or privileged GUI process is
needed: all data and actions pass through the same backend as the CLI.  Tk is
only touched by the main thread; bounded background calls keep the UI usable
when a service or command is unavailable.
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import stat
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

from .jobs import JobManager
from .system import (SystemMonitor, export_report, format_bytes, list_services,
                     list_workspace, open_terminal, read_journal, service_action)


BG = "#111719"
PANEL = "#192124"
SURFACE = "#202b2e"
LINE = "#324044"
TEXT = "#e9efeb"
MUTED = "#a4b2b1"
ACCENT = "#b5ead5"
AMBER = "#edc07c"
RED = "#f19a8b"
FONT = "DejaVu Sans"
MONO = "DejaVu Sans Mono"
PREVIEW_LIMIT = 256 * 1024


def workspace_path(root: Path, candidate: str | Path) -> Path:
    """Resolve a user selection, rejecting symlinks and paths outside workspace."""
    root = root.resolve()
    candidate = Path(candidate).expanduser()
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Dieser Pfad liegt außerhalb des Arbeitsverzeichnisses.")
    return target


def text_preview(path: Path, root: Path, limit: int = PREVIEW_LIMIT) -> str:
    """Read at most ``limit`` bytes; never follow a selection outside workspace."""
    target = workspace_path(root, path)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(target, flags)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Bitte eine reguläre Datei auswählen.")
        raw = stream.read(limit + 1)
    if b"\x00" in raw:
        return "Binärdatei – keine Textvorschau.\n\n" + target.name
    result = raw[:limit].decode("utf-8", errors="replace")
    if len(raw) > limit:
        result += f"\n\n… Vorschau auf {limit // 1024} KiB begrenzt."
    return result if result else "(Leere Datei)"


def percent(value: Any) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return min(100.0, max(0.0, number)) if math.isfinite(number) else None


def uptime(value: Any) -> str:
    try:
        seconds = max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return "nicht verfügbar"
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    return (f"{days} T · " if days else "") + f"{hours:02d}:{minutes:02d} h"


def timestamp(value: Any) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone().strftime("%d.%m. %H:%M:%S")
    except (ValueError, TypeError):
        return str(value)


def is_running(job: dict[str, Any]) -> bool:
    return str(job.get("status", "")).lower() in {"queued", "pending", "starting", "running"}


def job_status(status: Any) -> str:
    raw = str(status or "unbekannt")
    return {"queued": "Wartet", "pending": "Wartet", "starting": "Startet",
            "running": "Läuft", "passed": "Bestanden", "success": "Bestanden",
            "succeeded": "Bestanden", "completed": "Beendet", "failed": "Fehler",
            "cancelled": "Abgebrochen", "canceled": "Abgebrochen",
            "timeout": "Zeitlimit", "timed_out": "Zeitlimit",
            "output_limit": "Ausgabelimit", "interrupted": "Unterbrochen"}.get(raw.lower(), raw)


def byte_label(value: Any) -> str:
    try:
        return str(format_bytes(int(value))) if value is not None else "—"
    except (TypeError, ValueError, OverflowError):
        return "—"


class Metric(tk.Frame):
    def __init__(self, parent: tk.Widget, title: str, accent: str = ACCENT) -> None:
        super().__init__(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        self.accent = accent
        tk.Label(self, text=title, bg=PANEL, fg=MUTED, font=(FONT, 10)).pack(anchor="w", padx=18, pady=(14, 4))
        self.value = tk.Label(self, text="—", bg=PANEL, fg=TEXT, font=(FONT, 27, "bold"))
        self.value.pack(anchor="w", padx=16)
        self.detail = tk.Label(self, text="Messung wird geladen", bg=PANEL, fg=MUTED, font=(FONT, 9), anchor="w")
        self.detail.pack(fill="x", padx=18, pady=(2, 13))
        self.bar = tk.Canvas(self, height=3, bg=SURFACE, highlightthickness=0)
        self.bar.pack(fill="x", side="bottom")
        self.amount: float | None = None
        self.bar.bind("<Configure>", lambda _event: self.draw())

    def update_value(self, value: Any, detail: str) -> None:
        self.amount = percent(value)
        self.value.configure(text=f"{self.amount:.0f} %" if self.amount is not None else "—")
        self.detail.configure(text=detail)
        self.draw()

    def draw(self) -> None:
        self.bar.delete("all")
        if self.amount is not None:
            self.bar.create_rectangle(0, 0, self.bar.winfo_width() * self.amount / 100, 4,
                                      fill=self.accent, outline="")


class Rai7Console:
    def __init__(self, root: tk.Tk, workspace: Path) -> None:
        self.root = root
        self.workspace = workspace.expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.project = self.workspace
        self.directory = self.workspace
        self.monitor = SystemMonitor(workspace=self.workspace)
        self.manager = JobManager(workspace=self.workspace)
        self.snapshot: dict[str, Any] = {}
        self.network_info: dict[str, Any] = {}
        self.jobs: list[dict[str, Any]] = []
        self.services: dict[str, dict[str, Any]] = {}
        self.file_entries: dict[str, dict[str, Any]] = {}
        self.recipes = self.manager.recipes()
        self.cpu_history: deque[float | None] = deque(maxlen=90)
        self.current_page = "overview"
        self.closed = False
        self.closing = False
        self.render_errors: list[str] = []
        self.poll_number = 0
        self.selected_job: str | None = None
        self.preview_generation = 0
        self.directory_generation = 0
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="rai7-ui")
        self.events: queue.Queue[tuple[str, Callable[[Any], None], Any, BaseException | None]] = queue.Queue()
        self.busy: set[str] = set()
        self.status = tk.StringVar(value="System wird gelesen …")
        self.project_text = tk.StringVar(value="workspace / .")
        self.folder_text = tk.StringVar(value=str(self.workspace))
        self.clock_text = tk.StringVar(value="")
        self._styles()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Control-Return>", lambda _event: self.terminal())
        self.root.bind("<F5>", lambda _event: self.refresh())
        self.root.bind("<Control-e>", lambda _event: self.export())
        self.root.bind("<Escape>", lambda _event: self.show_page("overview"))
        for index, name in enumerate(("overview", "jobs", "network", "files", "services", "logs"), 1):
            self.root.bind(f"<Alt-Key-{index}>", lambda _event, key=name: self.show_page(key))
        self._drain()
        self._poll()
        self.load_directory(self.workspace)

    def _styles(self) -> None:
        self.root.title("rAi7 · nodeOS")
        self.root.configure(bg=BG)
        width = min(1280, max(1000, self.root.winfo_screenwidth() - 24))
        height = min(820, max(680, self.root.winfo_screenheight() - 64))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(1000, 680)
        self.root.option_add("*Font", (FONT, 10))
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TButton", background=SURFACE, foreground=TEXT, borderwidth=0,
                        padding=(13, 9), focuscolor=ACCENT, font=(FONT, 10))
        style.map("TButton", background=[("active", LINE), ("pressed", LINE)],
                  foreground=[("disabled", "#657674")])
        style.configure("Primary.TButton", background=ACCENT, foreground=BG, font=(FONT, 10, "bold"))
        style.map("Primary.TButton", background=[("active", "#d2f3e5"), ("disabled", LINE)],
                  foreground=[("disabled", MUTED)])
        style.configure("Danger.TButton", foreground=RED)
        style.configure("TEntry", fieldbackground=PANEL, foreground=TEXT, insertcolor=TEXT, bordercolor=LINE, padding=8)
        style.configure("TCombobox", fieldbackground=PANEL, background=SURFACE, foreground=TEXT,
                        arrowcolor=ACCENT, bordercolor=LINE, padding=8)
        style.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", TEXT)])
        style.configure("TSpinbox", fieldbackground=PANEL, background=SURFACE, foreground=TEXT,
                        arrowcolor=ACCENT, padding=8)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        borderwidth=0, rowheight=33, font=(FONT, 9))
        style.configure("Treeview.Heading", background=SURFACE, foreground=MUTED,
                        borderwidth=0, padding=9, font=(FONT, 9, "bold"))
        style.map("Treeview", background=[("selected", "#344f49")], foreground=[("selected", TEXT)])
        style.map("Treeview.Heading", background=[("active", LINE)])
        style.configure("Vertical.TScrollbar", background=LINE, troughcolor=PANEL, borderwidth=0, arrowsize=12)
        style.configure("Horizontal.TScrollbar", background=LINE, troughcolor=PANEL, borderwidth=0, arrowsize=12)
        style.configure("TPanedwindow", background=BG)
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", LINE)

    def _build(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)
        sidebar = tk.Frame(self.root, bg=PANEL, width=190)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(9, weight=1)
        mark = tk.Frame(sidebar, bg=PANEL)
        mark.grid(row=0, column=0, sticky="ew", padx=22, pady=(29, 24))
        tk.Label(mark, text="rAi7", font=(FONT, 29, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w")
        tk.Label(mark, text="nodeOS · WORKSTATION", font=(MONO, 8), fg=MUTED, bg=PANEL).pack(anchor="w", pady=(2, 0))
        self.nav: dict[str, tk.Button] = {}
        entries = [("overview", "01", "Übersicht"), ("jobs", "02", "Testwerkstatt"),
                   ("network", "03", "Netzwerk"), ("files", "04", "Dateien"),
                   ("services", "05", "Dienste"), ("logs", "06", "Protokolle")]
        for row, (key, number, title) in enumerate(entries, 2):
            button = tk.Button(sidebar, text=f"{number}   {title}", anchor="w", command=lambda page=key: self.show_page(page),
                               bg=PANEL, fg=MUTED, activebackground=SURFACE, activeforeground=TEXT,
                               relief="flat", borderwidth=0, highlightthickness=1, highlightbackground=PANEL,
                               highlightcolor=ACCENT, font=(FONT, 10), padx=15, pady=14, cursor="hand2")
            button.grid(row=row, column=0, sticky="ew", padx=10, pady=2)
            self.nav[key] = button
        bottom = tk.Frame(sidebar, bg=PANEL)
        bottom.grid(row=10, column=0, sticky="sew", padx=22, pady=23)
        tk.Label(bottom, text="DEIN LOKALES LABOR", fg=MUTED, bg=PANEL, font=(MONO, 8)).pack(anchor="w")
        shortcuts = tk.Frame(bottom, bg=PANEL)
        shortcuts.pack(anchor="w", pady=10)
        for row, (key, label) in enumerate((("Strg+↵", "Terminal"), ("Alt+1–6", "Ansichten"), ("F5", "Aktualisieren"))):
            tk.Label(shortcuts, text=key, anchor="w", fg=MUTED, bg=PANEL, font=(MONO, 7)).grid(row=row, column=0, sticky="w", padx=(0, 9))
            tk.Label(shortcuts, text=label, anchor="w", fg=MUTED, bg=PANEL, font=(FONT, 7)).grid(row=row, column=1, sticky="w")
        self.host_label = tk.Label(bottom, text="Verbindung: lokal", fg=ACCENT, bg=PANEL, font=(FONT, 9), wraplength=145, justify="left")
        self.host_label.pack(anchor="w")

        body = tk.Frame(self.root, bg=BG)
        body.grid(row=0, column=1, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        header = tk.Frame(body, bg=BG)
        header.grid(row=0, column=0, sticky="ew", padx=28, pady=(27, 21))
        header.columnconfigure(0, weight=1)
        self.heading = tk.Label(header, text="Deine Workstation.", font=(FONT, 23, "bold"), bg=BG, fg=TEXT, anchor="w")
        self.heading.grid(row=0, column=0, sticky="w")
        self.subheading = tk.Label(header, text="System und Ressourcen im Blick.", bg=BG, fg=MUTED, font=(FONT, 10), anchor="w")
        self.subheading.grid(row=1, column=0, sticky="w", pady=(7, 0))
        ttk.Button(header, text="Terminal  ↗", command=self.terminal).grid(row=0, column=1, rowspan=2, padx=(14, 0))
        self.stage = tk.Frame(body, bg=BG)
        self.stage.grid(row=1, column=0, sticky="nsew", padx=28)
        self.stage.columnconfigure(0, weight=1)
        self.stage.rowconfigure(0, weight=1)
        self.pages: dict[str, tk.Frame] = {}
        for key in self.nav:
            frame = tk.Frame(self.stage, bg=BG)
            frame.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = frame
        self._overview(self.pages["overview"])
        self._jobs_page(self.pages["jobs"])
        self._network_page(self.pages["network"])
        self._files_page(self.pages["files"])
        self._services_page(self.pages["services"])
        self._logs_page(self.pages["logs"])
        footer = tk.Frame(body, bg=BG)
        footer.grid(row=2, column=0, sticky="ew", padx=28, pady=(13, 15))
        footer.columnconfigure(0, weight=1)
        self.status_label = tk.Label(footer, textvariable=self.status, fg=MUTED, bg=BG, anchor="w", font=(FONT, 9))
        self.status_label.grid(row=0, column=0, sticky="ew")
        tk.Label(footer, textvariable=self.clock_text, fg=MUTED, bg=BG, font=(MONO, 9)).grid(row=0, column=1, padx=(15, 0))
        self.show_page("overview")

    def _panel(self, parent: tk.Widget, title: str) -> tk.Frame:
        frame = tk.Frame(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        tk.Label(frame, text=title, fg=MUTED, bg=PANEL, font=(FONT, 10, "bold"), anchor="w").pack(fill="x", padx=18, pady=(16, 10))
        return frame

    def _overview(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=3)
        page.columnconfigure(1, weight=2)
        page.rowconfigure(1, weight=1)
        cards = tk.Frame(page, bg=BG)
        cards.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 16))
        for column in range(3):
            cards.columnconfigure(column, weight=1, uniform="metric")
        self.cpu_card = Metric(cards, "CPU · Auslastung")
        self.ram_card = Metric(cards, "Arbeitsspeicher", AMBER)
        self.disk_card = Metric(cards, "Arbeitsverzeichnis")
        for column, card in enumerate((self.cpu_card, self.ram_card, self.disk_card)):
            card.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 8, 0 if column == 2 else 8))
        graph_panel = self._panel(page, "CPU-VERLAUF  ·  letzte 3 Minuten")
        graph_panel.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(0, 16))
        self.graph = tk.Canvas(graph_panel, bg=PANEL, highlightthickness=0, height=150)
        self.graph.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.graph.bind("<Configure>", lambda _event: self.draw_graph())
        network_panel = self._panel(page, "NETZWERK")
        network_panel.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(0, 16))
        self.network_label = tk.Label(network_panel, text="Schnittstellen werden gelesen …", bg=PANEL, fg=TEXT,
                                      justify="left", anchor="nw", font=(FONT, 10), wraplength=310)
        self.network_label.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        ttk.Button(network_panel, text="WLAN & Fernzugriff  →", command=lambda: self.show_page("network")).pack(anchor="w", padx=18, pady=(0, 15))
        network_panel.bind("<Configure>", lambda event: self.network_label.configure(wraplength=max(180, event.width - 38)))
        system_panel = self._panel(page, "SYSTEM")
        system_panel.grid(row=2, column=0, sticky="nsew", padx=(0, 8))
        self.system_label = tk.Label(system_panel, text="Hardware wird gelesen …", bg=PANEL, fg=TEXT, justify="left",
                                    anchor="nw", font=(FONT, 9), wraplength=460)
        self.system_label.pack(fill="both", expand=True, padx=18, pady=(0, 17))
        system_panel.bind("<Configure>", lambda event: self.system_label.configure(wraplength=max(230, event.width - 38)))
        compute_panel = self._panel(page, "COMPUTE & NACHWEISE")
        compute_panel.grid(row=2, column=1, sticky="nsew", padx=(8, 0))
        self.compute_label = tk.Label(compute_panel, text="Compute-Status wird gelesen …", bg=PANEL, fg=TEXT,
                                     justify="left", anchor="w", font=(FONT, 9), wraplength=300)
        self.compute_label.pack(fill="x", padx=18, pady=(0, 13))
        compute_panel.bind("<Configure>", lambda event: self.compute_label.configure(wraplength=max(180, event.width - 38)))
        ttk.Button(compute_panel, text="Systembericht speichern", command=self.export).pack(anchor="w", padx=18, pady=(0, 16))

    def _tree(self, parent: tk.Widget, columns: tuple[str, ...], headers: tuple[str, ...], widths: tuple[int, ...], *, height: int = 6) -> ttk.Treeview:
        wrapper = tk.Frame(parent, bg=PANEL)
        wrapper.pack(fill="both", expand=True)
        wrapper.columnconfigure(0, weight=1)
        wrapper.rowconfigure(0, weight=1)
        tree = ttk.Treeview(wrapper, columns=columns, show="headings", height=height, selectmode="browse")
        for name, title, width in zip(columns, headers, widths):
            tree.heading(name, text=title, anchor="w")
            tree.column(name, width=width, minwidth=min(width, 65), stretch=True)
        vertical = ttk.Scrollbar(wrapper, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(wrapper, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.tag_configure("active", foreground=ACCENT)
        tree.tag_configure("error", foreground=RED)
        return tree

    def _text(self, parent: tk.Widget) -> tk.Text:
        frame = tk.Frame(parent, bg=PANEL)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        widget = tk.Text(frame, bg=PANEL, fg=TEXT, insertbackground=TEXT, selectbackground=LINE,
                         relief="flat", highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT,
                         padx=15, pady=13, font=(MONO, 9), wrap="none", state="disabled", height=8)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=widget.xview)
        widget.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        widget.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        return widget

    @staticmethod
    def set_text(widget: tk.Text, value: str, *, follow: bool = False) -> None:
        old = widget.get("1.0", "end-1c")
        if old == value:
            return
        position = widget.yview()
        at_end = position[1] >= 0.99
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")
        if follow and at_end:
            widget.see("end")
        else:
            widget.yview_moveto(position[0])

    def _jobs_page(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        top = tk.Frame(page, bg=BG)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        top.columnconfigure(0, weight=1)
        tk.Label(top, textvariable=self.project_text, bg=BG, fg=ACCENT, font=(MONO, 10), anchor="w").grid(row=0, column=0, sticky="ew")
        ttk.Button(top, text="Projekt wählen …", command=self.choose_project).grid(row=0, column=1)
        controls = tk.Frame(page, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        controls.grid(row=1, column=0, sticky="ew", pady=(0, 15))
        controls.columnconfigure(0, weight=1)
        tk.Label(controls, text="TESTREZEPT", bg=PANEL, fg=MUTED, font=(FONT, 8, "bold")).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        tk.Label(controls, text="ZEITLIMIT (s)", bg=PANEL, fg=MUTED, font=(FONT, 8, "bold")).grid(row=0, column=1, sticky="w", padx=12, pady=(12, 4))
        self.recipe_text = tk.StringVar(value=self.recipes[0]["label"] if self.recipes else "Keine Rezepte")
        recipe = ttk.Combobox(controls, textvariable=self.recipe_text, values=[item["label"] for item in self.recipes], state="readonly")
        recipe.grid(row=1, column=0, sticky="ew", padx=16)
        recipe.bind("<<ComboboxSelected>>", lambda _event: self.update_recipe_description())
        self.timeout_text = tk.StringVar(value="300")
        ttk.Spinbox(controls, from_=10, to=3600, increment=30, textvariable=self.timeout_text, width=7).grid(row=1, column=1, padx=12)
        self.start_button = ttk.Button(controls, text="Test starten  →", style="Primary.TButton", command=self.start_job)
        self.start_button.grid(row=1, column=2, padx=(4, 16))
        self.recipe_description = tk.Label(controls, bg=PANEL, fg=MUTED, font=(FONT, 9), justify="left", anchor="w", wraplength=700)
        self.recipe_description.grid(row=2, column=0, columnspan=3, sticky="ew", padx=16, pady=(10, 14))
        controls.bind("<Configure>", lambda event: self.recipe_description.configure(wraplength=max(300, event.width - 34)))
        self.update_recipe_description()
        panes = ttk.Panedwindow(page, orient="vertical")
        panes.grid(row=2, column=0, sticky="nsew")
        runs = tk.Frame(panes, bg=BG)
        self.job_tree = self._tree(runs, ("name", "status", "started", "result"),
                                   ("Testlauf", "Status", "Gestartet", "Exit-Code"), (230, 120, 160, 80), height=5)
        self.job_tree.bind("<<TreeviewSelect>>", self.select_job)
        panes.add(runs, weight=2)
        output = tk.Frame(panes, bg=BG)
        toolbar = tk.Frame(output, bg=BG)
        toolbar.pack(fill="x", pady=(12, 8))
        self.output_label = tk.Label(toolbar, text="AUSGABE  ·  einen Testlauf auswählen", bg=BG, fg=MUTED, font=(FONT, 9, "bold"))
        self.output_label.pack(side="left")
        self.cancel_button = ttk.Button(toolbar, text="Test abbrechen", style="Danger.TButton", command=self.cancel_job, state="disabled")
        self.cancel_button.pack(side="right")
        self.job_output = self._text(output)
        self.set_text(self.job_output, "Bereit für deinen ersten Testlauf.\n\nWähle ein Projekt innerhalb des Arbeitsverzeichnisses und ein Testrezept.\nAusgabe, Exit-Code und Laufzeit bleiben gespeichert.")
        panes.add(output, weight=3)

    def _files_page(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        bar = tk.Frame(page, bg=BG)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ttk.Button(bar, text="↑ Übergeordnet", command=self.parent_directory).pack(side="left")
        ttk.Button(bar, text="Neuer Ordner", command=self.new_directory).pack(side="left", padx=8)
        ttk.Button(bar, text="Als Testprojekt verwenden", command=lambda: self.set_project(self.directory)).pack(side="right")
        tk.Label(page, textvariable=self.folder_text, bg=BG, fg=ACCENT, anchor="w", font=(MONO, 9), wraplength=800).grid(row=1, column=0, sticky="ew", pady=(0, 12))
        panes = ttk.Panedwindow(page, orient="vertical")
        panes.grid(row=2, column=0, sticky="nsew")
        listing = tk.Frame(panes, bg=BG)
        self.file_tree = self._tree(listing, ("name", "size", "modified"), ("Datei / Ordner", "Größe", "Geändert"), (400, 110, 150), height=7)
        self.file_tree.bind("<<TreeviewSelect>>", self.preview_file)
        self.file_tree.bind("<Double-1>", self.enter_directory)
        self.file_tree.bind("<Return>", self.enter_directory)
        self.file_tree.bind("<BackSpace>", lambda _event: self.parent_directory())
        panes.add(listing, weight=2)
        preview = tk.Frame(panes, bg=BG)
        tk.Label(preview, text="TEXTVORSCHAU  ·  bis 256 KiB", bg=BG, fg=MUTED, font=(FONT, 9, "bold"), anchor="w").pack(fill="x", pady=(12, 8))
        self.file_preview = self._text(preview)
        self.set_text(self.file_preview, "Eine Datei auswählen. Ordner mit Doppelklick oder Enter öffnen.")
        panes.add(preview, weight=2)

    def _network_page(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        bar = tk.Frame(page, bg=BG)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        ttk.Button(bar, text="Netzwerk konfigurieren  ↗", style="Primary.TButton", command=self.configure_network).pack(side="left")
        ttk.Button(bar, text="Aktualisieren", command=self.refresh_network).pack(side="right")
        holder = tk.Frame(page, bg=BG)
        holder.grid(row=1, column=0, sticky="nsew", pady=(0, 16))
        self.network_tree = self._tree(holder, ("name", "kind", "ssid", "address", "state"),
                                       ("Schnittstelle", "Typ", "WLAN / SSID", "IP-Adresse", "Zustand"),
                                       (130, 80, 160, 180, 110), height=5)
        remote = self._panel(page, "FERNSTEUERUNG ÜBER WLAN")
        remote.grid(row=2, column=0, sticky="ew")
        self.network_readiness = tk.Label(remote, text="Verfügbarkeit wird geprüft …", bg=PANEL, fg=AMBER, anchor="w", justify="left", font=(FONT, 10))
        self.network_readiness.pack(fill="x", padx=18, pady=(0, 10))
        self.network_instructions = tk.Label(remote, bg=PANEL, fg=TEXT, anchor="w", justify="left", font=(FONT, 9), wraplength=760,
                                            text="1. Workstation mit deinem WLAN verbinden.\n2. Deinen öffentlichen SSH-Schlüssel einrichten und SSH freigeben.\n3. Am Dell einen SSH-Tunnel öffnen; danach die Fernkonsole im Browser aufrufen.")
        self.network_instructions.pack(fill="x", padx=18, pady=(0, 11))
        self.tunnel_command = tk.StringVar(value="SSH-Tunnel erscheint nach der Verbindung.")
        command = ttk.Entry(remote, textvariable=self.tunnel_command, state="readonly", font=(MONO, 9))
        command.pack(fill="x", padx=18, pady=(0, 11))
        self.remote_note = tk.Label(remote, bg=PANEL, fg=MUTED, anchor="w", justify="left", font=(FONT, 9), wraplength=760,
                                    text="Am Dell: http://127.0.0.1:8787 · Die Fernkonsole bleibt lokal gebunden und wird durch SSH erreicht.")
        self.remote_note.pack(fill="x", padx=18, pady=(0, 11))
        self.copy_tunnel_button = ttk.Button(remote, text="Tunnel-Befehl kopieren", command=self.copy_tunnel, state="disabled")
        self.copy_tunnel_button.pack(anchor="w", padx=18, pady=(0, 17))
        remote.bind("<Configure>", lambda event: (self.network_instructions.configure(wraplength=max(400, event.width - 38)),
                                                   self.remote_note.configure(wraplength=max(400, event.width - 38))))

    def _services_page(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        bar = tk.Frame(page, bg=BG)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 15))
        tk.Label(bar, text="Systemdienste · Aktionen werden lokal bestätigt", bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="left")
        ttk.Button(bar, text="Aktualisieren", command=self.refresh_services).pack(side="right")
        holder = tk.Frame(page, bg=BG)
        holder.grid(row=1, column=0, sticky="nsew")
        self.service_tree = self._tree(holder, ("label", "unit", "state", "substate"),
                                       ("Dienst", "Systemeinheit", "Zustand", "Details"), (220, 220, 120, 130), height=10)
        self.service_tree.bind("<<TreeviewSelect>>", self.select_service)
        bottom = tk.Frame(page, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        bottom.grid(row=2, column=0, sticky="ew", pady=(15, 0))
        self.service_detail = tk.Label(bottom, text="Einen Dienst auswählen.", bg=PANEL, fg=TEXT, anchor="w", justify="left", font=(FONT, 10))
        self.service_detail.pack(fill="x", padx=17, pady=16)
        actions = tk.Frame(bottom, bg=PANEL)
        actions.pack(fill="x", padx=17, pady=(0, 17))
        self.service_buttons = []
        for label, action in (("Starten", "start"), ("Neu starten", "restart"), ("Stoppen", "stop")):
            button = ttk.Button(actions, text=label, command=lambda verb=action: self.change_service(verb), state="disabled")
            button.pack(side="left", padx=(0, 8))
            self.service_buttons.append(button)
        ttk.Button(actions, text="Protokoll ansehen", command=self.service_log).pack(side="right")

    def _logs_page(self, page: tk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        bar = tk.Frame(page, bg=BG)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 15))
        tk.Label(bar, text="JOURNAL", bg=BG, fg=MUTED, font=(FONT, 9, "bold")).pack(side="left", padx=(0, 14))
        self.journal_unit = tk.StringVar(value="Alle Dienste")
        self.journal_combo = ttk.Combobox(bar, textvariable=self.journal_unit, values=["Alle Dienste"], state="readonly", width=28)
        self.journal_combo.pack(side="left")
        self.journal_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_journal())
        ttk.Button(bar, text="Aktualisieren", command=self.refresh_journal).pack(side="right")
        holder = tk.Frame(page, bg=BG)
        holder.grid(row=1, column=0, sticky="nsew")
        self.journal = self._text(holder)
        self.set_text(self.journal, "Journal wird beim Öffnen dieser Ansicht gelesen.")
        tk.Label(page, text="Die letzten 150 Einträge · Nur für diesen Benutzer lesbare Protokolle", bg=BG, fg=MUTED,
                 font=(FONT, 9), anchor="w").grid(row=2, column=0, sticky="ew", pady=(12, 0))

    def show_page(self, key: str) -> None:
        self.current_page = key
        titles = {"overview": ("Deine Workstation.", "System und Ressourcen im Blick."),
                  "jobs": ("Testwerkstatt.", "Ausführen, beobachten, nachvollziehen."),
                  "network": ("WLAN & Fernzugriff.", "Deine Workstation im Netz. Deine Konsole auch vom Dell."),
                  "files": ("Dein Arbeitsverzeichnis.", "Projekte, Ergebnisse und Dateien an einem Ort."),
                  "services": ("Dienste.", "Die Bausteine deines Testservers."),
                  "logs": ("Protokolle.", "Was auf deinem System passiert.")}
        self.heading.configure(text=titles[key][0])
        self.subheading.configure(text=titles[key][1])
        self.pages[key].tkraise()
        for name, button in self.nav.items():
            button.configure(bg=SURFACE if name == key else PANEL, fg=ACCENT if name == key else MUTED,
                             highlightbackground=LINE if name == key else PANEL)
        if key == "services":
            self.refresh_services()
        elif key == "logs":
            self.refresh_services()
            self.refresh_journal()
        elif key == "files":
            self.load_directory(self.directory)
        elif key == "network":
            self.refresh_network()

    def _submit(self, key: str, work: Callable[[], Any], callback: Callable[[Any], None]) -> None:
        if self.closed or key in self.busy:
            return
        self.busy.add(key)
        future = self.pool.submit(work)

        def finish(done: Any) -> None:
            try:
                result, error = done.result(), None
            except BaseException as exc:
                result, error = None, exc
            self.events.put((key, callback, result, error))

        future.add_done_callback(finish)

    def _drain(self) -> None:
        if self.closed:
            return
        for _ in range(30):
            try:
                key, callback, result, error = self.events.get_nowait()
            except queue.Empty:
                break
            self.busy.discard(key)
            if error is not None:
                self.status.set(f"Nicht verfügbar: {error}")
                if key == "start-job":
                    self.start_button.configure(state="normal")
                if key in {"close-check", "close"}:
                    self.closing = False
                    self.start_button.configure(state="normal")
                if key.startswith("preview-"):
                    self.set_text(self.file_preview, f"Vorschau nicht verfügbar:\n{error}")
                if key == "journal":
                    self.set_text(self.journal, f"Journal nicht verfügbar:\n{error}")
            else:
                try:
                    callback(result)
                except Exception as exc:
                    self.render_errors.append(f"{key}: {exc}")
                    self.status.set(f"Anzeige konnte nicht aktualisiert werden: {exc}")
            if self.closed:
                return
        if not self.closed:
            self.root.after(70, self._drain)

    def _poll(self) -> None:
        if self.closed:
            return
        self.clock_text.set(datetime.now().astimezone().strftime("%H:%M:%S"))
        self._submit("snapshot", self.monitor.sample, self.update_snapshot)
        self._submit("jobs", self.manager.list, self.update_jobs)
        if self.selected_job and self.current_page == "jobs":
            self.load_job_log()
        if self.current_page == "services" and self.poll_number % 3 == 0:
            self.refresh_services()
        if self.current_page == "logs" and self.poll_number % 3 == 0:
            self.refresh_journal()
        if self.current_page == "network" and self.poll_number % 3 == 0:
            self.refresh_network()
        self.poll_number += 1
        self.root.after(2000, self._poll)

    def refresh(self) -> None:
        self.status.set("Wird aktualisiert …")
        self._submit("snapshot", self.monitor.sample, self.update_snapshot)
        self._submit("jobs", self.manager.list, self.update_jobs)
        if self.current_page == "files":
            self.load_directory(self.directory)
        if self.current_page in {"services", "logs"}:
            self.refresh_services()
        if self.current_page == "logs":
            self.refresh_journal()
        if self.current_page == "network":
            self.refresh_network()

    def update_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot
        cpu = snapshot.get("cpu") or {}
        memory = snapshot.get("memory") or {}
        storage = snapshot.get("storage") or {}
        boot = snapshot.get("boot") or {}
        self.cpu_card.update_value(cpu.get("percent"), f"{cpu.get('count', '—')} logische Kerne")
        self.ram_card.update_value(memory.get("percent"), f"{byte_label(memory.get('used_bytes'))} / {byte_label(memory.get('total_bytes'))}")
        self.disk_card.update_value(storage.get("percent"), f"{byte_label(storage.get('free_bytes'))} frei")
        self.cpu_history.append(percent(cpu.get("percent")))
        self.draw_graph()
        hostname = str(snapshot.get("hostname") or "lokal")
        self.host_label.configure(text=f"●  {hostname}")
        persistence = "aktiv" if boot.get("persistence") else "nicht aktiv"
        boot_text = f"{boot.get('mode', 'unbekannt')} · " + (f"Live · Persistenz {persistence}" if boot.get("live") else "laufendes System")
        self.system_label.configure(text=(f"{cpu.get('model') or 'CPU-Modell nicht verfügbar'}\n"
                                          f"{snapshot.get('os_name') or 'Linux'}\n"
                                          f"Kernel  {snapshot.get('kernel') or '—'}\n"
                                          f"Boot  {boot_text}\n"
                                          f"Laufzeit  {uptime(snapshot.get('uptime_seconds'))}"))
        interfaces = [item for item in snapshot.get("network", []) if item.get("name") != "lo"]
        rows = []
        for interface in interfaces[:3]:
            name = interface.get("name", "?")
            state = interface.get("state", "unbekannt")
            speed = interface.get("speed_mbps")
            detail = f"  ·  {speed} Mbit/s" if speed and speed > 0 else ""
            address = interface.get("address") or "keine IP-Adresse"
            ssid = f" · {interface['ssid']}" if interface.get("ssid") else ""
            kind = "WLAN" if interface.get("wifi") or interface.get("kind") in {"wifi", "wireless", "wlan"} else "LAN"
            rows.append(f"{name}  ·  {kind}{ssid}\n{address}  ·  {state}{detail}\n↓ {byte_label(interface.get('rx_bytes'))}   ↑ {byte_label(interface.get('tx_bytes'))}")
        if len(interfaces) > 3:
            rows.append(f"+ {len(interfaces) - 3} weitere Schnittstellen im Systembericht")
        self.network_label.configure(text="\n\n".join(rows) if rows else "Keine Netzwerkschnittstelle verfügbar.")
        gpu = snapshot.get("gpu") or {}
        devices = gpu.get("devices") or []
        description = str(devices[0]) if devices else "Keine GPU erkannt"
        if len(devices) > 1:
            description += f" (+{len(devices) - 1})"
        self.compute_label.configure(text=f"{description}\n{gpu.get('compute_status') or 'Compute-Status unbekannt'}\nAutomatische GPU-Tests: aus")
        active = sum(is_running(job) for job in self.jobs)
        self.status.set(f"Lokal verbunden  ·  {active} laufende Tests" if active else "Lokal verbunden  ·  Bereit")

    def configure_network(self) -> None:
        from .system import open_network_settings
        self._submit("network-settings", open_network_settings,
                     lambda _process: self.status.set("Netzwerkeinstellungen im Terminal geöffnet. WLAN dort auswählen und verbinden."))

    def refresh_network(self) -> None:
        from .system import network_status
        self._submit("network-status", network_status, self.update_network)

    def update_network(self, data: dict[str, Any]) -> None:
        self.network_info = data
        interfaces = data.get("interfaces") or self.snapshot.get("network") or []
        for item in self.network_tree.get_children():
            self.network_tree.delete(item)
        connected = []
        for index, interface in enumerate(interfaces):
            wifi = interface.get("wifi") or interface.get("kind") in {"wifi", "wireless", "wlan"}
            state = interface.get("state") or "unbekannt"
            address = interface.get("address") or "—"
            self.network_tree.insert("", "end", iid=str(index), values=(interface.get("name", "?"), "WLAN" if wifi else "LAN",
                                     interface.get("ssid") or "—", address, state), tags=("active" if state in {"up", "connected"} else "",))
            if address != "—" and state in {"up", "connected"}:
                connected.append((not wifi, str(address).split(",")[0].strip()))
        ssh = data.get("ssh_enabled")
        console = data.get("console_enabled")
        ssh_text = "SSH läuft" if ssh is True else "SSH geschlossen" if ssh is False else "SSH-Status unbekannt"
        console_text = "Fernkonsole läuft" if console is True else "Fernkonsole gestoppt" if console is False else "Fernkonsole: Status unbekannt"
        self.network_readiness.configure(text=f"{ssh_text}  ·  {console_text}", fg=ACCENT if ssh and console else AMBER)
        if connected:
            target = sorted(connected)[0][1]
            self.tunnel_command.set(f"ssh -N -L 8787:127.0.0.1:8787 rai7@{target}")
            self.copy_tunnel_button.configure(state="normal")
        else:
            self.tunnel_command.set("Zuerst WLAN oder LAN verbinden, dann erscheint der Tunnel-Befehl.")
            self.copy_tunnel_button.configure(state="disabled")
        hint = data.get("remote_hint")
        self.remote_note.configure(text=(str(hint) + "\n" if hint else "") + "Am Dell: http://127.0.0.1:8787 · Zugriff über den SSH-Tunnel.")

    def copy_tunnel(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.tunnel_command.get())
        self.status.set("SSH-Tunnel-Befehl kopiert. Am Dell ausführen; anschließend http://127.0.0.1:8787 öffnen.")

    def draw_graph(self) -> None:
        canvas = self.graph
        canvas.delete("all")
        width, height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        left, top, right, bottom = 32, 12, max(40, width - 12), max(30, height - 23)
        for level in (0, 50, 100):
            y = bottom - (bottom - top) * level / 100
            canvas.create_line(left, y, right, y, fill=LINE, dash=(2, 6))
            canvas.create_text(left - 9, y, text=str(level), fill=MUTED, font=(MONO, 7), anchor="e")
        points = list(self.cpu_history)
        if len(points) < 2 or not any(point is not None for point in points):
            canvas.create_text((left + right) / 2, (top + bottom) / 2, text="Verlauf wird aufgebaut …", fill=MUTED, font=(FONT, 10))
        segment: list[float] = []
        start = 90 - len(points)
        for index, value in enumerate(points):
            if value is None:
                if len(segment) >= 4:
                    canvas.create_line(*segment, fill=ACCENT, width=2)
                segment = []
                continue
            x = left + (right - left) * (start + index) / 89
            y = bottom - (bottom - top) * value / 100
            segment.extend((x, y))
        if len(segment) >= 4:
            canvas.create_line(*segment, fill=ACCENT, width=2)
            canvas.create_oval(segment[-2] - 3, segment[-1] - 3, segment[-2] + 3, segment[-1] + 3, fill=ACCENT, outline="")
        canvas.create_text(left, height - 5, text="−3 min", fill=MUTED, font=(MONO, 7), anchor="w")
        canvas.create_text(right, height - 5, text="jetzt", fill=MUTED, font=(MONO, 7), anchor="e")

    def choose_project(self) -> None:
        chosen = filedialog.askdirectory(parent=self.root, title="Testprojekt im Arbeitsverzeichnis wählen", initialdir=str(self.project), mustexist=True)
        if chosen:
            self.set_project(Path(chosen))

    def set_project(self, selected: Path) -> None:
        try:
            project = workspace_path(self.workspace, selected)
            if not project.is_dir():
                raise ValueError("Das Testprojekt muss ein vorhandener Ordner sein.")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Projekt nicht verfügbar", str(exc), parent=self.root)
            return
        self.project = project
        relative = str(project.relative_to(self.workspace))
        self.project_text.set("workspace / " + relative)
        self.show_page("jobs")
        self.status.set(f"Testprojekt: {relative}")

    def update_recipe_description(self) -> None:
        recipe = next((item for item in self.recipes if item["label"] == self.recipe_text.get()), None)
        self.recipe_description.configure(text=recipe.get("description", "") if recipe else "Keine Testrezepte verfügbar.")

    def start_job(self) -> None:
        if self.closing:
            return
        recipe = next((item for item in self.recipes if item["label"] == self.recipe_text.get()), None)
        try:
            timeout = int(self.timeout_text.get())
            if not 10 <= timeout <= 3600:
                raise ValueError
        except ValueError:
            messagebox.showerror("Zeitlimit", "Bitte ein Zeitlimit von 10 bis 3600 Sekunden angeben.", parent=self.root)
            return
        if not recipe:
            return
        project = str(self.project.relative_to(self.workspace))
        self.start_button.configure(state="disabled")
        self.status.set(f"Starte {recipe['label']} …")

        def started(job: dict[str, Any]) -> None:
            self.start_button.configure(state="normal")
            self.selected_job = str(job["id"])
            self.status.set(f"Test gestartet: {recipe['label']}")
            self._submit("jobs", self.manager.list, self.update_jobs)
            self.load_job_log()

        self._submit("start-job", lambda: self.manager.start(recipe["id"], project=project, timeout=timeout), started)

    def update_jobs(self, jobs: list[dict[str, Any]]) -> None:
        self.jobs = jobs
        existing = set(self.job_tree.get_children())
        incoming = {str(item["id"]) for item in jobs}
        for stale in existing - incoming:
            self.job_tree.delete(stale)
        for index, job in enumerate(jobs):
            key = str(job["id"])
            values = (job.get("label") or job.get("recipe") or key, job_status(job.get("status")),
                      timestamp(job.get("started_at")), job.get("returncode") if job.get("returncode") is not None else "—")
            tag = "active" if is_running(job) else "error" if str(job.get("status", "")).lower() in {"failed", "timeout", "timed_out", "output_limit", "interrupted"} else ""
            if key in existing:
                self.job_tree.item(key, values=values, tags=(tag,))
            else:
                self.job_tree.insert("", index, iid=key, values=values, tags=(tag,))
        if self.selected_job in incoming:
            self.job_tree.selection_set(self.selected_job)
            selected = next(item for item in jobs if str(item["id"]) == self.selected_job)
            self.cancel_button.configure(state="normal" if is_running(selected) else "disabled")
        elif self.selected_job:
            self.selected_job = None
            self.cancel_button.configure(state="disabled")

    def select_job(self, _event: Any = None) -> None:
        selected = self.job_tree.selection()
        if selected:
            self.selected_job = selected[0]
            job = next((item for item in self.jobs if str(item["id"]) == self.selected_job), {})
            self.cancel_button.configure(state="normal" if is_running(job) else "disabled")
            self.output_label.configure(text=f"AUSGABE  ·  {job.get('label') or job.get('recipe') or self.selected_job}")
            self.load_job_log()

    def load_job_log(self) -> None:
        selected = self.selected_job
        if not selected:
            return

        def apply(value: str) -> None:
            if selected == self.selected_job:
                self.set_text(self.job_output, value or "(Noch keine Ausgabe)", follow=True)

        self._submit("job-log", lambda: self.manager.read_log(selected, max_bytes=65536), apply)

    def cancel_job(self) -> None:
        selected = self.selected_job
        if selected and messagebox.askyesno("Test abbrechen?", "Den ausgewählten Testlauf und seine gestarteten Prozesse beenden?", parent=self.root):
            self._submit("cancel-job", lambda: self.manager.cancel(selected),
                         lambda success: (self.status.set("Abbruch angefordert." if success else "Testlauf ist bereits beendet."), self.refresh()))

    def load_directory(self, directory: Path) -> None:
        try:
            directory = workspace_path(self.workspace, directory)
        except (ValueError, OSError) as exc:
            self.status.set(str(exc))
            return
        self.directory_generation += 1
        generation = self.directory_generation
        self.directory = directory
        self.folder_text.set(str(directory))

        def apply(entries: list[dict[str, Any]]) -> None:
            if generation != self.directory_generation:
                return
            for item in self.file_tree.get_children():
                self.file_tree.delete(item)
            self.file_entries.clear()
            for index, item in enumerate(sorted(entries, key=lambda row: (not row["is_dir"], str(row["name"]).casefold()))):
                key = str(index)
                self.file_entries[key] = item
                modified = item.get("modified")
                if isinstance(modified, (float, int)):
                    modified = datetime.fromtimestamp(modified).astimezone().isoformat()
                name = ("▸  " if item["is_dir"] else "   ") + str(item["name"])
                self.file_tree.insert("", "end", iid=key, values=(name, "Ordner" if item["is_dir"] else byte_label(item.get("size")), timestamp(modified)))
            self.set_text(self.file_preview, "Eine Datei auswählen. Ordner mit Doppelklick oder Enter öffnen.")

        self._submit(f"directory-{generation}", lambda: list_workspace(path=directory, root=self.workspace), apply)

    def parent_directory(self) -> None:
        if self.directory != self.workspace:
            self.load_directory(self.directory.parent)

    def enter_directory(self, _event: Any = None) -> None:
        selection = self.file_tree.selection()
        if selection:
            entry = self.file_entries.get(selection[0])
            if entry and entry["is_dir"]:
                self.load_directory(Path(entry["path"]))

    def preview_file(self, _event: Any = None) -> None:
        selection = self.file_tree.selection()
        if not selection:
            return
        item = self.file_entries.get(selection[0])
        self.preview_generation += 1
        generation = self.preview_generation
        if not item:
            return
        if item["is_dir"]:
            self.set_text(self.file_preview, f"Ordner: {item['name']}\n\nMit Doppelklick oder Enter öffnen.")
            return

        def apply(value: str) -> None:
            if generation == self.preview_generation:
                self.set_text(self.file_preview, value)

        self._submit(f"preview-{generation}", lambda: text_preview(Path(item["path"]), self.workspace), apply)

    def new_directory(self) -> None:
        name = simpledialog.askstring("Neuer Ordner", "Name des neuen Ordners:", parent=self.root)
        if name is None:
            return
        try:
            if not name.strip() or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
                raise ValueError("Bitte einen einzelnen, gültigen Ordnernamen angeben.")
            target = workspace_path(self.workspace, self.directory / name)
            target.mkdir()
        except (OSError, ValueError) as exc:
            messagebox.showerror("Ordner nicht erstellt", str(exc), parent=self.root)
            return
        self.load_directory(self.directory)
        self.status.set(f"Ordner erstellt: {name}")

    def refresh_services(self) -> None:
        self._submit("services", list_services, self.update_services)

    def update_services(self, services: list[dict[str, Any]]) -> None:
        selected = self.service_tree.selection()
        self.services = {item["unit"]: item for item in services}
        for child in self.service_tree.get_children():
            self.service_tree.delete(child)
        for item in services:
            self.service_tree.insert("", "end", iid=item["unit"], values=(item.get("label", item["unit"]), item["unit"], item.get("state", "—"), item.get("substate", "—")),
                                     tags=("active" if item.get("state") == "active" else "",))
        if selected and selected[0] in self.services:
            self.service_tree.selection_set(selected[0])
        self.journal_combo.configure(values=["Alle Dienste", *self.services])

    def select_service(self, _event: Any = None) -> None:
        selected = self.service_tree.selection()
        if not selected:
            return
        unit = selected[0]
        item = self.services.get(unit, {})
        self.service_detail.configure(text=f"{item.get('label', unit)}  ·  {item.get('state', 'unbekannt')}")
        for button in self.service_buttons:
            button.configure(state="normal")

    def change_service(self, action: str) -> None:
        selection = self.service_tree.selection()
        if not selection:
            return
        unit = selection[0]
        action_name = {"start": "starten", "restart": "neu starten", "stop": "stoppen"}[action]
        if not messagebox.askyesno("Dienst ändern?", f"{unit} {action_name}?\n\nBestehende Verbindungen können dabei unterbrochen werden.", parent=self.root):
            return

        def apply(result: tuple[bool, str]) -> None:
            success, detail = result
            self.status.set(detail)
            if not success:
                messagebox.showerror("Dienstaktion nicht ausgeführt", detail, parent=self.root)
            self.refresh_services()

        self._submit("service-action", lambda: service_action(unit, action), apply)

    def service_log(self) -> None:
        selection = self.service_tree.selection()
        if selection:
            self.journal_unit.set(selection[0])
            self.show_page("logs")

    def refresh_journal(self) -> None:
        selected = self.journal_unit.get()
        unit = None if selected == "Alle Dienste" else selected

        def apply(value: str) -> None:
            if self.journal_unit.get() == selected:
                self.set_text(self.journal, value or "Keine lesbaren Einträge vorhanden.", follow=True)

        self._submit("journal", lambda: read_journal(unit=unit, lines=150), apply)

    def terminal(self) -> None:
        folder = self.directory if self.current_page == "files" else self.project
        self._submit("terminal", lambda: open_terminal(cwd=folder), lambda _process: self.status.set(f"Terminal geöffnet: {folder}"))

    def export(self) -> None:
        if not self.snapshot:
            self.status.set("Bitte die erste Systemmessung abwarten.")
            return
        path = filedialog.asksaveasfilename(parent=self.root, title="Systembericht speichern", initialdir=str(self.workspace),
                                          initialfile=f"rai7-system-{datetime.now():%Y%m%d-%H%M%S}.json", defaultextension=".json",
                                          filetypes=[("JSON-Systembericht", "*.json")])
        if path:
            snapshot, jobs = dict(self.snapshot), list(self.jobs)
            self._submit("export", lambda: export_report(destination=Path(path), snapshot=snapshot, jobs=jobs),
                         lambda result: self.status.set(f"Bericht gespeichert: {result}"))

    def close(self, *, force: bool = False) -> None:
        if self.closed:
            return
        if not force:
            if self.closing:
                return
            if "start-job" in self.busy:
                self.status.set("Der Test startet gerade. Bitte kurz warten und erneut schließen.")
                return
            self.closing = True
            self.start_button.configure(state="disabled")

            def checked(jobs: list[dict[str, Any]]) -> None:
                running = [job for job in jobs if is_running(job)]
                if not running:
                    self.close(force=True)
                    return
                if not messagebox.askyesno("Testwerkstatt schließen?", f"{len(running)} Testlauf/-läufe laufen noch.\n\nTests abbrechen und die Konsole schließen?", parent=self.root):
                    self.closing = False
                    self.start_button.configure(state="normal")
                    return

                def cancel_all() -> None:
                    for job in running:
                        self.manager.cancel(str(job["id"]))

                self._submit("close", cancel_all, lambda _result: self.close(force=True))
                self.status.set("Laufende Tests werden beendet …")

            self._submit("close-check", self.manager.list, checked)
            return
        self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="rAi7 · native nodeOS-Workstation-Konsole")
    parser.add_argument("--workspace", type=Path, default=Path.home() / "workspace", help="Arbeitsverzeichnis (Standard: ~/workspace)")
    parser.add_argument("--smoke-test", action="store_true", help="Alle Ansichten öffnen und automatisch schließen; benötigt X/Wayland-Display")
    parser.add_argument("--screenshot", type=Path, help="Echte Oberfläche als PNG aufnehmen (optional: Pillow); beendet die GUI danach")
    args = parser.parse_args(argv)
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"rAi7: Grafische Sitzung nicht verfügbar: {exc}\nFür SSH/headless: python3 -m rai7.cli status", file=sys.stderr)
        return 2
    result = {"code": 0}

    def callback_error(exc_type: type[BaseException], exc: BaseException, traceback: Any) -> None:
        import traceback as trace
        trace.print_exception(exc_type, exc, traceback)
        result["code"] = 1
        if args.smoke_test or args.screenshot:
            app.close(force=True)
        else:
            messagebox.showerror("Anzeigeproblem", str(exc), parent=root)

    try:
        app = Rai7Console(root, args.workspace)
    except Exception:
        root.destroy()
        raise
    root.report_callback_exception = callback_error
    if args.smoke_test:
        for delay, key in enumerate(("jobs", "network", "files", "services", "logs", "overview"), 1):
            root.after(delay * 400, lambda page=key: app.show_page(page))
        if not args.screenshot:
            root.after(3000, lambda: app.close(force=True))
    if args.screenshot:
        def capture() -> None:
            try:
                from PIL import ImageGrab
                root.update_idletasks()
                bbox = (root.winfo_rootx(), root.winfo_rooty(), root.winfo_rootx() + root.winfo_width(), root.winfo_rooty() + root.winfo_height())
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                ImageGrab.grab(bbox=bbox).save(args.screenshot)
                print(args.screenshot)
            except Exception as exc:
                print(f"rAi7: Screenshot fehlgeschlagen: {exc}", file=sys.stderr)
                result["code"] = 1
            finally:
                app.close(force=True)
        root.after(4000, capture)
    root.mainloop()
    if app.render_errors:
        print("rAi7: Anzeigeprobleme: " + "; ".join(app.render_errors), file=sys.stderr)
        result["code"] = 1
    return result["code"]


if __name__ == "__main__":
    raise SystemExit(main())
