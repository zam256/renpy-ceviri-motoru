"""Çeviri motoru temel tipleri."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class TranslationItem:
    id: int
    source_text: str
    speaker: str | None = None
    context_before: str | None = None
    context_after: str | None = None


@dataclass
class TranslationResult:
    id: int
    translated_text: str
    error: str | None = None


class TranslationEngine(Protocol):
    name: str

    async def translate_batch(
        self,
        items: list[TranslationItem],
        glossary: list[dict] | None = None,
    ) -> list[TranslationResult]:
        ...
