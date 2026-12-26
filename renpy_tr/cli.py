"""Komut satırı arayüzü (CLI) — gui (varsayılan), web, inspect, extract, translate, qa, apply, uninstall, export-zip, lint, download-nmt."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import webbrowser
from pathlib import Path

import uvicorn

from .engines.local_nmt import NMT_MODELS, ensure_model_downloaded
from .extractor import extract_game_entries
from .inspector import inspect_game
from .patcher import (
    apply_patch,
    export_zip,
    import_captured_strings,
    uninstall_patch,
    verify_with_renpy,
)
from .server import create_app
from .storage import Storage
from .translator_service import TranslationService


def _ensure_project(storage: Storage, game_dir: str) -> dict:
    proj = storage.get_project_by_dir(game_dir)
    if proj:
        return proj
    extracted = extract_game_entries(game_dir, "turkish")
    pid = storage.upsert_project(extracted["report"], extracted["method"])
    storage.sync_entries(pid, extracted["entries"])
    storage.seed_glossary_from_characters(pid, extracted["report"].get("characters", []))
    return storage.get_project(pid)


def _ensure_utf8_stdio() -> None:
    """Windows konsollarında (cp1252/cp1254) Türkçe karakterlerde UnicodeEncodeError olmasını önler."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        prog="renpy-ceviri",
        description="Ren'Py görsel romanlarını Türkçeye çeviren KDE Plasma masaüstü uygulaması (varsayılan), CLI ve yerel Web aracı",
    )
    sub = parser.add_subparsers(dest="cmd", required=False)

    sub.add_parser("gui", help="KDE Plasma yerel Tkinter masaüstü arayüzünü başlat (varsayılan)")

    p_web = sub.add_parser("web", help="Yerel Web arayüzünü başlat")
    p_web.add_argument("--host", default="127.0.0.1")
    p_web.add_argument("--port", type=int, default=8765)
    p_web.add_argument("--no-browser", action="store_true")

    p_ins = sub.add_parser("inspect", help="Oyunu salt-okunur analiz et")
    p_ins.add_argument("game_dir")

    p_ext = sub.add_parser("extract", help="Oyun metinlerini çıkar ve veritabanına kaydet")
    p_ext.add_argument("game_dir")
    p_ext.add_argument(
        "--deep-scan",
        action="store_true",
        help="Derin tarama: Python gömülü bildirimler, tooltip ve renpy.say dizgelerini de çıkar",
    )
    p_ext.add_argument(
        "--no-native-exec",
        action="store_true",
        help="Oyunun .sh dosyasını çalıştırmadan yalnız salt-Python AST çıkarıcısını kullan",
    )

    p_tr = sub.add_parser("translate", help="Bekleyen satırları Türkçeye çevir")
    p_tr.add_argument("game_dir")
    p_tr.add_argument(
        "--engine",
        default="google",
        choices=["google", "local_nmt", "ollama", "gemini", "groq", "openrouter", "custom"],
    )
    p_tr.add_argument("--workers", type=int, default=6)
    p_tr.add_argument("--batch-size", type=int, default=None)
    p_tr.add_argument("--model", default="")
    p_tr.add_argument("--source-lang", default="eng_Latn")
    p_tr.add_argument("--api-key", default="")
    p_tr.add_argument("--base-url", default="")

    p_dl = sub.add_parser("download-nmt", help="Lokal GPU NMT (CTranslate2) modelini indir")
    p_dl.add_argument("model", choices=list(NMT_MODELS.keys()))

    p_qa = sub.add_parser("qa", help="Tüm çevirileri QA'dan geçir")
    p_qa.add_argument("game_dir")
    p_qa.add_argument("--fix", action="store_true", help="Tespit edilen hataları otomatik onar")

    p_app = sub.add_parser("apply", help="Türkçe yamayı oyun klasörüne uygula")
    p_app.add_argument("game_dir")
    p_app.add_argument("--no-default-tr", action="store_true")
    p_app.add_argument("--no-hotkey", action="store_true")
    p_app.add_argument("--no-runtime-hook", action="store_true", help="Dinamik arayüz/bilgisayar runtime kancasını kapat")
    p_app.add_argument("--live-capture", action="store_true", help="Oyun içi Canlı Yakalama modunu açık başlat")
    p_app.add_argument("--font-fix", default="auto", choices=["auto", "force", "off"])
    p_app.add_argument("--font-path", default=None, help="Özel Türkçe destekli .ttf/.otf font dosyası yolu")

    p_cap = sub.add_parser("import-captured", help="Oyun içi Canlı Yakalama ile toplanan metinleri projeye aktar")
    p_cap.add_argument("game_dir")
    p_cap.add_argument("--clear", action="store_true", help="İçe aktarma sonrası _renpy_tr_missed.jsonl dosyasını temizle")

    p_uni = sub.add_parser("uninstall", help="Türkçe yamayı oyundan kaldır")
    p_uni.add_argument("game_dir")

    p_rst = sub.add_parser("reset", help="Veritabanındaki proje çevirilerini sıfırla (baştan çeviri için)")
    p_rst.add_argument("game_dir")
    p_rst.add_argument("--keep-reviewed", action="store_true", help="Elle onaylanmış (reviewed) satırları koru")
    p_rst.add_argument("--keep-tm", action="store_true", help="Çeviri belleği (TM) önbelleğini temizleme")

    p_zip = sub.add_parser("export-zip", help="Paylaşılabilir .zip yama paketi oluştur")
    p_zip.add_argument("game_dir")
    p_zip.add_argument("-o", "--output", default=None)
    p_zip.add_argument("--no-runtime-hook", action="store_true", help="Dinamik arayüz/bilgisayar runtime kancasını kapat")
    p_zip.add_argument("--font-fix", default="auto", choices=["auto", "force", "off"])
    p_zip.add_argument("--font-path", default=None, help="Özel Türkçe destekli .ttf/.otf font dosyası yolu")

    p_lint = sub.add_parser("lint", help="Oyunun kendi Ren'Py motoruyla lint doğrulaması çalıştır")
    p_lint.add_argument("game_dir")

    args = parser.parse_args(argv)

    if args.cmd in (None, "gui"):
        from .gui.app import launch_gui

        launch_gui()
        return 0

    storage = Storage()

    if args.cmd == "web":
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print(
                "Uyarı: Yerel web arayüzü loopback dışı bir adrese açılıyor; "
                "kimlik doğrulama yoktur ve Host başlığı kontrolü loopback dışı istekleri engeller.",
                file=sys.stderr,
            )
        app = create_app(storage)
        url = f"http://{args.host}:{args.port}"
        if not args.no_browser:
            webbrowser.open(url)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.cmd == "inspect":
        report = inspect_game(args.game_dir)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "extract":
        extracted = extract_game_entries(
            args.game_dir,
            "turkish",
            deep_scan=args.deep_scan,
            allow_native_exec=not args.no_native_exec,
        )
        report = extracted["report"]
        pid = storage.upsert_project(report, extracted["method"])
        sync = storage.sync_entries(pid, extracted["entries"])
        storage.seed_glossary_from_characters(pid, report.get("characters", []))
        proj = storage.get_project(pid)
        print(f"Proje ID: {pid} | {proj['name']} | Yöntem: {extracted['method']}")
        print(f"İstatistik: {proj['stats']} | Senkron: {sync} | Atlanan teknik: {extracted['skipped_technical']}")
        return 0

    if args.cmd == "download-nmt":
        path = ensure_model_downloaded(args.model)
        print(f"Lokal NMT modeli hazır: {args.model} -> {path}")
        return 0

    if args.cmd == "translate":
        proj = _ensure_project(storage, args.game_dir)
        service = TranslationService(storage)
        cfg = {}
        if args.model:
            cfg["model"] = args.model
        if args.source_lang:
            cfg["source_lang"] = args.source_lang
        if args.api_key:
            cfg["api_key"] = args.api_key
        if args.base_url:
            cfg["base_url"] = args.base_url

        last_print = [0]

        def on_prog(job) -> None:
            if job.done - last_print[0] >= 100 or job.done == job.total:
                last_print[0] = job.done
                pct = (job.done / max(1, job.total)) * 100
                print(f"[{job.done}/{job.total}] %{pct:.1f} tamamlandı (hata: {job.errors})", flush=True)

        res = asyncio.run(
            service.run_blocking(
                int(proj["id"]),
                engine_name=args.engine,
                workers=args.workers,
                batch_size=args.batch_size,
                engine_config=cfg,
                progress_cb=on_prog,
            )
        )
        print("Çeviri tamamlandı:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "qa":
        proj = _ensure_project(storage, args.game_dir)
        service = TranslationService(storage)
        res = asyncio.run(service.run_qa(int(proj["id"]), auto_fix=args.fix))
        print("QA sonucu:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "apply":
        proj = _ensure_project(storage, args.game_dir)
        res = apply_patch(
            storage,
            int(proj["id"]),
            default_turkish=not args.no_default_tr,
            font_fix=args.font_fix,
            add_hotkey=not args.no_hotkey,
            font_path=args.font_path,
            runtime_ui_hook=not args.no_runtime_hook,
            live_capture=bool(args.live_capture),
        )
        print("Yama uygulandı:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "import-captured":
        proj = _ensure_project(storage, args.game_dir)
        res = import_captured_strings(storage, int(proj["id"]), clear_file=bool(args.clear))
        print("Yakalanan metinler aktarıldı:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "uninstall":
        res = uninstall_patch(args.game_dir)
        print("Yama kaldırıldı:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "reset":
        proj = storage.get_project_by_dir(args.game_dir)
        if not proj:
            print(f"Hata: Veritabanında proje bulunamadı: {args.game_dir}", file=sys.stderr)
            return 1
        res = storage.reset_project_translations(
            int(proj["id"]),
            keep_reviewed=bool(args.keep_reviewed),
            clear_tm=not bool(args.keep_tm),
        )
        print("Çeviriler sıfırlandı:", json.dumps(res, ensure_ascii=False))
        return 0

    if args.cmd == "export-zip":
        proj = _ensure_project(storage, args.game_dir)
        zip_path = export_zip(
            storage,
            int(proj["id"]),
            output_path=args.output,
            font_fix=args.font_fix,
            font_path=args.font_path,
            runtime_ui_hook=not args.no_runtime_hook,
        )
        print(f"ZIP oluşturuldu: {zip_path}")
        return 0

    if args.cmd == "lint":
        res = verify_with_renpy(args.game_dir)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if not res.get("patch_errors") else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
