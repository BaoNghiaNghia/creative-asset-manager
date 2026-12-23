"""Shared, native-pixel ink geometry. Never overwrite an approved master."""
from __future__ import annotations

from io import BytesIO

from PIL import Image


def _mass(mask: Image.Image) -> int:
    return sum(i * n for i, n in enumerate(mask.histogram()))


def visible_ink_bounds(alpha: Image.Image) -> tuple[int, int, int, int] | None:
    """Find the visible design including detached lettering and soft edges.

    The detection masks are never applied to the artwork. Bounds are half-open
    in the original PNG. A low-opacity design gets its own relative thresholds.
    """
    if alpha.mode != "L":
        raise ValueError("Expected an 8-bit alpha band")
    minimum, peak = alpha.getextrema()
    if not peak or minimum:
        return alpha.getbbox()

    # Removal tools sometimes leave a near-invisible veil across the canvas.
    floor = max(1, (peak + 31) // 32)
    support = alpha.point(lambda v: v if v >= floor else 0)
    core = alpha.point(lambda v: 255 if v > peak // 3 else 0).getbbox()
    if core is None:
        return alpha.getbbox()
    bounds = list(support.getbbox())
    span = max(core[2] - core[0], core[3] - core[1])
    gap = max(8, span // 12)
    total = _mass(support)
    # Only disregard a small, distant, weak island. A wide subtitle, a
    # solid punctuation mark or a connected stroke still expands the box.
    for axis, projection in enumerate(support.getprojection()):
        for side in (axis, axis + 2):
            start = core[side]
            step = -1 if side < 2 else 1
            edge = start
            for i in range(start, bounds[side], step):
                if projection[i if step > 0 else i - 1]:
                    if abs(i - edge) >= gap:
                        break
                    edge = i + step
            if edge == bounds[side]:
                continue
            strip = [0, 0, *alpha.size]
            strip[(side + 2) % 4] = edge
            tail = support.crop(tuple(strip))
            box = tail.getbbox()
            if (box and max(box[2] - box[0], box[3] - box[1]) * 12 <= span
                    and _mass(tail) * 500 <= total):
                bounds[side] = edge

    # Recover antialiasing just beyond the detection threshold, without
    # letting a 1–2/255 background haze decide the scale.
    x0, y0, x1, y1 = bounds
    left, top = max(0, x0 - 2), max(0, y0 - 2)
    window = alpha.crop((left, top, min(alpha.width, x1 + 2), min(alpha.height, y1 + 2)))
    fringe = window.point(lambda v: 255 if v >= min(floor, 3) else 0).getbbox()
    if fringe:
        return (left + fringe[0], top + fringe[1], left + fringe[2], top + fringe[3])
    return tuple(bounds)


def native_fit(png: bytes, *, preview: bool = False) -> tuple[tuple[int, ...] | None, bytes]:
    """Measure an already verified native master, optionally render a private view."""
    if len(png) > 20 * 1024 * 1024:
        return None, png
    with Image.open(BytesIO(png)) as im:
        if (im.format != "PNG" or im.mode != "RGBA" or im.is_animated
                or max(im.size) > 4096 or im.width * im.height > 12_000_000):
            return None, png
        box = visible_ink_bounds(im.getchannel("A"))
        if not preview or not box or box == (0, 0, *im.size):
            return box, png
        out = BytesIO()
        im.crop(box).save(out, "PNG", compress_level=3)
        return box, out.getvalue()
