"""Saf Python RPA-2.0, RPA-3.0 ve RPA-3.2 arşiv okuyucusu."""

from __future__ import annotations

import io
import pickle
import zlib
from pathlib import Path
from typing import Iterable

MAX_INDEX_DECOMPRESSED_BYTES = 128 * 1024 * 1024
_ALLOWED_RPA_GLOBALS = {
    ("_codecs", "encode"),
    ("codecs", "encode"),
    ("builtins", "bytes"),
}


class RpaError(Exception):
    """RPA arşivi okuma hatası."""


def _safe_zlib_decompress(data: bytes, max_bytes: int = MAX_INDEX_DECOMPRESSED_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    out = decomp.decompress(data, max_bytes + 1)
    if len(out) > max_bytes:
        raise RpaError("RPA dizini güvenlik boyut sınırını aşıyor.")
    tail = decomp.flush()
    if len(out) + len(tail) > max_bytes:
        raise RpaError("RPA dizini güvenlik boyut sınırını aşıyor.")
    if not decomp.eof:
        raise RpaError("RPA dizini eksik veya boyut sınırını aşıyor.")
    return out + tail


class _RestrictedRpaUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        mod = "builtins" if module == "__builtin__" else module
        if (mod, name) in _ALLOWED_RPA_GLOBALS:
            return super().find_class(mod, name)
        raise pickle.UnpicklingError(f"RPA dizininde izin verilmeyen nesne: {module}.{name}")


def _safe_archive_rel(name: str) -> Path | None:
    if not isinstance(name, str) or not name or "\x00" in name:
        return None
    norm = name.replace("\\", "/")
    if norm.startswith("/"):
        return None
    rel = Path(norm)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        return None
    if ":" in rel.parts[0]:
        return None
    return rel


def _validate_rpa_index(loaded: object) -> dict[str, list[tuple]]:
    if not isinstance(loaded, dict):
        raise RpaError("RPA dizini geçerli bir sözlük değil.")
    validated: dict[str, list[tuple]] = {}
    for k, parts in loaded.items():
        if not isinstance(k, str) or not isinstance(parts, (list, tuple)):
            raise RpaError("RPA dizin girişi geçersiz biçimde.")
        norm_parts: list[tuple] = []
        for part in parts:
            if not isinstance(part, (list, tuple)) or len(part) < 2:
                raise RpaError("RPA dizin parça tanımı geçersiz.")
            if not isinstance(part[0], int) or not isinstance(part[1], int):
                raise RpaError("RPA dizin ofset/uzunluk değeri tamsayı değil.")
            norm_parts.append(tuple(part))
        validated[k] = norm_parts
    return validated


class RpaArchive:
    """Ren'Py .rpa arşiv dosyalarını belleği şişirmeden salt-okunur okur."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.version: str = ""
        self.key: int = 0
        self._index: dict[str, list[tuple]] = {}
        self._load_index()

    def _load_index(self) -> None:
        if not self.path.is_file():
            raise RpaError(f"RPA dosyası bulunamadı: {self.path}")
        file_size = self.path.stat().st_size
        with self.path.open("rb") as f:
            header_line = f.readline().decode("utf-8", errors="replace").strip()
            parts = header_line.split()
            if not parts:
                raise RpaError(f"Geçersiz RPA başlığı: {self.path}")
            self.version = parts[0]
            candidates: list[tuple[int, int]] = []
            try:
                if self.version == "RPA-3.0" and len(parts) >= 3:
                    candidates.append((int(parts[1], 16), int(parts[2], 16)))
                elif self.version == "RPA-3.2":
                    if len(parts) >= 4:
                        # RPA-3.2 varyantları: <meta> <offset> <key> veya <offset> <key> <meta>
                        candidates.append((int(parts[2], 16), int(parts[3], 16)))
                        candidates.append((int(parts[1], 16), int(parts[2], 16)))
                    elif len(parts) >= 3:
                        candidates.append((int(parts[1], 16), int(parts[2], 16)))
                elif self.version == "RPA-2.0" and len(parts) >= 2:
                    candidates.append((int(parts[1], 16), 0))
                else:
                    raise RpaError(
                        f"Desteklenmeyen veya şifreli RPA biçimi: {header_line!r}. "
                        "Oyun özel şifreleme/obfuscation kullanıyor olabilir."
                    )
            except ValueError as exc:
                raise RpaError(
                    f"Okunamayan/şifreli RPA başlığı ({self.version}): {header_line!r}"
                ) from exc

            last_err: Exception | None = None
            for offset, key in candidates:
                if offset <= 0 or offset >= file_size:
                    continue
                try:
                    f.seek(offset)
                    raw_idx = _safe_zlib_decompress(f.read())
                    try:
                        loaded = _RestrictedRpaUnpickler(io.BytesIO(raw_idx), encoding="utf-8").load()
                    except UnicodeDecodeError:
                        loaded = _RestrictedRpaUnpickler(io.BytesIO(raw_idx), encoding="latin1").load()
                    self._index = _validate_rpa_index(loaded)
                    self.key = key
                    return
                except Exception as exc:
                    last_err = exc
                    continue

            raise RpaError(
                f"RPA dizini açılamadı ({self.version} - şifreli veya özel biçim olabilir): {last_err or header_line}"
            )

    def list_entries(self) -> list[str]:
        """Arşivdeki tüm göreli dosya yollarını döndürür."""
        return sorted(self._index.keys())

    def has_entry(self, entry_name: str) -> bool:
        return entry_name in self._index

    def read_bytes(self, entry_name: str) -> bytes:
        """Belirtilen tekil dosyayı arşivden ham byte olarak okur."""
        if entry_name not in self._index:
            raise KeyError(f"Arşivde bulunamadı: {entry_name}")
        file_size = self.path.stat().st_size
        chunks: list[bytes] = []
        with self.path.open("rb") as f:
            for part in self._index[entry_name]:
                offset = part[0] ^ self.key
                length = part[1] ^ self.key
                prefix = part[2] if len(part) > 2 else b""
                if isinstance(prefix, str):
                    prefix = prefix.encode("latin1")
                read_len = max(0, length - len(prefix))
                if offset < 0 or length < 0 or offset + read_len > file_size:
                    raise RpaError(f"RPA dosya ofset/uzunluk sınırı geçersiz: {entry_name}")
                f.seek(offset)
                chunks.append(prefix + f.read(read_len))
        return b"".join(chunks)

    def read_text(self, entry_name: str, encoding: str = "utf-8") -> str:
        return self.read_bytes(entry_name).decode(encoding, errors="replace")

    def summarize(self) -> dict:
        """Arşiv içindeki dosya uzantısı dağılımını özetler."""
        ext_counts: dict[str, int] = {}
        scripts: list[str] = []
        fonts: list[str] = []
        for name in self._index:
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
            if ext in ("rpy", "rpym", "rpyc", "rpymc"):
                scripts.append(name)
            elif ext in ("ttf", "otf", "ttc", "woff", "woff2"):
                fonts.append(name)
        return {
            "archive": self.path.name,
            "version": self.version,
            "size_bytes": self.path.stat().st_size,
            "total_files": len(self._index),
            "extensions": ext_counts,
            "script_count": len(scripts),
            "scripts": sorted(scripts),
            "fonts": sorted(fonts),
        }

    def extract_matching(
        self,
        dest_dir: str | Path,
        extensions: Iterable[str] = (".rpy", ".rpym"),
        overwrite: bool = False,
    ) -> list[Path]:
        """Yalnızca belirtilen uzantılardaki dosyaları güvenli şekilde çıkarır."""
        root = Path(dest_dir).resolve()
        exts = tuple(e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions)
        file_size = self.path.stat().st_size
        extracted: list[Path] = []
        with self.path.open("rb") as f:
            for name in sorted(self._index):
                if not name.lower().endswith(exts):
                    continue
                rel = _safe_archive_rel(name)
                if rel is None:
                    continue
                target = (root / rel).resolve()
                if not target.is_relative_to(root):
                    continue
                if target.exists() and not overwrite:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                chunks: list[bytes] = []
                for part in self._index[name]:
                    offset = part[0] ^ self.key
                    length = part[1] ^ self.key
                    prefix = part[2] if len(part) > 2 else b""
                    if isinstance(prefix, str):
                        prefix = prefix.encode("latin1")
                    read_len = max(0, length - len(prefix))
                    if offset < 0 or length < 0 or offset + read_len > file_size:
                        raise RpaError(f"RPA dosya ofset/uzunluk sınırı geçersiz: {name}")
                    f.seek(offset)
                    chunks.append(prefix + f.read(read_len))
                target.write_bytes(b"".join(chunks))
                extracted.append(target)
        return extracted
