"""Tests for GILDAN_STOCK_INK_1 official Gildan Brands stock Main compositor and verifier."""
import base64
from io import BytesIO

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image

from app.modules.etsy_spy import (
    internal_review as ir,
    picked_main_anchor as anchor,
    picked_neck as neck,
    picked_stock as st,
    sms_mockup_sync as sms_sync,
)
from app.operations import jenca_design_story as jds


def _png_bytes(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _render_expected_gildan(stock_im: Image.Image, master_im: Image.Image, sku: str, shade: str, placement: str):
    ink = np.asarray(master_im.convert("RGBA"))
    from app.common.utils.ink_bounds import visible_ink_bounds
    left, top, right, bottom = visible_ink_bounds(Image.fromarray(ink[:, :, 3]))
    cropped = ink[top:bottom, left:right]
    h, w = cropped.shape[:2]
    x, y, W, H = st.geometry_for_sku(sku, w, h, shade, placement, renderer=st.MULTI_STOCK_VERSION)
    photo = np.asarray(stock_im.convert("RGBA"))
    out = np.full((2000, 2000, 4), 255, dtype=np.uint8)
    weight = st.areas(cropped[:, :, 3], W, H)
    denom = 255 * int(w) * int(h)
    for c in range(3):
        bg = np.full((2000, 2000), 255, dtype=np.uint8)
        bg[:, 200:1800] = 255 - ((255 - photo[:, :, c].astype(np.uint16)) * photo[:, :, 3] + 127) // 255
        ground = bg[y:y+H, x:x+W]
        ink_sum = st.areas(cropped[:, :, c].astype(np.uint16) * cropped[:, :, 3], W, H)
        bg[y:y+H, x:x+W] = (ink_sum + ground * (denom - weight) + denom // 2) // denom
        out[:, :, c] = bg
    return Image.fromarray(out, mode="RGBA"), (x, y, W, H)


@pytest.mark.parametrize("sku,expected_count", [("G500", 20), ("G180", 18), ("G185", 15)])
def test_pinned_shades_match_anchor_choices_and_sms_palette(sku, expected_count):
    pins = st.PINS_BY_GARMENT[sku]
    choices = anchor.choices_for(sku)
    assert len(pins) == expected_count
    assert tuple(pins.keys()) == choices
    if sku == "G180":
        assert tuple(st.G180_LEGACY_PINS.keys()) == choices
    for shade, sha_pin in pins.items():
        assert len(sha_pin) == 64
        resolved = sms_sync.resolve_color(sku, shade)
        assert resolved["name"] == shade
        assert isinstance(resolved.get("hex"), str) and resolved["hex"].startswith("#") and len(resolved["hex"]) == 7


@pytest.mark.parametrize("sku,shade,placement,ink_w,ink_h,expected_box", [
    ("G500", "Navy", "front", 900, 1100, (791, 561, 419, 512)),
    ("G500", "Sand", "front", 1200, 420, (806, 588, 388, 136)),
    ("G500", "Black", "left_chest", 600, 600, (1108, 588, 184, 184)),
    ("G180", "Forest Green", "front", 900, 1100, (829, 603, 342, 418)),
    ("G180", "Light Pink", "front", 1200, 420, (761, 573, 478, 167)),
    ("G180", "White", "right_chest", 1200, 420, (723, 573, 164, 57)),
    ("G185", "Maroon", "front", 900, 1100, (871, 850, 259, 317)),
    ("G185", "Sand", "front", 1200, 420, (805, 848, 391, 137)),
    ("G185", "Navy", "left_chest", 600, 600, (1114, 848, 162, 162)),
])
def test_gildan_stock_parse_verify_neck_and_tamper_rejection(sku, shade, placement, ink_w, ink_h, expected_box):
    assert neck.front(st.REQUIRED, 1, placement, sku) is True
    assert neck.front(st.REQUIRED, 1, "back", sku) is False
    assert neck.front(st.REQUIRED, 2, placement, sku) is False

    master = Image.new("RGBA", (1500, 1500), (0, 0, 0, 0))
    master.paste((235, 180, 65, 255), (150, 200, 150 + ink_w, 200 + ink_h))
    master.putpixel((2, 1498), (1, 1, 1, 2))
    raw_master = _png_bytes(master)

    stock_im = Image.new("RGBA", (1600, 2000), (0, 0, 0, 0))
    stock_im.paste((38, 49, 71, 255), (80, 280, 1520, 1920))
    raw_stock = _png_bytes(stock_im)

    rendered_im, box = _render_expected_gildan(stock_im, master, sku, shade, placement)
    assert box == expected_box
    if sku == "G185":
        assert box[1] + box[3] <= 1388
    assert box[1] >= st.NECK_ROWS_BY_GARMENT[sku]
    raw_out = _png_bytes(rendered_im)

    # Verify parse() against real pinned hash
    listing = "1234567890"
    pack = "sp-" + "1" * 40
    src_sha = "a" * 64
    real_pin = st.pins_for_garment(sku, st.MULTI_STOCK_VERSION)[shade]
    child = "sg-" + st.fingerprint(
        st.MULTI_STOCK_VERSION, listing, pack, src_sha, st.digest(raw_master),
        placement, shade, real_pin, st.digest(raw_out)
    )[:40]
    parse_item = dict(
        garment_code=sku, slot=1, placement=placement, pack_id=pack,
        source_sha256=src_sha, design_sha256=st.digest(raw_master),
        output_sha256=st.digest(raw_out), source_job_id=child,
    )
    proof_real = dict(renderer=st.MULTI_STOCK_VERSION, shade=shade, stock=real_pin, dispatch=child)
    st.parse(listing, parse_item, dict(stock_main=proof_real))
    assert anchor.grant(dict(garment_code=sku, stock_main=proof_real))["stock_renderer"] == st.MULTI_STOCK_VERSION

    # Cross-garment renderer spoofing must fail
    with pytest.raises(HTTPException):
        st.parse(listing, parse_item, dict(stock_main={**proof_real, "renderer": st.AUTO_FRAME_VERSION}))
    if sku == "G500" and shade == "Black":
        c1717_item = {**parse_item, "garment_code": "C1717"}
        with pytest.raises(HTTPException):
            st.parse(listing, c1717_item, dict(stock_main={**proof_real, "shade": "Pepper", "stock": st.PINS["Pepper"]}))

    # internal_review._parse() must accept non-C1717 stock_main
    parsed_listing, evidence, key = ir._parse(dict(
        kind="picked_preview", listing_id=listing, pack_id=pack, slot=1, garment_code=sku,
        placement=placement, source_sha256=src_sha, design_sha256=st.digest(raw_master),
        output_sha256=st.digest(raw_out), source_job_id=child, print_ready=False,
        review_only=True, stock_main=proof_real,
    ))
    assert parsed_listing == listing and evidence["stock_main"] == proof_real and ":stock:" in key

    # Verify pixel-exact composite + tamper rejection
    synth_proof = dict(renderer=st.MULTI_STOCK_VERSION, shade=shade, stock=st.digest(raw_stock), dispatch=child)
    base_payload = dict(
        master_base64=base64.b64encode(raw_master).decode(),
        stock_base64=base64.b64encode(raw_stock).decode(),
    )
    verify_item = {**parse_item, "stock_main": synth_proof}
    st.verify(listing, verify_item, dict(base_payload), raw_out)
    assert verify_item["neck_review"]["brand"] == "GILDAN"
    assert verify_item["neck_review"]["box"] == list(box)
    assert verify_item["neck_review"]["differences"] == 0

    # Verify picked_neck.verified() with real pin + GILDAN brand, and reject spoofed brand or missing stock_main
    verified_doc = {
        **parse_item,
        "stock_main": proof_real,
        "neck_review": {**verify_item["neck_review"], "stock": real_pin},
    }
    assert neck.verified(listing, verified_doc) is True
    assert neck.verified(listing, {**verified_doc, "neck_review": {**verified_doc["neck_review"], "brand": "COMFORT COLORS"}}) is False
    no_stock_doc = {k: v for k, v in verified_doc.items() if k != "stock_main"}
    assert neck.verified(listing, no_stock_doc) is False

    # Reject 1-pixel collar edit and 1-pixel print shift
    tampered_collar = rendered_im.copy()
    tampered_collar.putpixel((1000, st.NECK_ROWS_BY_GARMENT[sku] - 5), (254, 255, 255, 255))
    raw_bad_collar = _png_bytes(tampered_collar)
    with pytest.raises(HTTPException) as exc1:
        st.verify(listing, {**verify_item, "output_sha256": st.digest(raw_bad_collar)}, dict(base_payload), raw_bad_collar)
    assert exc1.value.status_code == 422

    tampered_box = rendered_im.copy()
    px = tampered_box.getpixel((box[0] + 5, box[1] + 5))
    tampered_box.putpixel((box[0] + 5, box[1] + 5), ((px[0] + 3) % 256, px[1], px[2], 255))
    raw_bad_box = _png_bytes(tampered_box)
    with pytest.raises(HTTPException) as exc2:
        st.verify(listing, {**verify_item, "output_sha256": st.digest(raw_bad_box)}, dict(base_payload), raw_bad_box)
    assert exc2.value.status_code == 422


def test_g180_high_collar_offset_and_legacy_palette_continuity():
    x_std, y_std, w_std, h_std = st.geometry_for_sku("G180", 800, 800, "Black", "front")
    x_hi, y_hi, w_hi, h_hi = st.geometry_for_sku("G180", 800, 800, "Light Pink", "front")
    assert (x_std, w_std, h_std) == (x_hi, w_hi, h_hi)
    assert y_std - y_hi == 48

    # Legacy G185 palette with Sport Gray & Dark Heather remains valid for historical/in-flight packs
    legacy_g185 = ["Sport Gray", "Dark Heather", "Black", "White", "Navy", "Sand", "Maroon"]
    assert anchor.valid(legacy_g185, "G185") is True
    assert anchor.valid(legacy_g185, "G185", allow_legacy=False) is False
    g = anchor.grant(dict(garment_code="G185", anchor_shades=legacy_g185))
    assert "Sport Gray" in g["choices"] and "Dark Heather" in g["choices"]
    fresh_g = anchor.grant(dict(garment_code="G185"))
    assert "Sport Gray" not in fresh_g["choices"] and len(fresh_g["choices"]) == 15


def test_jenca_story_gildan_stock_renderer_clauses():
    assert jds.GILDAN_STOCK_RENDERER in jds.AUTO_FRAME_STOCK_RENDERERS
    story = dict(
        design_motif="retro sunset crest",
        setting="tree-lined neighborhood sidewalk",
        prop_detail="canvas tote bag",
        beat1_hook="steps smoothly forward",
        beat2_action="glances toward the open street",
        beat3_payoff="keeps a relaxed stride",
        reaction="calm natural smile",
        ambient_audio="gentle daytime street ambience",
    )
    opening_front, _ = jds.compose_prompts(
        story, placement="front", source_kind="drive_slot4",
        stock_renderer=jds.GILDAN_STOCK_RENDERER, garment_code="G185",
    )
    assert "Preserve the approved Front or Middle Chest position" in opening_front

    opening_lc, _ = jds.compose_prompts(
        story, placement="left_chest", source_kind="drive_slot4",
        stock_renderer=jds.GILDAN_STOCK_RENDERER, garment_code="G500",
    )
    assert "Preserve the approved left chest upper-chest position" in opening_lc


def test_g180_main_revision_drive_guard_and_superseded_approval_keys(monkeypatch):
    import asyncio
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image
    from fastapi import HTTPException
    from app.modules.etsy_spy import imagegen_drive as idrv, picked_native_approval as auto

    buf = BytesIO()
    Image.new("RGBA", (512, 512), (255, 255, 255, 255)).save(buf, format="PNG")
    png = buf.getvalue()
    digest = sha256(png).hexdigest()

    # Non-slot-1 or unknown garment_code with main_revision_number != 0 must fail 422
    with pytest.raises(HTTPException) as bad_slot:
        asyncio.run(idrv.store_listing_output_to_drive(
            tenant_id="t1", pack_id="sp-" + "a" * 40, slot=2, digest=digest, png=png,
            listing_id="123456", design_sha256="b" * 64, placement="front",
            garment_code="G180", main_revision_number=1, expected_slots=10,
        ))
    assert bad_slot.value.status_code == 422

    with pytest.raises(HTTPException) as bad_sku:
        asyncio.run(idrv.store_listing_output_to_drive(
            tenant_id="t1", pack_id="sp-" + "a" * 40, slot=1, digest=digest, png=png,
            listing_id="123456", design_sha256="b" * 64, placement="front",
            garment_code="UNKNOWN", main_revision_number=1, expected_slots=10,
        ))
    assert bad_sku.value.status_code == 422

    # G180 slot 1 with main_revision_number=1 passes validation and reaches provider_and_folder()
    monkeypatch.setattr(idrv, "provider_and_folder", lambda: (_ for _ in ()).throw(HTTPException(503, "reached_provider")))
    with pytest.raises(HTTPException) as reached:
        asyncio.run(idrv.store_listing_output_to_drive(
            tenant_id="t1", pack_id="sp-" + "a" * 40, slot=1, digest=digest, png=png,
            listing_id="123456", design_sha256="b" * 64, placement="front",
            garment_code="G180", main_revision_number=1, expected_slots=10,
        ))
    assert reached.value.status_code == 503 and reached.value.detail == "reached_provider"


def test_daily_cap_honors_5000_fleet_budget(monkeypatch):
    from app.modules.etsy_spy import image_agent as ia

    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "5000")
    assert ia.daily_cap() == 5000
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "9999")
    assert ia.daily_cap() == 5000
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "0")
    assert ia.daily_cap() == 1
    monkeypatch.setenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "invalid")
    assert ia.daily_cap() == 200
