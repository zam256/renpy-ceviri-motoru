"""Ren'Py etiket/değişken koruma, yer tutucu geri yükleme ve QA doğrulama modülü."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .tl_parser import is_translatable_text

# Ren'Py sözdiziminde çevrilmemesi gereken tüm özel ifadeler (öncelik sırasıyla)
_PROTECTED_TOKEN_RE = re.compile(
    r"(\[\[|\{\{|%%"
    r"|\{[^{}]*\}"
    r"|\[[^\[\]]*\]"
    r"|%(?:\([^)]+\))?[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]"
    r"|%[aAbBcdHIjmMpSUwWxXyYZ]"
    r"|\n|\t)"
)

_PLACEHOLDER_RESTORE_RE = re.compile(r"R\s*P\s*T\s*G\s*0*(\d+)\s*X", re.ASCII | re.IGNORECASE)
_LEAKED_PLACEHOLDER_RE = re.compile(r"\bRPTG\d+X\b", re.ASCII | re.IGNORECASE)

_TAG_RE = re.compile(r"\{[^{}]*\}")
_VAR_RE = re.compile(r"\[[^\[\]]*\]")
_FMT_RE = re.compile(
    r"%(?:\([^)]+\))?[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]|%[aAbBcdHIjmMpSUwWxXyYZ]"
)

_ENGLISH_STOPWORDS = {
    "the",
    "and",
    "you",
    "that",
    "this",
    "with",
    "have",
    "from",
    "what",
    "your",
    "they",
    "would",
    "there",
    "about",
    "which",
    "when",
    "will",
    "because",
    "could",
    "should",
    "something",
}


@dataclass
class ProtectedText:
    masked: str
    tokens: list[str]


def protect_text(text: str, glossary: list[dict] | None = None) -> ProtectedText:
    """Ren'Py etiketlerini, değişkenlerini, kaçışları ve sözlük terimlerini korur."""
    tokens: list[str] = []

    def repl_token(m: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(m.group(0))
        return f"RPTG{idx:03d}X"

    masked = _PROTECTED_TOKEN_RE.sub(repl_token, text)

    # Sözlük kurallarını yalnızca korumasız metin parçalarına uygula (RPTG...X içine dokunmadan)
    if glossary:
        sorted_gloss = sorted(
            glossary, key=lambda g: len(g.get("source_term", "")), reverse=True
        )
        for item in sorted_gloss:
            src_term = (item.get("source_term") or "").strip()
            if not src_term or len(src_term) < 2:
                continue
            mode = item.get("mode", "preserve")
            target_term = (item.get("target_term") or src_term).strip()
            replacement_value = src_term if mode == "preserve" else target_term
            pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(src_term)}(?![A-Za-z0-9_])")

            chunks = re.split(r"(RPTG\d{3,}X)", masked)
            new_chunks: list[str] = []
            for ch in chunks:
                if re.fullmatch(r"RPTG\d{3,}X", ch):
                    new_chunks.append(ch)
                else:
                    def repl_gloss(gm: re.Match[str], val: str = replacement_value) -> str:
                        idx = len(tokens)
                        tokens.append(val)
                        return f"RPTG{idx:03d}X"
                    new_chunks.append(pat.sub(repl_gloss, ch))
            masked = "".join(new_chunks)

    return ProtectedText(masked=masked, tokens=tokens)


def restore_text(translated_masked: str, tokens: list[str]) -> tuple[str, list[int]]:
    """Yer tutucuları geri koyar; eksik kalan token indekslerini döndürür."""
    seen_indices: set[int] = set()

    def repl(m: re.Match[str]) -> str:
        idx = int(m.group(1))
        if 0 <= idx < len(tokens):
            seen_indices.add(idx)
            return tokens[idx]
        return m.group(0)

    restored = _PLACEHOLDER_RESTORE_RE.sub(repl, translated_masked)
    # Fazla boşlukları hafifçe temizle (\n etrafındaki yapay boşlukları düzelt)
    restored = re.sub(r" *\n *", "\n", restored)
    missing = [i for i in range(len(tokens)) if i not in seen_indices]
    return restored, missing


def split_text_runs(text: str) -> list[tuple[bool, str]]:
    """Metni (is_protected, chunk) parçalarına böler — güvenli parça-parça çeviri yedeği."""
    parts: list[tuple[bool, str]] = []
    pos = 0
    for m in _PROTECTED_TOKEN_RE.finditer(text):
        if m.start() > pos:
            parts.append((False, text[pos : m.start()]))
        parts.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        parts.append((False, text[pos:]))
    return parts


def _extract_structural_tokens(text: str) -> tuple[list[str], list[str], list[str]]:
    # Önce kaçışlı çiftleri maskele
    cleaned = text.replace("[[", "").replace("{{", "").replace("%%", "")
    tags = _TAG_RE.findall(cleaned)
    vars_ = _VAR_RE.findall(cleaned)
    fmts = _FMT_RE.findall(cleaned)
    return sorted(tags), sorted(vars_), sorted(fmts)


def _check_balanced_tags(text: str) -> list[str]:
    """Ren'Py çiftli etiketlerinin ({i}...{/i}, {b}...{/b}, {color=...}...{/color}) dengesini kontrol eder."""
    cleaned = text.replace("{{", "")
    stack: list[str] = []
    errors: list[str] = []
    paired_names = {"i", "b", "u", "s", "color", "size", "font", "alpha", "outlinecolor", "a"}
    for m in _TAG_RE.finditer(cleaned):
        inner = m.group(0)[1:-1].strip()
        if not inner or inner.startswith("#"):
            continue
        if inner.startswith("/"):
            name = inner[1:].split("=")[0].strip()
            if name in paired_names:
                if not stack or stack[-1] != name:
                    errors.append(f"Dengesiz kapanış etiketi: {{{inner}}}")
                else:
                    stack.pop()
        else:
            name = inner.split("=")[0].strip()
            if name in paired_names:
                stack.append(name)
    for leftover in stack:
        errors.append(f"Kapatılmamış etiket: {{{leftover}}}")
    return errors


def validate_entry(source: str, translated: str) -> list[dict]:
    """Bir çeviri satırını Ren'Py güvenliği ve kalite açısından denetler."""
    issues: list[dict] = []
    if not is_translatable_text(source):
        return issues

    tr = (translated or "").strip()
    if not tr:
        issues.append({"severity": "error", "code": "EMPTY", "message": "Çeviri boş"})
        return issues

    if _LEAKED_PLACEHOLDER_RE.search(tr):
        issues.append(
            {
                "severity": "error",
                "code": "LEAKED_PLACEHOLDER",
                "message": "Koruma yer tutucusu (RPTG...) çeviride kalmış",
            }
        )

    src_tags, src_vars, src_fmts = _extract_structural_tokens(source)
    tr_tags, tr_vars, tr_fmts = _extract_structural_tokens(tr)

    if src_vars != tr_vars:
        issues.append(
            {
                "severity": "error",
                "code": "VAR_MISMATCH",
                "message": f"Değişken uyuşmazlığı: beklenen {src_vars}, bulunan {tr_vars}",
            }
        )
    if src_tags != tr_tags:
        issues.append(
            {
                "severity": "error",
                "code": "TAG_MISMATCH",
                "message": f"Etiket uyuşmazlığı: beklenen {src_tags}, bulunan {tr_tags}",
            }
        )
    if src_fmts != tr_fmts:
        issues.append(
            {
                "severity": "error",
                "code": "FMT_MISMATCH",
                "message": f"Biçim belirtici (%) uyuşmazlığı: {src_fmts} vs {tr_fmts}",
            }
        )

    # Açık/kapalı köşeli parantez dengesi ([[ kaçışı hariç)
    no_esc_br = tr.replace("[[", "")
    if no_esc_br.count("[") != no_esc_br.count("]"):
        issues.append(
            {
                "severity": "error",
                "code": "UNBALANCED_BRACKET",
                "message": "Köşeli parantez [ ] dengesi bozuk",
            }
        )
    no_esc_cu = tr.replace("{{", "")
    if no_esc_cu.count("{") != no_esc_cu.count("}"):
        issues.append(
            {
                "severity": "error",
                "code": "UNBALANCED_BRACE",
                "message": "Süslü parantez { } dengesi bozuk",
            }
        )
    src_balance_errs = _check_balanced_tags(source)
    tr_balance_errs = _check_balanced_tags(tr)
    for err in tr_balance_errs:
        if err not in src_balance_errs:
            issues.append({"severity": "error", "code": "TAG_BALANCE", "message": err})

    # Uyarılar
    if tr == source.strip() and len(source.strip()) > 25:
        words = set(re.findall(r"[a-z]+", source.lower()))
        if len(words & _ENGLISH_STOPWORDS) >= 2:
            issues.append(
                {
                    "severity": "warning",
                    "code": "UNTRANSLATED",
                    "message": "İngilizce cümle çevrilmemiş görünüyor",
                }
            )

    if len(source) > 30:
        ratio = len(tr) / max(1, len(source))
        if ratio > 4.5 or ratio < 0.15:
            issues.append(
                {
                    "severity": "warning",
                    "code": "LENGTH_RATIO",
                    "message": f"Olağandışı uzunluk oranı ({ratio:.1f}x)",
                }
            )

    return issues


def auto_repair_translation(source: str, translated: str) -> str | None:
    """Basit QA hatalarını otomatik onarmayı dener; düzeltilemezse None döner."""
    if not translated or not translated.strip():
        return None
    fixed = translated
    # Eksik kalan değişkenleri veya {nw}/{w}/{p} gibi son etiketleri ekle
    src_tags, src_vars, _ = _extract_structural_tokens(source)
    tr_tags, tr_vars, _ = _extract_structural_tokens(fixed)

    # Fazladan boşluklu yer tutucuları temizle
    fixed = _LEAKED_PLACEHOLDER_RE.sub("", fixed).strip()

    if src_vars == tr_vars and src_tags == tr_tags and not _LEAKED_PLACEHOLDER_RE.search(fixed):
        return fixed
    return None
