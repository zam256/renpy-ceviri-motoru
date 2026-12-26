"""Oyun paketleme profili, kaynak dil algılama ve otomatik çeviri motoru önericisi."""

from __future__ import annotations

import re
from typing import Any

LANG_LABELS: dict[str, str] = {
    "eng_Latn": "İngilizce",
    "rus_Cyrl": "Rusça",
    "jpn_Jpan": "Japonca",
    "zho_Hans": "Çince",
    "kor_Hang": "Korece",
    "deu_Latn": "Almanca",
    "fra_Latn": "Fransızca",
    "spa_Latn": "İspanyolca",
    "tur_Latn": "Türkçe",
}

_STOPWORDS: dict[str, set[str]] = {
    "deu_Latn": {"der", "die", "das", "und", "ist", "nicht", "ich", "ein", "eine", "mit", "für", "auf"},
    "fra_Latn": {"le", "la", "les", "est", "une", "des", "pas", "que", "pour", "avec", "dans", "je"},
    "spa_Latn": {"el", "la", "los", "las", "que", "por", "para", "con", "una", "pero", "como", "está"},
}


def detect_source_language(texts: list[str], fallback: str = "eng_Latn") -> dict[str, Any]:
    """Metin örneklerinden baskın kaynak dili (alfabe + anahtar kelime) algılar."""
    cleaned = [t.strip() for t in texts if isinstance(t, str) and len(t.strip()) >= 2]
    if not cleaned:
        return {
            "code": fallback,
            "label": LANG_LABELS.get(fallback, fallback),
            "confidence": 0.0,
            "script": "unknown",
            "sample_count": 0,
        }

    joined = " ".join(cleaned[:250])
    total_alpha = sum(1 for ch in joined if ch.isalpha())
    if total_alpha == 0:
        return {
            "code": fallback,
            "label": LANG_LABELS.get(fallback, fallback),
            "confidence": 0.0,
            "script": "unknown",
            "sample_count": len(cleaned),
        }

    cyrillic = sum(1 for ch in joined if "\u0400" <= ch <= "\u04FF")
    kana = sum(1 for ch in joined if "\u3040" <= ch <= "\u30FF")
    hangul = sum(1 for ch in joined if "\uAC00" <= ch <= "\uD7AF")
    cjk = sum(1 for ch in joined if "\u4E00" <= ch <= "\u9FFF")
    turkish_spec = sum(1 for ch in joined if ch in "ğĞıİöÖüÜşŞçÇ")

    if cyrillic / total_alpha >= 0.25:
        code = "rus_Cyrl"
        return {
            "code": code,
            "label": LANG_LABELS[code],
            "confidence": round(min(1.0, cyrillic / total_alpha + 0.2), 2),
            "script": "cyrillic",
            "sample_count": len(cleaned),
        }
    if kana >= 3 and (kana + cjk) / total_alpha >= 0.2:
        code = "jpn_Jpan"
        return {
            "code": code,
            "label": LANG_LABELS[code],
            "confidence": round(min(1.0, (kana + cjk) / total_alpha + 0.2), 2),
            "script": "japanese",
            "sample_count": len(cleaned),
        }
    if hangul / total_alpha >= 0.2:
        code = "kor_Hang"
        return {
            "code": code,
            "label": LANG_LABELS[code],
            "confidence": round(min(1.0, hangul / total_alpha + 0.2), 2),
            "script": "hangul",
            "sample_count": len(cleaned),
        }
    if cjk / total_alpha >= 0.25:
        code = "zho_Hans"
        return {
            "code": code,
            "label": LANG_LABELS[code],
            "confidence": round(min(1.0, cjk / total_alpha + 0.2), 2),
            "script": "cjk",
            "sample_count": len(cleaned),
        }

    # Latin dilleri ayrımı
    words = re.findall(r"[a-zA-Zäöüßéèêàçœñáíóúğışöçüİ]+", joined.lower())
    word_set_hits = {
        lang: sum(1 for w in words if w in sw)
        for lang, sw in _STOPWORDS.items()
    }
    deu_chars = sum(1 for ch in joined if ch in "äöüÄÖÜß")
    fra_chars = sum(1 for ch in joined if ch in "éèêàçœÉÈÊÀÇŒ")
    spa_chars = sum(1 for ch in joined if ch in "ñÑ¿¡áéíóúÁÉÍÓÚ")

    word_count = max(1, len(words))
    scores = {
        "deu_Latn": word_set_hits["deu_Latn"] / word_count + (deu_chars / total_alpha) * 1.5,
        "fra_Latn": word_set_hits["fra_Latn"] / word_count + (fra_chars / total_alpha) * 1.5,
        "spa_Latn": word_set_hits["spa_Latn"] / word_count + (spa_chars / total_alpha) * 1.5,
    }
    best_latin, best_score = max(scores.items(), key=lambda x: x[1])
    if best_score >= 0.08:
        return {
            "code": best_latin,
            "label": LANG_LABELS[best_latin],
            "confidence": round(min(0.95, 0.5 + best_score * 2), 2),
            "script": "latin",
            "sample_count": len(cleaned),
        }

    if turkish_spec / total_alpha >= 0.04 and " ve " in f" {joined.lower()} ":
        code = "tur_Latn"
        return {
            "code": code,
            "label": LANG_LABELS[code],
            "confidence": 0.75,
            "script": "latin",
            "sample_count": len(cleaned),
        }

    return {
        "code": "eng_Latn",
        "label": LANG_LABELS["eng_Latn"],
        "confidence": 0.9,
        "script": "latin",
        "sample_count": len(cleaned),
    }


def recommend_engine(
    lang_code: str,
    has_english_bridge: bool,
    local_nmt_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Algılanan dile, köprü durumuna ve donanıma göre en hızlı güvenilir motoru seçer."""
    nmt = local_nmt_status or {}
    cuda_ok = int(nmt.get("cuda_devices", 0) or 0) > 0
    nmt_avail = bool(nmt.get("available"))
    models = {m["key"]: bool(m.get("downloaded")) for m in nmt.get("models", []) if "key" in m}

    effective_lang = "eng_Latn" if has_english_bridge else (lang_code or "eng_Latn")
    lang_label = LANG_LABELS.get(effective_lang, effective_lang)

    if effective_lang == "eng_Latn":
        if nmt_avail and models.get("opus-en-tr"):
            return {
                "engine": "local_nmt",
                "model": "opus-en-tr",
                "source_lang": "eng_Latn",
                "effective_lang": "eng_Latn",
                "needs_download": False,
                "reason": (
                    "tl/english köprüsü üzerinden İngilizce + Lokal NMT (opus-en-tr)"
                    if has_english_bridge
                    else "İngilizce kaynak + GPU/Lokal opus-en-tr (en yüksek hız)"
                ),
            }
        if nmt_avail and cuda_ok:
            return {
                "engine": "local_nmt",
                "model": "opus-en-tr",
                "source_lang": "eng_Latn",
                "effective_lang": "eng_Latn",
                "needs_download": True,
                "reason": "İngilizce kaynak için opus-en-tr indirip GPU hızında çevirebilir veya Google kullanabilirsiniz.",
            }
        return {
            "engine": "google",
            "model": "",
            "source_lang": "eng_Latn",
            "effective_lang": "eng_Latn",
            "needs_download": False,
            "reason": "İngilizce kaynak için Google Translate (ücretsiz/kurulumsuz) önerildi.",
        }

    # İngilizce dışı kaynak ve tl/english köprüsü yok -> NLLB-200 veya Google
    nllb_downloaded = next((k for k in ("nllb-600m", "nllb-1.3b") if models.get(k)), "")
    if nmt_avail and nllb_downloaded:
        return {
            "engine": "local_nmt",
            "model": nllb_downloaded,
            "source_lang": effective_lang,
            "effective_lang": effective_lang,
            "needs_download": False,
            "reason": f"{lang_label} kaynak algılandı (İngilizce köprü yok); çok dilli {nllb_downloaded} modeli seçildi.",
        }
    if nmt_avail and cuda_ok:
        return {
            "engine": "local_nmt",
            "model": "nllb-600m",
            "source_lang": effective_lang,
            "effective_lang": effective_lang,
            "needs_download": True,
            "reason": (
                f"{lang_label} kaynak için opus-en-tr uygun değil. Çok dilli nllb-600m indirerek GPU hızında "
                "veya Google Translate ile doğrudan çevirebilirsiniz."
            ),
        }
    return {
        "engine": "google",
        "model": "",
        "source_lang": effective_lang,
        "effective_lang": effective_lang,
        "needs_download": False,
        "reason": f"{lang_label} kaynak algılandı; Google Translate otomatik dil algılaması ile önerildi.",
    }


def classify_packaging(
    *,
    loose_rpy: int,
    loose_rpyc: int,
    rpa_files: int,
    rpa_rpy: int,
    rpa_rpyc: int,
    ren_py_files: int,
    tl_languages: list[str],
    encrypted_archives: list[dict[str, str]],
    has_linux_launcher: bool,
    has_windows_exe: bool,
) -> dict[str, Any]:
    """Oyun dosyalarının paketlenme biçimini sınıflandırır ve teşhis notları üretir."""
    has_tl_english = any(lang.lower() == "english" for lang in tl_languages)
    total_rpy = loose_rpy + rpa_rpy
    total_rpyc = loose_rpyc + rpa_rpyc
    notes: list[str] = []

    if encrypted_archives and total_rpy == 0 and total_rpyc == 0:
        code = "encrypted_rpa"
        label = "Şifreli / Özel RPA Arşivi"
        notes.append("Arşiv şifreli veya standart dışı RPA biçiminde; otomatik çıkarma engellendi.")
    elif rpa_files > 0 and total_rpy == 0 and total_rpyc > 0:
        code = "rpyc_only_archive"
        label = "RPA Arşivi (.rpyc-only / Derlenmiş)"
        notes.append("Açık .rpy bulunamadı; RPYC ikili AST okuyucu devreye alınacak.")
    elif rpa_files > 0 and total_rpy > 0 and total_rpyc > 0:
        code = "hybrid_rpa_source"
        label = "RPA Arşivi (.rpy + .rpyc Hibrit)"
    elif rpa_files > 0 and total_rpy > 0:
        code = "rpa_source"
        label = "RPA Arşivi (Açık .rpy Kaynaklı)"
    elif loose_rpy > 0 and loose_rpyc > 0:
        code = "loose_hybrid"
        label = "Açık Klasör (.rpy + .rpyc)"
    elif loose_rpy > 0:
        code = "loose_source"
        label = "Açık Klasör (.rpy Kaynaklı)"
    elif loose_rpyc > 0:
        code = "loose_rpyc_only"
        label = "Açık Klasör (.rpyc-only)"
    else:
        code = "unknown"
        label = "Bilinmeyen / Eksik Paket"

    if ren_py_files > 0:
        notes.append(f"{ren_py_files} adet Ren'Py 8 (*_ren.py) modülü tespit edildi.")
    if has_tl_english:
        notes.append("game/tl/english köprüsü mevcut; İngilizce metin tabanı olarak kullanılabilir.")
    if has_windows_exe and not has_linux_launcher:
        notes.append("Linux çalıştırıcı (.sh) yok; salt-Python Hibrit AST motoru kullanılacak.")
    if encrypted_archives:
        names = ", ".join(item.get("archive", "?") for item in encrypted_archives)
        notes.append(f"Açılamayan/şifreli arşiv: {names}")

    return {
        "code": code,
        "label": label,
        "has_tl_english_bridge": has_tl_english,
        "windows_only_launcher": bool(has_windows_exe and not has_linux_launcher),
        "has_ren_py_modules": ren_py_files > 0,
        "notes": notes,
    }
