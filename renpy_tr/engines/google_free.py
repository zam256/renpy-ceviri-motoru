"""Ücretsiz, kurulumsuz Google Translate motoru (gtx uç noktası + akıllı toplu istek)."""

from __future__ import annotations

import asyncio
import random
import httpx

from ..tags import protect_text, restore_text, split_text_runs, validate_entry
from .base import TranslationItem, TranslationResult

_GTX_URL = "https://translate.googleapis.com/translate_a/single"
_CLIENTS5_URL = "https://clients5.google.com/translate_a/t"


class GoogleFreeEngine:
    name = "google"

    def __init__(
        self,
        source_lang: str = "en",
        target_lang: str = "tr",
        timeout: float = 25.0,
        max_retries: int = 6,
    ) -> None:
        self.source_lang = source_lang if source_lang != "auto" else "en"
        self.target_lang = target_lang
        self.timeout = timeout
        self.max_retries = max_retries
        self._client: httpx.AsyncClient | None = None
        self._gtx_blocked_until: float = 0.0
        self._c5_blocked_until: float = 0.0

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"
                },
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    @staticmethod
    def _parse_clients5(data: object) -> str:
        if isinstance(data, list):
            if data and isinstance(data[0], str):
                return "".join(str(x) for x in data)
            if data and isinstance(data[0], list):
                return "".join(str(seg[0]) for seg in data if isinstance(seg, list) and seg)
        return ""

    async def _call_clients5(self, text: str) -> str:
        client = await self._get_client()
        resp = await client.post(
            _CLIENTS5_URL,
            params={"client": "dict-chrome-ex", "sl": self.source_lang, "tl": self.target_lang},
            data={"q": text},
        )
        if resp.status_code == 429 or resp.status_code >= 500:
            raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
        resp.raise_for_status()
        return self._parse_clients5(resp.json())

    async def _call_gtx_once(self, text: str) -> str:
        client = await self._get_client()
        resp = await client.get(
            _GTX_URL,
            params={"client": "gtx", "sl": self.source_lang, "tl": self.target_lang, "dt": "t", "q": text},
        )
        if resp.status_code == 429 or resp.status_code >= 500:
            raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
        resp.raise_for_status()
        data = resp.json()
        parts = data[0] if isinstance(data, list) and data else []
        return "".join(seg[0] for seg in parts if isinstance(seg, list) and seg and seg[0])

    async def _call_gtx(self, text: str) -> str:
        last_exc: Exception | None = None
        loop = asyncio.get_running_loop()
        for attempt in range(self.max_retries):
            await asyncio.sleep(random.uniform(0.08, 0.22))
            now = loop.time()

            # Önce bloklu olmayan uç noktayı dene
            endpoints = []
            if self._c5_blocked_until <= now:
                endpoints.append(("c5", self._call_clients5))
            if self._gtx_blocked_until <= now:
                endpoints.append(("gtx", self._call_gtx_once))
            if not endpoints:
                wait_until = min(self._c5_blocked_until, self._gtx_blocked_until)
                await asyncio.sleep(max(0.5, wait_until - now))
                endpoints = [("c5", self._call_clients5), ("gtx", self._call_gtx_once)]

            for ep_name, fn in endpoints:
                try:
                    return await fn(text)
                except httpx.HTTPStatusError as exc:
                    last_exc = exc
                    if exc.response.status_code in (429, 403, 503):
                        cool = min(60.0, 10.0 * (attempt + 1))
                        if ep_name == "c5":
                            self._c5_blocked_until = loop.time() + cool
                        else:
                            self._gtx_blocked_until = loop.time() + cool
                except Exception as exc:
                    last_exc = exc
            await asyncio.sleep(min(15.0, 1.0 * (attempt + 1)))
        raise RuntimeError(f"Google Translate isteği başarısız oldu: {last_exc}")

    async def _translate_masked_batch(self, masked_lines: list[str]) -> list[str]:
        if not masked_lines:
            return []
        if len(masked_lines) == 1:
            single = await self._call_gtx(masked_lines[0])
            return [single.replace("\n", " ").strip()]

        joined = "\n".join(line.replace("\n", " ") for line in masked_lines)
        raw_out = await self._call_gtx(joined)
        out_lines = raw_out.split("\n")
        if len(out_lines) == len(masked_lines):
            return [ln.strip() for ln in out_lines]

        # Satır sayısı uyuşmazsa ikiye bölerek yeniden dene
        mid = len(masked_lines) // 2
        left = await self._translate_masked_batch(masked_lines[:mid])
        right = await self._translate_masked_batch(masked_lines[mid:])
        return left + right

    async def _translate_segmented(self, source_text: str) -> str:
        """Etiketleri %100 koruyan parça-parça çeviri yedeği."""
        runs = split_text_runs(source_text)
        out_chunks: list[str] = []
        for is_prot, chunk in runs:
            if is_prot or not chunk.strip():
                out_chunks.append(chunk)
                continue
            lead = chunk[: len(chunk) - len(chunk.lstrip())]
            trail = chunk[len(chunk.rstrip()) :]
            tr_core = (await self._call_gtx(chunk.strip())).strip()
            out_chunks.append(f"{lead}{tr_core}{trail}")
        return "".join(out_chunks)

    async def translate_batch(
        self,
        items: list[TranslationItem],
        glossary: list[dict] | None = None,
    ) -> list[TranslationResult]:
        if not items:
            return []

        protected = [protect_text(it.source_text, glossary=glossary) for it in items]
        masked_lines = [p.masked for p in protected]

        try:
            translated_masked = await self._translate_masked_batch(masked_lines)
        except Exception as exc:
            return [TranslationResult(id=it.id, translated_text="", error=str(exc)) for it in items]

        results: list[TranslationResult] = []
        for it, prot, tr_m in zip(items, protected, translated_masked):
            restored, missing = restore_text(tr_m, prot.tokens)
            qa_errs = [i for i in validate_entry(it.source_text, restored) if i["severity"] == "error"]
            if missing or qa_errs:
                try:
                    restored = await self._translate_segmented(it.source_text)
                    qa_errs = [
                        i for i in validate_entry(it.source_text, restored) if i["severity"] == "error"
                    ]
                except Exception as exc:
                    results.append(TranslationResult(id=it.id, translated_text="", error=str(exc)))
                    continue
            err_msg = "; ".join(e["message"] for e in qa_errs) if qa_errs else None
            results.append(TranslationResult(id=it.id, translated_text=restored, error=err_msg))
        return results
