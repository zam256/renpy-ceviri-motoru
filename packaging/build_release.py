"""PyInstaller derleme, smoke testi ve platforma uygun arşiv paketleyici."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "renpy_tr_studio.spec"
DIST = ROOT / "dist"


def _arch_label() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m or "unknown"


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def _smoke_test(binary: Path) -> None:
    print(f"Smoke test: {binary}", flush=True)
    proc = subprocess.run(
        [str(binary), "--help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Smoke test başarısız ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    if "renpy-ceviri" not in proc.stdout.lower() and "usage" not in proc.stdout.lower():
        raise RuntimeError(f"Beklenmeyen --help çıktısı:\n{proc.stdout}")
    print("Smoke test OK", flush=True)


def _make_zip_from_dir(src_dir: Path, out_zip: Path) -> None:
    if out_zip.exists():
        out_zip.unlink()
    base = src_dir.parent
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(src_dir.rglob("*")):
            if item.is_file():
                zf.write(item, item.relative_to(base))


def _make_tar_gz_from_dir(src_dir: Path, out_tar: Path) -> None:
    if out_tar.exists():
        out_tar.unlink()
    with tarfile.open(out_tar, "w:gz") as tf:
        tf.add(src_dir, arcname=src_dir.name)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True, exist_ok=True)

    _run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)])

    arch = _arch_label()
    if sys.platform == "win32":
        bundle_dir = DIST / "RenPy-TR-Studio"
        cli_bin = bundle_dir / "renpy-ceviri.exe"
        _smoke_test(cli_bin)
        archive = DIST / f"RenPy-TR-Studio-windows-{arch}.zip"
        _make_zip_from_dir(bundle_dir, archive)
    elif sys.platform == "darwin":
        app_dir = DIST / "RenPy-TR-Studio.app"
        app_bin = app_dir / "Contents" / "MacOS" / "RenPy-TR-Studio"
        _smoke_test(app_bin)
        archive = DIST / f"RenPy-TR-Studio-macos-{arch}.zip"
        if archive.exists():
            archive.unlink()
        _run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app_dir), str(archive)])
    else:
        bundle_dir = DIST / "RenPy-TR-Studio"
        bin_path = bundle_dir / "RenPy-TR-Studio"
        _smoke_test(bin_path)
        archive = DIST / f"RenPy-TR-Studio-linux-{arch}.tar.gz"
        _make_tar_gz_from_dir(bundle_dir, archive)

    size_mb = archive.stat().st_size / (1024 * 1024)
    print(f"Paket hazır: {archive} ({size_mb:.1f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
