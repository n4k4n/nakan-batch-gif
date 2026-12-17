"""Build the app with PyInstaller for the current OS.

    pip install -r requirements-build.txt
    python build.py

Windows -> dist/Nakan Batch GIF.exe (single file)
macOS   -> dist/Nakan Batch GIF.app

gifski (from its official GitHub release) and ffmpeg (from imageio-ffmpeg) are
staged in ./bin first, which is also where the app looks when run from source.
"""

import io
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

import imageio_ffmpeg
import PyInstaller.__main__

GIFSKI_VERSION = "1.34.0"
GIFSKI_URL = (f"https://github.com/ImageOptim/gifski/releases/download/"
              f"{GIFSKI_VERSION}/gifski-{GIFSKI_VERSION}.tar.xz")

ROOT = Path(__file__).resolve().parent
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
EXE = ".exe" if IS_WIN else ""
SEP = ";" if IS_WIN else ":"
BIN = ROOT / "bin"


def stage_binaries() -> None:
    BIN.mkdir(exist_ok=True)
    ffmpeg_dst = BIN / f"ffmpeg{EXE}"
    shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), ffmpeg_dst)
    ffmpeg_dst.chmod(0o755)

    member = {"win32": "win/gifski.exe", "darwin": "mac/gifski"}.get(sys.platform, "linux/gifski")
    print(f"Downloading gifski {GIFSKI_VERSION} ...")
    data = urllib.request.urlopen(GIFSKI_URL, timeout=120).read()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
        f = tar.extractfile(member)
        if f is None:
            raise SystemExit(f"{member} not found in the gifski release")
        gifski_dst = BIN / f"gifski{EXE}"
        gifski_dst.write_bytes(f.read())
        gifski_dst.chmod(0o755)
        lic = tar.extractfile("LICENSE")
        if lic:
            (BIN / "gifski-LICENSE.txt").write_bytes(lic.read())


def main() -> None:
    stage_binaries()
    args = [
        str(ROOT / "nakan_batch_gif.py"),
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name", "Nakan Batch GIF",
        "--icon", str(ROOT / "assets" / "icon.png"),
        "--collect-data", "customtkinter",
        "--collect-all", "tkinterdnd2",
        "--add-binary", f"{BIN / ('ffmpeg' + EXE)}{SEP}bin",
        "--add-binary", f"{BIN / ('gifski' + EXE)}{SEP}bin",
        "--add-data", f"{BIN / 'gifski-LICENSE.txt'}{SEP}bin",
        "--add-data", f"{ROOT / 'NOTICE.md'}{SEP}.",
        "--add-data", f"{ROOT / 'assets' / 'icon.png'}{SEP}assets",
    ]
    if IS_WIN:
        args.append("--onefile")
    if IS_MAC:
        args += ["--osx-bundle-identifier", "me.nakan.batchgif"]
    PyInstaller.__main__.run(args)


if __name__ == "__main__":
    main()
