"""Ücretsiz API sağlayıcıları için OpenAI uyumlu motor (Gemini / Groq / OpenRouter / Özel)."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse
import httpx

from ..tags import protect_text, restore_text, validate_entry
from .base import TranslationItem, TranslationResult
from .google_free import GoogleFreeEngine

API_PRESETS = {
    "gemini": {
        "label": "Google Gemini (Ücretsiz Kota)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "default_model": "gemini-2.5-flash",
    },
    "groq": {
        "label": "Groq (Ücretsiz Hızlı API)",
        "base_url": "https://api.groq.com/openai/v1/chat/completions",
        "default_model": "llama-3.3-70b-versatile",
    },
    "openrouter": {
        "label": "OpenRouter (Ücretsiz :free Modeller)",
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "google/gemma-3-27b-it:free",
    },
    "custom": {
        "label": "Özel OpenAI Uyumlu (llama.cpp / LM Studio)",
        "base_url": "http://127.0.0.1:8080/v1/chat/completions",
        "default_model": "local-model",
    },
}

_REFUSAL_MARKERS = (
    "i cannot",
    "i can't",
    "i'm unable",
    "as an ai",
    "cannot assist",
    "cannot fulfill",
    "bu isteği yerine getiremem",
    "yardımcı olamam",
)


class OpenAICompatEngine:
    name = "openai_compat"

    def __init__(
        self,
        preset: str = "gemini",
        api_key: str = "",
        base_url: str | None = None,
        model: str | None = None,
        fallback_on_refusal: bool = True,
        timeout: float = 60.0,
    ) -> None:
        cfg = API_PRESETS.get(preset, API_PRESETS["custom"])
        self.preset = preset
        self.api_key = api_key
        resolved_url = (base_url or cfg["base_url"]).strip()
        parsed_url = urlparse(resolved_url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
            raise ValueError(f"Geçersiz API uç nokta URL adresi (yalnız http/https): {resolved_url!r}")
        self.base_url = resolved_url
        self.model = (model or cfg["default_model"]).strip()
        self.fallback_on_refusal = fallback_on_refusal
        self.timeout = timeout
        self._google_fallback = GoogleFreeEngine() if fallback_on_refusal else None

    async def _chat(self, system_prompt: str, user_prompt: str) -> str:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                self.base_url,
                headers=headers,
                json={
                    "model": self.model,
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                return ""
            return ((choices[0].get("message") or {}).get("content") or "").strip()

    async def translate_batch(
        self,
        items: list[TranslationItem],
        glossary: list[dict] | None = None,
    ) -> list[TranslationResult]:
        if not items:
            return []

        protected = [protect_text(it.source_text, glossary=glossary) for it in items]
        payload = [
            {"id": it.id, "speaker": it.speaker or "", "text": prot.masked}
            for it, prot in zip(items, protected)
        ]

        sys_prompt = (
            "Sen bir Türkçe görsel roman (visual novel) yerelleştirme çevirmenisin. "
            "Verilen JSON içindeki her satırı doğal Türkçeye çevir. "
            "RPTG000X yer tutucularını aynen koru. "
            "Sadece JSON dizisi döndür: [{\"id\": <int>, \"tr\": \"...\"}]."
        )

        raw = ""
        batch_error: str | None = None
        try:
            raw = await self._chat(sys_prompt, json.dumps(payload, ensure_ascii=False))
        except Exception as exc:
            batch_error = str(exc)

        is_refusal = any(mk in raw.lower() for mk in _REFUSAL_MARKERS) if raw else False
        parsed_map: dict[int, str] = {}
        if raw and not is_refusal:
            m = re.search(r"\[[\s\S]*\]", raw)
            if m:
                try:
                    arr = json.loads(m.group(0))
                    if isinstance(arr, list):
                        for row in arr:
                            if isinstance(row, dict) and "id" in row and "tr" in row:
                                parsed_map[int(row["id"])] = str(row["tr"])
                except Exception:
                    pass

        if (is_refusal or batch_error or not parsed_map) and self._google_fallback is not None:
            return await self._google_fallback.translate_batch(items, glossary=glossary)

        if batch_error:
            return [TranslationResult(id=it.id, translated_text="", error=batch_error) for it in items]

        results: list[TranslationResult] = []
        for it, prot in zip(items, protected):
            tr_m = parsed_map.get(it.id)
            if tr_m is None:
                if self._google_fallback is not None:
                    fb = await self._google_fallback.translate_batch([it], glossary=glossary)
                    results.extend(fb)
                    continue
                results.append(TranslationResult(id=it.id, translated_text="", error="Yanıtta satır bulunamadı"))
                continue
            restored, missing = restore_text(tr_m, prot.tokens)
            qa_errs = [i for i in validate_entry(it.source_text, restored) if i["severity"] == "error"]
            err_msg = ("; ".join(e["message"] for e in qa_errs) or "Yer tutucu eksik") if (missing or qa_errs) else None
            results.append(TranslationResult(id=it.id, translated_text=restored, error=err_msg))
        return results
