"""Arka plan çeviri işi yöneticisi ve QA denetim servisi."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from .engines.base import TranslationItem
from .engines.google_free import GoogleFreeEngine
from .engines.local_nmt import LocalNmtEngine
from .engines.ollama import OllamaEngine
from .engines.openai_compat import OpenAICompatEngine
from .patcher import apply_patch
from .storage import Storage
from .tags import auto_repair_translation, validate_entry


@dataclass
class JobState:
    project_id: int
    engine: str
    status: str = "idle"  # idle | running | pausing | paused | completed | failed
    total: int = 0
    done: int = 0
    errors: int = 0
    started_at: float = 0.0
    finished_at: float = 0.0
    last_error: str = ""
    recent_samples: list[dict] = field(default_factory=list)
    cancel_requested: bool = False
    auto_applied: bool = False
    task: asyncio.Task | None = None

    def to_dict(self) -> dict:
        elapsed = (self.finished_at or time.time()) - self.started_at if self.started_at else 0.0
        rate = self.done / elapsed if elapsed > 0.5 and self.done > 0 else 0.0
        remaining = max(0, self.total - self.done)
        eta_sec = int(remaining / rate) if rate > 0 else None
        return {
            "project_id": self.project_id,
            "engine": self.engine,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "errors": self.errors,
            "elapsed_sec": round(elapsed, 1),
            "lines_per_sec": round(rate, 2),
            "eta_sec": eta_sec,
            "last_error": self.last_error,
            "auto_applied": self.auto_applied,
            "recent_samples": self.recent_samples[-8:],
        }


def build_engine(engine_name: str, config: dict[str, Any] | None = None):
    cfg = config or {}
    name = (engine_name or "google").lower()
    if name == "google":
        return GoogleFreeEngine(
            source_lang=cfg.get("source_lang", "auto"),
            target_lang="tr",
        )
    if name == "local_nmt":
        return LocalNmtEngine(
            model=cfg.get("model") or "opus-en-tr",
            source_lang=cfg.get("source_lang") or "eng_Latn",
            device=cfg.get("device") or "auto",
            batch_size=int(cfg.get("batch_size") or 64),
        )
    if name == "ollama":
        return OllamaEngine(
            model=cfg.get("model") or "qwen2.5:7b",
            base_url=cfg.get("base_url") or "http://127.0.0.1:11434",
        )
    if name in ("openai_compat", "gemini", "groq", "openrouter", "custom"):
        preset = cfg.get("preset") or (name if name != "openai_compat" else "gemini")
        return OpenAICompatEngine(
            preset=preset,
            api_key=cfg.get("api_key", ""),
            base_url=cfg.get("base_url"),
            model=cfg.get("model"),
            fallback_on_refusal=bool(cfg.get("fallback_on_refusal", True)),
        )
    raise ValueError(f"Bilinmeyen çeviri motoru: {engine_name}")


class TranslationService:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self.jobs: dict[int, JobState] = {}

    def get_job_status(self, project_id: int) -> dict:
        job = self.jobs.get(project_id)
        if not job:
            return {"project_id": project_id, "status": "idle", "total": 0, "done": 0, "errors": 0}
        return job.to_dict()

    def pause_job(self, project_id: int) -> dict:
        job = self.jobs.get(project_id)
        if job and job.status == "running":
            job.cancel_requested = True
            job.status = "pausing"
        return self.get_job_status(project_id)

    async def start_translation(
        self,
        project_id: int,
        engine_name: str = "google",
        workers: int = 6,
        batch_size: int | None = None,
        engine_config: dict[str, Any] | None = None,
        include_errors: bool = True,
        auto_apply: bool = False,
    ) -> JobState:
        existing = self.jobs.get(project_id)
        if existing and existing.status == "running":
            return existing

        pending = self.storage.get_pending_entries(project_id, include_errors=include_errors)
        job = JobState(
            project_id=project_id,
            engine=engine_name,
            status="running",
            total=len(pending),
            started_at=time.time(),
        )
        self.jobs[project_id] = job

        if not pending:
            if auto_apply:
                await self.run_qa(project_id, auto_fix=True)
                await asyncio.to_thread(apply_patch, self.storage, project_id)
                job.auto_applied = True
            job.status = "completed"
            job.finished_at = time.time()
            return job

        job.task = asyncio.create_task(
            self._run_job(
                job,
                pending,
                engine_name,
                workers,
                batch_size,
                engine_config,
                auto_apply=auto_apply,
            )
        )
        return job

    async def run_blocking(
        self,
        project_id: int,
        engine_name: str = "google",
        workers: int = 6,
        batch_size: int | None = None,
        engine_config: dict[str, Any] | None = None,
        progress_cb=None,
    ) -> dict:
        pending = self.storage.get_pending_entries(project_id, include_errors=True)
        job = JobState(
            project_id=project_id,
            engine=engine_name,
            status="running",
            total=len(pending),
            started_at=time.time(),
        )
        self.jobs[project_id] = job
        await self._run_job(job, pending, engine_name, workers, batch_size, engine_config, progress_cb)
        return job.to_dict()

    async def _run_job(
        self,
        job: JobState,
        pending: list[dict],
        engine_name: str,
        workers: int,
        batch_size: int | None,
        engine_config: dict[str, Any] | None,
        progress_cb=None,
        auto_apply: bool = False,
    ) -> None:
        engine = build_engine(engine_name, engine_config)
        glossary = self.storage.get_glossary(job.project_id)

        default_bs = 64 if engine_name == "local_nmt" else (20 if engine_name == "google" else 10)
        bs = batch_size or default_bs
        max_batch_chars = 12000 if engine_name == "local_nmt" else 2800
        effective_workers = 1 if engine_name == "local_nmt" else max(1, workers)

        # Karakter uzunluğuna da dikkat ederek akıllı paketleme
        batches: list[list[TranslationItem]] = []
        cur_batch: list[TranslationItem] = []
        cur_chars = 0
        for row in pending:
            src = (row.get("translate_hint") or "").strip() or row["source_text"]
            item = TranslationItem(id=int(row["id"]), source_text=src, speaker=row.get("speaker"))
            if cur_batch and (len(cur_batch) >= bs or cur_chars + len(src) > max_batch_chars):
                batches.append(cur_batch)
                cur_batch = []
                cur_chars = 0
            cur_batch.append(item)
            cur_chars += len(src)
        if cur_batch:
            batches.append(cur_batch)

        sem = asyncio.Semaphore(effective_workers)
        lock = asyncio.Lock()

        async def process_batch(batch: list[TranslationItem]) -> None:
            if job.cancel_requested:
                return
            async with sem:
                if job.cancel_requested:
                    return
                results = await engine.translate_batch(batch, glossary=glossary)
                item_by_id = {it.id: it for it in batch}
                updates: list[tuple[int, str, str, str, list[dict], int]] = []
                new_samples: list[dict] = []
                err_delta = 0

                for res in results:
                    src_txt = item_by_id[res.id].source_text
                    if res.error and not res.translated_text:
                        err_delta += 1
                        updates.append(
                            (
                                res.id,
                                "",
                                "error",
                                engine_name,
                                [{"severity": "error", "code": "ENGINE_ERR", "message": res.error}],
                                1,
                            )
                        )
                        job.last_error = res.error
                    else:
                        issues = validate_entry(src_txt, res.translated_text)
                        has_err = 1 if any(i["severity"] == "error" for i in issues) else 0
                        if has_err:
                            err_delta += 1
                        updates.append(
                            (
                                res.id,
                                res.translated_text,
                                "translated",
                                engine_name,
                                issues,
                                has_err,
                            )
                        )
                        new_samples.append({"source": src_txt, "translated": res.translated_text})

                async with lock:
                    self.storage.update_translations_batch(updates, save_tm=True)
                    job.done += len(results)
                    job.errors += err_delta
                    if new_samples:
                        job.recent_samples = (job.recent_samples + new_samples[-2:])[-10:]
                    if progress_cb:
                        progress_cb(job)

        try:
            tasks = [asyncio.create_task(process_batch(b)) for b in batches]
            await asyncio.gather(*tasks)
            if job.cancel_requested:
                job.status = "paused"
            else:
                if auto_apply:
                    await self.run_qa(job.project_id, auto_fix=True)
                    saved_cfg = self.storage.get_settings()
                    await asyncio.to_thread(
                        apply_patch,
                        self.storage,
                        job.project_id,
                        True,
                        saved_cfg.get("font_fix") or "auto",
                        True,
                        saved_cfg.get("font_path") or None,
                    )
                    job.auto_applied = True
                job.status = "completed"
        except Exception as exc:
            job.status = "failed"
            job.last_error = str(exc)
        finally:
            job.finished_at = time.time()
            close_fn = getattr(engine, "close", None)
            if callable(close_fn):
                await close_fn()

    async def run_qa(self, project_id: int, auto_fix: bool = False) -> dict:
        """Projedeki tüm çevrilmiş satırları QA'dan geçirir ve istenirse hatalıları onarır."""
        entries = self.storage.get_all_entries_for_export(project_id)
        updates: list[tuple[int, str, str, str, list[dict], int]] = []
        to_retranslate: list[dict] = []

        error_count = 0
        warning_count = 0
        fixed_count = 0

        for e in entries:
            if e["status"] == "pending" and not e["translated_text"]:
                continue
            check_src = (e.get("translate_hint") or "").strip() or e["source_text"]
            issues = validate_entry(check_src, e["translated_text"])
            has_err = any(i["severity"] == "error" for i in issues)
            has_warn = any(i["severity"] == "warning" for i in issues)

            if has_err and auto_fix:
                repaired = auto_repair_translation(check_src, e["translated_text"])
                if repaired:
                    new_issues = validate_entry(check_src, repaired)
                    if not any(i["severity"] == "error" for i in new_issues):
                        e["translated_text"] = repaired
                        issues = new_issues
                        has_err = False
                        fixed_count += 1
                if has_err:
                    to_retranslate.append(e)

            if has_err:
                error_count += 1
            if has_warn:
                warning_count += 1

            updates.append(
                (
                    int(e["id"]),
                    e["translated_text"],
                    e["status"],
                    e["engine"],
                    issues,
                    1 if has_err else 0,
                )
            )

        if updates:
            self.storage.update_translations_batch(updates, save_tm=False)

        # Hala QA hatası olan satırlar varsa Google parçalı yedekle onarmayı dene
        if auto_fix and to_retranslate:
            engine = GoogleFreeEngine()
            try:
                fixed_updates: list[tuple[int, str, str, str, list[dict], int]] = []
                for e in to_retranslate:
                    try:
                        check_src = (e.get("translate_hint") or "").strip() or e["source_text"]
                        seg_tr = await engine._translate_segmented(check_src)
                        new_issues = validate_entry(check_src, seg_tr)
                        still_err = 1 if any(i["severity"] == "error" for i in new_issues) else 0
                        if not still_err:
                            fixed_count += 1
                            error_count = max(0, error_count - 1)
                        fixed_updates.append(
                            (int(e["id"]), seg_tr, "translated", "google_qa_fix", new_issues, still_err)
                        )
                    except Exception:
                        continue
                if fixed_updates:
                    self.storage.update_translations_batch(fixed_updates, save_tm=True)
            finally:
                await engine.close()

        return {
            "checked": len(updates),
            "errors": error_count,
            "warnings": warning_count,
            "fixed": fixed_count,
        }
