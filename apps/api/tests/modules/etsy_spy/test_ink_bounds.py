"""Regression coverage for shared Etsy ink geometry, including noisy native PNGs."""
import asyncio
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw

from app.common.utils.ink_bounds import native_fit, visible_ink_bounds


def png(im):
    buffer = BytesIO()
    im.save(buffer, "PNG")
    return buffer.getvalue()


def cabin():
    # Synthetic alpha distribution, no customer imagery. White type below
    # the cabin and a faint, isolated, low-mass patch below the type.
    im = Image.new("RGBA", (864, 1152))
    pen = ImageDraw.Draw(im)
    pen.rectangle((11, 300, 851, 780), fill=(30, 40, 50, 255))
    pen.line((200, 370, 440, 263, 650, 370), fill=(240, 240, 240, 20))
    pen.rectangle((112, 820, 755, 888), fill=(255, 255, 248, 155))
    pen.line((135, 889, 730, 889), fill=(250, 245, 240, 4))
    pen.rectangle((720, 1008, 767, 1055), fill=(64, 44, 30, 65))
    pen.point((0, 1), fill=(1, 2, 3, 2))
    pen.point((861, 1151), fill=(1, 2, 3, 2))
    return im


def test_fit_is_lossless_stable_and_independent_of_asymmetric_padding():
    im = cabin()
    raw = png(im)
    box, view = native_fit(raw, preview=True)
    assert im.getchannel("A").getbbox() == (0, 1, 862, 1152)
    assert box == (11, 263, 852, 890)
    assert native_fit(raw) == (box, raw)
    result = Image.open(BytesIO(view))
    assert result.tobytes() == im.crop(box).tobytes()
    assert native_fit(view, preview=True) == ((0, 0, *result.size), view)
    larger = Image.new("RGBA", (1600, 1800))
    larger.paste(im, (451, 77))
    shifted, second = native_fit(png(larger), preview=True)
    assert shifted == (462, 340, 1303, 967)
    assert view == second


@pytest.mark.parametrize("opacity", [1, 7, 30, 255])
def test_pale_design_and_edge_touching_ink(opacity):
    band = Image.new("L", (500, 800))
    ImageDraw.Draw(band).rectangle((0, 90, 239, 799), fill=opacity)
    assert visible_ink_bounds(band) == (0, 90, 240, 800)


def test_do_not_drop_detached_light_subtitle_or_opaque_punctuation():
    band = Image.new("L", (1000, 1000))
    draw = ImageDraw.Draw(band)
    draw.rectangle((50, 100, 899, 550), fill=255)
    draw.line((300, 800, 730, 800), fill=12)
    draw.point((950, 400), fill=255)
    assert visible_ink_bounds(band) == (50, 100, 951, 801)


def test_no_visible_artwork_and_non_native_inputs():
    assert visible_ink_bounds(Image.new("L", (512, 512))) is None
    for mode, color in [("RGBA", "white"), ("RGBA", (0, 0, 0, 0)), ("RGB", "white")]:
        raw = png(Image.new(mode, (300, 300), color))
        assert native_fit(raw, preview=True)[1] == raw
    with pytest.raises(ValueError):
        visible_ink_bounds(Image.new("RGB", (300, 300)))


def test_private_view_opt_in_does_not_replace_master_or_skip_acl(monkeypatch):
    from app.modules.etsy_spy import image_agent as agent, imagegen_drive as drive
    raw = png(cabin())
    calls = []

    def authorized(job, asset, tenant, db):
        if tenant != "one":
            raise HTTPException(404)
        return dict(output_sha256=sha256(raw).hexdigest(), artwork_kind="native_master_v2",
                    drive_file_id="fixture")

    async def read(**kwargs):
        calls.append(kwargs["sha256"])
        return raw

    monkeypatch.setattr(agent, "_private_drive_design", authorized)
    monkeypatch.setattr(drive, "read_design_from_drive", read)

    def view(tenant, fit=None):
        return asyncio.run(agent.view_design_original(
            "job", "asset", SimpleNamespace(active_tenant_id=tenant),
            SimpleNamespace(rollback=lambda: None), fit=fit))

    assert view("one").body == raw
    preview = view("one", "ink")
    assert preview.body == native_fit(raw, preview=True)[1]
    assert preview.headers["cache-control"] == "private, no-store"
    with pytest.raises(HTTPException) as denied:
        view("two", "ink")
    assert denied.value.status_code == 404
    assert calls == [sha256(raw).hexdigest()] * 2


def test_master_and_placement_share_bounds_and_sha():
    from app.modules.muse_bridge.fabric_video_compositor import _native_rgba
    from app.modules.image_orchestrator.v7_fresh_plan import sizing
    original = png(cabin())
    fitted = native_fit(original, preview=True)[1]
    layer, master_sha = _native_rgba(original)
    assert master_sha == sha256(original).hexdigest()
    assert layer.tobytes() == Image.open(BytesIO(fitted)).tobytes()
    before = sizing(native_fit(original)[0], "M")
    after = sizing(native_fit(fitted)[0], "M")
    for key in ("selectedWidthMm", "selectedHeightMm", "measuredAspectRatio"):
        assert before[key] == after[key]


def test_stock_fit_rejects_shifted_pixels_and_legacy_renderer():
    import base64
    from app.modules.etsy_spy import picked_stock as st, picked_neck, picked_main_anchor

    master = Image.new("RGBA", (864, 1152))
    master.paste((0, 0, 0, 255), (11, 263, 852, 892))
    master.putpixel((0, 1), (255, 255, 255, 2))
    master.putpixel((861, 1151), (255, 255, 255, 2))
    master.paste((15, 16, 17, 78), (720, 1008, 768, 1056))
    raw = png(master)
    stock = png(Image.new("RGBA", (1888, 1843), "white"))
    payload = dict(master_base64=base64.b64encode(raw).decode(),
                   stock_base64=base64.b64encode(stock).decode())
    assert st.geometry(841, 629, True, "front") == (650, 528, 700, 524)
    assert st.geometry(841, 629, False, "left_chest") == (1132, 531, 256, 191)
    assert st.geometry(841, 629, False, "right_chest") == (612, 531, 256, 191)
    output = Image.new("RGBA", (2000, 2000), "white")
    output.paste((0, 0, 0, 255), (650, 528, 1350, 1052))
    renderer = dict(shade="Ivory", stock=st.digest(stock), renderer=st.FIT_VERSION)
    item = dict(stock_main=renderer, slot=1, placement="front", design_sha256=st.digest(raw),
                output_sha256=st.digest(png(output)), pack_id="pack", source_job_id="job")
    st.verify("12345", item, dict(payload), png(output))
    assert item["neck_review"]["policy"] == st.FIT_VERSION
    assert item["neck_review"]["box"] == [650, 528, 700, 524]
    assert picked_main_anchor.grant(item)["stock_renderer"] == st.FIT_VERSION
    old = dict(item, stock_main=dict(renderer, renderer=st.VERSION))
    assert "stock_renderer" not in picked_main_anchor.grant(old)
    assert not picked_neck.verified("12345", old)
    with pytest.raises(HTTPException):
        st.verify("12345", old, dict(payload), png(output))
    output.putpixel((650, 528), (255, 255, 255, 255))
    with pytest.raises(HTTPException):
        st.verify("12345", item, dict(payload), png(output))


def test_stock_receipt_must_identify_renderer():
    from app.modules.etsy_spy import picked_stock as st
    listing = "12345"
    item = dict(placement="front", pack_id="pack", source_sha256="a"*64,
                design_sha256="b"*64, output_sha256="c"*64)
    stock = st.PINS["Ivory"]
    job = "sg-" + st.fingerprint(st.FIT_VERSION, listing, "pack", "a"*64, "b"*64,
                                 "front", "Ivory", stock, "c"*64)[:40]
    item["source_job_id"] = job
    proof = dict(dispatch=job, shade="Ivory", stock=stock, renderer=st.FIT_VERSION)
    st.parse(listing, item, dict(stock_main=proof))
    assert item["stock_main"] == proof
    for bad in (None, st.VERSION, "unknown"):
        with pytest.raises(HTTPException):
            st.parse(listing, item, dict(stock_main=dict(proof, renderer=bad)))


def test_stock_ink_v3_reduces_by_15_percent_and_top_aligns_uniformly():
    import base64
    from app.modules.etsy_spy import picked_stock as st, picked_main_anchor

    # Cabin visible ink is 841 x 629 -> 15% smaller than 700 x 524 is 595 x 445, top-aligned at y=435 (Ivory) or y=416 (standard)
    assert st.geometry(841, 629, True, "front", renderer=st.TOP_FIT_VERSION) == (703, 435, 595, 445)
    assert st.geometry(841, 629, False, "front", renderer=st.TOP_FIT_VERSION) == (703, 416, 595, 445)
    # Tall 3:4, square 1:1, wide 3:1, and small 500x300 designs all share the exact same top y below the collar
    for w, h in ((900, 1200), (1000, 1000), (1500, 500), (500, 300)):
        x_std, y_std, W_std, H_std = st.geometry(w, h, False, "front", renderer=st.TOP_FIT_VERSION)
        x_iv, y_iv, W_iv, H_iv = st.geometry(w, h, True, "front", renderer=st.TOP_FIT_VERSION)
        assert y_std == 416 and y_iv == 435
        assert (x_std, W_std, H_std) == (x_iv, W_iv, H_iv)
        assert abs((x_std + W_std / 2) - 1000) <= 0.5
        _, _, W_v2, H_v2 = st.geometry(w, h, False, "front", renderer=st.FIT_VERSION)
        assert abs(W_std - round(W_v2 * 0.85)) <= 1
        assert abs(H_std - round(H_v2 * 0.85)) <= 1

    # Chest placements also shrink 15% and top-align uniformly at y=482 (standard) or y=501 (Ivory)
    assert st.geometry(841, 629, False, "left_chest", renderer=st.TOP_FIT_VERSION) == (1151, 482, 218, 163)
    assert st.geometry(841, 629, True, "left_chest", renderer=st.TOP_FIT_VERSION) == (1151, 501, 218, 163)
    assert st.geometry(841, 629, False, "right_chest", renderer=st.TOP_FIT_VERSION) == (631, 482, 218, 163)

    # Full pixel verification + main_anchor grant + receipt binding for C1717_STOCK_INK_3
    master = Image.new("RGBA", (864, 1152))
    master.paste((0, 0, 0, 255), (11, 263, 852, 892))
    raw = png(master)
    stock = png(Image.new("RGBA", (1888, 1843), "white"))
    payload = dict(master_base64=base64.b64encode(raw).decode(),
                   stock_base64=base64.b64encode(stock).decode())
    output = Image.new("RGBA", (2000, 2000), "white")
    output.paste((0, 0, 0, 255), (703, 435, 703 + 595, 435 + 445))
    renderer = dict(shade="Ivory", stock=st.digest(stock), renderer=st.TOP_FIT_VERSION)
    item = dict(stock_main=renderer, slot=1, placement="front", design_sha256=st.digest(raw),
                output_sha256=st.digest(png(output)), pack_id="pack", source_job_id="job")
    st.verify("12345", item, dict(payload), png(output))
    assert item["neck_review"]["policy"] == st.TOP_FIT_VERSION
    assert item["neck_review"]["box"] == [703, 435, 595, 445]
    assert picked_main_anchor.grant(item)["stock_renderer"] == st.TOP_FIT_VERSION

    listing = "12345"
    p_item = dict(placement="front", pack_id="pack", source_sha256="a"*64,
                  design_sha256="b"*64, output_sha256="c"*64)
    pin_iv = st.PINS["Ivory"]
    job_v3 = "sg-" + st.fingerprint(st.TOP_FIT_VERSION, listing, "pack", "a"*64, "b"*64,
                                    "front", "Ivory", pin_iv, "c"*64)[:40]
    p_item["source_job_id"] = job_v3
    proof_v3 = dict(dispatch=job_v3, shade="Ivory", stock=pin_iv, renderer=st.TOP_FIT_VERSION)
    st.parse(listing, p_item, dict(stock_main=proof_v3))
    assert p_item["stock_main"] == proof_v3


def test_stock_ink_v4_expands_collar_clearance_and_preserves_pixel_parity():
    import base64
    from app.modules.etsy_spy import picked_stock as st, picked_main_anchor

    # Cabin visible ink 841 x 629 -> 595 x 445, top-aligned at y=488 (standard) or y=507 (Ivory)
    assert st.geometry(841, 629, False, "front", renderer=st.COLLAR_CLEAR_VERSION) == (703, 488, 595, 445)
    assert st.geometry(841, 629, True, "front", renderer=st.COLLAR_CLEAR_VERSION) == (703, 507, 595, 445)
    for w, h in ((900, 1200), (1000, 1000), (1500, 500), (500, 300)):
        x_std, y_std, W_std, H_std = st.geometry(w, h, False, "front", renderer=st.COLLAR_CLEAR_VERSION)
        x_iv, y_iv, W_iv, H_iv = st.geometry(w, h, True, "front", renderer=st.COLLAR_CLEAR_VERSION)
        assert y_std == 488 and y_iv == 507
        assert (x_std, W_std, H_std) == (x_iv, W_iv, H_iv)
        assert y_iv + H_iv <= 1650

    assert st.geometry(841, 629, False, "left_chest", renderer=st.COLLAR_CLEAR_VERSION) == (1151, 554, 218, 163)
    assert st.geometry(841, 629, True, "left_chest", renderer=st.COLLAR_CLEAR_VERSION) == (1151, 573, 218, 163)
    assert st.geometry(841, 629, False, "right_chest", renderer=st.COLLAR_CLEAR_VERSION) == (631, 554, 218, 163)

    master = Image.new("RGBA", (864, 1152))
    master.paste((0, 0, 0, 255), (11, 263, 852, 892))
    raw = png(master)
    stock = png(Image.new("RGBA", (1888, 1843), "white"))
    payload = dict(master_base64=base64.b64encode(raw).decode(),
                   stock_base64=base64.b64encode(stock).decode())
    output = Image.new("RGBA", (2000, 2000), "white")
    output.paste((0, 0, 0, 255), (703, 507, 703 + 595, 507 + 445))
    renderer = dict(shade="Ivory", stock=st.digest(stock), renderer=st.COLLAR_CLEAR_VERSION)
    item = dict(stock_main=renderer, slot=1, placement="front", design_sha256=st.digest(raw),
                output_sha256=st.digest(png(output)), pack_id="pack", source_job_id="job")
    st.verify("12345", item, dict(payload), png(output))
    assert item["neck_review"]["policy"] == st.COLLAR_CLEAR_VERSION
    assert item["neck_review"]["box"] == [703, 507, 595, 445]
    assert picked_main_anchor.grant(item)["stock_renderer"] == st.COLLAR_CLEAR_VERSION

    listing = "12345"
    p_item = dict(placement="front", pack_id="pack", source_sha256="a"*64,
                  design_sha256="b"*64, output_sha256="c"*64)
    pin_iv = st.PINS["Ivory"]
    job_v4 = "sg-" + st.fingerprint(st.COLLAR_CLEAR_VERSION, listing, "pack", "a"*64, "b"*64,
                                    "front", "Ivory", pin_iv, "c"*64)[:40]
    p_item["source_job_id"] = job_v4
    proof_v4 = dict(dispatch=job_v4, shade="Ivory", stock=pin_iv, renderer=st.COLLAR_CLEAR_VERSION)
    st.parse(listing, p_item, dict(stock_main=proof_v4))
    assert p_item["stock_main"] == proof_v4
