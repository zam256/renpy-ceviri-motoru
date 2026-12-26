"""Ren'Py oyun klasörü analiz modülü (salt-okunur)."""

from __future__ import annotations

import json
import platform
import re
from pathlib import Path

from .engines.local_nmt import check_local_nmt_status
from .fonts import inspect_game_fonts
from .profiler import classify_packaging, detect_source_language, recommend_engine
from .rpa import RpaArchive
from .rpyc_reader import extract_from_rpyc_bytes, extract_from_rpyc_file


def _detect_renpy_version(root_dir: Path, game_dir: Path) -> str:
    sv = game_dir / "script_version.txt"
    if sv.is_file():
        raw = sv.read_text(encoding="utf-8", errors="replace").strip()
        m = re.match(r"\((\d+),\s*(\d+),\s*(\d+)\)", raw)
        if m:
            return f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
        if raw:
            return raw

    vc = root_dir / "renpy" / "vc_version.py"
    if vc.is_file():
        txt = vc.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"""version\s*=\s*["']([^"']+)["']""", txt)
        if m:
            return m.group(1)

    return "Bilinmiyor"


def _detect_game_meta(root_dir: Path, game_dir: Path) -> tuple[str, str]:
    name = root_dir.name
    version = ""
    bi = game_dir / "cache" / "build_info.json"
    if bi.is_file():
        try:
            data = json.loads(bi.read_text(encoding="utf-8"))
            if data.get("name"):
                name = str(data["name"])
            if data.get("version"):
                version = str(data["version"])
        except Exception:
            pass
    return name, version


def _find_linux_launcher(root_dir: Path) -> Path | None:
    arch = platform.machine()
    candidates = sorted(root_dir.glob("*.sh"))
    for sh in candidates:
        if (root_dir / "lib" / f"py3-linux-{arch}").is_dir() or (
            root_dir / "lib" / f"py2-linux-{arch}"
        ).is_dir():
            return sh
    return candidates[0] if candidates else None


def _parse_characters_from_text(text: str) -> dict[str, dict]:
    chars: dict[str, dict] = {}
    pattern = re.compile(
        r"""^\s*(?:define\s+)?([A-Za-z_]\w*)\s*=\s*(?:Dynamic)?Character\(\s*(?:"([^"]*)"|'([^']*)')(.*?)\)""",
        re.MULTILINE,
    )
    for m in pattern.finditer(text):
        var = m.group(1)
        display_name = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        rest = m.group(4) or ""
        color_m = re.search(r"""color\s*=\s*["']([^"']+)["']""", rest)
        chars[var] = {
            "var": var,
            "name": display_name.strip() or var,
            "color": color_m.group(1) if color_m else None,
        }
    return chars


def _read_game_text_file(rel_path: str, game_dir: Path, archives: list[RpaArchive]) -> str | None:
    p = game_dir / rel_path
    if p.is_file():
        return p.read_text(encoding="utf-8", errors="replace")
    for ar in archives:
        if ar.has_entry(rel_path):
            return ar.read_text(rel_path)
    return None


def _read_game_bytes(rel_path: str, game_dir: Path, archives: list[RpaArchive]) -> bytes | None:
    p = game_dir / rel_path
    if p.is_file():
        return p.read_bytes()
    for ar in archives:
        if ar.has_entry(rel_path):
            return ar.read_bytes(rel_path)
    return None


def inspect_game(game_root: str | Path) -> dict:
    """Ren'Py oyun klasörünü salt-okunur olarak analiz eder."""
    root = Path(game_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Oyun klasörü bulunamadı: {root}")

    game_dir = root / "game"
    if not game_dir.is_dir():
        raise FileNotFoundError(f"Bu klasörde Ren'Py 'game/' dizini bulunamadı: {root}")

    game_name, game_version = _detect_game_meta(root, game_dir)
    renpy_version = _detect_renpy_version(root, game_dir)
    linux_launcher = _find_linux_launcher(root)
    win_exes = [p.name for p in sorted(root.glob("*.exe"))]

    rpa_paths = sorted(game_dir.rglob("*.rpa"))
    archives: list[RpaArchive] = []
    rpa_summaries: list[dict] = []
    encrypted_archives: list[dict[str, str]] = []
    for rp in rpa_paths:
        rel_rpa = str(rp.relative_to(game_dir))
        try:
            ar = RpaArchive(rp)
            archives.append(ar)
            summary = ar.summarize()
            summary["archive"] = rel_rpa
            rpa_summaries.append(summary)
        except Exception as exc:
            err_info = {"archive": rel_rpa, "error": str(exc)}
            rpa_summaries.append(err_info)
            encrypted_archives.append(err_info)

    _ignored_patch_files = {"zz_renpy_tr_patch.rpy", "zz_renpy_tr_patch.rpyc"}
    loose_rpy = [
        str(p.relative_to(game_dir))
        for p in sorted(game_dir.rglob("*.rpy"))
        if not str(p.relative_to(game_dir)).startswith("tl/")
        and p.name not in _ignored_patch_files
    ]
    loose_rpyc = [
        str(p.relative_to(game_dir))
        for p in sorted(game_dir.rglob("*.rpyc"))
        if not str(p.relative_to(game_dir)).startswith("tl/")
        and p.name not in _ignored_patch_files
    ]
    loose_ren_py = [
        str(p.relative_to(game_dir))
        for p in sorted(game_dir.rglob("*_ren.py"))
        if not str(p.relative_to(game_dir)).startswith("tl/")
    ]

    rpa_rpy_entries: list[tuple[RpaArchive, str]] = []
    rpa_rpyc_entries: list[tuple[RpaArchive, str]] = []
    rpa_ren_py_entries: list[tuple[RpaArchive, str]] = []
    archive_tl_langs: set[str] = set()
    for ar in archives:
        for entry in ar.list_entries():
            norm = entry.replace("\\", "/").lstrip("/")
            if norm.startswith("tl/"):
                parts = norm.split("/")
                if len(parts) >= 2 and parts[1] and parts[1].lower() != "none":
                    archive_tl_langs.add(parts[1])
                continue
            low = norm.lower()
            if low.endswith(".rpy") or low.endswith(".rpym"):
                rpa_rpy_entries.append((ar, entry))
            elif low.endswith(".rpyc") or low.endswith(".rpymc"):
                rpa_rpyc_entries.append((ar, entry))
            elif low.endswith("_ren.py"):
                rpa_ren_py_entries.append((ar, entry))

    tl_dir = game_dir / "tl"
    disk_langs = {p.name for p in tl_dir.iterdir() if p.is_dir()} if tl_dir.is_dir() else set()
    existing_langs = sorted(disk_langs | archive_tl_langs)
    manifest_path = tl_dir / "turkish" / ".renpy_tr_manifest.json"
    patch_installed = (
        manifest_path.is_file()
        or (game_dir / "zz_renpy_tr_patch.rpy").is_file()
        or (tl_dir / "turkish").is_dir()
    )

    # Karakterleri ve options.rpy oyun adını topla
    characters: dict[str, dict] = {}
    options_text = _read_game_text_file("options.rpy", game_dir, archives)
    if options_text:
        nm = re.search(r"""define\s+config\.name\s*=\s*_\(\s*["']([^"']+)["']\s*\)""", options_text)
        if not nm:
            nm = re.search(r"""define\s+config\.name\s*=\s*["']([^"']+)["']""", options_text)
        if nm:
            game_name = nm.group(1)
        vm = re.search(r"""define\s+config\.version\s*=\s*["']([^"']+)["']""", options_text)
        if vm and not game_version:
            game_version = vm.group(1)

    # Açık .rpy ve .rpa içindeki .rpy dosyalarından karakterleri oku
    sample_texts: list[str] = []
    for rel in loose_rpy:
        txt = (game_dir / rel).read_text(encoding="utf-8", errors="replace")
        characters.update(_parse_characters_from_text(txt))
        if len(sample_texts) < 120:
            for qm in re.finditer(r'"([^"\\]{6,140})"', txt):
                if "/" not in qm.group(1) and "." not in qm.group(1)[:6]:
                    sample_texts.append(qm.group(1))
                    if len(sample_texts) >= 120:
                        break

    for ar, entry in rpa_rpy_entries:
        txt = ar.read_text(entry)
        characters.update(_parse_characters_from_text(txt))
        if len(sample_texts) < 120:
            for qm in re.finditer(r'"([^"\\]{6,140})"', txt):
                if "/" not in qm.group(1) and "." not in qm.group(1)[:6]:
                    sample_texts.append(qm.group(1))
                    if len(sample_texts) >= 120:
                        break

    # RPYC fallback (açık .rpyc + arşiv içi .rpyc) karakter ve dil örneklemi
    if not characters or len(sample_texts) < 30:
        priority_names = ("definitions.rpyc", "characters.rpyc", "script.rpyc", "gui.rpyc", "screens.rpyc")
        rpyc_candidates: list[tuple[str, bytes | Path]] = []
        for rel in loose_rpyc:
            rpyc_candidates.append((rel, game_dir / rel))
        for ar, entry in rpa_rpyc_entries:
            rpyc_candidates.append((entry, ar.read_bytes(entry) if len(rpyc_candidates) < 60 else b""))

        rpyc_candidates.sort(
            key=lambda item: (
                0 if any(item[0].lower().endswith(pn) for pn in priority_names) else 1,
                item[0],
            )
        )
        for rel_name, src_data in rpyc_candidates[:35]:
            try:
                if isinstance(src_data, Path):
                    parsed = extract_from_rpyc_file(src_data, rel_name)
                elif src_data:
                    parsed = extract_from_rpyc_bytes(src_data, rel_name)
                else:
                    continue
                for k, v in parsed.characters.items():
                    if k not in characters:
                        characters[k] = {"var": k, "name": v, "color": None}
                if len(sample_texts) < 120:
                    for d in parsed.dialogues:
                        if d.what and len(d.what) >= 4:
                            sample_texts.append(d.what)
                            if len(sample_texts) >= 120:
                                break
                    for st in parsed.strings:
                        if st.text and len(st.text) >= 4 and len(sample_texts) < 120:
                            sample_texts.append(st.text)
            except Exception:
                continue

    gui_text = _read_game_text_file("gui.rpy", game_dir, archives)
    if gui_text is None:
        gui_rpyc_bytes = _read_game_bytes("gui.rpyc", game_dir, archives)
        if gui_rpyc_bytes:
            try:
                parsed_gui = extract_from_rpyc_bytes(gui_rpyc_bytes, "gui.rpyc")
                if parsed_gui.gui_fonts:
                    gui_text = "\n".join(f'define {k} = "{v}"' for k, v in parsed_gui.gui_fonts.items())
            except Exception:
                pass
    fonts_report = inspect_game_fonts(game_dir, gui_text=gui_text, archive_reader=archives)

    detected_lang = detect_source_language(sample_texts)
    has_tl_english = any(lang.lower() == "english" for lang in existing_langs)
    nmt_status = check_local_nmt_status()
    rec_engine = recommend_engine(detected_lang["code"], has_tl_english, nmt_status)
    packaging = classify_packaging(
        loose_rpy=len(loose_rpy),
        loose_rpyc=len(loose_rpyc),
        rpa_files=len(rpa_paths),
        rpa_rpy=len(rpa_rpy_entries),
        rpa_rpyc=len(rpa_rpyc_entries),
        ren_py_files=len(loose_ren_py) + len(rpa_ren_py_entries),
        tl_languages=existing_langs,
        encrypted_archives=encrypted_archives,
        has_linux_launcher=linux_launcher is not None,
        has_windows_exe=bool(win_exes),
    )

    return {
        "game_dir": str(root),
        "game_sub_dir": str(game_dir),
        "name": game_name,
        "version": game_version,
        "renpy_version": renpy_version,
        "has_linux_launcher": linux_launcher is not None,
        "linux_launcher": linux_launcher.name if linux_launcher else None,
        "windows_launchers": win_exes,
        "loose_rpy_count": len(loose_rpy),
        "loose_rpyc_count": len(loose_rpyc),
        "rpa_rpy_count": len(rpa_rpy_entries),
        "rpa_rpyc_count": len(rpa_rpyc_entries),
        "ren_py_count": len(loose_ren_py) + len(rpa_ren_py_entries),
        "rpa_archives": rpa_summaries,
        "encrypted_archives": encrypted_archives,
        "existing_languages": existing_langs,
        "patch_installed": patch_installed,
        "characters": sorted(characters.values(), key=lambda c: c["name"].lower()),
        "fonts": fonts_report,
        "packaging": packaging,
        "detected_language": detected_lang,
        "recommended_engine": rec_engine,
    }
