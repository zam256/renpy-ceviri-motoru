"""KDE Plasma Tkinter diyalog pencereleri (Yeni Oyun Ekle + Otomatik Tarama)."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable, Optional

from ..extractor import extract_game_entries
from ..paths import get_default_downloads_dir
from ..storage import Storage
from .kde_theme import configure_treeview_tags, has_external_file_picker, pick_directory_native


def scan_local_renpy_games() -> list[dict[str, str]]:
    """Yaygın kullanıcı klasörlerinde Ren'Py oyunlarını (derinlik <= 2) tarar."""
    candidates: list[dict[str, str]] = []
    home = Path.home()
    roots = [
        home / "İndirilenler",
        home / "Downloads",
        home / "Masaüstü",
        home / "Desktop",
        home / "Games",
        home / "Oyunlar",
        home / "Belgeler",
        home / "Documents",
    ]
    skip_names = {".git", ".venv", "node_modules", "__pycache__", "data"}
    seen: set[str] = set()

    def _scan(base: Path, depth: int) -> None:
        if depth > 2 or not base.is_dir():
            return
        try:
            children = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except (PermissionError, OSError):
            return
        for child in children:
            if not child.is_dir() or child.name.startswith(".") or child.name in skip_names:
                continue
            try:
                resolved = str(child.resolve())
            except OSError:
                continue
            if (child / "game").is_dir():
                if resolved not in seen:
                    seen.add(resolved)
                    candidates.append({"name": child.name, "path": resolved})
            elif depth < 2:
                _scan(child, depth + 1)

    for r in roots:
        _scan(r, 1)
    return candidates


class AddGameDialog(tk.Toplevel):
    """Yeni Ren'Py oyunu eklemek için modal KDE Plasma uyumlu pencere."""

    def __init__(
        self,
        parent: tk.Misc,
        storage: Storage,
        bridge: Any,
        palette: dict[str, Any],
        on_added: Optional[Callable[[dict, dict], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.parent = parent
        self.storage = storage
        self.bridge = bridge
        self.palette = palette
        self.on_added = on_added
        self._busy = False
        self._closed = False
        self.scanned_games: list[dict[str, str]] = []

        self.title("Yeni Ren'Py Oyunu Ekle")
        self.configure(bg=palette["window_bg"])
        self.geometry("860x650")
        self.minsize(720, 520)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.close)

        self.path_var = tk.StringVar()
        self.deep_scan_var = tk.BooleanVar(value=False)
        self.error_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Oyun klasörü seçin veya aşağıdan otomatik bulunan bir oyuna tıklayın.")

        self._build_ui()
        self._center_on_parent()

        try:
            self.grab_set()
        except tk.TclError:
            pass

        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<Return>", lambda _e: self.submit())

        self._start_scan()

    def _center_on_parent(self) -> None:
        try:
            self.update_idletasks()
            pw = self.parent.winfo_width()
            ph = self.parent.winfo_height()
            px = self.parent.winfo_rootx()
            py = self.parent.winfo_rooty()
            sw = max(1024, int(self.winfo_screenwidth() or 1280))
            sh = max(720, int(self.winfo_screenheight() or 800))
            mon_w = sw // 2 if (sw >= 2560 and sw / max(1, sh) >= 2.5) else sw
            w = min(mon_w - 60, max(860, int(self.winfo_reqwidth() or 0) + 28))
            h = min(sh - 80, max(650, int(self.winfo_reqheight() or 0) + 28))
            self.minsize(min(w, max(720, int(self.winfo_reqwidth() or 0) + 16)), min(h, max(520, int(self.winfo_reqheight() or 0) + 16)))
            if pw > 100 and ph > 100:
                x = px + max(0, (pw - w) // 2)
                y = py + max(0, (ph - h) // 2)
                self.geometry(f"{w}x{h}+{x}+{y}")
            else:
                self.geometry(f"{w}x{h}")
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        p = self.palette
        root_frame = ttk.Frame(self, style="Surface.TFrame", padding=16)
        root_frame.pack(fill=tk.BOTH, expand=True)

        # Header
        ttk.Label(root_frame, text="Yeni Ren'Py Oyunu Ekle", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            root_frame,
            text="Oyun klasörü salt-okunur taranır; orijinal oyun dosyalarına kesinlikle dokunulmaz.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 12))

        # Path selection card
        path_card = ttk.Frame(root_frame, style="Card.TFrame", padding=12)
        path_card.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(path_card, text="Oyun Ana Klasörü (içinde 'game/' dizini bulunan):", style="Card.TLabel").pack(
            anchor="w", pady=(0, 6)
        )

        # Use a tk.Frame matching card_bg to avoid nested solid borders
        entry_row = tk.Frame(path_card, bg=p["card_bg"])
        entry_row.pack(fill=tk.X)

        self.path_entry = ttk.Entry(entry_row, textvariable=self.path_var)
        self.path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        self.browse_btn = ttk.Button(
            entry_row,
            text="Klasör Seç...",
            command=self._on_browse,
        )
        self.browse_btn.pack(side=tk.RIGHT)

        # Error banner (hidden when empty)
        self.error_frame = tk.Frame(
            root_frame,
            bg=p["button_bg"],
            highlightbackground=p["negative"],
            highlightthickness=1,
        )
        self.error_label = tk.Label(
            self.error_frame,
            textvariable=self.error_var,
            bg=p["button_bg"],
            fg=p["negative"],
            font=(p.get("fonts") or {}).get("base") or (p.get("font_family", "Noto Sans"), p.get("font_size", 12)),
            justify=tk.LEFT,
            wraplength=780,
            padx=12,
            pady=8,
        )
        self.error_label.pack(fill=tk.X)

        # Auto-scanned games section
        self.scan_hdr = ttk.Frame(root_frame, style="Surface.TFrame")
        self.scan_hdr.pack(fill=tk.X, pady=(8, 4))
        ttk.Label(
            self.scan_hdr,
            text="Otomatik Bulunan Ren'Py Oyunları (tek tık: seç, çift tık: hemen ekle)",
            style="Heading.TLabel",
        ).pack(side=tk.LEFT)

        self.rescan_btn = ttk.Button(self.scan_hdr, text="Yeniden Tara", command=self._start_scan)
        self.rescan_btn.pack(side=tk.RIGHT)

        tree_wrap = ttk.Frame(root_frame, style="Surface.TFrame")
        tree_wrap.pack(fill=tk.BOTH, expand=True, pady=(4, 10))

        self.games_tree = ttk.Treeview(
            tree_wrap,
            columns=("name", "path"),
            show="headings",
            selectmode="browse",
            height=8,
        )
        self.games_tree.heading("name", text="Oyun Klasörü")
        self.games_tree.heading("path", text="Konum")
        self.games_tree.column("name", width=210, minwidth=140, stretch=False)
        self.games_tree.column("path", width=440, minwidth=220, stretch=True)
        configure_treeview_tags(self.games_tree, p)

        vsb = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.games_tree.yview)
        self.games_tree.configure(yscrollcommand=vsb.set)
        self.games_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.games_tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.games_tree.bind("<Double-1>", self._on_tree_double_click)

        # Deep scan option + Progress & status
        self.deep_scan_chk = ttk.Checkbutton(
            root_frame,
            text="Derin Tarama: Python gömülü bildirimler, tooltip ve renpy.say dizgelerini de çıkar (opsiyonel)",
            variable=self.deep_scan_var,
        )
        self.deep_scan_chk.pack(anchor="w", pady=(0, 8))

        self.progress = ttk.Progressbar(root_frame, mode="indeterminate")
        self.status_label = ttk.Label(root_frame, textvariable=self.status_var, style="Muted.TLabel")
        self.status_label.pack(anchor="w", pady=(0, 8))

        # Footer buttons
        btn_row = ttk.Frame(root_frame, style="Surface.TFrame")
        btn_row.pack(fill=tk.X)

        self.cancel_btn = ttk.Button(btn_row, text="İptal", command=self.close)
        self.cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self.add_btn = ttk.Button(
            btn_row,
            text="Oyunu Tara ve Ekle",
            style="Accent.TButton",
            command=self.submit,
        )
        self.add_btn.pack(side=tk.RIGHT)

    def _show_error(self, message: str) -> None:
        self.error_var.set(message)
        if message:
            if not self.error_frame.winfo_ismapped():
                self.error_frame.pack(fill=tk.X, pady=(0, 8), before=self.scan_hdr)
        else:
            if self.error_frame.winfo_ismapped():
                self.error_frame.pack_forget()

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for w in (self.path_entry, self.browse_btn, self.rescan_btn, self.deep_scan_chk, self.add_btn):
            try:
                w.configure(state=state)
            except tk.TclError:
                pass
        if status_text:
            self.status_var.set(status_text)
        if busy:
            if not self.progress.winfo_ismapped():
                self.progress.pack(fill=tk.X, pady=(0, 6), before=self.status_label)
            self.progress.start(12)
        else:
            self.progress.stop()
            if self.progress.winfo_ismapped():
                self.progress.pack_forget()

    def _start_scan(self) -> None:
        if self._closed:
            return
        self.status_var.set("Bilgisayardaki Ren'Py oyunları taranıyor...")

        def _done(games: list[dict[str, str]]) -> None:
            if self._closed or not self.winfo_exists():
                return
            self.scanned_games = games
            self._populate_games(games)
            if games:
                self.status_var.set(f"{len(games)} Ren'Py oyunu bulundu. Seçmek için tıklayın veya çift tıklayın.")
            else:
                self.status_var.set("Otomatik taramada oyun bulunamadı; 'Klasör Seç...' ile klasör seçebilirsiniz.")

        def _err(exc: Exception) -> None:
            if self._closed or not self.winfo_exists():
                return
            self.status_var.set(f"Tarama uyarısı: {exc}")

        self.bridge.run_blocking(scan_local_renpy_games, on_done=_done, on_error=_err)

    def _populate_games(self, games: list[dict[str, str]]) -> None:
        for iid in self.games_tree.get_children():
            self.games_tree.delete(iid)
        for idx, g in enumerate(games):
            tag = "even" if idx % 2 == 0 else "odd"
            self.games_tree.insert("", tk.END, values=(g["name"], g["path"]), tags=(tag,))

    def _on_tree_select(self, _event: Any = None) -> None:
        sel = self.games_tree.selection()
        if not sel:
            return
        vals = self.games_tree.item(sel[0], "values")
        if len(vals) >= 2:
            self.path_var.set(vals[1])
            self._show_error("")

    def _on_tree_double_click(self, _event: Any = None) -> None:
        self._on_tree_select()
        if self.path_var.get().strip():
            self.submit()

    def _on_browse(self) -> None:
        if self._busy:
            return
        initial = self.path_var.get().strip()
        if not initial:
            initial = str(get_default_downloads_dir())

        if not has_external_file_picker():
            chosen = pick_directory_native(self, initial, "Ren'Py Oyun Klasörü Seç")
            if chosen:
                self.path_var.set(chosen)
                self._show_error("")
            return

        self.browse_btn.configure(state=tk.DISABLED)

        def _done(chosen: str) -> None:
            if self._closed or not self.winfo_exists():
                return
            self.browse_btn.configure(state=tk.NORMAL)
            if chosen:
                self.path_var.set(chosen)
                self._show_error("")

        def _err(_exc: Exception) -> None:
            if self._closed or not self.winfo_exists():
                return
            self.browse_btn.configure(state=tk.NORMAL)

        self.bridge.run_blocking(
            pick_directory_native,
            None,
            initial,
            "Ren'Py Oyun Klasörü Seç",
            on_done=_done,
            on_error=_err,
        )

    def submit(self) -> None:
        if self._busy or self._closed:
            return
        raw_path = self.path_var.get().strip()
        if not raw_path:
            self._show_error("Lütfen bir Ren'Py oyun klasörü girin veya 'Klasör Seç...' butonunu kullanın.")
            return

        target = Path(raw_path).expanduser()
        if not target.is_dir():
            self._show_error(f"Klasör bulunamadı: {target}")
            return
        if not (target / "game").is_dir():
            self._show_error(
                f"Seçilen klasörde Ren'Py 'game/' alt dizini bulunamadı: {target}\n"
                "Lütfen oyunun ana klasörünü seçin."
            )
            return

        deep_scan = bool(self.deep_scan_var.get())
        self._show_error("")
        self._set_busy(True, "Oyun analiz ediliyor ve diyaloglar çıkarılıyor (orijinal oyuna dokunulmaz)...")

        def _extract_and_store() -> tuple[dict, dict]:
            extracted = extract_game_entries(str(target.resolve()), language="turkish", deep_scan=deep_scan)
            report = extracted["report"]
            pid = self.storage.upsert_project(report, extracted["method"])
            sync_info = self.storage.sync_entries(pid, extracted["entries"])
            self.storage.seed_glossary_from_characters(pid, report.get("characters", []))
            project = self.storage.get_project(pid)
            return project, sync_info

        def _done(result: tuple[dict, dict]) -> None:
            if self._closed or not self.winfo_exists():
                return
            self._set_busy(False)
            project, sync_info = result
            self.close()
            if self.on_added and project:
                self.on_added(project, sync_info)

        def _err(exc: Exception) -> None:
            if self._closed or not self.winfo_exists():
                return
            self._set_busy(False, "Çıkarma işlemi başarısız oldu.")
            self._show_error(f"Oyun eklenemedi: {exc}")

        self.bridge.run_blocking(_extract_and_store, on_done=_done, on_error=_err)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class ResetTranslationsDialog(tk.Toplevel):
    """Projedeki veritabanı çevirilerini temizleyip baştan çeviriye hazırlayan onay penceresi."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        project_name: str,
        done_count: int,
        patch_installed: bool,
        palette: dict[str, Any],
        on_confirm: Callable[[bool, bool, bool], None],
    ) -> None:
        super().__init__(parent)
        self.parent = parent
        self.palette = palette
        self.on_confirm = on_confirm

        self.clear_tm_var = tk.BooleanVar(value=True)
        self.keep_reviewed_var = tk.BooleanVar(value=False)
        self.uninstall_patch_var = tk.BooleanVar(value=False)

        self.title("Çevirileri Sıfırla (Baştan Çevir)")
        self.configure(bg=palette["window_bg"])
        self.geometry("640x440")
        self.minsize(560, 380)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        root_frame = ttk.Frame(self, style="Surface.TFrame", padding=16)
        root_frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(root_frame, text="Veritabanı Çevirilerini Temizle", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            root_frame,
            text=(
                f"'{project_name}' projesinde kayıtlı {done_count} çevrilmiş satır sıfırlanarak "
                "bekleyen ('pending') duruma getirilecek; oyun adı, karakterler ve sözlük korunacaktır."
            ),
            style="Muted.TLabel",
            wraplength=580,
        ).pack(anchor="w", pady=(4, 12))

        card = ttk.Frame(root_frame, style="Card.TFrame", padding=12)
        card.pack(fill=tk.X, pady=(0, 14))

        ttk.Checkbutton(
            card,
            text="Bu oyunun çeviri belleği (TM) önbelleğini de temizle (önerilen)",
            variable=self.clear_tm_var,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(0, 6))

        ttk.Checkbutton(
            card,
            text="Elle onayladığım satırları (reviewed) koru",
            variable=self.keep_reviewed_var,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(0, 6))

        chk_uninst = ttk.Checkbutton(
            card,
            text="Oyundaki kurulu Türkçe yamayı da kaldır",
            variable=self.uninstall_patch_var,
            style="Card.TCheckbutton",
        )
        if not patch_installed:
            chk_uninst.configure(state=tk.DISABLED)
        chk_uninst.pack(anchor="w")

        btn_row = ttk.Frame(root_frame, style="Surface.TFrame")
        btn_row.pack(fill=tk.X)

        ttk.Button(btn_row, text="İptal", command=self.destroy).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(
            btn_row,
            text="Evet, Çevirileri Sıfırla",
            style="Danger.TButton",
            command=self._submit,
        ).pack(side=tk.RIGHT)

        self._center_on_parent()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.bind("<Escape>", lambda _e: self.destroy())

    def _center_on_parent(self) -> None:
        try:
            self.update_idletasks()
            pw = self.parent.winfo_width()
            ph = self.parent.winfo_height()
            px = self.parent.winfo_rootx()
            py = self.parent.winfo_rooty()
            sw = max(1024, int(self.winfo_screenwidth() or 1280))
            sh = max(720, int(self.winfo_screenheight() or 800))
            mon_w = sw // 2 if (sw >= 2560 and sw / max(1, sh) >= 2.5) else sw
            w = min(mon_w - 60, max(640, int(self.winfo_reqwidth() or 0) + 28))
            h = min(sh - 80, max(440, int(self.winfo_reqheight() or 0) + 28))
            self.minsize(min(w, max(560, int(self.winfo_reqwidth() or 0) + 16)), min(h, max(380, int(self.winfo_reqheight() or 0) + 16)))
            if pw > 100 and ph > 100:
                self.geometry(f"{w}x{h}+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 2)}")
            else:
                self.geometry(f"{w}x{h}")
        except tk.TclError:
            pass

    def _submit(self) -> None:
        keep_rev = bool(self.keep_reviewed_var.get())
        clear_tm = bool(self.clear_tm_var.get())
        also_uninst = bool(self.uninstall_patch_var.get())
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        self.on_confirm(keep_rev, clear_tm, also_uninst)
