"""Refresh generation contract tests: SQLite fixtures and mocked Drive only."""
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm import Session

from app.modules.image_orchestrator import full_refresh as fr
from app.modules.image_orchestrator.identity import ImageIdentity
from test_worker_driven import env, grant, upload, claim, auth, headers, png, wd, T1, T2, TENANT, L1

SKILL = "a" * 64


def test_generation_identity_is_stable_and_skill_bound():
    generation = str(uuid4())
    args = (TENANT, L1, "b" * 64, generation, SKILL, "c" * 64)
    first = fr.generation_identity(*args)
    assert first == fr.generation_identity(*args)
    assert first != fr.generation_identity(*args[:4], "d" * 64, args[-1])
    assert first != fr.generation_identity(*args[:3], str(uuid4()), *args[4:])
    assert first != fr.generation_identity(*args[:-1], "d" * 64)
    with pytest.raises(ValueError):
        fr.generation_identity(*args[:-1], "invalid")


def test_closed_pack_generation_and_verified_slot_replacement(env, monkeypatch):
    client, engine, remote, art, _ = env
    old, lease = grant(client)
    assert upload(client, old, lease, 1, color="Black").status_code == 200
    assert upload(client, old, lease, 2, color="Black").status_code == 200
    with Session(engine) as db, db.begin():
        prev = db.get(wd.Job, old["jobId"])
        assert fr.inspect(db, TENANT, L1)["reason"] == "OLD_JOB_NOT_RECONCILED"
        prev.status = "failed"
        prev.attempt_count = wd.MAX_CLAIMS
        prev.last_error_code = "image_job_attempt_limit"
        prev.completed_at = wd.utc()
        prev.lease_expires_at = None
        wd.set_data(prev, epoch=wd.MAX_CLAIMS, leaseHash=None, activeClaimRequest=None,
                    progress="quarantined", providerCooldown=False,
                    poolClosedReconciled={"at": wd.utc().isoformat(),
                        "epoch": wd.MAX_CLAIMS, "workerId": prev.claimed_by,
                        "completedRoles": [1, 2]})
        assert fr.inspect(db, TENANT, L1)["reason"] == "READY_CLOSED_WD"
        monkeypatch.setenv("CAM_MUSE_IMAGE_FULL_REFRESH_ENABLED", "true")
        job = fr.enqueue(db, TENANT, L1, str(uuid4()), SKILL, wd.job_policy(prev), "fixture")
        jid = job.id
        assert prev.payload_json[fr.SUPERSEDED] == jid
        assert job.payload_json["packId"] != old["packId"]
        assert db.get(wd.Gallery, (TENANT, L1, old["packId"], 1)) is not None
    with Session(engine) as db:
        who = ImageIdentity(TENANT, "muse-image-02", "muse")
        assert jid not in {j.id for j in wd.retry_candidates(db, who, wd.utc(), [])}
        assert jid in {j.id for j in wd.retry_candidates(db, who, wd.utc(), [], refresh_skill=SKILL)}
    res = claim(client, T2, fullRefreshProtocol=fr.PROTOCOL, fullRefreshSkillSha256=SKILL,
                colorPlanProtocol=wd.colors_v3.PLAN, claimRequestId=str(uuid4()), claimSecret="e" * 64)
    assert res.status_code == 200, res.text
    data = res.json()
    new, new_lease = data["job"], data["lease"]
    assert new["jobId"] == jid
    assert new["missingRoles"] == list(range(1, 14))
    assert new["fullImageRefresh"]["skillSha256"] == SKILL
    names = [x["name"] for x in new["smsColorPlan"]["allowedColors"]][:9]
    response = client.post(wd.PREFIX + "/" + jid + "/color-plan", headers=auth(T2),
        json={"epoch": new["epoch"], "lease": new_lease, "colors": names, "contrastReviewed": True})
    assert response.status_code == 200, response.text
    new_bytes = png(99)
    h = headers(new, new_lease, new_bytes, color=names[0], token=T2)
    path = wd.PREFIX + "/" + jid + "/images/1"
    denied = client.put(path, content=new_bytes, headers=h)
    assert denied.status_code == 409, denied.text
    assert remote.await_count == 2
    with Session(engine) as db:
        assert db.get(wd.Gallery, (TENANT, L1, old["packId"], 1)) is not None
    store = AsyncMock(return_value={
        "drive_file_id": "fixture_replacement_original", "drive_thumbnail_id": "fixture_replacement_thumbnail",
        "drive_folder_id": "fixture_garment_folder", "drive_thumbnail_folder_id": "fixture_thumb_folder",
        "thumbnail_sha256": "f" * 64, "native_width": 1600, "native_height": 1600})
    monkeypatch.setattr(wd, "store", store)
    accepted = client.put(path, content=new_bytes, headers={**h, "X-CAM-Full-Refresh-Skill-Sha256": SKILL})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["fullRefreshSkillSha256"] == SKILL
    with Session(engine) as db:
        assert db.get(wd.Gallery, (TENANT, L1, old["packId"], 1)) is None
        row = db.get(wd.Gallery, (TENANT, L1, new["packId"], 1))
        assert row.output_sha256 == wd.digest(new_bytes)
        job = db.get(wd.Job, jid)
        assert job.payload_json[fr.KEY]["purgePending"]["1"]["state"] == "awaiting_reference_verification"
        assert job.payload_json[fr.KEY]["replacedRoles"] == [1]
        assert wd.receipts(db, job)["1"]["storageVerified"] is True
    again = client.put(path, content=new_bytes, headers={**h, "X-CAM-Full-Refresh-Skill-Sha256": SKILL})
    assert again.status_code == 200, again.text
    assert store.await_count == 1

    # Simulate a real upload whose Drive bytes exist but receipt commit was
    # interrupted. Only a pinned PASS intent can atomically replace old role 2.
    from datetime import timedelta
    from app.modules.image_orchestrator import interrupted_upload as recovery
    from app.modules.etsy_spy.imagegen_drive import _listing_output_thumbnail
    data2 = png(100)
    h2 = {**headers(new, new_lease, data2, color=names[0], token=T2),
          "X-CAM-Full-Refresh-Skill-Sha256": SKILL}
    store.side_effect = wd.HTTPException(503, "fixture interrupted")
    assert client.put(wd.PREFIX + "/" + jid + "/images/2",
                      content=data2, headers=h2).status_code == 503
    with Session(engine) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        job = db.get(wd.Job, jid)
        job.lease_expires_at = wd.utc() - timedelta(minutes=31)
        intent = {**job.payload_json["intents"]["2"], "busyUntil": 0}
        intents = dict(job.payload_json["intents"])
        for bad in ({"fullRefreshSkillSha256": "b" * 64}, {"workerQa": "warn"}):
            wd.set_data(job, intents={**intents, "2": {**intent, **bad}})
            db.flush()
            assert recovery.snapshot(db, job) is None
            assert db.get(wd.Gallery, (TENANT, L1, old["packId"], 2)) is not None
        wd.set_data(job, intents={**intents, "2": intent})
        db.flush()
        snap = recovery.snapshot(db, job)
        assert snap is not None
    thumb, (width, height) = _listing_output_thumbnail(data2)
    proof = {"png": data2, "drive_file_id": "fixture_replacement_original_02",
             "drive_thumbnail_id": "fixture_replacement_thumbnail_02",
             "drive_folder_id": snap.folder, "drive_thumbnail_folder_id": snap.thumb_folder,
             "thumbnail_sha256": wd.digest(thumb), "native_width": width, "native_height": height}
    with Session(engine) as db, db.begin():
        db.info["muse_image_lite_test"] = True
        assert recovery.apply_readback(db, TENANT, snap, proof)
        assert db.get(wd.Gallery, (TENANT, L1, old["packId"], 2)) is None
        job = db.get(wd.Job, jid)
        assert job.payload_json[fr.KEY]["replacedRoles"] == [1, 2]
        assert job.payload_json[fr.KEY]["purgePending"]["2"]["state"] == "awaiting_reference_verification"
        assert wd.receipts(db, job)["2"]["fullRefreshSkillSha256"] == SKILL


def test_purge_requires_completed_generation_and_live_reference_proof(env, monkeypatch):
    import asyncio
    from app.modules.etsy_spy import imagegen_drive
    from test_worker_driven import finish

    client, engine, remote, art, _ = env
    old, lease = grant(client)
    for role in (1, 2):
        assert upload(client, old, lease, role, color="Black").status_code == 200
    with Session(engine) as db, db.begin():
        prev = db.get(wd.Job, old["jobId"])
        prev.status = "failed"
        prev.attempt_count = wd.MAX_CLAIMS
        prev.last_error_code = "image_job_attempt_limit"
        prev.completed_at = wd.utc()
        prev.lease_expires_at = None
        wd.set_data(prev, epoch=wd.MAX_CLAIMS, leaseHash=None, activeClaimRequest=None,
                    progress="quarantined", providerCooldown=False,
                    poolClosedReconciled={"at": wd.utc().isoformat(),
                        "epoch": wd.MAX_CLAIMS, "workerId": prev.claimed_by,
                        "completedRoles": [1, 2]})
        monkeypatch.setenv("CAM_MUSE_IMAGE_FULL_REFRESH_ENABLED", "true")
        job = fr.enqueue(db, TENANT, L1, str(uuid4()), SKILL, wd.job_policy(prev), "fixture")
        jid = job.id
    deleted = AsyncMock(return_value={"original_deleted": True, "thumbnail_deleted": True})
    monkeypatch.setattr(imagegen_drive, "delete_listing_output_files_from_drive", deleted)

    async def verify(identity):
        return {"identity": identity, "source": "sms_live_readback",
                "scope": "all_team_sms_references", "complete": True,
                "references": [], "checkedAt": wd.utc().isoformat()}

    def purge(role=1, verifier=verify):
        with Session(engine) as db, db.begin():
            db.info["muse_image_lite_test"] = True
            return asyncio.run(fr.purge_replaced_slot(db, TENANT, jid, role,
                               verify_sms_references=verifier))

    monkeypatch.delenv("CAM_MUSE_IMAGE_FULL_REFRESH_PURGE_ENABLED", raising=False)
    with pytest.raises(wd.HTTPException, match="image_refresh_purge_disabled"):
        purge()
    monkeypatch.setenv("CAM_MUSE_IMAGE_FULL_REFRESH_PURGE_ENABLED", "true")
    with pytest.raises(wd.HTTPException, match="image_refresh_purge_generation_not_closed"):
        purge()
    res = claim(client, T2, fullRefreshProtocol=fr.PROTOCOL, fullRefreshSkillSha256=SKILL,
                colorPlanProtocol=wd.colors_v3.PLAN, claimRequestId=str(uuid4()), claimSecret="e" * 64)
    assert res.status_code == 200, res.text
    data = res.json()
    new, new_lease = data["job"], data["lease"]
    assert new["jobId"] == jid
    names = [x["name"] for x in new["smsColorPlan"]["allowedColors"]][:9]
    response = client.post(wd.PREFIX + "/" + jid + "/color-plan", headers=auth(T2),
        json={"epoch": new["epoch"], "lease": new_lease, "colors": names, "contrastReviewed": True})
    assert response.status_code == 200, response.text
    colors = wd.colors_v3.role_colors(names)
    blobs = {}

    async def store(d, role, sha, raw):
        original_id = "fixture_new_original_%02d" % role
        thumbnail_id = "fixture_new_thumbnail_%02d" % role
        thumb = b"thumb" + raw
        blobs[original_id], blobs[thumbnail_id] = raw, thumb
        return {"drive_file_id": original_id, "drive_thumbnail_id": thumbnail_id,
                "drive_folder_id": "fixture_garment_folder",
                "drive_thumbnail_folder_id": "fixture_thumb_folder",
                "thumbnail_sha256": wd.digest(thumb), "native_width": 1600, "native_height": 1600}

    async def readback(**kwargs):
        return blobs[kwargs["remote_id"]]

    monkeypatch.setattr(wd, "store", AsyncMock(side_effect=store))
    monkeypatch.setattr(imagegen_drive, "read_design_from_drive", AsyncMock(side_effect=readback))
    for role in range(1, 14):
        raw = png(role + 50)
        h = {**headers(new, new_lease, raw, token=T2, color=colors[str(role)]),
             "X-CAM-Full-Refresh-Skill-Sha256": SKILL}
        response = client.put(wd.PREFIX + "/" + jid + "/images/" + str(role),
                              content=raw, headers=h)
        assert response.status_code == 200, response.text
    assert finish(client, new, new_lease, token=T2).status_code == 200
    async def referenced(identity):
        return {**await verify(identity), "references": ["still-used"]}
    async def incomplete(identity):
        return {**await verify(identity), "complete": False}
    async def stale(identity):
        from datetime import timedelta
        return {**await verify(identity), "checkedAt": (wd.utc() - timedelta(minutes=5)).isoformat()}

    for verifier in (referenced, incomplete, stale):
        with pytest.raises(wd.HTTPException, match="image_refresh_purge_sms_references_unverified"):
            purge(verifier=verifier)
    assert deleted.await_count == 0
    deleted.return_value = {"original_deleted": True, "thumbnail_deleted": False}
    with pytest.raises(wd.HTTPException, match="image_refresh_purge_drive_deletion_unconfirmed"):
        purge()
    with Session(engine) as db:
        j = db.get(wd.Job, jid)
        assert j.payload_json[fr.KEY]["purgePending"]["1"]["state"] == "awaiting_reference_verification"
        assert db.get(wd.Deleted, (TENANT, L1, old["packId"], 1,
                      wd.digest(png(1)))) is None
    deleted.return_value = {"original_deleted": True, "thumbnail_deleted": True}
    assert purge()["status"] == "purged"
    assert purge()["status"] == "already_purged"
    assert purge(2)["status"] == "purged"
    assert deleted.await_count == 3
    with Session(engine) as db:
        j = db.get(wd.Job, jid)
        assert len(wd.receipts(db, j)) == 13
        assert all(x["state"] == "purged" for x in j.payload_json[fr.KEY]["purgePending"].values())
        fr.check_remaining(db, j)
        assert db.get(wd.Deleted, (TENANT, L1, old["packId"], 1, wd.digest(png(1)))) is not None
        assert db.get(wd.Gallery, (TENANT, L1, new["packId"], 1)) is not None


def test_auto_canary_requires_worker_skill_and_preserves_old_gallery(env, monkeypatch):
    from datetime import timedelta
    from test_worker_driven import finish, L2, L3, Picked

    client, engine, _, _, _ = env
    monkeypatch.setenv("CAM_MUSE_IMAGE_FULL_REFRESH_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_IMAGE_AUTO_FULL_REFRESH_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_IMAGE_FULL_REFRESH_EXPECTED_SKILL_SHA256", SKILL)
    palette = wd.available_colors()
    colors = [x for x in palette if x != "Black"][:8]
    old_packs = []
    for token, listing in ((T1, L1), (T2, L2)):
        old, lease = grant(client, token)
        assert old["listingId"] == listing
        for role in range(1, 14):
            color = "Black" if role <= 4 else colors[role-5] if role <= 12 else None
            response = upload(client, old, lease, role, token=token, color=color)
            assert response.status_code == 200, response.text
        assert finish(client, old, lease, token=token).status_code == 200
        old_packs.append(old)
    cutoff = wd.utc() - timedelta(minutes=1)
    monkeypatch.setenv("CAM_MUSE_IMAGE_AUTO_FULL_REFRESH_CUTOFF_UTC", cutoff.isoformat())
    with Session(engine) as db, db.begin():
        for old in old_packs:
            db.get(wd.Job, old["jobId"]).created_at = cutoff - timedelta(days=1)
        db.delete(db.get(Picked, (TENANT, L3)))
    assert claim(client, T1).json()["status"] == "empty"

    def negotiate(token, skill):
        return claim(client, token, fullRefreshProtocol=fr.PROTOCOL,
                     fullRefreshSkillSha256=skill, colorPlanProtocol=wd.colors_v3.PLAN,
                     claimRequestId=str(uuid4()), claimSecret="e" * 64)

    assert negotiate(T1, "b" * 64).json()["status"] == "empty"
    with Session(engine) as db:
        assert fr.canary_clear(db, TENANT)
    response = negotiate(T1, SKILL)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "claimed", data
    new = data["job"]
    assert new["listingId"] == L1 and new["fullImageRefresh"]["skillSha256"] == SKILL
    assert new["missingRoles"] == list(range(1, 14))
    assert negotiate(T2, SKILL).json()["status"] == "empty"
    with Session(engine) as db:
        assert not fr.canary_clear(db, TENANT)
        row = db.get(wd.Job, new["jobId"])
        assert row.payload_json[fr.KEY]["autoCanary"] is True
        assert row.payload_json[fr.KEY]["skillAttestationAuthority"] == "authenticated_worker_report"
        assert db.get(wd.Job, old_packs[0]["jobId"]).payload_json[fr.SUPERSEDED] == new["jobId"]
        assert not db.get(wd.Job, old_packs[1]["jobId"]).payload_json.get(fr.SUPERSEDED)
        for old in old_packs:
            for role in range(1, 14):
                assert db.get(wd.Gallery, (TENANT, old["listingId"], old["packId"], role)) is not None
