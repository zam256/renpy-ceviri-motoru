"""Evrensel yama öncesi güvenlik kapısı ve çevrimdışı .rpy sözdizimi doğrulayıcı."""

from __future__ import annotations

import copy
import re
from typing import Any

from .tags import validate_entry

_STRFTIME_RE = re.compile(r"(?<!%)%[aAbBcdHIjmMpSUwWxXyYZ]")
_ANY_PERCENT_DIRECTIVE_RE = re.compile(
    r"(?<!%)(?:%\([^)]+\)[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|%[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|%[aAbBcdHIjmMpSUwWxXyYZ]"
    r"|%[^\s%\"'])"
)


def validate_strftime_string(source: str, translated: str) -> str | None:
    """Tarih/saat strftime biçim kodlarının (%b, %d, %Y, %H:%M vb.) bozulup bozulmadığını denetler."""
    if not translated:
        return None
    src_cleaned = source.replace("%%", "")
    tr_cleaned = translated.replace("%%", "")
    src_codes = sorted(_STRFTIME_RE.findall(src_cleaned))
    if not src_codes:
        return None

    tr_codes = sorted(_STRFTIME_RE.findall(tr_cleaned))
    if src_codes != tr_codes:
        return f"strftime kodları uyumsuz (beklenen={src_codes}, bulunan={tr_codes})"

    # %k, %İ, %g gibi bozulmuş Türkçe harfli belirteçleri yakala
    allowed_set = set(src_codes)
    for tok in _ANY_PERCENT_DIRECTIVE_RE.findall(tr_cleaned):
        if tok not in allowed_set:
            return f"geçersiz veya bozulmuş tarih belirteci: {tok}"
    return None


def run_pre_apply_safety_gate(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Yama veya ZIP üretilmeden önce tehlikeli satırları (bozuk etiket/strftime/değişken) orijinale düşürür."""
    safe_rows: list[dict[str, Any]] = []
    reverted_count = 0
    strftime_reverted = 0
    tag_var_reverted = 0
    samples: list[dict[str, str]] = []

    for row in rows:
        item = copy.copy(row)
        src = item.get("source_text") or ""
        tr = item.get("translated_text") or ""
        if not tr:
            safe_rows.append(item)
            continue

        reason: str | None = validate_strftime_string(src, tr)
        is_strftime_issue = reason is not None
        if reason is None:
            issues = validate_entry(src, tr)
            errors = [iss for iss in issues if iss.get("severity") == "error"]
            if errors:
                reason = errors[0].get("message") or errors[0].get("code") or "Sözdizimi hatası"

        if reason is not None:
            item["translated_text"] = ""
            reverted_count += 1
            if is_strftime_issue:
                strftime_reverted += 1
            else:
                tag_var_reverted += 1
            if len(samples) < 15:
                samples.append(
                    {
                        "file_rel": str(item.get("file_rel", "")),
                        "translate_id": str(item.get("translate_id", "")),
                        "reason": reason,
                    }
                )

        safe_rows.append(item)

    report = {
        "total_checked": len(rows),
        "reverted_count": reverted_count,
        "strftime_reverted": strftime_reverted,
        "tag_var_reverted": tag_var_reverted,
        "samples": samples,
        "passed_clean": reverted_count == 0,
    }
    return safe_rows, report


def _scan_quoted_literals(line: str) -> tuple[list[str], bool]:
    """Bir Ren'Py satırındaki kaçışlı tırnak dizgelerini okur; eşleşmemiş tırnak varsa unclosed=True döner."""
    literals: list[str] = []
    i = 0
    n = len(line)
    in_quote = False
    buf: list[str] = []
    escaped = False

    while i < n:
        ch = line[i]
        if not in_quote:
            if ch == "#":
                break
            if ch == '"':
                in_quote = True
                buf = []
            elif ch == "'":
                # Tek tırnaklı stringleri de dengeli tüket
                q = ch
                i += 1
                while i < n:
                    if line[i] == "\\" and i + 1 < n:
                        i += 2
                        continue
                    if line[i] == q:
                        break
                    i += 1
                else:
                    return literals, True
        else:
            if escaped:
                buf.append("\\" + ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                literals.append("".join(buf))
                in_quote = False
            else:
                buf.append(ch)
        i += 1

    return literals, in_quote or escaped


def validate_generated_rpy_syntax(rpy_content: str, filename: str = "") -> list[dict[str, Any]]:
    """Üretilen .rpy dosyasını Ren'Py motoru olmadan sözdizimi hatalarına karşı doğrular."""
    errors: list[dict[str, Any]] = []
    text = rpy_content.lstrip("\ufeff")
    lines = text.splitlines()

    in_strings_block = False
    seen_olds: set[str] = set()
    awaiting_new = False

    for idx, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        _, unclosed = _scan_quoted_literals(raw_line)
        if unclosed:
            errors.append(
                {
                    "file": filename,
                    "line": idx,
                    "code": "unclosed_quote",
                    "message": "Kapatılmamış veya kaçışı bozuk tırnak (\"...\").",
                }
            )
            continue

        if not raw_line.startswith((" ", "\t")):
            awaiting_new = False
            if re.match(r"^translate\s+\w+\s+strings\s*:\s*$", stripped):
                in_strings_block = True
            elif re.match(r"^translate\s+\w+\s+[A-Za-z0-9_]+\s*:\s*$", stripped):
                in_strings_block = False
            elif stripped.startswith("translate "):
                in_strings_block = False
                errors.append(
                    {
                        "file": filename,
                        "line": idx,
                        "code": "invalid_translate_header",
                        "message": f"Geçersiz translate bloğu başlığı: {stripped}",
                    }
                )
            continue

        if in_strings_block:
            if stripped.startswith("old "):
                lits, _ = _scan_quoted_literals(stripped)
                if not lits:
                    errors.append(
                        {
                            "file": filename,
                            "line": idx,
                            "code": "malformed_old",
                            "message": "old satırında geçerli tırnaklı metin bulunamadı.",
                        }
                    )
                else:
                    key = lits[0]
                    if key in seen_olds:
                        errors.append(
                            {
                                "file": filename,
                                "line": idx,
                                "code": "duplicate_old",
                                "message": f"Yinelenen old anahtarı: {key[:40]}",
                            }
                        )
                    seen_olds.add(key)
                    awaiting_new = True
            elif stripped.startswith("new "):
                if not awaiting_new:
                    errors.append(
                        {
                            "file": filename,
                            "line": idx,
                            "code": "orphan_new",
                            "message": "Öncesinde 'old' olmayan 'new' satırı.",
                        }
                    )
                lits, _ = _scan_quoted_literals(stripped)
                if not lits:
                    errors.append(
                        {
                            "file": filename,
                            "line": idx,
                            "code": "malformed_new",
                            "message": "new satırında geçerli tırnaklı metin bulunamadı.",
                        }
                    )
                awaiting_new = False

    return errors
