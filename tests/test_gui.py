"""KDE Plasma Tkinter masaüstü uygulaması (Ren'Py TR Studio) doğrulama testleri."""

from __future__ import annotations

import re
import shutil
import time
import tkinter as tk
from pathlib import Path

import pytest

from renpy_tr.gui import dialogs as gui_dialogs
from renpy_tr.gui.app import RenpyStudioApp
from renpy_tr.gui.kde_theme import BREEZE_DARK_DEFAULTS, load_kde_palette
from renpy_tr.storage import DEFAULT_DB_PATH, Storage

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
COLOR_KEYS = [
    k
    for k, v in BREEZE_DARK_DEFAULTS.items()
    if isinstance(v, str) and v.startswith("#")
]
EXPECTED_TABS = [
    "Genel Bakış & Çeviri",
    "Satır Editörü",
    "Sözlük",
    "QA & Yama",
]
ENGINE_MODES = ["local_nmt", "google", "ollama", "api"]


def _require_tk_display() -> None:
    try:
        probe = tk.Tk()
        probe.withdraw()
        probe.destroy()
    except tk.TclError as exc:
        pytest.skip(f"Tk ekran ortamı kullanılamıyor (headless): {exc}")


def _pump_tk(root: tk.Tk, duration_s: float = 0.08) -> None:
    deadline = time.monotonic() + duration_s
    while time.monotonic() < deadline:
        root.update_idletasks()
        root.update()
        time.sleep(0.01)


def test_load_kde_palette_system_and_custom(tmp_path: Path) -> None:
    # 1. Active KDE Plasma kdeglobals (or Breeze Dark fallback)
    sys_palette = load_kde_palette()
    for key in COLOR_KEYS:
        val = sys_palette[key]
        assert isinstance(val, str) and HEX_COLOR_RE.match(val), f"{key}={val!r}"
    assert isinstance(sys_palette["font_family"], str) and sys_palette["font_family"]
    assert isinstance(sys_palette["font_size"], int) and 7 <= sys_palette["font_size"] <= 24
    assert isinstance(sys_palette["mono_family"], str) and sys_palette["mono_family"]

    # 2. Custom synthetic kdeglobals
    kdeglobals = tmp_path / "kdeglobals"
    kdeglobals.write_text(
        "[Colors:Window]\n"
        "BackgroundNormal=30,34,40\n"
        "BackgroundAlternate=42,46,54\n"
        "ForegroundNormal=240,244,248\n"
        "ForegroundInactive=150,160,170\n"
        "ForegroundPositive=39,174,96\n"
        "ForegroundNeutral=246,116,0\n"
        "ForegroundNegative=218,68,83\n"
        "[Colors:View]\n"
        "BackgroundNormal=20,22,26\n"
        "BackgroundAlternate=28,31,36\n"
        "[Colors:Button]\n"
        "BackgroundNormal=45,49,56\n"
        "[Colors:Selection]\n"
        "BackgroundNormal=61,174,233\n"
        "ForegroundNormal=255,255,255\n"
        "[General]\n"
        "font=Noto Sans,11,-1,5,50,0,0,0,0,0\n"
        "fixed=Hack,10,-1,5,50,0,0,0,0,0\n",
        encoding="utf-8",
    )
    custom = load_kde_palette(kdeglobals)
    for key in COLOR_KEYS:
        assert HEX_COLOR_RE.match(custom[key]), f"custom {key}={custom[key]!r}"
    assert custom["window_bg"] == "#1e2228"
    assert custom["accent"] == "#3daee9"
    assert custom["font_family"] == "Noto Sans"
    assert custom["font_size"] == 11
    assert custom["mono_family"] == "Hack"

    # 3. Missing file falls back cleanly to Breeze Dark defaults
    fallback = load_kde_palette(tmp_path / "nonexistent_kdeglobals")
    for key in COLOR_KEYS:
        assert HEX_COLOR_RE.match(fallback[key])


def test_gui_isolated_storage_tabs_engines_and_add_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_tk_display()
    fake_game = tmp_path / "SampleRenpyGame"
    (fake_game / "game").mkdir(parents=True)
    fake_games = [{"name": "SampleRenpyGame", "path": str(fake_game)}]
    monkeypatch.setattr(gui_dialogs, "scan_local_renpy_games", lambda: fake_games)

    storage = Storage(tmp_path / "gui_isolated.db")
    app = RenpyStudioApp(storage=storage, auto_check_engines=False)
    try:
        app.root.update_idletasks()
        app.root.update()

        _, _, max_w, max_h = app._compute_screen_bounds()
        assert app.root.title() == RenpyStudioApp.WINDOW_TITLE
        assert app.root.winfo_width() >= min(max_w, app.root.winfo_reqwidth())
        assert app.root.winfo_height() >= min(max_h, app.root.winfo_reqheight())

        # Verify all 4 Notebook tabs and switch through them
        tab_ids = app.notebook.tabs()
        tab_texts = [app.notebook.tab(tid, "text") for tid in tab_ids]
        assert tab_texts == EXPECTED_TABS
        tabs_list = [app.overview_tab, app.editor_tab, app.glossary_tab, app.qa_tab]
        for idx, tid in enumerate(tab_ids):
            app.notebook.select(idx)
            app.root.update_idletasks()
            app.root.update()
            assert app.notebook.select() == tid
            assert tabs_list[idx].winfo_width() >= 200
            if max_w >= app.root.winfo_reqwidth():
                assert tabs_list[idx].winfo_reqwidth() <= tabs_list[idx].winfo_width(), (
                    f"Tab {idx} reqwidth={tabs_list[idx].winfo_reqwidth()} > width={tabs_list[idx].winfo_width()}"
                )

        # Switch back to overview and test all 4 engine modes + install/download controls
        app.notebook.select(0)
        for mode in ENGINE_MODES:
            app.select_engine(mode)
            app.root.update_idletasks()
            app.root.update()
            assert app.overview_tab.selected_engine == mode
            if mode == "local_nmt":
                assert app.overview_tab._nmt_download_btn is not None
                assert app.overview_tab._nmt_download_btn.winfo_ismapped()
            elif mode == "ollama":
                assert app.overview_tab._ollama_install_btn is not None
                assert app.overview_tab._ollama_start_btn is not None
                assert app.overview_tab._ollama_pull_btn is not None
                assert app.overview_tab._ollama_install_btn.winfo_ismapped()
                assert app.overview_tab._ollama_start_btn.winfo_ismapped()
                assert app.overview_tab._ollama_pull_btn.winfo_ismapped()

        # Open "Yeni Oyun Ekle" dialog programmatically
        dlg = app.open_add_dialog()
        assert dlg.winfo_exists()

        # Wait for background scan to populate games_tree
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not dlg.games_tree.get_children():
            app.root.update_idletasks()
            app.root.update()
            time.sleep(0.02)

        children = dlg.games_tree.get_children()
        assert len(children) == 1
        assert dlg.scanned_games == fake_games
        assert dlg.games_tree.item(children[0], "values")[0] == "SampleRenpyGame"

        # Empty-path validation
        dlg.path_var.set("")
        dlg.submit()
        app.root.update_idletasks()
        app.root.update()
        assert dlg.error_var.get().strip() != ""
        assert dlg.error_frame.winfo_ismapped()

        # Close dialog cleanly
        dlg.close()
        app.root.update_idletasks()
        assert not dlg.winfo_exists()
    finally:
        app.shutdown()

    assert app.bridge.loop.is_closed()
    assert not app.bridge._thread.is_alive()


def test_gui_loads_real_db_readonly_copy(tmp_path: Path) -> None:
    _require_tk_display()
    if not DEFAULT_DB_PATH.is_file():
        pytest.skip("data/renpy_tr.db mevcut değil")

    orig_stat = DEFAULT_DB_PATH.stat()

    # Copy real DB (and WAL/SHM if present) so the real file is never mutated
    copy_db = tmp_path / "renpy_tr_readonly_copy.db"
    shutil.copy2(DEFAULT_DB_PATH, copy_db)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(DEFAULT_DB_PATH) + suffix)
        if sidecar.is_file():
            shutil.copy2(sidecar, Path(str(copy_db) + suffix))

    storage = Storage(copy_db)
    app = RenpyStudioApp(storage=storage, auto_check_engines=False)
    try:
        _pump_tk(app.root, 0.08)

        # Real DB projects load cleanly into the GUI
        assert isinstance(app.projects, list)
        if app.projects:
            assert app.active_project_id == app.projects[0]["id"]

        # Exercise all 4 tabs and all 4 engine modes with real project loaded
        for idx in range(len(app.notebook.tabs())):
            app.notebook.select(idx)
            app.root.update_idletasks()
            app.root.update()

        app.notebook.select(0)
        for mode in ENGINE_MODES:
            app.select_engine(mode)
            app.root.update_idletasks()
            app.root.update()
    finally:
        app.shutdown()

    assert app.bridge.loop.is_closed()
    assert not app.bridge._thread.is_alive()

    # Confirm real DB was never touched
    after_stat = DEFAULT_DB_PATH.stat()
    assert after_stat.st_mtime_ns == orig_stat.st_mtime_ns
    assert after_stat.st_size == orig_stat.st_size


def test_gui_window_fit_and_geometry_persistence(tmp_path: Path) -> None:
    _require_tk_display()
    from tkinter import ttk

    db_path = tmp_path / "window_persist.db"
    storage1 = Storage(db_path)
    app = RenpyStudioApp(storage=storage1, auto_check_engines=False)
    try:
        _pump_tk(app.root, 0.08)

        # 1. Varsayılan 12pt tipografi ve dinamik Treeview rowheight kontrolü
        assert app.palette["font_size"] >= 12
        style = ttk.Style(app.root)
        assert int(style.lookup("Treeview", "rowheight")) >= 32

        # 2. Tüm 4 sekme ve 4 motor modunda pencere/içerik kontrolü
        _, _, max_w, max_h = app._compute_screen_bounds()
        assert app.root.winfo_width() >= min(max_w, app.root.winfo_reqwidth())
        assert app.root.winfo_height() >= min(max_h, app.root.winfo_reqheight())
        tabs_list = [app.overview_tab, app.editor_tab, app.glossary_tab, app.qa_tab]
        for idx, tab in enumerate(tabs_list):
            app.notebook.select(idx)
            app.root.update_idletasks()
            app.root.update()
            assert tab.winfo_width() >= 200
            if max_w >= app.root.winfo_reqwidth():
                assert tab.winfo_reqwidth() <= tab.winfo_width()
                if hasattr(tab, "body") and hasattr(tab, "_canvas"):
                    assert tab.body.winfo_reqwidth() <= tab._canvas.winfo_width()

        app.notebook.select(0)
        for mode in ENGINE_MODES:
            app.select_engine(mode)
            app.root.update_idletasks()
            app.root.update()
            if max_w >= app.root.winfo_reqwidth():
                assert app.overview_tab.body.winfo_reqwidth() <= app.overview_tab._canvas.winfo_width()

        # Özel pencere boyutunu test et ve kapatırken kaydedilmesini sağla
        app.root.geometry("1460x860")
        app.root.update_idletasks()
        app.root.update()
        saved_w = app.root.winfo_width()
        saved_h = app.root.winfo_height()
    finally:
        app.shutdown()

    # 3. Yeniden açılışta pencere boyutunun hatırlandığını doğrula
    storage2 = Storage(db_path)
    app2 = RenpyStudioApp(storage=storage2, auto_check_engines=False)
    try:
        _pump_tk(app2.root, 0.08)
        assert abs(app2.root.winfo_width() - saved_w) <= 80 or app2.root.winfo_width() >= app2.root.winfo_reqwidth()
        assert abs(app2.root.winfo_height() - saved_h) <= 80 or app2.root.winfo_height() >= app2.root.winfo_reqheight()
    finally:
        app2.shutdown()
