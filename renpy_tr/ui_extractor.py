"""Ren'Py ekranları (SL2), Python veri yapıları ve harici veri dosyaları için kapsamlı UI metin çıkarıcı."""

from __future__ import annotations

import ast
import csv
import io
import json
import re
import textwrap
from dataclasses import dataclass
from typing import Any

from .tl_parser import is_translatable_text, unescape_renpy_string


@dataclass
class UiCandidate:
    text: str
    file_rel: str
    linenumber: int
    context: str


UI_FIELD_NAMES: set[str] = {
    "title",
    "subject",
    "body",
    "message",
    "msg",
    "text",
    "caption",
    "label",
    "desc",
    "description",
    "content",
    "header",
    "footer",
    "subtitle",
    "summary",
    "sender",
    "author",
    "recipient",
    "hint",
    "tooltip",
    "prompt",
    "question",
    "answer",
    "reply",
    "status",
    "note",
    "notes",
    "bio",
    "info",
    "tab",
    "button",
    "btn",
    "headline",
    "article",
    "post",
    "comment",
    "news",
    "alert",
    "error",
    "warning",
    "notif",
    "notification",
    "task",
    "quest",
    "objective",
    "goal",
    "location",
    "place",
    "app_name",
    "window_title",
    "page_title",
    "placeholder",
    "name",
    "display_name",
    "username",
    "from_name",
    "to_name",
    "preview",
    "snippet",
    "detail",
    "details",
    "category",
    "topic",
    "help",
    "about",
    "menu",
    "option",
    "choice",
}

NON_UI_FIELD_NAMES: set[str] = {
    "id",
    "uid",
    "key",
    "code",
    "icon",
    "image",
    "img",
    "bg",
    "background",
    "avatar",
    "pic",
    "photo",
    "thumb",
    "thumbnail",
    "sound",
    "sfx",
    "music",
    "audio",
    "voice",
    "font",
    "style",
    "color",
    "colour",
    "screen",
    "label_name",
    "jump",
    "call",
    "action",
    "url",
    "href",
    "link",
    "path",
    "file",
    "filename",
    "filepath",
    "src",
    "type",
    "kind",
    "tag",
    "var",
    "flag",
    "state",
    "condition",
    "cond",
    "expr",
    "class",
    "css",
    "align",
    "pos",
    "size",
    "width",
    "height",
    "xalign",
    "yalign",
    "xpos",
    "ypos",
    "xsize",
    "ysize",
    "channel",
    "transition",
    "transform",
    "animation",
    "anim",
    "shader",
    "cursor",
    "hotkey",
    "shortcut",
}

NON_UI_CALLS: set[str] = {
    "renpy.show",
    "renpy.hide",
    "renpy.scene",
    "renpy.play",
    "renpy.music.play",
    "renpy.music.stop",
    "renpy.sound.play",
    "renpy.jump",
    "renpy.call",
    "renpy.show_screen",
    "renpy.hide_screen",
    "renpy.get_screen",
    "renpy.loadable",
    "renpy.file",
    "renpy.open_file",
    "renpy.exists",
    "renpy.image",
    "renpy.display.im.Image",
    "Image",
    "Solid",
    "Frame",
    "Transform",
    "At",
    "Show",
    "Hide",
    "Jump",
    "Call",
    "Play",
    "Stop",
    "Queue",
    "SetVariable",
    "ToggleVariable",
    "SetField",
    "ToggleField",
    "SetDict",
    "SetScreenVariable",
    "FileAction",
    "FileSave",
    "FileLoad",
    "FileDelete",
    "Preference",
    "Style",
    "getattr",
    "hasattr",
    "setattr",
    "delattr",
    "open",
    "io.open",
    "re.compile",
    "re.search",
    "re.match",
    "re.sub",
    "re.findall",
    "isinstance",
    "os.path.join",
    "os.environ.get",
}

_UI_CALL_ARG0: set[str] = {
    "_",
    "__",
    "renpy.translate_string",
    "Text",
    "TextButton",
    "Tooltip",
    "Notify",
    "Confirm",
    "renpy.notify",
    "renpy.input",
    "renpy.confirm",
}

RENPY_TECH_WORDS: set[str] = {
    "left",
    "right",
    "center",
    "top",
    "bottom",
    "true",
    "false",
    "none",
    "null",
    "auto",
    "dissolve",
    "fade",
    "vpunch",
    "hpunch",
    "ease",
    "linear",
    "hover",
    "idle",
    "selected",
    "insensitive",
    "activate",
    "focus",
    "unfocus",
    "utf-8",
    "utf8",
    "latin1",
    "ascii",
    "rb",
    "wb",
    "r",
    "w",
    "a",
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "head",
    "options",
    "rgb",
    "rgba",
    "png",
    "jpg",
    "webp",
    "ogg",
    "mp3",
    "wav",
    "ttf",
    "otf",
    "json",
    "txt",
    "rpy",
    "rpyc",
}

_IGNORED_DATA_FILES: set[str] = {
    "script_version.txt",
    "build_info.json",
    "log.txt",
    "traceback.txt",
    "errors.txt",
    "readme.txt",
    "license.txt",
    "changelog.txt",
    ".renpy_tr_manifest.json",
    "_renpy_tr_ui_map.json",
    "_renpy_tr_missed.jsonl",
}

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_URL_RE = re.compile(r"^(?:https?://|www\.|mailto:)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}$")
_KEY_NAME_RE = re.compile(r"^(?:K_|alt_|shift_|ctrl_|meta_|mouse_|joy_|pad_)[A-Za-z0-9_]+$")
_SNAKE_CASE_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$")
_UPPER_SNAKE_RE = re.compile(r"^[A-Z0-9]+(?:_[A-Z0-9]+)+$")
_KEBAB_CASE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
_CAMEL_CASE_RE = re.compile(r"^[a-z]+[A-Z][A-Za-z0-9]*$")
_DOTTED_PATH_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|webp|gif|svg|bmp|ico|ttf|otf|woff2?|ttc|mp3|ogg|wav|opus|flac|webm|mp4|mkv|avi|rpa|rpy|rpyc|rpym|rpymc|py|json|csv|txt|xml|yaml|yml)$",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_PLACEHOLDER_STRIP_RE = re.compile(
    r"%\([^)]+\)[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|%[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|\[[^\[\]]*\]"
    r"|\{[^{}]*\}"
)

_HIGH_TRUST_CONTEXTS = {
    "sl_text",
    "sl_button",
    "sl_label",
    "sl_tooltip",
    "call_ui",
    "ui_key",
    "template",
    "captured",
}


def _field_matches(name: str, fieldset: set[str]) -> bool:
    if not name:
        return False
    low = name.strip().lower()
    if not low:
        return False
    if low in fieldset:
        return True
    parts = [p for p in low.split("_") if p]
    if parts and parts[-1] in fieldset:
        return True
    return any(low.endswith(f"_{item}") for item in fieldset)


def _strip_tags_and_placeholders(text: str) -> str:
    return _PLACEHOLDER_STRIP_RE.sub(" ", text).strip()


def is_likely_ui_text(
    text: str,
    *,
    context_hint: str = "py_generic",
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> bool:
    """Bir metnin teknik anahtar/yol değil gerçek arayüz/bilgisayar metni olup olmadığını denetler."""
    if not isinstance(text, str):
        return False
    s = text.strip()
    if not s:
        return False
    if not is_translatable_text(s):
        return False

    if len(s) == 1 and not _CJK_RE.search(s):
        return False
    if exclude_ids and s in exclude_ids:
        return False
    if s.lower() in RENPY_TECH_WORDS:
        return False
    if _HEX_COLOR_RE.match(s) or _URL_RE.match(s) or _EMAIL_RE.match(s) or _KEY_NAME_RE.match(s):
        return False

    # Dosya yolu / uzantısı kontrolü (boşluksuz tek token)
    if " " not in s and ("\n" not in s):
        if "/" in s or "\\" in s or _EXT_RE.search(s):
            return False
        if _SNAKE_CASE_RE.match(s) or _UPPER_SNAKE_RE.match(s) or _KEBAB_CASE_RE.match(s):
            return False
        if _CAMEL_CASE_RE.match(s) or _DOTTED_PATH_RE.match(s):
            return False

    clean = _strip_tags_and_placeholders(s)
    alpha_count = sum(1 for ch in clean if ch.isalpha())
    if alpha_count < 2 and not _CJK_RE.search(clean):
        return False

    if context_hint in _HIGH_TRUST_CONTEXTS:
        return True

    # py_generic, data_json, data_txt, data_csv
    words = [w for w in clean.split() if any(ch.isalpha() for ch in w)]
    if len(words) >= 2:
        return True
    if clean.endswith((".", "!", "?", "…", ":")) and alpha_count >= 3:
        return True
    if _CJK_RE.search(clean):
        return True

    if deep_scan and len(words) == 1:
        w = words[0]
        if len(w) >= 3 and w[0].isupper() and not w.isupper():
            return True

    return False


def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _ast_expr_to_template(node: ast.AST) -> str | None:
    """f-string, + birleştirme, % biçimleme veya .format() ifadelerinden %(N)s şablonu üretir."""
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        idx = 1
        has_dynamic = False
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value.replace("%", "%%"))
            elif isinstance(val, ast.FormattedValue):
                has_dynamic = True
                parts.append(f"%({idx})s")
                idx += 1
            else:
                return None
        if not has_dynamic:
            return None
        tpl = "".join(parts)
        return _validate_template_candidate(tpl)

    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        flat = _flatten_add(node)
        if flat is None or len(flat) < 2:
            return None
        has_str = any(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in flat)
        has_dyn = any(not (isinstance(x, ast.Constant) and isinstance(x.value, str)) for x in flat)
        if not (has_str and has_dyn):
            return None
        parts = []
        idx = 1
        for item in flat:
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                parts.append(item.value.replace("%", "%%"))
            else:
                parts.append(f"%({idx})s")
                idx += 1
        return _validate_template_candidate("".join(parts))

    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
            raw = node.left.value
            norm = _normalize_percent_placeholders(raw)
            return _validate_template_candidate(norm)

    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        norm = _normalize_format_placeholders(node.func.value.value)
        return _validate_template_candidate(norm)

    return None


def _flatten_add(node: ast.AST) -> list[ast.AST] | None:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _flatten_add(node.left)
        right = _flatten_add(node.right)
        if left is None or right is None:
            return None
        return left + right
    return [node]


def _normalize_percent_placeholders(raw: str) -> str:
    # Halihazırda %(name)s varsa koru, adsız %s/%d varsa %(1)s, %(2)s yap
    if re.search(r"%\([^)]+\)", raw):
        return raw
    idx = 0

    def repl(m: re.Match[str]) -> str:
        nonlocal idx
        if m.group(0) == "%%":
            return "%%"
        idx += 1
        return f"%({idx})s"

    return re.sub(
        r"%%|%[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]",
        repl,
        raw,
    )


def _normalize_format_placeholders(raw: str) -> str:
    # {0} veya {} ifadelerini %(1)s biçimine çevir ki Ren'Py süslü etiket sayılmasın
    auto_idx = 0

    def repl(m: re.Match[str]) -> str:
        nonlocal auto_idx
        inner = m.group(1).split(":")[0].split("!")[0].strip()
        if inner == "":
            auto_idx += 1
            return f"%({auto_idx})s"
        if inner.isdigit():
            return f"%({int(inner) + 1})s"
        safe = re.sub(r"[^A-Za-z0-9_]", "_", inner) or "val"
        return f"%({safe})s"

    temp = raw.replace("{{", "<<<LBRACE>>>").replace("}}", "<<<RBRACE>>>")
    temp = temp.replace("%", "%%")
    temp = re.sub(r"\{([^{}]*)\}", repl, temp)
    return temp.replace("<<<LBRACE>>>", "{{").replace("<<<RBRACE>>>", "}}")


def _validate_template_candidate(tpl: str) -> str | None:
    if not tpl:
        return None
    stripped_static = _PLACEHOLDER_STRIP_RE.sub(" ", tpl).strip()
    alpha_count = sum(1 for ch in stripped_static if ch.isalpha())
    if alpha_count < 2 and not _CJK_RE.search(stripped_static):
        return None
    if not is_likely_ui_text(tpl, context_hint="template", deep_scan=False):
        return None
    return tpl


def extract_python_ui_strings(
    source: str,
    rel_file: str,
    *,
    line_offset: int = 0,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[UiCandidate]:
    """Python kaynak bloğundan UI metinlerini ve dinamik şablonları çıkarır."""
    if not source or not source.strip():
        return []
    dedented = textwrap.dedent(source)
    try:
        tree = ast.parse(dedented)
    except SyntaxError:
        return _regex_python_fallback(
            dedented, rel_file, line_offset=line_offset, deep_scan=deep_scan, exclude_ids=exclude_ids
        )

    found: list[UiCandidate] = []
    seen: set[str] = set()

    def add_candidate(txt: str, node: ast.AST, ctx: str) -> None:
        if not txt or txt in seen:
            return
        if not is_likely_ui_text(txt, context_hint=ctx, deep_scan=deep_scan, exclude_ids=exclude_ids):
            return
        seen.add(txt)
        line = (getattr(node, "lineno", 1) or 1) + line_offset
        found.append(UiCandidate(text=txt, file_rel=rel_file, linenumber=line, context=ctx))

    class _Visitor(ast.NodeVisitor):
        def visit_expr(self, node: ast.AST, ctx: str) -> None:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                add_candidate(node.value, node, ctx)
                return

            if isinstance(node, (ast.JoinedStr, ast.BinOp)):
                tpl = _ast_expr_to_template(node)
                if tpl:
                    add_candidate(tpl, node, "template")
                if isinstance(node, ast.JoinedStr):
                    for val in node.values:
                        if isinstance(val, ast.FormattedValue):
                            self.visit_expr(val.value, ctx)
                    return
                if isinstance(node, ast.BinOp):
                    self.visit_expr(node.left, ctx)
                    self.visit_expr(node.right, ctx)
                    return

            if isinstance(node, ast.Call):
                self._visit_call(node, ctx)
                return

            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if v is None:
                        continue
                    key_name = k.value if isinstance(k, ast.Constant) and isinstance(k.value, str) else ""
                    if _field_matches(key_name, NON_UI_FIELD_NAMES):
                        continue
                    sub_ctx = "ui_key" if _field_matches(key_name, UI_FIELD_NAMES) else ctx
                    self.visit_expr(v, sub_ctx)
                return

            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                for elt in node.elts:
                    self.visit_expr(elt, ctx)
                return

            if isinstance(node, ast.IfExp):
                self.visit_expr(node.body, ctx)
                self.visit_expr(node.orelse, ctx)
                return

            self.generic_visit(node)

        def _visit_call(self, node: ast.Call, parent_ctx: str) -> None:
            # .format(...) çağrısı ise önce şablon dene
            tpl = _ast_expr_to_template(node)
            if tpl:
                add_candidate(tpl, node, "template")
                for a in node.args:
                    self.visit_expr(a, parent_ctx)
                for kw in node.keywords:
                    self.visit_expr(kw.value, parent_ctx)
                return

            fname = _dotted_name(node.func)
            if fname in NON_UI_CALLS:
                return

            # dict.get("key", "Default Text") -> yalnız varsayılan argüman (index 1)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and len(node.args) >= 2:
                self.visit_expr(node.args[1], parent_ctx)
                return

            for idx, arg in enumerate(node.args):
                arg_ctx = parent_ctx
                if idx == 0 and (fname in _UI_CALL_ARG0 or fname.split(".")[-1] in _UI_CALL_ARG0):
                    arg_ctx = "call_ui"
                elif idx == 1 and fname == "renpy.say":
                    arg_ctx = "call_ui"
                self.visit_expr(arg, arg_ctx)

            for kw in node.keywords:
                kname = kw.arg or ""
                if _field_matches(kname, NON_UI_FIELD_NAMES):
                    continue
                kw_ctx = "ui_key" if _field_matches(kname, UI_FIELD_NAMES) else parent_ctx
                self.visit_expr(kw.value, kw_ctx)

        def visit_Assign(self, node: ast.Assign) -> Any:
            target_names = []
            for t in node.targets:
                if isinstance(t, ast.Name):
                    target_names.append(t.id)
                elif isinstance(t, ast.Attribute):
                    target_names.append(t.attr)
            if target_names and all(_field_matches(tn, NON_UI_FIELD_NAMES) for tn in target_names):
                return
            ctx = "ui_key" if any(_field_matches(tn, UI_FIELD_NAMES) for tn in target_names) else "py_generic"
            self.visit_expr(node.value, ctx)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> Any:
            if node.value is None:
                return
            tname = ""
            if isinstance(node.target, ast.Name):
                tname = node.target.id
            elif isinstance(node.target, ast.Attribute):
                tname = node.target.attr
            if _field_matches(tname, NON_UI_FIELD_NAMES):
                return
            ctx = "ui_key" if _field_matches(tname, UI_FIELD_NAMES) else "py_generic"
            self.visit_expr(node.value, ctx)

        def visit_AugAssign(self, node: ast.AugAssign) -> Any:
            tname = ""
            if isinstance(node.target, ast.Name):
                tname = node.target.id
            elif isinstance(node.target, ast.Attribute):
                tname = node.target.attr
            if _field_matches(tname, NON_UI_FIELD_NAMES):
                return
            ctx = "ui_key" if _field_matches(tname, UI_FIELD_NAMES) else "py_generic"
            self.visit_expr(node.value, ctx)

        def visit_Call(self, node: ast.Call) -> Any:
            self._visit_call(node, "py_generic")

        def visit_Dict(self, node: ast.Dict) -> Any:
            self.visit_expr(node, "py_generic")

        def visit_Return(self, node: ast.Return) -> Any:
            if node.value is not None:
                self.visit_expr(node.value, "py_generic")

        def visit_Compare(self, node: ast.Compare) -> Any:
            # Karşılaştırmalardaki sabit stringler (if tab == "inbox":) asla UI metni değildir
            return

    _Visitor().visit(tree)
    return found


def _regex_python_fallback(
    source: str,
    rel_file: str,
    *,
    line_offset: int = 0,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[UiCandidate]:
    found: list[UiCandidate] = []
    seen: set[str] = set()
    patterns = [
        ("call_ui", r"""(?:^|[^\w.])(?:_|__|renpy\.notify|Notify|Confirm|Tooltip|Text|TextButton)\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')"""),
        ("call_ui", r"""\brenpy\.say\(\s*[^,]+,\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')"""),
        ("py_generic", r"""(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')"""),
    ]
    for ctx, pat in patterns:
        for m in re.finditer(pat, source, re.MULTILINE):
            raw = m.group(1) if m.group(1) is not None else m.group(2)
            if not raw:
                continue
            val = unescape_renpy_string(raw)
            if val in seen:
                continue
            if not is_likely_ui_text(val, context_hint=ctx, deep_scan=deep_scan, exclude_ids=exclude_ids):
                continue
            seen.add(val)
            line = source[: m.start()].count("\n") + 1 + line_offset
            found.append(UiCandidate(text=val, file_rel=rel_file, linenumber=line, context=ctx))
    return found


_SL_STMT_RE = re.compile(
    r"""^\s*(textbutton|text|label|tooltip|alt)\s+(.+)$""",
    re.MULTILINE,
)
_SL_PROP_RE = re.compile(
    r"""\b(tooltip|alt)\s+(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*\))"""
)
_PY_BLOCK_HDR_RE = re.compile(
    r"""^(\s*)(?:init\s+(?:-?\d+\s+)?python(?:\s+hide)?|python(?:\s+early|\s+hide)?)\s*:\s*(?:#.*)?$"""
)
_DEF_STMT_RE = re.compile(r"""^\s*(?:default|define)\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*=\s*(.+)$""")


def _collect_balanced_statement(lines: list[str], start_idx: int, first_rhs: str) -> tuple[str, int]:
    """Çok satırlı default/define ifadelerini parantez dengesiyle toplar."""
    buf = [first_rhs]
    depth = _paren_balance(first_rhs)
    idx = start_idx + 1
    while depth > 0 and idx < len(lines):
        nxt = lines[idx]
        buf.append(nxt)
        depth += _paren_balance(nxt)
        idx += 1
    return "\n".join(buf), idx


def _paren_balance(line: str) -> int:
    depth = 0
    in_q: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
        else:
            if ch == "#":
                break
            if ch in ('"', "'"):
                in_q = ch
            elif ch in ("(", "[", "{"):
                depth += 1
            elif ch in (")", "]", "}"):
                depth -= 1
        i += 1
    return depth


def _strip_sl_trailing_clauses(expr: str) -> str:
    """'textbutton "Inbox" action ...' içinden ilk ifade parçasını ayıklamaya yardımcı olur."""
    s = expr.strip()
    if s.endswith(":"):
        s = s[:-1].rstrip()
    return s


def _extract_leading_expr(expr: str) -> str:
    """Ren'Py screen satırının başındaki ilk geçerli ifadeyi ('...' veya _(...) veya f'...') ayırır."""
    s = _strip_sl_trailing_clauses(expr)
    if not s:
        return ""
    # _(...) veya f"..." veya "..." ile başlıyorsa dengeli ilk tokeni al
    i = 0
    n = len(s)
    if s[0] in ("f", "F", "r", "R", "u", "U") and n > 1 and s[1] in ('"', "'"):
        i = 1
    if s[i] in ('"', "'"):
        q = s[i]
        j = i + 1
        while j < n:
            if s[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if s[j] == q:
                return s[: j + 1]
            j += 1
        return s
    if s.startswith(("_((", "_(", "__(")):
        depth = 0
        in_q: str | None = None
        j = 0
        while j < n:
            ch = s[j]
            if in_q:
                if ch == "\\" and j + 1 < n:
                    j += 2
                    continue
                if ch == in_q:
                    in_q = None
            else:
                if ch in ('"', "'"):
                    in_q = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        return s[: j + 1]
            j += 1
    return s


def extract_rpy_ui_and_python_strings(
    text: str,
    rel_file: str,
    *,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[UiCandidate]:
    """Ren'Py .rpy / .rpym dosyasından Screen Language, Python blokları ve default/define UI metinlerini çıkarır."""
    found: list[UiCandidate] = []
    seen: set[str] = set()

    def emit(cand: UiCandidate) -> None:
        if cand.text not in seen:
            seen.add(cand.text)
            found.append(cand)

    lines = text.splitlines()
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        # 1) init python / python bloğu
        m_py = _PY_BLOCK_HDR_RE.match(line)
        if m_py:
            base_indent = len(m_py.group(1).expandtabs(4))
            block_start = i + 1
            j = block_start
            block_lines: list[str] = []
            while j < n:
                cur = lines[j]
                if not cur.strip():
                    block_lines.append("")
                    j += 1
                    continue
                cur_indent = len(cur[: len(cur) - len(cur.lstrip(" \t"))].expandtabs(4))
                if cur_indent <= base_indent:
                    break
                block_lines.append(cur)
                j += 1
            if block_lines:
                for cand in extract_python_ui_strings(
                    "\n".join(block_lines),
                    rel_file,
                    line_offset=block_start,
                    deep_scan=deep_scan,
                    exclude_ids=exclude_ids,
                ):
                    emit(cand)
            i = j
            continue

        # 2) Tek satırlık $ ... python ifadesi
        if stripped.startswith("$ "):
            py_expr = stripped[2:]
            for cand in extract_python_ui_strings(
                py_expr,
                rel_file,
                line_offset=i,
                deep_scan=deep_scan,
                exclude_ids=exclude_ids,
            ):
                emit(cand)
            i += 1
            continue

        # 3) default / define (çok satırlı dict/list dahil)
        m_def = _DEF_STMT_RE.match(line)
        if m_def:
            varname = m_def.group(1)
            rhs = m_def.group(2)
            full_rhs, next_i = _collect_balanced_statement(lines, i, rhs)
            if not (varname.startswith("gui.") and "font" in varname.lower()):
                simple_var = varname.split(".")[-1]
                py_stmt = f"{simple_var} = {full_rhs}"
                for cand in extract_python_ui_strings(
                    py_stmt,
                    rel_file,
                    line_offset=i,
                    deep_scan=deep_scan,
                    exclude_ids=exclude_ids,
                ):
                    emit(cand)
            i = next_i
            continue

        # 4) Screen Language: text, textbutton, label, tooltip, alt
        m_sl = _SL_STMT_RE.match(line)
        if m_sl:
            kw = m_sl.group(1)
            rest = m_sl.group(2)
            lead = _extract_leading_expr(rest)
            ctx_map = {
                "text": "sl_text",
                "textbutton": "sl_button",
                "label": "sl_label",
                "tooltip": "sl_tooltip",
                "alt": "sl_tooltip",
            }
            ctx = ctx_map.get(kw, "sl_text")
            if lead:
                for cand in extract_python_ui_strings(
                    f"_({lead})" if lead.startswith(('"', "'", "f\"", "f'")) else lead,
                    rel_file,
                    line_offset=i,
                    deep_scan=deep_scan,
                    exclude_ids=exclude_ids,
                ):
                    cand.context = ctx if cand.context == "call_ui" else cand.context
                    emit(cand)

        # 5) Satır içi özellik/aksiyonlar (tooltip "...", Notify("..."), Confirm("..."))
        for pm in _SL_PROP_RE.finditer(line):
            raw = next((g for g in pm.groups()[1:] if g is not None), None)
            if raw:
                val = unescape_renpy_string(raw)
                if is_likely_ui_text(val, context_hint="sl_tooltip", deep_scan=deep_scan, exclude_ids=exclude_ids):
                    emit(UiCandidate(text=val, file_rel=rel_file, linenumber=i + 1, context="sl_tooltip"))

        for cm in re.finditer(
            r"""\b(?:Notify|Confirm|Tooltip|renpy\.notify|renpy\.confirm)\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""",
            line,
        ):
            raw = cm.group(1) if cm.group(1) is not None else cm.group(2)
            if raw:
                val = unescape_renpy_string(raw)
                if is_likely_ui_text(val, context_hint="call_ui", deep_scan=deep_scan, exclude_ids=exclude_ids):
                    emit(UiCandidate(text=val, file_rel=rel_file, linenumber=i + 1, context="call_ui"))

        i += 1

    return found


def should_scan_data_file(rel_path: str, size_bytes: int) -> bool:
    """Harici veri dosyasının (.json/.txt/.csv) metin taramasına uygun olup olmadığını denetler."""
    if size_bytes <= 0 or size_bytes > 2 * 1024 * 1024:
        return False
    norm = rel_path.replace("\\", "/").lstrip("/")
    low = norm.lower()
    if low.startswith(("tl/", "cache/")):
        return False
    fname = low.rsplit("/", 1)[-1]
    if fname in _IGNORED_DATA_FILES:
        return False
    return low.endswith((".json", ".txt", ".csv"))


def extract_external_data_strings(
    raw_text: str,
    rel_file: str,
    *,
    deep_scan: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[UiCandidate]:
    """Harici .json, .csv ve .txt veri dosyalarından UI metinlerini çıkarır."""
    if not raw_text or not raw_text.strip():
        return []
    low = rel_file.lower()
    found: list[UiCandidate] = []
    seen: set[str] = set()

    def add(txt: str, line_no: int, ctx: str) -> None:
        if not txt or txt in seen:
            return
        if not is_likely_ui_text(txt, context_hint=ctx, deep_scan=deep_scan, exclude_ids=exclude_ids):
            return
        seen.add(txt)
        found.append(UiCandidate(text=txt, file_rel=rel_file, linenumber=line_no, context=ctx))

    if low.endswith(".json"):
        try:
            data = json.loads(raw_text)
        except Exception:
            return []

        def walk_json(obj: Any, ctx: str) -> None:
            if isinstance(obj, str):
                add(obj, 1, ctx)
            elif isinstance(obj, list):
                for item in obj:
                    walk_json(item, ctx)
            elif isinstance(obj, dict):
                for k, v in obj.items():
                    k_str = str(k)
                    if _field_matches(k_str, NON_UI_FIELD_NAMES):
                        continue
                    sub_ctx = "ui_key" if _field_matches(k_str, UI_FIELD_NAMES) else "data_json"
                    walk_json(v, sub_ctx)

        walk_json(data, "data_json")
        return found

    if low.endswith(".csv"):
        try:
            reader = csv.reader(io.StringIO(raw_text))
            rows = list(reader)
        except Exception:
            return []
        if not rows:
            return []
        headers = [h.strip() for h in rows[0]]
        for r_idx, row in enumerate(rows[1:], start=2):
            for c_idx, cell in enumerate(row):
                col_name = headers[c_idx] if c_idx < len(headers) else ""
                if _field_matches(col_name, NON_UI_FIELD_NAMES):
                    continue
                ctx = "ui_key" if _field_matches(col_name, UI_FIELD_NAMES) else "data_csv"
                add(cell, r_idx, ctx)
        return found

    if low.endswith(".txt"):
        for line_no, line in enumerate(raw_text.splitlines(), start=1):
            s = line.strip()
            if s:
                add(s, line_no, "data_txt")
        return found

    return []
