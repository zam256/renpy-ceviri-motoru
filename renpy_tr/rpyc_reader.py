"""Saf Python .rpyc / .rpymc AST okuyucusu (Ren'Py 7.x Python 2 & Ren'Py 8.x Python 3)."""

from __future__ import annotations

import io
import pickle
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tags import is_translatable_text
from .tl_parser import unescape_renpy_string
from .ui_extractor import extract_python_ui_strings, is_likely_ui_text


MAX_RPYC_DECOMPRESSED_BYTES = 128 * 1024 * 1024


def _safe_zlib_decompress(data: bytes, max_bytes: int = MAX_RPYC_DECOMPRESSED_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    out = decomp.decompress(data, max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError("RPYC verisi güvenlik boyut sınırını aşıyor.")
    tail = decomp.flush()
    if len(out) + len(tail) > max_bytes:
        raise ValueError("RPYC verisi güvenlik boyut sınırını aşıyor.")
    if not decomp.eof:
        raise ValueError("RPYC verisi eksik veya boyut sınırını aşıyor.")
    return out + tail


def _filter_state_dict(mapping: dict[Any, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in mapping.items()
        if isinstance(k, str) and not (k.startswith("__") and k.endswith("__"))
    }


class _RDict(dict):
    """Ren'Py RevertableDict için __dict__ destekli dict alt sınıfı."""

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, tuple):
            for s in state:
                if isinstance(s, dict):
                    self.__dict__.update(_filter_state_dict(s))
        elif isinstance(state, dict):
            self.__dict__.update(_filter_state_dict(state))


class _RList(list):
    pass


class _RSet(set):
    pass


class _PyExpr(str):
    """Ren'Py AST PyExpr string alt sınıfı ('\"???\"' vb. ifadelerin ham metnini korur)."""

    def __new__(cls, value: str = "", *args: Any, **kwargs: Any) -> "_PyExpr":
        return super().__new__(cls, value)

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, tuple):
            for s in state:
                if isinstance(s, dict):
                    self.__dict__.update(_filter_state_dict(s))
        elif isinstance(state, dict):
            self.__dict__.update(_filter_state_dict(state))


class _AstDummy:
    """Ren'Py AST sınıflarını dinamik olarak temsil eden güvenli yer tutucu."""

    _cls: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, tuple):
            for s in state:
                if isinstance(s, dict):
                    self.__dict__.update(_filter_state_dict(s))
        elif isinstance(state, dict):
            self.__dict__.update(_filter_state_dict(state))


class _PyCode(_AstDummy):
    """Ren'Py PyCode AST sınıfı; tuple state içindeki state[1] kaynak kod ifadesini korur."""

    _cls: str = "renpy.ast.PyCode"
    source: str = ""

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, tuple):
            if len(state) > 1 and isinstance(state[1], str):
                self.source = str(state[1])
            for s in state:
                if isinstance(s, dict):
                    self.__dict__.update(_filter_state_dict(s))
        elif isinstance(state, dict):
            self.__dict__.update(_filter_state_dict(state))


class _StubUnpickler(pickle.Unpickler):
    _ALLOWED_GLOBALS: dict[str, set[str]] = {
        "builtins": {
            "set",
            "frozenset",
            "slice",
            "complex",
            "bytearray",
            "bytes",
            "object",
            "tuple",
            "list",
            "dict",
            "str",
            "int",
            "float",
            "bool",
            "range",
        },
        "collections": {"OrderedDict", "defaultdict", "deque"},
        "codecs": {"encode"},
        "_codecs": {"encode"},
        "copyreg": {"_reconstructor", "__newobj__"},
        "copy_reg": {"_reconstructor", "__newobj__"},
    }
    _BLOCKED_MODULE_PREFIXES = (
        "os",
        "posix",
        "nt",
        "sys",
        "subprocess",
        "shutil",
        "importlib",
        "operator",
        "functools",
        "ctypes",
        "socket",
        "http",
        "urllib",
        "pathlib",
        "io",
        "marshal",
        "pickle",
        "_pickle",
        "types",
        "code",
        "runpy",
        "webbrowser",
        "tempfile",
        "signal",
        "pty",
        "commands",
        "popen2",
        "builtins",
        "__builtin__",
        "collections",
        "codecs",
        "_codecs",
        "copyreg",
        "copy_reg",
    )

    def find_class(self, module: str, name: str) -> Any:
        top_mod = module.split(".")[0]
        if (module.startswith("renpy.") or top_mod not in self._BLOCKED_MODULE_PREFIXES):
            if name == "RevertableDict":
                return _RDict
            if name == "RevertableList":
                return _RList
            if name == "RevertableSet":
                return _RSet
            if name == "PyExpr":
                return _PyExpr
            if name == "PyCode":
                return _PyCode
            if name == "RevertableObject":
                return _AstDummy
        mod = "builtins" if module == "__builtin__" else module
        if mod in self._ALLOWED_GLOBALS:
            if name in self._ALLOWED_GLOBALS[mod]:
                return super().find_class(mod, name)
            raise pickle.UnpicklingError(f"RPYC içinde izin verilmeyen çağrı: {module}.{name}")
        if top_mod in self._BLOCKED_MODULE_PREFIXES:
            raise pickle.UnpicklingError(f"RPYC içinde engellenen modül: {module}.{name}")
        cls_name = f"{module}.{name}"
        return type(cls_name, (_AstDummy,), {"_cls": cls_name})


@dataclass
class RpycDialogue:
    identifier: str
    who: str | None
    what: str
    attributes: tuple[str, ...] = ()
    with_expr: str | None = None
    filename: str = ""
    linenumber: int = 0


@dataclass
class RpycStringItem:
    text: str
    filename: str = ""
    linenumber: int = 0
    translated: str = ""


@dataclass
class RpycParseResult:
    dialogues: list[RpycDialogue] = field(default_factory=list)
    strings: list[RpycStringItem] = field(default_factory=list)
    translate_strings: list[RpycStringItem] = field(default_factory=list)
    characters: dict[str, str] = field(default_factory=dict)
    gui_fonts: dict[str, str] = field(default_factory=dict)
    character_details: list[dict[str, str]] = field(default_factory=list)
    deep_strings: list[RpycStringItem] = field(default_factory=list)
    ui_strings: list[RpycStringItem] = field(default_factory=list)
    screen_names: set[str] = field(default_factory=set)
    label_names: set[str] = field(default_factory=set)


def _read_rpyc_slots(data: bytes) -> dict[int, bytes]:
    if data.startswith(b"RENPY RPC2"):
        pos = 10
        slots: dict[int, bytes] = {}
        while pos + 12 <= len(data):
            slot, start, length = struct.unpack("<III", data[pos : pos + 12])
            pos += 12
            if slot == 0:
                break
            slots[slot] = data[start : start + length]
        return slots
    return {1: data}


def load_rpyc_ast(data: bytes) -> tuple[Any, list[Any]]:
    """Ham .rpyc byte içeriğinden AST listesini yükler (Slot 2 tercihli, Python 2/3 uyumlu)."""
    slots = _read_rpyc_slots(data)
    target_slot = 2 if 2 in slots else 1
    if target_slot not in slots:
        raise ValueError("Geçerli RPYC slot verisi bulunamadı")
    raw = _safe_zlib_decompress(slots[target_slot])
    try:
        loaded = _StubUnpickler(io.BytesIO(raw), encoding="utf-8").load()
    except UnicodeDecodeError:
        loaded = _StubUnpickler(io.BytesIO(raw), encoding="latin1").load()
    if isinstance(loaded, tuple) and len(loaded) >= 2:
        return loaded[0], loaded[1]
    return None, loaded if isinstance(loaded, list) else []


_DEEP_CALL_RE = re.compile(
    r"""(?:^|[^\w.])(?:_|__|renpy\.notify|Notify|Confirm|Tooltip)\(\s*(?:_?\(\s*)?(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""",
    re.MULTILINE,
)
_RENPY_SAY_RE = re.compile(
    r"""renpy\.say\(\s*[^,]+,\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""",
    re.MULTILINE,
)


def _extract_translatable_calls(expr: str) -> list[str]:
    """Python ifadesi içindeki _(\"...\") / _('...') metinlerini ayıklar."""
    found: list[str] = []
    for m in re.finditer(r"""_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*\)""", expr):
        raw = m.group(1) if m.group(1) is not None else m.group(2)
        if raw:
            found.append(unescape_renpy_string(raw))
    return found


def _extract_deep_python_strings(expr: str) -> list[str]:
    """Derin tarama: Python gömülü bildirim, tooltip ve renpy.say metinlerini çıkarır."""
    found: list[str] = []
    seen: set[str] = set()
    for rx in (_DEEP_CALL_RE, _RENPY_SAY_RE):
        for m in rx.finditer(expr):
            raw = m.group(1) if m.group(1) is not None else m.group(2)
            if not raw:
                continue
            val = unescape_renpy_string(raw)
            if val not in seen and is_translatable_text(val):
                seen.add(val)
                found.append(val)
    return found


def extract_from_rpyc_bytes(
    data: bytes, rel_filename: str = "", *, deep_scan: bool = False
) -> RpycParseResult:
    """Derlenmiş .rpyc dosyasından diyalog, menü, ekran metni, font ve karakterleri çıkarır."""
    _, stmts = load_rpyc_ast(data)
    res = RpycParseResult()
    seen_strings: set[str] = set()
    seen_deep: set[str] = set()
    seen_ui: set[str] = set()
    visited_ids: set[int] = set()

    def add_string(txt: str, fname: str, line: int) -> None:
        if not txt or txt in seen_strings:
            return
        seen_strings.add(txt)
        res.strings.append(RpycStringItem(text=txt, filename=fname, linenumber=line))

    def add_deep_string(txt: str, fname: str, line: int) -> None:
        if not txt or txt in seen_strings or txt in seen_deep:
            return
        if not is_translatable_text(txt):
            return
        seen_deep.add(txt)
        res.deep_strings.append(RpycStringItem(text=txt, filename=fname, linenumber=line))

    def add_ui_string(txt: str, fname: str, line: int) -> None:
        if not txt or txt in seen_strings or txt in seen_ui:
            return
        seen_ui.add(txt)
        res.ui_strings.append(RpycStringItem(text=txt, filename=fname, linenumber=line))

    def _scan_expr_as_ui(expr: str, fname: str, line: int, *, force_call_ui: bool = False) -> None:
        if not isinstance(expr, str) or not expr.strip():
            return
        for s in _extract_translatable_calls(expr):
            add_string(s, fname, line)
        target_src = f"_({expr})" if force_call_ui and expr.strip().startswith(('"', "'", "f\"", "f'")) else expr
        for cand in extract_python_ui_strings(target_src, fname, line_offset=max(0, line - 1), deep_scan=deep_scan):
            if force_call_ui or cand.context in ("sl_text", "sl_button", "sl_label", "sl_tooltip", "call_ui"):
                add_string(cand.text, fname, line)
            else:
                add_ui_string(cand.text, fname, line)
        if deep_scan:
            for ds in _extract_deep_python_strings(expr):
                add_deep_string(ds, fname, line)

    def walk(nodes: Any, parent_translate_id: str | None = None) -> None:
        if not isinstance(nodes, (list, tuple)):
            return
        for node in nodes:
            if isinstance(node, (list, tuple)):
                walk(node, parent_translate_id=parent_translate_id)
                continue
            cls = getattr(node, "_cls", "")
            fname = getattr(node, "filename", "") or rel_filename
            line = getattr(node, "linenumber", 0) or 0

            if cls.endswith(".TranslateString"):
                old_s = getattr(node, "old", None)
                new_s = getattr(node, "new", None)
                if isinstance(old_s, str) and old_s:
                    res.translate_strings.append(
                        RpycStringItem(
                            text=old_s,
                            filename=fname,
                            linenumber=line,
                            translated=new_s if isinstance(new_s, str) else "",
                        )
                    )
                continue

            if cls.endswith(".TranslateSay") or cls.endswith(".Say"):
                what = getattr(node, "what", None)
                ident = getattr(node, "identifier", None) or parent_translate_id or ""
                if isinstance(what, str) and what:
                    who = getattr(node, "who", None)
                    attrs = tuple(getattr(node, "attributes", None) or ())
                    res.dialogues.append(
                        RpycDialogue(
                            identifier=str(ident).replace(".", "_"),
                            who=str(who) if who else None,
                            what=what,
                            attributes=attrs,
                            with_expr=getattr(node, "with_", None),
                            filename=fname,
                            linenumber=line,
                        )
                    )
                continue

            if cls.endswith(".Translate"):
                ident = getattr(node, "identifier", None) or parent_translate_id
                walk(
                    getattr(node, "block", None),
                    parent_translate_id=str(ident).replace(".", "_") if ident else None,
                )
                continue

            if cls.endswith(".Menu"):
                items = getattr(node, "items", None) or []
                for item in items:
                    if isinstance(item, (list, tuple)) and item:
                        caption = item[0]
                        if isinstance(caption, str) and caption:
                            add_string(caption, fname, line)
                        for sub in item[1:]:
                            if isinstance(sub, list):
                                walk(sub)

            elif cls.endswith(".Label"):
                lbl_name = getattr(node, "name", None)
                if isinstance(lbl_name, str) and lbl_name:
                    res.label_names.add(lbl_name)

            elif cls.endswith(".Define") or cls.endswith(".Default"):
                varname = str(getattr(node, "varname", "") or "")
                store_name = str(getattr(node, "store", "") or "")
                code = getattr(node, "code", None)
                src = getattr(code, "source", "") if code else ""
                if isinstance(src, str) and src:
                    if "font" in varname.lower() and (
                        store_name in ("store.gui", "gui", "") or varname.startswith("gui.")
                    ):
                        fm = re.match(r"""^\s*(?:_\(\s*)?(?:"([^"]+)"|'([^']+)')""", src.strip())
                        if fm:
                            font_val = fm.group(1) or fm.group(2)
                            font_key = varname if varname.startswith("gui.") else f"gui.{varname}"
                            res.gui_fonts[font_key] = font_val
                    elif varname:
                        simple_var = varname.split(".")[-1]
                        for cand in extract_python_ui_strings(
                            f"{simple_var} = {src}",
                            fname,
                            line_offset=max(0, line - 1),
                            deep_scan=deep_scan,
                        ):
                            add_ui_string(cand.text, fname, line)
                    if "Character" in src:
                        m = re.search(
                            r"""(?:Dynamic)?Character\s*\(\s*(?:_\(\s*)?(?:"([^"]+)"|'([^']+)')""",
                            src,
                        )
                        if m and varname:
                            char_name = m.group(1) or m.group(2)
                            res.characters[varname] = char_name
                            res.character_details.append(
                                {
                                    "var": varname,
                                    "name": char_name,
                                    "filename": fname,
                                    "linenumber": str(line),
                                }
                            )
                    if deep_scan:
                        for ds in _extract_deep_python_strings(src):
                            add_deep_string(ds, fname, line)

            elif cls.endswith(".Python") or cls.endswith(".EarlyPython"):
                code = getattr(node, "code", None)
                src = getattr(code, "source", "") if code else ""
                if isinstance(src, str) and src:
                    for cand in extract_python_ui_strings(
                        src, fname, line_offset=max(0, line - 1), deep_scan=deep_scan
                    ):
                        add_ui_string(cand.text, fname, line)
                    if deep_scan:
                        for ds in _extract_deep_python_strings(src):
                            add_deep_string(ds, fname, line)

            elif cls.endswith(".Screen"):
                screen_obj = getattr(node, "screen", None)
                if screen_obj is not None:
                    sname = getattr(screen_obj, "name", None)
                    if isinstance(sname, str) and sname:
                        res.screen_names.add(sname)
                    walk_screen(screen_obj, fname)

            for attr in ("block", "children"):
                sub = getattr(node, attr, None)
                if isinstance(sub, (list, tuple)):
                    walk(sub)
            entries = getattr(node, "entries", None)
            if isinstance(entries, (list, tuple)):
                for entry in entries:
                    if isinstance(entry, (list, tuple)):
                        for sub in entry:
                            if isinstance(sub, (list, tuple)):
                                walk(sub)

    def walk_screen(obj: Any, fname: str) -> None:
        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk_screen(item, fname)
            return
        if not isinstance(obj, _AstDummy):
            return
        oid = id(obj)
        if oid in visited_ids:
            return
        visited_ids.add(oid)

        line = getattr(obj, "linenumber", 0) or 0
        scls = getattr(obj, "_cls", "")

        # SLDisplayable kontrolü: text, textbutton, label vb.
        disp = getattr(obj, "displayable", None)
        disp_cls = str(getattr(disp, "_cls", "") or "")
        disp_name = str(getattr(obj, "name", "") or "")
        is_text_disp = any(
            tok in disp_cls.lower() or tok in disp_name.lower()
            for tok in ("textbutton", "_text", ".text", "_label", ".label", "tooltip")
        )

        pos = getattr(obj, "positional", None)
        if isinstance(pos, (list, tuple)):
            for idx, p in enumerate(pos):
                if isinstance(p, str):
                    _scan_expr_as_ui(p, fname, line, force_call_ui=(idx == 0 and is_text_disp))

        kw = getattr(obj, "keyword", None)
        if isinstance(kw, (list, tuple)):
            for pair in kw:
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[1], str):
                    kname = str(pair[0] or "").lower()
                    is_ui_kw = kname in ("tooltip", "alt", "text", "title", "caption", "label")
                    _scan_expr_as_ui(pair[1], fname, line, force_call_ui=is_ui_kw)

        # SLPython
        if scls.endswith(".SLPython") or hasattr(obj, "code"):
            code = getattr(obj, "code", None)
            src = getattr(code, "source", "") if code else ""
            if isinstance(src, str) and src:
                _scan_expr_as_ui(src, fname, line)

        # SLDefault
        if scls.endswith(".SLDefault") or (hasattr(obj, "variable") and hasattr(obj, "expression")):
            var = str(getattr(obj, "variable", "") or "")
            expr = getattr(obj, "expression", None)
            if isinstance(expr, str) and expr:
                _scan_expr_as_ui(f"{var} = {expr}" if var else expr, fname, line)

        # SLUse
        sl_args = getattr(obj, "args", None)
        if sl_args is not None:
            arg_list = getattr(sl_args, "arguments", None)
            if isinstance(arg_list, (list, tuple)):
                for pair in arg_list:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[1], str):
                        arg_name = str(pair[0] or "").lower()
                        is_ui_arg = arg_name in ("title", "text", "caption", "label", "tooltip", "subject", "body", "message")
                        _scan_expr_as_ui(pair[1], fname, line, force_call_ui=is_ui_arg)

        for attr in ("children", "block", "entries", "branch"):
            sub = getattr(obj, attr, None)
            if sub is not None:
                walk_screen(sub, fname)

    walk(stmts)
    return res


def extract_from_rpyc_file(
    path: str | Path, rel_filename: str = "", *, deep_scan: bool = False
) -> RpycParseResult:
    p = Path(path)
    return extract_from_rpyc_bytes(p.read_bytes(), rel_filename or p.name, deep_scan=deep_scan)
