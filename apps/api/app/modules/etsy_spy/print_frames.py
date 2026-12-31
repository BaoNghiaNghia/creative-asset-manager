"""SMS Printing 2D Front vs. Middle Chest frame presets and automatic design selector.

Calibrated across all 4 commercial CAM garments (C1717, G180, G185, G500) and all
configured SMS sizes (XS..5XL; S..4XL for C1717). G185 Front incorporates the 15 mm
kangaroo-pocket buffer above pocket row y=383 px on the 500x625 SMS reference.
"""
from __future__ import annotations

from dataclasses import dataclass

PANEL_WIDTH_M_01MM: dict[str, int] = {
    "C1717": 51435,
    "G180": 55880,
    "G185": 55880,
    "G500": 50800,
}

SIZE_M_FRAMES_01MM: dict[str, dict[str, tuple[int, int, int]]] = {
    "C1717": {"front": (22572, 25180, 1242), "middle_chest": (24867, 12958, 3210)},
    "G180": {"front": (29146, 25942, 1937), "middle_chest": (29671, 12514, 3021)},
    "G185": {"front": (25327, 19902, 2493), "middle_chest": (29132, 8609, 2384)},
    "G500": {"front": (25838, 28272, 515), "middle_chest": (21421, 9276, 1965)},
}

SMS_PRESETS_MM: dict[str, dict[str, tuple[float, tuple[float, float, float], tuple[float, float, float]]]] = {
    "C1717": {
        "S": (254.0, (205.2038, 228.9104, 11.2889), (226.0600, 117.7996, 29.1818)),
        "M": (279.4, (225.7242, 251.8015, 12.4178), (248.6660, 129.5795, 32.1000)),
        "L": (304.8, (246.2445, 274.6925, 13.5467), (271.2720, 141.3595, 35.0181)),
        "XL": (330.2, (266.7649, 297.5836, 14.6756), (293.8780, 153.1394, 37.9363)),
        "2XL": (355.6, (287.2853, 320.4746, 15.8044), (316.4840, 164.9194, 40.8545)),
        "3XL": (381.0, (307.8057, 343.3657, 16.9333), (339.0900, 176.6993, 43.7727)),
        "4XL": (381.0, (307.8057, 343.3657, 16.9333), (339.0900, 176.6993, 43.7727)),
    },
    "G180": {
        "XS": (254.0, (242.8804, 216.1822, 16.1431), (247.2549, 104.2811, 25.1742)),
        "S": (279.4, (267.1685, 237.8004, 17.7574), (271.9804, 114.7092, 27.6916)),
        "M": (304.8, (291.4565, 259.4187, 19.3717), (296.7059, 125.1373, 30.2091)),
        "L": (330.2, (315.7446, 281.0369, 20.9860), (321.4314, 135.5654, 32.7265)),
        "XL": (355.6, (340.0326, 302.6551, 22.6004), (346.1568, 145.9936, 35.2439)),
        "2XL": (381.0, (364.3207, 324.2733, 24.2147), (370.8823, 156.4217, 37.7613)),
        "3XL": (381.0, (364.3207, 324.2733, 24.2147), (370.8823, 156.4217, 37.7613)),
        "4XL": (381.0, (364.3207, 324.2733, 24.2147), (370.8823, 156.4217, 37.7613)),
        "5XL": (381.0, (364.3207, 324.2733, 24.2147), (370.8823, 156.4217, 37.7613)),
    },
    "G185": {
        "XS": (254.0, (203.2428, 159.7075, 20.7716), (242.7676, 71.7409, 19.8684)),
        "S": (279.4, (228.1969, 179.3163, 22.8487), (267.0443, 78.9150, 21.8553)),
        "M": (304.8, (253.2690, 199.0179, 24.9259), (291.3211, 86.0891, 23.8421)),
        "L": (330.2, (278.2226, 218.6264, 27.0030), (315.5978, 93.2632, 25.8290)),
        "XL": (355.6, (303.1656, 238.2265, 29.0802), (339.8746, 100.4372, 27.8158)),
        "2XL": (381.0, (328.2895, 257.9688, 31.1573), (364.1513, 107.6113, 29.8027)),
        "3XL": (381.0, (355.8048, 279.5902, 31.1573), (364.1513, 107.6113, 29.8027)),
        "4XL": (381.0, (367.1993, 288.5440, 31.1573), (364.1513, 107.6113, 29.8027)),
        "5XL": (381.0, (367.1993, 288.5440, 31.1573), (364.1513, 107.6113, 29.8027)),
    },
    "G500": {
        "XS": (254.0, (234.8936, 257.0198, 4.6849), (194.7333, 84.3280, 17.8647)),
        "S": (254.0, (234.8936, 257.0198, 4.6849), (194.7333, 84.3280, 17.8647)),
        "M": (279.4, (258.3829, 282.7218, 5.1534), (214.2067, 92.7608, 19.6511)),
        "L": (304.8, (281.8723, 308.4237, 5.6219), (233.6800, 101.1936, 21.4376)),
        "XL": (330.2, (305.3616, 334.1257, 6.0904), (253.1533, 109.6264, 23.2241)),
        "2XL": (355.6, (328.8510, 359.8277, 6.5588), (272.6267, 118.0592, 25.0105)),
        "3XL": (381.0, (352.3403, 385.5297, 7.0273), (292.1000, 126.4920, 26.7970)),
        "4XL": (381.0, (352.3403, 385.5297, 7.0273), (292.1000, 126.4920, 26.7970)),
        "5XL": (381.0, (352.3403, 385.5297, 7.0273), (292.1000, 126.4920, 26.7970)),
    },
}


@dataclass(frozen=True)
class SelectedPrintFrame:
    sku: str
    size: str
    kind: str
    ink_width_px: int
    ink_height_px: int
    frame_width_01mm: int
    frame_height_01mm: int
    drop_01mm: int
    fit_width_mm: float
    fit_height_mm: float
    slender_strip: bool


def classify_front_kind(ink_w: int, ink_h: int) -> str:
    if not (type(ink_w) is int and type(ink_h) is int and 2 <= ink_w <= 8192 and 2 <= ink_h <= 8192):
        raise ValueError("invalid_ink_dimensions")
    return "middle_chest" if 2 * ink_w >= 3 * ink_h else "front"


def choose_print_frame(sku: str, placement: str, ink_w: int, ink_h: int, *, size: str = "M") -> SelectedPrintFrame | None:
    if placement != "front":
        return None
    code = str(sku or "").strip().upper()
    if code not in SMS_PRESETS_MM:
        raise ValueError("unknown_frame_sku")
    sz = str(size or "M").strip().upper()
    if sz not in SMS_PRESETS_MM[code]:
        raise ValueError("unsupported_garment_size")
    kind = classify_front_kind(ink_w, ink_h)
    if sz == "M":
        fw01, fh01, drop01 = SIZE_M_FRAMES_01MM[code][kind]
    else:
        _, f_box, mc_box = SMS_PRESETS_MM[code][sz]
        fw_mm, fh_mm, off_mm = mc_box if kind == "middle_chest" else f_box
        fw01, fh01, drop01 = round(fw_mm * 100), round(fh_mm * 100), round(off_mm * 100)
    scale_01mm = min(fw01/ink_w, fh01/ink_h)
    return SelectedPrintFrame(
        sku=code,
        size=sz,
        kind=kind,
        ink_width_px=ink_w,
        ink_height_px=ink_h,
        frame_width_01mm=fw01,
        frame_height_01mm=fh01,
        drop_01mm=drop01,
        fit_width_mm=(ink_w * scale_01mm)/100.0,
        fit_height_mm=(ink_h * scale_01mm)/100.0,
        slender_strip=(2 * ink_w >= 9 * ink_h),
    )


from .print_frames_v2 import (  # noqa: E402, F401
    DEFAULT_COVERAGE,
    DEFAULT_GARMENT_COVERAGE,
    FLASHPOD_SPECS,
    G180_LEGACY_GILDAN_RENDERERS,
    G180_PRESERVED_GILDAN_SHADES,
    G180_V5_CALIBRATION,
    G180_V6_CENTER_TARGET_MM,
    G180_V6_MAX_WIDTH_MM,
    G180_V6_TOP_MIN_MM,
    G180_V7_MAX_WIDTH_MM,
    G180_V7_TOP_MM,
    G185_POCKET_BUFFER_MM,
    GARMENT_BODY_WIDTH_MM,
    LEGACY_V2_DEFAULT_COVERAGE,
    MAX_COVERAGE,
    MIN_COVERAGE,
    SMS_MAX_WIDTH_MM,
    V2_1_RENDERER_IDS,
    V2_LEGACY_RENDERER_IDS,
    DesignAnalysisV2,
    SelectedPrintFrameV2,
    StockCalibrationV2,
    analyze_design_bounds,
    analyze_design_rgba,
    choose_print_frame_v2,
    classify_design_v2,
    engine_version_for_renderer,
    is_flashpod_print_canvas,
    is_g180_v6_mode,
    resolve_coverage,
    resolve_frame_engine,
    smooth_collar_gap_mm,
    stock_calibration_v2,
)
