"""
Nakan Batch GIF
Turn a stack of videos into high-quality GIFs with gifski, on Windows and macOS.

- Drop several videos, set each one up (size, fps, quality, speed, trim, loop),
  then convert them all at once.
- GIFs go next to each video or to a folder you choose, and can be copied to the
  clipboard as files (paste straight into Slack, Discord, WhatsApp, Explorer...).
- gifski and ffmpeg ship inside the app. Videos with transparency keep it.
"""

import io
import json
import os
import queue
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import customtkinter as ctk
from PIL import Image
import tkinter as tk
from tkinter import filedialog

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:  # the app still works, just without drag and drop
    HAS_DND = False

APP_NAME = "Nakan Batch GIF"
APP_ID = "NakanBatchGIF"
VERSION = "1.1.0"
SITE_URL = "https://nakan.me/freebies"

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
EXE = ".exe" if IS_WIN else ""

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".flv",
              ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".gif", ".apng"}

LOOPS = {"Forever": 0, "Play once": -1, "Play twice": 1, "Play 3 times": 2}
SCALES = ["25%", "50%", "75%", "100%"]

DEFAULTS = {"max_width": 800, "fps": 20, "quality": 90, "speed": 1.0,
            "loop": "Forever", "bounce": False}


# ---------------------------------------------------------------- paths

def app_data_dir() -> Path:
    if IS_WIN:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif IS_MAC:
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    d = base / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


DATA = app_data_dir()
SETTINGS_FILE = DATA / "settings.json"


def resource_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def ffmpeg_path() -> str:
    bundled = resource_dir() / "bin" / f"ffmpeg{EXE}"
    if bundled.exists():
        return str(bundled)
    import imageio_ffmpeg  # running from source
    return imageio_ffmpeg.get_ffmpeg_exe()


def gifski_path():
    bundled = resource_dir() / "bin" / f"gifski{EXE}"
    if bundled.exists():
        return str(bundled)
    local = Path(__file__).resolve().parent / "bin" / f"gifski{EXE}"
    if local.exists():
        return str(local)
    return shutil.which("gifski")


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, data: dict) -> None:
    try:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def default_output_dir() -> str:
    d = Path.home() / "Downloads"
    return str(d if d.exists() else Path.home())


# ---------------------------------------------------------------- processes

def no_window() -> dict:
    if IS_WIN:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def kill(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_capture(cmd, timeout=60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, **no_window())


# ---------------------------------------------------------------- media

def probe(path: str) -> dict:
    """Size, fps, duration and alpha of a video, read from `ffmpeg -i` (no ffprobe needed)."""
    p = run_capture([ffmpeg_path(), "-hide_banner", "-i", path])
    out = p.stderr.decode("utf-8", "replace")
    line = re.search(r"Stream #\S+.*?: Video: (.*)", out)
    if not line:
        raise ValueError("No video stream found")
    v = line[1]
    codec = v.split()[0].rstrip(",")
    dims = re.search(r"\b(\d{2,5})x(\d{2,5})\b", v)
    if not dims:
        raise ValueError("Couldn't read the video size")
    w, h = int(dims[1]), int(dims[2])
    sar = re.search(r"SAR (\d+):(\d+)", v)
    if sar and int(sar[1]) and int(sar[2]) and sar[1] != sar[2]:
        w = round(w * int(sar[1]) / int(sar[2]))
    fps = re.search(r"([\d.]+) fps", v) or re.search(r"([\d.]+) tbr", v)
    fps = float(fps[1]) if fps else 30.0
    pix = re.search(r"^[^,]*?, ([a-z0-9_]+)", v)
    pix = pix[1] if pix else ""
    alpha = bool(re.match(r"(yuva|rgba|argb|bgra|abgr|gbrap|ya8|ya16|pal8)", pix))
    decoder = None
    if codec in ("vp8", "vp9") and re.search(r"alpha_mode\s*:\s*1", out):
        alpha = True
        decoder = "libvpx-vp9" if codec == "vp9" else "libvpx"
    rot = re.search(r"rotation of (-?[\d.]+) degrees", out) or re.search(r"rotate\s*:\s*(-?\d+)", out)
    if rot and round(abs(float(rot[1]))) % 180 == 90:
        w, h = h, w
    d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    dur = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0.0
    if codec == "gif" and fps > 50:
        fps = 50.0
    return {"w": w, "h": h, "fps": fps, "duration": dur, "alpha": alpha,
            "decoder": decoder, "codec": codec}


def grab_frame(path: str, info: dict, width: int = 320, at=None):
    """One frame as a PIL image: at `at` seconds, or ~10% into the clip."""
    t = min(max(info["duration"] * 0.1, 0), 3) if info["duration"] else 0
    for at in ((at,) if at is not None else (t, 0)):
        cmd = [ffmpeg_path(), "-hide_banner", "-loglevel", "error"]
        if info.get("decoder"):
            cmd += ["-c:v", info["decoder"]]
        if at:
            cmd += ["-ss", f"{at:.3f}"]
        cmd += ["-i", path, "-frames:v", "1", "-vf", f"scale={width}:-2:flags=bicubic",
                "-f", "image2pipe", "-c:v", "png", "-"]
        try:
            p = run_capture(cmd, timeout=30)
            if p.stdout:
                img = Image.open(io.BytesIO(p.stdout))
                img.load()
                return img
        except Exception:
            pass
    return None


def build_strip(path: str, info: dict, width: int = 480, max_frames: int = 240):
    """Small frames across the whole clip, decoded once, so scrubbing the trim is instant.
    Returns (times, encoded images) or None."""
    dur = info.get("duration") or 0
    if dur <= 0:
        return None
    rate = min(15.0, max_frames / dur)
    alpha = info.get("alpha")
    if alpha:
        width = min(width, 360)
    cmd = [ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if info.get("decoder"):
        cmd += ["-c:v", info["decoder"]]
    cmd += ["-i", path, "-an", "-vf", f"fps={rate:.5f},scale={width}:-2:flags=bilinear",
            "-f", "image2pipe"]
    cmd += (["-c:v", "png", "-pix_fmt", "rgba", "-compression_level", "1"] if alpha
            else ["-c:v", "mjpeg", "-q:v", "5", "-pix_fmt", "yuvj420p"])
    cmd.append("-")
    try:
        p = run_capture(cmd, timeout=240)
    except Exception:
        return None
    data = p.stdout or b""
    frames = []
    if alpha:
        end_marker = b"IEND\xaeB`\x82"
        pos = 0
        while True:
            i = data.find(end_marker, pos)
            if i < 0:
                break
            frames.append(data[pos:i + len(end_marker)])
            pos = i + len(end_marker)
    else:
        pos = 0
        while True:
            a = data.find(b"\xff\xd8", pos)
            b = data.find(b"\xff\xd9", a + 2) if a >= 0 else -1
            if a < 0 or b < 0:
                break
            frames.append(data[a:b + 2])
            pos = b + 2
    if not frames:
        return None
    return [i / rate for i in range(len(frames))], frames


def checker(img: Image.Image) -> Image.Image:
    """Show transparency over a checkerboard."""
    if img.mode not in ("RGBA", "LA", "P"):
        return img.convert("RGB")
    img = img.convert("RGBA")
    bg = Image.new("RGBA", img.size, (60, 60, 60, 255))
    tile = 8
    light = Image.new("RGBA", (tile, tile), (90, 90, 90, 255))
    for y in range(0, img.height, tile):
        for x in range((y // tile) % 2 * tile, img.width, tile * 2):
            bg.paste(light, (x, y))
    bg.alpha_composite(img)
    return bg.convert("RGB")


def parse_time(text: str):
    """'12', '12.5', '1:05', '0:01:05.2' -> seconds. Empty -> None."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    parts = text.split(":")
    try:
        secs = 0.0
        for p in parts:
            secs = secs * 60 + float(p)
        return max(0.0, secs)
    except ValueError:
        return None


def fmt_time(secs) -> str:
    if secs is None:
        return ""
    m, s = divmod(secs, 60)
    if m:
        return f"{int(m)}:{s:05.2f}".rstrip("0").rstrip(".")
    return f"{s:.2f}".rstrip("0").rstrip(".")


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def fmt_fps(f: float) -> str:
    return f"{f:.2f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- clipboard

def copy_files_to_clipboard(paths) -> None:
    paths = [os.path.abspath(p) for p in paths if p and os.path.exists(p)]
    if not paths:
        raise RuntimeError("Nothing to copy")
    if IS_WIN:
        _win_copy_files(paths)
    elif IS_MAC:
        _mac_copy_files(paths)
    else:
        uris = "\n".join(Path(p).as_uri() for p in paths)
        subprocess.run(["xclip", "-selection", "clipboard", "-t", "text/uri-list"],
                       input=uris.encode(), check=True)


def _win_copy_files(paths) -> None:
    """Put files on the clipboard the way Explorer's Ctrl+C does (CF_HDROP),
    so pasting in Slack, Discord, WhatsApp, a browser or a folder gets the GIF file."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.EmptyClipboard.restype = wintypes.BOOL
    u32.CloseClipboard.restype = wintypes.BOOL
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u32.SetClipboardData.restype = wintypes.HANDLE
    u32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    u32.RegisterClipboardFormatW.restype = wintypes.UINT

    def put(fmt: int, data: bytes) -> None:
        h = k32.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE | GMEM_ZEROINIT
        if not h:
            raise RuntimeError("Out of memory")
        ptr = k32.GlobalLock(h)
        ctypes.memmove(ptr, data, len(data))
        k32.GlobalUnlock(h)
        if not u32.SetClipboardData(fmt, h):
            k32.GlobalFree(h)
            raise RuntimeError("Couldn't write to the clipboard")

    # DROPFILES header: offset to the list, point (x, y), fNC, fWide=1 (UTF-16)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    files = ("\0".join(paths) + "\0\0").encode("utf-16-le")

    for _ in range(20):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("The clipboard is busy, try again")
    try:
        u32.EmptyClipboard()
        put(15, header + files)  # CF_HDROP
        put(u32.RegisterClipboardFormatW("Preferred DropEffect"), struct.pack("<I", 1))  # copy
    finally:
        u32.CloseClipboard()


def _mac_copy_files(paths) -> None:
    try:
        from AppKit import NSPasteboard, NSPasteboardItem
        from Foundation import NSData, NSURL
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        items = []
        for p in paths:
            it = NSPasteboardItem.alloc().init()
            it.setString_forType_(NSURL.fileURLWithPath_(p).absoluteString(), "public.file-url")
            if len(paths) == 1 and os.path.getsize(p) < 64 * 1024 * 1024:
                it.setData_forType_(NSData.dataWithContentsOfFile_(p), "com.compuserve.gif")
            items.append(it)
        if not pb.writeObjects_(items):
            raise RuntimeError("Couldn't write to the clipboard")
        return
    except ImportError:
        pass
    files = ", ".join('POSIX file "%s"' % p.replace("\\", "\\\\").replace('"', '\\"') for p in paths)
    script = f"set the clipboard to ({files})" if len(paths) == 1 else f"set the clipboard to {{{files}}}"
    subprocess.run(["osascript", "-e", script], check=True, capture_output=True)


def reveal(path: str) -> None:
    try:
        if IS_WIN:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif IS_MAC:
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
    except Exception:
        pass


def open_file(path: str) -> None:
    try:
        if IS_WIN:
            os.startfile(path)  # noqa
        elif IS_MAC:
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


# ---------------------------------------------------------------- items

class Item:
    _next = 0

    def __init__(self, path: str):
        Item._next += 1
        self.id = Item._next
        self.path = path
        self.name = os.path.basename(path)
        self.info = None
        self.thumb = None          # PIL image (~320 px wide)
        self.settings = {}
        self.status = "loading"    # loading ready queued converting done error
        self.progress = 0.0
        self.note = ""
        self.out = None
        self.out_size = 0

    @property
    def aspect(self) -> float:
        return self.info["w"] / self.info["h"] if self.info else 16 / 9

    def segment(self):
        s, d = self.settings, self.info["duration"]
        start = min(s.get("start") or 0.0, max(d - 0.05, 0)) if d else (s.get("start") or 0.0)
        end = s.get("end")
        if end is None or (d and end > d):
            end = d
        return start, end

    def frame_estimate(self) -> int:
        if not self.info:
            return 0
        start, end = self.segment()
        length = max(end - start, 0) / max(self.settings["speed"], 0.01)
        n = int(round(length * self.settings["fps"]))
        return n * 2 if self.settings.get("bounce") else n


def unique_gif_path(item: Item, folder: str) -> str:
    stem = os.path.splitext(item.name)[0]
    target = os.path.join(folder, stem + ".gif")
    if item.out and os.path.normcase(os.path.dirname(item.out)) == os.path.normcase(folder):
        return item.out  # converting the same item again overwrites its own GIF
    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(item.path)):
        target = os.path.join(folder, stem + " (gifski).gif")
    n = 2
    base = os.path.splitext(target)[0]
    while os.path.exists(target):
        target = f"{base} ({n}).gif"
        n += 1
    return target


def convert(item: Item, out_path: str, on_progress, procs: list, cancel: threading.Event) -> None:
    """video -> ffmpeg (trim, fps, scale) -> gifski. Raises on failure."""
    gifski = gifski_path()
    if not gifski:
        raise RuntimeError("gifski wasn't found inside the app")
    s, info = item.settings, item.info
    start, end = item.segment()
    seg = end - start
    if seg <= 0.01:
        raise RuntimeError("Trim start is after the end")
    speed = float(s["speed"])
    fps = float(s["fps"])
    W, H = int(s["width"]), int(s["height"])
    # frames to keep per second of source: at 2x each source second plays in 0.5 s,
    # so it needs fps/2 frames
    rate = Fraction(fps).limit_denominator(1000) / Fraction(speed).limit_denominator(1000)
    rate_s = f"{rate.numerator}/{rate.denominator}"

    ff = [ffmpeg_path(), "-hide_banner", "-nostdin", "-loglevel", "error", "-progress", "pipe:2"]
    if info.get("decoder"):
        ff += ["-c:v", info["decoder"]]
    if start > 0:
        ff += ["-ss", f"{start:.3f}"]
    ff += ["-i", item.path, "-t", f"{seg:.3f}", "-an", "-sn", "-dn",
           "-vf", f"fps={rate_s},scale={W}:{H}:flags=lanczos"]

    gs = [gifski, "--quiet", "--quality", str(int(s["quality"])),
          "--width", str(W), "--height", str(H), "--repeat", str(LOOPS.get(s["loop"], 0))]
    if s.get("bounce"):
        gs.append("--bounce")

    tmp_out = os.path.splitext(out_path)[0] + ".partial.gif"
    errors = []

    def read_ffmpeg(proc, scale):
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m:
                on_progress(min(int(m[1]) / 1e6 / seg, 1.0) * scale)
            elif line and "=" not in line:
                errors.append(line)

    try:
        if info.get("alpha"):
            # PNG frames keep transparency (y4m can't carry it)
            tmpdir = tempfile.mkdtemp(prefix="nbg")
            try:
                p1 = subprocess.Popen(ff + ["-pix_fmt", "rgba", os.path.join(tmpdir, "f%06d.png")],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, **no_window())
                procs[:] = [p1]
                read_ffmpeg(p1, 0.6)
                p1.wait()
                if cancel.is_set():
                    raise InterruptedError
                if p1.returncode != 0:
                    raise RuntimeError("\n".join(errors[-3:]) or "ffmpeg failed")
                frames = sorted(f for f in os.listdir(tmpdir) if f.endswith(".png"))
                if not frames:
                    raise RuntimeError("No frames in that range")
                on_progress(0.65)
                # PNG input: --fps is the playback rate, every frame is kept
                frame_args = ([os.path.join(tmpdir, "f*.png")] if IS_WIN  # gifski expands it itself
                              else [os.path.join(tmpdir, f) for f in frames])
                p2 = subprocess.Popen(gs + ["--fps", f"{fps:g}", "-o", tmp_out] + frame_args,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, **no_window())
                procs[:] = [p2]
                err2 = p2.communicate()[1].decode("utf-8", "replace")
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        else:
            p1 = subprocess.Popen(ff + ["-pix_fmt", "yuv444p", "-f", "yuv4mpegpipe", "-"],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, **no_window())
            # the y4m stream keeps source timing; --fast-forward applies the speed and
            # --fps then lands exactly on the frames we sampled
            p2 = subprocess.Popen(gs + ["--fps", f"{fps:g}", "--fast-forward", f"{speed:g}",
                                        "-o", tmp_out, "-"],
                                  stdin=p1.stdout, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, **no_window())
            p1.stdout.close()
            procs[:] = [p1, p2]
            err_box = []
            t = threading.Thread(target=lambda: err_box.append(p2.stderr.read()), daemon=True)
            t.start()
            read_ffmpeg(p1, 0.95)
            p1.wait()
            p2.wait()
            t.join(5)
            err2 = (err_box[0] if err_box else b"").decode("utf-8", "replace")
            if cancel.is_set():
                raise InterruptedError
            if p2.returncode == 0 and p1.returncode not in (0, None):
                raise RuntimeError("\n".join(errors[-3:]) or "ffmpeg failed")
            if p2.returncode != 0 and not err2.strip() and errors:
                err2 = errors[-1]
        if cancel.is_set():
            raise InterruptedError
        if p2.returncode != 0 or not os.path.exists(tmp_out) or os.path.getsize(tmp_out) == 0:
            msg = err2.strip().splitlines()
            raise RuntimeError(msg[-1] if msg else "gifski failed")
        os.replace(tmp_out, out_path)
        on_progress(1.0)
    finally:
        procs[:] = []
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except Exception:
                pass


def estimate_size(item: Item, sample_frames: int = 15):
    """Encode ~15 frames from the middle of the chosen range with the real settings
    and scale the size up to the whole GIF (like Gifski on the Mac does)."""
    total = item.frame_estimate()
    if total <= 0:
        return None
    s = dict(item.settings)
    start, end = item.segment()
    n = min(sample_frames, total if not s.get("bounce") else total // 2 or 1)
    span = n / s["fps"] * s["speed"]  # source seconds that give n frames
    mid = (start + end) / 2
    a = max(start, min(mid - span / 2, end - span))
    sample = Item(item.path)
    sample.info = item.info
    s.update(start=a, end=min(end, a + span), bounce=False, loop="Forever")
    sample.settings = s
    fd, out = tempfile.mkstemp(suffix=".gif", prefix="nbg_est")
    os.close(fd)
    try:
        convert(sample, out, lambda v: None, [], threading.Event())
        size = os.path.getsize(out)
        got = max(sample.frame_estimate(), 1)
        return int(size / got * total)
    finally:
        try:
            os.remove(out)
        except Exception:
            pass


# ---------------------------------------------------------------- UI pieces

if HAS_DND:
    class _Base(ctk.CTk, TkinterDnD.DnDWrapper):
        def __init__(self):
            super().__init__()
            try:
                self.TkdndVersion = TkinterDnD._require(self)
                self.dnd_ok = True
            except Exception:
                self.dnd_ok = False
else:
    class _Base(ctk.CTk):
        def __init__(self):
            super().__init__()
            self.dnd_ok = False


ACCENT = "#e0453a"
ACCENT_HOVER = "#c23a30"
ROW_BG = "gray17"
ROW_SEL = "gray24"
OK = "#5fd38d"
WARN = "#ffb86b"
ERR = "#ff7b72"


class TrimBar(tk.Canvas):
    """Timeline with a start and an end handle. Drag them; the app shows the frame live."""

    PAD = 12

    def __init__(self, master, bg, scale, on_drag, on_release):
        self.sc = scale
        super().__init__(master, height=int(46 * scale), bg=bg, highlightthickness=0, bd=0)
        self.on_drag, self.on_release = on_drag, on_release
        self.dur, self.start, self.end, self.step = 0.0, 0.0, 0.0, 1 / 30
        self.active = None
        self.hover = None
        self.enabled = False
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", self._hover)
        self.bind("<Leave>", lambda e: self._set_hover(None))

    def set(self, dur, start, end, step, enabled=True):
        self.dur = max(dur, 0.0)
        self.step = step if step > 0 else 1 / 30
        self.start = max(0.0, min(start, self.dur))
        self.end = max(self.start, min(end, self.dur)) if self.dur else 0.0
        self.enabled = enabled and self.dur > 0
        self.draw()

    def _x(self, t):
        w = self.winfo_width()
        p = self.PAD * self.sc
        return p + (t / self.dur) * (w - 2 * p) if self.dur else p

    def _t(self, x):
        w = self.winfo_width()
        p = self.PAD * self.sc
        t = (x - p) / max(w - 2 * p, 1) * self.dur
        t = round(t / self.step) * self.step
        return max(0.0, min(t, self.dur))

    def draw(self):
        self.delete("all")
        w, sc = self.winfo_width(), self.sc
        if w < 20:
            return
        y = 15 * sc
        p = self.PAD * sc
        self.create_line(p, y, w - p, y, fill="#3a3a3a", width=6 * sc, capstyle="round")
        if not self.enabled:
            return
        xs, xe = self._x(self.start), self._x(self.end)
        self.create_line(xs, y, xe, y, fill=ACCENT, width=6 * sc, capstyle="round")
        for which, x in (("start", xs), ("end", xe)):
            hot = which in (self.active, self.hover)
            hw, hh = (6 if hot else 5) * sc, (13 if hot else 11) * sc
            self.create_rectangle(x - hw, y - hh, x + hw, y + hh, fill="#f3f3f3" if not hot else "#ffffff",
                                  outline=ACCENT if hot else "#9a9a9a", width=max(1, int(2 * sc)))
        font = ("TkDefaultFont", max(8, int(9 * sc)))
        ts, te = fmt_time(self.start) + " s", fmt_time(self.end) + " s"
        self.create_text(max(xs, p), 38 * sc, text=ts, fill="#9a9a9a", font=font, anchor="w" if xs < w / 2 else "e")
        self.create_text(min(xe, w - p), 38 * sc, text=te, fill="#9a9a9a", font=font,
                         anchor="e" if xe > w / 2 or xe - xs > 60 * sc else "w")

    def _nearest(self, x):
        ds, de = abs(x - self._x(self.start)), abs(x - self._x(self.end))
        if abs(ds - de) < 1:
            return "end" if x > self._x(self.end) else "start"
        return "start" if ds < de else "end"

    def _set_hover(self, which):
        if which != self.hover:
            self.hover = which
            self.draw()

    def _hover(self, e):
        if self.enabled and not self.active:
            n = self._nearest(e.x)
            x = self._x(self.start if n == "start" else self.end)
            self._set_hover(n if abs(e.x - x) < 14 * self.sc else None)
            self.configure(cursor="sb_h_double_arrow" if self.hover else "hand2")

    def _press(self, e):
        if not self.enabled:
            return
        self.active = self._nearest(e.x)
        self._motion(e)

    def _motion(self, e):
        if not self.active:
            return
        t = self._t(e.x)
        if self.active == "start":
            self.start = min(t, max(self.end - self.step, 0))
            value = self.start
        else:
            self.end = max(t, min(self.start + self.step, self.dur))
            value = self.end
        self.draw()
        self.on_drag(self.active, value)

    def _release(self, _e):
        if self.active:
            which, self.active = self.active, None
            self.draw()
            self.on_release(which)


class Row(ctk.CTkFrame):
    THUMB = (96, 54)

    def __init__(self, master, app, item: Item):
        super().__init__(master, fg_color=ROW_BG, corner_radius=8, border_width=2,
                         border_color=ROW_BG)
        self.app, self.item = app, item
        self._thumb_img = None
        self.grid_columnconfigure(1, weight=1)

        box = ctk.CTkFrame(self, width=self.THUMB[0], height=self.THUMB[1], fg_color="gray12",
                           corner_radius=4)
        box.grid(row=0, column=0, rowspan=3, padx=(8, 10), pady=8)
        box.grid_propagate(False)
        box.pack_propagate(False)
        self.thumb = ctk.CTkLabel(box, text="", fg_color="transparent")
        self.thumb.place(relx=0.5, rely=0.5, anchor="center")
        self.thumb_box = box

        self.name = ctk.CTkLabel(self, text=item.name, anchor="w",
                                 font=ctk.CTkFont(size=13, weight="bold"))
        self.name.grid(row=0, column=1, sticky="ew", pady=(8, 0))
        self.info = ctk.CTkLabel(self, text="Reading…", anchor="w", text_color="gray60",
                                 font=ctk.CTkFont(size=11))
        self.info.grid(row=1, column=1, sticky="ew")
        self.state_lbl = ctk.CTkLabel(self, text="", anchor="w", font=ctk.CTkFont(size=11))
        self.state_lbl.grid(row=2, column=1, sticky="ew", pady=(0, 6))
        self.bar = ctk.CTkProgressBar(self, height=6, progress_color=ACCENT)
        self.bar.set(0)

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=0, column=2, rowspan=3, padx=8)
        small = dict(width=58, height=26, fg_color="gray28", hover_color="gray35",
                     font=ctk.CTkFont(size=12))
        self.copy_btn = ctk.CTkButton(btns, text="Copy", command=self._copy, **small)
        self.show_btn = ctk.CTkButton(btns, text="Show", command=lambda: reveal(item.out), **small)
        self.remove_btn = ctk.CTkButton(btns, text="✕", width=28, height=26, fg_color="transparent",
                                        hover_color="gray30", text_color="gray60",
                                        command=lambda: app.remove_items([item]))
        self.copy_btn.grid(row=0, column=0, padx=2)
        self.show_btn.grid(row=0, column=1, padx=2)
        self.remove_btn.grid(row=0, column=2, padx=(4, 0))

        for w in (self, self.thumb_box, self.thumb, self.name, self.info, self.state_lbl):
            w.bind("<Button-1>", self._click)
            w.bind("<Double-Button-1>", self._double)
        self.refresh()

    def _click(self, e):
        self.app.click_item(self.item, e)

    def _double(self, _e):
        if self.item.status == "done" and self.item.out:
            open_file(self.item.out)

    def _copy(self):
        self.app.copy_gifs([self.item.out], label=os.path.basename(self.item.out))

    def set_selected(self, sel: bool):
        self.configure(fg_color=ROW_SEL if sel else ROW_BG,
                       border_color=ACCENT if sel else ROW_BG)

    def refresh(self):
        it = self.item
        if it.thumb is not None and self._thumb_img is None:
            img = it.thumb
            w, h = self.THUMB
            scale = min(w / img.width, h / img.height)
            self._thumb_img = ctk.CTkImage(img, img, size=(max(1, int(img.width * scale)),
                                                           max(1, int(img.height * scale))))
            self.thumb.configure(image=self._thumb_img)
        if it.info:
            s = it.settings
            start, end = it.segment()
            length = (end - start) / max(s["speed"], 0.01)
            bits = [f"{it.info['w']}×{it.info['h']} → {s['width']}×{s['height']}",
                    f"{fmt_fps(s['fps'])} fps", f"{length:.1f} s"]
            if s["speed"] != 1:
                bits.append(f"{s['speed']:g}×")
            if s.get("bounce"):
                bits.append("bounce")
            if it.info.get("alpha"):
                bits.append("alpha")
            est = self.app._est_cache.get(self.app._est_key(it)) if it.settings else None
            if est:
                bits.append(f"≈ {fmt_size(est)}")
            self.info.configure(text="  ·  ".join(bits))
        st = it.status
        show_bar = st in ("converting",)
        if show_bar:
            self.bar.grid(row=2, column=1, sticky="ew", pady=(2, 8), padx=(0, 8))
            self.bar.set(it.progress)
            self.state_lbl.grid_remove()
        else:
            self.bar.grid_remove()
            self.state_lbl.grid()
        text, color = {
            "loading": ("Reading video…", "gray60"),
            "ready": (it.note or "Ready", "gray70" if not it.note else WARN),
            "queued": ("Waiting…", "gray60"),
            "converting": ("", "gray70"),
            "done": (f"✓  {os.path.basename(it.out or '')}  ·  {fmt_size(it.out_size)}", OK),
            "error": (f"✕  {it.note}", ERR),
        }.get(st, ("", "gray70"))
        self.state_lbl.configure(text=text, text_color=color)
        if st == "done":
            self.copy_btn.grid()
            self.show_btn.grid()
        else:
            self.copy_btn.grid_remove()
            self.show_btn.grid_remove()
        self.remove_btn.configure(state="disabled" if st == "converting" else "normal")


class Slider(ctk.CTkFrame):
    """Label + value + slider on one block."""

    def __init__(self, master, label, frm, to, steps, fmt, command):
        super().__init__(master, fg_color="transparent")
        self.fmt, self.command = fmt, command
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self, text=label, text_color="gray70", anchor="w").grid(row=0, column=0, sticky="w")
        self.value = ctk.CTkLabel(self, text="", anchor="e")
        self.value.grid(row=0, column=1, sticky="e")
        self.slider = ctk.CTkSlider(self, from_=frm, to=to, number_of_steps=steps,
                                    command=self._moved, button_color=ACCENT,
                                    button_hover_color=ACCENT_HOVER, progress_color=ACCENT)
        self.slider.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))

    def _moved(self, v):
        self.value.configure(text=self.fmt(v))
        self.command(v)

    def set(self, v):
        self.slider.set(v)
        self.value.configure(text=self.fmt(v))

    def enable(self, on: bool):
        self.slider.configure(state="normal" if on else "disabled")


# ---------------------------------------------------------------- app

class App(_Base):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title(APP_NAME)
        self.geometry("1120x780")
        self.minsize(960, 640)
        self.settings = load_json(SETTINGS_FILE)
        self.defaults = dict(DEFAULTS, **self.settings.get("defaults", {}))
        self.items: list = []
        self.rows: dict = {}
        self.selected: list = []
        self.anchor = None
        self.q: "queue.Queue" = queue.Queue()
        self.loader = ThreadPoolExecutor(max_workers=2)
        self.cancel = threading.Event()
        self.procs: list = []
        self.busy = False
        self._ui_loading = False
        self._dirty: set = set()
        self._preview_img = None
        self._preview_pil = None
        self._preview_for = None      # (item id, what) currently shown
        self._strips: dict = {}       # item id -> (times, encoded frames)
        self._strip_busy: set = set()
        self._frame_req = None        # latest exact-frame request
        self._frame_evt = threading.Event()
        self._est_cache: dict = {}
        self._est_req = None
        self._est_evt = threading.Event()
        self._est_after = None
        self._sash_pending = False
        threading.Thread(target=self._frame_loop, daemon=True).start()
        threading.Thread(target=self._estimate_loop, daemon=True).start()
        self._build()
        self._update_panel()
        self.after(80, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(300, self._set_icon)  # CustomTkinter sets its own icon at ~200 ms
        files = [a for a in sys.argv[1:] if os.path.exists(a)]
        if files:
            self.after(300, lambda: self.add_paths(files))
        if not gifski_path():
            self._status("gifski is missing — conversions won't work.", ERR)

    # ---- layout
    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=3, sticky="ew", padx=20, pady=(16, 8))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text=APP_NAME, font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w")
        ctk.CTkLabel(head, text="Drop a bunch of videos, set each one up, convert them all with gifski",
                     text_color="gray65").grid(row=1, column=0, sticky="w")
        ctk.CTkButton(head, text="+ Add videos", width=120, height=32, fg_color="gray25",
                      hover_color="gray30", command=self._pick_files).grid(row=0, column=1, rowspan=2)

        # queue
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(20, 0))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(1, weight=1)
        bar = ctk.CTkFrame(left, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        bar.grid_columnconfigure(0, weight=1)
        self.count_label = ctk.CTkLabel(bar, text="Queue", anchor="w", text_color="gray70")
        self.count_label.grid(row=0, column=0, sticky="w")
        link = dict(height=24, fg_color="transparent", hover_color="gray25", text_color="gray70",
                    font=ctk.CTkFont(size=12))
        ctk.CTkButton(bar, text="Select all", width=74, command=self.select_all, **link).grid(row=0, column=1)
        ctk.CTkButton(bar, text="Remove finished", width=110, command=self._clear_done, **link).grid(row=0, column=2)
        ctk.CTkButton(bar, text="Clear", width=50, command=self._clear_all, **link).grid(row=0, column=3)

        self.list = ctk.CTkScrollableFrame(left, fg_color="gray13", corner_radius=10)
        self.list.grid(row=1, column=0, sticky="nsew")
        self.list.grid_columnconfigure(0, weight=1)
        drop_text = "Drop videos here" if self.dnd_ok else "Click “+ Add videos”"
        self.empty = ctk.CTkLabel(self.list, text=f"{drop_text}\n\nMP4, MOV, WEBM, MKV, AVI…  ·  "
                                  "transparent videos keep their alpha",
                                  text_color="gray50", font=ctk.CTkFont(size=14))
        self.empty.grid(row=0, column=0, pady=160)
        self.empty.bind("<Button-1>", lambda e: self._pick_files())

        # drag handle between the list and the settings
        self.sash = ctk.CTkFrame(self, width=14, fg_color="transparent", cursor="sb_h_double_arrow")
        self.sash.grid(row=1, column=1, sticky="ns")
        self.grip = ctk.CTkFrame(self.sash, width=4, height=48, corner_radius=2, fg_color="gray30",
                                 cursor="sb_h_double_arrow")
        self.grip.place(relx=0.5, rely=0.5, anchor="center")
        for w in (self.sash, self.grip):
            w.bind("<B1-Motion>", self._sash_drag)
            w.bind("<ButtonRelease-1>", self._sash_release)
            w.bind("<Enter>", lambda e: self.grip.configure(fg_color=ACCENT))
            w.bind("<Leave>", lambda e: self.grip.configure(fg_color="gray30"))

        # settings panel
        self.panel_w = float(self.settings.get("panel_width", 380))
        self.panel_box = ctk.CTkFrame(self, corner_radius=10)
        self.panel_box.grid(row=1, column=2, sticky="ns", padx=(0, 20))
        self.panel_box.grid_rowconfigure(1, weight=1)
        self.panel_box.grid_columnconfigure(0, weight=1)
        top = ctk.CTkFrame(self.panel_box, fg_color="transparent")  # preview + trim stay in view
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 4))
        top.grid_columnconfigure(0, weight=1)
        self.panel = ctk.CTkScrollableFrame(self.panel_box, width=self.panel_w, fg_color="transparent")
        self.panel.grid(row=1, column=0, sticky="nsew", padx=(2, 2), pady=(0, 6))
        self.panel.grid_columnconfigure(0, weight=1)
        self._build_panel(top, self.panel)

        # bottom bar
        bottom = ctk.CTkFrame(self)
        bottom.grid(row=2, column=0, columnspan=3, sticky="ew", padx=20, pady=(12, 16))
        bottom.grid_columnconfigure(3, weight=1)
        ctk.CTkLabel(bottom, text="Save GIFs", text_color="gray70").grid(row=0, column=0, padx=(12, 8), pady=10)
        self.out_mode = ctk.StringVar(value=self.settings.get("out_mode", "Next to each video"))
        ctk.CTkOptionMenu(bottom, variable=self.out_mode, width=170,
                          values=["Next to each video", "In this folder:"],
                          command=lambda _v: self._out_mode_changed(),
                          fg_color="gray25", button_color="gray30",
                          button_hover_color="gray35").grid(row=0, column=1)
        self.outdir = ctk.StringVar(value=self.settings.get("outdir") or default_output_dir())
        self.out_entry = ctk.CTkEntry(bottom, textvariable=self.outdir, width=220)
        self.out_entry.grid(row=0, column=2, padx=(8, 4))
        self.out_pick = ctk.CTkButton(bottom, text="…", width=32, fg_color="gray25", hover_color="gray30",
                                      command=self._pick_folder)
        self.out_pick.grid(row=0, column=3, sticky="w")
        self.copy_when_done = ctk.BooleanVar(value=self.settings.get("copy_when_done", True))
        ctk.CTkCheckBox(bottom, text="Copy GIFs to clipboard when done", variable=self.copy_when_done,
                        command=self._save_settings, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                        checkbox_width=18, checkbox_height=18).grid(row=0, column=4, padx=12)
        self.copy_all_btn = ctk.CTkButton(bottom, text="Copy all GIFs", width=110, height=34,
                                          fg_color="gray25", hover_color="gray30", command=self._copy_all)
        self.copy_all_btn.grid(row=0, column=5, padx=(0, 8))
        self.go = ctk.CTkButton(bottom, text="Convert all", width=140, height=34, fg_color=ACCENT,
                                hover_color=ACCENT_HOVER, font=ctk.CTkFont(size=14, weight="bold"),
                                command=self._go)
        self.go.grid(row=0, column=6, padx=(0, 12), pady=10)
        self.status = ctk.CTkLabel(bottom, text="", anchor="w", text_color="gray65")
        self.status.grid(row=1, column=0, columnspan=7, sticky="ew", padx=12, pady=(0, 8))
        self._out_mode_changed(save=False)

        if self.dnd_ok:
            for w in (self, self.list, self.list._parent_canvas, self.empty, self.panel):
                try:
                    w.drop_target_register(DND_FILES)
                    w.dnd_bind("<<Drop>>", self._on_drop)
                except Exception:
                    pass

        self.bind_all("<Delete>", self._key_delete)
        if IS_MAC:
            self.bind_all("<BackSpace>", self._key_delete)
        mod = "Command" if IS_MAC else "Control"
        self.bind_all(f"<{mod}-a>", self._key_select_all)
        self.bind_all(f"<{mod}-c>", self._key_copy)
        self.bind_all(f"<{mod}-o>", lambda e: self._pick_files())

    def _build_panel(self, top, p):
        pw = self._preview_box()[0]
        self.preview = ctk.CTkLabel(top, text="No video selected", width=pw, height=round(pw * 9 / 16),
                                    fg_color="gray12", corner_radius=8, text_color="gray45")
        self.preview.grid(row=0, column=0, sticky="ew")
        bg = self.panel_box._apply_appearance_mode(self.panel_box.cget("fg_color"))
        self.trimbar = TrimBar(top, bg, ctk.ScalingTracker.get_widget_scaling(self),
                               self._trim_drag, self._trim_release)
        self.trimbar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        trim = ctk.CTkFrame(top, fg_color="transparent")
        trim.grid(row=2, column=0, sticky="ew")
        ctk.CTkLabel(trim, text="Trim", text_color="gray70").grid(row=0, column=0, padx=(0, 8))
        self.sel_label = ctk.CTkLabel(p, text="", anchor="w", font=ctk.CTkFont(size=13, weight="bold"),
                                      wraplength=pw, justify="left")
        self.sel_label.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.src_label = ctk.CTkLabel(p, text="", anchor="w", text_color="gray55",
                                      font=ctk.CTkFont(size=11))
        self.src_label.grid(row=2, column=0, sticky="ew", pady=(0, 6))

        # size
        ctk.CTkLabel(p, text="Size", text_color="gray70", anchor="w").grid(row=3, column=0, sticky="w")
        size = ctk.CTkFrame(p, fg_color="transparent")
        size.grid(row=4, column=0, sticky="ew")
        self.w_entry = ctk.CTkEntry(size, width=72, justify="center")
        self.w_entry.grid(row=0, column=0)
        ctk.CTkLabel(size, text="×", text_color="gray60").grid(row=0, column=1, padx=6)
        self.h_entry = ctk.CTkEntry(size, width=72, justify="center")
        self.h_entry.grid(row=0, column=2)
        ctk.CTkLabel(size, text="px", text_color="gray60").grid(row=0, column=3, padx=(6, 10))
        self.lock = ctk.BooleanVar(value=True)
        self.lock_box = ctk.CTkCheckBox(size, text="Keep ratio", variable=self.lock,
                                        checkbox_width=18, checkbox_height=18,
                                        fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                        command=lambda: self._set_many("lock", self.lock.get()))
        self.lock_box.grid(row=0, column=4)
        for e, which in ((self.w_entry, "w"), (self.h_entry, "h")):
            e.bind("<Key>", lambda _e, k=which: self._dirty.add(k), add="+")
            e.bind("<Return>", lambda _e, k=which: self._size_typed(k))
            e.bind("<FocusOut>", lambda _e, k=which: self._size_typed(k))
        self.scale_seg = ctk.CTkSegmentedButton(p, values=SCALES, command=self._scale_pick,
                                                selected_color=ACCENT, selected_hover_color=ACCENT_HOVER)
        self.scale_seg.grid(row=5, column=0, sticky="ew", pady=(6, 10))

        self.fps = Slider(p, "Frame rate", 1, 50, 49, lambda v: f"{int(round(v))} fps",
                          lambda v: self._set_many("fps", int(round(v))))
        self.fps.grid(row=6, column=0, sticky="ew", pady=(0, 6))
        self.quality = Slider(p, "Quality", 1, 100, 99, lambda v: f"{int(round(v))}",
                              lambda v: self._set_many("quality", int(round(v))))
        self.quality.grid(row=7, column=0, sticky="ew", pady=(0, 6))
        self.speed = Slider(p, "Speed", 0.25, 4, 15, lambda v: f"{round(v * 4) / 4:g}×",
                            lambda v: self._set_many("speed", round(v * 4) / 4))
        self.speed.grid(row=8, column=0, sticky="ew", pady=(0, 10))

        # trim
        self.start_entry = ctk.CTkEntry(trim, width=80, placeholder_text="start")
        self.start_entry.grid(row=0, column=1)
        ctk.CTkLabel(trim, text="→", text_color="gray60").grid(row=0, column=2, padx=6)
        self.end_entry = ctk.CTkEntry(trim, width=80, placeholder_text="end")
        self.end_entry.grid(row=0, column=3)
        ctk.CTkButton(trim, text="Reset", width=54, height=28, fg_color="gray25", hover_color="gray30",
                      command=self._trim_reset).grid(row=0, column=4, padx=(8, 0))
        for e in (self.start_entry, self.end_entry):
            e.bind("<Key>", lambda _e: self._dirty.add("trim"), add="+")
            e.bind("<Return>", lambda _e: self._trim_typed())
            e.bind("<FocusOut>", lambda _e: self._trim_typed())

        # loop
        loop = ctk.CTkFrame(p, fg_color="transparent")
        loop.grid(row=12, column=0, sticky="ew", pady=(12, 0))
        ctk.CTkLabel(loop, text="Loop", text_color="gray70").grid(row=0, column=0, padx=(0, 8))
        self.loop = ctk.StringVar(value="Forever")
        self.loop_menu = ctk.CTkOptionMenu(loop, variable=self.loop, values=list(LOOPS), width=120,
                                           fg_color="gray25", button_color="gray30",
                                           button_hover_color="gray35",
                                           command=lambda v: self._set_many("loop", v))
        self.loop_menu.grid(row=0, column=1)
        self.bounce = ctk.BooleanVar(value=False)
        self.bounce_box = ctk.CTkCheckBox(loop, text="Bounce", variable=self.bounce,
                                          checkbox_width=18, checkbox_height=18,
                                          fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                          command=lambda: self._set_many("bounce", self.bounce.get()))
        self.bounce_box.grid(row=0, column=2, padx=(12, 0))

        self.est_label = ctk.CTkLabel(p, text="", anchor="w", text_color="gray55",
                                      font=ctk.CTkFont(size=11))
        self.est_label.grid(row=13, column=0, sticky="ew", pady=(10, 8))

        self.apply_all_btn = ctk.CTkButton(p, text="Use these settings on all videos", height=30,
                                           fg_color="gray25", hover_color="gray30", command=self._apply_all)
        self.apply_all_btn.grid(row=14, column=0, sticky="ew", pady=(0, 6))
        self.default_btn = ctk.CTkButton(p, text="Make these the default for new videos", height=30,
                                         fg_color="transparent", border_width=1, border_color="gray30",
                                         hover_color="gray25", command=self._save_default)
        self.default_btn.grid(row=15, column=0, sticky="ew", pady=(0, 8))

        self.panel_widgets = [self.w_entry, self.h_entry, self.lock_box, self.scale_seg,
                              self.start_entry, self.end_entry, self.loop_menu, self.bounce_box,
                              self.apply_all_btn, self.default_btn]

    # ---- adding / removing
    def _pick_files(self):
        exts = " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))
        files = filedialog.askopenfilenames(title="Add videos",
                                            filetypes=[("Videos", exts), ("All files", "*.*")])
        if files:
            self.add_paths(list(files))

    def _on_drop(self, event):
        try:
            paths = list(self.tk.splitlist(event.data))
        except Exception:
            paths = [event.data]
        self.add_paths(paths)
        return event.action

    def add_paths(self, paths):
        found = []
        for p in paths:
            p = str(p)
            if os.path.isdir(p):
                for name in sorted(os.listdir(p)):
                    fp = os.path.join(p, name)
                    if os.path.isfile(fp) and os.path.splitext(name)[1].lower() in VIDEO_EXTS:
                        found.append(fp)
            elif os.path.isfile(p):
                found.append(p)
        known = {os.path.normcase(i.path) for i in self.items}
        new = []
        for p in found:
            if os.path.normcase(p) in known:
                continue
            known.add(os.path.normcase(p))
            it = Item(p)
            self.items.append(it)
            new.append(it)
            self.loader.submit(self._load_item, it)
        if not new:
            if found:
                self._status("Those videos are already in the list.", "gray65")
            elif paths:
                self._status("No videos in what you dropped.", WARN)
            return
        self.empty.grid_remove()
        for it in new:
            row = Row(self.list, self, it)
            row.grid(row=len(self.rows) + 1, column=0, sticky="ew", padx=6, pady=4)
            self.rows[it.id] = row
        self._select([new[0]] if not self.selected else self.selected)
        self._update_count()
        self._status(f"Added {len(new)} video{'s' if len(new) > 1 else ''}.", "gray65")

    def _load_item(self, it: Item):
        try:
            info = probe(it.path)
            it.info = info
            d = self.defaults
            limit = int(d["max_width"])  # applies to the longer side, so vertical videos stay small too
            if info["w"] >= info["h"]:
                w = min(info["w"], limit)
            else:
                w = max(16, round(min(info["h"], limit) * it.aspect))
            h = max(1, round(w / it.aspect))
            it.settings = {"width": w, "height": h, "lock": True,
                           "fps": int(min(d["fps"], max(1, round(info["fps"])))),
                           "quality": int(d["quality"]), "speed": float(d["speed"]),
                           "start": None, "end": None, "loop": d["loop"], "bounce": bool(d["bounce"])}
            img = grab_frame(it.path, info, 640)
            it.thumb = checker(img) if img is not None else None
            it.status = "ready"
        except Exception as e:
            it.status = "error"
            it.note = f"Can't read this file ({e})" if str(e) else "Can't read this file"
        self.q.put(("item", it.id))
        self.q.put(("panel",))

    def remove_items(self, items):
        items = [i for i in items if i.status != "converting"]
        for it in items:
            if it in self.items:
                self.items.remove(it)
            row = self.rows.pop(it.id, None)
            if row:
                row.destroy()
        self.selected = [i for i in self.selected if i in self.items]
        self._regrid()
        if not self.selected and self.items:
            self._select([self.items[0]])
        else:
            self._update_panel()
        self._update_count()

    def _regrid(self):
        for n, it in enumerate(self.items):
            self.rows[it.id].grid(row=n + 1, column=0, sticky="ew", padx=6, pady=4)
        if not self.items:
            self.empty.grid()

    def _clear_done(self):
        self.remove_items([i for i in self.items if i.status == "done"])

    def _clear_all(self):
        self.remove_items(list(self.items))

    def _update_count(self):
        n = len(self.items)
        done = sum(1 for i in self.items if i.status == "done")
        txt = "Queue" if not n else f"{n} video{'s' if n > 1 else ''}" + (f"  ·  {done} done" if done else "")
        self.count_label.configure(text=txt)

    # ---- selection
    def click_item(self, it: Item, e):
        ctrl = bool(e.state & (0x8 if IS_MAC else 0x4))
        shift = bool(e.state & 0x1)
        if shift and self.anchor in self.items:
            a, b = self.items.index(self.anchor), self.items.index(it)
            lo, hi = min(a, b), max(a, b)
            self._select(self.items[lo:hi + 1], keep_anchor=True)
        elif ctrl:
            sel = list(self.selected)
            if it in sel and len(sel) > 1:
                sel.remove(it)
            elif it not in sel:
                sel.append(it)
            self._select(sel)
            self.anchor = it
        else:
            self._select([it])

    def _commit_entries(self):
        """Apply a half-typed size/trim to the current selection before it changes."""
        if self._dirty & {"w", "h"}:
            self._size_typed("w" if "w" in self._dirty else "h")
        if "trim" in self._dirty:
            self._trim_typed()

    def _select(self, items, keep_anchor=False):
        self._commit_entries()
        self.focus_set()
        self.selected = [i for i in items if i in self.items]
        if not keep_anchor and self.selected:
            self.anchor = self.selected[-1]
        for it in self.items:
            self.rows[it.id].set_selected(it in self.selected)
        self._update_panel()

    def select_all(self):
        self._select(list(self.items))

    def _editable(self):
        return [i for i in self.selected if i.info and i.status != "converting"]

    # ---- settings panel
    def _update_panel(self):
        items = [i for i in self.selected if i.info]
        self._ui_loading = True
        try:
            on = bool(items) and not all(i.status == "converting" for i in items)
            for w in self.panel_widgets:
                try:
                    w.configure(state="normal" if on else "disabled")
                except Exception:
                    pass
            for s in (self.fps, self.quality, self.speed):
                s.enable(on)
            if not self.selected:
                self._preview_for = None
                self._preview_pil = None
                self._preview_img = None
                self.preview.configure(image=None, text="No video selected" if not self.items
                                       else "Select a video to set it up")
                self.trimbar.set(0, 0, 0, 1, enabled=False)
                self.sel_label.configure(text="")
                self.src_label.configure(text="")
                self.est_label.configure(text="")
                return
            first = items[0] if items else self.selected[0]
            self._show_item_preview(first)
            if len(self.selected) > 1:
                self.sel_label.configure(text=f"{len(self.selected)} videos selected")
                self.src_label.configure(text="Changes apply to all of them. Size keeps each one's ratio.")
            else:
                self.sel_label.configure(text=first.name)
                if first.info:
                    i = first.info
                    self.src_label.configure(text=f"Source: {i['w']}×{i['h']}  ·  {fmt_fps(i['fps'])} fps  ·  "
                                                  f"{fmt_time(i['duration'])} s" + ("  ·  alpha" if i["alpha"] else ""))
                else:
                    self.src_label.configure(text=first.note)
            if not items:
                self.est_label.configure(text="")
                self.trimbar.set(0, 0, 0, 1, enabled=False)
                return
            if not self.trimbar.active:
                st, en = first.segment()
                self.trimbar.set(first.info["duration"], st, en, 1 / max(first.info["fps"], 1), enabled=on)
            self._dirty.clear()
            s = first.settings
            self._set_entry(self.w_entry, str(s["width"]))
            self._set_entry(self.h_entry, str(s["height"]))
            self.lock.set(s["lock"])
            pct = f"{round(s['width'] / first.info['w'] * 100)}%"
            self.scale_seg.set(pct if pct in SCALES else "")
            self.fps.set(s["fps"])
            self.quality.set(s["quality"])
            self.speed.set(s["speed"])
            self._set_entry(self.start_entry, fmt_time(s["start"]))
            self._set_entry(self.end_entry, fmt_time(s["end"]))
            self.loop.set(s["loop"])
            self.bounce.set(s["bounce"])
            self._update_estimate()
        finally:
            self._ui_loading = False

    @staticmethod
    def _set_entry(entry, text):
        state = entry.cget("state")
        entry.configure(state="normal")
        entry.delete(0, "end")
        if text:
            entry.insert(0, text)
        elif entry.focus_get() is not entry._entry:
            try:
                entry._activate_placeholder()  # show "start"/"end" again
            except Exception:
                pass
        entry.configure(state=state)

    def _update_estimate(self):
        items = [i for i in self.selected if i.info]
        if not items:
            self.est_label.configure(text="")
            return
        frames = sum(i.frame_estimate() for i in items)
        sizes = [self._est_cache.get(self._est_key(i)) for i in items]
        if len(items) == 1:
            st, en = items[0].segment()
            length = (en - st) / max(items[0].settings["speed"], 0.01)
            if items[0].settings.get("bounce"):
                length *= 2
            txt = f"GIF: {length:.1f} s  ·  {frames} frames"
        else:
            txt = f"{frames} frames in total"
        if all(v is not None for v in sizes):
            txt += f"  ·  ≈ {fmt_size(sum(sizes))}"
        elif gifski_path():
            txt += "  ·  estimating size…"
        self.est_label.configure(text=txt)
        self._schedule_estimate(items)

    def _changed(self, items):
        for it in items:
            if it.status in ("done", "error") and it.info:
                it.status = "ready"
                it.note = "Changed — converts again"
            self.rows[it.id].refresh()
        self._update_estimate()
        self._update_count()

    def _set_many(self, key, value):
        if self._ui_loading:
            return
        items = self._editable()
        for it in items:
            it.settings[key] = value
            if key == "lock" and value:
                it.settings["height"] = max(1, round(it.settings["width"] / it.aspect))
        if key == "lock" and value:
            self._update_panel()
        self._changed(items)

    def _size_typed(self, which):
        if self._ui_loading or which not in self._dirty:
            return
        self._dirty.discard("w")
        self._dirty.discard("h")
        entry = self.w_entry if which == "w" else self.h_entry
        try:
            v = int(float(entry.get().strip()))
        except ValueError:
            self._update_panel()
            return
        v = max(16, min(v, 8000))
        items = self._editable()
        changed = []
        for it in items:
            s = it.settings
            if s["width" if which == "w" else "height"] == v:
                continue
            changed.append(it)
            if which == "w":
                s["width"] = v
                if s["lock"]:
                    s["height"] = max(1, round(v / it.aspect))
            else:
                s["height"] = v
                if s["lock"]:
                    s["width"] = max(1, round(v * it.aspect))
        if changed:
            self._changed(changed)
        self._update_panel()

    def _scale_pick(self, value):
        if self._ui_loading:
            return
        f = int(value.rstrip("%")) / 100
        items = self._editable()
        for it in items:
            w = max(16, round(it.info["w"] * f))
            it.settings["width"] = w
            it.settings["height"] = max(1, round(w / it.aspect)) if it.settings["lock"] else \
                max(16, round(it.info["h"] * f))
        self._changed(items)
        self._update_panel()

    def _trim_typed(self):
        if self._ui_loading or "trim" not in self._dirty:
            return
        self._dirty.discard("trim")
        start = parse_time(self.start_entry.get())
        end = parse_time(self.end_entry.get())
        if start is not None and end is not None and end <= start:
            self._status("The end of the trim has to come after the start.", WARN)
            self._update_panel()
            return
        items = self._editable()
        changed = [it for it in items if (it.settings["start"], it.settings["end"]) != (start, end)]
        for it in changed:
            it.settings["start"] = start or None
            it.settings["end"] = end
        if changed:
            self._changed(changed)
            self._update_panel()

    def _trim_reset(self):
        items = self._editable()
        for it in items:
            it.settings["start"] = None
            it.settings["end"] = None
        self._changed(items)
        self._update_panel()

    def _apply_all(self):
        src = next((i for i in self.selected if i.info), None)
        if not src:
            return
        s = src.settings
        targets = [i for i in self.items if i.info and i is not src and i.status != "converting"]
        for it in targets:
            t = it.settings
            for k in ("fps", "quality", "speed", "loop", "bounce", "lock", "start", "end"):
                t[k] = s[k]
            t["width"] = s["width"]
            t["height"] = max(1, round(s["width"] / it.aspect)) if s["lock"] else s["height"]
        self._changed(targets)
        self._status(f"Settings copied to {len(targets)} other video{'s' if len(targets) != 1 else ''}"
                     " (width in pixels, each keeps its own ratio).", "gray65")

    def _save_default(self):
        src = next((i for i in self.selected if i.info), None)
        if not src:
            return
        s = src.settings
        self.defaults = {"max_width": max(s["width"], s["height"]), "fps": s["fps"], "quality": s["quality"],
                         "speed": s["speed"], "loop": s["loop"], "bounce": s["bounce"]}
        self._save_settings()
        self._status(f"New videos will start at up to {max(s['width'], s['height'])} px, {s['fps']} fps, quality "
                     f"{s['quality']}.", "gray65")

    # ---- preview + trim scrubbing
    def _preview_box(self):
        w = max(200, int(self.panel_w - 6))
        aspect = 16 / 9
        first = next((i for i in self.selected if i.info), None) if hasattr(self, "selected") else None
        if first:
            aspect = first.aspect
        h = max(w * 0.42, min(w / aspect, w * 0.9))
        try:
            win_h = self.winfo_height() / ctk.ScalingTracker.get_widget_scaling(self)
            if win_h > 200:
                h = min(h, max(170, win_h * 0.42))  # leave room for the settings below
        except Exception:
            pass
        return w, int(h)

    def _show_image(self, img, key):
        self._preview_pil = img
        self._preview_for = key
        bw, bh = self._preview_box()
        if img is None:
            self._preview_img = None
            self.preview.configure(image=None, width=bw, height=bh)
            return
        scale = min(bw / img.width, bh / img.height)
        size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
        self._preview_img = ctk.CTkImage(img, img, size=size)
        self.preview.configure(image=self._preview_img, text="", width=bw, height=bh)

    def _show_item_preview(self, it):
        start = it.settings.get("start") if it.settings else None
        key = (it.id, "start", start)
        if self._preview_for == key and self._preview_pil is not None:
            return
        if it.thumb is None:
            self._preview_for = None
            self._show_image(None, None)
            self.preview.configure(text="Reading…" if it.status == "loading" else "No preview")
            return
        img = self._strip_frame(it, start) if start else None
        self._show_image(img or it.thumb, key)
        if start:
            self._request_frame(it, start, key)
        if it.info and it.id not in self._strips and it.id not in self._strip_busy:
            self._strip_busy.add(it.id)
            self.loader.submit(self._make_strip, it)

    def _make_strip(self, it):
        strip = build_strip(it.path, it.info)
        self._strips[it.id] = strip or ([], [])
        self._strip_busy.discard(it.id)

    def _strip_frame(self, it, t):
        times, frames = self._strips.get(it.id) or ([], [])
        if not frames:
            return None
        import bisect
        i = min(max(bisect.bisect_left(times, t), 0), len(frames) - 1)
        if i > 0 and abs(times[i - 1] - t) < abs(times[i] - t):
            i -= 1
        try:
            img = Image.open(io.BytesIO(frames[i]))
            img.load()
            return checker(img) if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
        except Exception:
            return None

    def _request_frame(self, it, t, key):
        self._frame_req = (it, t, key)
        self._frame_evt.set()

    def _frame_loop(self):
        while True:
            self._frame_evt.wait()
            self._frame_evt.clear()
            req = self._frame_req
            if req is None:
                continue
            it, t, key = req
            sc = ctk.ScalingTracker.get_widget_scaling(self)
            width = int(min(1280, self._preview_box()[0] * sc))
            width -= width % 2
            img = grab_frame(it.path, it.info, width, at=t)
            if img is not None and self._frame_req is req:
                self.q.put(("frame", it.id, key, checker(img)))

    def _trim_drag(self, which, t):
        items = self._editable()
        if not items:
            return
        first = items[0]
        entry = self.start_entry if which == "start" else self.end_entry
        self._set_entry(entry, fmt_time(t))
        # the out point shows the last frame that's still in the GIF
        show_t = max(0.0, t - 1 / max(first.info["fps"], 1)) if which == "end" else t
        key = (first.id, which, round(show_t, 3))
        img = self._strip_frame(first, show_t)
        if img is not None:
            self._show_image(img, key)
        self._request_frame(first, show_t, key)

    def _trim_release(self, which):
        items = self._editable()
        if not items:
            return
        dur = items[0].info["duration"]
        start = self.trimbar.start if self.trimbar.start > 0.0005 else None
        end = self.trimbar.end if self.trimbar.end < dur - 0.0005 else None
        changed = []
        for it in items:
            if (it.settings["start"], it.settings["end"]) != (start, end):
                it.settings["start"], it.settings["end"] = start, end
                changed.append(it)
        if changed:
            self._changed(changed)
        self._set_entry(self.start_entry, fmt_time(start))
        self._set_entry(self.end_entry, fmt_time(end))

    def _sash_drag(self, e):
        sc = ctk.ScalingTracker.get_widget_scaling(self)
        total = self.winfo_width() / sc
        x = (e.x_root - self.winfo_rootx()) / sc
        new = max(320.0, min(total - x - 20 - 7, total - 470))
        if abs(new - self.panel_w) < 2:
            return
        self.panel_w = new
        if not self._sash_pending:
            self._sash_pending = True
            self.after_idle(self._apply_panel_width)

    def _apply_panel_width(self):
        self._sash_pending = False
        self.panel.configure(width=self.panel_w)
        self.sel_label.configure(wraplength=self._preview_box()[0])
        self._show_image(self._preview_pil, self._preview_for)

    def _sash_release(self, _e):
        self._apply_panel_width()
        it = next((i for i in self.selected if i.info), None)
        if it and self._preview_for and self._preview_for[0] == it.id:
            # sharper frame at the new size
            what = self._preview_for
            t = what[2] if isinstance(what[2], (int, float)) else (it.settings.get("start") or None)
            if t is not None:
                self._request_frame(it, t, what)
        self._save_settings()

    # ---- size estimate
    @staticmethod
    def _est_key(it):
        s = it.settings
        st, en = it.segment()
        return (it.id, s["width"], s["height"], s["fps"], s["quality"], s["speed"], round(st, 3),
                round(en, 3), bool(s.get("bounce")))

    def _schedule_estimate(self, items):
        rest = [i for i in self.items if i not in items]
        todo = [i for i in list(items) + rest
                if i.info and i.settings and self._est_key(i) not in self._est_cache]
        if not todo or not gifski_path():
            return
        if self._est_after:
            self.after_cancel(self._est_after)

        def go():
            self._est_after = None
            self._est_req = list(todo)
            self._est_evt.set()
        self._est_after = self.after(500, go)

    def _estimate_loop(self):
        while True:
            self._est_evt.wait()
            self._est_evt.clear()
            reqs = self._est_req or []
            for it in reqs:
                if self._est_req is not reqs:
                    break  # newer settings came in
                while self.busy:  # don't compete with a running batch
                    time.sleep(0.5)
                key = self._est_key(it)
                if key in self._est_cache:
                    continue
                try:
                    size = estimate_size(it)
                except Exception:
                    size = None
                if size is not None:
                    self._est_cache[key] = size
                    self.q.put(("estimate", it.id))

    # ---- output folder
    def _out_mode_changed(self, save=True):
        custom = self.out_mode.get() != "Next to each video"
        state = "normal" if custom else "disabled"
        self.out_entry.configure(state=state, text_color="gray90" if custom else "gray45")
        self.out_pick.configure(state=state)
        if save:
            self._save_settings()

    def _pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.outdir.get() or default_output_dir())
        if d:
            self.outdir.set(d)
            self._save_settings()

    def _save_settings(self):
        self.settings.update({"out_mode": self.out_mode.get(), "outdir": self.outdir.get(),
                              "copy_when_done": bool(self.copy_when_done.get()),
                              "panel_width": round(self.panel_w),
                              "defaults": self.defaults})
        save_json(SETTINGS_FILE, self.settings)

    # ---- clipboard
    def copy_gifs(self, paths, label=None):
        paths = [p for p in paths if p and os.path.exists(p)]
        if not paths:
            self._status("No finished GIFs to copy yet.", WARN)
            return
        try:
            copy_files_to_clipboard(paths)
            what = label or f"{len(paths)} GIF{'s' if len(paths) > 1 else ''}"
            self._status(f"Copied {what} — paste it anywhere.", OK)
        except Exception as e:
            self._status(f"Couldn't copy to the clipboard: {e}", ERR)

    def _copy_all(self):
        self.copy_gifs([i.out for i in self.items if i.status == "done"])

    # ---- keys
    def _typing(self):
        w = self.focus_get()
        return w is not None and w.winfo_class() in ("Entry", "Text", "TEntry")

    def _key_delete(self, _e):
        if not self._typing() and self.selected:
            self.remove_items(list(self.selected))

    def _key_select_all(self, _e):
        if not self._typing():
            self.select_all()
            return "break"

    def _key_copy(self, _e):
        if self._typing():
            return
        done = [i.out for i in self.selected if i.status == "done"]
        if done:
            self.copy_gifs(done)
            return "break"

    # ---- converting
    def _go(self):
        if self.busy:
            self.cancel.set()
            for p in list(self.procs):
                kill(p)
            self._status("Cancelling…", WARN)
            return
        self._commit_entries()
        self.focus_set()
        todo = [i for i in self.items if i.info and i.status in ("ready", "error")]
        if not todo:
            if any(i.status == "loading" for i in self.items):
                self._status("Still reading the videos, one moment…", WARN)
            elif self.items:
                self._status("Everything is converted already. Change a setting to convert again.", "gray65")
            else:
                self._status("Add some videos first.", WARN)
            return
        if not gifski_path():
            self._status("gifski is missing from the app — reinstall it.", ERR)
            return
        custom = self.out_mode.get() != "Next to each video"
        folder = self.outdir.get().strip()
        if custom:
            try:
                Path(folder).mkdir(parents=True, exist_ok=True)
            except Exception:
                self._status("That output folder can't be created.", ERR)
                return
        for it in todo:
            it.status = "queued"
            it.note = ""
            it.progress = 0
            self.rows[it.id].refresh()
        self.busy = True
        self.cancel.clear()
        self.go.configure(text="Cancel", fg_color="gray30", hover_color="gray35")
        self._update_panel()
        threading.Thread(target=self._worker, args=(todo, folder if custom else None),
                         daemon=True).start()

    def _worker(self, todo, folder):
        made, failed = [], 0
        for n, it in enumerate(todo, 1):
            if self.cancel.is_set():
                break
            it.status = "converting"
            it.progress = 0
            self.q.put(("item", it.id))
            self.q.put(("status", f"Converting {n} of {len(todo)}: {it.name}", "gray75"))
            out_dir = folder or os.path.dirname(it.path)
            last = [0.0]

            def prog(v, it=it):
                if v - last[0] >= 0.01 or v >= 1:
                    last[0] = v
                    it.progress = v
                    self.q.put(("progress", it.id))

            try:
                if not os.access(out_dir, os.W_OK):
                    raise RuntimeError("Can't write next to this video — pick an output folder")
                out = unique_gif_path(it, out_dir)
                convert(it, out, prog, self.procs, self.cancel)
                it.out = out
                it.out_size = os.path.getsize(out)
                it.status = "done"
                it.note = ""
                made.append(out)
            except InterruptedError:
                it.status = "ready"
                it.note = "Cancelled"
            except Exception as e:
                it.status = "error"
                it.note = str(e).strip() or "Failed"
                failed += 1
            self.q.put(("item", it.id))
        for it in todo:
            if it.status == "queued":
                it.status = "ready"
                it.note = "Cancelled" if self.cancel.is_set() else ""
                self.q.put(("item", it.id))
        self.q.put(("finished", made, failed, self.cancel.is_set()))

    def _finished(self, made, failed, cancelled):
        self.busy = False
        self.go.configure(text="Convert all", fg_color=ACCENT, hover_color=ACCENT_HOVER)
        self._update_panel()
        self._update_count()
        parts = []
        if made:
            parts.append(f"{len(made)} GIF{'s' if len(made) > 1 else ''} done")
        if failed:
            parts.append(f"{failed} failed")
        if cancelled:
            parts.append("cancelled")
        msg = ", ".join(parts) or "Nothing converted"
        msg = msg[0].upper() + msg[1:]
        color = ERR if failed and not made else (WARN if failed or cancelled else OK)
        if made and self.copy_when_done.get():
            try:
                copy_files_to_clipboard(made)
                msg += " — copied to the clipboard, paste anywhere."
            except Exception as e:
                msg += f" — couldn't copy to the clipboard ({e})."
        self._status(msg, color)
        if made and not cancelled:
            self.bell()

    def _set_icon(self):
        try:
            from PIL import ImageTk
            png = resource_dir() / "assets" / "icon.png"
            if png.exists():
                self._icon = ImageTk.PhotoImage(Image.open(png).resize((64, 64)))
                self.iconphoto(True, self._icon)
        except Exception:
            pass

    # ---- plumbing
    def _status(self, text, color="gray65"):
        self.status.configure(text=text, text_color=color)

    def _poll(self):
        refresh_panel = False
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind in ("item", "progress"):
                    row = self.rows.get(msg[1])
                    if row:
                        if kind == "progress":
                            row.bar.set(row.item.progress)
                        else:
                            row.refresh()
                    if kind == "item":
                        self._update_count()
                        if any(i.id == msg[1] for i in self.selected):
                            refresh_panel = True
                elif kind == "panel":
                    refresh_panel = True
                elif kind == "frame":
                    first = next((i for i in self.selected if i.info), None)
                    if first and first.id == msg[1] and self._frame_req and self._frame_req[2] == msg[2]:
                        self._show_image(msg[3], msg[2])
                elif kind == "estimate":
                    row = self.rows.get(msg[1])
                    if row:
                        row.refresh()
                    if any(i.id == msg[1] for i in self.selected):
                        self._update_estimate()
                elif kind == "status":
                    self._status(msg[1], msg[2])
                elif kind == "finished":
                    self._finished(*msg[1:])
        except queue.Empty:
            pass
        if refresh_panel and not self._typing():
            self._update_panel()
        self.after(80, self._poll)

    def _on_close(self):
        self.cancel.set()
        for p in list(self.procs):
            kill(p)
        self._save_settings()
        self.loader.shutdown(wait=False, cancel_futures=True)
        self.destroy()


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
