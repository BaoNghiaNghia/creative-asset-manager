from __future__ import annotations

from datetime import datetime, timezone

from test_etsy_spy import scenario
from test_picked_fleet import setup

from app.modules.etsy_spy import picked_fleet as pf
from app.modules.etsy_spy.garment_bundles import (
    GARMENT_CATALOG,
    garment_has_verified_vertical_video,
    merge_target_garments,
    normalize_garments,
    pack_id_for,
    plan_entity_id,
    project_picked_garment_bundles,
    video_view_for_garment,
)
from app.modules.etsy_spy.model import EtsySpyListingImage, EtsySpyPicked
from app.modules.muse_bridge import jenca_pack
from app.modules.muse_bridge.model import CamMuseCommand, CamMuseJob
from app.operations import jenca_auto


def _seed_ten_verified_slots(db, *, tenant: str, listing_key: str, sku: str, source_sha: str, design_sha: str):
    now = datetime.now(timezone.utc)
    pack = pack_id_for(tenant, listing_key, design_sha, "front", sku)
    eid = plan_entity_id(listing_key, sku)
    picked = db.get(EtsySpyPicked, (tenant, listing_key))
    qa = {}
    saved = {}
    for slot in range(1, 11):
        out_sha = f"{ord(sku[0]):02x}{slot:02x}" + ("c" * 60)
        sjob = f"worker-{sku.lower()}-{slot}"
        qa[str(slot)] = out_sha
        saved[str(slot)] = [None, None, sjob, out_sha]
        existing = db.get(EtsySpyListingImage, (tenant, listing_key, pack, slot))
        if existing is None:
            db.add(EtsySpyListingImage(
                tenant_id=tenant,
                listing_key=listing_key,
                pack_id=pack,
                slot=slot,
                garment_code=sku,
                design_sha256=design_sha,
                source_sha256=source_sha,
                source_job_id=sjob,
                placement="front",
                drive_folder_id=f"df_{sku}_{slot}",
                drive_thumbnail_folder_id=f"dtf_{sku}_{slot}",
                output_sha256=out_sha,
                thumbnail_sha256=f"ee{slot:02x}" + ("d" * 60),
                drive_file_id=f"file_{sku}_{slot:02d}",
                drive_thumbnail_id=f"thumb_{sku}_{slot:02d}",
                native_width=2048,
                native_height=2048,
                created_at=now,
            ))
    plan = pf.tracked(db, tenant, eid)
    plan_payload = {
        **(plan.payload_json if plan and isinstance(plan.payload_json, dict) else {}),
        "pack": pack,
        "state": "complete",
        "design": design_sha,
        "source": source_sha,
        "placement": "front",
        "picked_at": pf.when(picked.picked_at).isoformat(),
        **({"garment_code": sku} if sku != "C1717" else {}),
        "qa": qa,
        "saved": saved,
    }
    if plan is None:
        pf.record(db, tenant, pf.PLAN, eid, plan_payload)
        plan = pf.tracked(db, tenant, eid)
    plan.status = "completed"
    plan.claimed_by = None
    plan.lease_expires_at = None
    plan.payload_json = plan_payload
    db.commit()
    return pack


def _verify_bundle_video(db, *, tenant: str, listing_key: str, sku: str, design_sha: str):
    now = datetime.now(timezone.utc)
    job = db.get(CamMuseJob, (tenant, listing_key))
    assert job is not None
    vfolder = "video_ugc" if sku == "C1717" else f"video_ugc_{sku.lower()}"
    vsha = ("1" if sku == "C1717" else "2") * 64
    saved_drive = {
        "storageVerified": True,
        "storage_provider": "google_drive_managed",
        "drive_file_id": f"drive_mp4_{sku.lower()}",
        "drive_folder_id": f"folder_mp4_{sku.lower()}",
        "relativeFolder": f"listing_{listing_key}/design_{design_sha[:16]}_front/{vfolder}",
        "sha256": vsha,
        "storageRevision": vsha[:32],
        "width": 720,
        "height": 1280,
        "durationSeconds": 10.0,
        "qaStatus": "pending_review",
        **({"garmentCode": sku} if sku != "C1717" else {}),
    }
    rec = dict(job.output_receipts or {})
    jenca_auto._apply_verified_upload(
        rec,
        {
            "campaign": jenca_auto.CAMPAIGN,
            "artwork": design_sha,
            **({"garmentCode": sku} if sku != "C1717" else {}),
            "direction": {"motion": jenca_auto.MOTION},
            "reviewDrive": saved_drive,
        },
        garment_code=sku,
        artwork_sha=design_sha,
    )
    job.output_receipts = rec
    job.updated_at = now
    for cmd in db.query(CamMuseCommand).filter_by(tenant_id=tenant, listing_key=listing_key).all():
        if cmd.status in ("pending", "claimed"):
            cmd.status = "receipt_submitted"
            cmd.finished_at = now
    db.commit()


def test_garment_options_endpoint_and_helpers(scenario):
    client, _, _ = scenario
    res = client.get("/api/v1/etsy-spy/garment-options")
    assert res.status_code == 200
    payload = res.json()
    assert payload["defaultGarments"] == ["C1717"]
    assert [g["code"] for g in payload["garments"]] == ["C1717", "G180", "G185", "G500"]
    assert payload["garments"][0]["defaultSelected"] is True
    assert all(g["previewUrl"].startswith("/garments/") for g in payload["garments"])

    assert [item["code"] for item in GARMENT_CATALOG] == ["C1717", "G180", "G185", "G500"]
    assert normalize_garments(None) == ["C1717"]
    assert normalize_garments(["c1717", "g500", "C1717"]) == ["C1717", "G500"]
    assert merge_target_garments(["C1717", "G500"], ["G185"], mode="append") == ["C1717", "G500", "G185"]
    assert merge_target_garments(["C1717", "G500"], ["G180"], mode="set", protected={"C1717"}) == ["C1717", "G180"]


def test_sequential_bundle_progression_c1717_then_g500(scenario, monkeypatch, tmp_path):
    post, db, _, job = setup(scenario, monkeypatch, tmp_path)
    client, _, _ = scenario
    CamMuseCommand.__table__.create(db.get_bind(), checkfirst=True)

    tenant = job.tenant_id
    listing_key = job.entity_id
    source_sha = "a" * 64
    design_sha = "b" * 64

    upd = client.put(
        f"/api/v1/etsy-spy/listings/{listing_key}/garments",
        json={"garments": ["G500"], "mode": "append"},
    )
    assert upd.status_code == 200, upd.text
    upd_body = upd.json()
    assert upd_body["targetGarments"] == ["C1717", "G500"]
    assert upd_body["activeBundleGarment"] == "C1717"
    assert [b["state"] for b in upd_body["garmentBundles"]] == ["running_images", "queued"]

    c1 = post("claim")["task"]
    assert c1 is not None
    assert c1["listing"] == listing_key
    assert c1["slot"] == 1
    assert "garment_code" not in c1

    keep_started = client.put(
        f"/api/v1/etsy-spy/listings/{listing_key}/garments",
        json={"garments": ["G500"], "mode": "set"},
    )
    assert keep_started.status_code == 200
    assert keep_started.json()["targetGarments"] == ["C1717", "G500"]

    _seed_ten_verified_slots(
        db, tenant=tenant, listing_key=listing_key, sku="C1717", source_sha=source_sha, design_sha=design_sha
    )
    assert jenca_pack.complete(db, tenant, listing_key, design_sha) is True
    assert jenca_pack.complete(db, tenant, listing_key, design_sha, garment_code="G500") is False

    assert post("claim")["task"] is None

    handoff1 = jenca_auto.reconcile_muse_handoff(db, tenant)
    assert listing_key in handoff1["handoff_listings"]

    proj2 = project_picked_garment_bundles(db, tenant, {listing_key})[listing_key]
    assert proj2["activeBundleGarment"] == "C1717"
    assert [b["state"] for b in proj2["garmentBundles"]] == ["running_video", "queued"]

    _verify_bundle_video(db, tenant=tenant, listing_key=listing_key, sku="C1717", design_sha=design_sha)
    job_after_c1717 = db.get(CamMuseJob, (tenant, listing_key))
    assert garment_has_verified_vertical_video(job_after_c1717, "C1717") is True

    proj3 = project_picked_garment_bundles(db, tenant, {listing_key})[listing_key]
    assert proj3["activeBundleGarment"] == "G500"
    assert [b["state"] for b in proj3["garmentBundles"]] == ["completed", "running_images"]

    c2 = post("claim")["task"]
    assert c2 is not None
    assert c2["listing"] == listing_key
    assert c2["garment_code"] == "G500"
    assert c2["slot"] == 1
    assert pf.tracked(db, tenant, f"{listing_key}:G500") is not None

    _seed_ten_verified_slots(
        db, tenant=tenant, listing_key=listing_key, sku="G500", source_sha=source_sha, design_sha=design_sha
    )
    assert jenca_pack.complete(db, tenant, listing_key, design_sha, garment_code="G500") is True

    handoff2 = jenca_auto.reconcile_muse_handoff(db, tenant)
    assert listing_key in handoff2["handoff_listings"]
    rotated_job = db.get(CamMuseJob, (tenant, listing_key))
    assert (rotated_job.output_receipts or {}).get("activeGarment") == "G500"
    assert garment_has_verified_vertical_video(rotated_job, "C1717") is True
    assert garment_has_verified_vertical_video(rotated_job, "G500") is False

    open_cmds = [
        c for c in db.query(CamMuseCommand).filter_by(tenant_id=tenant, listing_key=listing_key).all()
        if c.status == "pending"
    ]
    assert len(open_cmds) == 1
    assert (open_cmds[0].details or {}).get("garmentCode") == "G500"

    _verify_bundle_video(db, tenant=tenant, listing_key=listing_key, sku="G500", design_sha=design_sha)
    final_job = db.get(CamMuseJob, (tenant, listing_key))
    assert garment_has_verified_vertical_video(final_job, "C1717") is True
    assert garment_has_verified_vertical_video(final_job, "G500") is True

    v_c1717 = video_view_for_garment(final_job, "C1717", listing_key=listing_key)
    v_g500 = video_view_for_garment(final_job, "G500", listing_key=listing_key)
    assert v_c1717["verticalReady"] is True and "?garment=" not in v_c1717["videos"][0]["url"]
    assert v_g500["verticalReady"] is True and "?garment=G500" in v_g500["videos"][0]["url"]
    assert v_c1717["videos"][0]["sha256"] != v_g500["videos"][0]["sha256"]

    proj_final = project_picked_garment_bundles(db, tenant, {listing_key})[listing_key]
    assert [b["state"] for b in proj_final["garmentBundles"]] == ["completed", "completed"]
    assert all(b["isCompleted"] for b in proj_final["garmentBundles"])


def test_operator_safety_valve_advance_endpoint_unlocks_next_bundle(scenario, monkeypatch, tmp_path):
    post, db, _, job = setup(scenario, monkeypatch, tmp_path)
    client, _, _ = scenario
    CamMuseCommand.__table__.create(db.get_bind(), checkfirst=True)

    listing_key = job.entity_id
    picked = db.get(EtsySpyPicked, (job.tenant_id, listing_key))
    picked.target_garments = ["C1717", "G185"]
    db.commit()

    adv = client.post(
        f"/api/v1/etsy-spy/listings/{listing_key}/bundles/C1717/advance",
        json={"reason": "held_test"},
    )
    assert adv.status_code == 200, adv.text
    assert adv.json()["activeBundleGarment"] == "G185"

    claimed = post("claim")["task"]
    assert claimed is not None
    assert claimed["listing"] == listing_key
    assert claimed["garment_code"] == "G185"
    assert claimed["slot"] == 1


def test_single_non_c1717_enroll_sets_active_garment_and_blocks_partial_video_leak(scenario, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    from app.modules.muse_bridge import picked_queue

    from app.modules.etsy_spy.model import EtsySpyListing
    post, db, worker, job = setup(scenario, monkeypatch, tmp_path)
    tenant = job.tenant_id
    listing_key = job.entity_id
    if db.query(EtsySpyListing).filter_by(tenant_id=tenant, listing_key=listing_key).first() is None:
        db.add(EtsySpyListing(
            tenant_id=tenant,
            agent_id=worker.id,
            source_session_id="s1",
            keyword="cat tee",
            source_kind="search",
            listing_key=listing_key,
            title="Retro Cat Graphic Shirt",
        ))
    source_sha = "a" * 64
    design_sha = "b" * 64

    db.query(CamMuseJob).filter_by(tenant_id=tenant, listing_key=listing_key).delete()
    picked = db.get(EtsySpyPicked, (tenant, listing_key))
    picked.target_garments = ["G500"]
    db.commit()

    res = picked_queue.enroll(db, tenant, datetime.now(timezone.utc))
    db.commit()
    assert res["newPickedVideoJobs"] == 1
    mjob = db.get(CamMuseJob, (tenant, listing_key))
    assert mjob is not None
    assert (mjob.output_receipts or {}).get("activeGarment") == "G500"
    assert job_active_garment(mjob, picked) == "G500"
    assert job_active_garment(SimpleNamespace(output_receipts={}, artwork_sha256=design_sha), picked) == "G500"

    # Before 10/10 G500 images exist, resolve_auto_source must NOT fall back to C1717 master_design (Tier 3).
    assert jenca_auto.resolve_auto_source(db, tenant, listing_key, design_sha) is None
    mjob.output_receipts = {}
    db.commit()
    assert jenca_auto.resolve_auto_source(db, tenant, listing_key, design_sha) is None

    mjob.output_receipts = {"activeGarment": "G500"}
    db.commit()
    _seed_ten_verified_slots(
        db, tenant=tenant, listing_key=listing_key, sku="G500", source_sha=source_sha, design_sha=design_sha
    )
    src = jenca_auto.resolve_auto_source(db, tenant, listing_key, design_sha)
    assert src is not None
    assert src.mode == "g500_pack"


def test_pack_scoped_deletion_and_multi_garment_preflight_preservation(scenario, monkeypatch, tmp_path):
    from app.modules.etsy_spy.model import EtsySpyListingImageDeletion

    post, db, _, job = setup(scenario, monkeypatch, tmp_path)
    client, _, _ = scenario
    CamMuseCommand.__table__.create(db.get_bind(), checkfirst=True)
    EtsySpyListingImageDeletion.__table__.create(db.get_bind(), checkfirst=True)

    tenant = job.tenant_id
    listing_key = job.entity_id
    source_sha = "a" * 64
    design_sha = "b" * 64

    picked = db.get(EtsySpyPicked, (tenant, listing_key))
    picked.target_garments = ["C1717", "G500"]
    c1717_pack = pack_id_for(tenant, listing_key, design_sha, "front", "C1717")
    db.add(EtsySpyListingImageDeletion(
        tenant_id=tenant,
        listing_key=listing_key,
        pack_id=c1717_pack,
        slot=1,
        output_sha256="f" * 64,
    ))
    db.commit()

    adv = client.post(
        f"/api/v1/etsy-spy/listings/{listing_key}/bundles/C1717/advance",
        json={"reason": "c1717_deleted_test"},
    )
    assert adv.status_code == 200, adv.text
    claimed = post("claim")["task"]
    assert claimed is not None
    assert claimed["garment_code"] == "G500"
    assert claimed["slot"] == 1

    g500_pack = _seed_ten_verified_slots(
        db, tenant=tenant, listing_key=listing_key, sku="G500", source_sha=source_sha, design_sha=design_sha
    )
    preflight = client.get(f"/api/v1/etsy-spy/listings/{listing_key}/listing-idea-preflight?garment=G500")
    assert preflight.status_code == 200, preflight.text
    pf_body = preflight.json()
    assert pf_body["garmentCode"] == "G500"
    assert pf_body["listing_image_count"] == 10
    assert any(p.get("pack_id") == g500_pack for p in (pf_body.get("sms_mockups_v4") or {}).get("packs", []))


def test_multi_garment_image_ahead_unblocks_second_sku_while_video_pending(scenario, monkeypatch, tmp_path):
    monkeypatch.setenv("CAM_MULTI_GARMENT_IMAGE_AHEAD", "1")
    post, db, _, job = setup(scenario, monkeypatch, tmp_path)
    client, _, _ = scenario
    CamMuseCommand.__table__.create(db.get_bind(), checkfirst=True)

    tenant = job.tenant_id
    listing_key = job.entity_id
    source_sha = "a" * 64
    design_sha = "b" * 64

    upd = client.put(
        f"/api/v1/etsy-spy/listings/{listing_key}/garments",
        json={"garments": ["G500"], "mode": "append"},
    )
    assert upd.status_code == 200

    _seed_ten_verified_slots(
        db, tenant=tenant, listing_key=listing_key, sku="C1717", source_sha=source_sha, design_sha=design_sha
    )

    # Video for C1717 is still pending, so activeBundleGarment for Jenca video stays C1717,
    # while Codex Router image fleet immediately advances to G500 slot 1!
    c2 = post("claim")["task"]
    assert c2 is not None
    assert c2["listing"] == listing_key
    assert c2["garment_code"] == "G500"
    assert c2["slot"] == 1

    handoff1 = jenca_auto.reconcile_muse_handoff(db, tenant)
    assert listing_key in handoff1["handoff_listings"]
    mjob = db.get(CamMuseJob, (tenant, listing_key))
    assert mjob is not None and (mjob.output_receipts or {}).get("activeGarment", "C1717") == "C1717"


def test_deleted_complete_plan_and_pending_main_are_held(scenario, monkeypatch, tmp_path):
    post, db, _, job = setup(scenario, monkeypatch, tmp_path)
    CamMuseCommand.__table__.create(db.get_bind(), checkfirst=True)
    tenant, key = job.tenant_id, job.entity_id
    assert post("claim")["task"]
    plan = db.scalar(pf.rows(tenant).where(pf.Job.entity_id == key))
    for state, pending in (("complete", False), ("available", True)):
        plan.payload_json = {**plan.payload_json, "state": state, "print_pending": pending}
        db.flush()
        bundle = project_picked_garment_bundles(
            db, tenant, {key}, listing_image_badges={key: [{"garmentCode": "C1717", "count": 10}]}
        )[key]["garmentBundles"][0]
        assert bundle["state"] == "held"
        assert bundle["imagePlanState"] == ("review" if not pending else "available")
        assert bundle["imageCount"] == 0 and not bundle["isCompleted"]
        assert bundle["printReview"] is None
        assert plan.payload_json["state"] == state
