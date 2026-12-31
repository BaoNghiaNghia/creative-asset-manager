"""Spy-image garment fabric colour extraction and SMS/stock-aware Main shade selection.

Samples garment fabric zones (shoulders, left/right torso flanks outside print box,
and lower torso/hem band) on the original spy listing photo while excluding background,
skin, print ink/text, deep shadows, and blown highlights. Ranks sellable SMS colors
that have verified official manufacturer stock blanks in CAM by CIEDE2000 (ΔE₀₀),
core-size stock health, neutral-hue preservation, and extracted-artwork contrast.

Never passes the spy photo to image generation; only locks a validated SMS color name
(`explicit_base`) when reserving Slot 1 of a brand-new pack.
"""
from __future__ import annotations

import hashlib
import io
import math
import time
from collections import OrderedDict
from threading import Lock
from typing import Any

from . import picked_main_anchor as anchor
from .color_match_palette import GARMENT_COLORS, SMS_C1717_COLORS
from .color_match_v10 import _cielab, _contrast, _ink_visibility, _luma, _sample_ink, delta_e_2000
from .sms_mockup_sync import catalog

SCHEMA = "CAM_SPY_GARMENT_COLOR_V1"
MAX_FETCH_BYTES = 8 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 3.5
_CACHE_MAX = 2048
_NEGATIVE_TTL_SECONDS = 300.0

# Measured median torso fabric RGB (#RRGGBB) directly on CAM's pinned 2000x2000
# official manufacturer stock blanks (Comfort Colors 1717 & Gildan 5000/18000/18500).
CAM_STOCK_OBSERVED_HEX: dict[str, dict[str, str]] = {
    "C1717": {
        "Moss": "#3B4C36",
        "Blue Jean": "#59697B",
        "Bay": "#8C9B8A",
        "Pepper": "#4F4C49",
        "Grey": "#7F7F7C",
        "Ivory": "#F5E9D2",
        "Sandstone": "#7D7463",
        "Black": "#131313",
        "White": "#DEDEDE",
        "Sage": "#555B45",
        "Denim": "#424E5C",
        "Navy": "#122643",
        "True Navy": "#122336",
        "Blue Spruce": "#304846",
        "Light Green": "#3A6A62",
        "Espresso": "#5E4A3F",
        "Ice Blue": "#5B7281",
        "Berry": "#7B496C",
        "Red": "#940B25",
        "Seafoam": "#3D7A76",
        "Butter": "#EEDE90",
        "Chambray": "#9FCCE5",
        "Khaki": "#908A6F",
        "Granite": "#8C8F93",
        "Violet": "#8270B2",
        "Blossom": "#F6C8D8",
        "Chalky Mint": "#53BAB3",
        "Crimson": "#812533",
        "Orchid": "#C3A8D0",
        "Watermelon": "#CF4656",
        "Terracotta": "#D56D48",
        "Mustard": "#E2B051",
        "Flo Blue": "#4A6AA6",
        "Sapphire": "#16749D",
    },
    "G500": {
        "Black": "#1F242A",
        "White": "#EFEFEF",
        "Navy": "#283557",
        "Sport Gray": "#A7A7AD",
        "Sand": "#D9CEBA",
        "Light Blue": "#B3D0E3",
        "Light Pink": "#F0D8E6",
        "Royal": "#3F60A4",
        "Ash": "#DBD9DB",
        "Indigo Blue": "#324E60",
        "Irish Green": "#0CA257",
        "Heliconia": "#DF3674",
        "Military Green": "#61664F",
        "Maroon": "#502C3A",
        "Heather red": "#FA737C",
        "Dark Chocolate": "#4C3933",
        "Red": "#C71F3E",
        "Forest Green": "#3D4B3A",
        "Graphite Heather": "#979795",
        "Purple": "#503A6B",
    },
    "G180": {
        "Black": "#211F20",
        "White": "#FCFCFC",
        "Navy": "#112445",
        "Sport Gray": "#999A9B",
        "Dark Heather": "#434B4E",
        "Sand": "#CEC2B6",
        "Light Pink": "#F6CBD9",
        "Ash": "#DDDBDC",
        "Forest Green": "#273E2C",
        "Maroon": "#501D2E",
        "Royal": "#32639E",
        "Light Blue": "#AED5E4",
        "Heather Dark Green": "#386554",
        "Heather Scarlet Red": "#9E3642",
        "Dark Chocolate": "#48342D",
        "Military Green": "#47493A",
        "Red": "#D00A2F",
        "Heather Dark Navy": "#2E4053",
    },
    "G185": {
        "Black": "#252525",
        "White": "#F4F4F4",
        "Navy": "#112749",
        "Sand": "#DBCDBA",
        "Light Pink": "#DCBCCB",
        "Forest Green": "#2B4731",
        "Maroon": "#582033",
        "Royal": "#2B60AA",
        "Heliconia": "#F33F81",
        "Irish Green": "#06AC58",
        "Light Blue": "#AED4E6",
        "Dark Chocolate": "#4D3932",
        "Purple": "#5B3475",
        "Cardinal Red": "#7F1430",
        "Sapphire": "#4AB5DC",
    },
}

# Measured SMS blank fabric RGB (#RRGGBB) + verified SMS inventory snapshot
# (Tiktok_McGowanshopdesigns No-Custom variant sets, 2026-12-29):
# (sms_observed_hex, size_m_stock, core_s_to_xl_stock, total_stock)
SMS_BLANK_REFERENCE: dict[str, dict[str, tuple[str, int, int, int]]] = {
    "C1717": {
        "Blue Spruce": ("#5F746D", 46, 92, 95),
        "Pepper": ("#545456", 12, 30, 34),
        "Light Green": ("#588271", 40, 107, 130),
        "Moss": ("#757B69", 5, 26, 26),
        "Espresso": ("#7F6456", 4, 27, 46),
        "Ivory": ("#EFE7DA", 10, 46, 57),
        "Ice Blue": ("#7F9EAD", 0, 5, 6),
        "Denim": ("#525866", 27, 65, 111),
        "Blue Jean": ("#65748B", 3, 39, 73),
        "Berry": ("#885E75", 1, 25, 26),
        "Red": ("#E7033B", 2, 4, 4),
        "Seafoam": ("#76AEA7", 27, 95, 98),
        "White": ("#F1F0F4", 23, 123, 151),
        "Butter": ("#FFE5AF", 10, 29, 41),
        "Chambray": ("#CBDEEB", 8, 70, 70),
        "Bay": ("#BBC3B6", 0, 86, 106),
        "Khaki": ("#C0B49C", 0, 9, 18),
        "Granite": ("#9FA0A4", 1, 10, 15),
        "Violet": ("#9487C2", 18, 89, 90),
        "Navy": ("#47485D", 57, 114, 114),
        "Blossom": ("#F8D7E6", 9, 28, 28),
        "Black": ("#252525", 34, 127, 142),
        "Sage": ("#595843", 10, 110, 116),
        "Grey": ("#9A9290", 41, 92, 121),
        "Chalky Mint": ("#9FDDDA", 32, 104, 113),
        "Crimson": ("#BB5A65", 18, 44, 60),
        "Orchid": ("#DFCEDE", 57, 126, 128),
        "True Navy": ("#242E46", 43, 139, 164),
        "Watermelon": ("#F1747E", 12, 66, 78),
        "Terracotta": ("#F99380", 9, 42, 51),
        "Mustard": ("#E3BD75", 9, 49, 49),
        "Sandstone": ("#ADA592", 1, 18, 19),
        "Flo Blue": ("#708BD2", 25, 93, 110),
        "Sapphire": ("#66BCD7", 0, 0, 0),
    },
    "G500": {
        "Black": ("#1C1C20", 25, 143, 194),
        "White": ("#F3F2F7", 66, 277, 517),
        "Navy": ("#2B364C", 13, 82, 126),
        "Sport Gray": ("#C4C6D0", 32, 166, 241),
        "Sand": ("#DECCC0", 42, 140, 193),
        "Light Blue": ("#CBDCEC", 19, 83, 135),
        "Light Pink": ("#F6D1DA", 31, 78, 149),
        "Royal": ("#1661B2", 14, 130, 174),
        "Ash": ("#E7E5EB", 49, 116, 164),
        "Indigo Blue": ("#5D798F", 17, 48, 95),
        "Irish Green": ("#02B163", 0, 0, 0),
        "Heliconia": ("#FA2F7E", 8, 17, 17),
        "Military Green": ("#626B52", 38, 140, 240),
        "Maroon": ("#711D3A", 19, 148, 198),
        "Heather red": ("#DF4158", 46, 115, 184),
        "Dark Chocolate": ("#503E3C", 24, 120, 180),
        "Red": ("#DD2E43", 27, 109, 158),
        "Forest Green": ("#313B30", 17, 80, 142),
        "Graphite Heather": ("#8B898E", 1, 53, 103),
        "Purple": ("#442E76", 33, 51, 61),
    },
    "G180": {
        "Black": ("#1F2326", 133, 446, 527),
        "White": ("#E9E6E1", 65, 165, 282),
        "Navy": ("#292B40", 102, 319, 403),
        "Sport Gray": ("#A3A2AA", 41, 283, 416),
        "Dark Heather": ("#4C4B50", 106, 188, 258),
        "Sand": ("#C1B8A9", 43, 658, 934),
        "Light Pink": ("#F2D2DD", 95, 299, 412),
        "Ash": ("#E5E5E7", 76, 271, 488),
        "Forest Green": ("#2C4035", 79, 368, 606),
        "Maroon": ("#541F2F", 55, 227, 316),
        "Royal": ("#2A60AA", 42, 151, 184),
        "Light Blue": ("#B2C9DB", 50, 242, 270),
        "Heather Dark Green": ("#6F8577", 80, 356, 545),
        "Heather Scarlet Red": ("#D36770", 22, 401, 527),
        "Dark Chocolate": ("#463C3A", 79, 342, 388),
        "Military Green": ("#515E4A", 98, 235, 319),
        "Red": ("#D72C3F", 123, 227, 299),
        "Heather Dark Navy": ("#4A505E", 37, 188, 227),
    },
    "G185": {
        "Black": ("#28272C", 90, 148, 234),
        "White": ("#F0F0F0", 40, 254, 531),
        "Navy": ("#2E3142", 34, 120, 168),
        "Sand": ("#C3BCAA", 25, 198, 519),
        "Light Pink": ("#EBC8DC", 43, 138, 222),
        "Forest Green": ("#363B34", 27, 149, 258),
        "Maroon": ("#583039", 23, 129, 184),
        "Royal": ("#4E69B0", 4, 85, 123),
        "Heliconia": ("#BE3A74", 5, 23, 55),
        "Irish Green": ("#3C874F", 12, 84, 108),
        "Light Blue": ("#B7C7E3", 22, 104, 216),
        "Dark Chocolate": ("#3D3532", 34, 174, 327),
        "Purple": ("#47366D", 10, 67, 110),
        "Cardinal Red": ("#742236", 11, 38, 61),
        "Sapphire": ("#0193C7", 1, 1, 1),
    },
}

_NAME_TO_COLOR_ID = {name.lower(): cid for cid, name, _hex, set_up in SMS_C1717_COLORS if set_up}
_GARMENT_COLOR_LABS = tuple(
    (cid, _cielab(tuple(bytes.fromhex(chex[1:]))))
    for cid, chex in GARMENT_COLORS
)

_OBS_CACHE: OrderedDict[tuple, tuple[float, dict[str, Any]]] = OrderedDict()
_OBS_LOCK = Lock()


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    s = hex_str.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"invalid_hex:{hex_str}")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def hex_to_lab(hex_str: str) -> tuple[float, float, float]:
    return _cielab(hex_to_rgb(hex_str))


def _sms_valid_shades(sku: str) -> set[str]:
    garment = catalog().get("garments", {}).get(sku, {})
    valid = {
        c["name"]
        for c in garment.get("colors", ())
        if isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("hex"), str)
    }
    ref = (garment.get("reference_variant") or {}).get("colors")
    if isinstance(ref, list) and ref:
        valid &= {name for name in ref if isinstance(name, str)}
    return valid


def _nearest_color_match_id(rgb: tuple[int, int, int], shade_name: str) -> str:
    direct = _NAME_TO_COLOR_ID.get(shade_name.strip().lower())
    if direct and any(cid == direct for cid, _lab in _GARMENT_COLOR_LABS):
        return direct
    target_lab = _cielab(rgb)
    best_id, best_d = _GARMENT_COLOR_LABS[0][0], float("inf")
    for cid, clab in _GARMENT_COLOR_LABS:
        d = delta_e_2000(target_lab, clab)
        if d < best_d:
            best_id, best_d = cid, d
    return best_id


def is_shade_readable_for_artwork(
    sku: str,
    shade: str,
    *,
    color_match: dict[str, Any] | None = None,
    master_png: bytes | None = None,
    direct_spy_match: bool = False,
) -> tuple[bool, str]:
    """Verify that the extracted master artwork maintains readable contrast on `shade`."""
    stock_hex = CAM_STOCK_OBSERVED_HEX.get(sku, {}).get(shade)
    if not stock_hex:
        return False, "unverified_stock_shade"
    bg_rgb = hex_to_rgb(stock_hex)
    bg_luma = _luma(bg_rgb)

    if isinstance(master_png, (bytes, bytearray)) and len(master_png) > 0:
        from PIL import Image
        with Image.open(io.BytesIO(master_png)) as im:
            rgba = im.convert("RGBA")
            rgba.thumbnail((240, 240))
            w, h = rgba.size
            pixels = list(rgba.get_flattened_data()) if hasattr(rgba, "get_flattened_data") else list(rgba.getdata())
        families, total = _sample_ink(pixels, w, h)
        if total > 0:
            art_score, primary_vis = _ink_visibility(families, total, bg_rgb)
            # Check dominant ink luminance & perceptual contrast against the actual stock blank
            dominant = [
                g for g in families.values()
                if g["count"] >= max(9, total * 0.04)
            ]
            if dominant:
                ratios = []
                de_list = []
                bg_lab = _cielab(bg_rgb)
                for g in dominant:
                    ink_rgb = tuple(int(x) for x in g["mean_rgb"])
                    ratios.append(_contrast(_luma(ink_rgb), bg_luma))
                    de_list.append(delta_e_2000(_cielab(ink_rgb), bg_lab))
                if max(ratios) < 1.75 and max(de_list) < 14.0:
                    return False, "master_ink_low_contrast"
            if art_score < 21.0 or primary_vis < 0.11:
                return False, "master_visibility_low"

    if isinstance(color_match, dict):
        analysis = color_match.get("analysis")
        regions = (analysis.get("regions") or ()) if isinstance(analysis, dict) else ()
        text_pigments = {
            r.get("pigment")
            for r in regions
            if isinstance(r, dict) and r.get("kind") == "probable_text"
        }
        all_pigments = {
            r.get("pigment")
            for r in regions
            if isinstance(r, dict)
        }
        if "dark-ink" in text_pigments and "light-ink" not in text_pigments and bg_luma < 0.045:
            return False, "dark_text_on_very_dark_garment"
        if "light-ink" in text_pigments and "dark-ink" not in text_pigments and bg_luma > 0.72:
            return False, "light_text_on_very_light_garment"

        reasons = color_match.get("color_reasons")
        unsafe = set(color_match.get("unsafe_colors") or ())
        if isinstance(reasons, dict) and reasons:
            skip_chromatic_proxy = (
                direct_spy_match
                and bool(regions)
                and not (bg_luma > 0.50 and "light-ink" in all_pigments)
                and not (bg_luma < 0.20 and "dark-ink" in all_pigments)
            )
            if not skip_chromatic_proxy:
                by_rgb_id = _nearest_color_match_id(bg_rgb, "")
                by_name_id = _nearest_color_match_id(bg_rgb, shade)
                for probe_id in {by_rgb_id, by_name_id}:
                    why = reasons.get(probe_id)
                    if why == "text_low_contrast":
                        return False, f"text_low_contrast:{probe_id}"
                    if why == "illustration_low_contrast" and probe_id in unsafe:
                        return False, f"illustration_low_contrast:{probe_id}"

    return True, "ok"


def extract_spy_fabric_color(
    image_bytes: bytes,
    *,
    crop_box: list[float] | tuple[float, float, float, float] | None = None,
    print_box: list[float] | tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Measure median garment fabric colour from shoulders, torso flanks, and lower hem."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not (0 < len(image_bytes) <= MAX_FETCH_BYTES):
        return {"status": "ambiguous", "reason": "invalid_image_bytes"}
    import numpy as np
    from PIL import Image, ImageOps
    from .garment_color_observation import _distance, _lab_to_rgb, _rgb_to_lab

    try:
        with Image.open(io.BytesIO(image_bytes)) as raw_im:
            if raw_im.width < 96 or raw_im.height < 96 or raw_im.width * raw_im.height > 8192 * 8192:
                return {"status": "ambiguous", "reason": "unsupported_dimensions"}
            im = ImageOps.exif_transpose(raw_im).convert("RGBA")
    except Exception:
        return {"status": "ambiguous", "reason": "decode_failed"}

    rel_print: tuple[float, float, float, float] | None = None
    if (
        isinstance(crop_box, (list, tuple))
        and len(crop_box) == 4
        and all(isinstance(v, (int, float)) and math.isfinite(v) for v in crop_box)
    ):
        cx0, cy0, cx1, cy1 = (float(v) for v in crop_box)
        if 0.0 <= cx0 < cx1 <= 1.0 and 0.0 <= cy0 < cy1 <= 1.0 and (cx1 - cx0) >= 0.18 and (cy1 - cy0) >= 0.18:
            px0 = max(0, int(round(cx0 * im.width)))
            py0 = max(0, int(round(cy0 * im.height)))
            px1 = min(im.width, int(round(cx1 * im.width)))
            py1 = min(im.height, int(round(cy1 * im.height)))
            if px1 - px0 >= 72 and py1 - py0 >= 72:
                im = im.crop((px0, py0, px1, py1))
                if isinstance(print_box, (list, tuple)) and len(print_box) == 4:
                    bx0, by0, bx1, by1 = (float(v) for v in print_box)
                    cw, ch = cx1 - cx0, cy1 - cy0
                    rel_print = (
                        max(0.0, min(1.0, (bx0 - cx0) / cw)),
                        max(0.0, min(1.0, (by0 - cy0) / ch)),
                        max(0.0, min(1.0, (bx1 - cx0) / cw)),
                        max(0.0, min(1.0, (by1 - cy0) / ch)),
                    )

    if rel_print is None and isinstance(print_box, (list, tuple)) and len(print_box) == 4:
        bx0, by0, bx1, by1 = (float(v) for v in print_box)
        if 0.0 <= bx0 < bx1 <= 1.0 and 0.0 <= by0 < by1 <= 1.0:
            rel_print = (bx0, by0, bx1, by1)

    if rel_print is None:
        # Default central chest print exclusion prior
        excl = (0.31, 0.25, 0.69, 0.64)
    else:
        pad = 0.035
        excl = (
            max(0.0, rel_print[0] - pad),
            max(0.0, rel_print[1] - pad),
            min(1.0, rel_print[2] + pad),
            min(1.0, rel_print[3] + pad),
        )

    im.thumbnail((320, 320))
    rgba = np.asarray(im)
    h, w = rgba.shape[:2]
    if h < 64 or w < 64:
        return {"status": "ambiguous", "reason": "thumbnail_too_small"}

    alpha = rgba[:, :, 3].astype(np.float32) * (1.0 / 255.0)
    # Composite any transparent border onto white
    rgb = (rgba[:, :, :3].astype(np.float32) * alpha[:, :, None] + 255.0 * (1.0 - alpha[:, :, None])) * (1.0 / 255.0)
    lab = _rgb_to_lab(rgb)

    def sample_patch(cx: float, cy: float, r: float = 0.032, *, check_excl: bool = True):
        if check_excl and (excl[0] - r * 0.5 < cx < excl[2] + r * 0.5) and (excl[1] - r * 0.5 < cy < excl[3] + r * 0.5):
            return None
        x1, x2 = max(0, int((cx - r) * w)), min(w, int((cx + r) * w))
        y1, y2 = max(0, int((cy - r) * h)), min(h, int((cy + r) * h))
        if (x2 - x1) * (y2 - y1) < 20:
            return None
        patch_alpha = rgba[y1:y2, x1:x2, 3]
        if float(np.mean(patch_alpha >= 220)) < 0.92:
            return None
        pts = lab[y1:y2, x1:x2].reshape(-1, 3)
        raw_med = np.median(pts, axis=0)
        spread = float(np.quantile(_distance(pts, raw_med), 0.80))
        # Trim deep wrinkle shadow tail & specular highlight tail inside uniform fabric patch
        l_vals = pts[:, 0]
        l_med = float(raw_med[0])
        if 18.0 <= l_med <= 88.0 and len(pts) >= 24:
            lo_q = float(np.quantile(l_vals, 0.20))
            hi_q = float(np.quantile(l_vals, 0.85))
            keep = (l_vals >= lo_q) & (l_vals <= hi_q)
            if int(np.sum(keep)) >= 12:
                pts = pts[keep]
        med = np.median(pts, axis=0)
        return med, spread

    top_bg_coords = [
        (0.04, 0.05), (0.12, 0.04),
        (0.88, 0.04), (0.96, 0.05),
        (0.04, 0.15), (0.96, 0.15),
    ]
    side_bg_coords = [
        (x, y) for x in (0.04, 0.96) for y in (0.30, 0.46, 0.62, 0.78, 0.92)
    ]
    top_edges = [
        p[0]
        for bx, by in top_bg_coords
        if (p := sample_patch(bx, by, r=0.032, check_excl=False)) is not None and p[1] <= 10.5
    ]
    side_edges = [
        p[0]
        for bx, by in side_bg_coords
        if (p := sample_patch(bx, by, r=0.032, check_excl=False)) is not None
        and p[1] <= 10.5
        and (not top_edges or any(float(_distance(p[0], te)) < 11.0 for te in top_edges))
    ]
    edges = top_edges + side_edges

    # Sample exposed neck/chin zone to detect model skin tone if present
    skin_probes = []
    for sx, sy in ((0.50, 0.09), (0.50, 0.13)):
        sp = sample_patch(sx, sy, r=0.028, check_excl=False)
        if sp is not None and sp[1] <= 12.0:
            sl, sa, sb = (float(v) for v in sp[0])
            if 32.0 <= sl <= 84.0 and 5.0 <= sa <= 28.0 and 8.0 <= sb <= 40.0 and sb >= sa * 0.65:
                skin_probes.append(sp[0])

    # Candidate garment zones:
    # 1. Left & right shoulders
    shoulder_centers = [(0.25, 0.20), (0.31, 0.20), (0.37, 0.19), (0.63, 0.19), (0.69, 0.20), (0.75, 0.20)]
    # 2. Left & right torso/sleeve flanks (outer and inner flanks outside print_box)
    torso_centers = [
        (x, y)
        for y in (0.28, 0.38, 0.48, 0.58, 0.67)
        for x in (0.18, 0.25, 0.32, 0.38, 0.62, 0.68, 0.75, 0.82)
    ]
    # 3. Lower torso / hem band below print_box
    hem_y = max(0.72, min(0.81, excl[3] + 0.06))
    hem_centers = [(x, y) for y in (hem_y, min(0.83, hem_y + 0.06)) for x in (0.35, 0.45, 0.55, 0.65)]

    all_raw_patches = []
    for zone_name, centers in (("shoulder", shoulder_centers), ("torso", torso_centers), ("hem", hem_centers)):
        for cx, cy in centers:
            p = sample_patch(cx, cy)
            if p is None or p[1] > 11.5:
                continue
            m, spread = p
            # Reject pure black Letterbox bars (L* < 2.0) only if border also has pure black bars
            if float(m[0]) < 2.0 and any(float(e[0]) < 3.0 for e in edges):
                continue
            edge_hits = sum(float(_distance(m, e)) < 6.5 for e in edges)
            skin_hit = any(float(_distance(m, sk)) < 7.5 for sk in skin_probes)
            all_raw_patches.append((cx, cy, m, spread, edge_hits, skin_hit, zone_name))

    def find_consensus(candidates):
        if len(candidates) < 4:
            return []
        pts = np.array([c[2] for c in candidates])
        groups = []
        for idx, seed in enumerate(pts):
            mask = _distance(pts, seed) <= 11.0
            members = [c for c, ok in zip(candidates, mask) if ok]
            sides = len({c[0] < 0.5 for c in members})
            levels = len({round(c[1], 2) for c in members})
            zones = len({c[6] for c in members})
            if len(members) < 4 or sides != 2 or levels < 2:
                continue
            med = np.median(pts[mask], axis=0)
            disp = float(np.quantile(_distance(pts[mask], med), 0.80))
            skin_pen = 1.8 if any(c[5] for c in members) else 0.0
            score = len(members) + 0.40 * levels + 0.45 * zones - 0.12 * disp - skin_pen
            groups.append((score, mask, med, disp, members))
        groups.sort(key=lambda g: g[0], reverse=True)
        return groups

    # Primary pass: exclude border-background-matching patches
    filtered = [c for c in all_raw_patches if c[4] < 2]
    groups = find_consensus(filtered)

    # Fallback for white / cream / light-stone OR black / dark-charcoal shirt photographed
    # against a matching studio backdrop of nearly identical luminance:
    if not groups:
        light_interior = [
            c for c in all_raw_patches
            if 0.17 <= c[0] <= 0.83 and float(c[2][0]) >= 72.0 and math.hypot(float(c[2][1]), float(c[2][2])) <= 18.0
        ]
        groups = find_consensus(light_interior)
    if not groups:
        dark_interior = [
            c for c in all_raw_patches
            if 0.22 <= c[0] <= 0.78 and float(c[2][0]) <= 20.0 and math.hypot(float(c[2][1]), float(c[2][2])) <= 10.0
        ]
        groups = find_consensus(dark_interior)

    if not groups:
        return {
            "status": "ambiguous",
            "reason": "no_bilateral_fabric_consensus",
            "sample_count": len(all_raw_patches),
        }

    top_score, top_mask, top_med, dispersion, top_members = groups[0]
    support = len(top_members)
    competitors = [
        g for g in groups[1:]
        if float(_distance(top_med, g[2])) > 16.0 and len(g[4]) >= max(4, support - 1)
    ]

    rgb_unit = _lab_to_rgb(top_med)
    obs_hex = "#" + "".join(f"{int(round(float(np.clip(v, 0.0, 1.0)) * 255)):02X}" for v in rgb_unit)
    obs_lab = tuple(round(float(v), 3) for v in top_med)

    secondary_hex = None
    if competitors:
        sec_rgb = _lab_to_rgb(competitors[0][2])
        secondary_hex = "#" + "".join(f"{int(round(float(np.clip(v, 0.0, 1.0)) * 255)):02X}" for v in sec_rgb)

    if dispersion > 11.0 or support < 4:
        return {
            "status": "ambiguous",
            "reason": "high_fabric_dispersion",
            "observed_hex": obs_hex,
            "observed_lab": obs_lab,
            "dispersion": round(dispersion, 2),
            "support_count": support,
        }

    if competitors and len(competitors[0][4]) >= support:
        return {
            "status": "ambiguous",
            "reason": "multiple_garment_colors",
            "observed_hex": obs_hex,
            "observed_lab": obs_lab,
            "secondary_hex": secondary_hex,
            "dispersion": round(dispersion, 2),
            "support_count": support,
        }

    conf = min(0.96, round(0.45 * min(1.0, support / 8.0) + 0.55 * max(0.0, 1.0 - dispersion / 14.0), 3))
    return {
        "status": "matched",
        "reason": "bilateral_garment_fabric",
        "observed_hex": obs_hex,
        "observed_lab": obs_lab,
        "secondary_hex": secondary_hex,
        "dispersion": round(dispersion, 2),
        "support_count": support,
        "confidence": conf,
    }


def _score_shade(
    sku: str,
    shade: str,
    spy_lab: tuple[float, float, float],
) -> dict[str, Any]:
    stock_hex = CAM_STOCK_OBSERVED_HEX[sku][shade]
    sms_ref = SMS_BLANK_REFERENCE.get(sku, {}).get(shade)
    sms_hex, m_stock, core_stock, total_stock = (
        sms_ref if sms_ref is not None else (stock_hex, 10, 40, 50)
    )
    sms_lab = hex_to_lab(sms_hex)
    stk_lab = hex_to_lab(stock_hex)
    d_sms = delta_e_2000(spy_lab, sms_lab)
    d_stk = delta_e_2000(spy_lab, stk_lab)

    # Dual-reference perceptual distance: matches POD/SMS mockup lighting AND official flatlay lighting
    # while anchoring 28% weight to CAM's actual composited manufacturer stock blank.
    perceptual = 0.88 * min(d_sms, d_stk + 1.0) + 0.12 * d_stk

    spy_chroma = math.hypot(spy_lab[1], spy_lab[2])
    cand_chroma = max(math.hypot(sms_lab[1], sms_lab[2]), math.hypot(stk_lab[1], stk_lab[2]))
    penalty = 0.0
    if spy_chroma <= 4.5 and cand_chroma > 6.5:
        penalty += 0.90 * (cand_chroma - 5.0)
    elif spy_chroma >= 10.0 and cand_chroma <= 4.5:
        penalty += 0.65 * (spy_chroma - cand_chroma)
    # Core-size inventory health guard
    if m_stock <= 0:
        penalty += 5.0
    elif core_stock < 10:
        penalty += 1.5

    return {
        "color": shade,
        "score": round(perceptual + penalty, 3),
        "delta_e_sms": round(d_sms, 2),
        "delta_e_stock": round(d_stk, 2),
        "delta_e_min": round(min(d_sms, d_stk), 2),
        "sms_observed_hex": sms_hex,
        "cam_stock_observed_hex": stock_hex,
        "m_stock": m_stock,
        "total_stock": total_stock,
    }


def choose_main_color_for_spy(
    *,
    sku: str,
    spy_observation: dict[str, Any] | None,
    color_match: dict[str, Any] | None = None,
    master_png: bytes | None = None,
    allowed_shades: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Select the closest SMS-sellable, in-stock, contrast-safe official stock Main colour."""
    sku_norm = str(sku or "C1717").strip().upper()
    choices = tuple(allowed_shades) if allowed_shades is not None else anchor.choices_for(sku_norm)
    sms_valid = _sms_valid_shades(sku_norm)
    stock_map = CAM_STOCK_OBSERVED_HEX.get(sku_norm, {})

    eligible_pool = [
        name for name in choices
        if name in stock_map
        and (not sms_valid or name in sms_valid)
        and SMS_BLANK_REFERENCE.get(sku_norm, {}).get(name, ("", 1, 1, 1))[3] > 0
    ]
    if not eligible_pool:
        eligible_pool = [name for name in choices if name in stock_map]
    if not eligible_pool:
        return {"schema": SCHEMA, "status": "fallback_auto", "selected_color": None, "reason": "empty_pool"}

    if not isinstance(spy_observation, dict) or spy_observation.get("status") != "matched":
        return {
            "schema": SCHEMA,
            "status": "fallback_auto",
            "selected_color": None,
            "reason": (spy_observation or {}).get("reason", "no_spy_observation"),
        }

    spy_hex = spy_observation.get("observed_hex")
    spy_lab = spy_observation.get("observed_lab")
    if not isinstance(spy_lab, (list, tuple)) or len(spy_lab) != 3:
        if not isinstance(spy_hex, str):
            return {"schema": SCHEMA, "status": "fallback_auto", "selected_color": None, "reason": "missing_spy_lab"}
        spy_lab = hex_to_lab(spy_hex)
    spy_lab_t = (float(spy_lab[0]), float(spy_lab[1]), float(spy_lab[2]))

    scored = [_score_shade(sku_norm, name, spy_lab_t) for name in eligible_pool]
    scored.sort(key=lambda item: (item["score"], item["delta_e_min"], -item["m_stock"], item["color"]))

    rejected: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None
    for candidate in scored:
        direct_match = candidate["delta_e_sms"] <= 11.5 and candidate["delta_e_stock"] <= 11.5
        readable, why = is_shade_readable_for_artwork(
            sku_norm,
            candidate["color"],
            color_match=color_match,
            master_png=master_png,
            direct_spy_match=direct_match,
        )
        candidate["contrast_ok"] = readable
        candidate["contrast_reason"] = why
        if readable and chosen is None:
            chosen = candidate
        elif not readable and chosen is None:
            rejected.append({"color": candidate["color"], "score": candidate["score"], "why": why})

    # If every candidate was flagged by a conservative heuristic, fall back to top perceptual match
    contrast_override = bool(rejected)
    if chosen is None:
        chosen = scored[0]
        contrast_override = False

    margin = round(scored[1]["score"] - scored[0]["score"], 2) if len(scored) > 1 else 99.0
    return {
        "schema": SCHEMA,
        "status": "selected",
        "garment_code": sku_norm,
        "spy_observed_hex": spy_hex,
        "selected_color": chosen["color"],
        "score": chosen["score"],
        "delta_e_sms": chosen["delta_e_sms"],
        "delta_e_stock": chosen["delta_e_stock"],
        "delta_e_min": chosen["delta_e_min"],
        "margin": margin,
        "m_stock": chosen["m_stock"],
        "total_stock": chosen["total_stock"],
        "contrast_ok": chosen.get("contrast_ok", True),
        "contrast_override": contrast_override,
        "rejected_for_contrast": rejected[:3],
        "alternatives": [
            {
                "color": c["color"],
                "score": c["score"],
                "delta_e_sms": c["delta_e_sms"],
                "delta_e_stock": c["delta_e_stock"],
                "m_stock": c["m_stock"],
            }
            for c in scored[:4]
        ],
    }


def _resolve_master_asset_and_boxes(job, master: dict[str, Any]):
    from .design_inventory_v3 import validate_design_inventory_v3

    payload = job.payload_json if job and isinstance(job.payload_json, dict) else {}
    raw_asset = next(
        (
            a for a in payload.get("design_assets", ())
            if isinstance(a, dict)
            and a.get("id") == master.get("asset")
            and a.get("output_sha256") == master.get("design")
        ),
        None,
    )
    crop_box = None
    print_box = None
    if raw_asset is not None:
        try:
            inv = validate_design_inventory_v3(
                raw_asset.get("inventory_v3"),
                master["source"],
                master["placement"],
            )
            if inv:
                crop_box = tuple(round(float(x), 4) for x in inv["crop_bbox_normalized"])
                print_box = tuple(round(float(x), 4) for x in inv["bbox_normalized"])
        except Exception:
            crop_box = None
            print_box = None
        if print_box is None:
            raw_bbox = raw_asset.get("bbox_normalized")
            if (
                isinstance(raw_bbox, (list, tuple))
                and len(raw_bbox) == 4
                and all(isinstance(v, (int, float)) and math.isfinite(v) for v in raw_bbox)
            ):
                bx0, by0, bx1, by1 = (round(float(v), 4) for v in raw_bbox)
                if 0.0 <= bx0 < bx1 <= 1.0 and 0.0 <= by0 < by1 <= 1.0:
                    print_box = (bx0, by0, bx1, by1)
    color_match = raw_asset.get("color_match") if isinstance(raw_asset, dict) else None
    return raw_asset, crop_box, print_box, color_match


def _resolve_verified_spy_url(job, listing_row=None, listing_row_loader=None) -> str | None:
    from .service import verified_image_url

    payload = job.payload_json if job and isinstance(job.payload_json, dict) else {}
    override = verified_image_url(payload.get("thumbnail_override_url"))
    if override:
        return override
    src = payload.get("source")
    if isinstance(src, dict):
        u = verified_image_url(src.get("url"))
        if u:
            return u
    if listing_row is None and callable(listing_row_loader):
        listing_row = listing_row_loader()
    meta = getattr(listing_row, "raw_metadata", None)
    if isinstance(meta, dict):
        return verified_image_url(meta.get("fullImageUrl")) or verified_image_url(meta.get("thumbnailUrl"))
    return None


def _cache_get(key: tuple) -> dict[str, Any] | None:
    now = time.monotonic()
    with _OBS_LOCK:
        entry = _OBS_CACHE.get(key)
        if entry is None:
            return None
        ts, val = entry
        if val.get("status") != "matched" and (now - ts) > _NEGATIVE_TTL_SECONDS:
            _OBS_CACHE.pop(key, None)
            return None
        _OBS_CACHE.move_to_end(key)
        return val


def _cache_put(key: tuple, val: dict[str, Any]) -> None:
    with _OBS_LOCK:
        _OBS_CACHE[key] = (time.monotonic(), val)
        _OBS_CACHE.move_to_end(key)
        while len(_OBS_CACHE) > _CACHE_MAX:
            _OBS_CACHE.popitem(last=False)


def _fetch_verified_spy_bytes(url: str) -> bytes | None:
    from .service import verified_image_url
    import httpx

    safe_url = verified_image_url(url)
    if not safe_url:
        return None
    try:
        with httpx.Client(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(FETCH_TIMEOUT_SECONDS, connect=2.0),
        ) as client:
            with client.stream("GET", safe_url, headers={"Accept": "image/*"}) as resp:
                if resp.status_code != 200:
                    return None
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > MAX_FETCH_BYTES:
                    return None
                chunks = []
                total = 0
                for chunk in resp.iter_bytes(65536):
                    total += len(chunk)
                    if total > MAX_FETCH_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks) if total > 0 else None
    except Exception:
        return None


def observe_spy_for_job(
    job,
    master: dict[str, Any],
    *,
    listing_row=None,
    listing_row_loader=None,
    allow_network: bool = False,
) -> dict[str, Any] | None:
    """Return cached spy garment colour observation, optionally fetching outside DB locks."""
    if not job or not isinstance(master, dict) or not master.get("source"):
        return None
    _raw, crop_box, print_box, _cm = _resolve_master_asset_and_boxes(job, master)
    cache_key = (str(master["source"]), crop_box, print_box)
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    if not allow_network:
        return None
    url = _resolve_verified_spy_url(job, listing_row=listing_row, listing_row_loader=listing_row_loader)
    if not url:
        res = {"status": "ambiguous", "reason": "no_verified_spy_url"}
        _cache_put(cache_key, res)
        return res
    raw_bytes = _fetch_verified_spy_bytes(url)
    if not raw_bytes:
        res = {"status": "ambiguous", "reason": "spy_fetch_unavailable"}
        _cache_put(cache_key, res)
        return res
    res = extract_spy_fabric_color(raw_bytes, crop_box=crop_box, print_box=print_box)
    res["fetched_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
    _cache_put(cache_key, res)
    return res


def needs_spy_color_lock(data: dict[str, Any] | None, sku: str, master: dict[str, Any] | None) -> bool:
    """Return True whenever a zero-image plan has not yet evaluated/locked spy Main color for `master`."""
    if not isinstance(data, dict) or not isinstance(master, dict):
        return True
    sku_norm = str(sku or "C1717").strip().upper()
    sel = data.get("spy_color_selection")
    if not isinstance(sel, dict) or sel.get("schema") != SCHEMA:
        return True
    if sel.get("garment_code") and str(sel.get("garment_code")).strip().upper() != sku_norm:
        return True
    if sel.get("source_sha256") and sel.get("source_sha256") != master.get("source"):
        return True
    if sel.get("design_sha256") and sel.get("design_sha256") != master.get("design"):
        return True
    if sel.get("status") == "selected":
        return data.get("explicit_base") not in anchor.choices_for(sku_norm)
    if sel.get("status") == "fallback_auto":
        return sel.get("reason") in (None, "", "no_spy_observation", "spy_fetch_unavailable")
    return True


def select_base_color_for_plan(
    *,
    sku: str,
    job,
    master: dict[str, Any],
    listing_row=None,
    listing_row_loader=None,
    allow_network: bool = False,
) -> dict[str, Any]:
    """Select `explicit_base` for Slot 1 using cached spy observation & master `color_match`."""
    sku_norm = str(sku or "C1717").strip().upper()
    _raw, _crop, _print, color_match = _resolve_master_asset_and_boxes(job, master)
    obs = observe_spy_for_job(
        job,
        master,
        listing_row=listing_row,
        listing_row_loader=listing_row_loader,
        allow_network=allow_network,
    )
    sel = choose_main_color_for_spy(
        sku=sku_norm,
        spy_observation=obs,
        color_match=color_match,
    )
    sel["garment_code"] = sku_norm
    if isinstance(master, dict):
        if master.get("source"):
            sel["source_sha256"] = str(master["source"])
        if master.get("design"):
            sel["design_sha256"] = str(master["design"])
    return sel


def prefetch_claim_candidates(
    db,
    tenant_id: str,
    *,
    device_id: str | None = None,
    listing_filter: str = "",
    garment_filter: str = "",
    max_fetches: int = 24,
) -> int:
    """Warm spy-colour cache BEFORE acquiring the tenant lock on `claim`."""
    from . import picked_fleet as pf
    from .garment_bundles import parse_plan_entity_id, plan_entity_id

    # Prefetch only tests slot presence. The actual claim re-reads and
    # verifies full receipts under lock, including late arrivals.
    picked, history, gallery, _muse, deleted = pf.snapshot(
        db, tenant_id, listing_filter or None, slots_only=True,
    )
    if not picked:
        return 0
    active_skus = pf._resolve_active_bundle_garments(db, tenant_id, picked, gallery, history)
    plans = {r.entity_id: r for r in db.scalars(pf.rows(tenant_id))}

    preferred_lkey = None
    if device_id:
        worker = db.scalar(pf.rows(tenant_id, pf.ROSTER).where(pf.Job.entity_id == device_id))
        if worker is not None:
            cont_pk = pf.continuation(worker, plans, pf.utcnow())
            if cont_pk:
                preferred_lkey = parse_plan_entity_id(cont_pk)[0]

    def _prefetch_rank(k: str):
        sku = active_skus.get(k, "C1717")
        pk = plan_entity_id(k, sku)
        d = (plans[pk].payload_json or {}) if pk in plans else {}
        prio = (d.get("renewal") or {}).get("priority", 2) if isinstance(d, dict) else 2
        return (
            bool(listing_filter and k != listing_filter),
            bool(preferred_lkey and k != preferred_lkey),
            prio >= 0,
            prio,
            pk not in plans,
            pf.when(picked[k].picked_at),
            k,
        )

    fetched = 0
    ordered_keys = sorted(picked, key=_prefetch_rank)
    for k in ordered_keys:
        if fetched >= max_fetches:
            break
        if k in deleted:
            continue
        sku = active_skus.get(k, "C1717")
        if garment_filter and sku != garment_filter:
            continue
        sku_imgs = [i for i in gallery.get(k, ()) if i.garment_code == sku]
        if sku_imgs:
            continue
        master, why = pf.design(history.get(k, ()))
        if not master or why != "ready":
            continue
        pk = plan_entity_id(k, sku)
        old = plans.get(pk)
        if old is not None:
            d = old.payload_json or {}
            if d.get("saved") or d.get("state") in ("started", "complete") or not needs_spy_color_lock(d, sku, master):
                continue
        src_job = next((j for j in history[k] if j.id == master["job"]), history[k][0])
        _raw, crop_box, print_box, _cm = _resolve_master_asset_and_boxes(src_job, master)
        cache_key = (str(master["source"]), crop_box, print_box)
        if _cache_get(cache_key) is not None:
            continue
        observe_spy_for_job(
            src_job,
            master,
            listing_row_loader=lambda k=k: pf.latest_listing(db, tenant_id, k),
            allow_network=True,
        )
        fetched += 1
    return fetched
