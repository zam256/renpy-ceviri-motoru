"""SQLite kalıcılık katmanı (WAL modunda proje, satır, sözlük, çeviri belleği ve ayarlar)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .tl_parser import TlEntry

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "renpy_tr.db"


class Storage:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        try:
            if self.db_path.parent.resolve() == DEFAULT_DB_PATH.parent.resolve():
                os.chmod(self.db_path.parent, 0o700)
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_dir TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    version TEXT DEFAULT '',
                    renpy_version TEXT DEFAULT '',
                    extraction_method TEXT DEFAULT '',
                    report_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    file_rel TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    translate_id TEXT NOT NULL,
                    block_index INTEGER NOT NULL DEFAULT 0,
                    source_loc TEXT DEFAULT '',
                    speaker TEXT,
                    prefix TEXT DEFAULT '',
                    suffix TEXT DEFAULT '',
                    source_text TEXT NOT NULL,
                    translated_text TEXT DEFAULT '',
                    translate_hint TEXT DEFAULT '',
                    extra_lines_json TEXT DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'pending',
                    engine TEXT DEFAULT '',
                    qa_json TEXT DEFAULT '[]',
                    has_qa_error INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_entries_proj_status ON entries(project_id, status);
                CREATE INDEX IF NOT EXISTS idx_entries_proj_file ON entries(project_id, file_rel);
                CREATE INDEX IF NOT EXISTS idx_entries_proj_qa ON entries(project_id, has_qa_error);

                CREATE TABLE IF NOT EXISTS glossary (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    source_term TEXT NOT NULL,
                    target_term TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'preserve',
                    note TEXT DEFAULT '',
                    UNIQUE(project_id, source_term)
                );

                CREATE TABLE IF NOT EXISTS translation_memory (
                    source_norm TEXT PRIMARY KEY,
                    target_text TEXT NOT NULL,
                    engine TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(entries)").fetchall()}
            if "translate_hint" not in cols:
                conn.execute("ALTER TABLE entries ADD COLUMN translate_hint TEXT DEFAULT ''")

    @staticmethod
    def _norm_source(text: str) -> str:
        return " ".join(text.strip().split())

    def upsert_project(self, report: dict, extraction_method: str) -> int:
        now = time.time()
        game_dir = str(Path(report["game_dir"]).resolve())
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM projects WHERE game_dir = ?", (game_dir,)).fetchone()
            if row:
                pid = int(row["id"])
                conn.execute(
                    """
                    UPDATE projects
                    SET name = ?, version = ?, renpy_version = ?, extraction_method = ?,
                        report_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        report.get("name", "Oyun"),
                        report.get("version", ""),
                        report.get("renpy_version", ""),
                        extraction_method,
                        json.dumps(report, ensure_ascii=False),
                        now,
                        pid,
                    ),
                )
                return pid
            cur = conn.execute(
                """
                INSERT INTO projects (game_dir, name, version, renpy_version, extraction_method, report_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    game_dir,
                    report.get("name", "Oyun"),
                    report.get("version", ""),
                    report.get("renpy_version", ""),
                    extraction_method,
                    json.dumps(report, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def get_project(self, project_id: int) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return self._format_project(conn, row) if row else None

    def get_project_by_dir(self, game_dir: str | Path) -> dict | None:
        resolved = str(Path(game_dir).expanduser().resolve())
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE game_dir = ?", (resolved,)).fetchone()
            return self._format_project(conn, row) if row else None

    def list_projects(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
            return [self._format_project(conn, r) for r in rows]

    def delete_project(self, project_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    def _format_project(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
        pid = int(row["id"])
        stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status IN ('translated', 'reviewed') THEN 1 ELSE 0 END) AS done,
                SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS errors,
                SUM(CASE WHEN kind = 'dialogue' THEN 1 ELSE 0 END) AS dialogues,
                SUM(CASE WHEN kind = 'string' THEN 1 ELSE 0 END) AS strings,
                SUM(CASE WHEN has_qa_error = 1 THEN 1 ELSE 0 END) AS qa_errors
            FROM entries WHERE project_id = ?
            """,
            (pid,),
        ).fetchone()
        report = json.loads(row["report_json"] or "{}")
        game_dir = Path(row["game_dir"]) / "game"
        manifest_file = game_dir / "tl" / "turkish" / ".renpy_tr_manifest.json"
        report["patch_installed"] = (
            manifest_file.is_file()
            or (game_dir / "zz_renpy_tr_patch.rpy").is_file()
            or (game_dir / "tl" / "turkish").is_dir()
        )
        return {
            "id": pid,
            "game_dir": row["game_dir"],
            "name": row["name"],
            "version": row["version"],
            "renpy_version": row["renpy_version"],
            "extraction_method": row["extraction_method"],
            "report": report,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "stats": {
                "total": int(stats["total"] or 0),
                "done": int(stats["done"] or 0),
                "pending": int(stats["pending"] or 0),
                "errors": int(stats["errors"] or 0),
                "dialogues": int(stats["dialogues"] or 0),
                "strings": int(stats["strings"] or 0),
                "qa_errors": int(stats["qa_errors"] or 0),
            },
        }

    def sync_entries(self, project_id: int, new_entries: list[TlEntry]) -> dict:
        """Mevcut çevirileri ve çeviri belleğini koruyarak yeni/güncel satırları senkronize eder."""
        now = time.time()
        preserved = 0
        added = 0
        from_tm = 0

        with self._lock, self._connect() as conn:
            old_rows = conn.execute(
                """
                SELECT file_rel, kind, translate_id, block_index, source_loc,
                       speaker, prefix, suffix, source_text, translated_text,
                       translate_hint, extra_lines_json, status, engine, qa_json, has_qa_error
                FROM entries WHERE project_id = ?
                """,
                (project_id,),
            ).fetchall()

            old_map: dict[tuple, dict] = {}
            captured_rows: list[dict] = []
            for r in old_rows:
                d = dict(r)
                key = (d["file_rel"], d["kind"], d["translate_id"], int(d["block_index"]), d["source_text"])
                old_map[key] = d
                if d["file_rel"] == "_captured_ui.rpy":
                    captured_rows.append(d)

            tm_rows = conn.execute("SELECT source_norm, target_text, engine FROM translation_memory").fetchall()
            tm_map = {r["source_norm"]: (r["target_text"], r["engine"]) for r in tm_rows}

            conn.execute("DELETE FROM entries WHERE project_id = ?", (project_id,))

            new_string_texts = {e.source_text for e in new_entries if e.kind == "string"}
            to_insert: list[tuple] = []
            for e in new_entries:
                key = (e.file_rel, e.kind, e.translate_id, e.block_index, e.source_text)
                prev = old_map.get(key)
                tr_text = e.translated_text or ""
                status = "translated" if tr_text else "pending"
                engine = "preset" if tr_text else ""
                qa_json = "[]"
                has_qa_err = 0

                if prev and prev["translated_text"]:
                    tr_text = prev["translated_text"]
                    status = prev["status"]
                    engine = prev["engine"]
                    qa_json = prev["qa_json"]
                    has_qa_err = int(prev["has_qa_error"])
                    preserved += 1
                elif not tr_text:
                    tm_hit = tm_map.get(self._norm_source(e.source_text))
                    if tm_hit:
                        tr_text, engine = tm_hit
                        status = "translated"
                        from_tm += 1
                    else:
                        added += 1
                else:
                    preserved += 1

                to_insert.append(
                    (
                        project_id,
                        e.file_rel,
                        e.kind,
                        e.translate_id,
                        e.block_index,
                        e.source_loc,
                        e.speaker,
                        e.prefix,
                        e.suffix,
                        e.source_text,
                        tr_text,
                        e.translate_hint or "",
                        json.dumps(e.extra_lines, ensure_ascii=False),
                        status,
                        engine,
                        qa_json,
                        has_qa_err,
                        now,
                    )
                )

            # Canlı Yakalama ile eklenen _captured_ui.rpy satırlarını koru
            kept_captured = 0
            for cap in captured_rows:
                if cap["source_text"] in new_string_texts:
                    continue
                new_string_texts.add(cap["source_text"])
                to_insert.append(
                    (
                        project_id,
                        "_captured_ui.rpy",
                        cap["kind"],
                        cap["translate_id"],
                        int(cap["block_index"]),
                        cap["source_loc"] or "runtime_capture",
                        cap["speaker"],
                        cap["prefix"] or "",
                        cap["suffix"] or "",
                        cap["source_text"],
                        cap["translated_text"] or "",
                        cap["translate_hint"] or "",
                        cap["extra_lines_json"] or "[]",
                        cap["status"] or "pending",
                        cap["engine"] or "",
                        cap["qa_json"] or "[]",
                        int(cap["has_qa_error"] or 0),
                        now,
                    )
                )
                if cap["translated_text"]:
                    preserved += 1
                kept_captured += 1

            conn.executemany(
                """
                INSERT INTO entries (
                    project_id, file_rel, kind, translate_id, block_index, source_loc,
                    speaker, prefix, suffix, source_text, translated_text, translate_hint,
                    extra_lines_json, status, engine, qa_json, has_qa_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                to_insert,
            )

        return {
            "total": len(new_entries) + kept_captured,
            "preserved": preserved,
            "from_tm": from_tm,
            "added": added,
            "kept_captured": kept_captured,
        }

    def add_captured_entries(self, project_id: int, texts: list[str]) -> dict[str, int]:
        """Oyun içi Canlı Yakalama ile toplanan çevrilmemiş arayüz metinlerini projeye ekler."""
        now = time.time()
        added = 0
        skipped_existing = 0
        from_tm = 0
        seen_in_batch: set[str] = set()

        with self._lock, self._connect() as conn:
            existing_rows = conn.execute(
                "SELECT source_text FROM entries WHERE project_id = ? AND kind = 'string'",
                (project_id,),
            ).fetchall()
            existing_texts = {r["source_text"] for r in existing_rows}

            max_blk_row = conn.execute(
                "SELECT COALESCE(MAX(block_index), -1) AS mb FROM entries WHERE project_id = ? AND file_rel = '_captured_ui.rpy'",
                (project_id,),
            ).fetchone()
            next_blk = int(max_blk_row["mb"] if max_blk_row else -1) + 1

            tm_rows = conn.execute("SELECT source_norm, target_text, engine FROM translation_memory").fetchall()
            tm_map = {r["source_norm"]: (r["target_text"], r["engine"]) for r in tm_rows}

            to_insert: list[tuple] = []
            for raw in texts:
                txt = str(raw or "").strip()
                if not txt or txt in seen_in_batch:
                    continue
                seen_in_batch.add(txt)
                if txt in existing_texts:
                    skipped_existing += 1
                    continue
                existing_texts.add(txt)

                tm_hit = tm_map.get(self._norm_source(txt))
                if tm_hit:
                    tr_text, engine = tm_hit
                    status = "translated"
                    from_tm += 1
                else:
                    tr_text, engine = "", ""
                    status = "pending"
                    added += 1

                to_insert.append(
                    (
                        project_id,
                        "_captured_ui.rpy",
                        "string",
                        "strings",
                        next_blk,
                        "runtime_capture",
                        None,
                        "",
                        "",
                        txt,
                        tr_text,
                        "",
                        "[]",
                        status,
                        engine,
                        "[]",
                        0,
                        now,
                    )
                )
                next_blk += 1

            if to_insert:
                conn.executemany(
                    """
                    INSERT INTO entries (
                        project_id, file_rel, kind, translate_id, block_index, source_loc,
                        speaker, prefix, suffix, source_text, translated_text, translate_hint,
                        extra_lines_json, status, engine, qa_json, has_qa_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    to_insert,
                )
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))

        return {
            "found": len(seen_in_batch),
            "added": added,
            "skipped_existing": skipped_existing,
            "from_tm": from_tm,
        }

    def seed_glossary_from_characters(self, project_id: int, characters: list[dict]) -> None:
        with self._lock, self._connect() as conn:
            for ch in characters:
                name = (ch.get("name") or "").strip()
                if not name or "[" in name or len(name) < 2:
                    continue
                # Rol isimleri (Bus driver, Landlord vb.) yerine tekil özel isimleri otomatik koru
                if " " not in name and not any(w in name.lower() for w in ("man", "woman", "driver", "worker", "officer", "landlord", "announcement")):
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO glossary (project_id, source_term, target_term, mode, note)
                        VALUES (?, ?, ?, 'preserve', 'Otomatik karakter adı')
                        """,
                        (project_id, name, name),
                    )

    def get_glossary(self, project_id: int) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, source_term, target_term, mode, note FROM glossary WHERE project_id = ? ORDER BY source_term",
                (project_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_glossary_term(
        self, project_id: int, source_term: str, target_term: str, mode: str = "preserve", note: str = ""
    ) -> int:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO glossary (project_id, source_term, target_term, mode, note)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id, source_term) DO UPDATE SET
                    target_term = excluded.target_term,
                    mode = excluded.mode,
                    note = excluded.note
                """,
                (project_id, source_term.strip(), target_term.strip(), mode, note),
            )
            row = conn.execute(
                "SELECT id FROM glossary WHERE project_id = ? AND source_term = ?",
                (project_id, source_term.strip()),
            ).fetchone()
            return int(row["id"])

    def delete_glossary_term(self, term_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM glossary WHERE id = ?", (term_id,))

    def get_pending_entries(self, project_id: int, include_errors: bool = True) -> list[dict]:
        statuses = ("pending", "error") if include_errors else ("pending",)
        placeholders = ",".join("?" for _ in statuses)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, file_rel, kind, speaker, source_text, translate_hint
                FROM entries
                WHERE project_id = ? AND status IN ({placeholders})
                ORDER BY id ASC
                """,
                (project_id, *statuses),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_translations_batch(
        self,
        updates: list[tuple[int, str, str, str, list[dict], int]],
        save_tm: bool = True,
    ) -> None:
        """(entry_id, translated_text, status, engine, qa_issues, has_qa_error) listesini kaydeder."""
        now = time.time()
        with self._lock, self._connect() as conn:
            for eid, tr_text, status, engine, qa_issues, has_err in updates:
                conn.execute(
                    """
                    UPDATE entries
                    SET translated_text = ?, status = ?, engine = ?,
                        qa_json = ?, has_qa_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (tr_text, status, engine, json.dumps(qa_issues, ensure_ascii=False), has_err, now, eid),
                )
            if save_tm:
                ids = [u[0] for u in updates if u[1] and u[3] != "error" and u[5] == 0]
                if ids:
                    ph = ",".join("?" for _ in ids)
                    rows = conn.execute(
                        f"SELECT source_text, translated_text, engine FROM entries WHERE id IN ({ph})",
                        ids,
                    ).fetchall()
                    for r in rows:
                        conn.execute(
                            """
                            INSERT INTO translation_memory (source_norm, target_text, engine, updated_at)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(source_norm) DO UPDATE SET
                                target_text = excluded.target_text,
                                engine = excluded.engine,
                                updated_at = excluded.updated_at
                            """,
                            (self._norm_source(r["source_text"]), r["translated_text"], r["engine"], now),
                        )

    def get_entries_paginated(
        self,
        project_id: int,
        file_rel: str = "",
        status: str = "",
        kind: str = "",
        qa_only: bool = False,
        q: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict:
        where = ["project_id = ?"]
        params: list[Any] = [project_id]
        if file_rel:
            where.append("file_rel = ?")
            params.append(file_rel)
        if status:
            where.append("status = ?")
            params.append(status)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if qa_only:
            where.append("has_qa_error = 1")
        if q:
            where.append("(source_text LIKE ? OR translated_text LIKE ? OR COALESCE(speaker, '') LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like])

        where_sql = " AND ".join(where)
        offset = max(0, (page - 1) * page_size)
        with self._lock, self._connect() as conn:
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM entries WHERE {where_sql}", params).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT * FROM entries
                WHERE {where_sql}
                ORDER BY id ASC
                LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
            files = [
                r["file_rel"]
                for r in conn.execute(
                    "SELECT DISTINCT file_rel FROM entries WHERE project_id = ? ORDER BY file_rel",
                    (project_id,),
                ).fetchall()
            ]
        items = []
        for r in rows:
            d = dict(r)
            d["qa_issues"] = json.loads(d.pop("qa_json", "[]") or "[]")
            d["extra_lines"] = json.loads(d.pop("extra_lines_json", "[]") or "[]")
            items.append(d)
        return {"total": total, "page": page, "page_size": page_size, "files": files, "items": items}

    def get_entry(self, entry_id: int) -> dict | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if not r:
                return None
            d = dict(r)
            d["qa_issues"] = json.loads(d.pop("qa_json", "[]") or "[]")
            d["extra_lines"] = json.loads(d.pop("extra_lines_json", "[]") or "[]")
            return d

    def get_all_entries_for_export(self, project_id: int) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM entries WHERE project_id = ? ORDER BY file_rel ASC, id ASC",
                (project_id,),
            ).fetchall()
            out: list[dict] = []
            for r in rows:
                d = dict(r)
                d["qa_issues"] = json.loads(d.pop("qa_json", "[]") or "[]")
                d["extra_lines"] = json.loads(d.pop("extra_lines_json", "[]") or "[]")
                out.append(d)
            return out

    def reset_project_translations(
        self,
        project_id: int,
        *,
        keep_reviewed: bool = False,
        clear_tm: bool = True,
    ) -> dict[str, int]:
        """Projedeki çevirileri sıfırlayarak yeni motor/modelle baştan çeviriye hazırlar."""
        now = time.time()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, source_text, status FROM entries WHERE project_id = ?",
                (project_id,),
            ).fetchall()

            target_rows = [
                r for r in rows if not (keep_reviewed and r["status"] == "reviewed")
            ]
            kept_rows = [
                r for r in rows if keep_reviewed and r["status"] == "reviewed"
            ]

            cleared_tm = 0
            if clear_tm and target_rows:
                keep_norms = {
                    self._norm_source(r["source_text"])
                    for r in kept_rows
                    if r["source_text"]
                }
                other_rows = conn.execute(
                    "SELECT source_text FROM entries WHERE project_id != ? AND status IN ('translated', 'reviewed')",
                    (project_id,),
                ).fetchall()
                keep_norms.update(
                    self._norm_source(r["source_text"])
                    for r in other_rows
                    if r["source_text"]
                )
                target_norms = {
                    self._norm_source(r["source_text"])
                    for r in target_rows
                    if r["source_text"]
                }
                to_clear = sorted(target_norms - keep_norms)
                for idx in range(0, len(to_clear), 500):
                    chunk = to_clear[idx : idx + 500]
                    ph = ",".join("?" for _ in chunk)
                    cur = conn.execute(
                        f"DELETE FROM translation_memory WHERE source_norm IN ({ph})",
                        chunk,
                    )
                    if cur.rowcount and cur.rowcount > 0:
                        cleared_tm += int(cur.rowcount)

            if keep_reviewed:
                cur_up = conn.execute(
                    """
                    UPDATE entries
                    SET translated_text = '', status = 'pending', engine = '',
                        qa_json = '[]', has_qa_error = 0, updated_at = ?
                    WHERE project_id = ? AND status != 'reviewed'
                    """,
                    (now, project_id),
                )
            else:
                cur_up = conn.execute(
                    """
                    UPDATE entries
                    SET translated_text = '', status = 'pending', engine = '',
                        qa_json = '[]', has_qa_error = 0, updated_at = ?
                    WHERE project_id = ?
                    """,
                    (now, project_id),
                )
            reset_entries = int(cur_up.rowcount if cur_up.rowcount and cur_up.rowcount >= 0 else len(target_rows))
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))

            return {
                "reset_entries": reset_entries,
                "kept_reviewed": len(kept_rows),
                "cleared_tm": cleared_tm,
            }

    def get_settings(self) -> dict:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
            return {r["key"]: json.loads(r["value_json"]) for r in rows}

    def save_settings(self, data: dict) -> dict:
        with self._lock, self._connect() as conn:
            for k, v in data.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                    """,
                    (k, json.dumps(v, ensure_ascii=False)),
                )
        return self.get_settings()
