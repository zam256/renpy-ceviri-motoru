"""Ren'Py tl/<lang>/*.rpy dosyaları için kayıpsız ayrıştırıcı ve serileştirici."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class TlEntry:
    file_rel: str
    kind: str  # "dialogue" | "string"
    translate_id: str
    block_index: int
    source_loc: str
    speaker: str | None
    prefix: str
    suffix: str
    source_text: str
    translated_text: str = ""
    extra_lines: list[str] = field(default_factory=list)
    translate_hint: str = ""


_NON_TEXT_PATH_RE = re.compile(
    r"^(?:[\w./-]+/)?[\w.-]+\.(?:png|jpe?g|webp|gif|svg|ttf|otf|woff2?|mp3|ogg|wav|opus|webm|mp4|rpa|rpy|rpyc)$",
    re.IGNORECASE,
)


def unescape_renpy_string(raw: str) -> str:
    """Ren'Py çift/tek tırnak içi kaçış dizilerini mantıksal metne çevirir."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
            if nxt == "r":
                out.append("\r")
                i += 2
                continue
            if nxt in ('"', "'", "\\"):
                out.append(nxt)
                i += 2
                continue
            # Diğer kaçışları (ör. \%, \[) olduğu gibi koru
            out.append("\\" + nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def escape_renpy_string(text: str) -> str:
    """Mantıksal metni Ren'Py çift tırnak içi geçerli dizgeye dönüştürür."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            pass
        elif ch == "\t":
            out.append("\\t")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\\":
            # Halihazırda \% veya \n gibi geçerli kaçış ise koru, değilse \\ yap
            if i + 1 < n and text[i + 1] in ("%", "[", "{", "\\", '"', "'", "n", "t"):
                if text[i + 1] == "\\":
                    out.append("\\\\")
                    i += 2
                    continue
                if text[i + 1] == '"':
                    out.append('\\"')
                    i += 2
                    continue
                out.append("\\" + text[i + 1])
                i += 2
                continue
            out.append("\\\\")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def is_translatable_text(text: str) -> bool:
    """Boş, salt değişken/etiket veya dosya yolu olan metinleri çeviri dışı bırakır."""
    stripped = text.strip()
    if not stripped:
        return False
    if _NON_TEXT_PATH_RE.match(stripped):
        return False
    # Sadece Ren'Py etiket/değişkenlerinden ibaretse (örn. "[name]", "{#file_time}")
    without_tags = re.sub(r"\{[^{}]*\}", "", stripped)
    without_vars = re.sub(r"\[[^\[\]]*\]", "", without_tags)
    without_fmt = re.sub(r"%(?:\([^)]+\))?[0-9.*+-]*[a-zA-Z%]", "", without_vars)
    if not any(ch.isalpha() for ch in without_fmt):
        return False
    return True


def _extract_quoted_literal(line: str) -> tuple[str, str, str] | None:
    """Bir Ren'Py say / old / new satırındaki ana tırnaklı dizgeyi (prefix, unescaped_str, suffix) ayırır."""
    i = 0
    n = len(line)
    in_bracket = 0
    in_paren = 0
    while i < n:
        ch = line[i]
        if ch == "[":
            in_bracket += 1
        elif ch == "]" and in_bracket > 0:
            in_bracket -= 1
        elif ch == "(":
            in_paren += 1
        elif ch == ")" and in_paren > 0:
            in_paren -= 1
        elif ch in ('"', "'") and in_bracket == 0 and in_paren == 0:
            quote = ch
            prefix = line[:i]
            j = i + 1
            while j < n:
                c = line[j]
                if c == "\\":
                    j += 2
                    continue
                if c == quote:
                    raw_inner = line[i + 1 : j]
                    suffix = line[j + 1 :]
                    return prefix, unescape_renpy_string(raw_inner), suffix
                j += 1
            return None
        i += 1
    return None


def _guess_speaker(prefix: str) -> str | None:
    tokens = prefix.strip().split()
    if not tokens:
        return None
    first = tokens[0]
    if first in ("old", "new", "voice", "nvl", "centered", "extend"):
        return None
    return first


def parse_tl_file(content: str, file_rel: str) -> list[TlEntry]:
    """Bir Ren'Py tl/<lang>/*.rpy dosyasını kayıpsız biçimde ayrıştırır."""
    clean = content.lstrip("\ufeff")
    lines = clean.splitlines()
    entries: list[TlEntry] = []

    i = 0
    n = len(lines)
    pending_loc = ""

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("# ") and ":" in stripped and not stripped.startswith("# TODO:"):
            # Kaynak dosya:satır yorumu olabilir
            cand = stripped[2:].strip()
            if re.match(r"^.+:\d+$", cand):
                pending_loc = cand
            i += 1
            continue

        # 1) strings bloğu
        m_str = re.match(r"^translate\s+\S+\s+strings\s*:\s*$", stripped)
        if m_str:
            i += 1
            str_idx = 0
            cur_loc = ""
            while i < n:
                cur = lines[i]
                cur_s = cur.strip()
                if cur and not cur.startswith((" ", "\t")) and not cur_s.startswith("#"):
                    break
                if cur_s.startswith("# ") and re.match(r"^.+:\d+$", cur_s[2:].strip()):
                    cur_loc = cur_s[2:].strip()
                    i += 1
                    continue
                if cur_s.startswith("old "):
                    old_parsed = _extract_quoted_literal(cur_s)
                    target_text = ""
                    j = i + 1
                    while j < n:
                        nxt_s = lines[j].strip()
                        if not nxt_s or nxt_s.startswith("#"):
                            j += 1
                            continue
                        if nxt_s.startswith("new "):
                            new_parsed = _extract_quoted_literal(nxt_s)
                            if new_parsed:
                                target_text = new_parsed[1]
                            j += 1
                        break
                    if old_parsed:
                        entries.append(
                            TlEntry(
                                file_rel=file_rel,
                                kind="string",
                                translate_id="strings",
                                block_index=str_idx,
                                source_loc=cur_loc,
                                speaker=None,
                                prefix="",
                                suffix="",
                                source_text=old_parsed[1],
                                translated_text=target_text,
                            )
                        )
                        str_idx += 1
                    i = j
                    continue
                i += 1
            pending_loc = ""
            continue

        # 2) diyalog bloğu: translate <lang> <identifier>:
        m_dlg = re.match(r"^translate\s+\S+\s+([A-Za-z0-9_]+)\s*:\s*$", stripped)
        if m_dlg:
            ident = m_dlg.group(1)
            if ident == "python":
                # translate <lang> python: bloğunu atla
                i += 1
                while i < n and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                    i += 1
                pending_loc = ""
                continue

            block_loc = pending_loc
            pending_loc = ""
            i += 1
            commented_says: list[tuple[str, str, str]] = []
            active_says: list[tuple[str, str, str]] = []
            extra_lines: list[str] = []

            while i < n:
                cur = lines[i]
                cur_s = cur.strip()
                if cur and not cur.startswith((" ", "\t")) and not cur_s.startswith("#"):
                    break
                if not cur_s:
                    i += 1
                    continue
                if cur_s.startswith("# "):
                    inner = cur_s[2:].strip()
                    # Yorumlanmış orijinal diyalog satırı mı?
                    parsed = _extract_quoted_literal(inner)
                    if parsed is not None and not inner.startswith("voice "):
                        commented_says.append(parsed)
                    i += 1
                    continue
                if cur_s.startswith("#"):
                    i += 1
                    continue
                # Aktif çeviri satırı
                if cur_s.startswith("voice ") or cur_s in ("nvl clear", "pass"):
                    extra_lines.append(cur_s)
                    i += 1
                    continue
                parsed = _extract_quoted_literal(cur_s)
                if parsed is not None:
                    active_says.append(parsed)
                else:
                    extra_lines.append(cur_s)
                i += 1

            # Yorumlu kaynak satırlarla aktif satırları eşleştir
            count = max(len(commented_says), len(active_says))
            for idx in range(count):
                src_tup = commented_says[idx] if idx < len(commented_says) else None
                act_tup = active_says[idx] if idx < len(active_says) else None
                prefix = (src_tup or act_tup)[0]
                suffix = (src_tup or act_tup)[2]
                src_txt = src_tup[1] if src_tup else (act_tup[1] if act_tup else "")
                tr_txt = act_tup[1] if act_tup else ""
                entries.append(
                    TlEntry(
                        file_rel=file_rel,
                        kind="dialogue",
                        translate_id=ident,
                        block_index=idx,
                        source_loc=block_loc,
                        speaker=_guess_speaker(prefix),
                        prefix=prefix,
                        suffix=suffix,
                        source_text=src_txt,
                        translated_text=tr_txt,
                        extra_lines=extra_lines if idx == 0 else [],
                    )
                )
            continue

        i += 1

    return entries


def _one_line(value: str) -> str:
    return re.sub(r"[\r\n]+", " ", str(value or ""))


def serialize_tl_file(entries: list[TlEntry], language: str = "turkish") -> str:
    """TlEntry listesini geçerli Ren'Py .rpy çeviri dosyasına dönüştürür."""
    safe_lang = re.sub(r"[^A-Za-z0-9_]", "", str(language or "")) or "turkish"
    out: list[str] = []
    dialogues = [e for e in entries if e.kind == "dialogue"]
    strings = [e for e in entries if e.kind == "string"]

    # Diyalog bloklarını translate_id bazında grupla (sırayı koru)
    grouped: dict[str, list[TlEntry]] = {}
    order: list[str] = []
    for e in dialogues:
        if e.translate_id not in grouped:
            grouped[e.translate_id] = []
            order.append(e.translate_id)
        grouped[e.translate_id].append(e)

    for tid in order:
        blk = sorted(grouped[tid], key=lambda x: x.block_index)
        first = blk[0]
        safe_tid = re.sub(r"[^A-Za-z0-9_]", "_", str(tid or "")) or "line"
        if first.source_loc:
            out.append(f"# {_one_line(first.source_loc)}")
        out.append(f"translate {safe_lang} {safe_tid}:")
        out.append("")
        for item in blk:
            src_esc = escape_renpy_string(item.source_text)
            pfx = _one_line(item.prefix)
            sfx = _one_line(item.suffix)
            out.append(f'    # {pfx}"{src_esc}"{sfx}')
        for extra in first.extra_lines:
            clean_extra = _one_line(extra).strip()
            if clean_extra:
                out.append(f"    {clean_extra}")
        for item in blk:
            chosen = item.translated_text if item.translated_text else item.source_text
            tr_esc = escape_renpy_string(chosen)
            pfx = _one_line(item.prefix)
            sfx = _one_line(item.suffix)
            out.append(f'    {pfx}"{tr_esc}"{sfx}')
        out.append("")

    if strings:
        out.append(f"translate {safe_lang} strings:")
        out.append("")
        for s in strings:
            if s.source_loc:
                out.append(f"    # {_one_line(s.source_loc)}")
            old_esc = escape_renpy_string(s.source_text)
            chosen = s.translated_text if s.translated_text else s.source_text
            new_esc = escape_renpy_string(chosen)
            out.append(f'    old "{old_esc}"')
            out.append(f'    new "{new_esc}"')
            out.append("")

    return "\ufeff" + "\n".join(out)
