"""Synthetic V4 metadata and exact-original link tests; no live writes."""
import asyncio
import hashlib
from types import SimpleNamespace
import httpx
import pytest
from app.modules.etsy_spy import sms_mockup_sync as v
from app.modules.etsy_spy.sms_mockup_share import verify_public_png

SHA="a"*64
TARGET="11111111-1111-1111-1111-111111111111"
SHOP="Tiktok_McGowanshopdesigns"
NAMES=["Bay","Ivory","White","Pepper","Chambray","Blue Jean","Moss","Denim","Blossom"]

def rows():
    return [SimpleNamespace(garment_code="C1717",pack_id="sp-"+"a"*40,slot=i,
        design_sha256=SHA,source_sha256="b"*64,placement="front",output_sha256=f"{i:064x}",
        native_width=2000,native_height=2000,sms_color_metadata=v.metadata(sku="C1717",slot=i,
        design_sha=SHA,image_sha=f"{i:064x}",color_name=None if i==13 else NAMES[0 if i<=4 else i-4],
        source="generation_plan")) for i in range(1,14)]

def pack():
    return v.project(rows(),SHA)["packs"][0]

def links():
    return {i:{"url":f"https://drive.google.com/uc?export=download&id=verifiedOriginal{i:03}",
        "output_sha256":f"{i:064x}","verified_original":True} for i in range(1,14)}

def test_real_catalog_and_aliases():
    assert {sku:len(c["colors"]) for sku,c in v.catalog()["garments"].items()}=={"C1717":56,"G500":61,"G180":38,"G185":42}
    assert v.resolve_color("C1717","  pepper ")["name"]=="Pepper"
    assert v.template_name("G180","Sport Gray",["Sport Grey"])=="Sport Grey"
    with pytest.raises(ValueError):v.resolve_color("C1717","Sport Gray")
    with pytest.raises(ValueError):v.resolve_color("G500","Pepper")
    with pytest.raises(ValueError):v.template_name("C1717","Bay",["White"])

def test_upload_metadata_sha_contract_and_legacy():
    args=dict(sku="C1717",slot=1,design_sha=SHA,image_sha="c"*64,expected_slots=13)
    raw=dict(role_contract=v.CONTRACT,color_name="Bay",output_sha256="c"*64,design_sha256=SHA)
    assert v.input_metadata(None,**args) is None
    assert v.input_metadata(raw,**args)["color_name"]=="Bay"
    for bad in [dict(raw,output_sha256="d"*64),dict(raw,role_contract="old"),dict(raw,color_name="Natural")]:
        with pytest.raises(ValueError):v.input_metadata(bad,**args)
    with pytest.raises(ValueError):v.input_metadata(raw,**dict(args,expected_slots=10))
    with pytest.raises(ValueError):v.metadata(sku="C1717",slot=13,design_sha=SHA,image_sha="c"*64,color_name="Bay",source="generation_plan")

def test_archived_metadata_never_promoted_to_current():
    for group in (rows(),rows()[:10],rows()[:4]):
        assert v.project(group,SHA)["packs"] == []
    with pytest.raises(ValueError):
        v.plan_chunks({"ready_for_mockup_review":True,"palette_coherent":True,
                       "full_v13":True,"photos":[]},links(),NAMES,target_id=TARGET,shop=SHOP)


def test_anonymous_original_png_stream_no_redirect_escape():
    raw=b"\x89PNG\r\n\x1a\n"+b"fixture"
    sha=hashlib.sha256(raw).hexdigest()
    url="https://drive.google.com/uc?export=download&id=verifiedOriginal001"
    async def run():
        def good(request):
            assert "authorization" not in request.headers
            return httpx.Response(200,headers={"content-type":"image/png"},content=raw)
        async with httpx.AsyncClient(transport=httpx.MockTransport(good)) as c:
            assert await verify_public_png(c,url,sha)==len(raw)
            with pytest.raises(ValueError,match="sha_mismatch"):await verify_public_png(c,url,"f"*64)
            with pytest.raises(ValueError,match="size_limit"):await verify_public_png(c,url,sha,8)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(302,headers={"location":"https://evil.test/image.png"}))) as c:
            with pytest.raises(ValueError,match="unsafe_image_redirect"):await verify_public_png(c,url,sha)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={"content-type":"text/html"},content=b"login"))) as c:
            with pytest.raises(ValueError,match="not_public"):await verify_public_png(c,url,sha)
    asyncio.run(run())
