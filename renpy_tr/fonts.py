"""Saf Python TTF/OTF Türkçe karakter desteği denetleyicisi ve font seçici."""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from typing import Any

TURKISH_CHARS = "çÇğĞıİöÖşŞüÜ"


def _win_font(name: str) -> Path:
    return Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name


SYSTEM_FALLBACK_FONTS = [
    # Linux
    Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
    Path("/usr/share/fonts/liberation/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    # Windows
    _win_font("segoeui.ttf"),
    _win_font("arial.ttf"),
    _win_font("tahoma.ttf"),
    _win_font("verdana.ttf"),
    _win_font("calibri.ttf"),
    _win_font("DejaVuSans.ttf"),
    _win_font("NotoSans-Regular.ttf"),
    # macOS
    Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    Path("/System/Library/Fonts/Supplemental/Verdana.ttf"),
    Path("/System/Library/Fonts/Supplemental/Tahoma.ttf"),
    Path("/Library/Fonts/Arial.ttf"),
    Path("/Library/Fonts/DejaVuSans.ttf"),
]

CURATED_FONT_CANDIDATES: list[tuple[str, str, list[str]]] = [
    (
        "DejaVu Sans",
        "sans",
        [
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            str(_win_font("DejaVuSans.ttf")),
            "/Library/Fonts/DejaVuSans.ttf",
        ],
    ),
    (
        "Noto Sans",
        "sans",
        [
            "/usr/share/fonts/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            str(_win_font("NotoSans-Regular.ttf")),
            "/Library/Fonts/NotoSans-Regular.ttf",
        ],
    ),
    (
        "Open Sans",
        "sans",
        [
            "/usr/share/fonts/TTF/OpenSans-Regular.ttf",
            "/usr/share/fonts/truetype/open-sans/OpenSans-Regular.ttf",
        ],
    ),
    (
        "Fira Sans",
        "sans",
        [
            "/usr/share/fonts/TTF/FiraSans-Regular.ttf",
            "/usr/share/fonts/truetype/fira/FiraSans-Regular.ttf",
        ],
    ),
    (
        "Liberation Sans",
        "sans",
        [
            "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ],
    ),
    (
        "Segoe UI",
        "sans",
        [
            str(_win_font("segoeui.ttf")),
        ],
    ),
    (
        "Arial",
        "sans",
        [
            str(_win_font("arial.ttf")),
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf",
        ],
    ),
    (
        "Verdana",
        "sans",
        [
            str(_win_font("verdana.ttf")),
            "/System/Library/Fonts/Supplemental/Verdana.ttf",
        ],
    ),
    (
        "Tahoma",
        "sans",
        [
            str(_win_font("tahoma.ttf")),
            "/System/Library/Fonts/Supplemental/Tahoma.ttf",
        ],
    ),
    (
        "Calibri",
        "sans",
        [
            str(_win_font("calibri.ttf")),
        ],
    ),
    (
        "Noto Serif",
        "serif",
        [
            "/usr/share/fonts/noto/NotoSerif-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf",
        ],
    ),
    (
        "DejaVu Serif",
        "serif",
        [
            "/usr/share/fonts/TTF/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        ],
    ),
    (
        "Liberation Serif",
        "serif",
        [
            "/usr/share/fonts/liberation/LiberationSerif-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        ],
    ),
    (
        "Georgia",
        "serif",
        [
            str(_win_font("georgia.ttf")),
            "/System/Library/Fonts/Supplemental/Georgia.ttf",
        ],
    ),
    (
        "Times New Roman",
        "serif",
        [
            str(_win_font("times.ttf")),
            "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        ],
    ),
]

# Ren'Py'nin kendi içinde gömülü olarak gelen ve Türkçe'yi tam destekleyen fontlar
BUILTIN_TURKISH_FONTS = {"dejavusans.ttf", "dejavusans-bold.ttf", "dejavusansmono.ttf"}
_FONT_EXTS = (".ttf", ".otf", ".ttc")


def _parse_cmap_codepoints(data: bytes) -> set[int]:
    if len(data) < 12:
        return set()
    num_tables = struct.unpack(">H", data[4:6])[0]
    cmap_offset = None
    for i in range(num_tables):
        off = 12 + i * 16
        if off + 16 > len(data):
            break
        tag = data[off : off + 4]
        if tag == b"cmap":
            cmap_offset = struct.unpack(">I", data[off + 8 : off + 12])[0]
            break
    if cmap_offset is None or cmap_offset + 4 > len(data):
        return set()

    num_subtables = struct.unpack(">H", data[cmap_offset + 2 : cmap_offset + 4])[0]
    codepoints: set[int] = set()
    for i in range(num_subtables):
        rec = cmap_offset + 4 + i * 8
        if rec + 8 > len(data):
            break
        sub_rel = struct.unpack(">I", data[rec + 4 : rec + 8])[0]
        sub = cmap_offset + sub_rel
        if sub + 4 > len(data):
            continue
        fmt = struct.unpack(">H", data[sub : sub + 2])[0]
        if fmt == 4 and sub + 14 <= len(data):
            seg_count = struct.unpack(">H", data[sub + 6 : sub + 8])[0] // 2
            end_off = sub + 14
            start_off = end_off + 2 * seg_count + 2
            delta_off = start_off + 2 * seg_count
            if delta_off + 2 * seg_count > len(data):
                continue
            for s in range(seg_count):
                end_code = struct.unpack(">H", data[end_off + 2 * s : end_off + 2 * s + 2])[0]
                start_code = struct.unpack(">H", data[start_off + 2 * s : start_off + 2 * s + 2])[0]
                if start_code == 0xFFFF:
                    continue
                for cp in (ord(c) for c in TURKISH_CHARS):
                    if start_code <= cp <= end_code:
                        codepoints.add(cp)
        elif fmt == 12 and sub + 16 <= len(data):
            num_groups = struct.unpack(">I", data[sub + 12 : sub + 16])[0]
            grp_off = sub + 16
            for g in range(num_groups):
                pos = grp_off + g * 12
                if pos + 12 > len(data):
                    break
                start_cp, end_cp, _ = struct.unpack(">III", data[pos : pos + 12])
                for cp in (ord(c) for c in TURKISH_CHARS):
                    if start_cp <= cp <= end_cp:
                        codepoints.add(cp)
    return codepoints


def check_font_bytes(data: bytes) -> dict:
    """TTF/OTF font verisinde Türkçe karakterlerin kapsanıp kapsanmadığını denetler."""
    try:
        present = _parse_cmap_codepoints(data)
    except Exception:
        return {"supported": False, "missing": list(TURKISH_CHARS), "error": "Font ayrıştırılamadı"}
    missing = [ch for ch in TURKISH_CHARS if ord(ch) not in present]
    return {"supported": len(missing) == 0, "missing": missing}


def find_system_fallback_font() -> Path | None:
    for p in SYSTEM_FALLBACK_FONTS:
        if not p.is_file():
            continue
        try:
            if check_font_bytes(p.read_bytes()).get("supported"):
                return p
        except OSError:
            continue
    return None


def list_available_turkish_fonts() -> list[dict[str, str]]:
    """Sistemde kurulu ve Türkçe glifleri doğrulanan seçkin fontları listeler."""
    items: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for label, style, candidates in CURATED_FONT_CANDIDATES:
        for raw_p in candidates:
            p = Path(raw_p)
            if not p.is_file():
                continue
            resolved = str(p.resolve())
            if resolved in seen_paths:
                break
            try:
                res = check_font_bytes(p.read_bytes())
            except Exception:
                continue
            if not res.get("supported"):
                continue
            seen_paths.add(resolved)
            style_lbl = "Serif" if style == "serif" else "Sans"
            items.append(
                {
                    "id": p.name,
                    "label": f"{label} ({style_lbl})",
                    "path": str(p),
                    "filename": p.name,
                    "style": style,
                }
            )
            break
    return items


def resolve_turkish_font(font_path: str | Path | None = None) -> tuple[Path | None, dict[str, Any]]:
    """Kullanılacak Türkçe fontu çözer ve Türkçe glif desteğini doğrular."""
    if font_path is not None and str(font_path).strip():
        p = Path(font_path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Seçilen font dosyası bulunamadı: {p}")
        res = check_font_bytes(p.read_bytes())
        if not res.get("supported"):
            missing = ", ".join(res.get("missing") or TURKISH_CHARS)
            raise ValueError(f"Seçilen font ({p.name}) Türkçe karakterleri eksik: {missing}")
        return p, res

    fallback = find_system_fallback_font()
    if fallback is None:
        return None, {"supported": False, "missing": list(TURKISH_CHARS)}
    return fallback, check_font_bytes(fallback.read_bytes())


def parse_gui_fonts(gui_rpy_text: str) -> dict[str, str]:
    """gui.rpy içindeki gui.*_font tanımlarını çıkarır."""
    fonts: dict[str, str] = {}
    for m in re.finditer(
        r"""^\s*(?:define\s+)?(gui\.\w*font\w*)\s*=\s*(?:"([^"]+)"|'([^']+)')""",
        gui_rpy_text,
        re.MULTILINE,
    ):
        key = m.group(1)
        val = m.group(2) or m.group(3)
        fonts[key] = val
    return fonts


def _read_font_bytes_from_game(
    rel_path: str, game_dir: Path, archive_reader: Any
) -> tuple[bytes | None, str]:
    norm = rel_path.replace("\\", "/").lstrip("/")
    if norm and "\x00" not in norm:
        rel = Path(norm)
        if not rel.is_absolute() and ".." not in rel.parts and ":" not in rel.parts[0]:
            game_dir_res = game_dir.resolve()
            disk_path = (game_dir_res / rel).resolve()
            if disk_path.is_relative_to(game_dir_res) and disk_path.is_file():
                return disk_path.read_bytes(), "disk"
    if archive_reader is not None:
        for ar in archive_reader:
            for cand in (rel_path, norm):
                if ar.has_entry(cand):
                    return ar.read_bytes(cand), ar.path.name
    return None, "missing"


def inspect_game_fonts(
    game_dir: Path,
    gui_text: str | None = None,
    archive_reader=None,
) -> dict:
    """Oyunun kullandığı ve içerdiği tüm fontların Türkçe karakter desteğini kontrol eder."""
    gui_fonts = parse_gui_fonts(gui_text) if gui_text else {}
    checked: list[dict] = []
    seen_rel: set[str] = set()
    unsupported_fonts: set[str] = set()
    unsupported_gui_vars: set[str] = set()
    all_game_fonts: set[str] = set()

    def _record_font(var_name: str, font_rel: str, data: bytes | None, src: str) -> None:
        norm_rel = font_rel.replace("\\", "/").lstrip("/")
        base_lower = Path(norm_rel).name.lower()
        seen_rel.add(norm_rel.lower())

        if base_lower in BUILTIN_TURKISH_FONTS:
            checked.append(
                {
                    "variable": var_name,
                    "path": font_rel,
                    "source": "renpy_builtin",
                    "supported": True,
                    "missing": [],
                }
            )
            return

        all_game_fonts.add(norm_rel)
        if data is None:
            checked.append(
                {
                    "variable": var_name,
                    "path": font_rel,
                    "source": src,
                    "supported": True,  # bulunamayan özel fontu kesin bozuk sayma
                    "missing": [],
                    "note": "Font dosyası doğrudan okunamadı",
                }
            )
            return

        res = check_font_bytes(data)
        supported = bool(res["supported"])
        if not supported:
            unsupported_fonts.add(norm_rel)
            if var_name.startswith("gui."):
                unsupported_gui_vars.add(var_name)
        checked.append(
            {
                "variable": var_name,
                "path": font_rel,
                "source": src,
                "supported": supported,
                "missing": res["missing"],
            }
        )

    for var_name, font_rel in gui_fonts.items():
        data, src = _read_font_bytes_from_game(font_rel, game_dir, archive_reader)
        _record_font(var_name, font_rel, data, src)

    # Disk üzerindeki tüm oyun fontlarını tara (tl/ klasörü hariç)
    if game_dir.is_dir():
        for ext in _FONT_EXTS:
            for fp in sorted(game_dir.rglob(f"*{ext}")):
                rel = str(fp.relative_to(game_dir)).replace("\\", "/")
                if rel.startswith("tl/") or rel.lower() in seen_rel:
                    continue
                try:
                    _record_font("(dosya)", rel, fp.read_bytes(), "disk")
                except Exception:
                    continue

    # .rpa arşivleri içindeki tüm oyun fontlarını tara (tl/ klasörü hariç)
    if archive_reader is not None:
        for ar in archive_reader:
            for entry in ar.list_entries():
                norm = entry.replace("\\", "/").lstrip("/")
                if norm.startswith("tl/") or not norm.lower().endswith(_FONT_EXTS):
                    continue
                if norm.lower() in seen_rel:
                    continue
                try:
                    _record_font("(dosya)", norm, ar.read_bytes(entry), ar.path.name)
                except Exception:
                    continue

    any_missing = len(unsupported_fonts) > 0
    fallback = find_system_fallback_font()
    return {
        "gui_fonts": gui_fonts,
        "checked": checked,
        "turkish_supported": not any_missing,
        "needs_font_fix": any_missing,
        "unsupported_fonts": sorted(unsupported_fonts),
        "unsupported_gui_vars": sorted(unsupported_gui_vars),
        "all_game_fonts": sorted(all_game_fonts),
        "fallback_font": str(fallback) if fallback else None,
        "available_fonts": list_available_turkish_fonts(),
    }
