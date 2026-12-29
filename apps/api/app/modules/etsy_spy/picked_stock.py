"""Read-only pixel validation of a pinned supplier photo and the CAM master."""
import base64
import hashlib
import io
import math
import re

from PIL import Image
from fastapi import HTTPException

from . import picked_neck as neck

VERSION = "C1717_STOCK_INK_1"
FIT_VERSION = "C1717_STOCK_INK_2"
TOP_FIT_VERSION = "C1717_STOCK_INK_3"
COLLAR_CLEAR_VERSION = "C1717_STOCK_INK_4"
AUTO_FRAME_VERSION = "C1717_STOCK_INK_5"
FITTED_RENDERERS = (FIT_VERSION, TOP_FIT_VERSION, COLLAR_CLEAR_VERSION, AUTO_FRAME_VERSION)
RENDERERS = (VERSION, *FITTED_RENDERERS)
REQUIRED = "creative-assets-prod"
PINS = {
    "Moss": "0f77af113ae0baaa2d82841e85a61238e27183cd8e7e3a0582c03b8658ef3a00",
    "Blue Jean": "7aa01ba7abbb21bab3419048c44af1cb786e9b426fd9a098055cf2af9a26cb66",
    "Brick": "6116b7053baad97b7ad94015f607ccf5298a39f9db15617307dccd63d13d094f",
    "Bay": "16145ea841d3dc67b0aa45d3e608b31182ab25b9ba2f507b9bb118587a9163c6",
    "Pepper": "c0c6ac169acb1953a6063770fd5c05df6300ede0ceec44ff774132ecdab7619b",
    "Grey": "6d692af185f7a599072941ef4aeb2639f4e16639027ce7ae188c394d00ffe481",
    "Ivory": "12ac55515deb84b1e25fd3d1716cbf0c9c3cacb0205c1e6e6d414484dd8b3f8d",
    "Sandstone": "7991355a0b6e91816160698a4f6fb1815bafd1d22289b7892f0411b07f33a3e6"
}
# Specific historical holds. No generic authorization to replace a different role.
HOLDS = frozenset({
    "12df48b7bcb1d5a9db130fe7584af88b6ee399009f240587a2342a070a0c4ee8",
    "d8e5ff47497ff29a291ec21bfff0cfcba2b90d628370e3fd087f9599c35106a4",
    "e8e8044571daf918b8bcb9fb10e545b7d9c35d8d78773fae0b4323c246b38eea",
    "1502e46e86bba78ece1864696cd1c56a4c6d80c17103b3cdb30abd21dccf9a3f",
    "7f10077a6bd6074ed832a49e84916b42e70329b0d906a4115bf9563c03c73cf1",
    "ff0e900da9edb6ae433d4f5730ed54e68cc54876444c172f243aa8874fb75f6f",
    "9f4fc4f6d61be2cab94e6ecd4cb8c2002b5aeb823b5486c641bc6d293944dd88",
    "1f29b59c6f9f156f970301515a8cc6dba2719cc7951ff87bc3d0bc3048667824",
    "efb4850f6f2559cd0f219bcc674ad6d13f4c44ff177333ac2b1255a022862576",
    "27b917cc2e7ce25ae544a432c1f1439ebf27219dc6d1c38af467648148d3cdba",
    "953034b5050c42df80bc01e6a705f445dd7380fae85b1fe78397ccba547d2dd3",
    "cbd22a0d93301f6b5c84d0dcd02ebbc703b9bc3a5260150b8866f601d193411e",
    "1e6a8ee3d7413f2ae22180a7f159a8aa8f69403fb608a0cadf9e3e436bfee049",
    "4bf294dd754799c5bc6bce36834901ef2c5cdbf1843035019a5e3511a77040d9",
    "ba6a0cd3818c9238aa045eabc4c0577b4793dc33aeee209c53a3cb236838e514",
    "f94b5fc3852d1c3a3b2cbad01f83969ef0781c35fe6ba4c091d912f268f49355",
    "c02b59e2d466cb2b9d7a0bbe90f5a90aee645a6f301b2dbd6132ad28a175d614",
    "9b49f4e0900ccc519d7fe997a6dac7dfc643308e59858d1148b542c914b4e8a7",
    "380818327feef43b65e61c36e2adafd08edef5d9de97e9b372a8f99af0f4e625",
    "885e35b1df3d95d5b83a6fbe6c90d7252e064b509d0add7464bbff3c91b4cfe0",
    "b79f91bfcf8e68dc2f549f219f5cb0597cdd58045cf9fbbf2c5fd0ee6025f9b8",
    "24a9a07404e3129669572f5b095cba27ec4c5465c2f7cc76b08297b44d63c5f9",
    "bfdd7238060ff998395d4c5824d79a01adcaf1e027f3a6141621e534a0c10c18",
    "62fd3d211330022f04b60731859e9ba88387a6c5fd3418d6cbc8d3384b6d234a",
    "88a940e142fd8694466a158ee2bf3f5936929398511f1438a674ba88ed96b9f6",
    "999f719cdf2a683c815406b664d446def8d049a1356b7853b60437720e3f7b86",
})


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(*values):
    return digest("|".join(values).encode())


def parse(listing, item, data):
    p = data["stock_main"]
    if (not isinstance(p, dict) or "set_id" in data or "neck_review" in data
            or item["placement"] not in ("front", "left_chest", "right_chest")
            or not isinstance(p.get("shade"), str) or p["shade"] not in PINS
            or not isinstance(p.get("dispatch"), str)
            or not re.fullmatch("sg-[0-9a-f]{40}", p["dispatch"])):
        raise HTTPException(422, "Invalid stock identity")
    shade = p["shade"]
    stock = PINS[shade]
    renderer = p.get("renderer")
    if renderer not in RENDERERS or (renderer == AUTO_FRAME_VERSION and item["placement"] != "front"):
        raise HTTPException(422, "Invalid stock renderer")
    child = "sg-" + fingerprint(renderer, listing, item["pack_id"], item["source_sha256"],
        item["design_sha256"], item["placement"], shade, stock, item["output_sha256"])[:40]
    if (child != item["source_job_id"] or
            p != dict(renderer=renderer, shade=shade, stock=stock, dispatch=p["dispatch"])):
        raise HTTPException(422, "Invalid stock binding")
    item["stock_main"] = p


def allowed(tenant, key, d, item, pf):
    p = item["stock_main"]
    palette = d.get(pf.colors10.KEY, {}).get("shades", [])
    if (tenant != REQUIRED or d.get("render_policy") != pf.SKILL_ONLY or not palette
            or palette[0] != p["shade"] or d.get("child") != p["dispatch"]):
        return False
    if p["dispatch"] == item["source_job_id"]:
        return d["slot"] == 1 and (not d.get("neck_revision") or neck.active(tenant, key, d))
    scope = neck.target(tenant, key, d)
    if not scope or fingerprint(scope, d["child"], str(d["slot"])) not in HOLDS:
        return False
    return (neck.active(tenant, key, d) if d["slot"] == 1 else not d.get("neck_revision"))


def verify_input(encoded, limit, expected):
    if not isinstance(encoded, str) or len(encoded) > 4*((limit+2)//3):
        raise ValueError
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > limit or digest(raw) != expected:
        raise ValueError
    return raw


def geometry(w, h, ivory, placement, *, renderer=FIT_VERSION):
    full = placement == "front"
    center = 1000 if full else (1260 if placement == "left_chest" else 740)
    if renderer == AUTO_FRAME_VERSION:
        # Visible ink only. Independently recompute the worker's M reference
        # envelope in 0.01 mm and map it to the existing 595 px Front zone.
        from .print_frames import choose_print_frame
        if not full or min(w, h) < 2:
            raise ValueError
        selected = choose_print_frame("C1717", "front", int(w), int(h), size="M")
        if selected is None:
            raise ValueError
        width, height, drop = selected.frame_width_01mm, selected.frame_height_01mm, selected.drop_01mm
        scale = min(0.85, 595*width/(27940*w), 595*height/(27940*h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        y = (507 if ivory else 488) + math.floor(595*drop/27940 + .5)
    elif renderer in (TOP_FIT_VERSION, COLLAR_CLEAR_VERSION):
        scale = min(0.85, 0.68 * min((875 if full else 320)/w, (1125 if full else 360)/h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        if renderer == COLLAR_CLEAR_VERSION:
            y = (507 if ivory else 488) if full else (573 if ivory else 554)
        else:
            y = (435 if ivory else 416) if full else (501 if ivory else 482)
    else:
        scale = min(1, .8 * min((875 if full else 320)/w, (1125 if full else 360)/h))
        W, H = math.floor(w * scale + .5), math.floor(h * scale + .5)
        x = math.floor(center - W/2 + .5)
        y = max(435 if ivory else 416, math.floor((790 if full else 626) - H/2 + .5))
    if min(W, H) <= 12 or x < 480 or x+W > 1520 or y < 400 or y+H > 1650:
        raise ValueError
    return x, y, W, H


def areas(plane, W, H):
    """Exact integrated samples via prefix sums, independently of the worker's overlap loops."""
    import numpy as np
    def integrate(a, n):
        span = a.shape[1]
        index, frac = np.divmod(np.arange(n+1, dtype=np.int64) * span, n)
        out = np.empty((a.shape[0], n), dtype=np.int64)
        for i in range(0, a.shape[0], 128):
            part = a[i:i+128]
            sums = np.empty((len(part), span+1), dtype=np.int64)
            sums[:, 0] = 0
            np.cumsum(part, axis=1, dtype=np.int64, out=sums[:, 1:])
            edges = sums[:, index]*n + part[:, np.minimum(index, span-1)]*frac
            out[i:i+128] = np.diff(edges, axis=1)
        return out
    return integrate(integrate(plane, W).T, H).T


def verify(listing, item, data, png):
    """Compare only. No edited, recompressed or resampled output is saved by the API."""
    import numpy as np
    p = item["stock_main"]
    try:
        stock = verify_input(data.pop("stock_base64", None), 7_000_000, p["stock"])
        master = verify_input(data.pop("master_base64", None), 8_000_000, item["design_sha256"])
        ivory = p["shade"] == "Ivory"
        with Image.open(io.BytesIO(master), formats=["PNG"]) as m:
            if (m.is_animated or m.width*m.height > 12_000_000
                    or max(m.size) > 8192 or m.mode not in ("RGBA", "LA", "P")):
                raise ValueError
            ink = np.asarray(m.convert("RGBA"))
        with Image.open(io.BytesIO(stock), formats=["PNG"]) as s:
            if s.size != ((1888, 1843) if ivory else (2000, 2500)):
                raise ValueError
            photo = np.asarray(s.convert("RGBA"))
        with Image.open(io.BytesIO(png), formats=["PNG"]) as f:
            if f.size != (2000, 2000) or f.mode != "RGBA" or f.info.get("icc_profile") or f.info.get("exif"):
                raise ValueError
            out = np.asarray(f)
        if out[:, :, 3].min() != 255:
            raise ValueError
        alpha = ink[:, :, 3]
        rows = np.flatnonzero(alpha.any(axis=1))
        cols = np.flatnonzero(alpha.any(axis=0))
        if min(len(rows), len(cols)) < 2 or alpha.min() != 0:
            raise ValueError
        if p["renderer"] in FITTED_RENDERERS:
            from app.common.utils.ink_bounds import visible_ink_bounds
            bounds = visible_ink_bounds(Image.fromarray(alpha))
            if not bounds:
                raise ValueError
            left, top, right, bottom = bounds
            ink = ink[top:bottom, left:right]
        elif p["renderer"] == VERSION:
            ink = ink[rows[0]:rows[-1]+1, cols[0]:cols[-1]+1]
        else:
            raise ValueError
        h, w = ink.shape[:2]
        x, y, W, H = geometry(w, h, ivory, item["placement"], renderer=p["renderer"])
        weight = areas(ink[:, :, 3], W, H)
        denominator = 255*int(w)*int(h)
        changed = 0
        for c in range(3):
            background = np.full((2000, 2000), 255, dtype=np.uint8)
            src = photo if ivory else photo[250:2250]
            region = background[78:1921, 56:1944] if ivory else background
            region[:] = 255 - ((255-src[:, :, c].astype(np.uint16))*src[:, :, 3]+127)//255
            actual = out[:, :, c]
            if (not np.array_equal(actual[:y], background[:y]) or
                    not np.array_equal(actual[y+H:], background[y+H:]) or
                    not np.array_equal(actual[y:y+H, :x], background[y:y+H, :x]) or
                    not np.array_equal(actual[y:y+H, x+W:], background[y:y+H, x+W:])):
                raise ValueError
            ground = background[y:y+H, x:x+W]
            ink_sum = areas(ink[:, :, c].astype(np.uint16)*ink[:, :, 3], W, H)
            expected = (ink_sum + ground*(denominator-weight) + denominator//2)//denominator
            if not np.array_equal(actual[y:y+H, x:x+W], expected):
                raise ValueError
            changed += int(np.count_nonzero(ground != expected))
        if changed < 250:
            raise ValueError
        item["neck_review"] = dict(policy=p["renderer"], id=item["source_job_id"], listing=listing,
            pack=item["pack_id"], slot=1, placement=item["placement"], design=item["design_sha256"],
            output=item["output_sha256"], stock=p["stock"], neck=digest(out[:400].tobytes()),
            box=[x, y, W, H], differences=0, brand="COMFORT COLORS", passed=True)
    except (TypeError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(422, "Stock or design mismatch") from None
