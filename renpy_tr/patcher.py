"""Güvenli yama uygulama, kaldırma, ZIP paketi oluşturma ve Ren'Py lint doğrulama."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from .fonts import resolve_turkish_font
from .inspector import inspect_game
from .paths import get_exports_dir
from .safety import run_pre_apply_safety_gate, validate_generated_rpy_syntax
from .storage import Storage
from .tl_parser import TlEntry, escape_renpy_string, serialize_tl_file
from .ui_extractor import is_likely_ui_text

MANIFEST_NAME = ".renpy_tr_manifest.json"
PATCH_HELPER_FILE = "zz_renpy_tr_patch.rpy"
UI_MAP_FILE = "_renpy_tr_ui_map.json"
MISSED_CAPTURE_FILE = "_renpy_tr_missed.jsonl"
DEFAULT_EXPORT_DIR = get_exports_dir()


def _safe_rel_subpath(file_rel: str) -> Path:
    """Yama/ZIP dosya yollarının hedef dizin dışına çıkmasını engeller."""
    if not isinstance(file_rel, str) or not file_rel or "\x00" in file_rel:
        raise ValueError(f"Güvensiz göreli dosya yolu: {file_rel!r}")
    norm = file_rel.replace("\\", "/")
    if norm.startswith("/"):
        raise ValueError(f"Güvensiz göreli dosya yolu: {file_rel!r}")
    rel = Path(norm)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or ":" in rel.parts[0]:
        raise ValueError(f"Güvensiz göreli dosya yolu: {file_rel!r}")
    return rel

_TEMPLATE_PH_RE = re.compile(
    r"(%\([^)]+\)[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|%[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|\[[^\[\]]+\])"
)


_COMMON_GUI_FONT_VARS = (
    "text_font",
    "default_font",
    "name_text_font",
    "name_font",
    "interface_text_font",
    "interface_font",
    "button_text_font",
    "choice_button_text_font",
    "system_font",
)

_COMMON_STYLE_NAMES = (
    "say_dialogue",
    "say_label",
    "interface_text",
    "button_text",
    "choice_button_text",
    "namebox_label",
    "input",
)


def _expand_font_aliases(paths: list[str]) -> list[str]:
    seen: set[str] = set()
    aliases: list[str] = []
    for raw in paths:
        norm = raw.replace("\\", "/").lstrip("/")
        for cand in (raw, norm, Path(norm).name):
            if cand and cand not in seen:
                seen.add(cand)
                aliases.append(cand)
    return aliases


def _plan_font_override(
    root: Path,
    font_fix: str,
    font_path: str | Path | None = None,
    report: dict | None = None,
) -> dict:
    """Oyunun font raporu ve kullanıcı seçimine göre güvenli font entegrasyon planı hazırlar."""
    if font_fix == "off":
        return {
            "use_font_override": False,
            "font_source_path": None,
            "font_rel_path": "",
            "replace_font_names": [],
            "override_gui_and_styles": False,
            "extra_gui_font_vars": [],
        }

    rep = report
    if rep is None and root.is_dir():
        try:
            rep = inspect_game(root)
        except Exception:
            rep = None

    fonts_info = (rep or {}).get("fonts") or {}
    needs_font = bool(fonts_info.get("needs_font_fix"))
    if font_fix == "auto" and not needs_font and not (font_path and str(font_path).strip()):
        return {
            "use_font_override": False,
            "font_source_path": None,
            "font_rel_path": "",
            "replace_font_names": [],
            "override_gui_and_styles": False,
            "extra_gui_font_vars": [],
        }

    if font_fix == "auto" and not needs_font and (font_path and str(font_path).strip()):
        # Kullanıcı özel font seçtiyse auto modunda olsa bile uygula
        pass

    resolved_path, _ = resolve_turkish_font(font_path)
    if resolved_path is None:
        return {
            "use_font_override": False,
            "font_source_path": None,
            "font_rel_path": "",
            "replace_font_names": [],
            "override_gui_and_styles": False,
            "extra_gui_font_vars": [],
        }

    gui_fonts = fonts_info.get("gui_fonts") or {}
    all_game_fonts = list(fonts_info.get("all_game_fonts") or [])
    unsupported_fonts = list(fonts_info.get("unsupported_fonts") or [])
    unsupported_gui_vars = list(fonts_info.get("unsupported_gui_vars") or [])

    if font_fix == "force" or (font_path and str(font_path).strip() and not unsupported_fonts):
        raw_targets = list(dict.fromkeys(all_game_fonts + list(gui_fonts.values())))
    else:
        raw_targets = unsupported_fonts

    replace_font_names = _expand_font_aliases(raw_targets)
    override_gui_and_styles = (
        font_fix == "force"
        or bool(font_path and str(font_path).strip())
        or bool(unsupported_gui_vars)
        or not replace_font_names
    )
    extra_gui_font_vars = [
        k.split(".", 1)[1] for k in gui_fonts if isinstance(k, str) and k.startswith("gui.")
    ]
    return {
        "use_font_override": True,
        "font_source_path": resolved_path,
        "font_rel_path": f"tl/turkish/fonts/{resolved_path.name}",
        "replace_font_names": replace_font_names,
        "override_gui_and_styles": override_gui_and_styles,
        "extra_gui_font_vars": extra_gui_font_vars,
    }


def _build_runtime_ui_map(safe_rows: list[dict]) -> dict:
    """Dinamik Python/ekran metinleri için çalışma zamanı eşleştirme haritası üretir."""
    exact: dict[str, str] = {}
    templates: list[dict] = []
    known_translated: set[str] = set()
    seen_tpl_src: set[str] = set()

    for r in safe_rows:
        src = r.get("source_text") or ""
        tr = r.get("translated_text") or ""
        if tr.strip():
            known_translated.add(tr.strip())
        if r.get("kind") != "string" or not src or not tr or tr == src:
            continue

        exact[src] = tr

        # Dinamik şablon adaylarını derle
        if src in seen_tpl_src:
            continue
        src_parts = _TEMPLATE_PH_RE.split(src)
        if len(src_parts) < 3:
            continue
        static_pieces = [p for i, p in enumerate(src_parts) if i % 2 == 0]
        static_joined = "".join(static_pieces)
        if sum(1 for ch in static_joined if ch.isalpha()) < 2:
            continue
        anchor = max(static_pieces, key=len) if static_pieces else ""
        if len(anchor.strip()) < 2:
            continue

        # Kaynaktaki placeholder -> regex group index (1-based)
        regex_buf = ["^"]
        tok_queues: dict[str, list[int]] = {}
        grp_idx = 0
        for idx, part in enumerate(src_parts):
            if idx % 2 == 0:
                regex_buf.append(re.escape(part))
            else:
                grp_idx += 1
                regex_buf.append("(.+?)")
                tok_queues.setdefault(part, []).append(grp_idx)
        regex_buf.append("$")

        # Hedefteki placeholderları grup indeksine çevir
        tr_parts = _TEMPLATE_PH_RE.split(tr)
        out_parts: list[str | int] = []
        used_counts: dict[str, int] = {}
        matched_all = True
        for idx, part in enumerate(tr_parts):
            if idx % 2 == 0:
                if part:
                    if out_parts and isinstance(out_parts[-1], str):
                        out_parts[-1] += part
                    else:
                        out_parts.append(part)
            else:
                q = tok_queues.get(part)
                if not q:
                    matched_all = False
                    break
                pos = used_counts.get(part, 0)
                if pos >= len(q):
                    matched_all = False
                    break
                used_counts[part] = pos + 1
                out_parts.append(q[pos])

        if not matched_all or sum(len(q) for q in tok_queues.values()) != sum(used_counts.values()):
            continue

        seen_tpl_src.add(src)
        templates.append(
            {
                "pattern": "".join(regex_buf),
                "anchor": anchor,
                "parts": out_parts,
                "static_len": len(static_joined),
            }
        )

    templates.sort(key=lambda t: t["static_len"], reverse=True)
    return {
        "version": 1,
        "exact": exact,
        "templates": templates,
        "known_translated": sorted(known_translated),
    }


def _build_helper_rpy(
    default_turkish: bool = True,
    add_hotkey: bool = True,
    use_font_override: bool = False,
    font_rel_path: str = "tl/turkish/fonts/DejaVuSans.ttf",
    replace_font_names: list[str] | None = None,
    override_gui_and_styles: bool = True,
    extra_gui_font_vars: list[str] | None = None,
    runtime_ui_hook: bool = True,
    live_capture: bool = False,
    allow_capture_hotkey: bool = True,
) -> str:
    lines: list[str] = [
        "# Ren'Py Türkçe Çeviri Motoru tarafından otomatik oluşturuldu.",
        "# Orijinal oyun dosyalarına dokunmaz; tek tıkla kaldırılabilir.",
        "",
    ]
    if default_turkish:
        lines.extend(
            [
                'define config.default_language = "turkish"',
                "",
                "init 1600 python:",
                '    if not getattr(persistent, "_renpy_tr_lang_initialized", False):',
                "        persistent._renpy_tr_lang_initialized = True",
                '        _preferences.language = "turkish"',
                "",
            ]
        )

    if use_font_override:
        gui_vars: list[str] = []
        for gv in (*_COMMON_GUI_FONT_VARS, *(extra_gui_font_vars or [])):
            if gv and gv not in gui_vars:
                gui_vars.append(gv)
        repl_list = list(replace_font_names or [])

        lines.extend(
            [
                "init 1500 python:",
                f"    _renpy_tr_font_file = {json.dumps(font_rel_path)}",
                f"    _renpy_tr_replace_fonts = {json.dumps(repl_list, ensure_ascii=False)}",
                f"    _renpy_tr_gui_vars = {json.dumps(gui_vars)}",
                f"    _renpy_tr_style_names = {json.dumps(list(_COMMON_STYLE_NAMES))}",
                '    _renpy_tr_orig_font_map = dict(getattr(config, "font_replacement_map", {}))',
                "    _renpy_tr_orig_gui_fonts = {",
                "        _gv: getattr(gui, _gv) for _gv in _renpy_tr_gui_vars if hasattr(gui, _gv)",
                "    }",
                "    _renpy_tr_orig_style_fonts = {}",
                "    try:",
                '        _renpy_tr_orig_style_fonts["default"] = getattr(style.default, "font", None)',
                "        for _sn in _renpy_tr_style_names:",
                "            if hasattr(style, _sn):",
                '                _renpy_tr_orig_style_fonts[_sn] = getattr(getattr(style, _sn), "font", None)',
                "    except Exception:",
                "        pass",
                "",
                "    def _renpy_tr_apply_font_map(enable):",
                "        try:",
                "            fmap = config.font_replacement_map",
                "        except Exception:",
                "            return",
                "        if enable:",
                "            for _src in _renpy_tr_replace_fonts:",
                "                for _b in (False, True):",
                "                    for _i in (False, True):",
                "                        fmap[(_src, _b, _i)] = (_renpy_tr_font_file, _b, _i)",
                "        else:",
                "            for _src in _renpy_tr_replace_fonts:",
                "                for _b in (False, True):",
                "                    for _i in (False, True):",
                "                        _k = (_src, _b, _i)",
                "                        if _k in _renpy_tr_orig_font_map:",
                "                            fmap[_k] = _renpy_tr_orig_font_map[_k]",
                "                        else:",
                "                            fmap.pop(_k, None)",
                "        try:",
                "            renpy.text.font.free_memory()",
                "        except Exception:",
                "            pass",
                "",
                "translate turkish python:",
                "    _renpy_tr_apply_font_map(True)",
            ]
        )
        if override_gui_and_styles:
            lines.extend(
                [
                    "    for _gv in _renpy_tr_gui_vars:",
                    "        if hasattr(gui, _gv):",
                    "            setattr(gui, _gv, _renpy_tr_font_file)",
                    "    try:",
                    "        style.default.font = _renpy_tr_font_file",
                    "        for _sn in _renpy_tr_style_names:",
                    "            if hasattr(style, _sn):",
                    "                getattr(style, _sn).font = _renpy_tr_font_file",
                    "        style.rebuild()",
                    "    except Exception:",
                    "        pass",
                ]
            )
        lines.extend(
            [
                "",
                "translate None python:",
                "    _renpy_tr_apply_font_map(False)",
                "    for _gv, _orig in _renpy_tr_orig_gui_fonts.items():",
                "        if hasattr(gui, _gv):",
                "            setattr(gui, _gv, _orig)",
                "    try:",
                '        if "default" in _renpy_tr_orig_style_fonts and _renpy_tr_orig_style_fonts["default"] is not None:',
                '            style.default.font = _renpy_tr_orig_style_fonts["default"]',
                "        for _sn in _renpy_tr_style_names:",
                "            if _sn in _renpy_tr_orig_style_fonts and hasattr(style, _sn):",
                "                getattr(style, _sn).font = _renpy_tr_orig_style_fonts[_sn]",
                "        style.rebuild()",
                "    except Exception:",
                "        pass",
                "",
            ]
        )

    if runtime_ui_hook:
        lines.extend(
            [
                "init 1650 python:",
                "    import io as _rt_io",
                "    import json as _rt_json",
                "    import os as _rt_os",
                "    import re as _rt_re",
                "",
                "    try:",
                "        _renpy_tr_str_types = (basestring,)",
                "    except NameError:",
                "        _renpy_tr_str_types = (str,)",
                "",
                "    _renpy_tr_ui_exact = {}",
                "    _renpy_tr_ui_templates = []",
                "    _renpy_tr_known_tr = set()",
                "    _renpy_tr_rt_cache = {}",
                "    _renpy_tr_captured_seen = set()",
                f"    _renpy_tr_live_capture = {repr(bool(live_capture))}",
                "    _renpy_tr_outer_tag_re = _rt_re.compile(r'^((?:\\{[^{}]*\\})+)(.*?)((?:\\{[^{}]*\\})+)$', _rt_re.DOTALL)",
                "    _renpy_tr_lead_tag_re = _rt_re.compile(r'^((?:\\{[^{}]*\\})+)(.+)$', _rt_re.DOTALL)",
                "    _renpy_tr_trail_tag_re = _rt_re.compile(r'^(.+?)((?:\\{[^{}]*\\})+)$', _rt_re.DOTALL)",
                "    _renpy_tr_tr_chars_re = _rt_re.compile(u'[\\u011f\\u011e\\u015f\\u015e\\u0131\\u0130\\u00e7\\u00c7\\u00f6\\u00d6\\u00fc\\u00dc]')",
                "    _renpy_tr_path_re = _rt_re.compile(r'^(?:[\\w./-]+/)?[\\w.-]+\\.(?:png|jpe?g|webp|gif|svg|ttf|otf|mp3|ogg|wav|rpy|rpyc|json)$', _rt_re.IGNORECASE)",
                "    _renpy_tr_snake_re = _rt_re.compile(r'^[a-z0-9]+(?:_[a-z0-9]+)+$')",
                "",
                "    def _renpy_tr_load_ui_map():",
                "        raw_data = None",
                "        disk_path = _rt_os.path.join(getattr(config, 'gamedir', ''), 'tl', 'turkish', '_renpy_tr_ui_map.json')",
                "        try:",
                "            if disk_path and _rt_os.path.isfile(disk_path):",
                "                with _rt_io.open(disk_path, 'r', encoding='utf-8') as f:",
                "                    raw_data = _rt_json.load(f)",
                "        except Exception:",
                "            raw_data = None",
                "        if raw_data is None:",
                "            try:",
                "                with renpy.open_file('tl/turkish/_renpy_tr_ui_map.json') as f:",
                "                    raw_data = _rt_json.loads(f.read().decode('utf-8'))",
                "            except Exception:",
                "                raw_data = None",
                "        if not isinstance(raw_data, dict):",
                "            return",
                "        _renpy_tr_ui_exact.update(raw_data.get('exact') or {})",
                "        for item in (raw_data.get('known_translated') or []):",
                "            if isinstance(item, _renpy_tr_str_types) and item:",
                "                _renpy_tr_known_tr.add(item)",
                "        for tpl in (raw_data.get('templates') or []):",
                "            try:",
                "                compiled = _rt_re.compile(tpl['pattern'], _rt_re.DOTALL)",
                "                _renpy_tr_ui_templates.append((tpl.get('anchor') or '', compiled, tpl.get('parts') or []))",
                "            except Exception:",
                "                continue",
                "",
                "    _renpy_tr_load_ui_map()",
                "",
                "    def _renpy_tr_lookup_core(txt):",
                "        if not txt:",
                "            return None",
                "        hit = _renpy_tr_ui_exact.get(txt)",
                "        if hit:",
                "            return hit",
                "        stripped = txt.strip()",
                "        if stripped and stripped != txt:",
                "            hit2 = _renpy_tr_ui_exact.get(stripped)",
                "            if hit2:",
                "                lead_ws = txt[:len(txt) - len(txt.lstrip())]",
                "                trail_ws = txt[len(txt.rstrip()):]",
                "                return lead_ws + hit2 + trail_ws",
                "        for anchor, rx, parts in _renpy_tr_ui_templates:",
                "            if anchor and anchor not in txt:",
                "                continue",
                "            m = rx.match(txt)",
                "            if not m:",
                "                continue",
                "            out_buf = []",
                "            for p in parts:",
                "                if isinstance(p, int):",
                "                    gval = m.group(p)",
                "                    if gval in _renpy_tr_ui_exact:",
                "                        gval = _renpy_tr_ui_exact[gval]",
                "                    out_buf.append(gval)",
                "                else:",
                "                    out_buf.append(p)",
                "            return ''.join(out_buf)",
                "        return None",
                "",
                "    def _renpy_tr_translate_one(s):",
                "        direct = _renpy_tr_lookup_core(s)",
                "        if direct is not None:",
                "            return direct",
                "        for rx in (_renpy_tr_outer_tag_re, _renpy_tr_lead_tag_re, _renpy_tr_trail_tag_re):",
                "            m = rx.match(s)",
                "            if not m:",
                "                continue",
                "            groups = m.groups()",
                "            if len(groups) == 3:",
                "                lead, core, trail = groups",
                "            elif rx is _renpy_tr_lead_tag_re:",
                "                lead, core, trail = groups[0], groups[1], ''",
                "            else:",
                "                lead, core, trail = '', groups[0], groups[1]",
                "            tr_core = _renpy_tr_lookup_core(core)",
                "            if tr_core is not None:",
                "                return lead + tr_core + trail",
                "        return None",
                "",
                "    def _renpy_tr_record_missed(s):",
                "        if not _renpy_tr_live_capture:",
                "            return",
                "        core = s.strip()",
                "        if not core or len(core) < 2 or len(core) > 1000:",
                "            return",
                "        if core in _renpy_tr_captured_seen or core in _renpy_tr_known_tr:",
                "            return",
                "        if _renpy_tr_tr_chars_re.search(core):",
                "            return",
                "        if _renpy_tr_path_re.match(core) or _renpy_tr_snake_re.match(core):",
                "            return",
                "        if ' ' not in core and ('/' in core or '\\\\' in core):",
                "            return",
                "        if not any(ch.isalpha() for ch in core):",
                "            return",
                "        _renpy_tr_captured_seen.add(core)",
                "        try:",
                "            out_dir = _rt_os.path.join(getattr(config, 'gamedir', ''), 'tl', 'turkish')",
                "            if not _rt_os.path.isdir(out_dir):",
                "                _rt_os.makedirs(out_dir)",
                "            out_file = _rt_os.path.join(out_dir, '_renpy_tr_missed.jsonl')",
                "            line = _rt_json.dumps({'text': core, 'raw': s}, ensure_ascii=False)",
                "            with _rt_io.open(out_file, 'a', encoding='utf-8') as f:",
                "                f.write(line + u'\\n')",
                "        except Exception:",
                "            pass",
                "",
                "    _renpy_tr_orig_replace_text = getattr(config, 'replace_text', None)",
                "",
                "    def _renpy_tr_runtime_replace(s):",
                "        if callable(_renpy_tr_orig_replace_text):",
                "            try:",
                "                s = _renpy_tr_orig_replace_text(s)",
                "            except Exception:",
                "                pass",
                "        if not isinstance(s, _renpy_tr_str_types) or not s or len(s) > 8000:",
                "            return s",
                "        if getattr(_preferences, 'language', None) != 'turkish':",
                "            return s",
                "        cached = _renpy_tr_rt_cache.get(s)",
                "        if cached is not None:",
                "            return cached",
                "        res = _renpy_tr_translate_one(s)",
                "        if res is None and '\\n' in s:",
                "            changed = False",
                "            out_lines = []",
                "            for ln in s.split('\\n'):",
                "                tr_ln = _renpy_tr_translate_one(ln)",
                "                if tr_ln is not None:",
                "                    changed = True",
                "                    out_lines.append(tr_ln)",
                "                else:",
                "                    out_lines.append(ln)",
                "            if changed:",
                "                res = '\\n'.join(out_lines)",
                "        if res is None:",
                "            _renpy_tr_record_missed(s)",
                "            res = s",
                "        if len(_renpy_tr_rt_cache) > 4096:",
                "            _renpy_tr_rt_cache.clear()",
                "        _renpy_tr_rt_cache[s] = res",
                "        return res",
                "",
                "    config.replace_text = _renpy_tr_runtime_replace",
                "",
            ]
        )

    if add_hotkey or (runtime_ui_hook and allow_capture_hotkey):
        lines.extend(
            [
                "init python:",
            ]
        )
        if add_hotkey:
            lines.extend(
                [
                    "    def _renpy_tr_toggle_lang():",
                    "        try:",
                    "            _renpy_tr_rt_cache.clear()",
                    "        except Exception:",
                    "            pass",
                    '        if _preferences.language == "turkish":',
                    "            renpy.change_language(None)",
                    '            renpy.notify("Language: Original")',
                    "        else:",
                    '            renpy.change_language("turkish")',
                    '            renpy.notify("Dil: Türkçe")',
                    "",
                ]
            )
        if runtime_ui_hook and allow_capture_hotkey:
            lines.extend(
                [
                    "    def _renpy_tr_toggle_capture():",
                    "        global _renpy_tr_live_capture",
                    "        _renpy_tr_live_capture = not _renpy_tr_live_capture",
                    "        try:",
                    "            _renpy_tr_rt_cache.clear()",
                    "        except Exception:",
                    "            pass",
                    '        if _renpy_tr_live_capture:',
                    '            renpy.notify("Canlı Eksik Yakalama: AÇIK")',
                    "        else:",
                    '            renpy.notify("Canlı Eksik Yakalama: KAPALI")',
                    "",
                ]
            )
        lines.extend(
            [
                '    if "_renpy_tr_lang_toggle" not in config.overlay_screens:',
                '        config.overlay_screens.append("_renpy_tr_lang_toggle")',
                "",
                "screen _renpy_tr_lang_toggle():",
            ]
        )
        if add_hotkey:
            lines.append('    key "alt_K_l" action Function(_renpy_tr_toggle_lang)')
        if runtime_ui_hook and allow_capture_hotkey:
            lines.append('    key "alt_shift_K_c" action Function(_renpy_tr_toggle_capture)')
        lines.append("")
    return "\ufeff" + "\n".join(lines)


def _group_entries_for_files(rows: list[dict]) -> dict[str, list[TlEntry]]:
    by_file: dict[str, list[TlEntry]] = {}
    seen_strings: set[str] = set()

    for r in rows:
        if r["kind"] == "string":
            esc_key = escape_renpy_string(r["source_text"])
            if esc_key in seen_strings:
                continue
            seen_strings.add(esc_key)

        entry = TlEntry(
            file_rel=r["file_rel"],
            kind=r["kind"],
            translate_id=r["translate_id"],
            block_index=int(r["block_index"]),
            source_loc=r.get("source_loc") or "",
            speaker=r.get("speaker"),
            prefix=r.get("prefix") or "",
            suffix=r.get("suffix") or "",
            source_text=r["source_text"],
            translated_text=r.get("translated_text") or "",
            extra_lines=r.get("extra_lines") or [],
        )
        by_file.setdefault(entry.file_rel, []).append(entry)
    return by_file


def apply_patch(
    storage: Storage,
    project_id: int,
    default_turkish: bool = True,
    font_fix: str = "auto",
    add_hotkey: bool = True,
    font_path: str | Path | None = None,
    runtime_ui_hook: bool = True,
    live_capture: bool = False,
) -> dict:
    """Çevirileri güvenli biçimde game/tl/turkish/ altına kurar ve manifest kaydeder."""
    proj = storage.get_project(project_id)
    if not proj:
        raise ValueError(f"Proje bulunamadı: {project_id}")

    root = Path(proj["game_dir"])
    game_dir = root / "game"
    tl_dir = game_dir / "tl" / "turkish"

    # Önce eski kurulumumuz varsa temizle ki silinmiş/değişmiş dosyalar kalmasın
    if (tl_dir / MANIFEST_NAME).is_file():
        uninstall_patch(root)

    tl_dir.mkdir(parents=True, exist_ok=True)
    tl_dir_resolved = tl_dir.resolve()
    rows = storage.get_all_entries_for_export(project_id)
    safe_rows, safety_report = run_pre_apply_safety_gate(rows)
    by_file = _group_entries_for_files(safe_rows)

    created_rel_files: list[str] = []
    offline_syntax_errors: list[dict] = []
    for file_rel, entries in sorted(by_file.items()):
        safe_rel = _safe_rel_subpath(file_rel)
        target = (tl_dir_resolved / safe_rel).resolve()
        if not target.is_relative_to(tl_dir_resolved):
            raise ValueError(f"Güvensiz göreli dosya yolu: {file_rel!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        rendered = serialize_tl_file(entries, language="turkish")
        offline_syntax_errors.extend(validate_generated_rpy_syntax(rendered, safe_rel.as_posix()))
        target.write_text(rendered, encoding="utf-8")
        created_rel_files.append(f"game/tl/turkish/{safe_rel.as_posix()}")

    ui_map_exact_count = 0
    ui_map_template_count = 0
    if runtime_ui_hook:
        ui_map = _build_runtime_ui_map(safe_rows)
        ui_map_exact_count = len(ui_map["exact"])
        ui_map_template_count = len(ui_map["templates"])
        ui_map_path = tl_dir / UI_MAP_FILE
        ui_map_path.write_text(json.dumps(ui_map, ensure_ascii=False), encoding="utf-8")
        created_rel_files.append(f"game/tl/turkish/{UI_MAP_FILE}")

    # Font kontrolü ve 3 katmanlı entegrasyon planı
    report = inspect_game(root)
    font_plan = _plan_font_override(root, font_fix=font_fix, font_path=font_path, report=report)
    use_font_override = bool(font_plan["use_font_override"])
    font_rel_path = str(font_plan["font_rel_path"])

    if use_font_override and font_plan["font_source_path"] is not None:
        font_dst = game_dir / font_rel_path
        font_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(font_plan["font_source_path"], font_dst)
        created_rel_files.append(f"game/{font_rel_path}")

    helper_path = game_dir / PATCH_HELPER_FILE
    helper_content = _build_helper_rpy(
        default_turkish=default_turkish,
        add_hotkey=add_hotkey,
        use_font_override=use_font_override,
        font_rel_path=font_rel_path or "tl/turkish/fonts/DejaVuSans.ttf",
        replace_font_names=font_plan["replace_font_names"],
        override_gui_and_styles=bool(font_plan["override_gui_and_styles"]),
        extra_gui_font_vars=font_plan["extra_gui_font_vars"],
        runtime_ui_hook=runtime_ui_hook,
        live_capture=live_capture,
        allow_capture_hotkey=True,
    )
    offline_syntax_errors.extend(validate_generated_rpy_syntax(helper_content, PATCH_HELPER_FILE))
    helper_path.write_text(helper_content, encoding="utf-8")
    created_rel_files.append(f"game/{PATCH_HELPER_FILE}")

    manifest_path = tl_dir / MANIFEST_NAME
    manifest = {
        "project_id": project_id,
        "game_name": proj["name"],
        "applied_at": time.time(),
        "default_turkish": default_turkish,
        "add_hotkey": add_hotkey,
        "runtime_ui_hook": runtime_ui_hook,
        "live_capture": live_capture,
        "ui_map_exact_count": ui_map_exact_count,
        "ui_map_template_count": ui_map_template_count,
        "font_override": use_font_override,
        "font_file": font_rel_path if use_font_override else None,
        "replaced_fonts": font_plan["replace_font_names"],
        "safety_report": safety_report,
        "offline_syntax_errors": len(offline_syntax_errors),
        "files": created_rel_files,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "game_dir": str(root),
        "files_written": len(created_rel_files),
        "font_override": use_font_override,
        "font_file": font_rel_path if use_font_override else None,
        "replaced_fonts": font_plan["replace_font_names"],
        "runtime_ui_hook": runtime_ui_hook,
        "live_capture": live_capture,
        "ui_map_exact_count": ui_map_exact_count,
        "ui_map_template_count": ui_map_template_count,
        "manifest": str(manifest_path),
        "safety_report": safety_report,
        "offline_syntax_errors": offline_syntax_errors,
    }


def uninstall_patch(game_root: str | Path) -> dict:
    """Manifest dosyasını ve game/tl/turkish/ + yardımcı dosyaları oyundan tamamen kaldırır."""
    root = Path(game_root).expanduser().resolve()
    game_dir = root / "game"
    tl_dir = game_dir / "tl" / "turkish"
    game_dir_res = game_dir.resolve()
    tl_dir_res = tl_dir.resolve()
    manifest_path = tl_dir / MANIFEST_NAME

    def _is_allowed_patch_target(p: Path) -> bool:
        try:
            parent_res = p.parent.resolve()
        except OSError:
            return False
        if parent_res.is_relative_to(tl_dir_res):
            return True
        if parent_res == game_dir_res and p.name in (PATCH_HELPER_FILE, PATCH_HELPER_FILE + "c"):
            return True
        return False

    removed = 0
    if manifest_path.is_file() and _is_allowed_patch_target(manifest_path):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        raw_files = data.get("files", []) if isinstance(data, dict) else []
        for rel in raw_files:
            if not isinstance(rel, str) or not rel or "\x00" in rel:
                continue
            norm_rel = rel.replace("\\", "/")
            if norm_rel.startswith("/"):
                continue
            rel_path = Path(norm_rel)
            if rel_path.is_absolute() or ".." in rel_path.parts or not rel_path.parts or ":" in rel_path.parts[0]:
                continue
            p = root / rel_path
            if _is_allowed_patch_target(p) and (p.is_file() or p.is_symlink()):
                p.unlink()
                removed += 1
            if norm_rel.endswith(".rpy"):
                rpyc = root / (norm_rel + "c")
                if _is_allowed_patch_target(rpyc) and (rpyc.is_file() or rpyc.is_symlink()):
                    rpyc.unlink()
                    removed += 1
        if manifest_path.is_file() and _is_allowed_patch_target(manifest_path):
            manifest_path.unlink()
            removed += 1

    # Yardımcı başlangıç/kısayol/font dosyasını ve derlenmiş .rpyc önbelleğini her durumda temizle
    for helper_name in (PATCH_HELPER_FILE, PATCH_HELPER_FILE + "c"):
        hp = game_dir / helper_name
        if _is_allowed_patch_target(hp) and (hp.is_file() or hp.is_symlink()):
            hp.unlink()
            removed += 1

    # ZIP kurulumu veya Ren'Py'nin sonradan derlediği tüm tl/turkish/*.rpyc / font kalıntılarını sil
    if tl_dir.is_dir() and not tl_dir.is_symlink():
        for sub in sorted(tl_dir.rglob("*"), reverse=True):
            try:
                if not sub.parent.resolve().is_relative_to(tl_dir_res):
                    continue
            except OSError:
                continue
            if sub.is_file() or sub.is_symlink():
                sub.unlink()
                removed += 1
            elif sub.is_dir():
                try:
                    sub.rmdir()
                except OSError:
                    pass
        if tl_dir.is_dir():
            try:
                tl_dir.rmdir()
            except OSError:
                pass
        tl_root = game_dir / "tl"
        if tl_root.is_dir() and not tl_root.is_symlink() and not any(tl_root.iterdir()):
            tl_root.rmdir()

    return {"game_dir": str(root), "removed_files": removed}


def export_zip(
    storage: Storage,
    project_id: int,
    output_path: str | Path | None = None,
    default_turkish: bool = True,
    font_fix: str = "auto",
    add_hotkey: bool = True,
    font_path: str | Path | None = None,
    runtime_ui_hook: bool = True,
) -> Path:
    """Oyun klasörünü kirletmeden paylaşılabilir .zip Türkçe yama paketi oluşturur."""
    proj = storage.get_project(project_id)
    if not proj:
        raise ValueError(f"Proje bulunamadı: {project_id}")

    DEFAULT_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in proj["name"]).strip("_")
    zip_path = Path(output_path) if output_path else DEFAULT_EXPORT_DIR / f"{safe_name}_TR_Yama.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    rows = storage.get_all_entries_for_export(project_id)
    safe_rows, _ = run_pre_apply_safety_gate(rows)
    by_file = _group_entries_for_files(safe_rows)

    root = Path(proj["game_dir"])
    font_plan = _plan_font_override(root, font_fix=font_fix, font_path=font_path)
    use_font_override = bool(font_plan["use_font_override"])
    font_rel_path = str(font_plan["font_rel_path"])

    readme_txt = (
        f"{proj['name']} - Türkçe Yama Paketi\n"
        "========================================\n\n"
        "Kurulum:\n"
        "1. Bu ZIP içindeki 'game' klasörünü oyunun ana klasörünün içine kopyalayın.\n"
        "2. Oyunu başlatın — otomatik olarak Türkçe açılacaktır.\n"
        "3. Oyun içindeyken Alt+L tuşlarına basarak Türkçe / İngilizce arasında geçiş yapabilirsiniz.\n"
        "4. Dinamik arayüz ve oyun içi bilgisayar/ekran metinleri otomatik çeviri kancasıyla desteklenir.\n"
    )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_rel, entries in sorted(by_file.items()):
            safe_rel = _safe_rel_subpath(file_rel)
            zf.writestr(f"game/tl/turkish/{safe_rel.as_posix()}", serialize_tl_file(entries, language="turkish"))
        if runtime_ui_hook:
            ui_map = _build_runtime_ui_map(safe_rows)
            zf.writestr(f"game/tl/turkish/{UI_MAP_FILE}", json.dumps(ui_map, ensure_ascii=False))
        if use_font_override and font_plan["font_source_path"] is not None:
            zf.write(font_plan["font_source_path"], f"game/{font_rel_path}")
        zf.writestr(
            f"game/{PATCH_HELPER_FILE}",
            _build_helper_rpy(
                default_turkish=default_turkish,
                add_hotkey=add_hotkey,
                use_font_override=use_font_override,
                font_rel_path=font_rel_path or "tl/turkish/fonts/DejaVuSans.ttf",
                replace_font_names=font_plan["replace_font_names"],
                override_gui_and_styles=bool(font_plan["override_gui_and_styles"]),
                extra_gui_font_vars=font_plan["extra_gui_font_vars"],
                runtime_ui_hook=runtime_ui_hook,
                live_capture=False,
                allow_capture_hotkey=False,
            ),
        )
        zf.writestr("KURULUM_BENI_OKU.txt", readme_txt)

    return zip_path


def get_captured_missed_count(game_root: str | Path) -> int:
    """Oyunda Canlı Yakalama ile kaydedilen tekrarsız eksik metin sayısını döndürür."""
    root = Path(game_root).expanduser().resolve()
    missed_path = root / "game" / "tl" / "turkish" / MISSED_CAPTURE_FILE
    if not missed_path.is_file():
        return 0
    seen: set[str] = set()
    try:
        for line in missed_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                txt = str(obj.get("text") or obj.get("raw") or "").strip()
            except Exception:
                txt = line
            if txt:
                seen.add(txt)
    except OSError:
        return 0
    return len(seen)


def import_captured_strings(
    storage: Storage,
    project_id: int,
    *,
    clear_file: bool = False,
) -> dict:
    """_renpy_tr_missed.jsonl içindeki yakalanmış arayüz metinlerini projeye aktarır."""
    proj = storage.get_project(project_id)
    if not proj:
        raise ValueError(f"Proje bulunamadı: {project_id}")

    root = Path(proj["game_dir"])
    missed_path = root / "game" / "tl" / "turkish" / MISSED_CAPTURE_FILE
    if not missed_path.is_file():
        return {
            "found": 0,
            "added": 0,
            "skipped_existing": 0,
            "from_tm": 0,
            "cleared": False,
            "file": str(missed_path),
        }

    candidates: list[str] = []
    seen: set[str] = set()
    for line in missed_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            txt = str(obj.get("text") or obj.get("raw") or "").strip()
        except Exception:
            txt = line
        if not txt or txt in seen:
            continue
        if not is_likely_ui_text(txt, context_hint="captured", deep_scan=True):
            continue
        seen.add(txt)
        candidates.append(txt)

    res = storage.add_captured_entries(project_id, candidates)
    cleared = False
    if clear_file and missed_path.is_file():
        missed_path.unlink()
        cleared = True

    return {
        **res,
        "cleared": cleared,
        "file": str(missed_path),
    }


def verify_with_renpy(game_root: str | Path) -> dict:
    """Oyunun kendi Ren'Py ikilisiyle lint ve eksik çeviri sayımını çalıştırır."""
    if os.name != "posix":
        return {"supported": False, "reason": "Ren'Py CLI lint yalnız POSIX (.sh başlatıcısı) ortamında desteklenir"}
    root = Path(game_root).expanduser().resolve()
    sh_files = sorted(root.glob("*.sh"))
    if not sh_files:
        return {"supported": False, "reason": "Linux .sh başlatıcısı bulunamadı"}

    launcher = sh_files[0]
    env = os.environ.copy()
    env["SDL_VIDEODRIVER"] = "dummy"
    env["SDL_AUDIODRIVER"] = "dummy"

    lint_proc = subprocess.run(
        [str(launcher), str(root), "lint"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=180,
    )
    count_proc = subprocess.run(
        [str(launcher), str(root), "translate", "turkish", "--count"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
    )

    lint_out = (lint_proc.stdout or "") + "\n" + (lint_proc.stderr or "")
    patch_errors = [
        line.strip()
        for line in lint_out.splitlines()
        if ("tl/turkish" in line or PATCH_HELPER_FILE in line)
        and any(tok in line.lower() for tok in ("error", "exception", "could not", "invalid", "expected", "syntax"))
    ]
    if lint_proc.returncode != 0 and not patch_errors:
        patch_errors = [l.strip() for l in lint_out.splitlines() if l.strip()][-10:]

    return {
        "supported": True,
        "lint_returncode": lint_proc.returncode,
        "patch_errors": patch_errors,
        "lint_excerpt": "\n".join(lint_out.splitlines()[-35:]),
        "translate_count": (count_proc.stdout or "").strip(),
    }
