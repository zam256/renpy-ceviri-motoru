from __future__ import annotations

import json
import pickle
import re
import types
import zipfile
import zlib
from pathlib import Path

from fastapi.testclient import TestClient

from renpy_tr.cli import main as cli_main
from renpy_tr.extractor import extract_game_entries
from renpy_tr.patcher import (
    MISSED_CAPTURE_FILE,
    PATCH_HELPER_FILE,
    UI_MAP_FILE,
    apply_patch,
    export_zip,
    get_captured_missed_count,
    import_captured_strings,
    uninstall_patch,
)
from renpy_tr.rpyc_reader import extract_from_rpyc_bytes
from renpy_tr.server import create_app
from renpy_tr.storage import Storage


def _build_synthetic_rpyc() -> bytes:
    """SL2 ekran düğümleri, PyCode, Define, Default ve Label içeren gerçekçi .rpyc üretir."""
    import sys

    class Screen:
        pass

    class Label:
        pass

    class Python:
        pass

    class Default:
        pass

    class PyCode:
        def __getstate__(self) -> tuple:
            return (1, self.source)

    class SLScreen:
        pass

    class SLDisplayable:
        pass

    class SLPython:
        pass

    class SLDefault:
        pass

    class SLUse:
        pass

    class ArgumentInfo:
        pass

    class _textbutton:
        pass

    class Text:
        pass

    fake_modules = {
        "renpy": types.ModuleType("renpy"),
        "renpy.ast": types.ModuleType("renpy.ast"),
        "renpy.sl2": types.ModuleType("renpy.sl2"),
        "renpy.sl2.slast": types.ModuleType("renpy.sl2.slast"),
        "renpy.display": types.ModuleType("renpy.display"),
        "renpy.display.behavior": types.ModuleType("renpy.display.behavior"),
        "renpy.text": types.ModuleType("renpy.text"),
        "renpy.text.text": types.ModuleType("renpy.text.text"),
    }
    for cls, mod_name in (
        (Screen, "renpy.ast"),
        (Label, "renpy.ast"),
        (Python, "renpy.ast"),
        (Default, "renpy.ast"),
        (PyCode, "renpy.ast"),
        (ArgumentInfo, "renpy.ast"),
        (SLScreen, "renpy.sl2.slast"),
        (SLDisplayable, "renpy.sl2.slast"),
        (SLPython, "renpy.sl2.slast"),
        (SLDefault, "renpy.sl2.slast"),
        (SLUse, "renpy.sl2.slast"),
        (_textbutton, "renpy.display.behavior"),
        (Text, "renpy.text.text"),
    ):
        cls.__module__ = mod_name
        cls.__qualname__ = cls.__name__
        setattr(fake_modules[mod_name], cls.__name__, cls)

    def make_pycode(src: str) -> PyCode:
        pc = PyCode()
        pc.source = src
        return pc

    lbl = Label()
    lbl.name = "computer_room_label"
    lbl.filename = "pc.rpy"
    lbl.linenumber = 1

    d_btn = SLDisplayable()
    d_btn.displayable = _textbutton()
    d_btn.name = "textbutton"
    d_btn.linenumber = 10
    d_btn.positional = ['"Inbox"']
    d_btn.keyword = [("tooltip", '"Open Mail"')]
    d_btn.children = []

    d_txt = SLDisplayable()
    d_txt.displayable = Text()
    d_txt.name = "text"
    d_txt.linenumber = 12
    d_txt.positional = ['"My Computer"']
    d_txt.keyword = [("alt", '"Desktop Screen"')]
    d_txt.children = []

    d_lbl = SLDisplayable()
    d_lbl.displayable = Text()
    d_lbl.name = "label"
    d_lbl.linenumber = 14
    d_lbl.positional = ['"Browser"']
    d_lbl.keyword = []
    d_lbl.children = []

    sl_py = SLPython()
    sl_py.linenumber = 16
    sl_py.code = make_pycode('status_msg = "System Ready"')

    sl_def = SLDefault()
    sl_def.linenumber = 18
    sl_def.variable = "win_title"
    sl_def.expression = '"Desktop"'

    sl_use = SLUse()
    sl_use.linenumber = 20
    sl_args = ArgumentInfo()
    sl_args.arguments = [("title", '"Notes"')]
    sl_use.args = sl_args

    sl_screen = SLScreen()
    sl_screen.name = "computer_desktop_screen"
    sl_screen.linenumber = 5
    sl_screen.children = [d_btn, d_txt, d_lbl, sl_py, sl_def, sl_use]

    scr_node = Screen()
    scr_node.filename = "pc.rpy"
    scr_node.linenumber = 5
    scr_node.screen = sl_screen

    py_node = Python()
    py_node.filename = "pc.rpy"
    py_node.linenumber = 30
    py_node.code = make_pycode('emails = [{"id": "m_1", "subject": "Server Alert", "body": "Please restart the terminal."}]')

    def_node = Default()
    def_node.filename = "pc.rpy"
    def_node.linenumber = 35
    def_node.varname = "browser_notice"
    def_node.store = "store"
    def_node.code = make_pycode('"Connection timeout while loading page."')

    saved = {k: sys.modules.get(k) for k in fake_modules}
    try:
        sys.modules.update(fake_modules)
        payload = zlib.compress(pickle.dumps(({"version": 5003000}, [lbl, scr_node, py_node, def_node]), protocol=2))
    finally:
        for k, old in saved.items():
            if old is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = old
    return payload


def test_rpyc_sl2_and_python_extraction() -> None:
    raw_rpyc = _build_synthetic_rpyc()
    parsed = extract_from_rpyc_bytes(raw_rpyc, "pc.rpy")

    assert "computer_desktop_screen" in parsed.screen_names
    assert "computer_room_label" in parsed.label_names

    str_texts = {s.text for s in parsed.strings}
    ui_texts = {s.text for s in parsed.ui_strings}
    all_texts = str_texts | ui_texts

    assert "Inbox" in all_texts
    assert "Open Mail" in all_texts
    assert "My Computer" in all_texts
    assert "Desktop Screen" in all_texts
    assert "Browser" in all_texts
    assert "Notes" in all_texts
    assert "System Ready" in all_texts
    assert "Desktop" in all_texts
    assert "Server Alert" in all_texts
    assert "Please restart the terminal." in all_texts
    assert "Connection timeout while loading page." in all_texts
    assert "m_1" not in all_texts


def test_extract_python_templates_and_external_data_files(tmp_path: Path) -> None:
    game_dir = tmp_path / "ComputerVN" / "game"
    (game_dir / "data").mkdir(parents=True)
    (game_dir / "cache").mkdir(parents=True)

    (game_dir / "script.rpy").write_text(
        'label start:\n'
        '    "Hello player."\n'
        '    call screen pc_desktop\n',
        encoding="utf-8",
    )
    (game_dir / "pc_screen.rpy").write_text(
        'default pc_emails = [\n'
        '    {"id": "mail_01", "icon": "gui/mail.png", "subject": "Urgent Report", "body": "Please check the files on the server."},\n'
        ']\n'
        'init python:\n'
        '    def make_unread(count):\n'
        '        return f"Unread ({count})"\n'
        '    def make_page(p, total):\n'
        '        return f"Page {p} of {total}"\n'
        '    tech_hex = "#ff00aa"\n'
        '    tech_email = "user@corp.com"\n'
        '    tech_id = "bg_room"\n'
        '    if tab == "inbox_internal_key":\n'
        '        pass\n'
        'screen pc_desktop():\n'
        '    text "Computer Terminal"\n'
        '    textbutton "Trash" action NullAction()\n'
        '    text Text("Connection established.")\n',
        encoding="utf-8",
    )
    (game_dir / "data" / "emails.json").write_text(
        json.dumps(
            [
                {
                    "id": "ext_1",
                    "icon": "images/pc/icon.webp",
                    "subject": "Quarterly Audit",
                    "body": "Review the attached spreadsheet before Friday.",
                }
            ]
        ),
        encoding="utf-8",
    )
    (game_dir / "data" / "notes.txt").write_text(
        "System diagnostics completed without errors.\n",
        encoding="utf-8",
    )
    # Teknik dosyalar atlanmalı
    (game_dir / "script_version.txt").write_text("(8, 2, 1)\n", encoding="utf-8")
    (game_dir / "cache" / "build_info.json").write_text(
        json.dumps({"name": "Should Be Ignored Game"}),
        encoding="utf-8",
    )

    res = extract_game_entries(tmp_path / "ComputerVN", deep_scan=False)
    texts = {e.source_text for e in res["entries"]}

    assert "Urgent Report" in texts
    assert "Please check the files on the server." in texts
    assert "Unread (%(1)s)" in texts
    assert "Page %(1)s of %(2)s" in texts
    assert "Computer Terminal" in texts
    assert "Trash" in texts
    assert "Connection established." in texts
    assert "Quarterly Audit" in texts
    assert "Review the attached spreadsheet before Friday." in texts
    assert "System diagnostics completed without errors." in texts

    assert "mail_01" not in texts
    assert "gui/mail.png" not in texts
    assert "#ff00aa" not in texts
    assert "user@corp.com" not in texts
    assert "bg_room" not in texts
    assert "inbox_internal_key" not in texts
    assert "images/pc/icon.webp" not in texts
    assert "Should Be Ignored Game" not in texts


def _extract_python_blocks_from_rpy(rpy_text: str) -> list[str]:
    """zz_renpy_tr_patch.rpy içindeki `init ... python:` bloklarının Python gövdesini çıkarır."""
    lines = rpy_text.lstrip("\ufeff").splitlines()
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        if re.match(r"^init\s+(?:\d+\s+)?python:\s*$", lines[i].strip()):
            i += 1
            body: list[str] = []
            while i < len(lines):
                ln = lines[i]
                if ln and not ln.startswith((" ", "\t")):
                    break
                body.append(ln[4:] if ln.startswith("    ") else ln)
                i += 1
            blocks.append("\n".join(body))
            continue
        i += 1
    return blocks


def test_runtime_hook_execution_live_capture_sync_zip_and_uninstall(tmp_path: Path) -> None:
    game_root = tmp_path / "RuntimeGame"
    game_dir = game_root / "game"
    game_dir.mkdir(parents=True)
    (game_dir / "gui.rpy").write_text('define gui.text_font = "DejaVuSans.ttf"\n', encoding="utf-8")
    (game_dir / "script.rpy").write_text(
        'label start:\n'
        '    "Welcome."\n'
        'screen pc_ui():\n'
        '    textbutton "Inbox"\n'
        '    text "System Ready"\n',
        encoding="utf-8",
    )

    db = Storage(tmp_path / "runtime.db")
    extracted = extract_game_entries(game_root, deep_scan=False)
    pid = db.upsert_project(extracted["report"], extracted["method"])
    db.sync_entries(pid, extracted["entries"])

    # Sentetik dinamik şablon + normal UI satırları ekle ve çevir
    db.add_captured_entries(pid, ["Unread (%(1)s)", "Page %(1)s of %(2)s"])
    all_rows = db.get_all_entries_for_export(pid)
    tr_map = {
        "Welcome.": "Hoş geldiniz.",
        "Inbox": "Gelen Kutusu",
        "System Ready": "Sistem Hazır",
        "Unread (%(1)s)": "Okunmamış (%(1)s)",
        "Page %(1)s of %(2)s": "%(2)s sayfadan %(1)s. sayfa",
    }
    updates = []
    for r in all_rows:
        if r["source_text"] in tr_map:
            updates.append((r["id"], tr_map[r["source_text"]], "translated", "manual", [], 0))
    db.update_translations_batch(updates)

    applied = apply_patch(
        db,
        pid,
        default_turkish=True,
        font_fix="off",
        add_hotkey=True,
        runtime_ui_hook=True,
        live_capture=True,
    )
    assert applied["offline_syntax_errors"] == []
    assert applied["runtime_ui_hook"] is True
    assert applied["live_capture"] is True
    assert applied["ui_map_exact_count"] >= 4
    assert applied["ui_map_template_count"] == 2
    assert (game_dir / "tl" / "turkish" / UI_MAP_FILE).is_file()

    # Gerçek Python ortamında zz_renpy_tr_patch.rpy içindeki runtime hook'u çalıştır
    helper_text = (game_dir / PATCH_HELPER_FILE).read_text(encoding="utf-8")
    py_blocks = _extract_python_blocks_from_rpy(helper_text)
    assert len(py_blocks) >= 2

    orig_calls: list[str] = []

    def orig_replace(val: str) -> str:
        orig_calls.append(val)
        return val

    ns = {
        "config": types.SimpleNamespace(
            gamedir=str(game_dir),
            overlay_screens=[],
            replace_text=orig_replace,
        ),
        "_preferences": types.SimpleNamespace(language="turkish"),
        "persistent": types.SimpleNamespace(),
        "renpy": types.SimpleNamespace(
            open_file=lambda p: open(game_dir / p, "rb"),
            change_language=lambda lang: setattr(ns["_preferences"], "language", lang),
            notify=lambda msg: None,
        ),
    }
    for blk in py_blocks:
        exec(compile(blk, PATCH_HELPER_FILE, "exec"), ns)

    rt = ns["config"].replace_text
    # 1) Tam eşleşme
    assert rt("Inbox") == "Gelen Kutusu"
    assert len(orig_calls) == 1
    # 2) Dış Ren'Py etiketi koruma
    assert rt("{b}{color=#0f0}Inbox{/color}{/b}") == "{b}{color=#0f0}Gelen Kutusu{/color}{/b}"
    # 3) Şablon eşleştirme ve grup sırası değişimi
    assert rt("Unread (5)") == "Okunmamış (5)"
    assert rt("Page 3 of 12") == "12 sayfadan 3. sayfa"
    # 4) Çok satırlı yedek
    assert rt("Inbox\nSystem Ready") == "Gelen Kutusu\nSistem Hazır"

    # 5) Alt+L ile dil orijinale dönünce çeviri yapmamalı
    ns["_preferences"].language = None
    ns["_renpy_tr_rt_cache"].clear()
    assert rt("Inbox") == "Inbox"
    ns["_preferences"].language = "turkish"
    ns["_renpy_tr_rt_cache"].clear()

    # 6) Canlı yakalama: çevrilmemiş İngilizce metin kaydedilmeli, zaten çevrilmiş Türkçe kaydedilmemeli
    assert rt("Secret Firewall Warning") == "Secret Firewall Warning"
    assert rt("Secret Firewall Warning") == "Secret Firewall Warning"  # tekrarsız olmalı
    assert rt("Gelen Kutusu") == "Gelen Kutusu"

    missed_path = game_dir / "tl" / "turkish" / MISSED_CAPTURE_FILE
    assert missed_path.is_file()
    missed_lines = [json.loads(ln) for ln in missed_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [m["text"] for m in missed_lines] == ["Secret Firewall Warning"]
    assert get_captured_missed_count(game_root) == 1

    # 7) Yakalanan metni içe aktar ve reextract (sync_entries) sonrası korunduğunu doğrula
    imp = import_captured_strings(db, pid, clear_file=True)
    assert imp["added"] == 1
    assert imp["cleared"] is True
    assert get_captured_missed_count(game_root) == 0

    re_ext = extract_game_entries(game_root, deep_scan=False)
    sync_res = db.sync_entries(pid, re_ext["entries"])
    assert sync_res["kept_captured"] >= 1
    assert any(r["source_text"] == "Secret Firewall Warning" for r in db.get_all_entries_for_export(pid))

    # 8) ZIP paketi runtime map içermeli ama canlı yakalama kapalı olmalı
    zip_path = export_zip(db, pid, output_path=tmp_path / "pkg.zip", font_fix="off", runtime_ui_hook=True)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert f"game/tl/turkish/{UI_MAP_FILE}" in names
        zip_helper = zf.read(f"game/{PATCH_HELPER_FILE}").decode("utf-8")
        assert "_renpy_tr_live_capture = False" in zip_helper
        assert "alt_shift_K_c" not in zip_helper

    # 9) Uninstall tüm runtime yama dosyalarını temizlemeli
    uninstall_patch(game_root)
    assert not (game_dir / PATCH_HELPER_FILE).exists()
    assert not (game_dir / "tl" / "turkish").exists()


def test_api_and_cli_captured_endpoints(tmp_path: Path, monkeypatch) -> None:
    game_root = tmp_path / "ApiGame"
    game_dir = game_root / "game"
    game_dir.mkdir(parents=True)
    (game_dir / "script.rpy").write_text('label start:\n    "Hi"\n', encoding="utf-8")
    (game_dir / "gui.rpy").write_text('define gui.text_font = "DejaVuSans.ttf"\n', encoding="utf-8")

    db = Storage(tmp_path / "api_cap.db")
    monkeypatch.setattr("renpy_tr.cli.Storage", lambda: db)
    app = create_app(db)
    client = TestClient(app)

    r_create = client.post("/api/projects", json={"game_dir": str(game_root)})
    assert r_create.status_code == 200
    pid = r_create.json()["project"]["id"]

    r_apply = client.post(
        f"/api/projects/{pid}/apply",
        json={"font_fix": "off", "runtime_ui_hook": True, "live_capture": True},
    )
    assert r_apply.status_code == 200
    assert r_apply.json()["applied"]["live_capture"] is True

    missed_path = game_dir / "tl" / "turkish" / MISSED_CAPTURE_FILE
    missed_path.write_text(
        json.dumps({"text": "Network Diagnostics"}) + "\n",
        encoding="utf-8",
    )

    r_st = client.get(f"/api/projects/{pid}/captured-status")
    assert r_st.status_code == 200
    assert r_st.json()["count"] == 1

    r_imp = client.post(f"/api/projects/{pid}/import-captured", json={"clear": True})
    assert r_imp.status_code == 200
    assert r_imp.json()["imported"]["added"] == 1
    assert not missed_path.exists()

    # CLI apply smoke
    rc = cli_main(["apply", str(game_root), "--font-fix", "off", "--live-capture"])
    assert rc == 0
    assert (game_dir / "tl" / "turkish" / UI_MAP_FILE).is_file()
