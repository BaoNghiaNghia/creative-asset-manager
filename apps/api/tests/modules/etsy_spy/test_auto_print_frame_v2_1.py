"""Backend automated & cross-language parity tests for Auto Print Frame V2.1.

Covers:
1. Default 100% coverage (coverage_bp = 10000) & Size M physical targets across C1717, G180, G185, G500.
2. Smooth C1 continuity across all 15 Section 9 ratios + threshold boundaries (zero size/Y cliffs).
3. Benchmark verification for listings 4634330998, 4554554001, 4374344246, 4603662026 & backward-compatibility
   for C1717_STOCK_INK_6 and GILDAN_STOCK_INK_2.
4. End-to-end picked_stock.parse + picked_stock.verify roundtrips for C1717_STOCK_INK_7, GILDAN_STOCK_INK_3
   (with coverage_bp=10000) AND legacy C1717_STOCK_INK_6, GILDAN_STOCK_INK_2, plus picked_main_anchor.grant.
5. Jenca 9:16 video prompt synchronization for both V2 and V2.1 renderers.
6. Bit-exact SHA-256 parity across all 10,032 JS<->Python vectors when v2_1-js-parity-vectors.json is supplied.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image
import pytest

from app.modules.etsy_spy import picked_main_anchor, picked_stock, print_frames
from app.operations import jenca_design_story

SECTION_9_RATIOS = (
    0.5, 0.7, 0.8, 1.0, 1.2, 1.499, 1.5, 1.501, 1.75, 2.0, 2.4, 3.0, 3.6, 5.0, 8.0,
)
GARMENTS = ("C1717", "G180", "G185", "G500")


def test_v2_1_defaults_to_100pct_coverage_and_hits_section_3_targets() -> None:
    assert print_frames.DEFAULT_COVERAGE == 1.00
    assert print_frames.DEFAULT_GARMENT_COVERAGE == {
        "C1717": 1.00,
        "G180": 1.00,
        "G185": 1.00,
        "G500": 1.00,
    }
    assert print_frames.resolve_frame_engine({}) == "v2.1"
    assert print_frames.resolve_frame_engine({"CAM_PRINT_FRAME_ENGINE": "v2"}) == "v2"
    assert print_frames.resolve_frame_engine({"CAM_PRINT_FRAME_ENGINE": "v1"}) == "v1"

    expected_mm = {"C1717": 279.4, "G500": 279.4, "G180": 292.1, "G185": 304.8}
    for sku, target_w in expected_mm.items():
        f = print_frames.choose_print_frame_v2(
            sku, "front", 1800, 1200, size="M", enforce_source_resolution=False
        )
        assert f is not None
        assert f.engine_version == "v2.1"
        assert f.coverage == 1.00
        assert f.coverage_bp == 10000
        assert f.effective_coverage_bp == 10000
        assert abs(f.fit_width_mm - target_w) < 1e-6

    # Historical G180 INK_5 retains exact 304.8 mm (12 in) width backward compatibility
    f_g180_v5 = print_frames.choose_print_frame_v2(
        "G180", "front", 1800, 1200, size="M", shade="White", renderer="GILDAN_STOCK_INK_5", enforce_source_resolution=False
    )
    assert f_g180_v5 is not None and abs(f_g180_v5.fit_width_mm - 304.8) < 1e-6


def test_smooth_continuity_across_thresholds_and_15_cliff() -> None:
    fine_ratios = (
        0.919, 0.920, 0.921, 1.149, 1.150, 1.151, 1.199, 1.200, 1.201,
        1.499, 1.500, 1.501, 1.749, 1.750, 1.751, 2.399, 2.400, 2.401, 3.599, 3.600, 3.601,
    )
    for sku in GARMENTS:
        shade = "Chambray" if sku == "C1717" else ("Royal" if sku == "G185" else "Navy")
        for i in range(1, len(fine_ratios)):
            r0, r1 = fine_ratios[i - 1], fine_ratios[i]
            if abs(r1 - r0) > 0.005:
                continue
            f0 = print_frames.choose_print_frame_v2(
                sku, "front", round(r0 * 1000), 1000, shade=shade, enforce_source_resolution=False
            )
            f1 = print_frames.choose_print_frame_v2(
                sku, "front", round(r1 * 1000), 1000, shade=shade, enforce_source_resolution=False
            )
            assert f0 is not None and f1 is not None
            assert abs(f1.fit_width_mm - f0.fit_width_mm) / f0.fit_width_mm < 0.005
            assert abs(f1.mockup_box_m[1] - f0.mockup_box_m[1]) <= 1


def test_4_benchmark_listings_v2_backward_compat_and_v2_1_upgrades() -> None:
    # 4634330998 True Navy Front
    v2_1 = print_frames.choose_print_frame_v2("C1717", "front", (26, 24, 1485, 1550), shade="True Navy", engine_version="v2")
    v21_1 = print_frames.choose_print_frame_v2("C1717", "front", (26, 24, 1485, 1550), shade="True Navy")
    assert v2_1 is not None and v21_1 is not None
    assert v2_1.mockup_box_m == (728, 487, 545, 569)
    assert v21_1.mockup_box_m[1] == 487
    assert round(v21_1.fit_width_mm / 10.0, 2) == 27.94
    assert round(v21_1.fit_height_mm / 10.0, 2) == 29.16

    # 4554554001 Chambray Middle Chest (~10 mm lift: 515 -> 494..495 px)
    v2_2 = print_frames.choose_print_frame_v2("C1717", "front", (98, 24, 1770, 733), shade="Chambray", engine_version="v2")
    v21_2 = print_frames.choose_print_frame_v2("C1717", "front", (98, 24, 1770, 733), shade="Chambray")
    assert v2_2 is not None and v21_2 is not None
    assert v2_2.mockup_box_m == (728, 515, 545, 226)
    assert v21_2.mockup_box_m[1] in (494, 495)
    assert round(v21_2.fit_width_mm / 10.0, 2) == 27.94
    assert round(v21_2.fit_height_mm / 10.0, 2) == 11.57

    # 4374344246 Khaki Ultra-Wide Typography
    v2_3 = print_frames.choose_print_frame_v2("C1717", "front", (107, 223, 1968, 286), shade="Khaki", engine_version="v2")
    v21_3 = print_frames.choose_print_frame_v2("C1717", "front", (107, 223, 1968, 286), shade="Khaki")
    assert v2_3 is not None and v21_3 is not None
    assert v2_3.mockup_box_m == (728, 541, 545, 79)
    assert v21_3.mockup_box_m[1] < 510

    # 4603662026 Ivory Wide Typography
    v2_4 = print_frames.choose_print_frame_v2("C1717", "front", (97, 320, 1342, 433), shade="Ivory", engine_version="v2")
    v21_4 = print_frames.choose_print_frame_v2("C1717", "front", (97, 320, 1342, 433), shade="Ivory")
    assert v2_4 is not None and v21_4 is not None
    assert v2_4.mockup_box_m == (718, 559, 563, 182)
    assert v21_4.mockup_box_m[1] < 535


@pytest.mark.parametrize("sku", GARMENTS)
@pytest.mark.parametrize("coverage", (0.90, 0.95, 1.00))
def test_all_15_section_9_ratios_all_sizes_and_88_pinned_shades(sku: str, coverage: float) -> None:
    flash = print_frames.FLASHPOD_SPECS[sku]
    max_w_map = print_frames.G180_V7_MAX_WIDTH_MM if sku == "G180" else print_frames.SMS_MAX_WIDTH_MM[sku]
    for sz, sms_max_w in max_w_map.items():
        for ratio in SECTION_9_RATIOS:
            h = 1000
            w = round(ratio * h)
            f = print_frames.choose_print_frame_v2(
                sku, "front", w, h, size=sz, coverage=coverage, enforce_source_resolution=False
            )
            assert f is not None
            assert abs((f.fit_width_mm / f.fit_height_mm) - (w / h)) < 1e-9
            assert f.fit_width_mm <= sms_max_w + 1e-6
            assert f.fit_width_mm <= float(flash["platen_width_mm"]) + 1e-6
            assert f.fit_height_mm <= float(flash["platen_height_mm"]) + 1e-6

    renderer = picked_stock.active_v2_1_renderer(sku)
    for shade in picked_stock.pins_for_garment(sku, renderer):
        cal = print_frames.stock_calibration_v2(sku, shade, engine_version="v2.1", renderer=renderer)
        for ratio in SECTION_9_RATIOS:
            h = 1000
            w = round(ratio * h)
            x, y, W, H = picked_stock.geometry_for_sku(
                sku, w, h, shade, "front", renderer=renderer, coverage_bp=round(coverage * 10000)
            )
            assert W > 12 and H > 12
            assert 480 <= x and x + W <= 1520
            assert cal.neck_rows <= y and y + H <= cal.max_safe_bottom_y
            if sku == "G185" and cal.pocket_seam_y is not None:
                px_per_mm = cal.body_width_px / cal.body_width_mm
                assert (cal.pocket_seam_y - (y + H)) / px_per_mm >= 14.9


def test_picked_stock_verify_roundtrip_for_v2_1_and_legacy_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.etsy_spy import picked_neck

    arr = np.zeros((1600, 2000, 4), dtype=np.uint8)
    arr[300:1100, 400:1600] = [230, 120, 60, 255]
    master_buf = io.BytesIO()
    Image.fromarray(arr, mode="RGBA").save(master_buf, format="PNG")
    master_bytes = master_buf.getvalue()
    master_sha = hashlib.sha256(master_bytes).hexdigest()

    cases = (
        ("C1717", "True Navy", picked_stock.AUTO_FRAME_V2_1_VERSION, (2000, 2500), 10000),
        ("C1717", "Ivory", picked_stock.AUTO_FRAME_V2_1_VERSION, (1888, 1843), 10000),
        ("G180", "Sand", picked_stock.MULTI_STOCK_V2_5_VERSION, (1600, 2000), 10000),
        ("G180", "Sand", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "White", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Black", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Ash", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Sport Gray", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Dark Heather", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Heather Dark Green", picked_stock.MULTI_STOCK_V2_4_VERSION, (1600, 2000), 10000),
        ("G180", "Sand", picked_stock.MULTI_STOCK_V2_3_VERSION, (1600, 2000), 10000),
        ("G180", "Sand", picked_stock.MULTI_STOCK_V2_2_VERSION, (1600, 2000), 10000),
        ("G180", "Heather Scarlet Red", picked_stock.MULTI_STOCK_V2_2_VERSION, (1600, 2000), 10000),
        ("G180", "Navy", picked_stock.MULTI_STOCK_V2_1_VERSION, (1600, 2000), 10000),
        ("G185", "Royal", picked_stock.MULTI_STOCK_V2_1_VERSION, (1600, 2000), 10000),
        ("G500", "Black", picked_stock.MULTI_STOCK_V2_1_VERSION, (1600, 2000), 10000),
        # Legacy V2 backward compatibility (both implicit 95% and explicit 9500)
        ("C1717", "Chambray", picked_stock.AUTO_FRAME_V2_VERSION, (2000, 2500), None),
        ("G185", "Sand", picked_stock.MULTI_STOCK_V2_VERSION, (1600, 2000), 9500),
    )

    for sku, shade, renderer, stock_size, cov_bp in cases:
        fake_stock_arr = np.full((stock_size[1], stock_size[0], 4), 210, dtype=np.uint8)
        fake_stock_arr[:, :, 3] = 255
        s_buf = io.BytesIO()
        Image.fromarray(fake_stock_arr, mode="RGBA").save(s_buf, format="PNG")
        stock_bytes = s_buf.getvalue()
        fake_pin = hashlib.sha256(stock_bytes).hexdigest()
        monkeypatch.setitem(picked_stock.pins_for_garment(sku, renderer), shade, fake_pin)

        x, y, W, H = picked_stock.geometry_v2_for_sku(
            sku, arr, shade, "front", coverage_bp=cov_bp, renderer=renderer
        )
        cropped = arr[300:1100, 400:1600]
        h_ink, w_ink = cropped.shape[:2]
        weight = picked_stock.areas(cropped[:, :, 3], W, H)
        denom = 255 * w_ink * h_ink
        out_arr = np.full((2000, 2000, 4), 255, dtype=np.uint8)
        ivory = sku == "C1717" and shade == "Ivory"
        for c in range(3):
            bg = np.full((2000, 2000), 255, dtype=np.uint8)
            if sku == "C1717":
                src = fake_stock_arr if ivory else fake_stock_arr[250:2250]
                region = bg[78:1921, 56:1944] if ivory else bg
                region[:] = 255 - ((255 - src[:, :, c].astype(np.uint16)) * src[:, :, 3] + 127) // 255
            else:
                bg[:, 200:1800] = 255 - ((255 - fake_stock_arr[:, :, c].astype(np.uint16)) * fake_stock_arr[:, :, 3] + 127) // 255
            out_arr[:, :, c] = bg
            ink_sum = picked_stock.areas(cropped[:, :, c].astype(np.uint16) * cropped[:, :, 3], W, H)
            out_arr[y:y+H, x:x+W, c] = (ink_sum + bg[y:y+H, x:x+W] * (denom - weight) + denom // 2) // denom

        o_buf = io.BytesIO()
        Image.fromarray(out_arr, mode="RGBA").save(o_buf, format="PNG")
        out_bytes = o_buf.getvalue()
        out_sha = hashlib.sha256(out_bytes).hexdigest()

        listing = "1999888777"
        pack_id = "sp-" + "a" * 40
        src_sha = "b" * 64
        child = "sg-" + picked_stock.fingerprint(
            renderer, listing, pack_id, src_sha, master_sha, "front", shade, fake_pin, out_sha
        )[:40]
        item = {
            "garment_code": sku,
            "slot": 1,
            "pack_id": pack_id,
            "placement": "front",
            "source_sha256": src_sha,
            "design_sha256": master_sha,
            "output_sha256": out_sha,
            "source_job_id": child,
        }
        stock_main = {"renderer": renderer, "shade": shade, "stock": fake_pin, "dispatch": child}
        if cov_bp is not None:
            stock_main["coverage_bp"] = cov_bp
        payload = {
            "stock_main": stock_main,
            "stock_base64": base64.b64encode(stock_bytes).decode(),
            "master_base64": base64.b64encode(master_bytes).decode(),
        }
        picked_stock.parse(listing, item, payload)
        picked_stock.verify(listing, item, payload, out_bytes)
        assert item["neck_review"]["passed"] is True
        assert item["neck_review"]["policy"] == renderer
        assert picked_neck.verified(listing, item) is True
        if cov_bp is not None:
            assert item["neck_review"]["coverage_bp"] == cov_bp

        grant_info = picked_main_anchor.grant({"garment_code": sku, "stock_main": item["stock_main"]})
        assert grant_info["stock_renderer"] == renderer
        if cov_bp is not None:
            assert grant_info["stock_coverage_bp"] == cov_bp


def test_jenca_9_16_video_synchronizes_both_v2_and_v2_1_renderers() -> None:
    story = {
        "design_motif": "retro mountain sunset graphic",
        "story_mood": "warm",
        "setting": "a sunlit park promenade path with soft green background bokeh",
        "prop_detail": "relaxed empty hands poised low near the outer denim pockets",
        "beat1_hook": "walks smoothly forward along the sunlit park promenade in an unhurried natural stride",
        "beat2_action": "hooks one thumb lightly near the outer front jeans pocket below the hem while walking",
        "beat3_payoff": "keeps walking smoothly toward the retreating phone lens keeping the torso print flat",
        "reaction": "a quiet natural half-smile",
        "ambient_audio": "light sneaker steps on paved walkway and outdoor breeze",
    }
    for sku, renderer in (
        ("C1717", "C1717_STOCK_INK_7"),
        ("G180", "GILDAN_STOCK_INK_7"),
        ("G180", "GILDAN_STOCK_INK_6"),
        ("G180", "GILDAN_STOCK_INK_5"),
        ("G180", "GILDAN_STOCK_INK_4"),
        ("G180", "GILDAN_STOCK_INK_3"),
        ("G185", "GILDAN_STOCK_INK_3"),
        ("G500", "GILDAN_STOCK_INK_3"),
        ("C1717", "C1717_STOCK_INK_6"),
        ("G180", "GILDAN_STOCK_INK_2"),
    ):
        opening, prompt = jenca_design_story.compose_prompts(
            story,
            placement="front",
            source_kind="drive_slot4",
            stock_renderer=renderer,
            garment_code=sku,
        )
        assert "full approved V2 print-to-torso scale" in opening
        assert "compact top-aligned" not in opening
        assert "locked 1:1 to frame one's exact approved print scale" in prompt
        assert "reduced size" not in prompt
        assert "85% of its width" not in opening


def test_bit_exact_js_python_parity_across_10032_vectors() -> None:
    import math

    all_ratios = (
        0.5, 0.7, 0.8, 1.0, 1.2, 1.4, 1.499, 1.5, 1.501, 1.65, 1.75, 2.0, 2.4, 2.5, 3.0, 3.6, 4.0, 5.0, 8.0,
    )
    expected_js_sha256 = "2b4425b6032e39bb928c89a54bfa72e09904edb6824eb6f65fb4e23568580a0e"
    py_vectors = []
    for sku in GARMENTS:
        shades = list(picked_stock.PINS_BY_GARMENT[sku].keys())
        for eng in ("v2.1", "v2"):
            for shade in shades:
                renderer = (
                    (picked_stock.AUTO_FRAME_V2_VERSION if eng == "v2" else picked_stock.AUTO_FRAME_V2_1_VERSION)
                    if sku == "C1717"
                    else (
                        picked_stock.MULTI_STOCK_V2_VERSION
                        if eng == "v2"
                        else picked_stock.active_v2_1_renderer(sku, shade=shade, placement="front")
                    )
                )
                for cov_bp in (9000, 9500, 10000):
                    for r in all_ratios:
                        h = 1000
                        w = round(r * h)
                        f = print_frames.choose_print_frame_v2(
                            sku,
                            "front",
                            w,
                            h,
                            size="M",
                            shade=shade,
                            coverage_bp=cov_bp,
                            engine_version=eng,
                            renderer=renderer,
                            enforce_source_resolution=True,
                        )
                        assert f is not None
                        box = list(
                            picked_stock.geometry_for_sku(
                                sku, w, h, shade, "front", renderer=renderer, coverage_bp=cov_bp
                            )
                        )
                        assert box == list(f.mockup_box_m)
                        py_vectors.append({
                            "eng": eng,
                            "sku": sku,
                            "shade": shade,
                            "covBp": cov_bp,
                            "w": w,
                            "h": h,
                            "cls": f.design_class,
                            "lim": f.limit_reason,
                            "effCovBp": f.effective_coverage_bp,
                            "fitW01": math.floor(f.fit_width_mm * 100 + 0.5),
                            "fitH01": math.floor(f.fit_height_mm * 100 + 0.5),
                            "drop01": f.drop_01mm,
                            "box": box,
                        })

    assert len(py_vectors) == 10032
    py_sha = hashlib.sha256(json.dumps(py_vectors, separators=(",", ":")).encode("utf-8")).hexdigest()
    assert py_sha == expected_js_sha256

    vec_file = os.environ.get("CAM_V2_1_PARITY_VECTORS", "")
    if vec_file and Path(vec_file).is_file():
        bundle = json.loads(Path(vec_file).read_text(encoding="utf-8"))
        assert bundle["sha256"] == expected_js_sha256
        assert py_vectors == bundle["vectors"]
