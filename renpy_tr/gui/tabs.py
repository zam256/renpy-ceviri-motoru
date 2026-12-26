"""Ren'Py TR Studio ana sekme bileşenleri (Genel Bakış & Çeviri, Satır Editörü, Sözlük, QA & Yama)."""

from __future__ import annotations

import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Optional

from ..engines.base import TranslationItem
from ..engines.local_nmt import NLLB_SOURCE_LANGS, NMT_MODELS, ensure_model_downloaded
from ..engines.ollama import (
    RECOMMENDED_MODELS,
    launch_ollama_installer_terminal,
    pull_ollama_model,
    start_ollama_service,
)
from ..engines.openai_compat import API_PRESETS
from ..extractor import extract_game_entries
from ..fonts import check_font_bytes, list_available_turkish_fonts
from ..patcher import (
    apply_patch,
    export_zip,
    get_captured_missed_count,
    import_captured_strings,
    uninstall_patch,
    verify_with_renpy,
)
from ..paths import get_default_downloads_dir, get_default_fonts_dir
from ..tags import validate_entry
from ..translator_service import build_engine
from .dialogs import ResetTranslationsDialog
from .kde_theme import (
    ProgressRing,
    configure_treeview_tags,
    has_external_file_picker,
    pick_open_file_native,
    pick_save_file_native,
)


def _format_eta(eta_sec: Optional[int]) -> str:
    if eta_sec is None or eta_sec < 0:
        return "—"
    if eta_sec < 60:
        return f"{eta_sec} sn"
    mins, secs = divmod(eta_sec, 60)
    if mins < 60:
        return f"{mins} dk {secs} sn"
    hrs, mins = divmod(mins, 60)
    return f"{hrs} sa {mins} dk"


def _shorten(text: str, limit: int = 85) -> str:
    clean = (text or "").replace("\n", " ↵ ").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1] + "…"


class OverviewTranslateTab(ttk.Frame):
    """Genel Bakış, Motor Seçimi, Canlı Çeviri Kontrolü ve Oyun Tanılama sekmesi."""

    ENGINE_CARDS = [
        ("local_nmt", "Lokal GPU NMT (CUDA/CPU)", "Çevrimdışı, süper hızlı, sansürsüz"),
        ("google", "Google Translate (Ücretsiz)", "Kurulumsuz, anahtarsız, sansürsüz"),
        ("ollama", "Ollama (Yerel LLM)", "Bağlam odaklı yerel yapay zeka"),
        ("api", "Ücretsiz Bulut API", "Gemini / Groq / OpenRouter / Özel"),
    ]

    GOOGLE_LANGS = [
        ("auto", "Otomatik Algıla (auto)"),
        ("en", "İngilizce (en)"),
        ("ja", "Japonca (ja)"),
        ("ru", "Rusça (ru)"),
        ("zh-CN", "Çince (zh-CN)"),
        ("es", "İspanyolca (es)"),
        ("fr", "Fransızca (fr)"),
        ("de", "Almanca (de)"),
    ]

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, style="Surface.TFrame")
        self.app = app
        self.palette = app.palette
        self.project: Optional[dict] = None
        self.selected_engine: str = "local_nmt"
        self.engine_status: dict[str, Any] = {}

        # Form state variables
        self.nmt_model_var = tk.StringVar(value="opus-en-tr")
        self.nmt_source_lang_var = tk.StringVar(value="eng_Latn")
        self.google_source_lang_var = tk.StringVar(value="auto")

        self.ollama_url_var = tk.StringVar(value="http://127.0.0.1:11434")
        self.ollama_model_var = tk.StringVar(value="qwen2.5:7b")

        self.api_preset_var = tk.StringVar(value="gemini")
        self.api_key_var = tk.StringVar(value="")
        self.api_model_var = tk.StringVar(value=API_PRESETS["gemini"]["default_model"])
        self.api_base_url_var = tk.StringVar(value=API_PRESETS["gemini"]["base_url"])
        self.api_fallback_var = tk.BooleanVar(value=True)
        self.api_show_key_var = tk.BooleanVar(value=False)

        self.auto_apply_var = tk.BooleanVar(value=True)
        self.reextract_deep_var = tk.BooleanVar(value=False)
        self.workers_var = tk.IntVar(value=6)
        self.batch_size_var = tk.IntVar(value=64)

        self.job_status_var = tk.StringVar(value="Hazır — çeviri başlatmak için motor seçin.")
        self.nmt_device_var = tk.StringVar(value="CUDA durumu kontrol ediliyor...")
        self.ollama_status_var = tk.StringVar(value="Ollama durumu kontrol ediliyor...")

        self._engine_card_frames: dict[str, ttk.Frame] = {}
        self._engine_card_labels: dict[str, list[tk.Label]] = {}
        self._nmt_model_combo: Optional[ttk.Combobox] = None
        self._nmt_download_btn: Optional[ttk.Button] = None
        self._ollama_model_combo: Optional[ttk.Combobox] = None
        self._ollama_install_btn: Optional[ttk.Button] = None
        self._ollama_start_btn: Optional[ttk.Button] = None
        self._ollama_pull_btn: Optional[ttk.Button] = None
        self._api_key_entry: Optional[ttk.Entry] = None

        self._build_scrollable_shell()
        self._build_hero_card()
        self._build_engine_card()
        self._build_diagnostics_card()

        self.select_engine(self.selected_engine, save=False)

    def _build_scrollable_shell(self) -> None:
        p = self.palette
        self._canvas = tk.Canvas(
            self,
            bg=p["window_bg"],
            highlightthickness=0,
            bd=0,
        )
        self._vsb = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)

        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.body = ttk.Frame(self._canvas, style="Surface.TFrame", padding=(14, 10))
        self._body_window = self._canvas.create_window((0, 0), window=self.body, anchor="nw")

        self.body.bind("<Configure>", self._on_body_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._canvas.bind("<Enter>", lambda _e: self._bind_mousewheel())
        self._canvas.bind("<Leave>", lambda _e: self._unbind_mousewheel())

    def _on_body_configure(self, _event: Any = None) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_canvas_configure(self, event: Any) -> None:
        self._canvas.itemconfigure(self._body_window, width=event.width)

    def _bind_mousewheel(self) -> None:
        self._canvas.bind_all("<Button-4>", self._on_mousewheel)
        self._canvas.bind_all("<Button-5>", self._on_mousewheel)
        self._canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _unbind_mousewheel(self) -> None:
        self._canvas.unbind_all("<Button-4>")
        self._canvas.unbind_all("<Button-5>")
        self._canvas.unbind_all("<MouseWheel>")

    def _on_mousewheel(self, event: Any) -> None:
        try:
            if event.num == 4:
                self._canvas.yview_scroll(-3, "units")
            elif event.num == 5:
                self._canvas.yview_scroll(3, "units")
            elif event.delta:
                self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    def _build_hero_card(self) -> None:
        p = self.palette
        card = ttk.Frame(self.body, style="Card.TFrame", padding=10)
        card.pack(fill=tk.X, pady=(0, 8))

        row = tk.Frame(card, bg=p["card_bg"])
        row.pack(fill=tk.X)

        self.progress_ring = ProgressRing(row, size=92, stroke_width=8, palette=p, bg=p["card_bg"])
        self.progress_ring.pack(side=tk.LEFT, padx=(0, 16))

        info = tk.Frame(row, bg=p["card_bg"])
        info.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.hero_name_lbl = ttk.Label(info, text="Proje Seçilmedi", style="CardHeading.TLabel")
        self.hero_name_lbl.pack(anchor="w")

        self.hero_meta_lbl = ttk.Label(
            info,
            text="Sol kenar çubuğundan bir oyun seçin veya '+ Yeni Oyun Ekle' butonuna tıklayın.",
            style="CardMuted.TLabel",
            wraplength=540,
        )
        self.hero_meta_lbl.pack(anchor="w", pady=(3, 6))

        pills_row1 = tk.Frame(info, bg=p["card_bg"])
        pills_row1.pack(anchor="w", pady=(0, 4))

        self.patch_pill = ttk.Label(pills_row1, text="Yama: Kurulu Değil", style="MutedPill.TLabel")
        self.patch_pill.pack(side=tk.LEFT, padx=(0, 6))

        self.font_pill = ttk.Label(pills_row1, text="Font: —", style="Pill.TLabel")
        self.font_pill.pack(side=tk.LEFT)

        pills_row2 = tk.Frame(info, bg=p["card_bg"])
        pills_row2.pack(anchor="w")

        self.stats_pill = ttk.Label(pills_row2, text="Satır: 0 / 0", style="AccentPill.TLabel")
        self.stats_pill.pack(side=tk.LEFT)

        # Quick action buttons (compact 2x2 grid so vertical space stays balanced)
        actions = tk.Frame(row, bg=p["card_bg"])
        actions.pack(side=tk.RIGHT, anchor="center", padx=(10, 0))
        actions.columnconfigure(0, weight=1, uniform="hero_act")
        actions.columnconfigure(1, weight=1, uniform="hero_act")

        self.quick_apply_btn = ttk.Button(
            actions,
            text="Oyuna Uygula",
            style="Success.TButton",
            command=self._on_quick_apply,
        )
        self.quick_apply_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 6))

        self.quick_zip_btn = ttk.Button(
            actions,
            text="ZIP Dışa Aktar",
            command=self._on_quick_zip,
        )
        self.quick_zip_btn.grid(row=0, column=1, sticky="ew", pady=(0, 6))

        self.quick_reextract_btn = ttk.Button(
            actions,
            text="Sürüm Güncelle",
            command=self._on_reextract,
        )
        self.quick_reextract_btn.grid(row=1, column=0, sticky="ew", padx=(0, 6))

        self.quick_uninstall_btn = ttk.Button(
            actions,
            text="Yamayı Kaldır",
            style="Danger.TButton",
            command=self._on_quick_uninstall,
        )
        self.quick_uninstall_btn.grid(row=1, column=1, sticky="ew")

    def _build_engine_card(self) -> None:
        p = self.palette
        card = ttk.Frame(self.body, style="Card.TFrame", padding=10)
        card.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(card, text="Çeviri Motoru ve Otomatik Çeviri", style="CardHeading.TLabel").pack(
            anchor="w", pady=(0, 8)
        )

        # 4 Engine selector cards
        grid = tk.Frame(card, bg=p["card_bg"])
        grid.pack(fill=tk.X, pady=(0, 8))
        self._engine_grid = grid
        for idx, (mode, title, subtitle) in enumerate(self.ENGINE_CARDS):
            grid.columnconfigure(idx, weight=1, uniform="engine_cards")
            eframe = ttk.Frame(grid, style="EngineCard.TFrame", padding=(10, 8), cursor="hand2")
            eframe.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))

            t_lbl = tk.Label(
                eframe,
                text=title,
                bg=p["button_bg"],
                fg=p["fg"],
                font=p["fonts"]["bold"],
                anchor="w",
                justify=tk.LEFT,
                wraplength=200,
                cursor="hand2",
            )
            t_lbl.pack(fill=tk.X)
            s_lbl = tk.Label(
                eframe,
                text=subtitle,
                bg=p["button_bg"],
                fg=p["fg_muted"],
                font=p["fonts"]["small"],
                anchor="w",
                justify=tk.LEFT,
                wraplength=200,
                cursor="hand2",
            )
            s_lbl.pack(fill=tk.X, pady=(3, 0))

            for w in (eframe, t_lbl, s_lbl):
                w.bind("<Button-1>", lambda _e, m=mode: self.select_engine(m))

            self._engine_card_frames[mode] = eframe
            self._engine_card_labels[mode] = [t_lbl, s_lbl]

        grid.bind("<Configure>", self._on_engine_grid_configure)

        # Dynamic config container
        self.config_container = tk.Frame(
            card,
            bg=p["window_bg"],
            highlightbackground=p["border"],
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        self.config_container.pack(fill=tk.X, pady=(0, 12))

        # Execution controls row
        ctrl = tk.Frame(card, bg=p["card_bg"])
        ctrl.pack(fill=tk.X, pady=(0, 10))

        self.auto_apply_chk = ttk.Checkbutton(
            ctrl,
            text="Çeviri bitince otomatik QA onar ve oyuna uygula",
            variable=self.auto_apply_var,
            style="Card.TCheckbutton",
        )
        self.auto_apply_chk.pack(side=tk.LEFT)

        spin_wrap = tk.Frame(ctrl, bg=p["card_bg"])
        spin_wrap.pack(side=tk.RIGHT)

        ttk.Label(spin_wrap, text="İşçi:", style="CardMuted.TLabel").pack(side=tk.LEFT, padx=(0, 4))
        self.workers_spin = ttk.Spinbox(
            spin_wrap,
            from_=1,
            to=16,
            width=4,
            textvariable=self.workers_var,
        )
        self.workers_spin.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(spin_wrap, text="Paket:", style="CardMuted.TLabel").pack(side=tk.LEFT, padx=(0, 4))
        self.batch_spin = ttk.Spinbox(
            spin_wrap,
            from_=1,
            to=128,
            width=5,
            textvariable=self.batch_size_var,
        )
        self.batch_spin.pack(side=tk.LEFT)

        # Action buttons row
        btn_bar = tk.Frame(card, bg=p["card_bg"])
        btn_bar.pack(fill=tk.X, pady=(0, 6))

        self.start_btn = ttk.Button(
            btn_bar,
            text="▶ Çeviriyi Başlat / Devam Et",
            style="Accent.TButton",
            command=self._on_start_translation,
        )
        self.start_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.pause_btn = ttk.Button(
            btn_bar,
            text="⏸ Duraklat",
            style="Danger.TButton",
            command=self._on_pause_translation,
            state=tk.DISABLED,
        )
        self.pause_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.reset_tr_btn = ttk.Button(
            btn_bar,
            text="↺ Çevirileri Sıfırla",
            command=self._on_reset_translations,
            state=tk.DISABLED,
        )
        self.reset_tr_btn.pack(side=tk.LEFT)

        status_row = tk.Frame(card, bg=p["card_bg"])
        status_row.pack(fill=tk.X, pady=(0, 6))
        self.job_status_lbl = ttk.Label(
            status_row,
            textvariable=self.job_status_var,
            style="CardMuted.TLabel",
            wraplength=820,
        )
        self.job_status_lbl.pack(anchor="w")

        # Progressbar
        self.job_progress = ttk.Progressbar(card, mode="determinate", maximum=100)
        self.job_progress.pack(fill=tk.X, pady=(0, 10))

        # Live recent translated lines preview
        ttk.Label(card, text="Canlı Çeviri Önizlemesi", style="CardMuted.TLabel").pack(anchor="w", pady=(0, 4))
        self.recent_text = tk.Text(
            card,
            height=4,
            wrap=tk.WORD,
            bg=p["view_bg"],
            fg=p["fg"],
            font=p["fonts"]["mono"],
            spacing1=2,
            spacing2=2,
            spacing3=3,
            relief="flat",
            padx=10,
            pady=6,
            state=tk.DISABLED,
        )
        self.recent_text.pack(fill=tk.X)

    def _build_diagnostics_card(self) -> None:
        p = self.palette
        card = ttk.Frame(self.body, style="Card.TFrame", padding=10)
        card.pack(fill=tk.X, pady=(0, 6))

        hdr = tk.Frame(card, bg=p["card_bg"])
        hdr.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(hdr, text="Oyun Tanılama, Paketleme ve Otomatik Öneri", style="CardHeading.TLabel").pack(
            side=tk.LEFT
        )

        self.apply_rec_btn = ttk.Button(
            hdr,
            text="Önerilen Motoru Uygula",
            command=self._on_apply_recommended_engine,
            state=tk.DISABLED,
        )
        self.apply_rec_btn.pack(side=tk.RIGHT)

        self.reextract_deep_chk = ttk.Checkbutton(
            hdr,
            text="Derin Tarama (yenilemede)",
            variable=self.reextract_deep_var,
            style="Card.TCheckbutton",
        )
        self.reextract_deep_chk.pack(side=tk.RIGHT, padx=(0, 10))

        grid = tk.Frame(card, bg=p["card_bg"])
        grid.pack(fill=tk.X)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        self._diag_vars: dict[str, tk.StringVar] = {
            "renpy_version": tk.StringVar(value="—"),
            "extraction_method": tk.StringVar(value="—"),
            "packaging": tk.StringVar(value="—"),
            "detected_lang": tk.StringVar(value="—"),
            "recommended_engine": tk.StringVar(value="—"),
            "coverage": tk.StringVar(value="—"),
            "rpa_info": tk.StringVar(value="—"),
            "loose_files": tk.StringVar(value="—"),
            "languages": tk.StringVar(value="—"),
            "characters": tk.StringVar(value="—"),
        }

        rows = [
            ("Paketleme Biçimi:", "packaging", "Algılanan Kaynak Dil:", "detected_lang"),
            ("Önerilen Motor:", "recommended_engine", "Çıkarma / Kapsama:", "coverage"),
            ("Ren'Py Sürümü:", "renpy_version", "Çıkarma Yöntemi:", "extraction_method"),
            (".rpa Arşivleri:", "rpa_info", "Açık / Paketli Script:", "loose_files"),
            ("Mevcut Diller:", "languages", "Tespit Edilen Karakterler:", "characters"),
        ]
        for r_idx, (l1, k1, l2, k2) in enumerate(rows):
            ttk.Label(grid, text=l1, style="CardMuted.TLabel").grid(
                row=r_idx, column=0, sticky="nw", padx=(0, 8), pady=3
            )
            ttk.Label(grid, textvariable=self._diag_vars[k1], style="Card.TLabel", wraplength=340).grid(
                row=r_idx, column=1, sticky="nw", padx=(0, 16), pady=3
            )
            ttk.Label(grid, text=l2, style="CardMuted.TLabel").grid(
                row=r_idx, column=2, sticky="nw", padx=(0, 8), pady=3
            )
            ttk.Label(
                grid,
                textvariable=self._diag_vars[k2],
                style="Card.TLabel",
                wraplength=360,
            ).grid(row=r_idx, column=3, sticky="nw", pady=3)

    def _on_engine_grid_configure(self, event: Any) -> None:
        card_w = max(140, (int(event.width) - 24) // 4)
        wrap_w = max(120, card_w - 24)
        for lbls in self._engine_card_labels.values():
            for lbl in lbls:
                try:
                    lbl.configure(wraplength=wrap_w)
                except tk.TclError:
                    pass

    # ---- Engine Selection & Dynamic Config Panel ----

    def select_engine(self, mode: str, save: bool = True) -> None:
        if mode not in ("local_nmt", "google", "ollama", "api"):
            mode = "google"
        self.selected_engine = mode
        p = self.palette

        for m, frame in self._engine_card_frames.items():
            active = m == mode
            frame.configure(style="EngineCardActive.TFrame" if active else "EngineCard.TFrame")
            bg = p["card_bg"] if active else p["button_bg"]
            for idx, lbl in enumerate(self._engine_card_labels[m]):
                lbl.configure(
                    bg=bg,
                    fg=(p["accent"] if active and idx == 0 else (p["fg"] if idx == 0 else p["fg_muted"])),
                )

        # Smart default batch/workers when switching
        if mode == "local_nmt":
            self.workers_var.set(1)
            self.batch_size_var.set(64)
        elif mode == "google":
            self.workers_var.set(6)
            self.batch_size_var.set(20)
        else:
            self.workers_var.set(4)
            self.batch_size_var.set(10)

        self._rebuild_config_panel()
        if save:
            self.app.save_current_settings()

    def _rebuild_config_panel(self) -> None:
        for child in self.config_container.winfo_children():
            child.destroy()

        self._nmt_model_combo = None
        self._nmt_download_btn = None
        self._ollama_model_combo = None
        self._ollama_install_btn = None
        self._ollama_start_btn = None
        self._ollama_pull_btn = None
        self._api_key_entry = None

        p = self.palette
        mode = self.selected_engine

        if mode == "local_nmt":
            row1 = tk.Frame(self.config_container, bg=p["window_bg"])
            row1.pack(fill=tk.X, pady=(0, 6))

            ttk.Label(row1, text="NMT Modeli:").pack(side=tk.LEFT, padx=(0, 8))
            model_labels = self._nmt_model_display_values()
            self._nmt_model_combo = ttk.Combobox(row1, state="readonly", width=32, values=model_labels)
            self._sync_nmt_combo_selection()
            self._nmt_model_combo.pack(side=tk.LEFT, padx=(0, 8))
            self._nmt_model_combo.bind("<<ComboboxSelected>>", self._on_nmt_model_selected)

            self._nmt_download_btn = ttk.Button(
                row1,
                text="Modeli İndir",
                command=self._on_download_nmt_model,
            )
            self._nmt_download_btn.pack(side=tk.LEFT, padx=(0, 10))
            self._sync_nmt_download_style()

            ttk.Label(row1, textvariable=self.nmt_device_var, style="Accent.TLabel").pack(side=tk.RIGHT)

            row2 = tk.Frame(self.config_container, bg=p["window_bg"])
            row2.pack(fill=tk.X)

            ttk.Label(row2, text="Kaynak Dil (NLLB):").pack(side=tk.LEFT, padx=(0, 8))
            lang_vals = [f"{code} — {label}" for code, label in NLLB_SOURCE_LANGS.items()]
            lang_combo = ttk.Combobox(row2, state="readonly", width=26, values=lang_vals)
            cur_code = self.nmt_source_lang_var.get()
            for i, code in enumerate(NLLB_SOURCE_LANGS.keys()):
                if code == cur_code:
                    lang_combo.current(i)
                    break
            else:
                lang_combo.current(0)

            def _on_lang_sel(_e: Any) -> None:
                val = lang_combo.get().split(" — ")[0].strip()
                self.nmt_source_lang_var.set(val)

            lang_combo.bind("<<ComboboxSelected>>", _on_lang_sel)
            lang_combo.pack(side=tk.LEFT, padx=(0, 10))

            ttk.Label(
                row2,
                text="Opus-MT yalnız İngilizce→Türkçe içindir; diğer dillerde NLLB-200 seçin.",
                style="Muted.TLabel",
                wraplength=520,
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        elif mode == "google":
            row1 = tk.Frame(self.config_container, bg=p["window_bg"])
            row1.pack(fill=tk.X)

            ttk.Label(row1, text="Kaynak Dil:").pack(side=tk.LEFT, padx=(0, 8))
            vals = [label for _, label in self.GOOGLE_LANGS]
            g_combo = ttk.Combobox(row1, state="readonly", width=24, values=vals)
            cur = self.google_source_lang_var.get()
            for idx, (code, _) in enumerate(self.GOOGLE_LANGS):
                if code == cur:
                    g_combo.current(idx)
                    break
            else:
                g_combo.current(0)

            def _on_g_sel(_e: Any) -> None:
                idx = g_combo.current()
                if 0 <= idx < len(self.GOOGLE_LANGS):
                    self.google_source_lang_var.set(self.GOOGLE_LANGS[idx][0])

            g_combo.bind("<<ComboboxSelected>>", _on_g_sel)
            g_combo.pack(side=tk.LEFT, padx=(0, 12))

            ttk.Label(
                row1,
                text="Ücretsiz Google Translate uç noktası kullanılır. API anahtarı gerektirmez, etiketler otomatik korunur.",
                style="Muted.TLabel",
                wraplength=500,
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        elif mode == "ollama":
            row1 = tk.Frame(self.config_container, bg=p["window_bg"])
            row1.pack(fill=tk.X, pady=(0, 6))

            ttk.Label(row1, text="Ollama URL:").pack(side=tk.LEFT, padx=(0, 6))
            ttk.Entry(row1, textvariable=self.ollama_url_var, width=22).pack(side=tk.LEFT, padx=(0, 10))

            ttk.Label(row1, text="Model:").pack(side=tk.LEFT, padx=(0, 6))
            ollama_models = self._ollama_model_choices()
            self._ollama_model_combo = ttk.Combobox(
                row1,
                textvariable=self.ollama_model_var,
                values=ollama_models,
                width=22,
            )
            self._ollama_model_combo.pack(side=tk.LEFT, padx=(0, 8))
            self._ollama_model_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_ollama_buttons())

            ttk.Button(row1, text="Durumu Yenile", command=self.app.refresh_engine_status).pack(side=tk.LEFT)

            row2 = tk.Frame(self.config_container, bg=p["window_bg"])
            row2.pack(fill=tk.X, pady=(0, 6))

            self._ollama_install_btn = ttk.Button(
                row2,
                text="Ollama'yı Kur",
                command=self._on_install_ollama,
            )
            self._ollama_install_btn.pack(side=tk.LEFT, padx=(0, 8))

            self._ollama_start_btn = ttk.Button(
                row2,
                text="Servisi Başlat",
                command=self._on_start_ollama,
            )
            self._ollama_start_btn.pack(side=tk.LEFT, padx=(0, 8))

            self._ollama_pull_btn = ttk.Button(
                row2,
                text="AI Modelini İndir",
                command=self._on_pull_ollama_model,
            )
            self._ollama_pull_btn.pack(side=tk.LEFT, padx=(0, 8))

            self._sync_ollama_buttons()

            row3 = tk.Frame(self.config_container, bg=p["window_bg"])
            row3.pack(fill=tk.X)
            ttk.Label(row3, textvariable=self.ollama_status_var, style="Muted.TLabel", wraplength=740).pack(
                anchor="w"
            )

        elif mode == "api":
            row1 = tk.Frame(self.config_container, bg=p["window_bg"])
            row1.pack(fill=tk.X, pady=(0, 6))

            ttk.Label(row1, text="Sağlayıcı:").pack(side=tk.LEFT, padx=(0, 6))
            preset_keys = list(API_PRESETS.keys())
            preset_labels = [f"{k} — {API_PRESETS[k]['label']}" for k in preset_keys]
            p_combo = ttk.Combobox(row1, state="readonly", width=28, values=preset_labels)
            cur_p = self.api_preset_var.get()
            p_combo.current(preset_keys.index(cur_p) if cur_p in preset_keys else 0)

            def _on_preset(_e: Any) -> None:
                idx = p_combo.current()
                if 0 <= idx < len(preset_keys):
                    pk = preset_keys[idx]
                    self.api_preset_var.set(pk)
                    self.api_model_var.set(API_PRESETS[pk]["default_model"])
                    self.api_base_url_var.set(API_PRESETS[pk]["base_url"])

            p_combo.bind("<<ComboboxSelected>>", _on_preset)
            p_combo.pack(side=tk.LEFT, padx=(0, 10))

            ttk.Label(row1, text="API Anahtarı:").pack(side=tk.LEFT, padx=(0, 6))
            self._api_key_entry = ttk.Entry(
                row1,
                textvariable=self.api_key_var,
                width=22,
                show="" if self.api_show_key_var.get() else "•",
            )
            self._api_key_entry.pack(side=tk.LEFT, padx=(0, 6))

            def _toggle_key() -> None:
                if self._api_key_entry is not None:
                    self._api_key_entry.configure(show="" if self.api_show_key_var.get() else "•")

            ttk.Checkbutton(row1, text="Göster", variable=self.api_show_key_var, command=_toggle_key).pack(
                side=tk.LEFT
            )

            row2 = tk.Frame(self.config_container, bg=p["window_bg"])
            row2.pack(fill=tk.X, pady=(0, 6))

            ttk.Label(row2, text="Model:").pack(side=tk.LEFT, padx=(0, 6))
            ttk.Entry(row2, textvariable=self.api_model_var, width=22).pack(side=tk.LEFT, padx=(0, 10))

            ttk.Label(row2, text="Base URL:").pack(side=tk.LEFT, padx=(0, 6))
            ttk.Entry(row2, textvariable=self.api_base_url_var, width=32).pack(side=tk.LEFT, fill=tk.X, expand=True)

            row3 = tk.Frame(self.config_container, bg=p["window_bg"])
            row3.pack(fill=tk.X)
            ttk.Checkbutton(
                row3,
                text="Sansür veya içerik reddinde otomatik Google Translate yedeği kullan",
                variable=self.api_fallback_var,
            ).pack(anchor="w")

    def _nmt_model_display_values(self) -> list[str]:
        downloaded_map: dict[str, bool] = {}
        nmt_info = self.engine_status.get("local_nmt") or {}
        for m in nmt_info.get("models") or []:
            downloaded_map[m["key"]] = bool(m.get("downloaded"))
        vals = []
        for key, cfg in NMT_MODELS.items():
            badge = "✓ İndirildi" if downloaded_map.get(key) else "İndirilmedi"
            vals.append(f"{key} — {cfg['label']} [{badge}]")
        return vals

    def _sync_nmt_combo_selection(self) -> None:
        if not self._nmt_model_combo:
            return
        cur = self.nmt_model_var.get()
        keys = list(NMT_MODELS.keys())
        idx = keys.index(cur) if cur in keys else 0
        self._nmt_model_combo.current(idx)

    def _on_nmt_model_selected(self, _e: Any = None) -> None:
        if not self._nmt_model_combo:
            return
        raw = self._nmt_model_combo.get()
        key = raw.split(" — ")[0].strip()
        if key in NMT_MODELS:
            self.nmt_model_var.set(key)
        self._sync_nmt_download_style()

    def _sync_nmt_download_style(self) -> None:
        if not self._nmt_download_btn or not self._nmt_download_btn.winfo_exists():
            return
        nmt_info = self.engine_status.get("local_nmt") or {}
        downloaded_map = {m["key"]: bool(m.get("downloaded")) for m in (nmt_info.get("models") or [])}
        cur = self.nmt_model_var.get() or "opus-en-tr"
        if downloaded_map and not downloaded_map.get(cur, False):
            self._nmt_download_btn.configure(text="Modeli İndir", style="Accent.TButton")
        elif downloaded_map.get(cur):
            self._nmt_download_btn.configure(text="Model Hazır ✓", style="TButton")
        else:
            self._nmt_download_btn.configure(text="Modeli İndir", style="TButton")

    def _sync_ollama_buttons(self) -> None:
        ollama = self.engine_status.get("ollama") or {}
        installed = bool(ollama.get("installed"))
        running = bool(ollama.get("running"))
        models = set(ollama.get("models") or [])
        cur_model = (self.ollama_model_var.get() or "qwen2.5:7b").strip()

        if self._ollama_install_btn and self._ollama_install_btn.winfo_exists():
            if not installed and not running:
                self._ollama_install_btn.configure(state=tk.NORMAL, text="Ollama'yı Kur", style="Accent.TButton")
            else:
                self._ollama_install_btn.configure(state=tk.NORMAL, text="Ollama Kurulu ✓", style="TButton")

        if self._ollama_start_btn and self._ollama_start_btn.winfo_exists():
            if running:
                self._ollama_start_btn.configure(state=tk.DISABLED, text="Servis Çalışıyor ✓", style="TButton")
            elif installed:
                self._ollama_start_btn.configure(state=tk.NORMAL, text="Servisi Başlat", style="Accent.TButton")
            else:
                self._ollama_start_btn.configure(state=tk.DISABLED, text="Servisi Başlat", style="TButton")

        if self._ollama_pull_btn and self._ollama_pull_btn.winfo_exists():
            if not installed and not running:
                self._ollama_pull_btn.configure(state=tk.DISABLED, text="AI Modelini İndir", style="TButton")
            elif cur_model in models:
                self._ollama_pull_btn.configure(state=tk.NORMAL, text="Modeli Güncelle / İndir", style="TButton")
            else:
                self._ollama_pull_btn.configure(state=tk.NORMAL, text="AI Modelini İndir", style="Accent.TButton")

    def _ollama_model_choices(self) -> list[str]:
        ollama = self.engine_status.get("ollama") or {}
        installed = list(ollama.get("models") or [])
        rec = [m["name"] for m in RECOMMENDED_MODELS]
        merged: list[str] = []
        for m in installed + rec:
            if m not in merged:
                merged.append(m)
        return merged

    def update_engine_status(self, status: dict[str, Any]) -> None:
        self.engine_status = status
        nmt = status.get("local_nmt") or {}
        if nmt.get("available"):
            if nmt.get("cuda_devices", 0) > 0:
                self.nmt_device_var.set(f"GPU Hazır (CUDA x{nmt['cuda_devices']})")
            else:
                self.nmt_device_var.set("CPU Modu (CUDA bulunamadı)")
        else:
            self.nmt_device_var.set("CTranslate2 bulunamadı")

        ollama = status.get("ollama") or {}
        if ollama.get("running"):
            models = ollama.get("models") or []
            if models:
                self.ollama_status_var.set(f"Ollama çalışıyor ({len(models)} model hazır: {', '.join(models[:4])}).")
                if self.ollama_model_var.get() not in models:
                    self.ollama_model_var.set(models[0])
            else:
                self.ollama_status_var.set("Ollama çalışıyor ancak yüklü model yok. Öneri: ollama pull qwen2.5:7b")
        elif ollama.get("installed"):
            self.ollama_status_var.set("Ollama kurulu ama servis kapalı. Başlatmak için: ollama serve")
        else:
            cmd = ollama.get("install_command", "curl -fsSL https://ollama.com/install.sh | sh")
            self.ollama_status_var.set(f"Ollama kurulu değil. Kurulum: {cmd} && ollama pull qwen2.5:7b")

        if self._nmt_model_combo is not None:
            self._nmt_model_combo.configure(values=self._nmt_model_display_values())
            self._sync_nmt_combo_selection()
        self._sync_nmt_download_style()
        if self._ollama_model_combo is not None:
            self._ollama_model_combo.configure(values=self._ollama_model_choices())
        self._sync_ollama_buttons()

    def get_active_engine_spec(self) -> tuple[str, dict[str, Any]]:
        """Backend build_engine / start_translation için (engine_name, engine_config) döner."""
        mode = self.selected_engine
        if mode == "local_nmt":
            return (
                "local_nmt",
                {
                    "model": self.nmt_model_var.get() or "opus-en-tr",
                    "source_lang": self.nmt_source_lang_var.get() or "eng_Latn",
                    "batch_size": max(1, int(self.batch_size_var.get() or 64)),
                },
            )
        if mode == "google":
            return ("google", {"source_lang": self.google_source_lang_var.get() or "auto"})
        if mode == "ollama":
            return (
                "ollama",
                {
                    "model": self.ollama_model_var.get().strip() or "qwen2.5:7b",
                    "base_url": self.ollama_url_var.get().strip() or "http://127.0.0.1:11434",
                },
            )
        return (
            "openai_compat",
            {
                "preset": self.api_preset_var.get() or "gemini",
                "api_key": self.api_key_var.get().strip(),
                "model": self.api_model_var.get().strip(),
                "base_url": self.api_base_url_var.get().strip(),
                "fallback_on_refusal": bool(self.api_fallback_var.get()),
            },
        )

    def load_settings(self, settings: dict[str, Any]) -> None:
        if not settings:
            return
        if settings.get("nmt_model") in NMT_MODELS:
            self.nmt_model_var.set(settings["nmt_model"])
        if settings.get("nmt_source_lang") in NLLB_SOURCE_LANGS:
            self.nmt_source_lang_var.set(settings["nmt_source_lang"])
        if settings.get("google_source_lang"):
            self.google_source_lang_var.set(settings["google_source_lang"])
        if settings.get("ollama_url"):
            self.ollama_url_var.set(settings["ollama_url"])
        if settings.get("ollama_model"):
            self.ollama_model_var.set(settings["ollama_model"])
        if settings.get("api_preset") in API_PRESETS:
            self.api_preset_var.set(settings["api_preset"])
        if "api_key" in settings:
            self.api_key_var.set(settings["api_key"])
        if settings.get("api_model"):
            self.api_model_var.set(settings["api_model"])
        if settings.get("api_base_url"):
            self.api_base_url_var.set(settings["api_base_url"])
        if "api_fallback" in settings:
            self.api_fallback_var.set(bool(settings["api_fallback"]))
        if "auto_apply" in settings:
            self.auto_apply_var.set(bool(settings["auto_apply"]))
        if settings.get("selected_engine") in ("local_nmt", "google", "ollama", "api"):
            self.select_engine(settings["selected_engine"], save=False)
        if settings.get("workers"):
            self.workers_var.set(int(settings["workers"]))
        if settings.get("batch_size"):
            self.batch_size_var.set(int(settings["batch_size"]))

    def export_settings(self) -> dict[str, Any]:
        return {
            "selected_engine": self.selected_engine,
            "nmt_model": self.nmt_model_var.get(),
            "nmt_source_lang": self.nmt_source_lang_var.get(),
            "google_source_lang": self.google_source_lang_var.get(),
            "ollama_url": self.ollama_url_var.get().strip(),
            "ollama_model": self.ollama_model_var.get().strip(),
            "api_preset": self.api_preset_var.get(),
            "api_key": self.api_key_var.get().strip(),
            "api_model": self.api_model_var.get().strip(),
            "api_base_url": self.api_base_url_var.get().strip(),
            "api_fallback": bool(self.api_fallback_var.get()),
            "auto_apply": bool(self.auto_apply_var.get()),
            "workers": int(self.workers_var.get() or 6),
            "batch_size": int(self.batch_size_var.get() or 20),
        }

    # ---- Project Binding & Job Updates ----

    def set_project(self, project: Optional[dict]) -> None:
        self.project = project
        if not project:
            self.progress_ring.set_progress(0.0, "Tamamlandı")
            self.hero_name_lbl.configure(text="Proje Seçilmedi")
            self.hero_meta_lbl.configure(text="Sol kenar çubuğundan bir oyun seçin veya '+ Yeni Oyun Ekle' butonuna tıklayın.")
            self.patch_pill.configure(text="Yama: —", style="MutedPill.TLabel")
            self.font_pill.configure(text="Font: —", style="Pill.TLabel")
            self.stats_pill.configure(text="Satır: 0 / 0")
            for v in self._diag_vars.values():
                v.set("—")
            self._set_action_buttons_enabled(False)
            return

        self._set_action_buttons_enabled(True)
        stats = project.get("stats") or {}
        total = int(stats.get("total") or 0)
        done = int(stats.get("done") or 0)
        pending = int(stats.get("pending") or 0)
        qa_err = int(stats.get("qa_errors") or 0)
        pct = (done / total * 100.0) if total > 0 else 0.0

        self.progress_ring.set_progress(pct, f"{done}/{total}")
        ver = f" v{project['version']}" if project.get("version") else ""
        self.hero_name_lbl.configure(text=f"{project['name']}{ver}")
        self.hero_meta_lbl.configure(
            text=f"Ren'Py {project.get('renpy_version') or '?'}  •  {project.get('game_dir', '')}"
        )

        report = project.get("report") or {}
        if report.get("patch_installed"):
            self.patch_pill.configure(text="● Yama: Kurulu", style="SuccessPill.TLabel")
            self.quick_uninstall_btn.configure(state=tk.NORMAL)
        else:
            self.patch_pill.configure(text="○ Yama: Kurulu Değil", style="MutedPill.TLabel")
            self.quick_uninstall_btn.configure(state=tk.DISABLED)

        fonts_rep = report.get("fonts") or {}
        if fonts_rep.get("needs_font_fix"):
            unsup = fonts_rep.get("unsupported_fonts") or []
            missing_chars: list[str] = []
            for item in fonts_rep.get("checked") or []:
                if not item.get("supported"):
                    for ch in item.get("missing") or []:
                        if ch not in missing_chars:
                            missing_chars.append(ch)
            sample_miss = ", ".join(missing_chars[:4])
            detail = f" ({sample_miss})" if sample_miss else ""
            if unsup:
                self.font_pill.configure(
                    text=f"Font: TR Yaması Gerekli{detail}",
                    style="Pill.TLabel",
                )
            else:
                self.font_pill.configure(text="Font: Otomatik TR Yama Gerekli", style="Pill.TLabel")
        else:
            self.font_pill.configure(text="Font: Türkçe Uyumlu", style="Pill.TLabel")

        self.stats_pill.configure(
            text=f"Toplam: {total} • Çevrilen: {done} • Bekleyen: {pending} • QA Hata: {qa_err}"
        )

        # Diagnostics
        pkg = report.get("packaging") or {}
        pkg_label = pkg.get("label") or ("RPA + Derlenmiş" if report.get("rpa_archives") else "Açık Klasör")
        pkg_notes = pkg.get("notes") or []
        self._diag_vars["packaging"].set(
            f"{pkg_label} ({pkg_notes[0]})" if pkg_notes else pkg_label
        )

        dlang = report.get("detected_language") or {}
        if dlang.get("label"):
            conf = int(round(float(dlang.get("confidence") or 0.0) * 100))
            bridge_note = " • tl/english köprüsü var" if pkg.get("has_tl_english_bridge") else ""
            self._diag_vars["detected_lang"].set(f"{dlang['label']} ({dlang.get('code', '')}, %{conf}){bridge_note}")
        else:
            self._diag_vars["detected_lang"].set("Belirlenmedi (Sürüm Güncelle ile tarayın)")

        rec = report.get("recommended_engine") or {}
        if rec.get("engine"):
            eng_name = f"{rec['engine']}{' / ' + rec['model'] if rec.get('model') else ''}"
            dl_tag = " [İndirme gerekir]" if rec.get("needs_download") else ""
            self._diag_vars["recommended_engine"].set(f"{eng_name}{dl_tag} — {rec.get('reason', '')}")
            self.apply_rec_btn.configure(state=tk.NORMAL)
        else:
            self._diag_vars["recommended_engine"].set("Belirlenmedi")
            self.apply_rec_btn.configure(state=tk.DISABLED)

        cov = report.get("extraction_coverage") or {}
        if cov:
            cov_txt = (
                f"{cov.get('dialogue_count', total)} diyalog + {cov.get('string_count', 0)} arayüz"
                + (f" (+{cov['extra_hybrid_count']} hibrit)" if cov.get("extra_hybrid_count") else "")
                + (" [Derin Tarama]" if cov.get("deep_scan") else "")
            )
            self._diag_vars["coverage"].set(cov_txt)
        else:
            self._diag_vars["coverage"].set(f"{total} toplam satır")

        self._diag_vars["renpy_version"].set(project.get("renpy_version") or "Bilinmiyor")
        self._diag_vars["extraction_method"].set(project.get("extraction_method") or "—")

        rpas = report.get("rpa_archives") or []
        if rpas:
            rpa_names = ", ".join(r.get("archive", "?") for r in rpas[:4])
            if len(rpas) > 4:
                rpa_names += f" (+{len(rpas) - 4})"
            self._diag_vars["rpa_info"].set(f"{len(rpas)} arşiv ({rpa_names})")
        else:
            self._diag_vars["rpa_info"].set("Yok (açık dosyalar)")

        self._diag_vars["loose_files"].set(
            f"Açık: {report.get('loose_rpy_count', 0)} .rpy / {report.get('loose_rpyc_count', 0)} .rpyc"
            + (
                f"  •  Arşiv: {report.get('rpa_rpy_count', 0)} .rpy / {report.get('rpa_rpyc_count', 0)} .rpyc"
                if report.get("rpa_rpy_count") or report.get("rpa_rpyc_count")
                else ""
            )
            + (f"  •  {report.get('ren_py_count', 0)} *_ren.py" if report.get("ren_py_count") else "")
        )
        langs = report.get("existing_languages") or []
        self._diag_vars["languages"].set(", ".join(langs) if langs else "Yok")

        chars = report.get("characters") or []
        if chars:
            names = [c.get("name") or c.get("var", "?") for c in chars[:16]]
            extra = f" (+{len(chars) - 16} karakter)" if len(chars) > 16 else ""
            self._diag_vars["characters"].set(", ".join(names) + extra)
        else:
            self._diag_vars["characters"].set("Tespit edilmedi")

        self.update_job_display(self.app.service.get_job_status(project["id"]))

    def _set_action_buttons_enabled(self, enabled: bool) -> None:
        st = tk.NORMAL if enabled else tk.DISABLED
        for btn in (
            self.quick_apply_btn,
            self.quick_zip_btn,
            self.quick_reextract_btn,
            self.start_btn,
            self.reset_tr_btn,
        ):
            btn.configure(state=st)
        if not enabled:
            self.apply_rec_btn.configure(state=tk.DISABLED)
            self.quick_uninstall_btn.configure(state=tk.DISABLED)

    def update_job_display(self, job: dict[str, Any]) -> None:
        status = job.get("status", "idle")
        total = int(job.get("total") or 0)
        done = int(job.get("done") or 0)
        errors = int(job.get("errors") or 0)
        rate = float(job.get("lines_per_sec") or 0.0)
        eta = _format_eta(job.get("eta_sec"))

        pct = (done / total * 100.0) if total > 0 else (100.0 if status == "completed" else 0.0)
        self.job_progress.configure(value=pct)

        if status == "running":
            self.start_btn.configure(state=tk.DISABLED)
            self.pause_btn.configure(state=tk.NORMAL)
            self.reset_tr_btn.configure(state=tk.DISABLED)
            self.job_status_var.set(
                f"Çevriliyor: {done}/{total} ({pct:.1f}%) • {rate:.1f} satır/sn • Kalan: {eta} • Hata: {errors}"
            )
        elif status == "pausing":
            self.start_btn.configure(state=tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            self.reset_tr_btn.configure(state=tk.DISABLED)
            self.job_status_var.set("Duraklatılıyor (mevcut paket tamamlanıyor)...")
        elif status == "paused":
            self.start_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            self.reset_tr_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.job_status_var.set(f"Duraklatıldı: {done}/{total} tamamlandı. Kaldığınız yerden devam edebilirsiniz.")
        elif status == "completed":
            self.start_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            self.reset_tr_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            suffix = " • Otomatik QA + Yama uygulandı!" if job.get("auto_applied") else ""
            self.job_status_var.set(f"Tamamlandı: {done}/{total} satır işlendi (Hata: {errors}){suffix}")
        elif status == "failed":
            self.start_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            self.reset_tr_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.job_status_var.set(f"Hata: {job.get('last_error') or 'Bilinmeyen hata'}")
        else:
            self.start_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            self.reset_tr_btn.configure(state=tk.NORMAL if self.project else tk.DISABLED)
            self.job_status_var.set("Hazır — çeviri başlatmak için motor seçin ve Başlat'a tıklayın.")

        samples = job.get("recent_samples") or []
        if samples:
            lines = [f"EN: {_shorten(s['source'], 90)}\nTR: {_shorten(s['translated'], 90)}" for s in samples[-5:]]
            self.recent_text.configure(state=tk.NORMAL)
            self.recent_text.delete("1.0", tk.END)
            self.recent_text.insert("1.0", "\n\n".join(lines))
            self.recent_text.see(tk.END)
            self.recent_text.configure(state=tk.DISABLED)

    # ---- Button Handlers ----

    def _on_download_nmt_model(self) -> None:
        model_key = self.nmt_model_var.get() or "opus-en-tr"
        if self._nmt_download_btn:
            self._nmt_download_btn.configure(state=tk.DISABLED, text="İndiriliyor...")
        self.app.toast.show(f"{model_key} modeli HuggingFace'ten indiriliyor...", kind="info")

        def _done(_path: Path) -> None:
            if self._nmt_download_btn and self._nmt_download_btn.winfo_exists():
                self._nmt_download_btn.configure(state=tk.NORMAL, text="Modeli İndir")
            self.app.toast.show(f"{model_key} modeli başarıyla indirildi!", kind="ok")
            self.app.refresh_engine_status()

        def _err(exc: Exception) -> None:
            if self._nmt_download_btn and self._nmt_download_btn.winfo_exists():
                self._nmt_download_btn.configure(state=tk.NORMAL, text="Modeli İndir")
            self.app.toast.show(f"Model indirilemedi: {exc}", kind="err")

        self.app.bridge.run_blocking(ensure_model_downloaded, model_key, on_done=_done, on_error=_err)

    def _on_install_ollama(self) -> None:
        model_key = (self.ollama_model_var.get() or "qwen2.5:7b").strip()
        if self._ollama_install_btn:
            self._ollama_install_btn.configure(state=tk.DISABLED, text="Kurulum Açılıyor...")
        self.ollama_status_var.set("Kurulum terminali açıldı — şifre istenirse terminal penceresinden onaylayın...")
        self.app.toast.show("Ollama kurulum terminali açılıyor...", kind="info")

        def _done(res: dict) -> None:
            self._sync_ollama_buttons()
            self.app.refresh_engine_status()
            if res.get("installed"):
                self.app.toast.show("Ollama kuruldu! Şimdi AI modelini indirebilirsiniz.", kind="ok")
            else:
                self.app.toast.show("Kurulum penceresi kapandı; durum yenileniyor.", kind="info")

        def _err(exc: Exception) -> None:
            self._sync_ollama_buttons()
            self.ollama_status_var.set(f"Ollama kurulumu başlatılamadı: {exc}")
            self.app.toast.show(f"Kurulum hatası: {exc}", kind="err")

        self.app.bridge.run_blocking(launch_ollama_installer_terminal, model_key, on_done=_done, on_error=_err)

    def _on_start_ollama(self) -> None:
        base_url = self.ollama_url_var.get().strip() or "http://127.0.0.1:11434"
        if self._ollama_start_btn:
            self._ollama_start_btn.configure(state=tk.DISABLED, text="Başlatılıyor...")
        self.ollama_status_var.set("Ollama servisi başlatılıyor...")

        def _done(_res: dict) -> None:
            self.app.refresh_engine_status()
            self.app.toast.show("Ollama servisi başlatıldı!", kind="ok")

        def _err(exc: Exception) -> None:
            self._sync_ollama_buttons()
            self.ollama_status_var.set(f"Servis başlatılamadı: {exc}")
            self.app.toast.show(f"Ollama başlatılamadı: {exc}", kind="err")

        self.app.bridge.run_coro(start_ollama_service(base_url), on_done=_done, on_error=_err)

    def _on_pull_ollama_model(self) -> None:
        model_name = (self.ollama_model_var.get() or "qwen2.5:7b").strip()
        base_url = self.ollama_url_var.get().strip() or "http://127.0.0.1:11434"
        if self._ollama_pull_btn:
            self._ollama_pull_btn.configure(state=tk.DISABLED, text="İndiriliyor...")
        self.ollama_status_var.set(f"{model_name} indiriliyor...")
        self.app.toast.show(f"Ollama AI modeli indiriliyor: {model_name}", kind="info")

        def _on_prog(msg: str) -> None:
            try:
                self.app.root.after(0, lambda m=msg: self.ollama_status_var.set(m))
            except tk.TclError:
                pass

        def _done(_res: dict) -> None:
            self._sync_ollama_buttons()
            self.app.refresh_engine_status()
            self.app.toast.show(f"AI modeli hazır: {model_name}", kind="ok")

        def _err(exc: Exception) -> None:
            self._sync_ollama_buttons()
            self.ollama_status_var.set(f"Model indirilemedi: {exc}")
            self.app.toast.show(f"Model indirilemedi: {exc}", kind="err")

        self.app.bridge.run_coro(
            pull_ollama_model(model_name, base_url=base_url, progress_cb=_on_prog),
            on_done=_done,
            on_error=_err,
        )

    def _on_apply_recommended_engine(self) -> None:
        if not self.project:
            return
        report = self.project.get("report") or {}
        rec = report.get("recommended_engine") or {}
        eng = rec.get("engine") or "google"
        if eng == "local_nmt":
            model_key = rec.get("model") or "opus-en-tr"
            src_lang = rec.get("source_lang") or "eng_Latn"
            if model_key in NMT_MODELS:
                self.nmt_model_var.set(model_key)
            if src_lang in NLLB_SOURCE_LANGS:
                self.nmt_source_lang_var.set(src_lang)
            self.select_engine("local_nmt")
            self._sync_nmt_combo_selection()
            msg = f"Önerilen motor uygulandı: Lokal NMT ({model_key}, kaynak: {src_lang})."
            if rec.get("needs_download"):
                msg += " Lütfen 'Modeli İndir' butonuna tıklayın."
            self.app.toast.show(msg, kind="warn" if rec.get("needs_download") else "ok")
        else:
            self.google_source_lang_var.set("auto")
            self.select_engine("google")
            self.app.toast.show("Önerilen motor uygulandı: Google Translate (otomatik dil).", kind="ok")

    def _on_start_translation(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        self.app.save_current_settings()
        engine_name, engine_cfg = self.get_active_engine_spec()

        # İngilizce dışı kaynak dilde tl/english köprüsü yokken opus-en-tr kullanımını yakala
        report = self.project.get("report") or {}
        dlang = report.get("detected_language") or {}
        pkg = report.get("packaging") or {}
        if (
            engine_name == "local_nmt"
            and engine_cfg.get("model") == "opus-en-tr"
            and dlang.get("code")
            and dlang.get("code") not in ("eng_Latn", "tur_Latn")
            and not pkg.get("has_tl_english_bridge")
        ):
            ans = messagebox.askyesno(
                "Kaynak Dil / Model Uyumsuzluğu",
                f"Bu oyunun ana dili '{dlang.get('label', dlang.get('code'))}' olarak algılandı ve "
                "tl/english köprüsü yok.\n\n"
                "Seçili 'opus-en-tr' modeli sadece İngilizce -> Türkçe içindir.\n"
                "Çok dilli NLLB-200 veya Google Translate kullanmanız önerilir.\n\n"
                "Yine de opus-en-tr ile devam etmek istiyor musunuz?",
                parent=self.winfo_toplevel(),
            )
            if not ans:
                return
        workers = max(1, int(self.workers_var.get() or 6))
        batch_size = max(1, int(self.batch_size_var.get() or 20))
        auto_apply = bool(self.auto_apply_var.get())
        pid = int(self.project["id"])

        self.start_btn.configure(state=tk.DISABLED)
        self.job_status_var.set("Çeviri işi başlatılıyor...")

        async def _start() -> dict:
            job = await self.app.service.start_translation(
                pid,
                engine_name=engine_name,
                workers=workers,
                batch_size=batch_size,
                engine_config=engine_cfg,
                include_errors=True,
                auto_apply=auto_apply,
            )
            return job.to_dict()

        def _done(job_dict: dict) -> None:
            self.update_job_display(job_dict)
            if job_dict.get("status") == "running":
                self.app.start_job_polling(pid)
                self.app.toast.show("Çeviri başlatıldı.", kind="info")
            elif job_dict.get("status") == "completed":
                self.app.refresh_active_project()
                self.app.toast.show("Tüm satırlar zaten çevrilmiş.", kind="ok")

        def _err(exc: Exception) -> None:
            self.start_btn.configure(state=tk.NORMAL)
            self.app.toast.show(f"Çeviri başlatılamadı: {exc}", kind="err")

        self.app.bridge.run_coro(_start(), on_done=_done, on_error=_err)

    def _on_pause_translation(self) -> None:
        if not self.project:
            return
        pid = int(self.project["id"])
        job_dict = self.app.service.pause_job(pid)
        self.update_job_display(job_dict)
        self.app.toast.show("Duraklatma istendi...", kind="info")

    def _on_reset_translations(self) -> None:
        if not self.project:
            return
        pid = int(self.project["id"])
        job_status = self.app.service.get_job_status(pid).get("status")
        if job_status in ("running", "pausing"):
            self.app.toast.show("Önce devam eden çeviriyi duraklatın.", kind="warn")
            return

        stats = self.project.get("stats") or {}
        report = self.project.get("report") or {}
        game_dir = self.project["game_dir"]

        def _confirm(keep_reviewed: bool, clear_tm: bool, also_uninstall: bool) -> None:
            self.reset_tr_btn.configure(state=tk.DISABLED)

            def _work() -> dict[str, Any]:
                res = self.app.storage.reset_project_translations(
                    pid,
                    keep_reviewed=keep_reviewed,
                    clear_tm=clear_tm,
                )
                if also_uninstall:
                    res["uninstall"] = uninstall_patch(game_dir)
                return res

            def _done(res: dict[str, Any]) -> None:
                self.reset_tr_btn.configure(state=tk.NORMAL)
                self.app.refresh_active_project()
                msg = (
                    f"{res['reset_entries']} satır sıfırlandı "
                    f"(korunan onaylı: {res['kept_reviewed']}, temizlenen TM: {res['cleared_tm']})."
                )
                self.app.qa_tab.append_log(msg)
                self.app.toast.show(
                    f"{res['reset_entries']} satır sıfırlandı — yeni motorla baştan çevirebilirsiniz.",
                    kind="ok",
                )

            def _err(exc: Exception) -> None:
                self.reset_tr_btn.configure(state=tk.NORMAL)
                self.app.toast.show(f"Sıfırlama hatası: {exc}", kind="err")

            self.app.bridge.run_blocking(_work, on_done=_done, on_error=_err)

        ResetTranslationsDialog(
            self.app.root,
            project_name=self.project["name"],
            done_count=int(stats.get("done") or 0),
            patch_installed=bool(report.get("patch_installed")),
            palette=self.palette,
            on_confirm=_confirm,
        )

    def _on_quick_apply(self) -> None:
        self.app.qa_tab.apply_patch_action()

    def _on_quick_uninstall(self) -> None:
        self.app.qa_tab.uninstall_patch_action()

    def _on_quick_zip(self) -> None:
        self.app.qa_tab.export_zip_action()

    def _on_reextract(self) -> None:
        if not self.project:
            return
        pid = int(self.project["id"])
        game_dir = self.project["game_dir"]
        deep = bool(self.reextract_deep_var.get())
        self.quick_reextract_btn.configure(state=tk.DISABLED, text="Güncelleniyor...")
        self.app.toast.show(
            "Oyun sürümü derin taramayla güncelleniyor..."
            if deep
            else "Oyun sürümü yeniden taranıyor (mevcut çeviriler korunur)...",
            kind="info",
        )

        def _work() -> dict:
            extracted = extract_game_entries(game_dir, language="turkish", deep_scan=deep)
            self.app.storage.upsert_project(extracted["report"], extracted["method"])
            return self.app.storage.sync_entries(pid, extracted["entries"])

        def _done(sync: dict) -> None:
            self.quick_reextract_btn.configure(state=tk.NORMAL, text="Sürüm Güncelle")
            self.app.refresh_active_project()
            self.app.toast.show(
                f"Sürüm güncellendi: {sync['preserved']} korundu, {sync['added']} yeni, {sync['from_tm']} bellekten.",
                kind="ok",
            )

        def _err(exc: Exception) -> None:
            self.quick_reextract_btn.configure(state=tk.NORMAL, text="Sürüm Güncelle")
            self.app.toast.show(f"Güncelleme hatası: {exc}", kind="err")

        self.app.bridge.run_blocking(_work, on_done=_done, on_error=_err)


class LineEditorTab(ttk.Frame):
    """Aramalı, filtreli, sayfalanmış Satır Editörü sekmesi."""

    STATUS_FILTERS = [
        ("Tümü", "", False),
        ("Bekleyen", "pending", False),
        ("Çevrildi", "translated", False),
        ("Onaylandı", "reviewed", False),
        ("QA Hatalı", "", True),
    ]

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, style="Surface.TFrame", padding=(14, 12))
        self.app = app
        self.palette = app.palette
        self.project: Optional[dict] = None

        self.page = 1
        self.page_size = 50
        self.total_items = 0
        self._items_by_id: dict[int, dict] = {}
        self._selected_entry_id: Optional[int] = None
        self._search_after_id: Optional[str] = None

        self.search_var = tk.StringVar()
        self.file_var = tk.StringVar(value="Tüm Dosyalar")
        self.status_var = tk.StringVar(value="Tümü")
        self.page_info_var = tk.StringVar(value="Sayfa 1 / 1 (0 satır)")
        self.qa_msg_var = tk.StringVar(value="Düzenlemek için yukarıdan bir satır seçin.")

        self._build_ui()

    def _build_ui(self) -> None:
        p = self.palette

        # Filter bar (row 1: search + file + status)
        top_filters = ttk.Frame(self, style="Surface.TFrame")
        top_filters.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(top_filters, text="Ara:").pack(side=tk.LEFT, padx=(0, 6))
        self.search_entry = ttk.Entry(top_filters, textvariable=self.search_var, width=22)
        self.search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 12))
        self.search_var.trace_add("write", self._on_search_changed)

        ttk.Label(top_filters, text="Dosya:").pack(side=tk.LEFT, padx=(0, 6))
        self.file_combo = ttk.Combobox(top_filters, textvariable=self.file_var, state="readonly", width=22)
        self.file_combo.pack(side=tk.LEFT, padx=(0, 12))
        self.file_combo.bind("<<ComboboxSelected>>", lambda _e: self._reset_and_load())

        ttk.Label(top_filters, text="Durum:").pack(side=tk.LEFT, padx=(0, 6))
        self.status_combo = ttk.Combobox(
            top_filters,
            textvariable=self.status_var,
            state="readonly",
            width=14,
            values=[label for label, _, _ in self.STATUS_FILTERS],
        )
        self.status_combo.current(0)
        self.status_combo.pack(side=tk.LEFT)
        self.status_combo.bind("<<ComboboxSelected>>", lambda _e: self._reset_and_load())

        # Pagination bar (row 2)
        page_bar = ttk.Frame(self, style="Surface.TFrame")
        page_bar.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(page_bar, textvariable=self.page_info_var, style="Muted.TLabel").pack(side=tk.LEFT)
        self.next_btn = ttk.Button(page_bar, text="Sonraki ▶", command=self._next_page)
        self.next_btn.pack(side=tk.RIGHT)
        self.prev_btn = ttk.Button(page_bar, text="◀ Önceki", command=self._prev_page)
        self.prev_btn.pack(side=tk.RIGHT, padx=(0, 6))

        # Treeview
        tree_wrap = ttk.Frame(self, style="Surface.TFrame")
        tree_wrap.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        cols = ("loc", "speaker", "source", "translated", "status")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("loc", text="Konum")
        self.tree.heading("speaker", text="Konuşmacı")
        self.tree.heading("source", text="Orijinal")
        self.tree.heading("translated", text="Türkçe")
        self.tree.heading("status", text="Durum")

        self.tree.column("loc", width=140, minwidth=95, stretch=False)
        self.tree.column("speaker", width=100, minwidth=70, stretch=False)
        self.tree.column("source", width=260, minwidth=150, stretch=True)
        self.tree.column("translated", width=260, minwidth=150, stretch=True)
        self.tree.column("status", width=100, minwidth=75, stretch=False)

        configure_treeview_tags(self.tree, p)

        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", self._on_row_select)

        # Bottom edit pane
        edit_card = ttk.Frame(self, style="Card.TFrame", padding=12)
        edit_card.pack(fill=tk.X)

        panes = tk.Frame(edit_card, bg=p["card_bg"])
        panes.pack(fill=tk.X)
        panes.columnconfigure(0, weight=1)
        panes.columnconfigure(1, weight=1)

        # Source column
        src_col = tk.Frame(panes, bg=p["card_bg"])
        src_col.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(src_col, text="Orijinal Metin (Salt-Okunur)", style="CardMuted.TLabel").pack(anchor="w", pady=(0, 4))
        src_box = tk.Frame(src_col, bg=p["card_bg"])
        src_box.pack(fill=tk.BOTH, expand=True)
        self.source_text = tk.Text(
            src_box,
            height=5,
            wrap=tk.WORD,
            bg=p["view_bg"],
            fg=p.get("fg_readable", p["fg"]),
            font=p["fonts"]["base"],
            spacing1=3,
            spacing2=3,
            spacing3=4,
            relief="flat",
            padx=10,
            pady=8,
            state=tk.DISABLED,
        )
        src_vsb = ttk.Scrollbar(src_box, orient=tk.VERTICAL, command=self.source_text.yview)
        self.source_text.configure(yscrollcommand=src_vsb.set)
        self.source_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        src_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # Target column
        tr_col = tk.Frame(panes, bg=p["card_bg"])
        tr_col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        ttk.Label(tr_col, text="Türkçe Çeviri (Ctrl+Enter ile kaydet)", style="CardMuted.TLabel").pack(
            anchor="w", pady=(0, 4)
        )
        tr_box = tk.Frame(tr_col, bg=p["card_bg"])
        tr_box.pack(fill=tk.BOTH, expand=True)
        self.target_text = tk.Text(
            tr_box,
            height=5,
            wrap=tk.WORD,
            bg=p["view_bg"],
            fg=p["fg"],
            font=p["fonts"]["base"],
            spacing1=3,
            spacing2=3,
            spacing3=4,
            insertbackground=p["fg"],
            relief="flat",
            padx=10,
            pady=8,
        )
        tr_vsb = ttk.Scrollbar(tr_box, orient=tk.VERTICAL, command=self.target_text.yview)
        self.target_text.configure(yscrollcommand=tr_vsb.set)
        self.target_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tr_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.target_text.bind("<Control-Return>", self._on_save_shortcut)

        # Edit footer
        footer = tk.Frame(edit_card, bg=p["card_bg"])
        footer.pack(fill=tk.X, pady=(8, 0))

        self.qa_lbl = ttk.Label(footer, textvariable=self.qa_msg_var, style="CardMuted.TLabel")
        self.qa_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.retranslate_btn = ttk.Button(
            footer,
            text="Yeniden Çevir",
            command=self._on_retranslate,
            state=tk.DISABLED,
        )
        self.retranslate_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self.save_btn = ttk.Button(
            footer,
            text="Kaydet (Ctrl+Enter)",
            style="Accent.TButton",
            command=self._on_save,
            state=tk.DISABLED,
        )
        self.save_btn.pack(side=tk.RIGHT)

    def set_project(self, project: Optional[dict]) -> None:
        self.project = project
        self.page = 1
        self._selected_entry_id = None
        self.file_var.set("Tüm Dosyalar")
        self._clear_editor_pane()
        if not project:
            for iid in self.tree.get_children():
                self.tree.delete(iid)
            self.page_info_var.set("Sayfa 1 / 1 (0 satır)")
            return
        self.load_entries()

    def _on_search_changed(self, *_args: Any) -> None:
        if self._search_after_id is not None:
            try:
                self.after_cancel(self._search_after_id)
            except tk.TclError:
                pass
        self._search_after_id = self.after(250, self._reset_and_load)

    def _reset_and_load(self) -> None:
        self.page = 1
        self.load_entries()

    def _prev_page(self) -> None:
        if self.page > 1:
            self.page -= 1
            self.load_entries()

    def _next_page(self) -> None:
        max_page = max(1, (self.total_items + self.page_size - 1) // self.page_size)
        if self.page < max_page:
            self.page += 1
            self.load_entries()

    def load_entries(self) -> None:
        if not self.project:
            return
        pid = int(self.project["id"])
        file_rel = "" if self.file_var.get() in ("", "Tüm Dosyalar") else self.file_var.get()
        st_label = self.status_var.get()
        status_val, qa_only = "", False
        for lbl, sv, qo in self.STATUS_FILTERS:
            if lbl == st_label:
                status_val, qa_only = sv, qo
                break
        q = self.search_var.get().strip()

        data = self.app.storage.get_entries_paginated(
            pid,
            file_rel=file_rel,
            status=status_val,
            qa_only=qa_only,
            q=q,
            page=self.page,
            page_size=self.page_size,
        )

        files = ["Tüm Dosyalar"] + list(data.get("files") or [])
        self.file_combo.configure(values=files)
        if self.file_var.get() not in files:
            self.file_var.set("Tüm Dosyalar")

        self.total_items = int(data.get("total") or 0)
        max_page = max(1, (self.total_items + self.page_size - 1) // self.page_size)
        self.page_info_var.set(f"Sayfa {self.page} / {max_page} ({self.total_items} satır)")
        self.prev_btn.configure(state=tk.NORMAL if self.page > 1 else tk.DISABLED)
        self.next_btn.configure(state=tk.NORMAL if self.page < max_page else tk.DISABLED)

        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._items_by_id.clear()

        status_tr_map = {
            "pending": "Bekleyen",
            "translated": "Çevrildi",
            "reviewed": "Onaylandı",
            "error": "Hata",
        }

        for idx, item in enumerate(data.get("items") or []):
            eid = int(item["id"])
            self._items_by_id[eid] = item
            row_tag = "even" if idx % 2 == 0 else "odd"
            tags = [row_tag]
            if item.get("has_qa_error"):
                st_text = "QA Hatalı"
                tags.append("qa_error")
            else:
                st_text = status_tr_map.get(item.get("status", ""), item.get("status", ""))
                if item.get("status") == "reviewed":
                    tags.append("approved")
                elif item.get("status") == "error":
                    tags.append("err")
                elif item.get("status") == "pending":
                    tags.append("muted")

            loc = item.get("source_loc") or item.get("file_rel") or ""
            speaker = item.get("speaker") or "—"
            self.tree.insert(
                "",
                tk.END,
                iid=str(eid),
                values=(
                    _shorten(loc, 26),
                    _shorten(speaker, 16),
                    _shorten(item.get("source_text", ""), 65),
                    _shorten(item.get("translated_text", ""), 65),
                    st_text,
                ),
                tags=tuple(tags),
            )

        if self._selected_entry_id is not None and str(self._selected_entry_id) in self.tree.get_children():
            self.tree.selection_set(str(self._selected_entry_id))

    def _clear_editor_pane(self) -> None:
        self.source_text.configure(state=tk.NORMAL)
        self.source_text.delete("1.0", tk.END)
        self.source_text.configure(state=tk.DISABLED)
        self.target_text.delete("1.0", tk.END)
        self.qa_msg_var.set("Düzenlemek için yukarıdan bir satır seçin.")
        self.save_btn.configure(state=tk.DISABLED)
        self.retranslate_btn.configure(state=tk.DISABLED)

    def _on_row_select(self, _event: Any = None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        eid = int(sel[0])
        entry = self._items_by_id.get(eid)
        if not entry:
            return
        self._selected_entry_id = eid

        self.source_text.configure(state=tk.NORMAL)
        self.source_text.delete("1.0", tk.END)
        self.source_text.insert("1.0", entry.get("source_text", ""))
        self.source_text.configure(state=tk.DISABLED)

        self.target_text.delete("1.0", tk.END)
        self.target_text.insert("1.0", entry.get("translated_text", ""))

        self._update_qa_banner(entry.get("qa_issues") or [])
        self.save_btn.configure(state=tk.NORMAL)
        self.retranslate_btn.configure(state=tk.NORMAL)

    def _update_qa_banner(self, issues: list[dict]) -> None:
        if not issues:
            self.qa_msg_var.set("✓ QA denetimi temiz — etiketler ve değişkenler uyumlu.")
            self.qa_lbl.configure(style="Success.TLabel")
            return
        errs = [i["message"] for i in issues if i.get("severity") == "error"]
        warns = [i["message"] for i in issues if i.get("severity") != "error"]
        if errs:
            self.qa_msg_var.set("⚠ QA Hatası: " + " | ".join(errs[:2]))
            self.qa_lbl.configure(style="Danger.TLabel")
        else:
            self.qa_msg_var.set("Uyarı: " + " | ".join(warns[:2]))
            self.qa_lbl.configure(style="Warning.TLabel")

    def _on_save_shortcut(self, _event: Any = None) -> str:
        self._on_save()
        return "break"

    def _on_save(self) -> None:
        if self._selected_entry_id is None:
            return
        eid = self._selected_entry_id
        entry = self.app.storage.get_entry(eid)
        if not entry:
            return
        new_tr = self.target_text.get("1.0", "end-1c")
        check_src = (entry.get("translate_hint") or "").strip() or entry["source_text"]
        issues = validate_entry(check_src, new_tr)
        has_err = 1 if any(i["severity"] == "error" for i in issues) else 0
        self.app.storage.update_translations_batch(
            [(eid, new_tr, "reviewed", "manual", issues, has_err)],
            save_tm=True,
        )
        self._update_qa_banner(issues)
        self.load_entries()
        self.app.refresh_project_stats_only()
        self.app.toast.show("Satır kaydedildi (Onaylandı).", kind="ok")

    def _on_retranslate(self) -> None:
        if self._selected_entry_id is None or not self.project:
            return
        eid = self._selected_entry_id
        entry = self.app.storage.get_entry(eid)
        if not entry:
            return

        engine_name, engine_cfg = self.app.overview_tab.get_active_engine_spec()
        self.retranslate_btn.configure(state=tk.DISABLED, text="Çevriliyor...")

        async def _work() -> dict:
            engine = build_engine(engine_name, engine_cfg)
            glossary = self.app.storage.get_glossary(int(entry["project_id"]))
            check_src = (entry.get("translate_hint") or "").strip() or entry["source_text"]
            try:
                res_list = await engine.translate_batch(
                    [TranslationItem(id=eid, source_text=check_src, speaker=entry.get("speaker"))],
                    glossary=glossary,
                )
            finally:
                close_fn = getattr(engine, "close", None)
                if callable(close_fn):
                    await close_fn()
            res = res_list[0]
            if res.error and not res.translated_text:
                raise RuntimeError(res.error)
            issues = validate_entry(check_src, res.translated_text)
            has_err = 1 if any(i["severity"] == "error" for i in issues) else 0
            self.app.storage.update_translations_batch(
                [(eid, res.translated_text, "translated", engine_name, issues, has_err)],
                save_tm=True,
            )
            return self.app.storage.get_entry(eid)

        def _done(updated: dict) -> None:
            self.retranslate_btn.configure(state=tk.NORMAL, text="Yeniden Çevir")
            if updated:
                self.target_text.delete("1.0", tk.END)
                self.target_text.insert("1.0", updated.get("translated_text", ""))
                self._update_qa_banner(updated.get("qa_issues") or [])
            self.load_entries()
            self.app.refresh_project_stats_only()
            self.app.toast.show("Satır yeniden çevrildi.", kind="ok")

        def _err(exc: Exception) -> None:
            self.retranslate_btn.configure(state=tk.NORMAL, text="Yeniden Çevir")
            self.app.toast.show(f"Yeniden çeviri hatası: {exc}", kind="err")

        self.app.bridge.run_coro(_work(), on_done=_done, on_error=_err)


class GlossaryTab(ttk.Frame):
    """Proje Sözlüğü sekmesi (özel isim koruma / terim eşleme)."""

    MODE_LABELS = {
        "preserve": "Aynen Koru",
        "replace": "Hedefle Değiştir",
    }

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, style="Surface.TFrame", padding=(14, 12))
        self.app = app
        self.palette = app.palette
        self.project: Optional[dict] = None

        self.source_var = tk.StringVar()
        self.target_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="Aynen Koru")
        self.count_var = tk.StringVar(value="0 terim")

        self._build_ui()

    def _build_ui(self) -> None:
        p = self.palette

        # Add term bar
        add_card = ttk.Frame(self, style="Card.TFrame", padding=12)
        add_card.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(
            add_card,
            text="Karakter adları ve özel terimler çeviri sırasında otomatik korunur veya istediğiniz karşılıkla değiştirilir.",
            style="CardMuted.TLabel",
            wraplength=780,
        ).pack(anchor="w", pady=(0, 8))

        row = tk.Frame(add_card, bg=p["card_bg"])
        row.pack(fill=tk.X)

        ttk.Label(row, text="Kaynak:", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 4))
        self.source_entry = ttk.Entry(row, textvariable=self.source_var, width=18)
        self.source_entry.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(row, text="Hedef:", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 4))
        self.target_entry = ttk.Entry(row, textvariable=self.target_var, width=18)
        self.target_entry.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(row, text="Kural:", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 4))
        self.mode_combo = ttk.Combobox(
            row,
            textvariable=self.mode_var,
            state="readonly",
            width=14,
            values=["Aynen Koru", "Hedefle Değiştir"],
        )
        self.mode_combo.current(0)
        self.mode_combo.pack(side=tk.LEFT, padx=(0, 8))

        self.add_btn = ttk.Button(row, text="Ekle", style="Accent.TButton", command=self._on_add_term)
        self.add_btn.pack(side=tk.LEFT)

        # Treeview
        tree_wrap = ttk.Frame(self, style="Surface.TFrame")
        tree_wrap.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        cols = ("source", "target", "mode", "note")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("source", text="Kaynak Terim")
        self.tree.heading("target", text="Hedef Terim")
        self.tree.heading("mode", text="Kural")
        self.tree.heading("note", text="Not")

        self.tree.column("source", width=180, minwidth=110, stretch=True)
        self.tree.column("target", width=180, minwidth=110, stretch=True)
        self.tree.column("mode", width=160, minwidth=110, stretch=False)
        self.tree.column("note", width=260, minwidth=140, stretch=True)

        configure_treeview_tags(self.tree, p)
        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # Bottom bar
        bottom = ttk.Frame(self, style="Surface.TFrame")
        bottom.pack(fill=tk.X)

        ttk.Label(bottom, textvariable=self.count_var, style="Muted.TLabel").pack(side=tk.LEFT)
        self.del_btn = ttk.Button(
            bottom,
            text="Seçili Terimi Sil",
            style="Danger.TButton",
            command=self._on_delete_term,
        )
        self.del_btn.pack(side=tk.RIGHT)

    def set_project(self, project: Optional[dict]) -> None:
        self.project = project
        self.refresh()

    def refresh(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        if not self.project:
            self.count_var.set("0 terim")
            return
        terms = self.app.storage.get_glossary(int(self.project["id"]))
        self.count_var.set(f"{len(terms)} terim kayıtlı")
        for idx, t in enumerate(terms):
            tag = "even" if idx % 2 == 0 else "odd"
            self.tree.insert(
                "",
                tk.END,
                iid=str(t["id"]),
                values=(
                    t["source_term"],
                    t["target_term"],
                    self.MODE_LABELS.get(t["mode"], t["mode"]),
                    t.get("note") or "",
                ),
                tags=(tag,),
            )

    def _on_add_term(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        src = self.source_var.get().strip()
        if not src:
            self.app.toast.show("Kaynak terim boş olamaz.", kind="warn")
            return
        mode = "replace" if self.mode_var.get() == "Hedefle Değiştir" else "preserve"
        tgt = self.target_var.get().strip() or src
        self.app.storage.upsert_glossary_term(int(self.project["id"]), src, tgt, mode=mode, note="Kullanıcı")
        self.source_var.set("")
        self.target_var.set("")
        self.refresh()
        self.app.toast.show(f"Terim eklendi: {src}", kind="ok")

    def _on_delete_term(self) -> None:
        sel = self.tree.selection()
        if not sel:
            self.app.toast.show("Silmek için listeden bir terim seçin.", kind="warn")
            return
        term_id = int(sel[0])
        self.app.storage.delete_glossary_term(term_id)
        self.refresh()
        self.app.toast.show("Terim silindi.", kind="info")


class QaPatchTab(ttk.Frame):
    """QA Denetimi, Ren'Py Lint Doğrulama ve Yama Kurulum / ZIP Dışa Aktarım sekmesi."""

    FONT_MODES = [
        ("auto", "auto — Otomatik (Eksik glif varsa TR font göm)"),
        ("force", "force — Tüm oyun fontlarını seçili TR fontla değiştir"),
        ("off", "off — Font yaması uygulama"),
    ]

    def __init__(self, parent: tk.Misc, app: Any) -> None:
        super().__init__(parent, style="Surface.TFrame")
        self.app = app
        self.palette = app.palette
        self.project: Optional[dict] = None

        self.default_turkish_var = tk.BooleanVar(value=True)
        self.add_hotkey_var = tk.BooleanVar(value=True)
        self.runtime_hook_var = tk.BooleanVar(value=True)
        self.live_capture_var = tk.BooleanVar(value=False)
        self.font_fix_var = tk.StringVar(value="auto")
        self.font_path_var = tk.StringVar(value="")
        self.font_status_var = tk.StringVar(value="Font durumu: Proje seçilmedi.")
        self._font_choices: list[tuple[str, str]] = []

        self.kpi_checked_var = tk.StringVar(value="Denetlenen: —")
        self.kpi_errors_var = tk.StringVar(value="QA Hatası: —")
        self.kpi_warnings_var = tk.StringVar(value="Uyarı: —")
        self.kpi_fixed_var = tk.StringVar(value="Onarılan: —")

        self._build_scrollable_shell()
        self._build_ui()

    def _build_scrollable_shell(self) -> None:
        p = self.palette
        self._canvas = tk.Canvas(
            self,
            bg=p["window_bg"],
            highlightthickness=0,
            bd=0,
        )
        self._vsb = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)

        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.body = ttk.Frame(self._canvas, style="Surface.TFrame", padding=(14, 12))
        self._body_window = self._canvas.create_window((0, 0), window=self.body, anchor="nw")

        self.body.bind("<Configure>", self._on_body_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._canvas.bind("<Enter>", lambda _e: self._bind_mousewheel())
        self._canvas.bind("<Leave>", lambda _e: self._unbind_mousewheel())

    def _on_body_configure(self, _event: Any = None) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_canvas_configure(self, event: Any) -> None:
        self._canvas.itemconfigure(self._body_window, width=event.width)

    def _bind_mousewheel(self) -> None:
        self._canvas.bind_all("<Button-4>", self._on_mousewheel)
        self._canvas.bind_all("<Button-5>", self._on_mousewheel)
        self._canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _unbind_mousewheel(self) -> None:
        self._canvas.unbind_all("<Button-4>")
        self._canvas.unbind_all("<Button-5>")
        self._canvas.unbind_all("<MouseWheel>")

    def _on_mousewheel(self, event: Any) -> None:
        try:
            if event.num == 4:
                self._canvas.yview_scroll(-3, "units")
            elif event.num == 5:
                self._canvas.yview_scroll(3, "units")
            elif event.delta:
                self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        p = self.palette

        # QA Card
        qa_card = ttk.Frame(self.body, style="Card.TFrame", padding=12)
        qa_card.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(qa_card, text="Kalite Kontrol (QA) ve Ren'Py Doğrulama", style="CardHeading.TLabel").pack(
            anchor="w", pady=(0, 8)
        )

        qa_btns = tk.Frame(qa_card, bg=p["card_bg"])
        qa_btns.pack(fill=tk.X, pady=(0, 8))

        self.qa_btn = ttk.Button(qa_btns, text="QA Denetimi", command=lambda: self._run_qa(auto_fix=False))
        self.qa_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.qa_fix_btn = ttk.Button(
            qa_btns,
            text="Hataları Otomatik Onar",
            style="Accent.TButton",
            command=lambda: self._run_qa(auto_fix=True),
        )
        self.qa_fix_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.lint_btn = ttk.Button(qa_btns, text="Ren'Py Lint Doğrula", command=self._run_lint)
        self.lint_btn.pack(side=tk.LEFT)

        kpi_row = tk.Frame(qa_card, bg=p["card_bg"])
        kpi_row.pack(fill=tk.X)
        ttk.Label(kpi_row, textvariable=self.kpi_checked_var, style="Pill.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(kpi_row, textvariable=self.kpi_errors_var, style="DangerPill.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(kpi_row, textvariable=self.kpi_warnings_var, style="Pill.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(kpi_row, textvariable=self.kpi_fixed_var, style="SuccessPill.TLabel").pack(side=tk.LEFT)

        # Patch Options Card
        patch_card = ttk.Frame(self.body, style="Card.TFrame", padding=12)
        patch_card.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(patch_card, text="Güvenli Yama Kurulumu ve ZIP Paylaşımı", style="CardHeading.TLabel").pack(
            anchor="w", pady=(0, 8)
        )

        opts_row = tk.Frame(patch_card, bg=p["card_bg"])
        opts_row.pack(fill=tk.X, pady=(0, 6))

        ttk.Checkbutton(
            opts_row,
            text="Oyun varsayılan Türkçe açılsın",
            variable=self.default_turkish_var,
            style="Card.TCheckbutton",
        ).pack(side=tk.LEFT, padx=(0, 16))

        ttk.Checkbutton(
            opts_row,
            text="Alt+L canlı TR/EN geçişi",
            variable=self.add_hotkey_var,
            style="Card.TCheckbutton",
        ).pack(side=tk.LEFT)

        opts_row2 = tk.Frame(patch_card, bg=p["card_bg"])
        opts_row2.pack(fill=tk.X, pady=(0, 8))

        ttk.Checkbutton(
            opts_row2,
            text="Dinamik arayüz/bilgisayar runtime kancası",
            variable=self.runtime_hook_var,
            style="Card.TCheckbutton",
        ).pack(side=tk.LEFT, padx=(0, 16))

        ttk.Checkbutton(
            opts_row2,
            text="Canlı eksik yakalama (Alt+Shift+C)",
            variable=self.live_capture_var,
            style="Card.TCheckbutton",
        ).pack(side=tk.LEFT)

        # Türkçe Font Entegrasyonu (2 ferah satır)
        font_row1 = tk.Frame(patch_card, bg=p["card_bg"])
        font_row1.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(font_row1, text="Font yaması:", style="CardMuted.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        self.font_combo = ttk.Combobox(
            font_row1,
            state="readonly",
            width=44,
            values=[lbl for _, lbl in self.FONT_MODES],
        )
        self.font_combo.current(0)

        def _on_font_sel(_e: Any) -> None:
            idx = self.font_combo.current()
            if 0 <= idx < len(self.FONT_MODES):
                self.font_fix_var.set(self.FONT_MODES[idx][0])
                self.app.save_current_settings()

        self.font_combo.bind("<<ComboboxSelected>>", _on_font_sel)
        self.font_combo.pack(side=tk.LEFT)

        font_row2 = tk.Frame(patch_card, bg=p["card_bg"])
        font_row2.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(font_row2, text="Türkçe Font:", style="CardMuted.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        self.font_choice_combo = ttk.Combobox(font_row2, state="readonly", width=34)
        self._refresh_font_choices()
        self.font_choice_combo.bind("<<ComboboxSelected>>", self._on_font_choice_selected)
        self.font_choice_combo.pack(side=tk.LEFT, padx=(0, 10))

        self.pick_font_btn = ttk.Button(
            font_row2,
            text="Özel Font (.ttf/.otf)...",
            command=self._on_pick_custom_font,
        )
        self.pick_font_btn.pack(side=tk.LEFT)

        font_status_row = tk.Frame(patch_card, bg=p["card_bg"])
        font_status_row.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(
            font_status_row,
            textvariable=self.font_status_var,
            style="CardMuted.TLabel",
            wraplength=800,
        ).pack(anchor="w")

        patch_btns_row1 = tk.Frame(patch_card, bg=p["card_bg"])
        patch_btns_row1.pack(fill=tk.X, pady=(0, 6))

        self.apply_btn = ttk.Button(
            patch_btns_row1,
            text="Yamayı Oyuna Uygula",
            style="Success.TButton",
            command=self.apply_patch_action,
        )
        self.apply_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.zip_btn = ttk.Button(
            patch_btns_row1,
            text="ZIP Yama Kaydet...",
            style="Accent.TButton",
            command=self.export_zip_action,
        )
        self.zip_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.uninstall_btn = ttk.Button(
            patch_btns_row1,
            text="Yamayı Kaldır",
            style="Danger.TButton",
            command=self.uninstall_patch_action,
        )
        self.uninstall_btn.pack(side=tk.LEFT)

        patch_btns_row2 = tk.Frame(patch_card, bg=p["card_bg"])
        patch_btns_row2.pack(fill=tk.X)

        self.import_captured_btn = ttk.Button(
            patch_btns_row2,
            text="Yakalanan Metinleri İçe Aktar",
            command=self.import_captured_action,
        )
        self.import_captured_btn.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(
            patch_btns_row2,
            text="Canlı yakalama açıkken oyunda kaydedilen eksik arayüz metinlerini projeye aktarır.",
            style="CardMuted.TLabel",
            wraplength=540,
        ).pack(side=tk.LEFT)

        # Scrollable Log
        ttk.Label(self.body, text="İşlem ve Doğrulama Günlüğü", style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        log_wrap = ttk.Frame(self.body, style="Surface.TFrame")
        log_wrap.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(
            log_wrap,
            height=10,
            wrap=tk.WORD,
            bg=p["view_bg"],
            fg=p["fg"],
            font=p["fonts"]["mono"],
            spacing1=2,
            spacing2=2,
            relief="flat",
            padx=10,
            pady=8,
            state=tk.DISABLED,
        )
        vsb = ttk.Scrollbar(log_wrap, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=vsb.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

    def append_log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, f"[{ts}] {message}\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _refresh_font_choices(self) -> None:
        choices: list[tuple[str, str]] = [("", "Otomatik (Sistem Varsayılanı — DejaVuSans)")]
        for item in list_available_turkish_fonts():
            choices.append((item["path"], item["label"]))
        cur = self.font_path_var.get().strip()
        if cur and all(path != cur for path, _ in choices):
            choices.append((cur, f"Özel: {Path(cur).name}"))
        self._font_choices = choices
        self.font_choice_combo.configure(values=[lbl for _, lbl in choices])
        idx = next((i for i, (path, _) in enumerate(choices) if path == cur), 0)
        self.font_choice_combo.current(idx)

    def _on_font_choice_selected(self, _e: Any = None) -> None:
        idx = self.font_choice_combo.current()
        if 0 <= idx < len(self._font_choices):
            self.font_path_var.set(self._font_choices[idx][0])
            self.app.save_current_settings()

    def _on_pick_custom_font(self) -> None:
        initial = str(get_default_fonts_dir())

        def _pick() -> str:
            return pick_open_file_native(
                None,
                initial_dir=initial,
                filter_pattern="*.ttf *.otf *.ttc",
                title="Türkçe Destekli Font Seç (.ttf / .otf)",
            )

        def _done(chosen: str) -> None:
            if not chosen:
                return
            fp = Path(chosen)
            try:
                res = check_font_bytes(fp.read_bytes())
            except Exception as exc:
                self.app.toast.show(f"Font dosyası okunamadı: {exc}", kind="err")
                return
            if not res.get("supported"):
                miss = ", ".join(res.get("missing") or [])
                self.app.toast.show(
                    f"Seçilen font ({fp.name}) şu Türkçe karakterleri desteklemiyor: {miss}",
                    kind="warn",
                )
                return
            self.font_path_var.set(str(fp))
            self._refresh_font_choices()
            if self.font_fix_var.get() == "off":
                self.font_fix_var.set("auto")
                self.font_combo.current(0)
            self.app.save_current_settings()
            self.append_log(f"Özel Türkçe font seçildi ve doğrulandı: {fp}")
            self.app.toast.show(f"Türkçe font seçildi: {fp.name}", kind="ok")

        if not has_external_file_picker():
            chosen = pick_open_file_native(
                self.app.root,
                initial_dir=initial,
                filter_pattern="*.ttf *.otf *.ttc",
                title="Türkçe Destekli Font Seç (.ttf / .otf)",
            )
            _done(chosen)
            return

        self.app.bridge.run_blocking(_pick, on_done=_done)

    def export_settings(self) -> dict[str, Any]:
        return {
            "font_fix": self.font_fix_var.get() or "auto",
            "font_path": self.font_path_var.get().strip(),
            "runtime_ui_hook": bool(self.runtime_hook_var.get()),
            "live_capture": bool(self.live_capture_var.get()),
        }

    def load_settings(self, settings: dict[str, Any]) -> None:
        if not settings:
            return
        ff = settings.get("font_fix")
        if ff in ("auto", "force", "off"):
            self.font_fix_var.set(ff)
            idx = next((i for i, (m, _) in enumerate(self.FONT_MODES) if m == ff), 0)
            self.font_combo.current(idx)
        fp = settings.get("font_path") or ""
        if fp:
            self.font_path_var.set(fp)
        if "runtime_ui_hook" in settings:
            self.runtime_hook_var.set(bool(settings["runtime_ui_hook"]))
        if "live_capture" in settings:
            self.live_capture_var.set(bool(settings["live_capture"]))
        self._refresh_font_choices()

    def set_project(self, project: Optional[dict]) -> None:
        self.project = project
        if not project:
            self.kpi_checked_var.set("Denetlenen: —")
            self.kpi_errors_var.set("QA Hatası: —")
            self.kpi_warnings_var.set("Uyarı: —")
            self.kpi_fixed_var.set("Onarılan: —")
            self.font_status_var.set("Font durumu: Proje seçilmedi.")
            self.uninstall_btn.configure(state=tk.DISABLED)
            self.import_captured_btn.configure(text="Yakalanan Metinleri İçe Aktar", state=tk.DISABLED)
            return
        self.uninstall_btn.configure(state=tk.NORMAL)
        self.import_captured_btn.configure(state=tk.NORMAL)
        cap_cnt = get_captured_missed_count(project["game_dir"])
        self.import_captured_btn.configure(
            text=f"Yakalanan Metinleri İçe Aktar ({cap_cnt})" if cap_cnt > 0 else "Yakalanan Metinleri İçe Aktar"
        )
        stats = project.get("stats") or {}
        self.kpi_checked_var.set(f"Çevrilen: {stats.get('done', 0)}")
        self.kpi_errors_var.set(f"QA Hatası: {stats.get('qa_errors', 0)}")

        report = project.get("report") or {}
        fonts_rep = report.get("fonts") or {}
        if fonts_rep.get("needs_font_fix"):
            bad = [
                f"{Path(c['path']).name} (eksik: {','.join(c['missing'][:4])})"
                for c in (fonts_rep.get("checked") or [])
                if not c.get("supported")
            ]
            uniq_bad = list(dict.fromkeys(bad))
            self.font_status_var.set(
                f"⚠ Türkçe glif eksik: {'; '.join(uniq_bad[:2])} — Otomatik font yaması önerilir"
            )
        elif fonts_rep.get("checked"):
            self.font_status_var.set("✓ Mevcut oyun fontları Türkçe glifleri destekliyor.")
        else:
            self.font_status_var.set("Bilgi: Özel font taraması temiz (isteğe bağlı 'force' seçebilirsiniz).")

    def _run_qa(self, auto_fix: bool = False) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        pid = int(self.project["id"])
        self.qa_btn.configure(state=tk.DISABLED)
        self.qa_fix_btn.configure(state=tk.DISABLED)
        self.append_log("QA denetimi ve otomatik onarım başlatıldı..." if auto_fix else "QA denetimi başlatıldı...")

        def _done(res: dict) -> None:
            self.qa_btn.configure(state=tk.NORMAL)
            self.qa_fix_btn.configure(state=tk.NORMAL)
            self.kpi_checked_var.set(f"Denetlenen: {res['checked']}")
            self.kpi_errors_var.set(f"QA Hatası: {res['errors']}")
            self.kpi_warnings_var.set(f"Uyarı: {res['warnings']}")
            self.kpi_fixed_var.set(f"Onarılan: {res['fixed']}")
            self.append_log(
                f"QA tamamlandı — Denetlenen: {res['checked']}, Hata: {res['errors']}, "
                f"Uyarı: {res['warnings']}, Onarılan: {res['fixed']}."
            )
            self.app.refresh_active_project()
            self.app.toast.show(
                f"QA tamamlandı: {res['errors']} hata, {res['fixed']} onarıldı.",
                kind="ok" if res["errors"] == 0 else "warn",
            )

        def _err(exc: Exception) -> None:
            self.qa_btn.configure(state=tk.NORMAL)
            self.qa_fix_btn.configure(state=tk.NORMAL)
            self.append_log(f"QA hatası: {exc}")
            self.app.toast.show(f"QA hatası: {exc}", kind="err")

        self.app.bridge.run_coro(self.app.service.run_qa(pid, auto_fix=auto_fix), on_done=_done, on_error=_err)

    def _run_lint(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        game_dir = self.project["game_dir"]
        self.lint_btn.configure(state=tk.DISABLED, text="Doğrulanıyor...")
        self.append_log(f"Ren'Py lint doğrulaması başlatılıyor: {game_dir}")

        def _done(res: dict) -> None:
            self.lint_btn.configure(state=tk.NORMAL, text="Ren'Py Lint Doğrula")
            if not res.get("supported"):
                self.append_log(f"Lint desteklenmiyor: {res.get('reason')}")
                self.app.toast.show(res.get("reason", "Lint desteklenmiyor"), kind="warn")
                return
            errs = res.get("patch_errors") or []
            self.append_log(
                f"Lint dönüş kodu: {res.get('lint_returncode')} | Yama hatası sayısı: {len(errs)}"
            )
            if errs:
                for e in errs[:15]:
                    self.append_log(f"  HATA: {e}")
            if res.get("translate_count"):
                self.append_log("Çeviri sayımı:\n" + res["translate_count"])
            elif res.get("lint_excerpt"):
                self.append_log("Lint özeti:\n" + res["lint_excerpt"])
            self.app.toast.show(
                "Ren'Py lint temiz!" if not errs else f"Lint {len(errs)} yama hatası bildirdi.",
                kind="ok" if not errs else "err",
            )

        def _err(exc: Exception) -> None:
            self.lint_btn.configure(state=tk.NORMAL, text="Ren'Py Lint Doğrula")
            self.append_log(f"Lint hatası: {exc}")
            self.app.toast.show(f"Lint hatası: {exc}", kind="err")

        self.app.bridge.run_blocking(verify_with_renpy, game_dir, on_done=_done, on_error=_err)

    def apply_patch_action(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        pid = int(self.project["id"])
        default_tr = bool(self.default_turkish_var.get())
        font_fix = self.font_fix_var.get() or "auto"
        font_path = self.font_path_var.get().strip() or None
        hotkey = bool(self.add_hotkey_var.get())
        runtime_hook = bool(self.runtime_hook_var.get())
        live_capture = bool(self.live_capture_var.get())

        self.apply_btn.configure(state=tk.DISABLED, text="Uygulanıyor...")
        self.append_log(
            f"Yama uygulanıyor (varsayılan TR={default_tr}, font={font_fix}"
            f"{', seçili=' + Path(font_path).name if font_path else ''}, Alt+L={hotkey}, "
            f"runtime={runtime_hook}, capture={live_capture})..."
        )

        def _done(res: dict) -> None:
            self.apply_btn.configure(state=tk.NORMAL, text="Yamayı Oyuna Uygula")
            safety = res.get("safety_report") or {}
            reverted = int(safety.get("reverted_count") or 0)
            syntax_errs = res.get("offline_syntax_errors") or []
            font_msg = Path(res["font_file"]).name if res.get("font_override") and res.get("font_file") else ("Evet" if res.get("font_override") else "Hayır")
            replaced_cnt = len(res.get("replaced_fonts") or [])
            rt_msg = (
                f"{res.get('ui_map_exact_count', 0)} tam + {res.get('ui_map_template_count', 0)} şablon"
                if res.get("runtime_ui_hook")
                else "Kapalı"
            )
            self.append_log(
                f"Yama kuruldu: {res['files_written']} dosya yazıldı "
                f"(Font yaması: {font_msg}{f' [{replaced_cnt} eşleme]' if replaced_cnt else ''} | "
                f"Runtime UI kancası: {rt_msg} | "
                f"Güvenlik Kapısı geri alınan: {reverted} | Çevrimdışı sözdizimi hatası: {len(syntax_errs)})."
            )
            if reverted > 0:
                self.append_log(
                    f"  Güvenlik ayrıntısı: {safety.get('strftime_reverted', 0)} strftime, "
                    f"{safety.get('tag_var_reverted', 0)} etiket/değişken hatası çökme önlemek için orijinale alındı."
                )
            for se in syntax_errs[:10]:
                self.append_log(f"  Sözdizimi uyarısı ({se.get('file')}:{se.get('line')}): {se.get('message')}")
            self.app.refresh_active_project()
            if syntax_errs:
                self.app.toast.show(
                    f"Yama kuruldu ancak {len(syntax_errs)} çevrimdışı sözdizimi uyarısı var!",
                    kind="warn",
                )
            elif reverted > 0:
                self.app.toast.show(
                    f"Yama uygulandı ({res['files_written']} dosya; {reverted} tehlikeli satır korundu).",
                    kind="ok",
                )
            else:
                self.app.toast.show(f"Türkçe yama oyuna uygulandı ({res['files_written']} dosya)!", kind="ok")

        def _err(exc: Exception) -> None:
            self.apply_btn.configure(state=tk.NORMAL, text="Yamayı Oyuna Uygula")
            self.append_log(f"Yama uygulama hatası: {exc}")
            self.app.toast.show(f"Yama uygulanamadı: {exc}", kind="err")

        self.app.bridge.run_blocking(
            apply_patch,
            self.app.storage,
            pid,
            default_tr,
            font_fix,
            hotkey,
            font_path,
            runtime_hook,
            live_capture,
            on_done=_done,
            on_error=_err,
        )

    def export_zip_action(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        pid = int(self.project["id"])
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in self.project["name"]).strip("_")
        default_file = f"{safe_name or 'Oyun'}_TR_Yama.zip"
        default_dir = str(get_default_downloads_dir())

        default_tr = bool(self.default_turkish_var.get())
        font_fix = self.font_fix_var.get() or "auto"
        font_path = self.font_path_var.get().strip() or None
        hotkey = bool(self.add_hotkey_var.get())
        runtime_hook = bool(self.runtime_hook_var.get())

        def _do_export(chosen: str) -> Optional[Path]:
            if not chosen:
                return None
            return export_zip(
                self.app.storage,
                pid,
                output_path=chosen,
                default_turkish=default_tr,
                font_fix=font_fix,
                add_hotkey=hotkey,
                font_path=font_path,
                runtime_ui_hook=runtime_hook,
            )

        def _done(zip_path: Optional[Path]) -> None:
            if zip_path is None:
                return
            self.append_log(f"ZIP yama paketi oluşturuldu: {zip_path}")
            self.app.toast.show(f"ZIP kaydedildi: {zip_path.name}", kind="ok")

        def _err(exc: Exception) -> None:
            self.append_log(f"ZIP oluşturma hatası: {exc}")
            self.app.toast.show(f"ZIP oluşturulamadı: {exc}", kind="err")

        if not has_external_file_picker():
            chosen = pick_save_file_native(
                self.app.root,
                initial_dir=default_dir,
                default_name=default_file,
                filter_pattern="*.zip",
                title="ZIP Türkçe Yama Kaydet",
            )
            if chosen:
                self.app.bridge.run_blocking(_do_export, chosen, on_done=_done, on_error=_err)
            return

        def _pick_and_export() -> Optional[Path]:
            chosen = pick_save_file_native(
                None,
                initial_dir=default_dir,
                default_name=default_file,
                filter_pattern="*.zip",
                title="ZIP Türkçe Yama Kaydet",
            )
            return _do_export(chosen)

        self.app.bridge.run_blocking(_pick_and_export, on_done=_done, on_error=_err)

    def import_captured_action(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        pid = int(self.project["id"])
        self.import_captured_btn.configure(state=tk.DISABLED)
        self.append_log("Oyun içi Canlı Yakalama metinleri içe aktarılıyor...")

        def _done(res: dict) -> None:
            self.import_captured_btn.configure(state=tk.NORMAL)
            self.append_log(
                f"Yakalanan metinler aktarıldı: bulunan={res['found']}, yeni eklenen={res['added']}, "
                f"TM={res['from_tm']}, zaten mevcut={res['skipped_existing']}."
            )
            self.app.refresh_active_project()
            if res["added"] > 0 or res["from_tm"] > 0:
                self.app.toast.show(
                    f"{res['added']} yeni + {res['from_tm']} TM metni projeye eklendi!",
                    kind="ok",
                )
            else:
                self.app.toast.show("Eklenecek yeni yakalanmış metin bulunamadı.", kind="warn")

        def _err(exc: Exception) -> None:
            self.import_captured_btn.configure(state=tk.NORMAL)
            self.append_log(f"Yakalanan metin aktarma hatası: {exc}")
            self.app.toast.show(f"Aktarma hatası: {exc}", kind="err")

        self.app.bridge.run_blocking(
            import_captured_strings,
            self.app.storage,
            pid,
            clear_file=True,
            on_done=_done,
            on_error=_err,
        )

    def uninstall_patch_action(self) -> None:
        if not self.project:
            self.app.toast.show("Önce bir oyun projesi seçin.", kind="warn")
            return
        if not messagebox.askyesno(
            "Yamayı Kaldır",
            f"'{self.project['name']}' oyunundaki Türkçe yama dosyaları kaldırılsın mı?\n"
            "(Veritabanındaki çevirileriniz silinmez.)",
            parent=self.app.root,
        ):
            return
        game_dir = self.project["game_dir"]
        self.uninstall_btn.configure(state=tk.DISABLED)
        self.append_log(f"Yama kaldırılıyor: {game_dir}")

        def _done(res: dict) -> None:
            self.uninstall_btn.configure(state=tk.NORMAL)
            self.append_log(f"Yama kaldırıldı ({res['removed_files']} dosya silindi).")
            self.app.refresh_active_project()
            self.app.toast.show(f"Yama kaldırıldı ({res['removed_files']} dosya).", kind="ok")

        def _err(exc: Exception) -> None:
            self.uninstall_btn.configure(state=tk.NORMAL)
            self.append_log(f"Yama kaldırma hatası: {exc}")
            self.app.toast.show(f"Yama kaldırılamadı: {exc}", kind="err")

        self.app.bridge.run_blocking(uninstall_patch, game_dir, on_done=_done, on_error=_err)

    _uninstall_patch_action = uninstall_patch_action
