"""FastAPI yerel Web UI sunucusu ve REST API."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .engines.local_nmt import check_local_nmt_status, ensure_model_downloaded
from .engines.ollama import check_ollama_status, pull_ollama_model, start_ollama_service
from .engines.openai_compat import API_PRESETS
from .extractor import extract_game_entries
from .fonts import list_available_turkish_fonts
from .inspector import inspect_game
from .patcher import (
    MISSED_CAPTURE_FILE,
    apply_patch,
    export_zip,
    get_captured_missed_count,
    import_captured_strings,
    uninstall_patch,
    verify_with_renpy,
)
from .paths import get_default_downloads_dir, get_web_dir
from .storage import Storage
from .tags import validate_entry
from .translator_service import TranslationService, build_engine
from .engines.base import TranslationItem

WEB_DIR = get_web_dir()

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
_ALLOWED_ORIGIN_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _extract_hostname(host_header: str) -> str:
    raw = (host_header or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    if raw.count(":") == 1:
        return raw.rsplit(":", 1)[0]
    return raw


def _public_settings(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw)
    out["api_key_set"] = bool(out.get("api_key"))
    out["api_key"] = ""
    return out


class InspectReq(BaseModel):
    game_dir: str


class CreateProjectReq(BaseModel):
    game_dir: str
    deep_scan: bool = False


class ReextractReq(BaseModel):
    deep_scan: bool = False


class EntryUpdateReq(BaseModel):
    translated_text: str
    status: str = "reviewed"


class RetranslateReq(BaseModel):
    engine: str = "google"
    engine_config: dict[str, Any] = {}


class GlossaryReq(BaseModel):
    source_term: str
    target_term: str
    mode: str = "preserve"
    note: str = ""


class TranslateStartReq(BaseModel):
    engine: str = "google"
    workers: int = 6
    batch_size: int | None = None
    include_errors: bool = True
    auto_apply: bool = False
    engine_config: dict[str, Any] = {}


class QaReq(BaseModel):
    auto_fix: bool = False


class ResetTranslationsReq(BaseModel):
    keep_reviewed: bool = False
    clear_tm: bool = True


class OllamaStartReq(BaseModel):
    base_url: str = "http://127.0.0.1:11434"


class OllamaPullReq(BaseModel):
    model: str
    base_url: str = "http://127.0.0.1:11434"


class ApplyReq(BaseModel):
    default_turkish: bool = True
    font_fix: str = "auto"
    add_hotkey: bool = True
    font_path: str | None = None
    runtime_ui_hook: bool = True
    live_capture: bool = False


class ImportCapturedReq(BaseModel):
    clear: bool = False


def create_app(storage: Storage | None = None) -> FastAPI:
    db = storage or Storage()
    service = TranslationService(db)
    app = FastAPI(title="Ren'Py Türkçe Çeviri Motoru", version="0.1.0")

    @app.middleware("http")
    async def security_guard(request: Request, call_next):
        host = _extract_hostname(request.headers.get("host", ""))
        if host and host not in _ALLOWED_HOSTS:
            return JSONResponse({"detail": "Geçersiz Host başlığı"}, status_code=403)

        if request.url.path.startswith("/api/"):
            sec_fetch_site = request.headers.get("sec-fetch-site", "").lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse({"detail": "Çapraz site API isteği reddedildi"}, status_code=403)
            origin = request.headers.get("origin", "").strip()
            if origin:
                origin_host = (urlparse(origin).hostname or "").lower()
                if origin_host not in _ALLOWED_ORIGIN_HOSTS:
                    return JSONResponse({"detail": "Geçersiz Origin başlığı"}, status_code=403)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path == "/":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "frame-ancestors 'none'"
            )
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, must-revalidate"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/api/engines/status")
    async def engines_status() -> dict:
        settings = db.get_settings()
        ollama = await check_ollama_status(settings.get("ollama_url", "http://127.0.0.1:11434"))
        local_nmt = await asyncio.to_thread(check_local_nmt_status)
        return {
            "google": {
                "ready": True,
                "label": "Google Translate (Ücretsiz, Kurulumsuz)",
                "note": "Ek kurulum veya anahtar gerektirmez; sansürsüz çalışır.",
            },
            "local_nmt": local_nmt,
            "ollama": ollama,
            "api_presets": API_PRESETS,
        }

    @app.post("/api/engines/local-nmt/download")
    async def download_local_nmt_model(payload: dict[str, Any]) -> dict:
        model_key = str(payload.get("model") or "opus-en-tr")
        try:
            await asyncio.to_thread(ensure_model_downloaded, model_key)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"local_nmt": await asyncio.to_thread(check_local_nmt_status)}

    @app.post("/api/engines/ollama/start")
    async def ollama_start(req: OllamaStartReq | None = None) -> dict:
        url = req.base_url if req else "http://127.0.0.1:11434"
        try:
            res = await start_ollama_service(url)
            return {"ollama": await check_ollama_status(url), "result": res}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/engines/ollama/pull")
    async def ollama_pull(req: OllamaPullReq) -> dict:
        try:
            res = await pull_ollama_model(req.model, base_url=req.base_url)
            return {"ollama": await check_ollama_status(req.base_url), "result": res}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/scan-games")
    async def scan_games() -> dict:
        candidates: list[dict] = []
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

        def scan_root(base: Path, depth: int) -> None:
            if depth > 2 or not base.is_dir():
                return
            try:
                children = sorted(base.iterdir())
            except PermissionError:
                return
            for child in children:
                if not child.is_dir() or child.name.startswith(".") or child.name in skip_names:
                    continue
                resolved = str(child.resolve())
                if (child / "game").is_dir():
                    if resolved not in seen:
                        seen.add(resolved)
                        candidates.append({"name": child.name, "path": resolved})
                elif depth < 2:
                    scan_root(child, depth + 1)

        for r in roots:
            scan_root(r, 1)
        return {"games": candidates}

    @app.get("/api/browse-dir")
    async def browse_dir(path: str = "") -> dict:
        home = Path.home()
        default_dir = get_default_downloads_dir()
        target = Path(path).expanduser().resolve() if path else default_dir.resolve()
        if not target.is_dir():
            target = default_dir.resolve()

        bookmarks: list[dict] = []
        seen_bm: set[str] = set()
        for label, p in [
            ("İndirilenler", home / "İndirilenler"),
            ("Downloads", home / "Downloads"),
            ("Masaüstü", home / "Masaüstü"),
            ("Desktop", home / "Desktop"),
            ("Belgeler", home / "Belgeler"),
            ("Documents", home / "Documents"),
            ("Games", home / "Games"),
            ("Ev", home),
        ]:
            if p.is_dir():
                rp = str(p.resolve())
                if rp not in seen_bm:
                    seen_bm.add(rp)
                    bookmarks.append({"label": label, "path": rp})

        dirs: list[dict] = []
        try:
            for item in sorted(target.iterdir(), key=lambda x: x.name.lower()):
                if not item.is_dir() or item.name.startswith("."):
                    continue
                dirs.append(
                    {
                        "name": item.name,
                        "path": str(item.resolve()),
                        "is_renpy_game": (item / "game").is_dir(),
                    }
                )
        except PermissionError:
            pass

        parent = str(target.parent) if target.parent != target else None
        return {
            "current": str(target),
            "parent": parent,
            "is_renpy_game": (target / "game").is_dir(),
            "bookmarks": bookmarks,
            "dirs": dirs,
        }

    @app.post("/api/pick-folder")
    async def pick_folder(payload: dict[str, Any] | None = None) -> dict:
        if sys.platform != "linux":
            return {"supported": False, "path": "", "cancelled": True}
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return {"supported": False, "path": "", "cancelled": True}

        start = str((payload or {}).get("start_dir") or get_default_downloads_dir())
        if not Path(start).is_dir():
            start = str(Path.home())

        kdialog = shutil.which("kdialog")
        zenity = shutil.which("zenity")
        if not kdialog and not zenity:
            return {"supported": False, "path": "", "cancelled": True}

        def _run_dialog() -> dict:
            try:
                if zenity:
                    cmd = [zenity, "--file-selection", "--directory", f"--filename={start}/", "--title=Ren'Py Oyun Klasörü Seçin"]
                else:
                    cmd = [kdialog, "--getexistingdirectory", start, "--title", "Ren'Py Oyun Klasörü Seçin"]
                proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
                chosen = (proc.stdout or "").strip()
                if proc.returncode == 0 and chosen:
                    return {"supported": True, "path": chosen, "cancelled": False}
                return {"supported": True, "path": "", "cancelled": True}
            except Exception as exc:
                return {"supported": False, "path": "", "cancelled": True, "error": str(exc)}

        return await asyncio.to_thread(_run_dialog)

    @app.get("/api/projects")
    async def list_projects() -> dict:
        return {"projects": db.list_projects()}

    @app.post("/api/projects/inspect")
    async def inspect_endpoint(req: InspectReq) -> dict:
        try:
            return await asyncio.to_thread(inspect_game, req.game_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/projects")
    async def create_or_extract_project(req: CreateProjectReq) -> dict:
        try:
            extracted = await asyncio.to_thread(
                extract_game_entries, req.game_dir, "turkish", deep_scan=req.deep_scan
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        report = extracted["report"]
        pid = db.upsert_project(report, extracted["method"])
        sync_info = db.sync_entries(pid, extracted["entries"])
        db.seed_glossary_from_characters(pid, report.get("characters", []))
        return {"project": db.get_project(pid), "sync": sync_info}

    @app.post("/api/projects/{project_id}/reextract")
    async def reextract_project(project_id: int, req: ReextractReq | None = None) -> dict:
        proj = db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        deep = bool(req.deep_scan) if req else False
        extracted = await asyncio.to_thread(
            extract_game_entries, proj["game_dir"], "turkish", deep_scan=deep
        )
        db.upsert_project(extracted["report"], extracted["method"])
        sync_info = db.sync_entries(project_id, extracted["entries"])
        return {"project": db.get_project(project_id), "sync": sync_info}

    @app.post("/api/projects/{project_id}/reset-translations")
    async def reset_project_translations(
        project_id: int, req: ResetTranslationsReq | None = None
    ) -> dict:
        if not db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        if service.get_job_status(project_id).get("status") == "running":
            raise HTTPException(status_code=409, detail="Önce devam eden çeviriyi duraklatın.")
        opts = req or ResetTranslationsReq()
        res = db.reset_project_translations(
            project_id,
            keep_reviewed=opts.keep_reviewed,
            clear_tm=opts.clear_tm,
        )
        return {"reset": res, "project": db.get_project(project_id)}

    @app.delete("/api/projects/{project_id}")
    async def delete_project(project_id: int) -> dict:
        db.delete_project(project_id)
        return {"deleted": True}

    @app.get("/api/projects/{project_id}/entries")
    async def get_entries(
        project_id: int,
        file_rel: str = "",
        status: str = "",
        kind: str = "",
        qa_only: bool = False,
        q: str = "",
        page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=200),
    ) -> dict:
        if not db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        return db.get_entries_paginated(
            project_id,
            file_rel=file_rel,
            status=status,
            kind=kind,
            qa_only=qa_only,
            q=q,
            page=page,
            page_size=page_size,
        )

    @app.patch("/api/entries/{entry_id}")
    async def update_entry(entry_id: int, req: EntryUpdateReq) -> dict:
        entry = db.get_entry(entry_id)
        if not entry:
            raise HTTPException(status_code=404, detail="Satır bulunamadı")
        issues = validate_entry(entry["source_text"], req.translated_text)
        has_err = 1 if any(i["severity"] == "error" for i in issues) else 0
        db.update_translations_batch(
            [(entry_id, req.translated_text, req.status, "manual", issues, has_err)],
            save_tm=True,
        )
        return {"entry": db.get_entry(entry_id)}

    @app.post("/api/entries/{entry_id}/retranslate")
    async def retranslate_entry(entry_id: int, req: RetranslateReq) -> dict:
        entry = db.get_entry(entry_id)
        if not entry:
            raise HTTPException(status_code=404, detail="Satır bulunamadı")
        engine = build_engine(req.engine, req.engine_config)
        glossary = db.get_glossary(int(entry["project_id"]))
        check_src = (entry.get("translate_hint") or "").strip() or entry["source_text"]
        try:
            res_list = await engine.translate_batch(
                [TranslationItem(id=entry_id, source_text=check_src, speaker=entry.get("speaker"))],
                glossary=glossary,
            )
        finally:
            close_fn = getattr(engine, "close", None)
            if callable(close_fn):
                await close_fn()
        res = res_list[0]
        if res.error and not res.translated_text:
            raise HTTPException(status_code=500, detail=res.error)
        issues = validate_entry(check_src, res.translated_text)
        has_err = 1 if any(i["severity"] == "error" for i in issues) else 0
        db.update_translations_batch(
            [(entry_id, res.translated_text, "translated", req.engine, issues, has_err)],
            save_tm=True,
        )
        return {"entry": db.get_entry(entry_id)}

    @app.get("/api/projects/{project_id}/glossary")
    async def list_glossary(project_id: int) -> dict:
        return {"terms": db.get_glossary(project_id)}

    @app.post("/api/projects/{project_id}/glossary")
    async def add_glossary(project_id: int, req: GlossaryReq) -> dict:
        tid = db.upsert_glossary_term(project_id, req.source_term, req.target_term, req.mode, req.note)
        return {"id": tid, "terms": db.get_glossary(project_id)}

    @app.delete("/api/projects/{project_id}/glossary/{term_id}")
    async def remove_glossary(project_id: int, term_id: int) -> dict:
        db.delete_glossary_term(term_id)
        return {"terms": db.get_glossary(project_id)}

    @app.post("/api/projects/{project_id}/translate/start")
    async def start_translation(project_id: int, req: TranslateStartReq) -> dict:
        if not db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        job = await service.start_translation(
            project_id,
            engine_name=req.engine,
            workers=req.workers,
            batch_size=req.batch_size,
            engine_config=req.engine_config,
            include_errors=req.include_errors,
            auto_apply=req.auto_apply,
        )
        return job.to_dict()

    @app.post("/api/projects/{project_id}/translate/pause")
    async def pause_translation(project_id: int) -> dict:
        return service.pause_job(project_id)

    @app.get("/api/projects/{project_id}/translate/status")
    async def translation_status(project_id: int) -> dict:
        proj = db.get_project(project_id)
        return {
            "job": service.get_job_status(project_id),
            "stats": proj["stats"] if proj else {},
        }

    @app.post("/api/projects/{project_id}/qa")
    async def run_qa(project_id: int, req: QaReq) -> dict:
        if not db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        res = await service.run_qa(project_id, auto_fix=req.auto_fix)
        return {"qa": res, "project": db.get_project(project_id)}

    @app.get("/api/fonts")
    async def available_fonts() -> dict:
        fonts = await asyncio.to_thread(list_available_turkish_fonts)
        return {"fonts": fonts}

    @app.post("/api/projects/{project_id}/apply")
    async def apply_to_game(project_id: int, req: ApplyReq) -> dict:
        try:
            res = await asyncio.to_thread(
                apply_patch,
                db,
                project_id,
                req.default_turkish,
                req.font_fix,
                req.add_hotkey,
                req.font_path,
                req.runtime_ui_hook,
                req.live_capture,
            )
            return {"applied": res, "project": db.get_project(project_id)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/projects/{project_id}/captured-status")
    async def captured_status(project_id: int) -> dict:
        proj = db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        cnt = await asyncio.to_thread(get_captured_missed_count, proj["game_dir"])
        missed_file = str(Path(proj["game_dir"]) / "game" / "tl" / "turkish" / MISSED_CAPTURE_FILE)
        return {"count": cnt, "file": missed_file}

    @app.post("/api/projects/{project_id}/import-captured")
    async def import_captured(project_id: int, req: ImportCapturedReq | None = None) -> dict:
        if not db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        clear = bool(req.clear) if req else False
        res = await asyncio.to_thread(import_captured_strings, db, project_id, clear_file=clear)
        return {"imported": res, "project": db.get_project(project_id)}

    @app.post("/api/projects/{project_id}/uninstall")
    async def uninstall_from_game(project_id: int) -> dict:
        proj = db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        res = await asyncio.to_thread(uninstall_patch, proj["game_dir"])
        return {"uninstalled": res, "project": db.get_project(project_id)}

    @app.post("/api/projects/{project_id}/lint")
    async def lint_game(project_id: int) -> dict:
        proj = db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Proje bulunamadı")
        return await asyncio.to_thread(verify_with_renpy, proj["game_dir"])

    @app.post("/api/projects/{project_id}/export-zip")
    async def export_project_zip(project_id: int, req: ApplyReq | None = None) -> FileResponse:
        opts = req or ApplyReq()
        zip_path = await asyncio.to_thread(
            export_zip,
            db,
            project_id,
            None,
            opts.default_turkish,
            opts.font_fix,
            opts.add_hotkey,
            opts.font_path,
            opts.runtime_ui_hook,
        )
        return FileResponse(zip_path, filename=zip_path.name, media_type="application/zip")

    @app.get("/api/settings")
    async def get_settings() -> dict:
        return {"settings": _public_settings(db.get_settings())}

    @app.put("/api/settings")
    async def update_settings(payload: dict[str, Any]) -> dict:
        data = dict(payload)
        clear_key = bool(data.pop("clear_api_key", False))
        data.pop("api_key_set", None)
        if "api_key" in data and not str(data.get("api_key") or "").strip() and not clear_key:
            data.pop("api_key", None)
        if clear_key:
            data["api_key"] = ""
        return {"settings": _public_settings(db.save_settings(data))}

    return app
