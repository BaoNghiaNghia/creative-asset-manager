"""Backend automated tests for Auto Print Frame V2 (print_frames_v2, picked_stock V2, jenca 9:16 video sync)."""
from __future__ import annotations

import base64
import hashlib
import io

import numpy as np
from PIL import Image
import pytest

from app.modules.etsy_spy import picked_main_anchor, picked_stock, print_frames
from app.operations import jenca_design_story

REQUIRED_RATIOS = (
    0.5, 0.7, 0.8, 1.0, 1.2, 1.4, 1.499, 1.500, 1.501, 1.65, 2.0, 2.5, 3.0, 4.0, 5.0, 8.0,
)
GARMENTS = ("C1717", "G180", "G185", "G500")


def test_v1_bug_reproduced_and_v2_eliminates_15_cliff() -> None:
    expected_v1_drops = {
        "C1717": 13.9,
        "G180": 35.6,
        "G185": 49.0,
        "G500": 46.1,
    }
    for sku in GARMENTS:
        v1_before = print_frames.choose_print_frame(sku, "front", 1499, 1000, size="M")
        v1_after = print_frames.choose_print_frame(sku, "front", 1500, 1000, size="M")
        assert v1_before is not None and v1_after is not None
        drop_pct = round((1.0 - v1_after.fit_width_mm / v1_before.fit_width_mm) * 100.0, 1)
        assert drop_pct == expected_v1_drops[sku]

        v2_1499 = print_frames.choose_print_frame_v2(sku, "front", 1499, 1000, size="M")
        v2_1500 = print_frames.choose_print_frame_v2(sku, "front", 1500, 1000, size="M")
        v2_1501 = print_frames.choose_print_frame_v2(sku, "front", 1501, 1000, size="M")
        assert v2_1499 is not None and v2_1500 is not None and v2_1501 is not None

        delta_1 = abs(v2_1500.fit_width_mm - v2_1499.fit_width_mm) / v2_1499.fit_width_mm
        delta_2 = abs(v2_1501.fit_width_mm - v2_1500.fit_width_mm) / v2_1500.fit_width_mm
        assert delta_1 < 0.01 and delta_1 == 0.0
        assert delta_2 < 0.01 and delta_2 == 0.0


def test_section_5d_benchmarks_at_3_to_2_size_m_95pct() -> None:
    benchmarks = {
        "C1717": (26.54, 17.70),
        "G180": (28.96, 19.30),
        "G185": (28.96, 19.30),
        "G500": (26.54, 17.70),
    }
    for sku, (exp_w_cm, exp_h_cm) in benchmarks.items():
        f = print_frames.choose_print_frame_v2(sku, "front", 1500, 1000, size="M", coverage=0.95, engine_version="v2")
        assert f is not None
        assert round(f.fit_width_mm / 10.0, 2) == exp_w_cm
        assert round(f.fit_height_mm / 10.0, 2) == exp_h_cm
        if sku == "G185":
            assert f.pocket_gap_mm is not None and f.pocket_gap_mm >= 15.0


@pytest.mark.parametrize("sku", GARMENTS)
@pytest.mark.parametrize("coverage", (0.90, 0.95, 1.00))
def test_all_16_ratios_all_sizes_and_all_pinned_shades(sku: str, coverage: float) -> None:
    flash = print_frames.FLASHPOD_SPECS[sku]
    for sz, sms_max_w in print_frames.SMS_MAX_WIDTH_MM[sku].items():
        for ratio in REQUIRED_RATIOS:
            h = 1000
            w = round(ratio * h)
            f = print_frames.choose_print_frame_v2(
                sku, "front", w, h, size=sz, coverage=coverage, engine_version="v2", enforce_source_resolution=False
            )
            assert f is not None
            assert abs((f.fit_width_mm / f.fit_height_mm) - (w / h)) < 1e-9
            assert f.fit_width_mm <= sms_max_w + 1e-6
            assert f.fit_width_mm <= float(flash["platen_width_mm"]) + 1e-6
            assert f.fit_height_mm <= float(flash["platen_height_mm"]) + 1e-6

    renderer = (
        picked_stock.AUTO_FRAME_V2_VERSION
        if sku == "C1717"
        else picked_stock.MULTI_STOCK_V2_VERSION
    )
    for shade in picked_stock.pins_for_garment(sku, renderer):
        cal = print_frames.stock_calibration_v2(sku, shade, engine_version="v2", renderer=renderer)
        for ratio in REQUIRED_RATIOS:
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


def test_special_design_cases_rgba_and_picked_stock_verify_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Padded RGBA design
    arr = np.zeros((1600, 2000, 4), dtype=np.uint8)
    arr[300:1100, 400:1600] = [230, 120, 60, 255]
    f_pad = print_frames.choose_print_frame_v2("C1717", "front", arr, coverage=0.95)
    assert f_pad is not None
    assert f_pad.rect == (400, 300, 1200, 800)
    assert round(f_pad.fit_width_mm / 10.0, 2) == 26.54

    # 2. Small logo intent & FlashPOD 4500x5100 centered logo vs 4.5x4.5" offset pocket box
    f_logo = print_frames.choose_print_frame_v2("G180", "front", arr, spy_torso_ratio=0.18)
    assert f_logo is not None and f_logo.design_class == "small_logo"
    assert f_logo.fit_width_mm <= 120.0

    a_flash_logo = print_frames.analyze_design_bounds((1800, 600, 900, 700), canvas_width=4500, canvas_height=5100)
    f_flash_logo = print_frames.choose_print_frame_v2("C1717", "front", a_flash_logo)
    assert f_flash_logo is not None and f_flash_logo.design_class == "small_logo"

    a_offset = print_frames.analyze_design_bounds((2620, 533, 1200, 1200), canvas_width=4500, canvas_height=5100)
    assert a_offset.flash_offset_chest_box is True

    # 3. Approved print-ready file intentional 72% margin preservation
    a_approved = print_frames.analyze_design_bounds((630, 600, 3240, 2160), canvas_width=4500, canvas_height=5100)
    f_approved = print_frames.choose_print_frame_v2("G500", "front", a_approved, enforce_source_resolution=False)
    assert f_approved is not None and f_approved.limit_reason == "approved_file_margin"
    assert abs(f_approved.fit_width_mm - 279.4 * 0.72) < 0.05

    # 4. End-to-end picked_stock.parse + picked_stock.verify roundtrip for C1717_STOCK_INK_6 and GILDAN_STOCK_INK_2
    master_buf = io.BytesIO()
    Image.fromarray(arr, mode="RGBA").save(master_buf, format="PNG")
    master_bytes = master_buf.getvalue()
    master_sha = hashlib.sha256(master_bytes).hexdigest()

    for sku, shade, renderer, stock_size in (
        ("C1717", "Pepper", picked_stock.AUTO_FRAME_V2_VERSION, (2000, 2500)),
        ("G185", "Royal", picked_stock.MULTI_STOCK_V2_VERSION, (1600, 2000)),
    ):
        fake_stock_arr = np.full((stock_size[1], stock_size[0], 4), 210, dtype=np.uint8)
        fake_stock_arr[:, :, 3] = 255
        s_buf = io.BytesIO()
        Image.fromarray(fake_stock_arr, mode="RGBA").save(s_buf, format="PNG")
        stock_bytes = s_buf.getvalue()
        fake_pin = hashlib.sha256(stock_bytes).hexdigest()
        monkeypatch.setitem(picked_stock.pins_for_garment(sku, renderer), shade, fake_pin)

        x, y, W, H = picked_stock.geometry_v2_for_sku(sku, arr, shade, "front", renderer=renderer)
        cropped = arr[300:1100, 400:1600]
        h_ink, w_ink = cropped.shape[:2]
        weight = picked_stock.areas(cropped[:, :, 3], W, H)
        denom = 255 * w_ink * h_ink
        out_arr = np.full((2000, 2000, 4), 255, dtype=np.uint8)
        for c in range(3):
            bg = np.full((2000, 2000), 255, dtype=np.uint8)
            if sku == "C1717":
                src = fake_stock_arr[250:2250]
                bg[:] = 255 - ((255 - src[:, :, c].astype(np.uint16)) * src[:, :, 3] + 127) // 255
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
            "pack_id": pack_id,
            "placement": "front",
            "source_sha256": src_sha,
            "design_sha256": master_sha,
            "output_sha256": out_sha,
            "source_job_id": child,
        }
        payload = {
            "stock_main": {"renderer": renderer, "shade": shade, "stock": fake_pin, "dispatch": child},
            "stock_base64": base64.b64encode(stock_bytes).decode(),
            "master_base64": base64.b64encode(master_bytes).decode(),
        }
        picked_stock.parse(listing, item, payload)
        picked_stock.verify(listing, item, payload, out_bytes)
        assert item["neck_review"]["passed"] is True
        assert item["neck_review"]["policy"] == renderer

        grant_info = picked_main_anchor.grant({"garment_code": sku, "stock_main": item["stock_main"]})
        assert grant_info["stock_renderer"] == renderer


def test_jenca_9_16_video_synchronizes_v2_scale_without_compact_downsizing() -> None:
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
        ("C1717", "C1717_STOCK_INK_6"),
        ("G180", "GILDAN_STOCK_INK_2"),
        ("G185", "GILDAN_STOCK_INK_2"),
        ("G500", "GILDAN_STOCK_INK_2"),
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
        if sku == "G185":
            assert "drawstrings clear of the print" in opening
            assert "kangaroo pouch pocket cleanly below" in opening
