"""Autoframe Front vs. Middle Chest tests across C1717, G180, G185, and G500."""
import base64
from io import BytesIO

import pytest
from fastapi import HTTPException
from PIL import Image

from app.modules.etsy_spy import picked_main_anchor, picked_stock as st, print_frames as pf


def png(im):
    buffer = BytesIO()
    im.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.parametrize("sku,expected_front,expected_mc", [
    ("C1717", (22572, 25180, 1242), (24867, 12958, 3210)),
    ("G180",  (29146, 25942, 1937), (29671, 12514, 3021)),
    ("G185",  (25327, 19902, 2493), (29132, 8609, 2384)),
    ("G500",  (25838, 28272, 515),  (21421, 9276, 1965)),
])
def test_all_four_garments_size_m_presets_and_classification(sku, expected_front, expected_mc):
    for non_front in ("back", "left_chest", "right_chest"):
        assert pf.choose_print_frame(sku, non_front, 1800, 600) is None

    # Wide horizontal design -> Middle Chest
    mc = pf.choose_print_frame(sku, "front", 3000, 1000)
    assert mc is not None and mc.kind == "middle_chest" and not mc.slender_strip
    assert (mc.frame_width_01mm, mc.frame_height_01mm, mc.drop_01mm) == expected_mc
    assert abs(mc.fit_width_mm/mc.fit_height_mm - 3.0) < 1e-6

    # Ultra-wide slender strip -> Middle Chest + slender_strip flag + natural height
    strip = pf.choose_print_frame(sku, "front", 3000, 400)
    assert strip is not None and strip.kind == "middle_chest" and strip.slender_strip
    assert abs(strip.fit_width_mm - expected_mc[0]/100.0) < 1e-4
    assert abs(strip.fit_height_mm - (expected_mc[0]/100.0)*(400/3000)) < 1e-4

    # Exact 1.5:1 boundary -> Middle Chest; 899:600 -> Front
    assert pf.choose_print_frame(sku, "front", 1800, 1200).kind == "middle_chest"
    assert pf.choose_print_frame(sku, "front", 899, 600).kind == "front"

    # Tall / vertical / multi-tier design -> Front
    fr = pf.choose_print_frame(sku, "front", 1800, 2400)
    assert fr is not None and fr.kind == "front" and not fr.slender_strip
    assert (fr.frame_width_01mm, fr.frame_height_01mm, fr.drop_01mm) == expected_front
    assert fr.fit_width_mm <= expected_front[0]/100.0 + 1e-6
    assert fr.fit_height_mm <= expected_front[1]/100.0 + 1e-6


def test_per_size_presets_coverage():
    with pytest.raises(ValueError):
        pf.choose_print_frame("C1717", "front", 1200, 1200, size="XS")
    with pytest.raises(ValueError):
        pf.choose_print_frame("C1717", "front", 1200, 1200, size="5XL")
    for sz in ("S", "M", "L", "XL", "2XL", "3XL", "4XL"):
        res = pf.choose_print_frame("C1717", "front", 1200, 1200, size=sz)
        assert res is not None and res.kind == "front"
    for sku in ("G180", "G185", "G500"):
        for sz in ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL"):
            res = pf.choose_print_frame(sku, "front", 2400, 800, size=sz)
            assert res is not None and res.kind == "middle_chest"


@pytest.mark.parametrize("w,h,box", [
    (900, 300, (735, 556, 530, 177)),
    (900, 600, (793, 556, 414, 276)),
    (899, 600, (760, 514, 481, 321)),
    (800, 800, (760, 514, 481, 481)),
    (700, 1100, (830, 514, 341, 536)),
    (200, 100, (915, 556, 170, 85)),
])
def test_auto_frame_vectors(w, h, box):
    for ivory in (False, True):
        x, y, width, height = box
        assert st.geometry(w, h, ivory, "front", renderer=st.AUTO_FRAME_VERSION) == (
            x, y + 19*ivory, width, height)


@pytest.mark.parametrize("placement", ["front", "left_chest", "right_chest"])
def test_frame_identity(placement):
    listing = "98765"
    renderer = st.AUTO_FRAME_VERSION
    stock = st.PINS["Ivory"]
    job = "sg-" + st.fingerprint(renderer, listing, "pack", "a"*64, "b"*64,
                                 placement, "Ivory", stock, "c"*64)[:40]
    item = dict(placement=placement, pack_id="pack", source_sha256="a"*64, design_sha256="b"*64,
                output_sha256="c"*64, source_job_id=job)
    proof = dict(dispatch=job, shade="Ivory", stock=stock, renderer=renderer)
    if placement == "front":
        st.parse(listing, item, dict(stock_main=proof))
        assert picked_main_anchor.grant(item)["stock_renderer"] == renderer
        with pytest.raises(HTTPException):
            st.parse(listing, item, dict(stock_main={**proof, "renderer": st.COLLAR_CLEAR_VERSION}))
    else:
        with pytest.raises(HTTPException):
            st.parse(listing, item, dict(stock_main=proof))
        with pytest.raises(ValueError):
            st.geometry(900, 300, True, placement, renderer=renderer)


@pytest.mark.parametrize("h,box", [(300, (735, 575, 530, 177)), (600, (793, 575, 414, 276)),
                                  (900, (760, 533, 481, 481))])
def test_verify_and_reject_shifted_or_altered_pixels(h, box):
    master = Image.new("RGBA", (1100, 1400))
    master.paste((0, 0, 0, 255), (121, 392, 1021, 392+h))
    master.putpixel((1, 1399), (1, 1, 1, 2))
    raw = png(master)
    stock = png(Image.new("RGBA", (1888, 1843), "white"))
    payload = dict(master_base64=base64.b64encode(raw).decode(),
                   stock_base64=base64.b64encode(stock).decode())
    proof = dict(shade="Ivory", stock=st.digest(stock), renderer=st.AUTO_FRAME_VERSION)
    x, y, width, height = box
    for change in ("none", "shift", "collar"):
        output = Image.new("RGBA", (2000, 2000), "white")
        top = y + (change == "shift")
        output.paste((0, 0, 0, 255), (x, top, x+width, top+height))
        if change == "collar":
            output.putpixel((1000, 330), (254, 255, 255, 255))
        data = png(output)
        item = dict(stock_main=proof, slot=1, placement="front", design_sha256=st.digest(raw),
                    output_sha256=st.digest(data), pack_id="pack", source_job_id="job")
        if change == "none":
            st.verify("12345", item, dict(payload), data)
            assert item["neck_review"]["box"] == list(box)
            assert item["neck_review"]["policy"] == st.AUTO_FRAME_VERSION
        else:
            with pytest.raises(HTTPException) as exc:
                st.verify("12345", item, dict(payload), data)
            assert exc.value.status_code == 422
