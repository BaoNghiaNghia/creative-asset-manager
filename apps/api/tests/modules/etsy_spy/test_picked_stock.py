"""Small synthetic fixtures. Neither Drive nor the image generator is contacted."""
import base64
import io
from datetime import timedelta

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image
from test_etsy_spy import scenario
from test_picked_native_approval import prepare, remote

from app.modules.etsy_spy import internal_review as ir, picked_fleet as pf
from app.modules.etsy_spy import picked_native_approval as au, picked_stock as st, picked_neck as neck
from app.modules.etsy_spy.model import EtsySpyAgent


def encoded(im):
    f = io.BytesIO()
    im.save(f, format="PNG")
    return f.getvalue()


def test_fractional_pixel_area():
    a = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint16)
    assert st.areas(a, 2, 1).tolist() == [[17, 25]]
    assert st.areas(a, 3, 2).tolist() == (a*6).tolist()


def test_pixel_guard_checks_whole_asset():
    bg = Image.new("RGBA", (1888, 1843), "white")
    design = Image.new("RGBA", (22, 22))
    design.paste((0, 0, 0, 255), (1, 1, 21, 21))
    out = Image.new("RGBA", (2000, 2000), "white")
    out.paste((0, 0, 0, 255), (990, 780, 1010, 800))
    photo, ink = encoded(bg), encoded(design)
    data = dict(stock_base64=base64.b64encode(photo).decode(), master_base64=base64.b64encode(ink).decode())
    item = dict(stock_main=dict(shade="Ivory", stock=st.digest(photo), renderer=st.VERSION), placement="front",
        design_sha256=st.digest(ink), output_sha256=st.digest(encoded(out)), pack_id="p", source_job_id="j")
    st.verify("12345", item, dict(data), encoded(out))
    assert item["neck_review"]["box"] == [990, 780, 20, 20]
    for xy in [(1000, 220), (996, 781), (0, 0)]:
        other = out.copy()
        other.putpixel(xy, (71, 23, 189, 255))
        with pytest.raises(HTTPException):
            st.verify("12345", item, dict(data), encoded(other))
    with pytest.raises(HTTPException):
        st.verify("12345", item, dict(data, master_base64=data["stock_base64"]), encoded(out))


@pytest.mark.parametrize("side", [False, True])
def test_fenced_stock_replace(scenario, monkeypatch, tmp_path, side):
    _, db, t, key, row, receive = prepare(scenario, monkeypatch, tmp_path)
    old = receive(1)
    _, _, first, stamp, _ = au.inspect(db, t, key)
    au.publish(db, t, key, stamp, remote(first))
    d = dict(row.payload_json)
    d.pop("view", None)
    slot = d["slot"] if side else 1
    assert not side or slot != 1
    dispatch = "sg-" + "b"*40
    ticket = "4"*48
    scope = st.fingerprint(key, d["pack"], *d["saved"]["1"][2:])
    monkeypatch.setattr(neck, "TENANT", t)
    monkeypatch.setattr(st, "REQUIRED", t)
    monkeypatch.setattr(neck, "TARGETS", (scope,))
    monkeypatch.setattr(st, "HOLDS", {st.fingerprint(scope, dispatch, str(slot))})
    d.update(state="review", reason="unconfirmed", child=dispatch, slot=slot,
        render_policy=pf.SKILL_ONLY, token_hash=pf.proof(ticket), picked_ten_plan=dict(shades=["Ivory"]))
    if not side:
        d["neck_revision"] = scope
    row.payload_json = d
    send = pf.record(db, t, pf.SEND, dispatch, dict(plan=row.id, listing=key, slot=slot))
    send.claimed_by = row.claimed_by
    db.commit()
    agent = db.get(EtsySpyAgent, row.claimed_by)
    b = encoded(Image.new("RGBA", (2000, 2000), "green"))
    digest = st.digest(b)
    sku = st.PINS["Ivory"]
    job = "sg-" + st.fingerprint(st.VERSION, key, d["pack"], d["source"], d["design"],
        d["placement"], "Ivory", sku, digest)[:40]
    data = dict(kind="picked_preview", listing_id=key, pack_id=d["pack"], slot=1,
        source_sha256=d["source"], design_sha256=d["design"], garment_code="C1717",
        placement=d["placement"], source_job_id=job, fleet_ticket=ticket,
        output_sha256=digest, png_base64=base64.b64encode(b).decode(),
        stock_main=dict(dispatch=dispatch, renderer=st.VERSION, stock=sku, shade="Ivory"),
        review_only=True, print_ready=False)
    for bad in (dict(fleet_ticket="a"*48), dict(neck_review={}), dict(source_job_id=dispatch),
                dict(stock_main=dict(data["stock_main"], shade="Brick")), dict()):
        with pytest.raises(HTTPException):
            ir.receive(db, agent, {**data, **bad})
        db.rollback()
    # Isolate the ownership and publishing transaction from the pixel unit test above.
    def verified(k, item, _, png):
        assert png == b
        item["neck_review"] = dict(policy=st.VERSION, id=job, listing=key, pack=d["pack"],
            slot=1, placement=d["placement"], design=d["design"], output=digest, stock=sku,
            neck="8"*64, differences=0, brand="COMFORT COLORS", passed=True)
    monkeypatch.setattr(st, "verify", verified)
    monkeypatch.setattr(pf.colors10, "attach", lambda *args: None)
    result = ir.receive(db, agent, data)
    receipt = db.get(pf.Job, result["review_id"])
    receipt.created_at = pf.utcnow()-timedelta(minutes=2)
    db.commit()
    assert key in au.pending(db, t)
    _, _, batch, stamp, _ = au.inspect(db, t, key)
    assert len(batch) == 1 and row.payload_json["saved"]["1"][3] == old
    au.publish(db, t, key, stamp, remote(batch))
    assert row.payload_json["saved"]["1"][2:] == [job, digest]
    assert row.payload_json["neck_previous"]["output_sha256"] == old
    assert key not in au.pending(db, t)
    if side:
        for field in ("state", "slot", "child", "reason", "token_hash"):
            assert row.payload_json[field] == d[field]

        # A late receipt for that role still has to enter the approval queue.
        late = encoded(Image.new("RGB", (1254, 1254), "navy"))
        other = {**data, "slot": slot, "source_job_id": dispatch,
                 "png_base64": base64.b64encode(late).decode(), "output_sha256": st.digest(late)}
        other.pop("stock_main")
        ack = ir.receive(db, agent, other)
        db.get(pf.Job, ack["review_id"]).created_at = pf.utcnow()-timedelta(minutes=2)
        db.commit()
        assert au.pending(db, t) == [key]
        _, _, pending, _, _ = au.inspect(db, t, key)
        assert [i["slot"] for _, i in pending] == [slot]


@pytest.mark.parametrize("ink_value,risk", [(0, None), (240, "low_contrast")])
def test_exact_composite_still_requires_visible_ink(ink_value, risk):
    # Both composites pass pixel equality. Pale lettering is held for comparison.
    design = Image.new("RGBA", (22, 22))
    output = Image.new("RGBA", (2000, 2000), "white")
    color = (ink_value, ink_value, ink_value, 255)
    design.paste(color, (1, 1, 21, 21))
    output.paste(color, (990, 780, 1010, 800))
    photo = encoded(Image.new("RGBA", (1888, 1843), "white"))
    ink, png = encoded(design), encoded(output)
    item = dict(stock_main=dict(shade="Ivory", stock=st.digest(photo), renderer=st.VERSION),
                placement="front", design_sha256=st.digest(ink), output_sha256=st.digest(png),
                pack_id="p", source_job_id="j")
    st.verify("12345", item, dict(stock_base64=base64.b64encode(photo).decode(),
              master_base64=base64.b64encode(ink).decode()), png)
    assert item.get("print_risk") == risk
