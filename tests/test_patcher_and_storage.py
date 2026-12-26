import zipfile
from pathlib import Path

from renpy_tr.patcher import apply_patch, export_zip, uninstall_patch
from renpy_tr.storage import Storage
from renpy_tr.tl_parser import TlEntry


def _make_mock_game(root: Path) -> Path:
    (root / "game").mkdir(parents=True)
    (root / "game" / "script.rpy").write_text('label start:\n    "Hello"\n', encoding="utf-8")
    (root / "game" / "gui.rpy").write_text('define gui.text_font = "DejaVuSans.ttf"\n', encoding="utf-8")
    return root


def test_incremental_sync_and_patch_lifecycle(tmp_path: Path):
    game_root = _make_mock_game(tmp_path / "MockGame")
    db = Storage(tmp_path / "test.db")

    report = {
        "game_dir": str(game_root),
        "name": "MockGame",
        "version": "1.0",
        "renpy_version": "8.5.3",
        "characters": [],
        "fonts": {"turkish_supported": True, "needs_font_fix": False},
    }
    pid = db.upsert_project(report, "native_shadow")

    e1 = TlEntry("script.rpy", "dialogue", "start_111", 0, "game/script.rpy:2", None, "", "", "Hello", "")
    e2 = TlEntry("screens.rpy", "string", "strings", 0, "game/screens.rpy:5", None, "", "", "Start", "")
    db.sync_entries(pid, [e1, e2])

    pending = db.get_pending_entries(pid)
    assert len(pending) == 2
    db.update_translations_batch(
        [
            (pending[0]["id"], "Merhaba", "translated", "google", [], 0),
            (pending[1]["id"], "Başla", "translated", "google", [], 0),
        ]
    )

    # Sürüm 1.1 güncellemesi: eski çeviriler korunmalı, sadece yeni satır pending olmalı
    e3 = TlEntry("script.rpy", "dialogue", "start_222", 0, "game/script.rpy:3", None, "", "", "New line", "")
    sync = db.sync_entries(pid, [e1, e2, e3])
    assert sync["preserved"] == 2
    assert sync["added"] == 1

    # Yama uygula
    applied = apply_patch(db, pid, default_turkish=True, font_fix="auto", add_hotkey=True)
    assert applied["files_written"] >= 3
    helper_path = game_root / "game" / "zz_renpy_tr_patch.rpy"
    assert helper_path.is_file()
    helper_txt = helper_path.read_text(encoding="utf-8")
    assert "init 1600 python:" in helper_txt
    assert "_renpy_tr_lang_initialized" in helper_txt
    assert (game_root / "game" / "tl" / "turkish" / "script.rpy").is_file()

    # ZIP dışa aktar
    zip_path = export_zip(db, pid, output_path=tmp_path / "out.zip")
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "game/zz_renpy_tr_patch.rpy" in names
        assert "game/tl/turkish/script.rpy" in names
        assert "KURULUM_BENI_OKU.txt" in names

    # Yamayı kaldır ve orijinal klasörün tertemiz kaldığını doğrula
    uninstall_patch(game_root)
    assert not (game_root / "game" / "zz_renpy_tr_patch.rpy").exists()
    assert not (game_root / "game" / "tl").exists()
    assert (game_root / "game" / "script.rpy").is_file()


def test_uninstall_removes_compiled_rpyc_and_manifestless_turkish_patch(tmp_path: Path):
    game_root = _make_mock_game(tmp_path / "UninstallGame")
    db = Storage(tmp_path / "test_uninstall.db")
    pid = db.upsert_project(
        {
            "game_dir": str(game_root),
            "name": "UninstallGame",
            "version": "1.0",
            "renpy_version": "8.5.3",
            "characters": [],
            "fonts": {"turkish_supported": True, "needs_font_fix": False},
        },
        "native_shadow",
    )
    db.sync_entries(pid, [TlEntry("script.rpy", "dialogue", "s1", 0, "script.rpy:2", None, "", "", "Hello", "Merhaba")])
    apply_patch(db, pid, font_fix="off")

    # Oyun açıldıktan sonra Ren'Py'nin ürettiği .rpyc, font ve kardeş dil klasörünü simüle et
    tl_tr = game_root / "game" / "tl" / "turkish"
    (game_root / "game" / "zz_renpy_tr_patch.rpyc").write_bytes(b"RENPY RPC2")
    (tl_tr / "script.rpyc").write_bytes(b"RENPY RPC2")
    (tl_tr / "fonts").mkdir(parents=True, exist_ok=True)
    (tl_tr / "fonts" / "extra.ttf").write_bytes(b"TTF")
    (game_root / "game" / "tl" / "english").mkdir(parents=True, exist_ok=True)
    (game_root / "game" / "tl" / "english" / "keep.rpy").write_text("# other lang", encoding="utf-8")

    assert db.get_project(pid)["report"]["patch_installed"] is True

    res = uninstall_patch(game_root)
    assert res["removed_files"] >= 5
    assert not (game_root / "game" / "zz_renpy_tr_patch.rpy").exists()
    assert not (game_root / "game" / "zz_renpy_tr_patch.rpyc").exists()
    assert not tl_tr.exists()
    assert (game_root / "game" / "tl" / "english" / "keep.rpy").is_file()
    assert (game_root / "game" / "script.rpy").is_file()
    assert db.get_project(pid)["report"]["patch_installed"] is False

    # ZIP ile manuel kurulmuş (manifestsiz) tl/turkish kurulumunu da tamamen kaldırmalı
    (game_root / "game" / "zz_renpy_tr_patch.rpy").write_text("# zip helper", encoding="utf-8")
    (tl_tr / "nested").mkdir(parents=True, exist_ok=True)
    (tl_tr / "nested" / "script.rpy").write_text("# zip tl", encoding="utf-8")
    assert db.get_project(pid)["report"]["patch_installed"] is True

    res2 = uninstall_patch(game_root)
    assert res2["removed_files"] == 2
    assert not tl_tr.exists()
    assert not (game_root / "game" / "zz_renpy_tr_patch.rpy").exists()
    assert (game_root / "game" / "tl" / "english" / "keep.rpy").is_file()


def test_reset_project_translations_and_tm_isolation(tmp_path: Path):
    from fastapi.testclient import TestClient
    from renpy_tr.server import create_app

    g1 = _make_mock_game(tmp_path / "GameOne")
    g2 = _make_mock_game(tmp_path / "GameTwo")
    db = Storage(tmp_path / "test_reset.db")

    pid1 = db.upsert_project(
        {
            "game_dir": str(g1),
            "name": "GameOne",
            "version": "1.0",
            "renpy_version": "8.5.3",
            "characters": [],
            "fonts": {"turkish_supported": True, "needs_font_fix": False},
        },
        "native_shadow",
    )
    pid2 = db.upsert_project(
        {
            "game_dir": str(g2),
            "name": "GameTwo",
            "version": "1.0",
            "renpy_version": "8.5.3",
            "characters": [],
            "fonts": {"turkish_supported": True, "needs_font_fix": False},
        },
        "native_shadow",
    )

    e_shared = TlEntry("script.rpy", "dialogue", "d_shared", 0, "script.rpy:1", None, "", "", "Shared line", "")
    e_g1_tr = TlEntry("script.rpy", "dialogue", "d_g1_tr", 0, "script.rpy:2", None, "", "", "Unique machine line", "")
    e_g1_rev = TlEntry("script.rpy", "dialogue", "d_g1_rev", 0, "script.rpy:3", None, "", "", "Manual reviewed line", "")
    e_g2_only = TlEntry("script.rpy", "dialogue", "d_g2_only", 0, "script.rpy:4", None, "", "", "Other game line", "")

    db.sync_entries(pid1, [e_shared, e_g1_tr, e_g1_rev])
    db.sync_entries(pid2, [e_shared, e_g2_only])

    p1_rows = db.get_pending_entries(pid1)
    p2_rows = db.get_pending_entries(pid2)
    db.update_translations_batch(
        [
            (p1_rows[0]["id"], "Paylaşılan eski", "translated", "google", [], 0),
            (p1_rows[1]["id"], "Eski makine çevirisi", "translated", "google", [], 0),
            (p1_rows[2]["id"], "Elle onaylanmış satır", "reviewed", "manual", [], 0),
            (p2_rows[0]["id"], "Paylaşılan diğer oyun", "translated", "google", [], 0),
            (p2_rows[1]["id"], "İkinci oyun satırı", "translated", "google", [], 0),
        ],
        save_tm=True,
    )

    # 1. Adım: keep_reviewed=True -> yalnızca makine satırları ve yalnız GameOne'a ait TM silinir
    res1 = db.reset_project_translations(pid1, keep_reviewed=True, clear_tm=True)
    assert res1["reset_entries"] == 2
    assert res1["kept_reviewed"] == 1
    assert res1["cleared_tm"] == 1  # Yalnız "Unique machine line" TM'den silinmeli; Shared ve Manual kalmalı

    # sync_entries sonrası GameOne'da Manual korunur, Unique temizlenmiş olduğu için TM'den gelmez
    sync1 = db.sync_entries(pid1, [e_g1_tr, e_g1_rev])
    assert sync1["preserved"] == 1
    assert sync1["from_tm"] == 0

    # GameTwo ve ortak TM bozulmamış olmalı
    p2_after = db.get_project(pid2)
    assert p2_after["stats"]["done"] == 2

    # 2. Adım: API üzerinden tam sıfırlama (keep_reviewed=False, clear_tm=True)
    client = TestClient(create_app(db))
    resp = client.post(f"/api/projects/{pid1}/reset-translations", json={"keep_reviewed": False, "clear_tm": True})
    assert resp.status_code == 200
    body = resp.json()
    assert body["reset"]["reset_entries"] == 2
    assert body["reset"]["kept_reviewed"] == 0
    assert body["project"]["stats"]["done"] == 0
    assert body["project"]["stats"]["pending"] == 2
    assert db.get_pending_entries(pid1) != []
    sync2 = db.sync_entries(pid1, [e_g1_tr, e_g1_rev])
    assert sync2["preserved"] == 0
    assert sync2["from_tm"] == 0
