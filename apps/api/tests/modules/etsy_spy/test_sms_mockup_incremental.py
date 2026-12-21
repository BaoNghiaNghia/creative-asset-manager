"""V4.1 planner: synthetic media and operator evidence only."""
from types import SimpleNamespace
import pytest
from app.modules.etsy_spy import sms_mockup_sync as v
from app.modules.etsy_spy import sms_mockup_incremental as inc

MASTER="a"*64
IDEA="11111111-1111-1111-1111-111111111111"
TARGET="22222222-2222-2222-2222-222222222222"
OPTS=dict(idea_id=IDEA,target_id=TARGET,shop=inc.SHOP,allow_low_resolution=True)
COLORS=["Bay","Ivory","White","Pepper","Chambray","Blue Jean","Moss","Denim","Blossom"]
def pack(slots=(1,2,3,4),color=False,width=1254,master=MASTER):
    rows=[]
    for i in slots:
        sha=f"{i:064x}"
        meta=v.metadata(sku="C1717",slot=i,design_sha=MASTER,image_sha=sha,
            color_name=None if i==13 else COLORS[0 if i<=4 else i-4],source="generation_plan") if color else None
        rows.append(SimpleNamespace(garment_code="C1717",pack_id="sp-"+"a"*40,slot=i,
            design_sha256=MASTER,source_sha256="b"*64,placement="front",output_sha256=sha,
            native_width=width,native_height=width,sms_color_metadata=meta))
    return v.project(rows,master)["packs"]
def links(slots):
    return {i:{"url":f"https://drive.google.com/uc?export=download&id=verifiedOriginal{i:03}",
        "output_sha256":f"{i:064x}","verified_original":True} for i in slots}
def live(count=0,colors=None,choices=(),gallery=None):
    return {"files":[{"position":i,"file":f"sms_{i}.png"} for i in range(1,count+1)],
            "gallery":gallery,"colors":colors,"color_choices":list(choices)}


@pytest.mark.parametrize("size", [1, 4, 10, 13])
def test_no_inferred_plan_even_with_historical_color_data(size):
    assert pack(range(1,size+1), color=True) == []
    assert pack(range(1,size+1), color=False) == []


def test_invalid_snapshot_and_receipt_boundaries():
    for bad in (live(11), live(1,{"2":"Moss"}), live(2, choices=["Moss","moss"]),
                live(1,gallery=2), dict(live(2),files=[{"position":i,"file":"same"} for i in (1,2)])):
        with pytest.raises(ValueError):
            inc.snapshot(bad)
    with pytest.raises(ValueError):
        inc.record({}, "bogus", live(), outcome="applied")
