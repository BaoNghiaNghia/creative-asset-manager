from __future__ import annotations

import io
from types import SimpleNamespace

from PIL import Image, ImageDraw

from app.modules.etsy_spy import (
    picked_fleet as pf,
    picked_main_anchor as anchor,
    picked_stock as st,
    spy_garment_color as sgc,
)
from app.modules.etsy_spy.color_match_v10 import delta_e_2000


def _make_spy_mockup_png(
    *,
    bg_rgb: tuple[int, int, int],
    shirt_rgb: tuple[int, int, int],
    ink_rgb: tuple[int, int, int] = (240, 60, 50),
    with_skin_neck: bool = True,
    with_wrinkles: bool = True,
    size: tuple[int, int] = (600, 600),
) -> bytes:
    im = Image.new("RGB", size, bg_rgb)
    draw = ImageDraw.Draw(im)
    w, h = size
    # Shirt torso + shoulders + sleeves polygon
    draw.polygon(
        [
            (int(w * 0.28), int(h * 0.14)),
            (int(w * 0.72), int(h * 0.14)),
            (int(w * 0.90), int(h * 0.36)),
            (int(w * 0.79), int(h * 0.45)),
            (int(w * 0.76), int(h * 0.86)),
            (int(w * 0.24), int(h * 0.86)),
            (int(w * 0.21), int(h * 0.45)),
            (int(w * 0.10), int(h * 0.36)),
        ],
        fill=shirt_rgb,
    )
    if with_skin_neck:
        draw.ellipse(
            (int(w * 0.42), int(h * 0.04), int(w * 0.58), int(h * 0.17)),
            fill=(218, 170, 142),
        )
    if with_wrinkles:
        shadow = tuple(max(0, c - 26) for c in shirt_rgb)
        for x_frac in (0.29, 0.71):
            x = int(w * x_frac)
            draw.line([(x, int(h * 0.25)), (x, int(h * 0.78))], fill=shadow, width=3)
    # Central chest print graphic inside [0.34, 0.28, 0.66, 0.60]
    draw.rectangle(
        (int(w * 0.35), int(h * 0.29), int(w * 0.65), int(h * 0.59)),
        fill=ink_rgb,
    )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_text_master_png(rgb: tuple[int, int, int]) -> bytes:
    im = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    for row in range(40, 250, 42):
        draw.rectangle((40, row, 360, row + 20), fill=(*rgb, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_c1717_expanded_official_pins_and_sms_validity():
    assert len(anchor.C1717_AVAILABLE) == 33
    sms_valid = sgc._sms_valid_shades("C1717")
    for shade in anchor.C1717_AVAILABLE:
        assert shade in st.PINS
        assert len(st.PINS[shade]) == 64
        assert shade in sms_valid
        assert shade in sgc.CAM_STOCK_OBSERVED_HEX["C1717"]

    # Any 7 distinct shades from the 33 active C1717 official stock pool are valid
    sample_seven = ["Sage", "Black", "White", "Moss", "Flo Blue", "Blossom", "True Navy"]
    assert anchor.valid(sample_seven, "C1717")
    assert anchor.valid(list(anchor.AVAILABLE), "C1717")


def test_seven_user_benchmarks_and_multi_garment_ranking():
    def pick(sku: str, hex_spot: str):
        obs = {
            "status": "matched",
            "observed_hex": hex_spot,
            "observed_lab": sgc.hex_to_lab(hex_spot),
        }
        return sgc.choose_main_color_for_spy(sku=sku, spy_observation=obs)

    # 01 Rainbow Trout (C1717 #6D7868) -> Moss
    r1 = pick("C1717", "#6D7868")
    assert r1["selected_color"] == "Moss"
    assert r1["m_stock"] > 0

    # 02 My Wife Is My Favorite Problem (C1717 #5D5E4B) -> Sage
    r2 = pick("C1717", "#5D5E4B")
    assert r2["selected_color"] == "Sage"

    # 03 Funny Barista Goose (C1717 #7D95AB) -> in-stock blue (Flo Blue or Blue Jean, not M=0 Ice Blue)
    r3 = pick("C1717", "#7D95AB")
    assert r3["selected_color"] in ("Flo Blue", "Blue Jean")
    assert r3["m_stock"] > 0

    # 04 Washington Football (C1717 #0B0B0A) -> Black
    r4 = pick("C1717", "#0B0B0A")
    assert r4["selected_color"] == "Black"

    # 05 Cool Moms Club (G500 #E7BAC2) -> Light Pink
    r5 = pick("G500", "#E7BAC2")
    assert r5["selected_color"] == "Light Pink"

    # 06 I Love My Girlfriend (#434342) -> neutral dark (Black on G500, Dark Heather on G180), NEVER Royal/Forest Green
    r6_g500 = pick("G500", "#434342")
    assert r6_g500["selected_color"] == "Black"
    r6_g180 = pick("G180", "#434342")
    assert r6_g180["selected_color"] == "Dark Heather"

    # 07 Love-ish (C1717 #FAF8F3) -> White; warm cream (#F2E7D3) -> Ivory
    r7 = pick("C1717", "#FAF8F3")
    assert r7["selected_color"] == "White"
    r7_cream = pick("C1717", "#F2E7D3")
    assert r7_cream["selected_color"] == "Ivory"

    # G185 Sand Hoodie (#C8BFA9) -> Sand
    r_g185 = pick("G185", "#C8BFA9")
    assert r_g185["selected_color"] == "Sand"


def test_extract_spy_fabric_color_backgrounds_white_on_white_and_crop():
    # 1. Sage tee on white background with bright orange central print and exposed skin neck
    png_sage = _make_spy_mockup_png(
        bg_rgb=(252, 252, 252),
        shirt_rgb=(93, 94, 75),  # #5D5E4B
        ink_rgb=(245, 190, 40),
    )
    obs_sage = sgc.extract_spy_fabric_color(png_sage, print_box=[0.34, 0.28, 0.66, 0.60])
    assert obs_sage["status"] == "matched"
    assert delta_e_2000(obs_sage["observed_lab"], sgc.hex_to_lab("#5D5E4B")) < 3.0

    # 2. White tee (#FAF8F3) on pure white (#FFFFFF) studio backdrop
    png_white = _make_spy_mockup_png(
        bg_rgb=(255, 255, 255),
        shirt_rgb=(250, 248, 243),
        ink_rgb=(25, 25, 28),
        with_wrinkles=False,
    )
    obs_white = sgc.extract_spy_fabric_color(png_white, print_box=[0.34, 0.28, 0.66, 0.60])
    assert obs_white["status"] == "matched"
    assert delta_e_2000(obs_white["observed_lab"], sgc.hex_to_lab("#FAF8F3")) < 3.0
    assert sgc.choose_main_color_for_spy(sku="C1717", spy_observation=obs_white)["selected_color"] == "White"

    # 3. Multi-view collage: left half bright red shirt, right half G180 Dark Heather (#4C4B50) selected by crop_box
    left = Image.open(io.BytesIO(_make_spy_mockup_png(bg_rgb=(240, 236, 230), shirt_rgb=(210, 25, 45))))
    right = Image.open(io.BytesIO(_make_spy_mockup_png(bg_rgb=(240, 236, 230), shirt_rgb=(76, 75, 80))))
    collage = Image.new("RGB", (1200, 600), (240, 236, 230))
    collage.paste(left, (0, 0))
    collage.paste(right, (600, 0))
    buf = io.BytesIO()
    collage.save(buf, format="PNG")
    obs_crop = sgc.extract_spy_fabric_color(
        buf.getvalue(),
        crop_box=[0.50, 0.0, 1.0, 1.0],
        print_box=[0.67, 0.28, 0.83, 0.60],
    )
    assert obs_crop["status"] == "matched"
    assert sgc.choose_main_color_for_spy(sku="G180", spy_observation=obs_crop)["selected_color"] == "Dark Heather"


def test_artwork_contrast_guard_vetoes_unreadable_and_keeps_readable_dark():
    # Pure black ink design on a dark spy observation must veto Black and step to a lighter neutral
    black_ink_png = _make_text_master_png((15, 15, 16))
    dark_obs = {"status": "matched", "observed_hex": "#121212", "observed_lab": sgc.hex_to_lab("#121212")}
    cm_dark_text = {
        "unsafe_colors": ["black", "true-navy", "navy"],
        "color_reasons": {
            "black": "text_low_contrast",
            "true-navy": "text_low_contrast",
            "navy": "text_low_contrast",
            "pepper": "low_rank",
            "grey": "low_rank",
        },
        "analysis": {"regions": [{"kind": "probable_text", "pigment": "dark-ink"}]},
    }
    sel_dark = sgc.choose_main_color_for_spy(
        sku="C1717",
        spy_observation=dark_obs,
        color_match=cm_dark_text,
        master_png=black_ink_png,
    )
    assert sel_dark["selected_color"] not in ("Black", "Navy", "True Navy")
    assert sel_dark["contrast_override"] is True

    # Pure white ink design on dark charcoal (#434342) is readable -> keeps Dark Heather on G180 (no jump to Royal!)
    white_ink_png = _make_text_master_png((246, 246, 246))
    charcoal_obs = {"status": "matched", "observed_hex": "#434342", "observed_lab": sgc.hex_to_lab("#434342")}
    cm_light_text = {
        "unsafe_colors": ["white", "ivory"],
        "color_reasons": {"white": "text_low_contrast", "ivory": "text_low_contrast", "black": "low_rank"},
        "analysis": {"regions": [{"kind": "probable_text", "pigment": "light-ink"}]},
    }
    sel_keep = sgc.choose_main_color_for_spy(
        sku="G180",
        spy_observation=charcoal_obs,
        color_match=cm_light_text,
        master_png=white_ink_png,
    )
    assert sel_keep["selected_color"] == "Dark Heather"
    assert sel_keep["contrast_override"] is False

    # Pure white ink design on white spy observation vetoes White/Ivory and picks next readable light/mid shade
    white_obs = {"status": "matched", "observed_hex": "#FAF8F3", "observed_lab": sgc.hex_to_lab("#FAF8F3")}
    sel_white_veto = sgc.choose_main_color_for_spy(
        sku="C1717",
        spy_observation=white_obs,
        color_match=cm_light_text,
        master_png=white_ink_png,
    )
    assert sel_white_veto["selected_color"] not in ("White", "Ivory")
    assert sel_white_veto["contrast_override"] is True


def test_picked_fleet_details_emits_explicit_base_and_preserves_print_frames():
    for sku, shade in (("C1717", "Sage"), ("G500", "Light Pink"), ("G180", "Dark Heather"), ("G185", "Sand")):
        eid = "1234567890" if sku == "C1717" else f"1234567890:{sku}"
        plan = SimpleNamespace(
            entity_id=eid,
            payload_json={
                "render_policy": pf.SKILL_ONLY,
                "explicit_base": shade,
                "source": "a" * 64,
                "design": "b" * 64,
                "placement": "front",
                "pack": "sp-" + "c" * 40,
                "slot": 1,
                "state": "reserved",
                "child": None,
                **({"garment_code": sku} if sku != "C1717" else {}),
            },
        )
        out = pf.details(plan, [], "d" * 48)
        assert out["explicit_base"] == shade

        # Legacy/existing in-flight pack without explicit_base must not invent explicit_base
        legacy_plan = SimpleNamespace(
            entity_id=eid,
            payload_json={k: v for k, v in plan.payload_json.items() if k != "explicit_base"},
        )
        assert "explicit_base" not in pf.details(legacy_plan, [], "d" * 48)

    # Verify Front vs Middle Chest auto-frame geometry remains intact on newly added C1717 shades
    tall_box = st.geometry_for_sku("C1717", 1000, 1200, "Sage", "front", renderer=st.AUTO_FRAME_VERSION)
    wide_box = st.geometry_for_sku("C1717", 1600, 500, "Sage", "front", renderer=st.AUTO_FRAME_VERSION)
    assert tall_box[1] == 488 + 26   # Front drop (1.2 cm -> 26 px)
    assert wide_box[1] == 488 + 68   # Middle Chest drop (3.2 cm -> 68 px)


def test_zoomed_cropped_sleeves_and_wide_print_box_consensus():
    im = Image.new("RGB", (600, 600), (236, 236, 236))
    draw = ImageDraw.Draw(im)
    draw.polygon(
        [(150, 95), (450, 95), (600, 165), (600, 410), (475, 410), (470, 585), (130, 585), (125, 410), (0, 410), (0, 165)],
        fill=(84, 84, 84),
    )
    draw.rectangle((210, 180, 390, 360), fill=(245, 240, 235))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    obs_zoomed = sgc.extract_spy_fabric_color(buf.getvalue())
    assert obs_zoomed["status"] == "matched"
    assert sgc.choose_main_color_for_spy(sku="C1717", spy_observation=obs_zoomed)["selected_color"] == "Pepper"

    im_wide = Image.new("RGB", (600, 600), (126, 126, 126))
    draw_w = ImageDraw.Draw(im_wide)
    draw_w.polygon(
        [(90, 70), (510, 70), (585, 190), (540, 575), (60, 575), (15, 190)],
        fill=(242, 232, 222),
    )
    draw_w.rectangle((150, 105, 400, 520), fill=(165, 95, 78))
    buf_w = io.BytesIO()
    im_wide.save(buf_w, format="PNG")
    obs_wide = sgc.extract_spy_fabric_color(buf_w.getvalue(), print_box=[0.246, 0.168, 0.665, 0.873])
    assert obs_wide["status"] == "matched"
    assert sgc.choose_main_color_for_spy(sku="C1717", spy_observation=obs_wide)["selected_color"] in ("Ivory", "White")


def test_direct_spy_match_preserves_white_shirt_with_chromatic_text_and_needs_lock_rules():
    white_spy = {"status": "matched", "observed_hex": "#F4F2EB", "observed_lab": sgc.hex_to_lab("#F4F2EB")}
    cm_chromatic = {
        "unsafe_colors": ["white", "ash", "sand", "sport-gray"],
        "color_reasons": {"white": "text_low_contrast", "ash": "text_low_contrast", "sand": "text_low_contrast"},
        "analysis": {"regions": [{"kind": "probable_text", "pigment": "chromatic-7-1"}]},
    }
    sel = sgc.choose_main_color_for_spy(sku="G180", spy_observation=white_spy, color_match=cm_chromatic)
    assert sel["selected_color"] == "White"
    assert sel["contrast_override"] is False

    master = {"source": "a" * 64, "design": "b" * 64, "asset": "asset1", "placement": "front"}
    assert sgc.needs_spy_color_lock({"state": "available", "slot": 1, "saved": {}}, "C1717", master) is True
    assert sgc.needs_spy_color_lock(
        {"spy_color_selection": {"schema": sgc.SCHEMA, "status": "fallback_auto", "reason": "no_spy_observation", "garment_code": "C1717"}},
        "C1717",
        master,
    ) is True
    locked = {
        "explicit_base": "Pepper",
        "spy_color_selection": {
            "schema": sgc.SCHEMA,
            "status": "selected",
            "garment_code": "C1717",
            "selected_color": "Pepper",
            "source_sha256": "a" * 64,
            "design_sha256": "b" * 64,
        },
    }
    assert sgc.needs_spy_color_lock(locked, "C1717", master) is False
    assert sgc.needs_spy_color_lock(locked, "C1717", {**master, "source": "c" * 64}) is True

