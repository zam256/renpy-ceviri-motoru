"""Ren'Py TR Studio — KDE Plasma yerel Tkinter masaüstü uygulaması."""

from __future__ import annotations

import asyncio
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable, Coroutine, Optional

from ..engines.local_nmt import check_local_nmt_status
from ..engines.ollama import check_ollama_status
from ..storage import Storage
from ..translator_service import TranslationService
from .dialogs import AddGameDialog
from .kde_theme import ToastManager, apply_kde_theme
from .tabs import GlossaryTab, LineEditorTab, OverviewTranslateTab, QaPatchTab


class AsyncBridge:
    """Tkinter ana döngüsünü dondurmadan asyncio ve bloklayan işleri arka plan thread'inde yürütür."""

    def __init__(self, root: tk.Misc) -> None:
        self._root = root
        self._closed = False
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._drain_after_id: Optional[str] = None
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="RenpyStudioAsyncLoop",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=5.0)
        self._schedule_drain()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        try:
            self.loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(self.loop)
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            except Exception:
                pass
            finally:
                try:
                    self.loop.close()
                except Exception:
                    pass

    def _schedule_drain(self) -> None:
        if self._closed:
            return
        try:
            if self._root.winfo_exists():
                self._drain_after_id = self._root.after(25, self._drain_queue)
        except (tk.TclError, RuntimeError):
            self._drain_after_id = None

    def _drain_queue(self) -> None:
        self._drain_after_id = None
        if self._closed:
            return
        self.drain_now()
        if not self._closed:
            self._schedule_drain()

    def drain_now(self) -> None:
        """Bekleyen tüm UI geri çağrılarını Tk ana thread'inde işler."""
        while not self._closed:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            self._safe_call(fn)

    def _marshal(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        self._queue.put(fn)

    def _safe_call(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        try:
            if self._root.winfo_exists():
                fn()
        except tk.TclError:
            pass

    def run_coro(
        self,
        coro: Coroutine[Any, Any, Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
    ) -> None:
        if self._closed or self.loop.is_closed():
            coro.close()
            return

        async def _runner() -> None:
            try:
                res = await coro
            except Exception as exc:
                if on_error:
                    self._marshal(lambda e=exc: on_error(e))
                return
            if on_done:
                self._marshal(lambda r=res: on_done(r))

        try:
            asyncio.run_coroutine_threadsafe(_runner(), self.loop)
        except RuntimeError:
            coro.close()

    def run_blocking(
        self,
        fn: Callable[..., Any],
        *args: Any,
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        **kwargs: Any,
    ) -> None:
        async def _coro() -> Any:
            return await asyncio.to_thread(fn, *args, **kwargs)

        self.run_coro(_coro(), on_done=on_done, on_error=on_error)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._drain_after_id is not None:
            try:
                self._root.after_cancel(self._drain_after_id)
            except (tk.TclError, RuntimeError):
                pass
            self._drain_after_id = None
        if not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except RuntimeError:
                pass
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)


class RenpyStudioApp:
    """KDE Plasma uyumlu yerel Ren'Py TR Studio masaüstü uygulaması."""

    WINDOW_TITLE = "Ren'Py TR Studio — Türkçe Yerelleştirme Motoru"
    SIDEBAR_WIDTH = 290

    def __init__(
        self,
        root: Optional[tk.Tk] = None,
        storage: Optional[Storage] = None,
        auto_check_engines: bool = True,
    ) -> None:
        self._owns_root = root is None
        self.root = root if root is not None else tk.Tk()
        self.storage = storage if storage is not None else Storage()
        self.service = TranslationService(self.storage)

        self._shutting_down = False
        self._poll_after_id: Optional[str] = None
        self._polling_project_id: Optional[int] = None
        self.active_project_id: Optional[int] = None
        self.projects: list[dict] = []
        self._project_row_widgets: dict[int, tk.Frame] = {}

        try:
            saved_cfg = self.storage.get_settings() or {}
        except Exception:
            saved_cfg = {}

        self.root.title(self.WINDOW_TITLE)
        self.palette = apply_kde_theme(self.root)
        self.toast = ToastManager(self.root, palette=self.palette)
        self.bridge = AsyncBridge(self.root)

        self.dock_nmt_var = tk.StringVar(value="● Lokal GPU NMT: Kontrol ediliyor...")
        self.dock_google_var = tk.StringVar(value="● Google Ücretsiz: Hazır")
        self.dock_ollama_var = tk.StringVar(value="○ Ollama: Kontrol ediliyor...")

        self.header_title_var = tk.StringVar(value="Proje Seçilmedi")
        self.header_path_var = tk.StringVar(value="Yeni bir Ren'Py oyunu ekleyin veya soldan seçin")

        self._build_layout()
        self.root.protocol("WM_DELETE_WINDOW", self.shutdown)

        # Load persisted settings
        if saved_cfg:
            try:
                self.overview_tab.load_settings(saved_cfg)
                self.qa_tab.load_settings(saved_cfg)
            except Exception:
                pass

        # Load projects & engine status
        self.refresh_projects()
        self._apply_initial_geometry(saved_cfg)
        if auto_check_engines:
            self.refresh_engine_status()

    def _compute_screen_bounds(self) -> tuple[int, int, int, int]:
        sw = max(1024, int(self.root.winfo_screenwidth() or 1280))
        sh = max(720, int(self.root.winfo_screenheight() or 800))
        # Çift yatay monitör kurulumlarında (örn. 3840x1080) tek monitör genişliğini baz al
        mon_w = sw // 2 if (sw >= 2560 and sw / max(1, sh) >= 2.5) else sw
        max_w = max(1160, mon_w - 40)
        max_h = max(720, sh - 76)
        return mon_w, sh, max_w, max_h

    def _measure_required_window_size(self) -> tuple[int, int]:
        self.root.update_idletasks()
        req_w = int(self.root.winfo_reqwidth() or 0)
        req_h = int(self.root.winfo_reqheight() or 0)
        for tab in (self.overview_tab, self.editor_tab, self.glossary_tab, self.qa_tab):
            tab_req_w = int(tab.winfo_reqwidth() or 0) + self.SIDEBAR_WIDTH + 28
            tab_req_h = int(tab.winfo_reqheight() or 0) + 120
            req_w = max(req_w, tab_req_w)
            req_h = max(req_h, tab_req_h)
        return req_w, req_h

    def _apply_initial_geometry(self, saved_cfg: dict[str, Any]) -> None:
        mon_w, sh, max_w, max_h = self._compute_screen_bounds()
        def_w = min(1620, max(1280, int(round(mon_w * 0.85))))
        def_h = min(960, max(780, int(round(sh * 0.88))))

        saved_w = saved_cfg.get("ui_window_width")
        saved_h = saved_cfg.get("ui_window_height")
        target_w = int(saved_w) if isinstance(saved_w, (int, float)) and saved_w >= 960 else def_w
        target_h = int(saved_h) if isinstance(saved_h, (int, float)) and saved_h >= 640 else def_h

        req_w, req_h = self._measure_required_window_size()
        target_w = min(max_w, max(target_w, req_w))
        target_h = min(max_h, max(target_h, req_h))

        min_w = min(max_w, max(1140, req_w))
        min_h = min(max_h, max(720, min(req_h, 820)))
        self.root.minsize(min_w, min_h)

        x = max(0, (mon_w - target_w) // 2)
        y = max(0, (sh - target_h) // 2)
        self.root.geometry(f"{target_w}x{target_h}+{x}+{y}")

    # ---- Layout Construction ----

    def _build_layout(self) -> None:
        p = self.palette

        outer = ttk.Frame(self.root, style="Surface.TFrame")
        outer.pack(fill=tk.BOTH, expand=True)

        # Left Sidebar (fixed 275px)
        self.sidebar = ttk.Frame(outer, style="Sidebar.TFrame", width=self.SIDEBAR_WIDTH)
        self.sidebar.pack(side=tk.LEFT, fill=tk.Y)
        self.sidebar.pack_propagate(False)

        self._build_sidebar()

        # Subtle vertical divider
        tk.Frame(outer, bg=p["border"], width=1).pack(side=tk.LEFT, fill=tk.Y)

        # Right Main Area
        main = ttk.Frame(outer, style="Surface.TFrame")
        main.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._build_main_area(main)

    def _build_sidebar(self) -> None:
        p = self.palette

        # Brand header
        hdr = tk.Frame(self.sidebar, bg=p["sidebar_bg"], padx=14, pady=14)
        hdr.pack(fill=tk.X)

        ttk.Label(hdr, text="Ren'Py TR Studio", style="SidebarTitle.TLabel").pack(anchor="w")
        ttk.Label(hdr, text="Türkçe Yerelleştirme Motoru", style="SidebarMuted.TLabel").pack(
            anchor="w", pady=(2, 0)
        )

        # Add Game Button
        btn_wrap = tk.Frame(self.sidebar, bg=p["sidebar_bg"], padx=12, pady=4)
        btn_wrap.pack(fill=tk.X)

        self.add_game_btn = ttk.Button(
            btn_wrap,
            text="+ Yeni Oyun Ekle",
            style="Accent.TButton",
            command=self.open_add_dialog,
        )
        self.add_game_btn.pack(fill=tk.X)

        # Projects section label
        proj_hdr = tk.Frame(self.sidebar, bg=p["sidebar_bg"], padx=14)
        proj_hdr.pack(fill=tk.X, pady=(12, 4))
        ttk.Label(proj_hdr, text="OYUN PROJELERİ", style="SidebarMuted.TLabel").pack(side=tk.LEFT)

        # Scrollable Project List
        list_wrap = tk.Frame(self.sidebar, bg=p["sidebar_bg"])
        list_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        self._proj_canvas = tk.Canvas(
            list_wrap,
            bg=p["sidebar_bg"],
            highlightthickness=0,
            bd=0,
        )
        proj_vsb = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL, command=self._proj_canvas.yview)
        self._proj_canvas.configure(yscrollcommand=proj_vsb.set)
        self._proj_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        proj_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.project_list_frame = tk.Frame(self._proj_canvas, bg=p["sidebar_bg"])
        self._proj_window = self._proj_canvas.create_window(
            (0, 0), window=self.project_list_frame, anchor="nw"
        )
        self.project_list_frame.bind(
            "<Configure>",
            lambda _e: self._proj_canvas.configure(scrollregion=self._proj_canvas.bbox("all")),
        )
        self._proj_canvas.bind(
            "<Configure>",
            lambda e: self._proj_canvas.itemconfigure(self._proj_window, width=e.width),
        )

        # Bottom Motor Durumu Dock
        tk.Frame(self.sidebar, bg=p["border"], height=1).pack(fill=tk.X)
        dock = tk.Frame(self.sidebar, bg=p["sidebar_bg"], padx=12, pady=10)
        dock.pack(fill=tk.X, side=tk.BOTTOM)

        dock_hdr = tk.Frame(dock, bg=p["sidebar_bg"])
        dock_hdr.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(dock_hdr, text="MOTOR DURUMU", style="SidebarMuted.TLabel").pack(side=tk.LEFT)

        refresh_lbl = tk.Label(
            dock_hdr,
            text="↻",
            bg=p["sidebar_bg"],
            fg=p["accent"],
            font=p["fonts"]["bold"],
            cursor="hand2",
        )
        refresh_lbl.pack(side=tk.RIGHT)
        refresh_lbl.bind("<Button-1>", lambda _e: self.refresh_engine_status())

        self.dock_nmt_lbl = tk.Label(
            dock,
            textvariable=self.dock_nmt_var,
            bg=p["sidebar_bg"],
            fg=p["fg_muted"],
            font=p["fonts"]["small"],
            anchor="w",
        )
        self.dock_nmt_lbl.pack(fill=tk.X, pady=2)

        self.dock_google_lbl = tk.Label(
            dock,
            textvariable=self.dock_google_var,
            bg=p["sidebar_bg"],
            fg=p["positive"],
            font=p["fonts"]["small"],
            anchor="w",
        )
        self.dock_google_lbl.pack(fill=tk.X, pady=2)

        self.dock_ollama_lbl = tk.Label(
            dock,
            textvariable=self.dock_ollama_var,
            bg=p["sidebar_bg"],
            fg=p["fg_muted"],
            font=p["fonts"]["small"],
            anchor="w",
        )
        self.dock_ollama_lbl.pack(fill=tk.X, pady=2)

    def _build_main_area(self, parent: ttk.Frame) -> None:
        p = self.palette

        # Active project top header bar
        top_bar = ttk.Frame(parent, style="Header.TFrame", padding=(16, 10))
        top_bar.pack(fill=tk.X)

        title_col = tk.Frame(top_bar, bg=p["header_bg"])
        title_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            title_col,
            textvariable=self.header_title_var,
            bg=p["header_bg"],
            fg=p["fg"],
            font=p["fonts"]["heading"],
            anchor="w",
        ).pack(fill=tk.X)
        tk.Label(
            title_col,
            textvariable=self.header_path_var,
            bg=p["header_bg"],
            fg=p["fg_muted"],
            font=p["fonts"]["small"],
            anchor="w",
        ).pack(fill=tk.X)

        ttk.Button(top_bar, text="↻ Yenile", command=self.refresh_active_project).pack(side=tk.RIGHT)

        tk.Frame(parent, bg=p["border"], height=1).pack(fill=tk.X)

        # Notebook with 4 tabs
        self.notebook = ttk.Notebook(parent)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=0, pady=0)

        self.overview_tab = OverviewTranslateTab(self.notebook, self)
        self.editor_tab = LineEditorTab(self.notebook, self)
        self.glossary_tab = GlossaryTab(self.notebook, self)
        self.qa_tab = QaPatchTab(self.notebook, self)

        self.notebook.add(self.overview_tab, text="Genel Bakış & Çeviri")
        self.notebook.add(self.editor_tab, text="Satır Editörü")
        self.notebook.add(self.glossary_tab, text="Sözlük")
        self.notebook.add(self.qa_tab, text="QA & Yama")

        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    # ---- Project List Management ----

    def refresh_projects(self, select_id: Optional[int] = None) -> None:
        self.projects = self.storage.list_projects()
        self._render_project_list()

        if select_id is not None:
            self.select_project(select_id)
        elif self.active_project_id is not None and any(p["id"] == self.active_project_id for p in self.projects):
            self.select_project(self.active_project_id)
        elif self.projects:
            self.select_project(self.projects[0]["id"])
        else:
            self.select_project(None)

    def _render_project_list(self) -> None:
        p = self.palette
        for child in self.project_list_frame.winfo_children():
            child.destroy()
        self._project_row_widgets.clear()

        if not self.projects:
            tk.Label(
                self.project_list_frame,
                text="Henüz oyun eklenmedi.\nYukarıdaki '+ Yeni Oyun Ekle'\nbutonuna tıklayın.",
                bg=p["sidebar_bg"],
                fg=p["fg_muted"],
                justify=tk.LEFT,
                padx=10,
                pady=14,
            ).pack(fill=tk.X)
            return

        for proj in self.projects:
            pid = int(proj["id"])
            active = pid == self.active_project_id
            bg = p["accent_alt"] if active else p["sidebar_bg"]
            border = p["accent"] if active else p["sidebar_bg"]

            stats = proj.get("stats") or {}
            total = int(stats.get("total") or 0)
            done = int(stats.get("done") or 0)
            pct = int(round((done / total * 100.0))) if total > 0 else 0

            row = tk.Frame(
                self.project_list_frame,
                bg=bg,
                highlightbackground=border,
                highlightthickness=1,
                padx=8,
                pady=6,
                cursor="hand2",
            )
            row.pack(fill=tk.X, pady=2, padx=2)
            self._project_row_widgets[pid] = row

            top_line = tk.Frame(row, bg=bg)
            top_line.pack(fill=tk.X)

            name_lbl = tk.Label(
                top_line,
                text=proj["name"],
                bg=bg,
                fg=p["fg"],
                font=p["fonts"]["bold" if active else "base"],
                anchor="w",
            )
            name_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

            del_lbl = tk.Label(
                top_line,
                text="✕",
                bg=bg,
                fg=p["fg_muted"],
                font=p["fonts"]["small"],
                padx=4,
                cursor="hand2",
            )
            del_lbl.pack(side=tk.RIGHT)
            del_lbl.bind("<Button-1>", lambda _e, proj_id=pid, nm=proj["name"]: self._confirm_delete_project(proj_id, nm))

            sub_text = f"Ren'Py {proj.get('renpy_version') or '?'}  •  %{pct}"
            sub_lbl = tk.Label(
                row,
                text=sub_text,
                bg=bg,
                fg=p["fg"] if active else p["fg_muted"],
                font=p["fonts"]["small"],
                anchor="w",
            )
            sub_lbl.pack(fill=tk.X, pady=(2, 0))

            for w in (row, top_line, name_lbl, sub_lbl):
                w.bind("<Button-1>", lambda _e, proj_id=pid: self.select_project(proj_id))
                w.bind("<Button-3>", lambda e, proj_id=pid, nm=proj["name"]: self._show_project_menu(e, proj_id, nm))

    def _show_project_menu(self, event: tk.Event, project_id: int, name: str) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Projeyi Aç", command=lambda: self.select_project(project_id))
        menu.add_separator()
        menu.add_command(
            label="Listeden Kaldır",
            command=lambda: self._confirm_delete_project(project_id, name),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _confirm_delete_project(self, project_id: int, name: str) -> None:
        if not messagebox.askyesno(
            "Projeyi Listeden Kaldır",
            f"'{name}' projesi listeden ve veritabanından kaldırılsın mı?\n"
            "(Oyun klasöründeki dosyalara dokunulmaz.)",
            parent=self.root,
        ):
            return
        self.service.pause_job(project_id)
        self.storage.delete_project(project_id)
        if self.active_project_id == project_id:
            self.active_project_id = None
        self.refresh_projects()
        self.toast.show(f"Proje kaldırıldı: {name}", kind="info")

    def select_project(self, project_id: Optional[int]) -> None:
        self.active_project_id = project_id
        proj = self.storage.get_project(project_id) if project_id is not None else None

        if proj:
            ver = f" v{proj['version']}" if proj.get("version") else ""
            self.header_title_var.set(f"{proj['name']}{ver}")
            self.header_path_var.set(proj["game_dir"])
        else:
            self.header_title_var.set("Proje Seçilmedi")
            self.header_path_var.set("Yeni bir Ren'Py oyunu ekleyin veya soldan seçin")

        self._render_project_list()
        self.overview_tab.set_project(proj)
        self.editor_tab.set_project(proj)
        self.glossary_tab.set_project(proj)
        self.qa_tab.set_project(proj)

        if proj:
            job = self.service.get_job_status(proj["id"])
            if job.get("status") in ("running", "pausing"):
                self.start_job_polling(proj["id"])

    def refresh_active_project(self) -> None:
        if self.active_project_id is None:
            self.refresh_projects()
            return
        self.projects = self.storage.list_projects()
        self.select_project(self.active_project_id)

    def refresh_project_stats_only(self) -> None:
        if self.active_project_id is None:
            return
        self.projects = self.storage.list_projects()
        self._render_project_list()
        proj = self.storage.get_project(self.active_project_id)
        self.overview_tab.set_project(proj)
        self.qa_tab.set_project(proj)

    def _on_tab_changed(self, _event: Any = None) -> None:
        if self.active_project_id is None:
            return
        try:
            idx = self.notebook.index(self.notebook.select())
        except tk.TclError:
            return
        if idx == 1:
            self.editor_tab.load_entries()
        elif idx == 2:
            self.glossary_tab.refresh()

    # ---- Dialogs & Helpers ----

    def open_add_dialog(self) -> AddGameDialog:
        def _on_added(project: dict, sync_info: dict) -> None:
            self.refresh_projects(select_id=project["id"])
            self.toast.show(
                f"'{project['name']}' eklendi ({sync_info['total']} satır çıkarıldı).",
                kind="ok",
            )

        return AddGameDialog(
            self.root,
            storage=self.storage,
            bridge=self.bridge,
            palette=self.palette,
            on_added=_on_added,
        )

    def select_engine(self, mode: str) -> None:
        self.overview_tab.select_engine(mode)

    def save_current_settings(self) -> None:
        try:
            merged = dict(self.overview_tab.export_settings())
            merged.update(self.qa_tab.export_settings())
            try:
                if self.root.winfo_exists():
                    w = int(self.root.winfo_width() or 0)
                    h = int(self.root.winfo_height() or 0)
                    if w >= 960 and h >= 640:
                        merged["ui_window_width"] = w
                        merged["ui_window_height"] = h
            except tk.TclError:
                pass
            self.storage.save_settings(merged)
        except Exception:
            pass

    # ---- Engine Status & Job Polling ----

    def refresh_engine_status(self) -> None:
        ollama_url = self.overview_tab.ollama_url_var.get().strip() or "http://127.0.0.1:11434"

        async def _check() -> dict[str, Any]:
            nmt_res = await asyncio.to_thread(check_local_nmt_status)
            ollama_res = await check_ollama_status(ollama_url)
            return {
                "local_nmt": nmt_res,
                "ollama": ollama_res,
                "google": {"ready": True},
            }

        def _done(status: dict[str, Any]) -> None:
            if self._shutting_down:
                return
            p = self.palette
            nmt = status["local_nmt"]
            if nmt.get("available") and nmt.get("cuda_devices", 0) > 0:
                self.dock_nmt_var.set("● Lokal GPU NMT: Hazır (CUDA)")
                self.dock_nmt_lbl.configure(fg=p["positive"])
            elif nmt.get("available"):
                self.dock_nmt_var.set("● Lokal NMT: Hazır (CPU)")
                self.dock_nmt_lbl.configure(fg=p["warning"])
            else:
                self.dock_nmt_var.set("○ Lokal NMT: Kullanılamıyor")
                self.dock_nmt_lbl.configure(fg=p["fg_muted"])

            self.dock_google_var.set("● Google Ücretsiz: Hazır")
            self.dock_google_lbl.configure(fg=p["positive"])

            ol = status["ollama"]
            if ol.get("running"):
                cnt = len(ol.get("models") or [])
                self.dock_ollama_var.set(f"● Ollama: Aktif ({cnt} model)")
                self.dock_ollama_lbl.configure(fg=p["positive"])
            elif ol.get("installed"):
                self.dock_ollama_var.set("○ Ollama: Servis kapalı")
                self.dock_ollama_lbl.configure(fg=p["warning"])
            else:
                self.dock_ollama_var.set("○ Ollama: Kurulu değil")
                self.dock_ollama_lbl.configure(fg=p["fg_muted"])

            self.overview_tab.update_engine_status(status)

        def _err(_exc: Exception) -> None:
            pass

        self.bridge.run_coro(_check(), on_done=_done, on_error=_err)

    def start_job_polling(self, project_id: int) -> None:
        self._polling_project_id = project_id
        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None
        self._poll_job_tick()

    def _poll_job_tick(self) -> None:
        if self._shutting_down or self._polling_project_id is None:
            return
        pid = self._polling_project_id
        job = self.service.get_job_status(pid)

        if self.active_project_id == pid:
            self.overview_tab.update_job_display(job)
            proj = self.storage.get_project(pid)
            if proj:
                stats = proj.get("stats") or {}
                total = int(stats.get("total") or 0)
                done = int(stats.get("done") or 0)
                pct = (done / total * 100.0) if total > 0 else 0.0
                self.overview_tab.progress_ring.set_progress(pct, f"{done}/{total}")
                self.overview_tab.stats_pill.configure(
                    text=f"Toplam: {total} • Çevrilen: {done} • Bekleyen: {stats.get('pending', 0)} • QA Hata: {stats.get('qa_errors', 0)}"
                )

        st = job.get("status")
        if st in ("running", "pausing"):
            self._poll_after_id = self.root.after(700, self._poll_job_tick)
        else:
            self._poll_after_id = None
            self._polling_project_id = None
            self.refresh_active_project()
            if st == "completed":
                msg = "Çeviri tamamlandı ve yama otomatik uygulandı!" if job.get("auto_applied") else "Çeviri tamamlandı!"
                self.toast.show(msg, kind="ok")
            elif st == "paused":
                self.toast.show("Çeviri duraklatıldı. Kaldığınız yerden devam edebilirsiniz.", kind="info")
            elif st == "failed":
                self.toast.show(f"Çeviri hatası: {job.get('last_error')}", kind="err")

    # ---- Lifecycle ----

    def run(self) -> None:
        self.root.mainloop()

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True

        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None

        for pid in list(self.service.jobs.keys()):
            self.service.pause_job(pid)

        self.save_current_settings()
        self.toast.clear()
        self.bridge.shutdown()

        try:
            if self.root.winfo_exists():
                self.root.destroy()
        except tk.TclError:
            pass


def launch_gui(db_path: Optional[str | Path] = None) -> None:
    """Ren'Py TR Studio KDE Plasma masaüstü uygulamasını başlatır."""
    storage = Storage(db_path) if db_path else Storage()
    app = RenpyStudioApp(storage=storage)
    app.run()
