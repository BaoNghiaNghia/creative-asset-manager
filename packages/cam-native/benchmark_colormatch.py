"""Offline synthetic full-ColorMatch comparison; not a production load test.

Run from the repository root after building the native library:
PYTHONPATH=apps/api python3 -B packages/cam-native/benchmark_colormatch.py

Use a non-production host with the production-pinned Pillow for release gates.
The cache experiment is process-local and is not application code.
"""
import functools
import hashlib
import io
import os
import random
import statistics
import time

from PIL import Image, ImageDraw
from app.modules.etsy_spy import (
    color_match as cm,
    color_match_v10 as v,
    color_match_readability as r,
    native_color,
)


def png(im):
    b = io.BytesIO()
    im.save(b, format="PNG")
    return b.getvalue()


def artwork(kind):
    w = 512
    im = Image.new("RGBA", (w, w))
    d = ImageDraw.Draw(im)
    rng = random.Random(761)
    if kind == "text":
        for y in range(12, w - 20, 38):
            for x in range(8, w - 20, 34):
                d.line([(x, y + 22), (x + 9, y), (x + 18, y + 22)],
                       fill=(5, 5, 5, 255), width=3)
    elif kind == "mixed":
        for _ in range(25):
            x, y = rng.randrange(w - 20), rng.randrange(w - 20)
            d.ellipse((x, y, x + min(w - x - 1, w // 3),
                       y + min(w - y - 1, w // 3)),
                      fill=rng.choice([(20, 20, 20, 255), (245, 245, 245, 230),
                                       (210, 40, 75, 255), (35, 120, 160, 180)]))
    else:
        for y in range(0, w, 4):
            for x in range(0, w, 4):
                d.rectangle((x, y, x + 3, y + 3),
                            fill=(rng.randrange(256), rng.randrange(256),
                                  rng.randrange(256), rng.choice([0, 75, 160, 255])))
    return png(im.resize((192, 192))), png(im)


def main():
    if native_color._library() is None:
        raise RuntimeError("Build the native library before benchmarking.")
    original = [(v, "_luma", v._luma), (v, "_oklab", v._oklab),
                (v, "_cielab", v._cielab), (r, "_luminance", r._luminance)]
    order = ("python", "rust", "python_cache", "rust_cache",
             "rust_cache", "python_cache", "rust", "python",
             "rust", "python", "rust_cache", "python_cache")
    previous_mode = os.environ.get("CAM_NATIVE_COLOR_MODE")
    print("Pillow:", Image.__version__, flush=True)
    try:
        for kind in ("text", "mixed", "complex"):
            thumb, full = artwork(kind)
            sha = hashlib.sha256(full).hexdigest()
            results = {mode: [] for mode in set(order)}
            expected = None
            for mode in order:
                os.environ["CAM_NATIVE_COLOR_MODE"] = (
                    "on" if mode.startswith("rust") else "off"
                )
                for mod, name, fn in original:
                    setattr(mod, name, functools.lru_cache(maxsize=8192)(fn)
                            if mode.endswith("cache") else fn)
                start = time.process_time()
                out = cm.recommend_garment_colors(thumb, sha, analysis_png=full)
                results[mode].append((time.process_time() - start) * 1000)
                if out is None:
                    raise AssertionError(f"Empty result: {kind}/{mode}")
                if expected is None:
                    expected = out
                if expected != out:
                    raise AssertionError(f"Output mismatch: {kind}/{mode}")
            medians = {m: round(statistics.median(results[m]), 2)
                       for m in ("python", "rust", "python_cache", "rust_cache")}
            print(kind, medians, "exact_output=PASS", flush=True)
    finally:
        for mod, name, fn in original:
            setattr(mod, name, fn)
        if previous_mode is None:
            os.environ.pop("CAM_NATIVE_COLOR_MODE", None)
        else:
            os.environ["CAM_NATIVE_COLOR_MODE"] = previous_mode


if __name__ == "__main__":
    main()
