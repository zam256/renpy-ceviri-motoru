"""Ollama yerel GPU/CPU LLM çeviri motoru."""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from ..tags import protect_text, restore_text, validate_entry
from .base import TranslationItem, TranslationResult

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _validate_model_name(model: str) -> str:
    cleaned = (model or "").strip()
    if not cleaned or not _MODEL_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"Geçersiz Ollama model adı: {model!r}")
    return cleaned


def _validate_http_url(url: str, *, loopback_only: bool = False) -> str:
    cleaned = (url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Geçersiz Ollama URL adresi (yalnız http/https): {url!r}")
    host = parsed.hostname.lower()
    if loopback_only and host not in _LOOPBACK_HOSTS:
        raise ValueError(f"Ollama servisi yalnız yerel adreste (loopback) başlatılabilir: {url!r}")
    return cleaned

RECOMMENDED_MODELS = [
    {"name": "qwen2.5:7b", "note": "6 GB VRAM için en dengeli Türkçe + bağlam kalitesi (Q4)"},
    {"name": "gemma3:4b", "note": "Hızlı ve hafif yerel çeviri modeli"},
    {"name": "translategemma:4b", "note": "Doğrudan çeviri odaklı açık model"},
]


def _ollama_install_hint() -> str:
    if sys.platform == "win32":
        return "winget install Ollama.Ollama"
    if sys.platform == "darwin":
        return "brew install --cask ollama"
    return "curl -fsSL https://ollama.com/install.sh | sh"


async def check_ollama_status(base_url: str = "http://127.0.0.1:11434") -> dict:
    binary_found = shutil.which("ollama") is not None
    url = _validate_http_url(base_url)
    install_cmd = _ollama_install_hint()
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            resp = await client.get(f"{url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [m.get("name") for m in data.get("models", []) if m.get("name")]
            return {
                "installed": True,
                "running": True,
                "base_url": url,
                "models": models,
                "recommended_models": RECOMMENDED_MODELS,
                "install_command": install_cmd,
            }
    except Exception:
        return {
            "installed": binary_found,
            "running": False,
            "base_url": url,
            "models": [],
            "recommended_models": RECOMMENDED_MODELS,
            "install_command": install_cmd,
        }


async def start_ollama_service(
    base_url: str = "http://127.0.0.1:11434", wait_sec: float = 8.0
) -> dict:
    """Kurulu Ollama servisini arka planda başlatır ve hazır olmasını bekler."""
    url = _validate_http_url(base_url, loopback_only=True)
    status = await check_ollama_status(url)
    if status.get("running"):
        return {"started": False, "running": True, "models": status.get("models") or []}

    if not shutil.which("ollama"):
        raise FileNotFoundError(
            "Ollama sistemde kurulu değil. Önce 'Ollama'yı Kur' butonunu kullanın."
        )

    popen_kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen(["ollama", "serve"], **popen_kwargs)

    deadline = time.monotonic() + max(1.0, wait_sec)
    while time.monotonic() < deadline:
        await asyncio.sleep(0.4)
        st = await check_ollama_status(url)
        if st.get("running"):
            return {"started": True, "running": True, "models": st.get("models") or []}

    raise RuntimeError(
        "Ollama servisi başlatıldı ancak yanıt vermedi. Terminalden 'ollama serve' çıktısını kontrol edin."
    )


async def pull_ollama_model(
    model: str,
    base_url: str = "http://127.0.0.1:11434",
    progress_cb: Callable[[str], None] | None = None,
) -> dict:
    """Seçilen yapay zeka modelini Ollama HTTP API üzerinden akışlı indirir."""
    model_name = _validate_model_name(model)
    url = _validate_http_url(base_url)
    st = await check_ollama_status(url)
    if not st.get("running"):
        if progress_cb:
            progress_cb("Ollama servisi başlatılıyor...")
        await start_ollama_service(url)

    if progress_cb:
        progress_cb(f"{model_name} indirme isteği gönderiliyor...")

    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream(
            "POST",
            f"{url}/api/pull",
            json={"name": model_name, "stream": True},
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue
                if evt.get("error"):
                    raise RuntimeError(str(evt["error"]))
                status_txt = str(evt.get("status") or "")
                total = evt.get("total")
                completed = evt.get("completed")
                if progress_cb:
                    if isinstance(total, (int, float)) and total > 0 and isinstance(completed, (int, float)):
                        pct = min(100.0, (completed / total) * 100.0)
                        gb_done = completed / (1024**3)
                        gb_tot = total / (1024**3)
                        progress_cb(
                            f"İndiriliyor ({model_name}): %{pct:.1f} ({gb_done:.2f} / {gb_tot:.2f} GB) — {status_txt}"
                        )
                    elif status_txt:
                        progress_cb(f"{model_name}: {status_txt}")

    return {"model": model_name, "status": "success"}


def launch_ollama_installer_terminal(model_to_pull: str = "") -> dict:
    """Platforma uygun resmi Ollama kurulum akışını açar (Linux terminal / Win & macOS indirme sayfası)."""
    if sys.platform == "win32":
        webbrowser.open("https://ollama.com/download/windows")
        return {
            "launched": True,
            "terminal": "browser",
            "installed": shutil.which("ollama") is not None,
        }
    if sys.platform == "darwin":
        webbrowser.open("https://ollama.com/download/mac")
        return {
            "launched": True,
            "terminal": "browser",
            "installed": shutil.which("ollama") is not None,
        }

    term_cmd: list[str] | None = None
    term_name = ""
    if p := shutil.which("konsole"):
        term_name = "konsole"
        term_cmd = [p, "-e"]
    elif p := shutil.which("alacritty"):
        term_name = "alacritty"
        term_cmd = [p, "-e"]
    elif p := shutil.which("xterm"):
        term_name = "xterm"
        term_cmd = [p, "-e"]
    elif p := shutil.which("gnome-terminal"):
        term_name = "gnome-terminal"
        term_cmd = [p, "--"]

    if not term_cmd:
        raise RuntimeError(
            "Terminal emülatörü bulunamadı. Manuel kurulum komutu:\n"
            "curl -fsSL https://ollama.com/install.sh | sh"
        )

    pull_line = ""
    if model_to_pull.strip():
        safe_model = _validate_model_name(model_to_pull)
        pull_line = (
            f"    echo ''\n    echo 'AI modeli indiriliyor: {shlex.quote(safe_model)}'\n"
            f"    ollama pull {shlex.quote(safe_model)}\n"
        )
    script_body = (
        "#!/usr/bin/env bash\n"
        "echo '============================================'\n"
        "echo ' Ollama Yerel Yapay Zeka Kurulumu (Linux)  '\n"
        "echo '============================================'\n"
        "echo 'Kurulum sırasında sudo şifreniz istenebilir.'\n"
        "echo ''\n"
        "if curl -fsSL https://ollama.com/install.sh | sh; then\n"
        "    echo ''\n"
        "    echo 'Ollama kuruldu! Servis kontrol ediliyor...'\n"
        "    if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then\n"
        "        nohup ollama serve >/dev/null 2>&1 &\n"
        "        sleep 2\n"
        "    fi\n"
        f"{pull_line}"
        "    echo ''\n"
        "    echo 'Tamamlandı! Uygulamaya dönebilirsiniz.'\n"
        "else\n"
        "    echo ''\n"
        "    echo 'Kurulum sırasında hata oluştu.'\n"
        "fi\n"
        "read -r -p 'Bu pencereyi kapatmak için Enter tuşuna basın...'\n"
    )

    fd, script_path = tempfile.mkstemp(prefix="renpy_tr_ollama_install_", suffix=".sh")
    sp = Path(script_path)
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(script_body)
        sp.chmod(0o700)
        subprocess.run([*term_cmd, "bash", str(sp)], check=False)
    finally:
        try:
            sp.unlink()
        except OSError:
            pass

    return {
        "launched": True,
        "terminal": term_name,
        "installed": shutil.which("ollama") is not None,
    }


def _extract_json_array(text: str) -> list[dict] | None:
    cleaned = text.strip()
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


class OllamaEngine:
    name = "ollama"

    def __init__(
        self,
        model: str = "qwen2.5:7b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 90.0,
    ) -> None:
        self.model = _validate_model_name(model)
        self.base_url = _validate_http_url(base_url)
        self.timeout = timeout

    async def _chat(self, system_prompt: str, user_prompt: str) -> str:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "options": {"temperature": 0.2},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return (data.get("message") or {}).get("content", "")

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
            "Sen profesyonel bir Türkçe görsel roman (visual novel) yerelleştirme çevirmenisin. "
            "Verilen İngilizce satırları doğal, akıcı ve konuşma diline uygun Türkçeye çevir. "
            "RPTG000X biçimindeki yer tutucuları ASLA değiştirme, silme veya çevirme. "
            "Yalnızca geçerli bir JSON dizisi döndür: [{\"id\": <int>, \"tr\": \"...\"}]."
        )
        user_prompt = json.dumps(payload, ensure_ascii=False)

        try:
            raw = await self._chat(sys_prompt, user_prompt)
            arr = _extract_json_array(raw)
        except Exception as exc:
            return [TranslationResult(id=it.id, translated_text="", error=str(exc)) for it in items]

        by_id: dict[int, str] = {}
        if arr:
            for row in arr:
                if isinstance(row, dict) and "id" in row and "tr" in row:
                    try:
                        by_id[int(row["id"])] = str(row["tr"])
                    except Exception:
                        pass

        results: list[TranslationResult] = []
        for it, prot in zip(items, protected):
            tr_m = by_id.get(it.id)
            if tr_m is None:
                # Tekil yedek istek
                try:
                    single = await self._chat(
                        "İngilizce metni akıcı Türkçeye çevir. RPTG...X yer tutucularını aynen koru. Sadece çeviriyi yaz.",
                        prot.masked,
                    )
                    tr_m = single.strip()
                except Exception as exc:
                    results.append(TranslationResult(id=it.id, translated_text="", error=str(exc)))
                    continue
            restored, missing = restore_text(tr_m, prot.tokens)
            qa_errs = [i for i in validate_entry(it.source_text, restored) if i["severity"] == "error"]
            err_msg = None
            if missing or qa_errs:
                err_msg = "; ".join(e["message"] for e in qa_errs) or "Yer tutucu eksik"
            results.append(TranslationResult(id=it.id, translated_text=restored, error=err_msg))
        return results
