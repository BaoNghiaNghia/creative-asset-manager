"""Auto Print Frame V2.1 continuous Front / Middle Chest print sizing & placement engine.

Implements bit-identical geometry and design classification to auto-print-frame-v2_1.mjs across
C1717, G180, G185, and G500 for all configured SMS garment sizes (100% default coverage,
verified shadow-free physical fabric calibration, and smooth ~10 mm Middle Chest placement lift),
while retaining 100% bit-exact backward compatibility for legacy V2 renderers
(C1717_STOCK_INK_6, GILDAN_STOCK_INK_2) when engine_version == "v2".
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from typing import Mapping

import numpy as np
from PIL import Image

from app.common.utils.ink_bounds import visible_ink_bounds

DEFAULT_COVERAGE: float = 1.00
LEGACY_V2_DEFAULT_COVERAGE: float = 0.95
MIN_COVERAGE: float = 0.70
MAX_COVERAGE: float = 1.00
G185_POCKET_BUFFER_MM: float = 15.0

DEFAULT_GARMENT_COVERAGE: dict[str, float] = {
    "C1717": 1.00,
    "G180": 1.00,
    "G185": 1.00,
    "G500": 1.00,
}

V2_LEGACY_RENDERER_IDS = frozenset({"C1717_STOCK_INK_6", "GILDAN_STOCK_INK_2"})
V2_1_RENDERER_IDS = frozenset({
    "C1717_STOCK_INK_7",
    "GILDAN_STOCK_INK_3",
    "GILDAN_STOCK_INK_4",
    "GILDAN_STOCK_INK_5",
    "GILDAN_STOCK_INK_6",
    "GILDAN_STOCK_INK_7",
})
G180_LEGACY_GILDAN_RENDERERS = frozenset({"GILDAN_STOCK_INK_1", "GILDAN_STOCK_INK_2", "GILDAN_STOCK_INK_3"})
G180_PRESERVED_GILDAN_SHADES = frozenset({"Heather Scarlet Red", "Heather Dark Navy"})

G180_V6_TOP_MIN_MM: float = 82.55
G180_V6_CENTER_TARGET_MM: float = 133.35
G180_V6_MAX_WIDTH_MM: dict[str, float] = {
    "XS": 311.7,
    "S": 346.4,
    "M": 381.0,
    "L": 381.0,
    "XL": 381.0,
    "2XL": 381.0,
    "3XL": 381.0,
    "4XL": 381.0,
    "5XL": 381.0,
}

# Front Main only. The reference is the lower collar seam, not the canvas top.
# Size M: 12 in zone less 1/4 in per side. Preserve smaller XS/S bounds.
G180_V7_TOP_MM = (3.25 + 1.0) * 25.4
G180_V7_HEIGHT_MM = (14.0 - 1.0) * 25.4
G180_V5_CALIBRATION: dict[str, tuple[int, int, int, int, int]] = {
    "Sand": (984, 336, 942, 395, 1650),
    "White": (984, 338, 941, 395, 1650),
    "Navy": (984, 338, 941, 395, 1650),
    "Light Pink": (984, 338, 941, 395, 1650),
    "Light Blue": (984, 338, 941, 395, 1650),
    "Maroon": (984, 338, 941, 395, 1650),
    "Royal": (984, 338, 941, 395, 1650),
    "Red": (984, 338, 941, 395, 1650),
    "Black": (985, 338, 941, 395, 1650),
    "Forest Green": (985, 338, 941, 395, 1650),
    "Dark Chocolate": (985, 338, 941, 395, 1650),
    "Military Green": (984, 337, 940, 395, 1650),
    "Sport Gray": (996, 320, 901, 380, 1650),
    "Dark Heather": (995, 333, 845, 390, 1625),
    "Heather Dark Green": (995, 355, 885, 415, 1625),
    "Ash": (1000, 290, 904, 360, 1545),
}

FLASHPOD_SPECS: dict[str, dict[str, float | int]] = {
    "C1717": {"platen_width_mm": 381.0, "platen_height_mm": 431.8, "ratio_num": 17, "ratio_den": 15, "canvas_w": 4500, "canvas_h": 5100},
    "G500": {"platen_width_mm": 381.0, "platen_height_mm": 431.8, "ratio_num": 17, "ratio_den": 15, "canvas_w": 4500, "canvas_h": 5100},
    "G180": {"platen_width_mm": 381.0, "platen_height_mm": 355.6, "ratio_num": 14, "ratio_den": 15, "canvas_w": 4500, "canvas_h": 4200},
    "G185": {"platen_width_mm": 381.0, "platen_height_mm": 304.8, "ratio_num": 12, "ratio_den": 15, "canvas_w": 4500, "canvas_h": 3600},
}

SMS_MAX_WIDTH_MM: dict[str, dict[str, float]] = {
    "C1717": {"S": 254.0, "M": 279.4, "L": 304.8, "XL": 330.2, "2XL": 355.6, "3XL": 381.0, "4XL": 381.0},
    "G180": {"XS": 254.0, "S": 279.4, "M": 304.8, "L": 330.2, "XL": 355.6, "2XL": 381.0, "3XL": 381.0, "4XL": 381.0, "5XL": 381.0},
    "G185": {"XS": 254.0, "S": 279.4, "M": 304.8, "L": 330.2, "XL": 355.6, "2XL": 381.0, "3XL": 381.0, "4XL": 381.0, "5XL": 381.0},
    "G500": {"XS": 254.0, "S": 254.0, "M": 279.4, "L": 304.8, "XL": 330.2, "2XL": 355.6, "3XL": 381.0, "4XL": 381.0, "5XL": 381.0},
}

G180_V7_MAX_WIDTH_MM = {
    size: min(width, 304.8) - 12.7 for size, width in SMS_MAX_WIDTH_MM["G180"].items()
}

GARMENT_BODY_WIDTH_MM: dict[str, dict[str, float]] = {
    "C1717": {"S": 469.9, "M": 514.35, "L": 558.8, "XL": 609.6, "2XL": 660.4, "3XL": 711.2, "4XL": 762.0},
    "G180": {"XS": 457.2, "S": 508.0, "M": 558.8, "L": 609.6, "XL": 660.4, "2XL": 711.2, "3XL": 762.0, "4XL": 812.8, "5XL": 863.6},
    "G185": {"XS": 457.2, "S": 508.0, "M": 558.8, "L": 609.6, "XL": 660.4, "2XL": 711.2, "3XL": 762.0, "4XL": 812.8, "5XL": 863.6},
    "G500": {"XS": 406.4, "S": 457.2, "M": 508.0, "L": 558.8, "XL": 609.6, "2XL": 660.4, "3XL": 711.2, "4XL": 762.0, "5XL": 812.8},
}

G180_HIGH_COLLAR = frozenset({"White", "Light Pink", "Light Blue"})
G185_TEMPLATE_A_RIGHT = frozenset({"Sand", "Light Pink", "Light Blue"})


@dataclass(frozen=True)
class DesignAnalysisV2:
    canvas_width: int
    canvas_height: int
    rect: tuple[int, int, int, int]
    ink_width: int
    ink_height: int
    aspect_ratio: float
    fill_permille: int
    internal_void_permille: int
    canvas_width_share_permille: int
    canvas_height_share_permille: int
    canvas_area_share_permille: int
    band_count: int
    inter_band_gap_permille: int
    centered_on_canvas: bool
    is_flashpod_canvas: bool
    flash_offset_chest_box: bool


@dataclass(frozen=True)
class StockCalibrationV2:
    sku: str
    shade: str
    body_width_px: int
    body_width_mm: float
    center_x: int
    collar_bottom_y: int
    neck_rows: int
    max_safe_bottom_y: int
    pocket_seam_y: int | None
    drawstring_tip_y: int | None
    min_collar_gap_mm: float
    max_collar_gap_mm: float
    chest_x: tuple[int, int]
    chest_y: int


@dataclass(frozen=True)
class SelectedPrintFrameV2:
    version: int
    sku: str
    size: str
    shade: str
    kind: str
    design_class: str
    coverage: float
    coverage_bp: int
    ink_width_px: int
    ink_height_px: int
    rect: tuple[int, int, int, int]
    aspect_ratio: float
    body_width_mm: float
    sms_max_width_mm: float
    flash_platen_width_mm: float
    flash_platen_height_mm: float
    flash_ref_height_mm: float
    available_height_mm: float
    frame_width_01mm: int
    frame_height_01mm: int
    drop_01mm: int
    collar_gap_mm: float
    pocket_gap_mm: float | None
    fit_width_mm: float
    fit_height_mm: float
    body_ratio: float
    limit_reason: str
    quality_warning: str | None
    slender_strip: bool
    flash_offset_chest_box: bool
    mockup_box_m: tuple[int, int, int, int]
    analysis: DesignAnalysisV2
    engine_version: str = "v2.1"
    effective_coverage: float = 1.0
    effective_coverage_bp: int = 10000
    body_width_px_m: int = 1024


def resolve_frame_engine(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    raw = str(source.get("CAM_PRINT_FRAME_ENGINE", "v2.1") or "v2.1").strip().lower()
    if raw == "v1":
        return "v1"
    if raw in ("v2", "v2.0"):
        return "v2"
    return "v2.1"


def engine_version_for_renderer(renderer: str | None, fallback: str = "v2.1") -> str:
    if renderer in V2_LEGACY_RENDERER_IDS:
        return "v2"
    if renderer in V2_1_RENDERER_IDS:
        return "v2.1"
    return "v2" if fallback == "v2" else "v2.1"


def resolve_coverage(
    sku: str,
    *,
    coverage: float | None = None,
    coverage_bp: int | None = None,
    engine_version: str = "v2.1",
    env: Mapping[str, str] | None = None,
) -> float:
    if coverage is not None and math.isfinite(coverage):
        return max(MIN_COVERAGE, min(MAX_COVERAGE, float(coverage)))
    if coverage_bp is not None:
        return max(MIN_COVERAGE, min(MAX_COVERAGE, float(coverage_bp) / 10000.0))
    source = os.environ if env is None else env
    for key in (f"CAM_PRINT_FRAME_COVERAGE_{sku}", "CAM_PRINT_FRAME_COVERAGE"):
        raw = source.get(key)
        if raw is not None and str(raw).strip() != "":
            try:
                parsed = float(raw)
                if math.isfinite(parsed):
                    norm = parsed / 100.0 if parsed > 1.5 else parsed
                    return max(MIN_COVERAGE, min(MAX_COVERAGE, norm))
            except ValueError:
                pass
    if engine_version == "v2":
        return LEGACY_V2_DEFAULT_COVERAGE
    return DEFAULT_GARMENT_COVERAGE.get(sku, DEFAULT_COVERAGE)


def is_g180_v6_mode(
    sku: str,
    shade: str = "",
    *,
    engine_version: str = "v2.1",
    renderer: str | None = None,
) -> bool:
    return (
        str(sku or "").strip().upper() == "G180"
        and engine_version != "v2"
        and renderer == "GILDAN_STOCK_INK_6"
    )


def stock_calibration_v2(
    sku: str,
    shade: str = "",
    *,
    engine_version: str = "v2.1",
    renderer: str | None = None,
) -> StockCalibrationV2:
    code = str(sku or "").strip().upper()
    legacy_v2 = engine_version == "v2"
    if code == "C1717":
        if shade == "Ivory":
            return StockCalibrationV2(
                "C1717",
                shade,
                1091 if legacy_v2 else 1082,
                514.35,
                999 if legacy_v2 else 998,
                379,
                400,
                1650,
                None,
                None,
                62.0 if legacy_v2 else 63.8,
                88.0 if legacy_v2 else 72.0,
                (1260, 740),
                573,
            )
        return StockCalibrationV2(
            "C1717",
            shade,
            1057 if legacy_v2 else 1024,
            514.35,
            1000 if legacy_v2 else 1002,
            360,
            400,
            1650,
            None,
            None,
            62.0 if legacy_v2 else 63.8,
            88.0 if legacy_v2 else 72.0,
            (1260, 740),
            554,
        )
    if code == "G500":
        return StockCalibrationV2(
            "G500",
            shade,
            926,
            508.0,
            1000,
            448,
            470,
            1650,
            None,
            None,
            60.0,
            86.0 if legacy_v2 else 68.0,
            (1200, 800),
            588,
        )
    if code == "G180":
        if renderer == "GILDAN_STOCK_INK_7" or (not renderer and not legacy_v2):
            if legacy_v2 or (renderer and not shade):
                raise ValueError("unverified_g180_shade")
            # Two original Gildan photos have different seams from the S&S blanks.
            if shade in G180_PRESERVED_GILDAN_SHADES:
                cx, cy, bw, neck_rows, max_bottom = 1001, 495, 902, 480, 1650
            elif (shade or "White") in G180_V5_CALIBRATION:
                cx, cy, bw, neck_rows, max_bottom = G180_V5_CALIBRATION[shade or "White"]
            else:
                raise ValueError("unverified_g180_shade")
            return StockCalibrationV2(
                code, shade, bw, 558.8, cx, cy, neck_rows, max_bottom, None, None,
                G180_V7_TOP_MM, G180_V7_TOP_MM, (cx + 195, cx - 195), cy + 128,
            )
        if renderer == "GILDAN_STOCK_INK_6":
            if legacy_v2 or shade not in G180_V5_CALIBRATION:
                raise ValueError("unverified_g180_shade")
            cx, cy, bw, neck_rows, max_bottom = G180_V5_CALIBRATION[shade]
            dx = cx - 1000
            return StockCalibrationV2(
                "G180",
                shade,
                bw,
                558.8,
                cx,
                cy,
                neck_rows,
                max_bottom,
                None,
                None,
                G180_V6_TOP_MIN_MM,
                G180_V6_CENTER_TARGET_MM,
                (1195 + dx, 805 + dx),
                cy + 128,
            )
        if renderer == "GILDAN_STOCK_INK_5":
            if legacy_v2 or shade not in G180_V5_CALIBRATION:
                raise ValueError("unverified_g180_shade")
            cx, cy, bw, neck_rows, max_bottom = G180_V5_CALIBRATION[shade]
            dx = cx - 1000
            return StockCalibrationV2(
                "G180",
                shade,
                bw,
                558.8,
                cx,
                cy,
                neck_rows,
                max_bottom,
                None,
                None,
                62.0,
                70.0,
                (1195 + dx, 805 + dx),
                cy + 128,
            )
        if legacy_v2 or renderer in G180_LEGACY_GILDAN_RENDERERS or shade in G180_PRESERVED_GILDAN_SHADES:
            high = shade in G180_HIGH_COLLAR
            return StockCalibrationV2(
                "G180",
                shade,
                902,
                558.8,
                1001,
                445 if high else 495,
                480,
                1650,
                None,
                None,
                62.0,
                88.0 if legacy_v2 else 70.0,
                (1195, 805),
                573 if high else 621,
            )
        if renderer == "GILDAN_STOCK_INK_4":
            if shade == "Ash":
                return StockCalibrationV2("G180", shade, 904, 558.8, 1000, 290, 360, 1545, None, None, 62.0, 70.0, (1195, 805), 418)
            if shade == "Sport Gray":
                return StockCalibrationV2("G180", shade, 910, 558.8, 995, 330, 390, 1650, None, None, 62.0, 70.0, (1190, 800), 458)
            if shade == "Dark Heather":
                return StockCalibrationV2("G180", shade, 880, 558.8, 995, 336, 395, 1625, None, None, 62.0, 70.0, (1190, 800), 464)
            if shade == "Heather Dark Green":
                return StockCalibrationV2("G180", shade, 896, 558.8, 996, 372, 430, 1625, None, None, 62.0, 70.0, (1191, 801), 500)
            if shade != "" and shade not in G180_V5_CALIBRATION:
                raise ValueError("unverified_g180_shade")
            return StockCalibrationV2("G180", shade, 908, 558.8, 1000, 316, 380, 1650, None, None, 62.0, 70.0, (1195, 805), 444)
        if shade == "":
            cx, cy, bw, neck_rows, max_bottom = G180_V5_CALIBRATION["White"]
        elif shade in G180_V5_CALIBRATION:
            cx, cy, bw, neck_rows, max_bottom = G180_V5_CALIBRATION[shade]
        else:
            raise ValueError("unverified_g180_shade")
        dx = cx - 1000
        return StockCalibrationV2(
            "G180",
            shade,
            bw,
            558.8,
            cx,
            cy,
            neck_rows,
            max_bottom,
            None,
            None,
            G180_V6_TOP_MIN_MM,
            G180_V6_CENTER_TARGET_MM,
            (1195 + dx, 805 + dx),
            cy + 128,
        )
    if code == "G185":
        max_gap = 78.0 if legacy_v2 else 60.0
        if shade in G185_TEMPLATE_A_RIGHT:
            return StockCalibrationV2("G185", shade, 900, 558.8, 1018, 716, 730, 1393, 1418, 1005, 52.0, max_gap, (1213, 823), 838)
        if shade == "White":
            return StockCalibrationV2("G185", shade, 900, 558.8, 1006, 716, 730, 1389, 1414, 1005, 52.0, max_gap, (1201, 811), 838)
        cx = 1003 if shade == "Black" else (1000 if shade == "Cardinal Red" else 986)
        dx = cx - 1000
        return StockCalibrationV2("G185", shade, 885, 558.8, cx, 762, 730, 1382, 1408, 1050, 52.0, max_gap, (1195 + dx, 805 + dx), 852)
    raise ValueError("unknown_frame_sku")


def is_flashpod_print_canvas(canvas_w: int, canvas_h: int) -> bool:
    return canvas_w == 4500 and canvas_h in (5100, 4200, 3600)


def analyze_design_bounds(
    rect: tuple[int, int, int, int],
    *,
    canvas_width: int | None = None,
    canvas_height: int | None = None,
    fill_permille: int = 550,
    band_count: int = 1,
    inter_band_gap_permille: int = 0,
) -> DesignAnalysisV2:
    left, top, ink_w, ink_h = rect
    if not (type(ink_w) is int and type(ink_h) is int and 2 <= ink_w <= 8192 and 2 <= ink_h <= 8192):
        raise ValueError("invalid_ink_dimensions")
    cw = canvas_width if (isinstance(canvas_width, int) and canvas_width >= ink_w) else ink_w
    ch = canvas_height if (isinstance(canvas_height, int) and canvas_height >= ink_h) else ink_h
    flash_canvas = is_flashpod_print_canvas(cw, ch)
    w_share = (ink_w * 1000) // cw
    h_share = (ink_h * 1000) // ch
    centered = abs((left + ink_w / 2.0) - cw / 2.0) * 100.0 <= cw * 12.0
    flash_offset = flash_canvas and w_share <= 320 and h_share <= 320 and not centered
    return DesignAnalysisV2(
        cw, ch, (int(left), int(top), int(ink_w), int(ink_h)), int(ink_w), int(ink_h), ink_w / ink_h,
        int(fill_permille), 1000 - int(fill_permille), w_share, h_share, (ink_w * ink_h * 1000) // (cw * ch),
        int(band_count), int(inter_band_gap_permille), centered, flash_canvas, flash_offset,
    )


def analyze_design_rgba(rgba: np.ndarray | Image.Image) -> DesignAnalysisV2:
    arr = np.asarray(rgba.convert("RGBA")) if isinstance(rgba, Image.Image) else np.asarray(rgba)
    if arr.ndim != 3 or arr.shape[2] != 4:
        raise ValueError("invalid_design_input")
    ch, cw = int(arr.shape[0]), int(arr.shape[1])
    if cw < 2 or ch < 2 or cw > 8192 or ch > 8192 or cw * ch > 25_000_000:
        raise ValueError("ink_size")
    alpha = arr[:, :, 3]
    if int(alpha.min()) != 0 or int(alpha.max()) == 0:
        raise ValueError("no_transparent_ink")
    bounds = visible_ink_bounds(Image.fromarray(alpha, mode="L"))
    if not bounds:
        raise ValueError("no_transparent_ink")
    left, top, right, bottom = (int(v) for v in bounds)
    w, h = right - left, bottom - top
    if w < 2 or h < 2:
        raise ValueError("no_transparent_ink")

    sub = alpha[top:bottom, left:right]
    peak = int(sub.max())
    active_floor = max(24, (peak + 7) // 8)
    row_active = (sub >= active_floor).sum(axis=1, dtype=np.int64)
    active_pixels = int(row_active.sum())
    min_row_ink = max(1, (w * 2 + 99) // 100)
    merge_gap = max(3, h // 45)
    min_band_h = max(3, h // 40)

    raw_bands: list[list[int]] = []
    in_band, band_start = False, 0
    for ry in range(h):
        occ = int(row_active[ry]) >= min_row_ink
        if occ and not in_band:
            in_band, band_start = True, ry
        elif not occ and in_band:
            in_band = False
            raw_bands.append([band_start, ry])
    if in_band:
        raw_bands.append([band_start, h])

    merged: list[list[int]] = []
    for seg in raw_bands:
        if merged and seg[0] - merged[-1][1] <= merge_gap:
            merged[-1][1] = seg[1]
        else:
            merged.append([seg[0], seg[1]])
    bands = [seg for seg in merged if seg[1] - seg[0] >= min_band_h]
    gap_rows = sum(bands[i][0] - bands[i - 1][1] for i in range(1, len(bands)))

    fill_permille = (active_pixels * 1000) // (w * h)
    w_share, h_share = (w * 1000) // cw, (h * 1000) // ch
    flash_canvas = is_flashpod_print_canvas(cw, ch)
    centered = abs((left + w / 2.0) - cw / 2.0) * 100.0 <= cw * 12.0
    flash_offset = flash_canvas and w_share <= 320 and h_share <= 320 and not centered
    return DesignAnalysisV2(
        cw, ch, (left, top, w, h), w, h, w / h, fill_permille, 1000 - fill_permille,
        w_share, h_share, (w * h * 1000) // (cw * ch), max(1, len(bands)), (gap_rows * 1000) // h,
        centered, flash_canvas, flash_offset,
    )


def classify_design_v2(
    analysis: DesignAnalysisV2,
    *,
    confirmed_placement: str = "",
    spy_torso_ratio: float | None = None,
    approved_print_file: bool = False,
    preserve_approved_margins: bool = True,
) -> str:
    confirmed = str(confirmed_placement or "").strip().lower()
    if confirmed == "small_logo":
        return "small_logo"
    if spy_torso_ratio is not None and math.isfinite(spy_torso_ratio) and 0 < spy_torso_ratio <= 0.26:
        return "small_logo"
    preserve_app = approved_print_file or (analysis.is_flashpod_canvas and preserve_approved_margins)
    if (
        preserve_app and not analysis.flash_offset_chest_box and analysis.centered_on_canvas
        and analysis.canvas_width_share_permille <= 300 and analysis.canvas_height_share_permille <= 280
    ):
        return "small_logo"
    if confirmed in ("full_front_portrait", "full_front_square", "full_front_landscape", "middle_chest", "wide_typography", "ultra_wide_typography"):
        return confirmed
    r = analysis.aspect_ratio
    if r < 0.92:
        return "full_front_portrait"
    if r <= 1.15:
        return "full_front_square"
    if r < 1.75:
        return "full_front_landscape"
    if r < 2.40:
        if (spy_torso_ratio is not None and spy_torso_ratio >= 0.48) or (analysis.band_count >= 3 and analysis.fill_permille >= 260):
            return "full_front_landscape"
        return "middle_chest"
    if r < 3.60:
        return "wide_typography"
    return "ultra_wide_typography"


def smooth_collar_gap_mm(
    cal: StockCalibrationV2,
    analysis: DesignAnalysisV2,
    design_class: str,
    *,
    approved_print_file: bool = False,
    preserve_approved_margins: bool = True,
) -> float:
    min_gap, max_gap = cal.min_collar_gap_mm, cal.max_collar_gap_mm
    preserve_app = (approved_print_file or (analysis.is_flashpod_canvas and preserve_approved_margins)) and not analysis.flash_offset_chest_box
    if design_class == "small_logo":
        if preserve_app and analysis.canvas_height > analysis.ink_height:
            return min_gap + min(48.0, max(0.0, (analysis.rect[1] / analysis.canvas_height) * 110.0))
        return min_gap + 14.0
    if preserve_app and analysis.canvas_height > analysis.ink_height:
        top_share = analysis.rect[1] / analysis.canvas_height
        if 0.04 <= top_share <= 0.35:
            flash = FLASHPOD_SPECS[cal.sku]
            ref_h = min(float(flash["platen_height_mm"]), (SMS_MAX_WIDTH_MM[cal.sku]["M"] * int(flash["ratio_num"])) / int(flash["ratio_den"]))
            return min_gap + min(60.0, top_share * ref_h * 0.45)
    t = max(0.0, min(1.0, (analysis.aspect_ratio - 1.20) / 2.40))
    return min_gap + (max_gap - min_gap) * (t * t * (3.0 - 2.0 * t))


def choose_print_frame_v2(
    sku: str,
    placement: str,
    design: DesignAnalysisV2 | np.ndarray | Image.Image | tuple[int, int, int, int] | int,
    ink_h: int | None = None,
    *,
    size: str = "M",
    shade: str = "",
    coverage: float | None = None,
    coverage_bp: int | None = None,
    engine_version: str = "v2.1",
    renderer: str | None = None,
    confirmed_placement: str = "",
    spy_torso_ratio: float | None = None,
    approved_print_file: bool = False,
    preserve_approved_margins: bool = True,
    enforce_source_resolution: bool = True,
    max_source_pixel_scale: float = 1.0,
) -> SelectedPrintFrameV2 | None:
    if placement != "front":
        return None
    code = str(sku or "").strip().upper()
    if code not in SMS_MAX_WIDTH_MM:
        raise ValueError("unknown_frame_sku")
    sz = str(size or "M").strip().upper()
    if sz not in SMS_MAX_WIDTH_MM[code]:
        raise ValueError("unsupported_garment_size")
    eng = "v2" if engine_version == "v2" else "v2.1"

    if isinstance(design, DesignAnalysisV2):
        analysis = design
    elif type(design) is int:
        if ink_h is None:
            raise ValueError("invalid_ink_dimensions")
        analysis = analyze_design_bounds((0, 0, design, ink_h))
    elif isinstance(design, tuple) and len(design) == 4:
        analysis = analyze_design_bounds(design)
    else:
        analysis = analyze_design_rgba(design)

    g180_v6 = is_g180_v6_mode(code, shade, engine_version=eng, renderer=renderer)
    g180_v7 = code == "G180" and eng == "v2.1" and renderer in (None, "", "GILDAN_STOCK_INK_7")
    max_width_map = G180_V6_MAX_WIDTH_MM if g180_v6 else SMS_MAX_WIDTH_MM[code]
    if g180_v7:
        max_width_map = G180_V7_MAX_WIDTH_MM
    cov = resolve_coverage(code, coverage=coverage, coverage_bp=coverage_bp, engine_version=eng)
    sms_max_w = max_width_map[sz]
    body_w_mm = GARMENT_BODY_WIDTH_MM[code][sz]
    flash = FLASHPOD_SPECS[code]
    platen_w, platen_h = float(flash["platen_width_mm"]), float(flash["platen_height_mm"])
    cal = stock_calibration_v2(code, shade, engine_version=eng, renderer=renderer)
    px_per_mm_m = cal.body_width_px / cal.body_width_mm
    size_ratio_to_m = sms_max_w / max_width_map["M"]

    design_class = classify_design_v2(
        analysis, confirmed_placement=confirmed_placement, spy_torso_ratio=spy_torso_ratio,
        approved_print_file=approved_print_file, preserve_approved_margins=preserve_approved_margins,
    )
    if g180_v6:
        zone_top_y_m = max(cal.neck_rows, cal.collar_bottom_y + math.floor(G180_V6_TOP_MIN_MM * px_per_mm_m + 0.5))
        cloth_safe_mm = ((cal.max_safe_bottom_y - zone_top_y_m) / px_per_mm_m) * size_ratio_to_m
        collar_gap_mm_m = G180_V6_TOP_MIN_MM
        y0_m = zone_top_y_m
    else:
        collar_gap_mm_m = G180_V7_TOP_MM if g180_v7 else smooth_collar_gap_mm(
            cal, analysis, design_class, approved_print_file=approved_print_file, preserve_approved_margins=preserve_approved_margins,
        )
        y0_m = max(cal.neck_rows, cal.collar_bottom_y + math.floor(collar_gap_mm_m * px_per_mm_m + 0.5))
        cloth_safe_mm = ((cal.max_safe_bottom_y - y0_m) / px_per_mm_m) * size_ratio_to_m
    w_px, h_px = analysis.ink_width, analysis.ink_height

    target_w_mm = min(sms_max_w * cov, platen_w)
    flash_ref_h_mm = min(platen_h, (sms_max_w * int(flash["ratio_num"])) / int(flash["ratio_den"]))
    if g180_v7:
        flash_ref_h_mm = min(platen_h, G180_V7_HEIGHT_MM * size_ratio_to_m)
    flash_cap_h_mm = (flash_ref_h_mm * cov) if eng == "v2" else flash_ref_h_mm
    avail_h_mm = min(cloth_safe_mm, flash_cap_h_mm)

    if design_class == "small_logo":
        preserve_app = (approved_print_file or (analysis.is_flashpod_canvas and preserve_approved_margins)) and not analysis.flash_offset_chest_box
        if spy_torso_ratio is not None and math.isfinite(spy_torso_ratio) and 0 < spy_torso_ratio <= 0.26:
            logo_target_w = max(65.0, min(120.0 * size_ratio_to_m, body_w_mm * spy_torso_ratio))
        elif preserve_app and analysis.canvas_width > w_px:
            logo_target_w = max(70.0, min(114.3 * size_ratio_to_m, sms_max_w * (w_px / analysis.canvas_width)))
        else:
            logo_target_w = 101.6 * size_ratio_to_m
        logo_scale = min(logo_target_w / w_px, (101.6 * size_ratio_to_m) / h_px)
        eff_w_mm, eff_h_mm, limit_reason = w_px * logo_scale, h_px * logo_scale, "small_logo_intent"
    else:
        if target_w_mm * h_px <= avail_h_mm * w_px:
            eff_w_mm, eff_h_mm = target_w_mm, (target_w_mm * h_px) / w_px
            limit_reason = "flashpod_width_cap" if sms_max_w * cov > platen_w else "width_coverage_cap"
        else:
            eff_h_mm, eff_w_mm = avail_h_mm, (avail_h_mm * w_px) / h_px
            limit_reason = ("hoodie_pocket_safe_area" if code == "G185" else "garment_safe_height") if cloth_safe_mm < flash_cap_h_mm else "flashpod_height_cap"
        preserve_app = (approved_print_file or (analysis.is_flashpod_canvas and preserve_approved_margins)) and not analysis.flash_offset_chest_box and analysis.canvas_width > w_px
        if preserve_app:
            platen_w_share = w_px / analysis.canvas_width
            if platen_w_share < cov:
                approved_w = min(sms_max_w * platen_w_share, platen_w)
                if approved_w < eff_w_mm:
                    eff_w_mm, eff_h_mm, limit_reason = approved_w, (approved_w * h_px) / w_px, "approved_file_margin"

    max_px_scale = max_source_pixel_scale if (max_source_pixel_scale and max_source_pixel_scale > 0) else 1.0
    ideal_scale_m = (cal.body_width_px * (eff_w_mm / size_ratio_to_m)) / (cal.body_width_mm * w_px)
    pixel_scale_m = ideal_scale_m
    quality_warning: str | None = None
    if enforce_source_resolution and ideal_scale_m > max_px_scale:
        pixel_scale_m = max_px_scale
        eff_w_mm = ((w_px * pixel_scale_m) / px_per_mm_m) * size_ratio_to_m
        eff_h_mm = ((h_px * pixel_scale_m) / px_per_mm_m) * size_ratio_to_m
        limit_reason, quality_warning = "source_resolution", "low_source_resolution"

    if g180_v6:
        preserve_app_gap = (
            (approved_print_file or (analysis.is_flashpod_canvas and preserve_approved_margins))
            and not analysis.flash_offset_chest_box
        )
        if design_class == "small_logo" and preserve_app_gap and analysis.canvas_height > analysis.ink_height:
            collar_gap_mm_m = G180_V6_TOP_MIN_MM + min(48.0, max(0.0, (analysis.rect[1] / analysis.canvas_height) * 110.0))
        elif (
            design_class != "small_logo"
            and preserve_app_gap
            and analysis.canvas_height > analysis.ink_height
            and 0.04 <= (analysis.rect[1] / analysis.canvas_height) <= 0.35
        ):
            top_share = analysis.rect[1] / analysis.canvas_height
            collar_gap_mm_m = G180_V6_TOP_MIN_MM + min(60.0, top_share * flash_ref_h_mm * 0.45)
        else:
            eff_h_mm_m = eff_h_mm / size_ratio_to_m
            collar_gap_mm_m = max(G180_V6_TOP_MIN_MM, G180_V6_CENTER_TARGET_MM - eff_h_mm_m / 2.0)
        y0_m = max(cal.neck_rows, cal.collar_bottom_y + math.floor(collar_gap_mm_m * px_per_mm_m + 0.5))
    collar_gap_mm = collar_gap_mm_m if g180_v7 else collar_gap_mm_m * (body_w_mm / cal.body_width_mm)

    W, H = math.floor(w_px * pixel_scale_m + 0.5), math.floor(h_px * pixel_scale_m + 0.5)
    y0 = max(cal.neck_rows, cal.max_safe_bottom_y - H) if y0_m + H > cal.max_safe_bottom_y else y0_m
    x0 = math.floor(cal.center_x - W / 2.0 + 0.5)
    pocket_gap_mm = ((cal.pocket_seam_y - (y0 + H)) / px_per_mm_m) if cal.pocket_seam_y is not None else None
    eff_cov = eff_w_mm / sms_max_w
    zone_kind = "middle_chest" if design_class in ("middle_chest", "wide_typography", "ultra_wide_typography") else "front"

    return SelectedPrintFrameV2(
        2, code, sz, shade, zone_kind, design_class, cov, math.floor(cov * 10000 + 0.5), w_px, h_px, analysis.rect,
        analysis.aspect_ratio, body_w_mm, sms_max_w, platen_w, platen_h, flash_ref_h_mm, avail_h_mm,
        math.floor(target_w_mm * 100 + 0.5), math.floor(avail_h_mm * 100 + 0.5), math.floor(collar_gap_mm * 100 + 0.5), collar_gap_mm, pocket_gap_mm,
        eff_w_mm, eff_h_mm, eff_w_mm / body_w_mm, limit_reason, quality_warning,
        design_class == "ultra_wide_typography", analysis.flash_offset_chest_box, (x0, y0, W, H), analysis,
        eng, eff_cov, math.floor(eff_cov * 10000 + 0.5), cal.body_width_px,
    )
