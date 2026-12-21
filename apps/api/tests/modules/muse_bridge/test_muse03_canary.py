"""Isolated HTTP checks. Never use a live renderer, registry or Drive."""
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.modules.image_orchestrator import worker_driven as wd
from app.modules.muse_bridge import muse03_canary as canary, router, worker_accounts as wa

BASE = router.router.prefix
TENANT = "tenant-for-canary-test"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def auth(name):
    return {"Authorization": "Bearer " + name * 8}


def fingerprint(name):
    return digest((name * 8).encode())


def box(kind, payload):
    return (8+len(payload)).to_bytes(4,"big")+kind+payload

def fixture(ticks=10000, width=720, height=1280):
    mvhd=bytes(12)+(1000).to_bytes(4,"big")+ticks.to_bytes(4,"big")+bytes(80)
    matrix=(65536).to_bytes(4,"big")+bytes(12)+(65536).to_bytes(4,"big")+bytes(16)
    tkhd=bytes(40)+matrix+(width*65536).to_bytes(4,"big")+(height*65536).to_bytes(4,"big")
    moov=box(b"mvhd",mvhd)+box(b"trak",box(b"tkhd",tkhd)+box(b"mdia",box(b"hdlr",bytes(8)+b"vide"+bytes(12))))
    return box(b"ftyp",b"isom0000")+box(b"mdat",b"x"*4096)+box(b"moov",moov)


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    video = tmp_path.joinpath(wa.REGISTRY_FILE_NAME)
    image = tmp_path.joinpath(wd.ROSTER)
    monkeypatch.setenv("CAM_MUSE_TENANT_ID", TENANT)
    monkeypatch.setenv("CAM_MUSE_BRIDGE_TOKEN", "legacy" * 8)
    monkeypatch.setenv("CAM_MUSE_DUAL_WORKERS_ENABLED", "false")
    monkeypatch.setenv("CAM_MUSE_WORKER_REGISTRATION_FILE", str(video))
    monkeypatch.setenv("CAM_MUSE_IMAGE_WORKER_ROSTER_FILE", str(image))
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    row = {"schema": "CAM_MUSE_WORKER_REGISTRATION_V1",
           "activation": {"enabled": True, "protocol": wa.PROTOCOL,
                          "policyVersion": wa.POLICY_VERSION},
           "workers": {w: {"status": "active" if w in wa.WORKER_IDS else "pending_activation",
                           "token_sha256": fingerprint(w)}
                       for w in wa.SUPPORTED_POLICY_WORKER_IDS}}

    def save():
        video.write_text(json.dumps(row))
        video.chmod(0o600)

    save()
    image.write_text(json.dumps({"protocol": wd.PROTOCOL, "tenantId": TENANT, "enabled": True,
                                 "workers": {w: fingerprint(w)
                                             for w in ("muse-image-01", "muse-image-03")}}))
    image.chmod(0o600)
    app = FastAPI()
    app.include_router(router.router)
    app.include_router(wd.router)
    app.dependency_overrides[get_db] = lambda: None
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, row=row, save=save, image=image,
                              video=video, raw=fixture(), run=str(uuid4()))


def send(ctx, who="muse-03", **headers):
    return ctx.client.post(canary.PATH, headers={
        **auth(who), "Content-Type": "video/mp4", "X-CAM-Canary-Run-Id": ctx.run,
        "X-CAM-Canary-Sha256": digest(ctx.raw), **headers}, content=ctx.raw)


def pin(ctx, **changes):
    ctx.row["muse03RendererCanary"] = {
        "workerId": "muse-03", "tenantId": TENANT, "credentialSha256": fingerprint("muse-03"),
        "runId": ctx.run, "sha256": digest(ctx.raw), "bytes": len(ctx.raw),
        "expiresAt": int(time.time()) + 600, **changes}
    ctx.save()


def test_unpinned_verification_has_no_side_effects(ctx):
    before = ctx.video.read_bytes(), ctx.image.read_bytes()
    config = ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()
    assert config["rendererCanaryUpload"]["storageAllowed"] is False
    assert "rendererCanaryUpload" not in ctx.client.get(
        BASE+"/workers/config", headers=auth("muse-04")).json()
    with patch.object(canary.drive, "provider_and_folder") as provider:
        response = send(ctx)
        assert response.status_code == 200, response.text
        data = response.json()
        assert response.headers["cache-control"] == "private, no-store"
        assert data["containerVerified"] and data["sha256"] == digest(ctx.raw)
        assert not any(data[key] for key in ("storageVerified", "productionClaimChanged",
                                             "readinessRegistryChanged", "providerOriginIndependentlyVerified"))
        assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 409
        provider.assert_not_called()
    assert ctx.client.get(BASE+"/commands", headers=auth("muse-03")).status_code == 401
    assert ctx.client.post(wd.PREFIX+"/claim-next", headers=auth("muse-image-03"), json={}).status_code == 401
    assert before == (ctx.video.read_bytes(), ctx.image.read_bytes())


def test_wrong_auth_revocation_and_scope(ctx):
    assert ctx.client.post(canary.PATH).status_code == 401
    for worker in ("legacy", "muse-01", "muse-02", "muse-04", "muse-image-03"):
        assert send(ctx, worker).status_code == 401
    assert ctx.client.post(canary.drive.PATH, headers=auth("muse-03")).status_code == 401
    del ctx.row["workers"]["muse-03"]
    ctx.save()
    assert send(ctx).status_code == 401


def test_invalid_sample(ctx):
    for headers, status in [({"Content-Type": "image/png"}, 415),
                            ({"X-CAM-Canary-Sha256": "e"*64}, 422),
                            ({"X-CAM-Canary-Run-Id": "none"}, 422),
                            ({"Content-Length": str(canary.MAX_VIDEO_BYTES+1)}, 413),
                            ({"Content-Length": "2048"}, 413)]:
        assert send(ctx, **headers).status_code == status
    for raw in (b"0"*4096, fixture(ticks=4000), fixture(width=480, height=854)):
        ctx.raw = raw
        assert send(ctx).status_code == 422


def test_store_is_exact_tenant_run_and_generation(ctx):
    with patch.object(canary, "_store", AsyncMock()) as store:
        for invalid in ({"tenantId": "other"}, {"credentialSha256": fingerprint("muse-04")},
                        {"expiresAt": 0}, {"sha256": "e"*64}, {"runId": str(uuid4())},
                        {"bytes": len(ctx.raw)+1}, {"workerId": "muse-04"}):
            pin(ctx, **invalid)
            assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 409
        store.assert_not_awaited()


def test_store_requires_private_readback_and_safe_replay(ctx):
    pin(ctx)
    contract = ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()
    assert contract["rendererCanaryUpload"]["storageAllowed"]
    assert fingerprint("muse-03") not in json.dumps(contract)
    folder, file_id = "muse03_folder_123", "muse03_file_123"
    stored = SimpleNamespace(remote_file_id=file_id, remote_folder_id=folder)
    provider = SimpleNamespace(store_asset=AsyncMock(return_value=stored))

    async def body():
        yield ctx.raw

    async def opened(*args):
        return SimpleNamespace(body=body(), close=AsyncMock())

    provider.open_asset = AsyncMock(side_effect=opened)
    meta = {"id": file_id, "trashed": False, "mimeType": "video/mp4", "parents": [folder],
            "size": str(len(ctx.raw)), "permissions": [{"type": "user"}]}
    with (patch.object(canary.drive, "provider_and_folder", return_value=(provider, canary.drive.ROOT_FOLDER_ID)),
          patch.object(canary, "_folder", AsyncMock(return_value=folder)),
          patch.object(canary.drive, "verify_listing_file_provenance", AsyncMock()),
          patch.object(canary.drive, "_metadata", AsyncMock(return_value=meta))):
        for _ in range(2):
            r = send(ctx, **{"X-CAM-Canary-Mode": "store"})
            assert r.status_code == 200, r.text
            assert r.json()["storageVerified"] and not r.json()["readinessRegistryChanged"]
        assert len({a.args[0].asset_id for a in provider.store_asset.await_args_list}) == 1
        meta["permissions"] = [{"type": "anyone", "role": "reader", "allowFileDiscovery": False}]
        assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 409
        assert provider.open_asset.await_count == 2


def test_storage_rechecks_access_and_fails_closed_on_bad_readback(ctx):
    pin(ctx)
    folder, file_id = "muse03_folder_123", "muse03_file_123"
    stored = SimpleNamespace(remote_file_id=file_id, remote_folder_id=folder)
    provider = SimpleNamespace(store_asset=AsyncMock(return_value=stored))
    meta = {"id": file_id, "trashed": False, "mimeType": "video/mp4", "parents": [folder],
            "size": str(len(ctx.raw)), "permissions": [{"type": "user"}]}

    async def corrupted():
        yield b"X" * len(ctx.raw)

    async def revoke(*args):
        del ctx.row["muse03RendererCanary"]
        ctx.save()
        return folder

    provider.open_asset = AsyncMock(return_value=SimpleNamespace(body=corrupted(), close=AsyncMock()))
    with (patch.object(canary.drive, "provider_and_folder", return_value=(provider, canary.drive.ROOT_FOLDER_ID)),
          patch.object(canary, "_folder", AsyncMock(return_value=folder)) as target,
          patch.object(canary.drive, "verify_listing_file_provenance", AsyncMock()),
          patch.object(canary.drive, "_metadata", AsyncMock(return_value=meta))):
        assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 409
        provider.open_asset.assert_awaited_once()
        target.side_effect = revoke
        assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 409
        provider.store_asset.assert_awaited_once()


def test_canary_rejects_cross_tenant_and_forged_binding(ctx):
    row = json.loads(ctx.image.read_text())
    row["tenantId"] = "wrong-tenant"
    ctx.image.write_text(json.dumps(row))
    assert send(ctx).status_code == 503
    row["tenantId"] = TENANT
    row["workers"]["muse-image-03"] = fingerprint("muse-03")
    ctx.image.write_text(json.dumps(row))
    assert send(ctx).status_code == 503


def test_video_only_admission_cannot_open_image(ctx):
    def assert_disabled():
        response = ctx.client.get(wd.PREFIX+"/config", headers=auth("muse-image-03"))
        assert response.status_code == 200
        disabled = response.json()
        assert disabled["registrationStatus"] == disabled["executionStatus"] == "DISABLED"
        assert disabled["readOnlyPreflight"] and disabled["accountId"] is None
        for key in ("accountBindingRegistered", "claimAllowed", "imageClaimAllowed", "resumeAllowed"):
            assert disabled[key] is False
        for name in ("muse-image-03", "muse-03"):
            assert ctx.client.post(wd.PREFIX+"/claim-next", headers=auth(name), json={}).status_code == 401

    assert_disabled()
    pending = ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()
    assert pending["workerMode"] == "VIDEO_ONLY" and pending["imageWorkerRequired"] is False
    assert pending["claimAllowed"] is False
    account = "muse-04"
    ctx.row["gatewayAccountBindings"] = {"tenantId": TENANT, "accounts": {
        account: {"resourceId": "isolated-resource", "videoWorkerId": "muse-03",
                  "imageWorkerId": None, "providerIdentitySha256": "a"*64,
                  "verificationReceiptSha256": "b"*64}}}
    ctx.save()
    import os
    bound = wa.gateway_binding_for(os.environ, TENANT, "muse-03", "video")
    ctx.row["workers"]["muse-03"].update(
        status="active", persistentRunnerVerified=True, rendererVerified=True,
        scheduledRendererSelfTestVerified=True, canaryOutputContractVerified=True,
        canaryUploadReceiptVerified=True)
    ctx.row["gatewayClaimActivation"] = {account: {"bindingSha256": bound.binding_sha256,
        "drainReceiptSha256": "a"*64, "integrationReceiptSha256": "b"*64}}
    ctx.save()
    assert send(ctx).status_code == 401
    video = ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()
    assert video["registrationStatus"] == "ACTIVE" and video["executionStatus"] == "READY"
    assert video["accountId"] == account and video["accountBindingRegistered"] is True
    assert not video["resumeAllowed"] and "rendererCanaryUpload" not in video
    assert video["videoClaimAllowed"] and video["claimAllowed"]
    assert video["workerMode"] == "VIDEO_ONLY" and video["imageWorkerRequired"] is False
    assert video["imageClaimAllowed"] is video["imageReadApiEnabled"] is False
    assert_disabled()
    assert "muse-image-03" not in wd.read_roster()["workers"]
    ctx.image.unlink()
    assert ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()["videoClaimAllowed"]


def test_optional_image_registry_and_transport_only(ctx):
    row = json.loads(ctx.image.read_text())
    del row["workers"]["muse-image-03"]
    ctx.image.write_text(json.dumps(row))
    assert send(ctx).status_code == 200
    ctx.image.unlink()
    assert send(ctx).status_code == 200
    desc = ctx.client.get(BASE+"/workers/config", headers=auth("muse-03")).json()
    headers = {"X-CAM-Canary-Mode": desc["rendererCanaryUpload"]["transportOnly"]["mode"]}
    assert send(ctx, **headers).status_code == 422
    ctx.raw = fixture(width=1280, height=720)
    pin(ctx)
    before = ctx.video.read_bytes()
    with patch.object(canary, "_store", AsyncMock()) as store:
        assert send(ctx).status_code == 422
        assert send(ctx, **{"X-CAM-Canary-Mode": "store"}).status_code == 422
        assert send(ctx, "muse-image-03", **headers).status_code == 401
        assert send(ctx, **{**headers, "X-CAM-Canary-Sha256": "0"*64}).status_code == 422
        assert send(ctx, **{**headers, "Content-Length": str(4194305)}).status_code == 413
        result = send(ctx, **headers)
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["transportVerified"] and body["sha256"] == digest(ctx.raw)
        assert body["bytes"] == len(ctx.raw) and body["mode"] == "transport"
        for key in ("containerVerified", "storageVerified", "rendererVerified",
                    "productionClaimChanged", "readinessRegistryChanged"):
            assert body[key] is False
        ctx.raw = fixture(width=1280, height=720, ticks=9000)
        assert send(ctx, **headers).status_code == 422
        store.assert_not_awaited()
    assert ctx.video.read_bytes() == before


def test_other_image_config_matches_admission_and_binding(ctx, monkeypatch):
    row = json.loads(ctx.image.read_text())
    row["workers"]["muse-image-04"] = fingerprint("muse-image-04")
    ctx.image.write_text(json.dumps(row))
    def get():
        response = ctx.client.get(wd.PREFIX+"/config", headers=auth("muse-image-04"))
        assert response.status_code == 200, response.text
        return response.json()

    pending = get()
    assert pending["readOnlyPreflight"] and pending["registrationStatus"] == "REGISTERED_PENDING_ACTIVATION"
    assert not pending["accountBindingRegistered"] and pending["accountId"] is None
    assert not pending["claimAllowed"] and not pending["resumeAllowed"]
    account = "muse-04"
    ctx.row["gatewayAccountBindings"] = {"tenantId": TENANT, "accounts": {
        account: {"resourceId": "isolated-resource", "videoWorkerId": "muse-04",
                  "imageWorkerId": "muse-image-04", "providerIdentitySha256": "a"*64,
                  "verificationReceiptSha256": "b"*64}}}
    ctx.save()
    assert get()["accountId"] == account and not get()["imageClaimAllowed"]
    assert not set(get()).intersection({"resourceId", "providerIdentitySha256", "verificationReceiptSha256"})
    import os
    bound = wa.gateway_binding_for(os.environ, TENANT, "muse-04", "video")
    ctx.row["workers"]["muse-04"].update(
        status="active", persistentRunnerVerified=True, rendererVerified=True,
        scheduledRendererSelfTestVerified=True, canaryOutputContractVerified=True,
        canaryUploadReceiptVerified=True)
    ctx.row["gatewayClaimActivation"] = {account: {"bindingSha256": bound.binding_sha256,
        "drainReceiptSha256": "a"*64, "integrationReceiptSha256": "b"*64}}
    ctx.save()
    monkeypatch.setattr(wd, "claim_enabled", lambda *args: True)
    monkeypatch.setattr(wd, "worker_health", lambda *args: {"state":"ready","claimAllowed":True,"retryAt":None})
    monkeypatch.setattr(wd, "gateway_claim_block", lambda *args: None)
    monkeypatch.setattr(wd.sp, "synchronized", lambda *args: False)
    blocked = get()
    assert blocked["registrationStatus"] == "ACTIVE" and not blocked["readOnlyPreflight"]
    assert blocked["claimBlockedReason"] == "image_policy_sync_required" and blocked["resumeAllowed"]
    assert blocked["executionStatus"] == "BLOCKED"
    assert blocked["imageClaimAllowed"] is blocked["claimAllowed"] is False
    monkeypatch.setattr(wd.sp, "synchronized", lambda *args: True)
    ready = get()
    assert ready["executionStatus"] == "READY" and ready["accountId"] == account
    assert ready["imageClaimAllowed"] is ready["claimAllowed"] is True
    monkeypatch.setattr(wd, "gateway_claim_block", lambda *args: "resource_busy")
    assert get()["imageClaimAllowed"] is False
