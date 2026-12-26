import pickle
import struct
import sys
import types
import zlib
from pathlib import Path

import pytest

from renpy_tr.fonts import (
    check_font_bytes,
    find_system_fallback_font,
    inspect_game_fonts,
    list_available_turkish_fonts,
    resolve_turkish_font,
)
from renpy_tr.inspector import inspect_game
from renpy_tr.patcher import PATCH_HELPER_FILE, apply_patch
from renpy_tr.rpa import RpaArchive
from renpy_tr.rpyc_reader import extract_from_rpyc_bytes, extract_from_rpyc_file
from renpy_tr.storage import Storage
from renpy_tr.tl_parser import TlEntry


def _make_rpa(dest: Path, files: dict[str, bytes]) -> Path:
    key = 0x12345678
    blob = bytearray(b" " * 64 + b"\n")
    index: dict[str, list[tuple[int, int, bytes]]] = {}
    for rel_name, payload in files.items():
        offset = len(blob)
        blob.extend(payload)
        index[rel_name] = [(offset ^ key, len(payload) ^ key, b"")]
    idx_offset = len(blob)
    blob.extend(zlib.compress(pickle.dumps(index, protocol=2)))
    hdr = f"RPA-3.0 {idx_offset:016x} {key:08x}".encode("utf-8").ljust(64, b" ") + b"\n"
    blob[: len(hdr)] = hdr
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bytes(blob))
    return dest


def _make_rpc2_rpyc(
    dialogues: list[tuple[str, str | None, str, str, int]],
    translate_strings: list[tuple[str, str, str, int]] | None = None,
) -> bytes:
    """Sentetik RENPY RPC2 Slot 2 (.rpyc) dosyası üretir."""

    class Translate:
        pass

    class Say:
        pass

    class TranslateString:
        pass

    fake_modules = {
        "renpy": types.ModuleType("renpy"),
        "renpy.ast": types.ModuleType("renpy.ast"),
    }
    for cls in (Translate, Say, TranslateString):
        cls.__module__ = "renpy.ast"
        cls.__qualname__ = cls.__name__
        setattr(fake_modules["renpy.ast"], cls.__name__, cls)

    nodes: list[object] = []
    for ident, who, what, fname, lineno in dialogues:
        say = Say()
        say.who = who
        say.what = what
        say.filename = fname
        say.linenumber = lineno
        say.attributes = ()
        say.with_ = None

        tr = Translate()
        tr.identifier = ident
        tr.filename = fname
        tr.linenumber = lineno
        tr.block = [say]
        nodes.append(tr)

    for old_s, new_s, fname, lineno in translate_strings or []:
        ts = TranslateString()
        ts.old = old_s
        ts.new = new_s
        ts.filename = fname
        ts.linenumber = lineno
        nodes.append(ts)

    saved = {k: sys.modules.get(k) for k in fake_modules}
    try:
        sys.modules.update(fake_modules)
        slot2 = zlib.compress(pickle.dumps(({"version": 5003000}, nodes), protocol=2))
    finally:
        for k, old in saved.items():
            if old is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = old

    # Slot tablosu: header(10) + slot2(12) + terminator(12) = 34 byte
    start = 34
    header = b"RENPY RPC2" + struct.pack("<III", 2, start, len(slot2)) + struct.pack("<III", 0, 0, 0)
    return header + slot2


def test_system_fallback_font_supports_turkish():
    fallback = find_system_fallback_font()
    assert fallback is not None
    res = check_font_bytes(fallback.read_bytes())
    assert res["supported"] is True
    assert res["missing"] == []


def test_rpa_read_and_selective_extract(tmp_path: Path):
    ascii_ttf = _make_minimal_ascii_ttf()
    rpa_path = _make_rpa(
        tmp_path / "src" / "archive.rpa",
        {
            "day_0.rpy": b'label start:\n    "Hello world"\n',
            "gui.rpy": b'define gui.text_font = "gui/CustomFont.ttf"\n',
            "gui/CustomFont.ttf": ascii_ttf,
            "images/bg.webp": b"RIFFFAKEWEBP",
        },
    )
    ar = RpaArchive(rpa_path)
    entries = ar.list_entries()
    assert "day_0.rpy" in entries
    assert "gui.rpy" in entries

    font_bytes = ar.read_bytes("gui/CustomFont.ttf")
    assert font_bytes == ascii_ttf
    fcheck = check_font_bytes(font_bytes)
    assert fcheck["supported"] is False

    out_dir = tmp_path / "out"
    extracted = ar.extract_matching(out_dir, extensions=(".rpy",))
    assert any(p.name == "day_0.rpy" for p in extracted)
    assert not any(p.suffix == ".webp" for p in extracted)


def test_rpyc_slot2_dialogue_extraction(tmp_path: Path):
    day0_bytes = _make_rpc2_rpyc(
        [
            ("start_4715545d", None, "Is this your first time playing?", "day_0.rpy", 10),
            ("start_9911aabb", "alex", "Welcome back!", "day_0.rpy", 12),
        ]
    )
    day0 = tmp_path / "day_0.rpyc"
    day0.write_bytes(day0_bytes)

    res = extract_from_rpyc_file(day0, "day_0.rpy")
    assert len(res.dialogues) == 2
    assert res.dialogues[0].identifier == "start_4715545d"
    assert "first time playing" in res.dialogues[0].what
    assert res.dialogues[1].who == "alex"


def test_renpy7_py2_rpyc_and_translate_string_extraction(tmp_path: Path):
    dlg_rpyc = _make_rpc2_rpyc(
        [("day_10_e3624ff6", "n", "Morning arrives.", "d10.rpy", 4)]
    )
    str_rpyc = _make_rpc2_rpyc(
        [],
        translate_strings=[
            ("Назад", "Back", "screens.rpy", 15),
            ("Настройки", "Preferences", "screens.rpy", 18),
        ],
    )
    rpa_path = _make_rpa(
        tmp_path / "archive.rpa",
        {
            "d10.rpyc": dlg_rpyc,
            "tl/english/screens.rpyc": str_rpyc,
        },
    )
    ar = RpaArchive(rpa_path)
    res_dlg = extract_from_rpyc_bytes(ar.read_bytes("d10.rpyc"), "d10.rpy")
    assert len(res_dlg.dialogues) == 1
    assert res_dlg.dialogues[0].identifier == "day_10_e3624ff6"

    res_str = extract_from_rpyc_bytes(ar.read_bytes("tl/english/screens.rpyc"), "screens.rpy")
    assert len(res_str.translate_strings) == 2
    assert any(s.translated == "Back" for s in res_str.translate_strings)


def _make_minimal_ascii_ttf() -> bytes:
    """Sadece ASCII (0x20..0x7E) destekleyen, Türkçe glifsiz sahte TTF baytları."""
    # cmap fmt 4 with 1 real ASCII segment (0x0020..0x007E) + 0xFFFF sentinel
    start_codes = [0x0020, 0xFFFF]
    end_codes = [0x007E, 0xFFFF]
    id_deltas = [0, 1]
    id_range = [0, 0]
    seg_count = len(start_codes)
    subtable = bytearray(struct.pack(">HHHHHHH", 4, 16 + 8 * seg_count, 0, seg_count * 2, 4, 1, 0))
    for v in end_codes:
        subtable.extend(struct.pack(">H", v))
    subtable.extend(struct.pack(">H", 0))  # reservedPad
    for v in start_codes:
        subtable.extend(struct.pack(">H", v))
    for v in id_deltas:
        subtable.extend(struct.pack(">h", v))
    for v in id_range:
        subtable.extend(struct.pack(">H", v))

    cmap = bytearray(struct.pack(">HH", 0, 1))
    cmap.extend(struct.pack(">HHI", 3, 1, 12))
    cmap.extend(subtable)

    header = bytearray(struct.pack(">IHHHH", 0x00010000, 1, 16, 0, 0))
    cmap_offset = len(header) + 16
    header.extend(struct.pack(">4sIII", b"cmap", 0, cmap_offset, len(cmap)))
    header.extend(cmap)
    return bytes(header)


def test_list_available_turkish_fonts_and_resolve(tmp_path: Path):
    fonts = list_available_turkish_fonts()
    assert len(fonts) >= 1
    for item in fonts:
        assert Path(item["path"]).is_file()
        assert item["style"] in ("sans", "serif")

    # Türkçe glifi eksik özel font reddedilmeli
    bad_ttf = tmp_path / "AsciiOnly.ttf"
    bad_ttf.write_bytes(_make_minimal_ascii_ttf())
    with pytest.raises(ValueError, match="Türkçe karakterleri eksik"):
        resolve_turkish_font(bad_ttf)


def test_full_game_font_scan_and_3tier_injection(tmp_path: Path):
    game_dir = tmp_path / "FontTestGame" / "game"
    game_dir.mkdir(parents=True)
    bad_bytes = _make_minimal_ascii_ttf()

    # Hem gui.rpy'deki font hem gui.rpy dışı ekstra font Türkçe eksik
    (game_dir / "Steinem3.ttf").write_bytes(bad_bytes)
    (game_dir / "Playball.ttf").write_bytes(bad_bytes)
    (game_dir / "gui.rpy").write_text(
        'define gui.default_font = "Steinem3.ttf"\n'
        'define gui.name_font = "Steinem3.ttf"\n'
        'define gui.interface_font = "Steinem3.ttf"\n',
        encoding="utf-8",
    )
    (game_dir / "script.rpy").write_text('label start:\n    "Merhaba"\n', encoding="utf-8")

    frep = inspect_game_fonts(game_dir, gui_text=(game_dir / "gui.rpy").read_text(encoding="utf-8"))
    assert frep["needs_font_fix"] is True
    assert "Steinem3.ttf" in frep["unsupported_fonts"]
    assert "Playball.ttf" in frep["unsupported_fonts"]
    assert "gui.default_font" in frep["unsupported_gui_vars"]

    # apply_patch -> 3 katmanlı enjeksiyon + özel font seçimi
    available = list_available_turkish_fonts()
    chosen_font = available[-1]["path"] if len(available) > 1 else available[0]["path"]
    chosen_name = Path(chosen_font).name

    db = Storage(tmp_path / "test.db")
    rep = inspect_game(tmp_path / "FontTestGame")
    pid = db.upsert_project(rep, "test")
    db.sync_entries(
        pid,
        [TlEntry("script.rpy", "dialogue", "d1", 0, "script.rpy:2", None, "", "", "Hello", "Merhaba ığüşöç")],
    )

    res = apply_patch(db, pid, font_fix="auto", font_path=chosen_font)
    assert res["font_override"] is True
    assert res["font_file"] == f"tl/turkish/fonts/{chosen_name}"
    assert (game_dir / "tl" / "turkish" / "fonts" / chosen_name).is_file()
    assert res["offline_syntax_errors"] == []

    helper = (game_dir / PATCH_HELPER_FILE).read_text(encoding="utf-8")
    assert "config.font_replacement_map" in helper
    assert '"Steinem3.ttf"' in helper
    assert '"Playball.ttf"' in helper
    assert '"default_font"' in helper
    assert "style.default.font" in helper
    assert "translate turkish python:" in helper
    assert "translate None python:" in helper

