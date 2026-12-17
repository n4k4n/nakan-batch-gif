"""Converts two generated clips with the real gifski (run by CI after build.py stages ./bin).

- a 1280x720 H.264 clip, trimmed, at 2x speed, resized  -> y4m pipe path
- a ProRes 4444 clip with transparency, bounced          -> PNG frames path
"""

import os
import subprocess
import sys
import tempfile
import threading

from PIL import Image

import nakan_batch_gif as app

tmp = tempfile.mkdtemp()
ff = app.ffmpeg_path()
clip = os.path.join(tmp, "clip one.mp4")
alpha = os.path.join(tmp, "alpha clip.mov")
subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=6",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", clip], check=True)
subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc=s=320x320:r=24:d=2,format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)'"
                ":a='if(lt(hypot(X-160,Y-160),120),255,0)'",
                "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", alpha], check=True)

print("gifski:", app.gifski_path())
ok = True
for path, settings in [
    (clip, {"width": 480, "height": 270, "lock": True, "fps": 20, "quality": 80, "speed": 2.0,
            "start": 1.0, "end": 5.0, "loop": "Forever", "bounce": False}),
    (alpha, {"width": 200, "height": 200, "lock": True, "fps": 12, "quality": 90, "speed": 1.0,
             "start": None, "end": None, "loop": "Play once", "bounce": True}),
]:
    it = app.Item(path)
    it.info = app.probe(path)
    it.settings = settings
    est = app.estimate_size(it)
    out = app.unique_gif_path(it, tmp)
    progress = []
    app.convert(it, out, progress.append, [], threading.Event())
    g = Image.open(out)
    expected = it.frame_estimate()
    print(f"{it.name}: {g.size} {g.n_frames} frames (expected ~{expected}), "
          f"{os.path.getsize(out)} bytes, alpha={it.info['alpha']}, "
          f"transparency={'transparency' in g.info}, progress->{progress[-1] if progress else None}, "
          f"size estimate {est} ({(est or 0) / os.path.getsize(out):.0%} of the real size)")
    if g.size != (settings["width"], settings["height"]) or abs(g.n_frames - expected) > 3:
        ok = False
    if it.info["alpha"] and "transparency" not in g.info:
        ok = False

sys.exit(0 if ok else 1)
