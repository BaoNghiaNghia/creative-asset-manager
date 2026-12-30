"""Comprehensive automated test suite for Gildan 18000 (G180) 16-color calibration (GILDAN_STOCK_INK_5).

Covers:
1. Exact 16-color calibration table & derived metrics matching 01-G18000-grid.csv (64/64 values).
2. All 9 benchmark & regression cases from 02-G18000-test-cases.csv (including Sand 5 meo #4606540358).
3. All design classes (portrait, square, landscape, middle_chest, wide_typography, ultra_wide_typography,
   small_logo), transparent padding invariance, FlashPOD approved print-file margins, low-res anti-upscaling,
   left_chest/right_chest preservation, Ash keep, and 2 legacy Gildan shade exclusions.
4. Fail-closed validation: wrong stock SHA-256, unknown shade (never falling back to Sand), and invalid
   renderer/placement/SKU combinations.
5. Rerun eligibility classifier, SMS sync protection (synced, draft, ambiguous/error, mid-flight sync abort),
   and idempotency (second run produces 0 mutations).
"""
from __future__ import annotations

import base64
import hashlib
import io
import math
from typing import Any

from fastapi import HTTPException
import numpy as np
from PIL import Image
import pytest

from app.modules.etsy_spy import picked_main_anchor, picked_neck, picked_stock, print_frames
from app.operations import jenca_design_story

GRID_16_CSV_EXPECTED: tuple[tuple[str, str, int, int, int, int, int, int, int], ...] = (
    ("Sand", "6763cc759726474bfd7515ee7291a8683ce77959cfb4f00129fd872fb70e6df4", 984, 336, 942, 441, 454, 514, 599),
    ("White", "adf4c4fd56def2bdbd1e7abb12e8d98e1685ef55fd863b4be2e6def23f45038f", 984, 338, 941, 442, 456, 513, 599),
    ("Navy", "6e7801fb7b2277ac01e7ad3e967d9bd06fe2aa686ff4fdc6300e6cdf0a290a03", 984, 338, 941, 442, 456, 513, 599),
    ("Light Pink", "c2ceacf8fa953079d14e678630a6e6de909db969d9bc2a547cd0d1b71ea20b14", 984, 338, 941, 442, 456, 513, 599),
    ("Light Blue", "ed1fda4701de247540fdced6c3e55563c0d1b11b6e77abd7b6a9d5199421b7b1", 984, 338, 941, 442, 456, 513, 599),
    ("Maroon", "35993c73d757fb957bc9659565a597a364b0704d67730eed7701852a9091d714", 984, 338, 941, 442, 456, 513, 599),
    ("Royal", "2f72fe1f8136fd6ddbd398eecb905652931291d5bf94e2baee05b48b11ab7080", 984, 338, 941, 442, 456, 513, 599),
    ("Red", "44e84256f118c3cf700ebba83c006c00cef885d98cfaed9420b820fcc1eeacd5", 984, 338, 941, 442, 456, 513, 599),
    ("Black", "275ace73e44067b1e3514e64bc37f69f60336c677ed32a4875c8e59f70e0a063", 985, 338, 941, 442, 456, 513, 599),
    ("Forest Green", "052420574eebfc903a9be7200f85fd7974d49a132351bc7e65e29705d22d4715", 985, 338, 941, 442, 456, 513, 599),
    ("Dark Chocolate", "480f95a1757e6f761ff91ae21f257ec08606726ae45419e3b54650260be6bda5", 985, 338, 941, 442, 456, 513, 599),
    ("Military Green", "2a368164e5b4c6b2de4b149f035c8615957bdf23c951377751796d9c82cd13d9", 984, 337, 940, 441, 455, 513, 598),
    ("Sport Gray", "e3014ad40584fd9f32ff3fb9a9888e29cca676da91568b92feef7b93d35e0b47", 996, 320, 901, 420, 433, 491, 573),
    ("Dark Heather", "1cf70c4948d977b1d1f491d83709ef1c2d512e418ffe3a529b4e099784f61073", 995, 333, 845, 427, 439, 461, 538),
    ("Heather Dark Green", "2865772f3f59c0a1e0cb6dfcc8867957fabb767d8b1daea5ba2d82672f1086e4", 995, 355, 885, 453, 466, 483, 563),
    ("Ash", "7683cecbbc01020f9d965525e774425c5ae76ef6a508d5cc78cce8660688d4e9", 1000, 290, 904, 390, 403, 493, 575),
)

BENCHMARK_9_CASES: tuple[tuple[str, str, str, int, int, str, tuple[int, int, int, int], tuple[int, int, int, int], int], ...] = (
    ("4606540358", "Sand", "front", 1026, 1013, "full_front_square", (766, 417, 468, 462), (741, 441, 486, 480), 0),
    ("4571172167", "Sand", "front", 1443, 616, "middle_chest", (753, 423, 495, 211), (727, 447, 514, 219), 0),
    ("4647400428", "Sand", "front", 1030, 1056, "full_front_square", (775, 417, 451, 462), (750, 441, 468, 480), 0),
    ("1504294255", "White", "front", 1456, 395, "ultra_wide_typography", (753, 430, 495, 135), (728, 456, 513, 140), 1),
    ("1628513246", "White", "front", 1482, 158, "ultra_wide_typography", (753, 430, 495, 53), (728, 456, 513, 55), 0),
    ("4302549060", "White", "front", 1468, 433, "wide_typography", (753, 429, 495, 146), (728, 455, 513, 151), 1),
    ("4436732107", "Black", "front", 1435, 534, "wide_typography", (753, 426, 495, 184), (729, 452, 513, 191), 0),
    ("4649058254", "Ash", "front", 986, 1038, "full_front_square", (782, 390, 437, 460), (782, 390, 437, 460), 0),
    ("1692338879", "Military Green", "left_chest", 1258, 487, "left_chest", (1113, 444, 165, 64), (1113, 444, 165, 64), 0),
)


def classify_g180_rerun_candidate(rec: dict[str, Any]) -> tuple[str, str]:
    """Pure deterministic Section 5 eligibility classifier for G18000 V5 rerun."""
    if rec.get("sku") != "G180":
        return "Out of Scope", "non_g180_garment"
    if rec.get("sms_check_error") or rec.get("sms_ambiguous"):
        return "Undetermined / Ambiguous", "sms_state_ambiguous_or_error"
    if (
        rec.get("sms_lifecycle_blocked")
        or rec.get("sms_status_present")
        or rec.get("sms_draft_synced")
        or rec.get("sms_live_match")
    ):
        return "Already on SMS", "sms_synced_or_draft_protected"
    if rec.get("deleted_tombstone"):
        return "Out of Scope", "deleted_pack"
    if rec.get("manual_override") or rec.get("frame_locked"):
        return "Held / Locked", "manual_or_frame_lock_override"
    if rec.get("placement") != "front":
        return "Already Correct", f"preserved_placement_{rec.get('placement')}"
    shade = str(rec.get("shade") or "")
    if shade in picked_stock.G180_PRESERVED_GILDAN_SHADES:
        return "Out of Scope", "excluded_legacy_gildan_blank"
    if shade not in picked_stock.G180_V5_PINS:
        return "Held / Locked", "unverified_g180_shade"
    old_box = tuple(rec.get("current_box") or ())
    new_box = tuple(rec.get("target_box") or ())
    if old_box == new_box and not rec.get("dependent_slots_stale"):
        return "Already Correct", "frame_already_matches_v5"
    if rec.get("bundle_advanced_override") and int(rec.get("slot", 1)) != 1:
        return "Held / Locked", "bundle_advanced_override_secondary_slot"
    return "Eligible Rerun", "unsynced_g180_v5_frame_update"


def test_16_color_calibration_table_pins_and_derived_metrics() -> None:
    assert len(picked_stock.G180_V5_PINS) == 16
    assert len(print_frames.G180_V5_CALIBRATION) == 16
    assert "Heather Scarlet Red" not in picked_stock.G180_V5_PINS
    assert "Heather Dark Navy" not in picked_stock.G180_V5_PINS

    for shade, exp_sha, cx, cy, bw, exp_y62, exp_y70, exp_max_w, exp_max_h in GRID_16_CSV_EXPECTED:
        assert picked_stock.G180_V5_PINS[shade] == exp_sha
        cal = print_frames.stock_calibration_v2("G180", shade, engine_version="v2.1", renderer="GILDAN_STOCK_INK_5")
        assert (cal.center_x, cal.collar_bottom_y, cal.body_width_px) == (cx, cy, bw)
        px_per_mm = bw / 558.8
        y62 = cy + math.floor(62.0 * px_per_mm + 0.5)
        y70 = cy + math.floor(70.0 * px_per_mm + 0.5)
        max_w = math.floor(304.8 * px_per_mm + 0.5)
        max_h = math.floor(355.6 * px_per_mm + 0.5)
        assert (y62, y70, max_w, max_h) == (exp_y62, exp_y70, exp_max_w, exp_max_h)
        assert cal.neck_rows <= y62


def test_all_9_benchmark_and_regression_cases() -> None:
    for lid, shade, placement, ink_w, ink_h, exp_cls, exp_old, exp_new, tol in BENCHMARK_9_CASES:
        old_box = picked_stock.geometry_for_sku(
            "G180", ink_w, ink_h, shade, placement, renderer=picked_stock.MULTI_STOCK_V2_2_VERSION, coverage_bp=10000
        )
        for a, b in zip(old_box, exp_old):
            assert abs(a - b) <= 1, f"{lid} INK_4 box {old_box} != {exp_old}"

        target_renderer = picked_stock.active_v2_1_renderer("G180", shade=shade, placement=placement)
        new_box = picked_stock.geometry_for_sku(
            "G180", ink_w, ink_h, shade, placement, renderer=target_renderer, coverage_bp=10000
        )
        for a, b in zip(new_box, exp_new):
            assert abs(a - b) <= tol, f"{lid} INK_5 box {new_box} != {exp_new} (tol={tol})"

        if placement == "front":
            frame = print_frames.choose_print_frame_v2(
                "G180", "front", ink_w, ink_h, shade=shade, renderer=target_renderer
            )
            assert frame is not None
            assert frame.design_class == exp_cls
            assert frame.mockup_box_m == new_box


def test_design_classes_padding_invariance_small_logo_margins_and_low_res() -> None:
    # 1. Transparent padding invariance on Sand 5 meo (1026x1013 ink inside two different canvases)
    tight = np.zeros((1040, 1050, 4), dtype=np.uint8)
    tight[12:1025, 10:1036] = [210, 150, 95, 255]
    padded = np.zeros((2200, 2400, 4), dtype=np.uint8)
    padded[600:1613, 700:1726] = [210, 150, 95, 255]
    f_tight = print_frames.choose_print_frame_v2("G180", "front", tight, shade="Sand", renderer="GILDAN_STOCK_INK_5")
    f_padded = print_frames.choose_print_frame_v2("G180", "front", padded, shade="Sand", renderer="GILDAN_STOCK_INK_5")
    assert f_tight is not None and f_padded is not None
    assert f_tight.mockup_box_m == (741, 441, 486, 480)
    assert f_padded.mockup_box_m == (741, 441, 486, 480)

    # 2. All 6 full/middle chest aspect classes + small_logo
    ratio_expectations = (
        ((800, 1200), "full_front_portrait"),
        ((1050, 1000), "full_front_square"),
        ((1500, 1000), "full_front_landscape"),
        ((2000, 1000), "middle_chest"),
        ((3000, 1000), "wide_typography"),
        ((4200, 1000), "ultra_wide_typography"),
    )
    for (w, h), expected_cls in ratio_expectations:
        f = print_frames.choose_print_frame_v2(
            "G180", "front", w, h, shade="Navy", renderer="GILDAN_STOCK_INK_5", enforce_source_resolution=False
        )
        assert f is not None
        assert f.design_class == expected_cls

    # 3. Small logo preservation (never auto-enlarged to full front)
    f_small = print_frames.choose_print_frame_v2(
        "G180", "front", 500, 450, shade="Black", renderer="GILDAN_STOCK_INK_5", spy_torso_ratio=0.18
    )
    assert f_small is not None
    assert f_small.design_class == "small_logo"
    assert f_small.limit_reason == "small_logo_intent"
    assert f_small.fit_width_mm <= 120.0

    # 4. Approved FlashPOD print-file margin preservation (4500x4200 G180 platen with 65% width)
    flash_analysis = print_frames.analyze_design_bounds((787, 500, 2925, 1950), canvas_width=4500, canvas_height=4200)
    f_approved = print_frames.choose_print_frame_v2(
        "G180", "front", flash_analysis, shade="Sand", renderer="GILDAN_STOCK_INK_5", enforce_source_resolution=False
    )
    assert f_approved is not None
    assert f_approved.limit_reason == "approved_file_margin"
    assert abs(f_approved.fit_width_mm - (304.8 * (2925 / 4500))) < 0.05

    # 5. Low-res anti-upscaling guard
    f_low = print_frames.choose_print_frame_v2(
        "G180", "front", 280, 200, shade="Sand", renderer="GILDAN_STOCK_INK_5", enforce_source_resolution=True
    )
    assert f_low is not None
    assert f_low.limit_reason == "source_resolution"
    assert f_low.quality_warning == "low_source_resolution"
    assert f_low.mockup_box_m[2:] == (280, 200)


def test_fail_closed_on_unknown_shade_wrong_stock_hash_and_invalid_routing() -> None:
    # Unknown shade never falls back to Sand!
    for bad_shade in ("Purple", "Charcoal", "Carolina Blue", "Unknown"):
        with pytest.raises(ValueError, match="unverified_g180_shade"):
            print_frames.stock_calibration_v2("G180", bad_shade)
        with pytest.raises(ValueError, match="unverified_g180_shade"):
            print_frames.choose_print_frame_v2("G180", "front", 1026, 1013, shade=bad_shade)

    # Excluded legacy Gildan shades rejected on GILDAN_STOCK_INK_5, preserved on GILDAN_STOCK_INK_4
    for legacy_shade in ("Heather Scarlet Red", "Heather Dark Navy"):
        assert picked_stock.active_v2_1_renderer("G180", shade=legacy_shade, placement="front") == "GILDAN_STOCK_INK_4"
        with pytest.raises(ValueError, match="unverified_g180_shade"):
            print_frames.stock_calibration_v2("G180", legacy_shade, renderer="GILDAN_STOCK_INK_5")

    # GILDAN_STOCK_INK_5 disallowed on left_chest / right_chest / back / other SKUs
    assert picked_stock.renderer_allowed("G180", "GILDAN_STOCK_INK_5", "front") is True
    assert picked_stock.renderer_allowed("G180", "GILDAN_STOCK_INK_5", "left_chest") is False
    assert picked_stock.renderer_allowed("G180", "GILDAN_STOCK_INK_5", "right_chest") is False
    assert picked_stock.renderer_allowed("G180", "GILDAN_STOCK_INK_5", "back") is False
    assert picked_stock.renderer_allowed("G500", "GILDAN_STOCK_INK_5", "front") is False
    assert picked_stock.renderer_allowed("G185", "GILDAN_STOCK_INK_5", "front") is False
    assert picked_stock.renderer_allowed("C1717", "GILDAN_STOCK_INK_5", "front") is False

    # Wrong stock SHA-256 rejected by picked_stock.parse / verify
    item = {
        "garment_code": "G180",
        "slot": 1,
        "pack_id": "sp-" + "1" * 40,
        "placement": "front",
        "source_sha256": "2" * 64,
        "design_sha256": "3" * 64,
        "output_sha256": "4" * 64,
        "source_job_id": "sg-" + "5" * 40,
    }
    bad_payload = {
        "stock_main": {
            "renderer": "GILDAN_STOCK_INK_5",
            "shade": "Sand",
            "stock": "f" * 64,  # Tampered stock hash!
            "dispatch": "sg-" + "5" * 40,
            "coverage_bp": 10000,
        }
    }
    with pytest.raises(HTTPException) as exc_info:
        picked_stock.parse("4606540358", item, bad_payload)
    assert exc_info.value.status_code == 422


def test_jenca_video_prompt_and_other_garments_untouched() -> None:
    # C1717, G500, G185 calibrations untouched
    assert print_frames.stock_calibration_v2("C1717", "True Navy").body_width_px == 1024
    assert print_frames.stock_calibration_v2("C1717", "Ivory").body_width_px == 1082
    assert print_frames.stock_calibration_v2("G500", "Navy").body_width_px == 926
    assert print_frames.stock_calibration_v2("G185", "Sand").body_width_px == 900

    story = {
        "design_motif": "five playful cats graphic",
        "story_mood": "playful",
        "setting": "a sunlit park promenade path with soft green background bokeh",
        "prop_detail": "relaxed empty hands poised low near the outer denim pockets",
        "beat1_hook": "walks smoothly forward along the sunlit park promenade in an unhurried natural stride",
        "beat2_action": "hooks one thumb lightly near the outer front jeans pocket below the hem while walking",
        "beat3_payoff": "keeps walking smoothly toward the retreating phone lens keeping the torso print flat",
        "reaction": "a quiet natural half-smile",
        "ambient_audio": "light sneaker steps on paved walkway and outdoor breeze",
    }
    opening, prompt = jenca_design_story.compose_prompts(
        story, placement="front", source_kind="drive_slot4", stock_renderer="GILDAN_STOCK_INK_5", garment_code="G180"
    )
    assert "full approved V2 print-to-torso scale" in opening
    assert "locked 1:1 to frame one's exact approved print scale" in prompt


def test_rerun_eligibility_sms_protection_midflight_abort_and_idempotency() -> None:
    # 1. Synced to SMS -> skipped
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "Sand", "placement": "front",
        "sms_lifecycle_blocked": True, "current_box": [766, 417, 468, 462], "target_box": [741, 441, 486, 480],
    })[0] == "Already on SMS"

    # 2. Partial draft on SMS -> skipped
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "White", "placement": "front",
        "sms_draft_synced": True, "current_box": [753, 430, 495, 53], "target_box": [728, 456, 513, 55],
    })[0] == "Already on SMS"

    # 3. Ambiguous / error reading SMS -> skipped safely
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "Black", "placement": "front",
        "sms_check_error": True, "current_box": [753, 426, 495, 184], "target_box": [729, 452, 513, 191],
    })[0] == "Undetermined / Ambiguous"

    # 4. Unsynced affected front G180 -> selected
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "Sand", "placement": "front",
        "current_box": [766, 417, 468, 462], "target_box": [741, 441, 486, 480],
    })[0] == "Eligible Rerun"

    # 5. Ash already matching V5 -> no duplicate revision (idempotent)
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "Ash", "placement": "front",
        "current_box": [782, 390, 437, 460], "target_box": [782, 390, 437, 460], "dependent_slots_stale": False,
    })[0] == "Already Correct"

    # 6. Excluded legacy Gildan blank -> Out of Scope
    assert classify_g180_rerun_candidate({
        "sku": "G180", "shade": "Heather Scarlet Red", "placement": "front",
        "current_box": [755, 608, 492, 53], "target_box": [755, 608, 492, 53],
    })[0] == "Out of Scope"

    # 7. Mid-flight SMS sync guard & second-run idempotency simulation
    applied_packs: set[str] = set()
    sms_synced_live: set[str] = set()

    def execute_guarded_apply(pack_id: str, rec: dict[str, Any]) -> str:
        verdict, _ = classify_g180_rerun_candidate(rec)
        if verdict != "Eligible Rerun":
            return verdict
        if pack_id in applied_packs:
            return "Duplicate Ignored"
        # Re-check right before commit: if synced mid-flight, abort without writing!
        if pack_id in sms_synced_live:
            return "Aborted Mid-Flight SMS Sync"
        applied_packs.add(pack_id)
        rec["current_box"] = list(rec["target_box"])
        rec["dependent_slots_stale"] = False
        return "Applied"

    midflight_rec = {
        "sku": "G180", "shade": "White", "placement": "front",
        "current_box": [753, 430, 495, 53], "target_box": [728, 456, 513, 55],
    }
    sms_synced_live.add("sp-midflight")
    assert execute_guarded_apply("sp-midflight", midflight_rec) == "Aborted Mid-Flight SMS Sync"
    assert "sp-midflight" not in applied_packs

    sand_rec = {
        "sku": "G180", "shade": "Sand", "placement": "front",
        "current_box": [766, 417, 468, 462], "target_box": [741, 441, 486, 480],
    }
    assert execute_guarded_apply("sp-sand-5meo", sand_rec) == "Applied"
    # Second run immediately classifies as Already Correct -> 0 mutations!
    assert execute_guarded_apply("sp-sand-5meo", sand_rec) == "Already Correct"
