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
                        "completedRoles": [1]})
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
    assert remote.await_count == 1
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
