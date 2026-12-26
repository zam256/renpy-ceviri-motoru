"""Ren'Py oyunlarından zincirleme hibrit metin çıkarma motoru (Native Shadow + RPYC AST + *_ren.py + tl-köprü)."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common_tr import COMMON_TURKISH_STRINGS
from .inspector import inspect_game
from .rpa import RpaArchive
from .rpyc_reader import extract_from_rpyc_bytes, extract_from_rpyc_file
from .tl_parser import TlEntry, is_translatable_text, parse_tl_file, unescape_renpy_string
from .ui_extractor import (
    UiCandidate,
    extract_external_data_strings,
    extract_python_ui_strings,
    extract_rpy_ui_and_python_strings,
    is_likely_ui_text,
    should_scan_data_file,
)

_IGNORED_PATCH_FILES = {
    "zz_renpy_tr_patch.rpy",
    "zz_renpy_tr_patch.rpyc",
    "_renpy_tr_ui_map.json",
    "_renpy_tr_missed.jsonl",
    ".renpy_tr_manifest.json",
}


def _find_launcher(root: Path) -> Path | None:
    root_res = root.resolve()
    sh_files = sorted(root.glob("*.sh"))
    for sh in sh_files:
        try:
            if sh.is_file() and sh.resolve().is_relative_to(root_res):
                return sh
        except OSError:
            continue
    return None


def _build_shadow_dir(root: Path, shadow: Path, drop_rpyc: bool = False) -> None:
    """Orijinal oyun klasörüne yazmadan Ren'Py translate komutunu çalıştırabilecek gölge dizin kurar."""
    for item in root.iterdir():
        if item.name == "game":
            continue
        dst = shadow / item.name
        if not dst.exists():
            os.symlink(item, dst)

    orig_game = root / "game"
    sh_game = shadow / "game"
    sh_game.mkdir(parents=True, exist_ok=True)

    for item in orig_game.iterdir():
        if item.name in ("tl", "cache"):
            continue
        dst = sh_game / item.name
        if item.is_dir():
            _mirror_game_tree(item, dst, drop_rpyc=drop_rpyc)
        else:
            if item.suffix.lower() in (".rpyc", ".rpymc"):
                if not drop_rpyc:
                    shutil.copy2(item, dst)
            else:
                os.symlink(item, dst)

    for rpa_path in sorted(orig_game.rglob("*.rpa")):
        try:
            ar = RpaArchive(rpa_path)
            ar.extract_matching(sh_game, extensions=(".rpy", ".rpym"), overwrite=False)
        except Exception:
            continue

    if not drop_rpyc:
        for rpyc_p in sh_game.rglob("*.rpyc"):
            rpy_p = rpyc_p.with_suffix(".rpy")
            if rpy_p.exists():
                st = rpyc_p.stat()
                os.utime(rpy_p, (st.st_atime, max(0.0, st.st_mtime - 5.0)))


def _mirror_game_tree(src_dir: Path, dst_dir: Path, drop_rpyc: bool) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        dst = dst_dir / item.name
        if item.is_dir():
            _mirror_game_tree(item, dst, drop_rpyc=drop_rpyc)
        elif item.suffix.lower() in (".rpyc", ".rpymc"):
            if not drop_rpyc:
                shutil.copy2(item, dst)
        else:
            os.symlink(item, dst)


def _extract_native_shadow(root: Path, language: str = "turkish") -> tuple[list[TlEntry], str] | None:
    if os.name != "posix":
        return None
    if not re.fullmatch(r"[A-Za-z0-9_]+", language or ""):
        return None
    launcher = _find_launcher(root)
    if not launcher:
        return None

    # Eğer diskte veya .rpa içinde hiç .rpy script yoksa gölge derleme boşuna çalışmasın;
    # ancak native komut common.rpy için yine yararlıdır, sadece dlg_count == 0 ise None döneriz.
    for drop_rpyc in (False, True):
        shadow = Path(tempfile.mkdtemp(prefix="renpy_tr_shadow_"))
        try:
            _build_shadow_dir(root, shadow, drop_rpyc=drop_rpyc)
            sh_launcher = shadow / launcher.name
            env = os.environ.copy()
            env["SDL_VIDEODRIVER"] = "dummy"
            env["SDL_AUDIODRIVER"] = "dummy"
            proc = subprocess.run(
                [str(sh_launcher), str(shadow), "translate", language, "--empty"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=180,
            )
            tl_lang_dir = shadow / "game" / "tl" / language
            if proc.returncode != 0 or not tl_lang_dir.is_dir():
                continue

            entries: list[TlEntry] = []
            for rpy_file in sorted(tl_lang_dir.rglob("*.rpy")):
                rel = str(rpy_file.relative_to(tl_lang_dir))
                txt = rpy_file.read_text(encoding="utf-8", errors="replace")
                entries.extend(parse_tl_file(txt, rel))

            dlg_count = sum(1 for e in entries if e.kind == "dialogue")
            if dlg_count == 0:
                # Oyun .rpyc-only ise native shadow diyalog çıkaramaz; python_ast yedeğine düş!
                continue
            return entries, ("native_shadow" if not drop_rpyc else "native_shadow_recompiled")
        except Exception:
            continue
        finally:
            shutil.rmtree(shadow, ignore_errors=True)
    return None


def _scan_rpy_strings(
    text: str,
    rel_file: str,
    seen: set[str],
    *,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[TlEntry]:
    found: list[TlEntry] = []
    for cand in extract_rpy_ui_and_python_strings(
        text, rel_file, deep_scan=deep_scan, exclude_ids=exclude_ids
    ):
        if cand.text in seen:
            continue
        seen.add(cand.text)
        found.append(
            TlEntry(
                file_rel=rel_file,
                kind="string",
                translate_id="strings",
                block_index=len(found),
                source_loc=f"{rel_file}:{cand.linenumber} [{cand.context}]",
                speaker=None,
                prefix="",
                suffix="",
                source_text=cand.text,
                translated_text="",
            )
        )
    return found


def _scan_ren_py_strings(
    text: str,
    rel_file: str,
    seen: set[str],
    *,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[TlEntry]:
    """Ren'Py 8 *_ren.py ve diğer .py modüllerinden UI metinlerini ve şablonlarını çıkarır."""
    found: list[TlEntry] = []
    for cand in extract_python_ui_strings(
        text, rel_file, deep_scan=deep_scan, exclude_ids=exclude_ids
    ):
        if cand.text in seen:
            continue
        seen.add(cand.text)
        found.append(
            TlEntry(
                file_rel=rel_file,
                kind="string",
                translate_id="strings",
                block_index=len(found),
                source_loc=f"{rel_file}:{cand.linenumber} [{cand.context}]",
                speaker=None,
                prefix="",
                suffix="",
                source_text=cand.text,
                translated_text="",
            )
        )
    return found


def _scan_data_candidates(
    raw_text: str,
    rel_file: str,
    seen: set[str],
    *,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[TlEntry]:
    found: list[TlEntry] = []
    for cand in extract_external_data_strings(
        raw_text, rel_file, deep_scan=deep_scan, exclude_ids=exclude_ids
    ):
        if cand.text in seen:
            continue
        seen.add(cand.text)
        found.append(
            TlEntry(
                file_rel=rel_file,
                kind="string",
                translate_id="strings",
                block_index=len(found),
                source_loc=f"{rel_file}:{cand.linenumber} [{cand.context}]",
                speaker=None,
                prefix="",
                suffix="",
                source_text=cand.text,
                translated_text="",
            )
        )
    return found


def _collect_english_bridge(game_dir: Path, archives: list[RpaArchive]) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Oyunda tl/english varsa diyalog ID->İngilizce ve (old->İngilizce, dosya) eşlemelerini toplar."""
    en_dlg_by_id: dict[str, str] = {}
    en_str_list: list[tuple[str, str, str]] = []  # (file_rel, old_text, new_eng)
    seen_tl_files: set[str] = set()

    def ingest_tl_rpyc(raw_bytes: bytes, rel_file: str) -> None:
        try:
            parsed = extract_from_rpyc_bytes(raw_bytes, rel_file)
        except Exception:
            return
        for d in parsed.dialogues:
            if d.identifier and d.what and d.identifier not in en_dlg_by_id:
                en_dlg_by_id[d.identifier] = d.what
        for s in parsed.translate_strings:
            if s.text and s.translated:
                en_str_list.append((rel_file, s.text, s.translated))

    def ingest_tl_rpy(text: str, rel_file: str) -> None:
        for e in parse_tl_file(text, rel_file):
            if e.kind == "dialogue" and e.translate_id and e.translated_text:
                en_dlg_by_id.setdefault(e.translate_id, e.translated_text)
            elif e.kind == "string" and e.source_text and e.translated_text:
                en_str_list.append((rel_file, e.source_text, e.translated_text))

    en_dir = game_dir / "tl" / "english"
    if en_dir.is_dir():
        for p in sorted(en_dir.rglob("*.rpy")):
            rel = str(p.relative_to(en_dir))
            seen_tl_files.add(rel)
            ingest_tl_rpy(p.read_text(encoding="utf-8", errors="replace"), rel)
        for p in sorted(en_dir.rglob("*.rpyc")):
            rel = str(p.relative_to(en_dir))[:-1]
            if rel not in seen_tl_files:
                seen_tl_files.add(rel)
                ingest_tl_rpyc(p.read_bytes(), rel)

    for ar in archives:
        for name in ar.list_entries():
            if not name.startswith("tl/english/"):
                continue
            sub = name[len("tl/english/") :]
            if sub.endswith(".rpy") and sub not in seen_tl_files:
                seen_tl_files.add(sub)
                ingest_tl_rpy(ar.read_text(name), sub)
            elif sub.endswith(".rpyc"):
                rel = sub[:-1]
                if rel not in seen_tl_files:
                    seen_tl_files.add(rel)
                    ingest_tl_rpyc(ar.read_bytes(name), rel)

    return en_dlg_by_id, en_str_list


def _extract_python_ast(root: Path, *, deep_scan: bool = False) -> tuple[list[TlEntry], str]:
    game_dir = root / "game"
    entries: list[TlEntry] = []
    seen_strings: set[str] = set()
    id_block_counts: dict[str, int] = {}
    seen_rpyc_rels: set[str] = set()

    archives: list[RpaArchive] = []
    for rpa_p in sorted(game_dir.rglob("*.rpa")):
        try:
            archives.append(RpaArchive(rpa_p))
        except Exception:
            continue

    en_dlg_by_id, en_str_list = _collect_english_bridge(game_dir, archives)
    en_str_map = {old: new for _, old, new in en_str_list}
    exclude_ids: set[str] = set()

    def add_str_item(
        text: str, rel_file: str, line_no: int, hint_override: str = "", ctx: str = ""
    ) -> None:
        if text in seen_strings:
            return
        if ctx and not is_likely_ui_text(
            text, context_hint=ctx, deep_scan=deep_scan, exclude_ids=exclude_ids
        ):
            return
        seen_strings.add(text)
        hint = hint_override or en_str_map.get(text, "")
        preset = COMMON_TURKISH_STRINGS.get(hint or text, "")
        loc = f"game/{rel_file}:{line_no}" + (f" [{ctx}]" if ctx else "")
        entries.append(
            TlEntry(
                file_rel=rel_file,
                kind="string",
                translate_id="strings",
                block_index=len(seen_strings),
                source_loc=loc,
                speaker=None,
                prefix="",
                suffix="",
                source_text=text,
                translated_text=preset,
                translate_hint=hint if hint and hint != text else "",
            )
        )

    def process_rpyc(raw_bytes: bytes, rel_rpy: str) -> None:
        parsed = extract_from_rpyc_bytes(raw_bytes, rel_rpy, deep_scan=deep_scan)
        exclude_ids.update(parsed.screen_names)
        exclude_ids.update(parsed.label_names)
        for idx, d in enumerate(parsed.dialogues):
            tid = d.identifier or f"line_{d.linenumber}_{idx}"
            blk_idx = id_block_counts.get(tid, 0)
            id_block_counts[tid] = blk_idx + 1

            # Diyaloglar translate_id ile eşleştiğinden İngilizce köprü varsa editör ve NMT için onu kaynak al
            src_text = en_dlg_by_id.get(tid, d.what)
            prefix = f"{d.who} " if d.who else ""
            if d.attributes:
                prefix += " ".join(d.attributes) + " "
            suffix = f" with {d.with_expr}" if d.with_expr else ""
            entries.append(
                TlEntry(
                    file_rel=rel_rpy,
                    kind="dialogue",
                    translate_id=tid,
                    block_index=blk_idx,
                    source_loc=f"game/{rel_rpy}:{d.linenumber}",
                    speaker=d.who,
                    prefix=prefix,
                    suffix=suffix,
                    source_text=src_text,
                    translated_text="",
                )
            )
        for s in parsed.strings:
            add_str_item(s.text, rel_rpy, s.linenumber)
        for us in parsed.ui_strings:
            add_str_item(us.text, rel_rpy, us.linenumber, ctx="py_generic")
        if deep_scan:
            for ds in parsed.deep_strings:
                add_str_item(ds.text, rel_rpy, ds.linenumber)

    for p in sorted(game_dir.rglob("*.rpyc")):
        rel = str(p.relative_to(game_dir))
        if rel.startswith("tl/") or p.name in _IGNORED_PATCH_FILES:
            continue
        seen_rpyc_rels.add(rel)
        rel_rpy = rel[:-1]
        try:
            process_rpyc(p.read_bytes(), rel_rpy)
        except Exception:
            continue

    for ar in archives:
        for name in ar.list_entries():
            norm = name.replace("\\", "/").lstrip("/")
            if "\x00" in norm or not norm:
                continue
            norm_path = Path(norm)
            if norm_path.is_absolute() or ".." in norm_path.parts or ":" in norm_path.parts[0]:
                continue
            if norm.startswith("tl/") or norm_path.name in _IGNORED_PATCH_FILES:
                continue
            low = norm.lower()
            if low.endswith(".rpyc") or low.endswith(".rpymc"):
                if norm in seen_rpyc_rels:
                    continue
                seen_rpyc_rels.add(norm)
                rel_rpy = norm[:-1]
                try:
                    process_rpyc(ar.read_bytes(name), rel_rpy)
                except Exception:
                    continue
            elif low.endswith(".rpy") or low.endswith(".rpym"):
                entries.extend(
                    _scan_rpy_strings(
                        ar.read_text(name), norm, seen_strings, deep_scan=deep_scan, exclude_ids=exclude_ids
                    )
                )
            elif low.endswith(".py"):
                entries.extend(
                    _scan_ren_py_strings(
                        ar.read_text(name), norm, seen_strings, deep_scan=deep_scan, exclude_ids=exclude_ids
                    )
                )
            elif should_scan_data_file(norm, len(ar.read_bytes(name))):
                entries.extend(
                    _scan_data_candidates(
                        ar.read_text(name), norm, seen_strings, deep_scan=deep_scan, exclude_ids=exclude_ids
                    )
                )

    for p in sorted(game_dir.rglob("*.rpy")):
        rel = str(p.relative_to(game_dir))
        if rel.startswith("tl/") or p.name in _IGNORED_PATCH_FILES:
            continue
        entries.extend(
            _scan_rpy_strings(
                p.read_text(encoding="utf-8", errors="replace"),
                rel,
                seen_strings,
                deep_scan=deep_scan,
                exclude_ids=exclude_ids,
            )
        )

    for p in sorted(game_dir.rglob("*.py")):
        rel = str(p.relative_to(game_dir))
        if rel.startswith("tl/") or rel.startswith("cache/") or p.name in _IGNORED_PATCH_FILES:
            continue
        entries.extend(
            _scan_ren_py_strings(
                p.read_text(encoding="utf-8", errors="replace"),
                rel,
                seen_strings,
                deep_scan=deep_scan,
                exclude_ids=exclude_ids,
            )
        )

    for p in sorted(game_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(game_dir))
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        if not should_scan_data_file(rel, sz):
            continue
        entries.extend(
            _scan_data_candidates(
                p.read_text(encoding="utf-8", errors="replace"),
                rel,
                seen_strings,
                deep_scan=deep_scan,
                exclude_ids=exclude_ids,
            )
        )

    # tl/english içindeki TranslateString (old -> new) dizgelerini ekle
    for rel_file, old_s, new_eng in en_str_list:
        if old_s in seen_strings:
            continue
        seen_strings.add(old_s)
        preset = COMMON_TURKISH_STRINGS.get(new_eng) or COMMON_TURKISH_STRINGS.get(old_s) or ""
        entries.append(
            TlEntry(
                file_rel=rel_file if rel_file.endswith(".rpy") else "screens.rpy",
                kind="string",
                translate_id="strings",
                block_index=len(seen_strings),
                source_loc="tl/english",
                speaker=None,
                prefix="",
                suffix="",
                source_text=old_s,
                translated_text=preset,
                translate_hint=new_eng if new_eng != old_s else "",
            )
        )

    method = "python_ast_en_bridge" if en_dlg_by_id else "python_ast"
    return entries, method


def extract_game_entries(
    game_root: str | Path,
    language: str = "turkish",
    *,
    deep_scan: bool = False,
    allow_native_exec: bool = True,
) -> dict:
    """Oyundaki tüm çevrilebilir diyalog ve arayüz dizgelerini zincirleme hibrit motorla çıkarır."""
    root = Path(game_root).expanduser().resolve()
    report = inspect_game(root)

    if report.get("encrypted_archives") and not report.get("loose_rpy_count") and not report.get("loose_rpyc_count"):
        first_err = report["encrypted_archives"][0].get("error", "Şifreli/desteklenmeyen arşiv")
        raise RuntimeError(
            f"Oyun arşivi açılamadı (şifreli veya özel biçim): {first_err}"
        )

    has_any_rpy = bool(report.get("loose_rpy_count")) or bool(report.get("rpa_rpy_count"))
    native_res = _extract_native_shadow(root, language=language) if (allow_native_exec and has_any_rpy) else None

    extra_hybrid_count = 0
    ui_supplement_count = 0
    if native_res is not None:
        raw_entries, method = native_res
        ast_entries, _ = _extract_python_ast(root, deep_scan=deep_scan)
        existing_ids = {
            (e.translate_id, e.block_index)
            for e in raw_entries
            if e.kind == "dialogue" and e.translate_id
        }
        existing_strs = {e.source_text for e in raw_entries if e.kind == "string"}
        for cand in ast_entries:
            if cand.kind == "dialogue":
                key = (cand.translate_id, cand.block_index)
                if key not in existing_ids:
                    existing_ids.add(key)
                    raw_entries.append(cand)
                    extra_hybrid_count += 1
            else:
                if cand.source_text not in existing_strs:
                    existing_strs.add(cand.source_text)
                    raw_entries.append(cand)
                    extra_hybrid_count += 1
                    ui_supplement_count += 1
        if extra_hybrid_count > 0:
            method = f"{method}+hybrid"
    else:
        raw_entries, method = _extract_python_ast(root, deep_scan=deep_scan)
        ui_supplement_count = sum(
            1 for e in raw_entries if e.kind == "string" and "[" in (e.source_loc or "")
        )

    if deep_scan and "+deep" not in method:
        method = f"{method}+deep"

    final_entries: list[TlEntry] = []
    seen_string_texts: set[str] = set()
    skipped_technical = 0

    for e in raw_entries:
        if e.kind == "string":
            if e.source_text in seen_string_texts:
                continue
            seen_string_texts.add(e.source_text)

        check_target = e.translate_hint or e.source_text
        if not is_translatable_text(check_target) and not is_translatable_text(e.source_text):
            skipped_technical += 1
            continue

        if e.kind == "string" and not e.translated_text:
            preset = COMMON_TURKISH_STRINGS.get(e.translate_hint or e.source_text) or COMMON_TURKISH_STRINGS.get(e.source_text)
            if preset:
                e.translated_text = preset

        final_entries.append(e)

    if not any(e.file_rel == "common.rpy" for e in final_entries):
        for idx, (src_s, tr_s) in enumerate(COMMON_TURKISH_STRINGS.items()):
            if src_s not in seen_string_texts:
                seen_string_texts.add(src_s)
                final_entries.append(
                    TlEntry(
                        file_rel="common.rpy",
                        kind="string",
                        translate_id="strings",
                        block_index=idx,
                        source_loc="renpy/common",
                        speaker=None,
                        prefix="",
                        suffix="",
                        source_text=src_s,
                        translated_text=tr_s,
                    )
                )

    dialogue_count = sum(1 for e in final_entries if e.kind == "dialogue")
    string_count = sum(1 for e in final_entries if e.kind == "string")
    coverage = {
        "method": method,
        "deep_scan": deep_scan,
        "total_entries": len(final_entries),
        "dialogue_count": dialogue_count,
        "string_count": string_count,
        "extra_hybrid_count": extra_hybrid_count,
        "ui_supplement_count": ui_supplement_count,
        "skipped_technical": skipped_technical,
    }
    report["extraction_coverage"] = coverage

    return {
        "report": report,
        "method": method,
        "entries": final_entries,
        "skipped_technical": skipped_technical,
        "coverage": coverage,
    }
