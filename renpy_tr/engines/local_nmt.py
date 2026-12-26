"""Lokal GPU (CUDA) / CPU CTranslate2 tabanlı çevrimdışı NMT çeviri motoru."""

from __future__ import annotations

import asyncio
import ctypes
import glob
import os
import sys
import threading
from pathlib import Path

from ..paths import get_models_dir
from ..tags import protect_text, restore_text, split_text_runs, validate_entry
from .base import TranslationItem, TranslationResult

MODELS_DIR = get_models_dir()

NMT_MODELS: dict[str, dict] = {
    "opus-en-tr": {
        "repo": "ooeoeo/opus-mt-tc-big-en-tr-ct2-float16",
        "arch": "opus",
        "label": "Opus-MT EN→TR (En Hızlı, ~460 MB)",
        "vram": "~0.8 GB",
    },
    "nllb-600m": {
        "repo": "JustFrederik/nllb-200-distilled-600M-ct2-float16",
        "arch": "nllb",
        "label": "NLLB-200 600M (200 Dil→TR, ~1.2 GB)",
        "vram": "~1.6 GB",
    },
    "nllb-1.3b": {
        "repo": "JustFrederik/nllb-200-distilled-1.3B-ct2-int8",
        "arch": "nllb",
        "label": "NLLB-200 1.3B int8 (Yüksek Kalite, ~1.4 GB)",
        "vram": "~2.2 GB",
    },
}

NLLB_SOURCE_LANGS: dict[str, str] = {
    "eng_Latn": "İngilizce",
    "jpn_Jpan": "Japonca",
    "rus_Cyrl": "Rusça",
    "zho_Hans": "Çince (Basitleştirilmiş)",
    "spa_Latn": "İspanyolca",
    "fra_Latn": "Fransızca",
    "deu_Latn": "Almanca",
}

_LIBS_PRELOADED = False
_MODEL_LOCK = threading.Lock()
_LOADED_MODELS: dict[tuple[str, str], dict] = {}


def _preload_nvidia_libs() -> None:
    """Linux sanal ortamdaki nvidia-cublas-cu12 vb. paylaşımlı kütüphaneleri otomatik yükler."""
    global _LIBS_PRELOADED
    if _LIBS_PRELOADED:
        return
    _LIBS_PRELOADED = True
    if sys.platform != "linux":
        return
    venv_root = Path(sys.executable).parent.parent
    patterns = [
        str(venv_root / "lib" / "python*" / "site-packages" / "nvidia" / "*" / "lib" / "*.so*"),
    ]
    candidates: list[str] = []
    for pat in patterns:
        candidates.extend(sorted(glob.glob(pat)))
    # Önce libcudart, ardından libcublasLt, sonra libcublas
    priority = ("libcudart", "libcublasLt", "libcublas")
    ordered = sorted(
        candidates,
        key=lambda p: next((i for i, k in enumerate(priority) if k in os.path.basename(p)), 99),
    )
    for so_path in ordered:
        base = os.path.basename(so_path)
        if any(k in base for k in priority):
            try:
                ctypes.CDLL(so_path, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                continue


def _get_ct2():
    _preload_nvidia_libs()
    import ctranslate2

    return ctranslate2


def check_local_nmt_status() -> dict:
    try:
        ct2 = _get_ct2()
        cuda_count = int(ct2.get_cuda_device_count())
        available = True
    except Exception:
        cuda_count = 0
        available = False

    models_info: list[dict] = []
    for key, cfg in NMT_MODELS.items():
        mdir = MODELS_DIR / key
        downloaded = (mdir / "model.bin").is_file()
        models_info.append(
            {
                "key": key,
                "repo": cfg["repo"],
                "arch": cfg["arch"],
                "label": cfg["label"],
                "vram": cfg["vram"],
                "downloaded": downloaded,
                "path": str(mdir),
            }
        )

    return {
        "available": available,
        "cuda_devices": cuda_count,
        "device": "cuda" if cuda_count > 0 else "cpu",
        "models": models_info,
        "source_langs": NLLB_SOURCE_LANGS,
    }


def ensure_model_downloaded(model_key: str) -> Path:
    if model_key not in NMT_MODELS:
        raise ValueError(f"Bilinmeyen lokal NMT modeli: {model_key}")
    target_dir = MODELS_DIR / model_key
    if (target_dir / "model.bin").is_file():
        return target_dir

    from huggingface_hub import snapshot_download

    target_dir.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=NMT_MODELS[model_key]["repo"],
        local_dir=str(target_dir),
    )
    return target_dir


def _get_loaded_bundle(model_key: str, device: str = "auto") -> dict:
    ct2 = _get_ct2()
    import sentencepiece as spm

    resolved_dev = device
    if resolved_dev == "auto":
        resolved_dev = "cuda" if ct2.get_cuda_device_count() > 0 else "cpu"

    cache_key = (model_key, resolved_dev)
    with _MODEL_LOCK:
        if cache_key in _LOADED_MODELS:
            return _LOADED_MODELS[cache_key]

        model_dir = ensure_model_downloaded(model_key)
        cfg = NMT_MODELS[model_key]
        compute_type = "float16" if resolved_dev == "cuda" else "int8"
        if "int8" in model_key:
            compute_type = "int8_float16" if resolved_dev == "cuda" else "int8"

        translator = ct2.Translator(
            str(model_dir),
            device=resolved_dev,
            compute_type=compute_type,
        )

        if cfg["arch"] == "opus":
            sp_src = spm.SentencePieceProcessor(model_file=str(model_dir / "source.spm"))
            sp_tgt = spm.SentencePieceProcessor(model_file=str(model_dir / "target.spm"))
            bundle = {
                "arch": "opus",
                "device": resolved_dev,
                "translator": translator,
                "sp_src": sp_src,
                "sp_tgt": sp_tgt,
            }
        else:
            sp = spm.SentencePieceProcessor(model_file=str(model_dir / "sentencepiece.bpe.model"))
            bundle = {
                "arch": "nllb",
                "device": resolved_dev,
                "translator": translator,
                "sp": sp,
            }

        _LOADED_MODELS[cache_key] = bundle
        return bundle


class LocalNmtEngine:
    name = "local_nmt"

    def __init__(
        self,
        model: str = "opus-en-tr",
        source_lang: str = "eng_Latn",
        device: str = "auto",
        beam_size: int = 2,
        batch_size: int = 64,
    ) -> None:
        self.model = model if model in NMT_MODELS else "opus-en-tr"
        self.source_lang = source_lang if source_lang in NLLB_SOURCE_LANGS else "eng_Latn"
        self.device = device
        self.beam_size = beam_size
        self.batch_size = batch_size

    def _translate_sync(self, texts: list[str]) -> list[str]:
        if not texts:
            return []
        bundle = _get_loaded_bundle(self.model, device=self.device)
        translator = bundle["translator"]

        if bundle["arch"] == "opus":
            sp_src = bundle["sp_src"]
            sp_tgt = bundle["sp_tgt"]
            tokenized = [sp_src.encode(t, out_type=str) + ["</s>"] for t in texts]
            results = translator.translate_batch(
                tokenized,
                beam_size=self.beam_size,
                max_batch_size=self.batch_size,
                max_decoding_length=512,
            )
            out: list[str] = []
            for res in results:
                hyp = [tok for tok in res.hypotheses[0] if tok not in ("</s>", "<pad>", "<unk>")]
                out.append(sp_tgt.decode(hyp).strip())
            return out

        sp = bundle["sp"]
        tokenized = [[self.source_lang] + sp.encode(t, out_type=str) + ["</s>"] for t in texts]
        prefixes = [["tur_Latn"]] * len(tokenized)
        results = translator.translate_batch(
            tokenized,
            target_prefix=prefixes,
            beam_size=self.beam_size,
            max_batch_size=self.batch_size,
            max_decoding_length=512,
        )
        out = []
        for res in results:
            hyp = [
                tok
                for tok in res.hypotheses[0]
                if tok not in ("tur_Latn", "</s>", "<pad>", "<unk>")
            ]
            out.append(sp.decode(hyp).strip())
        return out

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
            translated_masked = await asyncio.to_thread(self._translate_sync, masked_lines)
        except Exception as exc:
            return [TranslationResult(id=it.id, translated_text="", error=str(exc)) for it in items]

        # İlk geçişte restore et ve sorunlu olanları toplu parçalı yedek için ayır
        prelim: list[tuple[TranslationItem, str, bool]] = []
        failed_indices: list[int] = []

        for idx, (it, prot, tr_m) in enumerate(zip(items, protected, translated_masked)):
            restored, missing = restore_text(tr_m, prot.tokens)
            qa_errs = [q for q in validate_entry(it.source_text, restored) if q["severity"] == "error"]
            needs_seg = bool(missing or qa_errs)
            prelim.append((it, restored, needs_seg))
            if needs_seg:
                failed_indices.append(idx)

        # Sorunlu satırlar varsa tüm düz metin parçalarını tek GPU çağrısında çevir
        repaired_map: dict[int, str] = {}
        if failed_indices:
            runs_by_idx: dict[int, list[tuple[bool, str]]] = {}
            chunk_texts: list[str] = []
            chunk_slots: list[tuple[int, int, str, str]] = []
            for f_idx in failed_indices:
                runs = split_text_runs(items[f_idx].source_text)
                runs_by_idx[f_idx] = runs
                for r_i, (is_prot, chunk) in enumerate(runs):
                    if is_prot or not chunk.strip():
                        continue
                    lead = chunk[: len(chunk) - len(chunk.lstrip())]
                    trail = chunk[len(chunk.rstrip()) :]
                    chunk_slots.append((f_idx, r_i, lead, trail))
                    chunk_texts.append(chunk.strip())

            if chunk_texts:
                try:
                    tr_chunks = await asyncio.to_thread(self._translate_sync, chunk_texts)
                    for (f_idx, r_i, lead, trail), tr_c in zip(chunk_slots, tr_chunks):
                        runs_by_idx[f_idx][r_i] = (False, f"{lead}{tr_c}{trail}")
                    for f_idx in failed_indices:
                        repaired_map[f_idx] = "".join(c for _, c in runs_by_idx[f_idx])
                except Exception:
                    pass

        final_results: list[TranslationResult] = []
        for idx, (it, restored, needs_seg) in enumerate(prelim):
            text_out = repaired_map.get(idx, restored) if needs_seg else restored
            qa_errs = [q for q in validate_entry(it.source_text, text_out) if q["severity"] == "error"]
            err_msg = "; ".join(q["message"] for q in qa_errs) if qa_errs else None
            final_results.append(TranslationResult(id=it.id, translated_text=text_out, error=err_msg))

        return final_results
