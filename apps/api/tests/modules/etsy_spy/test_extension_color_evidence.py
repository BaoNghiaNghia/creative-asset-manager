from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.modules.etsy_spy import extension_color_evidence as ext, sms_color_v3 as v3
from app.modules.etsy_spy.listing_images import listing_image_router
from app.modules.etsy_spy.model import EtsySpyAgent, EtsySpyPicked, EtsySpyListingImage, EtsySpyListingImageDeletion
from app.modules.etsy_spy.service import create_agent
from app.modules.etsy_spy.sms_mockup_sync import catalog, CONTRACT, row_metadata, metadata

TENANT="fixture"
LISTING="1234567890"
PACK="sp-"+"a"*40
JOB="sg-"+"b"*40
SHA="1"*64
DESIGN="2"*64
SOURCE="3"*64

def wire(contract=None, **kw):
    d=dict(listing_id=LISTING,pack_id=PACK,slot=1,garment_code="C1717",
        expected_slots=13,sha256=SHA,design_sha256=DESIGN,source_sha256=SOURCE,
        source_job_id=JOB,placement="front_center",saved_sidecar_verified=True,
        image_metadata_schema=ext.WIRE_SCHEMA,image_role="on_body_hero",
        sms_product_id=catalog()["garments"]["C1717"]["product_id"],
        color_name="Black",color_hex="#25282A",color_source="sms_product_information_snapshot",
        color_match_status="catalog_matched_not_pixel_verified")
    if contract is not None:d["role_contract"]=contract
    return {**d,**kw}

def make_claim(d):
    return ext.claim(d,sku=d["garment_code"],slot=d["slot"],image_sha=d["sha256"],
        design_sha=d["design_sha256"],source_sha=d["source_sha256"],
        source_job=d["source_job_id"],expected_slots=d["expected_slots"])

def image_row(**kw):
    d=dict(tenant_id=TENANT,listing_key=LISTING,pack_id=PACK,slot=1,
        garment_code="C1717",placement="front_center",design_sha256=DESIGN,
        output_sha256=SHA,source_sha256=SOURCE,source_job_id=JOB,
        thumbnail_sha256="4"*64,drive_folder_id="fixture_folder",
        drive_thumbnail_folder_id="fixture_thumb_folder",drive_file_id="fixture_file",
        drive_thumbnail_id="fixture_thumb",native_width=1254,native_height=1254)
    return EtsySpyListingImage(**{**d,**kw})

def test_legacy_display_only_then_explicit_contract_upgrade():
    row=image_row(sms_color_metadata=make_claim(wire()))
    assert v3.display(row)["name"]=="Black"
    assert v3.display(row)["status"]=="planned"
    assert row_metadata(row) is None
    row.sms_color_metadata=ext.merge(row,make_claim(wire(CONTRACT)))
    assert row_metadata(row)["color_name"]=="Black"
    assert row_metadata(row)["color_source"]=="generation_plan"
    v3.set_assignment(row,"Pepper")
    assert v3.display(row)["name"]=="Pepper"
    assert ext.merge(row,make_claim(wire(CONTRACT)))==row.sms_color_metadata
    assert row.sms_color_metadata["extension_plan"]["color_name"]=="Black"
    with pytest.raises(ValueError):
        ext.merge(row,make_claim(wire(CONTRACT,color_name="White",color_hex="#ffffff")))
    row.output_sha256="f"*64
    assert ext.row_plan(row) is None

def test_strict_color_and_role_binding():
    for value in (wire(color_hex="#ffffff"),wire(sms_product_id="wrong"),
                  wire(source_job_id="cam-image-wd-123"),
                  wire(CONTRACT,image_role="folded_main"),
                  wire(CONTRACT,expected_slots=10),
                  wire(slot=13,image_role="multi_color_infographic")):
        with pytest.raises(ValueError): make_claim(value)

def test_batch_preview_apply_acl_and_no_overwrite():
    from app.modules.processing.model import ProcessingJobModel
    eng=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
    Base.metadata.create_all(eng,tables=[EtsySpyAgent.__table__,EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__,EtsySpyListingImageDeletion.__table__,ProcessingJobModel.__table__])
    with Session(eng) as db:
        db.add(EtsySpyPicked(tenant_id=TENANT,listing_key=LISTING))
        db.add(image_row())
        db.commit()
        agent,token=create_agent(db,TENANT,"CAM Image Agent / fixture")
        other,other_token=create_agent(db,"other","CAM Image Agent / other")
        scout,scout_token=create_agent(db,TENANT,"Scout")
        aid,oid,sid=agent.id,other.id,scout.id
    app=FastAPI();app.include_router(listing_image_router)
    def session():
        with Session(eng) as db:yield db
    app.dependency_overrides[get_db]=session
    def req(client,agent_id,token,items,apply=False):
        return client.post("/image-agents/"+agent_id+"/listing-color-metadata",
            json={"items":items,"apply":apply},headers={"Authorization":"Bearer "+token})
    with TestClient(app) as c:
        assert req(c,aid,"x"*64,[wire()]).status_code==401
        assert req(c,sid,scout_token,[wire()]).status_code==403
        assert req(c,oid,other_token,[wire()],True).json()["results"][0]["status"]=="missing_or_deleted"
        assert req(c,aid,token,[wire(saved_sidecar_verified=False)],True).json()["results"][0]["status"]=="invalid"
        assert req(c,aid,token,[wire(sha256="f"*64)],True).json()["results"][0]["status"]=="missing_or_stale"
        assert req(c,aid,token,[wire(CONTRACT)]).json()["results"][0]["status"]=="would_save"
        with Session(eng) as db:
            assert db.get(EtsySpyListingImage,(TENANT,LISTING,PACK,1)).sms_color_metadata is None
        a=req(c,aid,token,[wire(CONTRACT)],True)
        assert a.status_code==200,a.text
        assert a.json()["results"][0]["status"]=="saved"
        assert a.json()["sms_written"] is False
        assert req(c,aid,token,[wire(CONTRACT)],True).json()["results"][0]["status"]=="already_saved"
        with Session(eng) as db:
            row=db.get(EtsySpyListingImage,(TENANT,LISTING,PACK,1))
            v3.set_assignment(row,"Pepper");db.commit()
        assert req(c,aid,token,[wire(CONTRACT,color_name="White",color_hex="#ffffff")],True).json()["results"][0]["status"]=="conflict"
        with Session(eng) as db:
            row=db.get(EtsySpyListingImage,(TENANT,LISTING,PACK,1))
            assert v3.display(row)["name"]=="Pepper"
            assert row.output_sha256==SHA
    eng.dispose()
