"""Güvenlik regresyon testleri (RCE, yol geçişi, CSRF/DNS rebinding, XSS, enjeksiyon)."""

from __future__ import annotations

import json
import os
import pickle
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from renpy_tr.engines.ollama import OllamaEngine, _validate_http_url, _validate_model_name
from renpy_tr.engines.openai_compat import OpenAICompatEngine
from renpy_tr.extractor import extract_game_entries
from renpy_tr.fonts import inspect_game_fonts
from renpy_tr.patcher import MANIFEST_NAME, PATCH_HELPER_FILE, apply_patch, export_zip, uninstall_patch
from renpy_tr.rpa import RpaArchive, RpaError
from renpy_tr.rpyc_reader import load_rpyc_ast
from renpy_tr.server import create_app
from renpy_tr.storage import Storage
from renpy_tr.tl_parser import TlEntry, serialize_tl_file


def _build_rpa_with_raw_index(dest: Path, raw_index_bytes: bytes, key: int = 0x12345678) -> Path:
    blob = bytearray(b" " * 64 + b"\n")
    idx_offset = len(blob)
    blob.extend(zlib.compress(raw_index_bytes))
    hdr = f"RPA-3.0 {idx_offset:016x} {key:08x}".encode("utf-8").ljust(64, b" ") + b"\n"
    blob[: len(hdr)] = hdr
    dest.write_bytes(bytes(blob))
    return dest


def _wrap_rpc2_slot2(pickled_bytes: bytes) -> bytes:
    slot2 = zlib.compress(pickled_bytes)
    start = 34
    return b"RENPY RPC2" + struct.pack("<III", 2, start, len(slot2)) + struct.pack("<III", 0, 0, 0) + slot2


class _ExploitOsSystem:
    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self):
        return (os.system, (f"touch '{self.marker}'",))


class _ExploitBuiltinsEval:
    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self):
        import builtins

        return (builtins.eval, (f"open({str(self.marker)!r}, 'w').write('pwn')",))


class _ExploitBuiltinsImport:
    def __reduce__(self):
        import builtins

        return (builtins.__import__, ("os",))


def test_rpa_rejects_malicious_pickle_payload(tmp_path: Path) -> None:
    marker_os = tmp_path / "rpa_os_pwned"
    p_os = _build_rpa_with_raw_index(tmp_path / "evil_os.rpa", pickle.dumps(_ExploitOsSystem(marker_os), protocol=2))
    with pytest.raises(RpaError):
        RpaArchive(p_os)
    assert not marker_os.exists()

    marker_eval = tmp_path / "rpa_eval_pwned"
    p_eval = _build_rpa_with_raw_index(
        tmp_path / "evil_eval.rpa", pickle.dumps(_ExploitBuiltinsEval(marker_eval), protocol=2)
    )
    with pytest.raises(RpaError):
        RpaArchive(p_eval)
    assert not marker_eval.exists()


def test_rpyc_rejects_dangerous_builtins_and_os_payloads(tmp_path: Path) -> None:
    marker_eval = tmp_path / "rpyc_eval_pwned"
    with pytest.raises(pickle.UnpicklingError):
        load_rpyc_ast(_wrap_rpc2_slot2(pickle.dumps(_ExploitBuiltinsEval(marker_eval), protocol=2)))
    assert not marker_eval.exists()

    with pytest.raises(pickle.UnpicklingError):
        load_rpyc_ast(_wrap_rpc2_slot2(pickle.dumps(_ExploitBuiltinsImport(), protocol=2)))

    marker_os = tmp_path / "rpyc_os_pwned"
    with pytest.raises(pickle.UnpicklingError):
        load_rpyc_ast(_wrap_rpc2_slot2(pickle.dumps(_ExploitOsSystem(marker_os), protocol=2)))
    assert not marker_os.exists()


def test_rpa_extract_blocks_path_traversal_and_prefix_bypass(tmp_path: Path) -> None:
    key = 0x11223344
    payload = b"evil content"
    blob = bytearray(b" " * 64 + b"\n")
    off = len(blob)
    blob.extend(payload)
    index = {
        "../escape.rpy": [(off ^ key, len(payload) ^ key, b"")],
        "/abs/escape.rpy": [(off ^ key, len(payload) ^ key, b"")],
        "../dest_sibling/escape.rpy": [(off ^ key, len(payload) ^ key, b"")],
        "safe/ok.rpy": [(off ^ key, len(payload) ^ key, b"")],
    }
    rpa_path = _build_rpa_with_raw_index(tmp_path / "trav.rpa", pickle.dumps(index, protocol=2), key=key)
    # _build_rpa_with_raw_index overwrites file; write real blob with payload
    idx_off = len(blob)
    blob.extend(zlib.compress(pickle.dumps(index, protocol=2)))
    hdr = f"RPA-3.0 {idx_off:016x} {key:08x}".encode("utf-8").ljust(64, b" ") + b"\n"
    blob[: len(hdr)] = hdr
    rpa_path.write_bytes(bytes(blob))

    dest = tmp_path / "dest"
    sibling = tmp_path / "dest_sibling"
    dest.mkdir()
    sibling.mkdir()

    extracted = RpaArchive(rpa_path).extract_matching(dest, extensions=(".rpy",))
    assert [p.relative_to(dest).as_posix() for p in extracted] == ["safe/ok.rpy"]
    assert not (tmp_path / "escape.rpy").exists()
    assert not (sibling / "escape.rpy").exists()


def test_uninstall_patch_blocks_manifest_arbitrary_delete(tmp_path: Path) -> None:
    outside_abs = tmp_path / "outside_important.txt"
    outside_abs.write_text("KEEP ME", encoding="utf-8")

    game_root = tmp_path / "Game"
    tl_dir = game_root / "game" / "tl" / "turkish"
    tl_dir.mkdir(parents=True)
    outside_rel = game_root / "important.txt"
    outside_rel.write_text("KEEP REL", encoding="utf-8")
    valid_tl = tl_dir / "script.rpy"
    valid_tl.write_text("# valid", encoding="utf-8")
    helper = game_root / "game" / PATCH_HELPER_FILE
    helper.write_text("# helper", encoding="utf-8")

    manifest = {
        "files": [
            "important.txt",
            "game/script.rpy",
            "../outside_important.txt",
            str(outside_abs),
            "game/tl/turkish/script.rpy",
            f"game/{PATCH_HELPER_FILE}",
        ]
    }
    (tl_dir / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")

    uninstall_patch(game_root)
    assert outside_abs.is_file()
    assert outside_rel.is_file()
    assert not valid_tl.exists()
    assert not helper.exists()


def test_apply_and_export_zip_block_file_rel_traversal(tmp_path: Path) -> None:
    game_root = tmp_path / "Game"
    (game_root / "game").mkdir(parents=True)
    (game_root / "game" / "script.rpy").write_text('label start:\n    "Hi"\n', encoding="utf-8")
    db = Storage(tmp_path / "db.sqlite")
    pid = db.upsert_project({"game_dir": str(game_root), "name": "Game"}, "test")
    db.sync_entries(
        pid,
        [TlEntry("../../evil.rpy", "dialogue", "d1", 0, "evil:1", None, "", "", "Hi", "Selam")],
    )

    with pytest.raises(ValueError, match="Güvensiz"):
        apply_patch(db, pid, font_fix="off")
    assert not (game_root / "evil.rpy").exists()

    with pytest.raises(ValueError, match="Güvensiz"):
        export_zip(db, pid, output_path=tmp_path / "out.zip", font_fix="off")


def test_fonts_blocks_path_traversal_read(tmp_path: Path) -> None:
    outside_font = tmp_path / "outside.ttf"
    outside_font.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 32)
    game_dir = tmp_path / "proj" / "game"
    game_dir.mkdir(parents=True)

    rep = inspect_game_fonts(game_dir, gui_text='define gui.text_font = "../../outside.ttf"\n')
    checked = [c for c in rep["checked"] if c["variable"] == "gui.text_font"]
    assert len(checked) == 1
    assert checked[0]["source"] == "missing"


def test_server_blocks_dns_rebinding_csrf_and_masks_api_key(tmp_path: Path) -> None:
    db_path = tmp_path / "sec.db"
    db = Storage(db_path)
    app = create_app(db)
    client = TestClient(app)

    if os.name == "posix":
        mode = db_path.stat().st_mode & 0o777
        assert mode == 0o600

    # DNS rebinding
    r_host = client.get("/api/projects", headers={"Host": "evil.example"})
    assert r_host.status_code == 403

    # Cross-origin CSRF
    r_origin = client.post(
        "/api/projects",
        json={"game_dir": str(tmp_path)},
        headers={"Origin": "https://evil.example"},
    )
    assert r_origin.status_code == 403

    r_sfs = client.post(
        "/api/projects",
        json={"game_dir": str(tmp_path)},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_sfs.status_code == 403

    # Security headers
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert r_root.headers.get("x-content-type-options") == "nosniff"
    assert r_root.headers.get("x-frame-options") == "DENY"
    assert r_root.headers.get("referrer-policy") == "no-referrer"
    assert "default-src 'self'" in r_root.headers.get("content-security-policy", "")

    # API key masking
    r_put = client.put("/api/settings", json={"api_key": "sk-test-secret", "font_fix": "auto"})
    assert r_put.status_code == 200
    assert r_put.json()["settings"]["api_key"] == ""
    assert r_put.json()["settings"]["api_key_set"] is True

    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    assert r_get.json()["settings"]["api_key"] == ""
    assert r_get.json()["settings"]["api_key_set"] is True

    # Boş api_key gönderilmesi mevcut anahtarı yanlışlıkla silmemeli
    r_keep = client.put("/api/settings", json={"api_key": "", "font_fix": "force"})
    assert r_keep.status_code == 200
    assert r_keep.json()["settings"]["api_key_set"] is True
    assert db.get_settings()["api_key"] == "sk-test-secret"

    # Açık clear_api_key ile temizlenebilmeli
    r_clear = client.put("/api/settings", json={"clear_api_key": True})
    assert r_clear.status_code == 200
    assert r_clear.json()["settings"]["api_key_set"] is False
    assert db.get_settings()["api_key"] == ""


def test_tl_parser_sanitizes_injection_newlines() -> None:
    entry = TlEntry(
        file_rel="script.rpy",
        kind="dialogue",
        translate_id="ok\ninit python:\n    import os",
        block_index=0,
        source_loc="script.rpy:1\ninit python:",
        speaker=None,
        prefix="",
        suffix="",
        source_text="Hello",
        translated_text="Merhaba",
    )
    out = serialize_tl_file([entry], language="turkish\ninit python:")
    for line in out.lstrip("\ufeff").splitlines():
        assert not line.startswith("init python:")


def test_ollama_and_openai_url_and_model_validation() -> None:
    with pytest.raises(ValueError):
        _validate_http_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        _validate_http_url("http://example.com:11434", loopback_only=True)
    with pytest.raises(ValueError):
        _validate_model_name("qwen2.5; rm -rf /")
    with pytest.raises(ValueError):
        _validate_model_name("--bad-flag")
    with pytest.raises(ValueError):
        OllamaEngine(model="bad;cmd")
    with pytest.raises(ValueError):
        OpenAICompatEngine(preset="custom", base_url="file:///etc/passwd")


def test_extract_no_native_exec_skips_launcher(tmp_path: Path) -> None:
    marker = tmp_path / "launcher_executed"
    game_root = tmp_path / "UntrustedGame"
    (game_root / "game").mkdir(parents=True)
    (game_root / "game" / "script.rpy").write_text('label start:\n    "Hello from script"\n', encoding="utf-8")
    launcher = game_root / "UntrustedGame.sh"
    launcher.write_text(f"#!/usr/bin/env bash\ntouch '{marker}'\n", encoding="utf-8")
    try:
        launcher.chmod(0o755)
    except OSError:
        pass

    res = extract_game_entries(game_root, allow_native_exec=False)
    assert not marker.exists()
    assert "python_ast" in res["method"]


def test_paths_frozen_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from renpy_tr import paths

    custom_dir = tmp_path / "custom_data"
    monkeypatch.setenv("RENPY_TR_DATA_DIR", str(custom_dir))
    assert paths.get_data_dir() == custom_dir
    assert paths.get_db_path() == custom_dir / "renpy_tr.db"
    assert paths.get_models_dir() == custom_dir / "models"
    assert paths.get_exports_dir() == custom_dir / "exports"
    assert paths.get_web_dir().is_dir()
