"""Çapraz platform (Linux, Windows, macOS) ve paketlenmiş (frozen) uygulama yolları."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """PyInstaller vb. ile paketlenmiş ikili olarak çalışıp çalışmadığını döndürür."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Paketlenmiş kaynakların (ör. web/) bulunduğu kök dizini döndürür."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def get_web_dir() -> Path:
    """Web arayüzü statik dosyalarının bulunduğu dizin."""
    return get_bundle_root() / "web"


def get_data_dir() -> Path:
    """Veritabanı ve yerel model dosyaları için kalıcı veri dizinini döndürür."""
    env_override = (os.environ.get("RENPY_TR_DATA_DIR") or "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if is_frozen():
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            return base / "RenPyTRStudio"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "RenPyTRStudio"
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
        return base / "renpy-tr-studio"
    return Path(__file__).resolve().parent.parent / "data"


def get_db_path() -> Path:
    return get_data_dir() / "renpy_tr.db"


def get_models_dir() -> Path:
    return get_data_dir() / "models"


def get_exports_dir() -> Path:
    env_override = (os.environ.get("RENPY_TR_DATA_DIR") or "").strip()
    if is_frozen() or env_override:
        return get_data_dir() / "exports"
    return Path(__file__).resolve().parent.parent / "exports"


def get_default_downloads_dir() -> Path:
    home = Path.home()
    for name in ("İndirilenler", "Downloads"):
        cand = home / name
        if cand.is_dir():
            return cand
    return home


def get_default_fonts_dir() -> Path:
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        cand = Path(windir) / "Fonts"
        if cand.is_dir():
            return cand
    elif sys.platform == "darwin":
        for raw in (
            "/System/Library/Fonts/Supplemental",
            "/System/Library/Fonts",
            "/Library/Fonts",
        ):
            cand = Path(raw)
            if cand.is_dir():
                return cand
    else:
        cand = Path("/usr/share/fonts")
        if cand.is_dir():
            return cand
    return Path.home()
