from __future__ import annotations

import pickle
import zlib
from pathlib import Path

import pytest

from renpy_tr.extractor import extract_game_entries
from renpy_tr.inspector import inspect_game
from renpy_tr.patcher import apply_patch
from renpy_tr.profiler import classify_packaging, detect_source_language, recommend_engine
from renpy_tr.rpa import RpaArchive, RpaError
from renpy_tr.safety import (
    run_pre_apply_safety_gate,
    validate_generated_rpy_syntax,
    validate_strftime_string,
)
from renpy_tr.storage import Storage
from renpy_tr.tl_parser import TlEntry


def _make_rpa_archive(dest: Path, files: dict[str, bytes], header_fmt: str = "RPA-3.0") -> None:
    key = 0x12345678 if header_fmt != "RPA-2.0" else 0
    header_placeholder = b" " * 64 + b"\n"
    blob = bytearray(header_placeholder)
    index: dict[str, list[tuple[int, int, bytes]]] = {}

    for rel_name, payload in files.items():
        offset = len(blob)
        blob.extend(payload)
        index[rel_name] = [(offset ^ key, len(payload) ^ key, b"")]

    idx_offset = len(blob)
    compressed_idx = zlib.compress(pickle.dumps(index, protocol=2))
    blob.extend(compressed_idx)

    if header_fmt == "RPA-2.0":
        hdr = f"RPA-2.0 {idx_offset:016x}"
    elif header_fmt == "RPA-3.2-4tok":
        hdr = f"RPA-3.2 00000001 {idx_offset:016x} {key:08x}"
    elif header_fmt == "RPA-3.2-3tok":
        hdr = f"RPA-3.2 {idx_offset:016x} {key:08x}"
    else:
        hdr = f"RPA-3.0 {idx_offset:016x} {key:08x}"

    padded = hdr.encode("utf-8").ljust(64, b" ") + b"\n"
    blob[: len(padded)] = padded
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bytes(blob))


def test_rpa_32_variants_and_encrypted_error(tmp_path: Path) -> None:
    p4 = tmp_path / "mod32_4.rpa"
    _make_rpa_archive(
        p4,
        {"script.rpy": b'label start:\n    "Hello from 3.2"\n', "tl/english/common.rpy": b""},
        header_fmt="RPA-3.2-4tok",
    )
    ar4 = RpaArchive(p4)
    assert ar4.version == "RPA-3.2"
    assert "Hello from 3.2" in ar4.read_text("script.rpy")

    p3 = tmp_path / "mod32_3.rpa"
    _make_rpa_archive(p3, {"gui.rpy": b'define gui.text_font = "DejaVuSans.ttf"\n'}, header_fmt="RPA-3.2-3tok")
    ar3 = RpaArchive(p3)
    assert ar3.has_entry("gui.rpy")

    enc = tmp_path / "encrypted.rpa"
    enc.write_bytes(b"RPA-4.0 deadbeef cafebabe\n" + b"\x00" * 100)
    with pytest.raises(RpaError, match="şifreli|Desteklenmeyen"):
        RpaArchive(enc)


def test_profiler_language_detection_and_engine_recommendation() -> None:
    assert detect_source_language(["Привет, как дела сегодня? Всё хорошо."])["code"] == "rus_Cyrl"
    assert detect_source_language(["こんにちは、お元気ですか？今日はいい天気ですね。"])["code"] == "jpn_Jpan"
    assert detect_source_language(["你好，今天天气真不错，我们一起去吧。"])["code"] == "zho_Hans"
    assert detect_source_language(["Hello world, this is a simple visual novel dialogue."])["code"] == "eng_Latn"

    nmt_status_with_opus = {
        "available": True,
        "cuda_devices": 1,
        "models": [
            {"key": "opus-en-tr", "downloaded": True},
            {"key": "nllb-600m", "downloaded": False},
        ],
    }
    # Rusça ama köprü yok -> asla opus-en-tr önermemeli
    rec_ru = recommend_engine("rus_Cyrl", has_english_bridge=False, local_nmt_status=nmt_status_with_opus)
    assert rec_ru["model"] != "opus-en-tr"
    assert rec_ru["source_lang"] == "rus_Cyrl"

    # Rusça + tl/english köprüsü var -> eng_Latn + opus-en-tr
    rec_ru_bridge = recommend_engine("rus_Cyrl", has_english_bridge=True, local_nmt_status=nmt_status_with_opus)
    assert rec_ru_bridge["engine"] == "local_nmt"
    assert rec_ru_bridge["model"] == "opus-en-tr"
    assert rec_ru_bridge["source_lang"] == "eng_Latn"

    pkg = classify_packaging(
        loose_rpy=0,
        loose_rpyc=0,
        rpa_files=1,
        rpa_rpy=0,
        rpa_rpyc=12,
        ren_py_files=2,
        tl_languages=["english"],
        encrypted_archives=[],
        has_linux_launcher=False,
        has_windows_exe=True,
    )
    assert pkg["code"] == "rpyc_only_archive"
    assert pkg["has_tl_english_bridge"] is True
    assert pkg["windows_only_launcher"] is True
    assert pkg["has_ren_py_modules"] is True


def test_recursive_rpa_ren_py_and_deep_scan(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    game_dir.mkdir(parents=True)
    (tmp_path / "TestGame.exe").write_bytes(b"MZ")

    # Alt klasör içi RPA arşivi ve tl/english arşivi
    _make_rpa_archive(
        game_dir / "mods" / "sub_patch.rpa",
        {"tl/english/screens.rpy": b'translate english strings:\n    old "Start"\n    new "Start"\n'},
        header_fmt="RPA-3.0",
    )
    # Ren'Py 8 *_ren.py modülü
    (game_dir / "helper_ren.py").write_text(
        'MSG = _("Inventory Updated")\n'
        'LABELS = ["Archive", "mail_internal_id", "gui/pc_bg.png"]\n'
        'def toast():\n'
        '    renpy.notify("Hidden notification toast")\n'
        '    Tooltip("Secret tooltip string")\n',
        encoding="utf-8",
    )

    rep = inspect_game(tmp_path)
    assert "english" in rep["existing_languages"]
    assert rep["ren_py_count"] == 1
    assert rep["packaging"]["windows_only_launcher"] is True

    normal = extract_game_entries(tmp_path, deep_scan=False)
    normal_texts = {e.source_text for e in normal["entries"]}
    assert "Inventory Updated" in normal_texts
    assert "Hidden notification toast" in normal_texts
    assert "Secret tooltip string" in normal_texts
    assert "Archive" not in normal_texts
    assert "mail_internal_id" not in normal_texts
    assert "gui/pc_bg.png" not in normal_texts

    deep = extract_game_entries(tmp_path, deep_scan=True)
    deep_texts = {e.source_text for e in deep["entries"]}
    assert "Archive" in deep_texts
    assert "mail_internal_id" not in deep_texts
    assert "gui/pc_bg.png" not in deep_texts
    assert "+deep" in deep["method"]


def test_encrypted_game_raises_clear_error(tmp_path: Path) -> None:
    game_dir = tmp_path / "game"
    game_dir.mkdir(parents=True)
    (game_dir / "locked.rpa").write_bytes(b"CUSTOM-LOCKED-HEADER\n\x01\x02\x03")

    rep = inspect_game(tmp_path)
    assert rep["packaging"]["code"] == "encrypted_rpa"
    assert len(rep["encrypted_archives"]) == 1

    with pytest.raises(RuntimeError, match="şifreli|açılamadı"):
        extract_game_entries(tmp_path)


def test_safety_gate_and_offline_rpy_validator(tmp_path: Path) -> None:
    assert validate_strftime_string("%b %d, %Y %H:%M", "%d %b %Y %H:%M") is None
    assert validate_strftime_string("%b %d, %Y", "%k %d, %Y") is not None

    rows = [
        {"file_rel": "common.rpy", "kind": "string", "translate_id": "strings", "source_text": "%b %d, %H:%M", "translated_text": "%k %d, %H:%M"},
        {"file_rel": "script.rpy", "kind": "dialogue", "translate_id": "abc_1", "source_text": "Hello [player]!", "translated_text": "Merhaba!"},
        {"file_rel": "script.rpy", "kind": "dialogue", "translate_id": "abc_2", "source_text": "{b}Bold{/b}", "translated_text": "{b}Kalın"},
        {"file_rel": "script.rpy", "kind": "dialogue", "translate_id": "abc_3", "source_text": "Good morning.", "translated_text": "Günaydın."},
    ]
    safe_rows, gate = run_pre_apply_safety_gate(rows)
    assert gate["reverted_count"] == 3
    assert gate["strftime_reverted"] == 1
    assert gate["tag_var_reverted"] == 2
    assert safe_rows[0]["translated_text"] == ""
    assert safe_rows[1]["translated_text"] == ""
    assert safe_rows[2]["translated_text"] == ""
    assert safe_rows[3]["translated_text"] == "Günaydın."

    bad_rpy = (
        "translate turkish strings:\n"
        '    old "First"\n'
        '    new "Birinci"\n'
        '    new "Orphan"\n'
        '    old "Broken"\n'
        '    new "Unclosed quote\n'
    )
    errs = validate_generated_rpy_syntax(bad_rpy, "broken.rpy")
    codes = {e["code"] for e in errs}
    assert "orphan_new" in codes
    assert "unclosed_quote" in codes

    # apply_patch entegrasyon testi
    game_dir = tmp_path / "SafeGame" / "game"
    game_dir.mkdir(parents=True)
    (game_dir / "script.rpy").write_text('label start:\n    "Hi"\n', encoding="utf-8")

    db = Storage(tmp_path / "test.db")
    rep = inspect_game(tmp_path / "SafeGame")
    pid = db.upsert_project(rep, "test")
    db.sync_entries(
        pid,
        [
            TlEntry("common.rpy", "string", "strings", 0, "common:1", None, "", "", "%b %d, %H:%M", "%b %d, %Y %H:%M"),
            TlEntry("script.rpy", "dialogue", "d1", 0, "script.rpy:2", None, "", "", "Hi [name]!", "Selam [name]!"),
        ],
    )
    res = apply_patch(db, pid, font_fix="off")
    assert res["safety_report"]["reverted_count"] == 1
    assert res["offline_syntax_errors"] == []


def test_synthetic_games_profile_smoke(tmp_path: Path) -> None:
    import sys
    import types

    class _Define:
        pass

    class _PyCode:
        def __getstate__(self):
            return (1, self.source)

    fake_renpy = types.ModuleType("renpy")
    fake_ast = types.ModuleType("renpy.ast")
    for cls in (_Define, _PyCode):
        cls.__module__ = "renpy.ast"
        cls.__qualname__ = cls.__name__
        setattr(fake_ast, cls.__name__, cls)
    fake_ast.Define = _Define
    fake_ast.PyCode = _PyCode

    d_font = _Define()
    d_font.varname = "text_font"
    d_font.store = "store.gui"
    d_font.filename = "gui.rpy"
    d_font.linenumber = 1
    pc_font = _PyCode()
    pc_font.source = '"DejaVuSans.ttf"'
    d_font.code = pc_font

    d_char = _Define()
    d_char.varname = "ax"
    d_char.store = "store"
    d_char.filename = "script.rpy"
    d_char.linenumber = 2
    pc_char = _PyCode()
    pc_char.source = 'Character("Alex")'
    d_char.code = pc_char

    saved = {k: sys.modules.get(k) for k in ("renpy", "renpy.ast")}
    try:
        sys.modules["renpy"] = fake_renpy
        sys.modules["renpy.ast"] = fake_ast
        # Define sınıflarını gerçek renpy.ast isimleriyle pickle et
        _Define.__name__ = "Define"
        _Define.__qualname__ = "Define"
        _PyCode.__name__ = "PyCode"
        _PyCode.__qualname__ = "PyCode"
        rpyc_blob = zlib.compress(pickle.dumps(({"version": 5003000}, [d_font, d_char]), protocol=2))
    finally:
        for k, old in saved.items():
            if old is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = old

    # 1) rpyc_only_archive + tl/english köprüsü
    g1 = tmp_path / "RpycOnlyGame"
    (g1 / "game").mkdir(parents=True)
    _make_rpa_archive(
        g1 / "game" / "archive.rpa",
        {
            "script.rpyc": rpyc_blob,
            "gui.rpyc": rpyc_blob,
            "tl/english/common.rpy": b'translate english strings:\n    old "Start"\n    new "Start"\n',
        },
        header_fmt="RPA-3.0",
    )
    rep1 = inspect_game(g1)
    assert rep1["packaging"]["code"] == "rpyc_only_archive"
    assert rep1["recommended_engine"]["source_lang"] == "eng_Latn"
    assert len(rep1["characters"]) >= 1
    assert len(rep1["fonts"]["gui_fonts"]) >= 1

    # 2) hybrid_rpa_source
    g2 = tmp_path / "HybridGame"
    (g2 / "game").mkdir(parents=True)
    (g2 / "game" / "script.rpy").write_text(
        'define ax = Character("Alex")\nlabel start:\n    ax "Hello, welcome to our story!"\n',
        encoding="utf-8",
    )
    (g2 / "game" / "gui.rpy").write_text('define gui.text_font = "DejaVuSans.ttf"\n', encoding="utf-8")
    _make_rpa_archive(
        g2 / "game" / "archive.rpa",
        {"script.rpyc": rpyc_blob},
        header_fmt="RPA-3.0",
    )
    rep2 = inspect_game(g2)
    assert rep2["packaging"]["code"] == "hybrid_rpa_source"
    assert rep2["recommended_engine"]["source_lang"] == "eng_Latn"
    assert len(rep2["characters"]) >= 1
    assert len(rep2["fonts"]["gui_fonts"]) >= 1
