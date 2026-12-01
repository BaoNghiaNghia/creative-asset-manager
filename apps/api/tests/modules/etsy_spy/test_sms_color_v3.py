import hashlib
from types import SimpleNamespace
import pytest
from app.modules.etsy_spy import sms_color_v3 as c, sms_mockup_sync as sms
from app.modules.etsy_spy import garment_color_observation as g

def row(slot=1,meta=None,obs=None,sku="C1717"):
    return SimpleNamespace(garment_code=sku,slot=slot,design_sha256="a"*64,
        output_sha256="b"*64,thumbnail_sha256="c"*64,sms_color_metadata=meta,
        garment_color_observation=obs)

def test_catalog_is_sms_authority_and_g185_hex_fixed():
    assert {sku:len(c.palette(sku)) for sku in c.references()["garments"]}=={"C1717":56,"G500":61,"G180":38,"G185":42}
    assert len(c.print_palette())==36
    assert sum(bool(x["referenceUrl"]) for sku in c.references()["garments"] for x in c.palette(sku))==195
    assert sms.resolve_color("G185","Red")["hex"]=="#D50032"
    assert sms.resolve_color("G185","Gold")["hex"]=="#EEAD1A"
    assert sms.resolve_color("G185","Graphite Heather")["hex"]=="#75787B"

def test_display_plan_not_hidden_and_operator_override_preserves_provenance():
    m=sms.metadata(sku="C1717",slot=1,design_sha="a"*64,image_sha="b"*64,color_name="Black",source="muse_worker_reported")
    r=row(meta=m)
    assert c.display(r)["name"]=="Black"
    assert c.display(r)["status"]=="planned"
    old=c.revision(r)
    c.set_assignment(r,"Pepper")
    assert c.revision(r)!=old
    assert c.base_metadata(r.sms_color_metadata)==m
    assert c.display(r)["status"]=="verified"
    assert c.display(r)["name"]=="Pepper"
    assert sms.row_metadata(r)["color_name"]=="Pepper"
    assert sms.row_metadata(r)["color_source"]=="operator_verified"
    r.output_sha256="d"*64
    assert c.assignment(r) is None
    assert c.display(r)["name"] is None

def test_legacy_manual_color_not_falsely_declared_v13():
    r=row(slot=4)
    c.set_assignment(r,"Ivory")
    assert c.display(r)["name"]=="Ivory"
    assert sms.row_metadata(r) is None
    with pytest.raises(ValueError):c.set_assignment(row(slot=13),"Black")
    with pytest.raises(ValueError):c.set_assignment(row(),"Sport Gray")

def test_old_observation_remains_valid_for_unchanged_sku():
    r=row()
    o=g._base("C1717",1,r.output_sha256,r.output_sha256,"original")
    o["palette_sha256"]="ea073469511464943a10a911825ab733ab62342aee6ddcc897e38e2745b2b89e"
    r.garment_color_observation=o
    assert g.row_observation(r)==o
    r2=row(sku="G185",obs={**o,"garment_code":"G185"})
    assert g.row_observation(r2) is None

def test_operator_endpoint_requires_acl_sha_and_revision():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from app.core.database import Base,get_db
    from app.modules.authorization.principal import require_authenticated_principal
    from app.modules.auth_persistence.model import AuthAuditEventModel
    from app.modules.etsy_spy.listing_images import listing_image_router
    from app.modules.etsy_spy.model import EtsySpyPicked as Picked,EtsySpyListingImage as Gallery
    engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(engine,tables=[Picked.__table__,Gallery.__table__,AuthAuditEventModel.__table__])
    principal=SimpleNamespace(active_tenant_id="fixture",user_id="operator",
        effective_permissions=frozenset({"etsy_spy.read"}),platform_admin=False,navigation_modules=frozenset({"etsy-spy"}))
    pack="sp-"+"a"*40;listing="1234567890"
    with Session(engine) as db:
        db.add(Picked(tenant_id="fixture",listing_key=listing))
        db.add(Gallery(tenant_id="fixture",listing_key=listing,pack_id=pack,slot=1,garment_code="C1717",
            placement="front",design_sha256="a"*64,output_sha256="b"*64,source_sha256="c"*64,
            thumbnail_sha256="d"*64,drive_folder_id="fixture_folder",drive_thumbnail_folder_id="fixture_thumb_folder",
            drive_file_id="fixture_file",drive_thumbnail_id="fixture_thumb"))
        db.commit()
    app=FastAPI();app.include_router(listing_image_router)
    def session():
        with Session(engine) as db:yield db
    app.dependency_overrides[get_db]=session
    app.dependency_overrides[require_authenticated_principal]=lambda:principal
    with TestClient(app) as client:
        path=f"/listings/{listing}/listing-images/{pack}/1/color"
        body={"confirm":True,"output_sha256":"b"*64,"expected_color_revision":sms.digest(None),"color_name":"Black"}
        assert client.get("/listing-image-colors/C1717").status_code==200
        assert client.post(path,json=body).status_code==403
        principal.effective_permissions=frozenset({"etsy_spy.read","etsy_spy.manage"})
        assert client.post(path,json=body,headers={"Sec-Fetch-Site":"cross-site"}).status_code==415
        assert client.post(path,json={**body,"output_sha256":"e"*64}).status_code==409
        assert client.post(path,json={**body,"color_name":"Sport Gray"}).status_code==422
        done=client.post(path,json=body)
        assert done.status_code==200,done.text
        assert done.json()["colorDisplay"]["name"]=="Black"
        assert client.post(path,json=body).status_code==409
        principal.active_tenant_id="other"
        assert client.post(path,json=body).status_code==404
    engine.dispose()

def test_cam_lock_exact_source_v10_and_nine_allowed_colors():
    pool=[x["name"] for x in c.print_palette()]
    names=pool[:9]
    ids=[k for n in names for k,v in c.BASE_IDS.items() if v==n]
    cm={"version":c.ALGORITHM,"output_sha256":"a"*64,"eligible_colors":ids,"unsafe_colors":[]}
    plan=c.new_plan("a"*64,cm)
    assert plan["mode"]=="cam_locked"
    assert plan["roleColors"]["1"]==names[0]
    assert plan["roleColors"]["4"]==names[0]
    assert plan["roleColors"]["12"]==names[-1]
    assert plan["roleColors"]["13"] is None
    with pytest.raises(ValueError):c.check_role(plan,1,names[1])
    with pytest.raises(ValueError):c.select_worker_plan(plan,names)
    assert c.new_plan("b"*64,cm)["mode"]=="needs_worker_selection"

def test_worker_selection_requires_nine_and_exact_sms_pool():
    p=c.new_plan("a"*64,None)
    with pytest.raises(ValueError):c.check_role(p,1,"Black")
    with pytest.raises(ValueError):c.select_worker_plan(p,["Black"]*9)
    names=[x["name"] for x in p["allowedColors"]][:9]
    with pytest.raises(ValueError):c.select_worker_plan(p,names[:-1]+["Topaz Blue"])
    locked=c.select_worker_plan(p,names)
    c.check_role(locked,1,names[0])
    c.check_role(locked,13,None)
    with pytest.raises(ValueError):c.check_role(locked,5,names[0])
