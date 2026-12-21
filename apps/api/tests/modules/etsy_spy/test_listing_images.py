"""ImageGen listing gallery: tenant ACL, idempotent PNG receipts and accurate counts."""
import asyncio
import base64
import hashlib
import io
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.modules.authorization.principal import require_authenticated_principal
from app.modules.etsy_spy.listing_images import (
    listing_image_router, listing_badges, _ensure_pack_manifest,
    listing_preview_requires_review, verified_identity, read_listing_gallery,
)
from app.modules.etsy_spy.model import (EtsySpyAgent, EtsySpyPicked,
    EtsySpyListingImage, EtsySpyListingImageDeletion)
from app.modules.etsy_spy.service import create_agent
from app.modules.processing.model import ProcessingJobModel


def test_gallery_only_counts_saved_outputs_and_enforces_tenant(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    principal = SimpleNamespace(active_tenant_id="boostgame",
        effective_permissions=frozenset({"etsy_spy.read"}),
        platform_admin=False, navigation_modules=frozenset({"etsy-spy"}))
    app = FastAPI()
    app.include_router(listing_image_router, prefix="/api/v1/etsy-spy")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_authenticated_principal] = lambda: principal
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="1234567890"))
    db.commit()
    agent, secret = create_agent(db, "boostgame", "CAM Image Agent / Sync Test")
    upload_url = f"/api/v1/etsy-spy/image-agents/{agent.id}/listing-outputs"
    gallery_url = "/api/v1/etsy-spy/listings/1234567890/listing-images"
    pack = "sp-" + "a" * 40
    out = io.BytesIO()
    Image.new("RGB", (512, 512), (20, 70, 100)).save(out, format="PNG")
    png = out.getvalue()
    digest = hashlib.sha256(png).hexdigest()
    sends = []
    remote_pngs = {}
    reads = []
    revisions = []
    design_sha, source_sha = "c" * 64, "d" * 64
    drive_root = "1JdCzemUBcLhfro5IbOq5jPze7rdDIJMl"
    async def mock_drive(*, tenant_id, pack_id, slot, digest, png,
                         listing_id, design_sha256, placement, garment_code,
                         main_revision_number=0, expected_slots=10):
        assert (listing_id, design_sha256, placement, garment_code) == (
            "1234567890", design_sha, "front_center", "C1717")
        sends.append((tenant_id, pack_id, slot, digest))
        revisions.append(main_revision_number)
        original_id = f"storedOriginal{main_revision_number}123456"
        thumbnail_id = f"storedPreview{main_revision_number}123456"
        remote_pngs[original_id] = png
        remote_pngs[thumbnail_id] = png
        return {"drive_file_id": original_id,
                "drive_thumbnail_id": thumbnail_id,
                "drive_folder_id": "garmentFolderD12345",
                "drive_thumbnail_folder_id": "thumbnailFolderD12345",
                "thumbnail_sha256": digest}
    async def mock_read(*, tenant_id, asset_id, remote_id, sha256, max_bytes):
        assert tenant_id == "boostgame"
        assert hashlib.sha256(remote_pngs[remote_id]).hexdigest() == sha256
        reads.append((asset_id, remote_id))
        return remote_pngs[remote_id]
    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.store_listing_output_to_drive",
        mock_drive)
    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.read_design_from_drive",
        mock_read)
    body = {"listing_id":"1234567890", "pack_id":pack, "garment_code":"C1717",
            "slot":1, "sha256":digest, "design_sha256":design_sha,
            "source_sha256":source_sha, "placement":"front_center",
            "drive_root_folder_id":drive_root,
            "png_base64":base64.b64encode(png).decode()}
    try:
        with TestClient(app) as client:
            assert client.get(gallery_url).json()["total"] == 0
            assert client.post(upload_url, json=body).status_code == 401
            assert client.post(upload_url, json={**body,"sha256":"c"*64},
                headers={"Authorization":"Bearer "+secret}).status_code == 422
            for size in (9, 11, 12, 13):
                rejected = client.post(upload_url, json={**body, "expected_slots": size},
                    headers={"Authorization":"Bearer "+secret})
                assert rejected.status_code == 422
            assert not sends
            success = client.post(upload_url,json=body,
                headers={"Authorization":"Bearer "+secret})
            assert success.status_code == 200, success.text
            assert success.json()["already_saved"] is False
            assert success.json()["preview_only"] is True
            assert client.post(upload_url,json=body,
                headers={"Authorization":"Bearer "+secret}).json()["already_saved"] is True
            assert len(sends) == 1
            assert client.post(upload_url,json={**body,"sha256":"c"*64},
                headers={"Authorization":"Bearer "+secret}).status_code == 409
            badges = listing_badges(db,"boostgame",{"1234567890"})
            badge = badges["1234567890"][0]
            assert badge.pop("mainColorDisplay")["status"] == "review"
            assert badge.pop("previewColorDisplay")["status"] == "review"
            assert badge.pop("mainColorObservation")["output_sha256"] == digest
            assert badge.pop("previewColorObservation")["output_sha256"] == digest
            assert badges == {
                "1234567890":[{"garmentCode":"C1717","count":1,
                    "reviewCount":1, "generationCounts": {"extension": 1, "muse": 0, "unknown": 0},
                    "mainPackId":pack, "mainGenerationSource":"extension",
                    "mainThumbnailUrl":f"/api/v1/etsy-spy/listing-images/{pack}/1/thumbnail?v={digest[:12]}",
                    "previewPackId":pack, "previewSlot":1, "previewGenerationSource":"extension",
                    "previewThumbnailUrl":f"/api/v1/etsy-spy/listing-images/{pack}/1/thumbnail?v={digest[:12]}"}]}
            gallery = client.get(gallery_url).json()
            assert gallery["total"] == 1
            batch_url = "/api/v1/etsy-spy/listing-galleries"
            db.add_all([EtsySpyPicked(tenant_id="boostgame", listing_key="55443322"),
                        EtsySpyPicked(tenant_id="other-tenant", listing_key="77889900")])
            db.commit()
            keys = "55443322,1234567890,77889900,10000"
            batched = client.get(batch_url, params={"keys": keys})
            assert batched.status_code == 200
            assert "no-store" in batched.headers["cache-control"]
            assert batched.json()["items"] == [
                {"listingKey": "55443322", "total": 0, "groups": []}, gallery]
            for bad in ("", "abc", "12345,", "12345,12345", ",".join(str(20000+i) for i in range(13))):
                assert client.get(batch_url, params={"keys": bad}).status_code == 422
            prior = principal.effective_permissions
            principal.effective_permissions = frozenset()
            assert client.get(batch_url, params={"keys": keys}).status_code == 403
            principal.effective_permissions = prior
            principal.active_tenant_id = "other-tenant"
            assert client.get(batch_url, params={"keys": "1234567890"}).json() == {"items": []}
            principal.active_tenant_id = "boostgame"
            assert gallery["groups"][0]["garmentCode"] == "C1717"
            assert gallery["groups"][0]["images"][0]["designSha256"] == design_sha
            assert gallery["groups"][0]["images"][0]["generationSource"] == "extension"
            assert gallery["groups"][0]["images"][0]["placement"] == "front_center"
            assert gallery["groups"][0]["images"][0]["manifestReady"] is False
            assert gallery["groups"][0]["images"][0]["previewOnly"] is True
            assert "drive_file_id" not in str(gallery)
            image = gallery["groups"][0]["images"][0]
            assert "/preview?v=" in image["previewUrl"]
            url = image["thumbnailUrl"]
            first = client.get(url)
            assert first.status_code == 200
            assert first.headers["content-type"].startswith("image/png")
            assert first.headers["cache-control"] == "private, no-cache, must-revalidate"
            assert "Cookie" in first.headers["vary"]
            prior_reads = len(reads)
            cached = client.get(url, headers={"If-None-Match":first.headers["etag"]})
            assert cached.status_code == 304
            assert cached.content == b""
            assert len(reads) == prior_reads
            webp_response = client.get(image["previewUrl"])
            assert webp_response.status_code == 200, webp_response.text
            assert webp_response.headers["content-type"].startswith("image/webp")
            with Image.open(io.BytesIO(webp_response.content)) as thumbnail:
                assert thumbnail.format == "WEBP"
                assert max(thumbnail.size) <= 720
            # Conditional preview response is resolved after the Picked ACL
            # and without any Google Drive I/O.
            prior_reads = len(reads)
            preview_cached = client.get(
                image["previewUrl"],
                headers={"If-None-Match":webp_response.headers["etag"]})
            assert preview_cached.status_code == 304
            assert len(reads) == prior_reads
            original_url = image["originalUrl"]
            original = client.get(original_url)
            assert original.status_code == 200
            assert original.content == png
            prior_reads = len(reads)
            assert client.get(original_url,
                headers={"If-None-Match":original.headers["etag"]}).status_code == 304
            assert len(reads) == prior_reads
            changed = io.BytesIO()
            Image.new("RGB", (512, 512), (140, 80, 100)).save(changed, format="PNG")
            fresh_png = changed.getvalue()
            fresh_sha = hashlib.sha256(fresh_png).hexdigest()
            update_payload = {**body, "sha256": fresh_sha,
                "png_base64": base64.b64encode(fresh_png).decode(),
                "replace_slot_sha256": digest, "main_revision_number": 1}
            assert client.post(upload_url,json={**update_payload,"slot":2},
                headers={"Authorization":"Bearer "+secret}).status_code == 422
            assert client.post(upload_url,json={
                **update_payload,"replace_slot_sha256":"e"*64},
                headers={"Authorization":"Bearer "+secret}).status_code == 409
            replaced = client.post(upload_url,json=update_payload,
                headers={"Authorization":"Bearer "+secret})
            assert replaced.status_code == 200, replaced.text
            assert replaced.json()["main_replaced"] is True
            assert replaced.json()["sha256"] == fresh_sha
            assert len(sends) == 2
            assert revisions == [0, 1]
            assert db.get(EtsySpyListingImage, ("boostgame","1234567890",pack,1)).output_sha256 == fresh_sha
            new_gallery = client.get(gallery_url).json()
            assert new_gallery["total"] == 1
            assert new_gallery["groups"][0]["count"] == 1
            assert new_gallery["groups"][0]["images"][0]["sha256"] == fresh_sha
            assert new_gallery["groups"][0]["images"][0]["thumbnailUrl"].endswith(
                f"?v={fresh_sha[:12]}")
            assert client.get(new_gallery["groups"][0]["images"][0]["originalUrl"]).content == fresh_png
            assert client.post(upload_url,json=update_payload,
                headers={"Authorization":"Bearer "+secret}).json()["already_saved"] is True
            assert len(sends) == 2
            assert client.post(upload_url,json=body,
                headers={"Authorization":"Bearer "+secret}).status_code == 409
            # Multiple completed packs share a Picked row. Prefer the
            # newly saved Main even if its ID sorts after the older pack.
            earlier = "sp-" + "f" * 40
            db.add(EtsySpyListingImage(
                tenant_id="boostgame", listing_key="1234567890",
                pack_id=earlier, slot=1, garment_code="C1717",
                design_sha256="8" * 64, source_sha256="7" * 64,
                placement="front_center", output_sha256="9" * 64,
                thumbnail_sha256="f" * 64,
                drive_folder_id="otherFolderD12345",
                drive_thumbnail_folder_id="otherFolderE12345",
                drive_file_id="otherFileA123456",
                drive_thumbnail_id="otherFileB123456"))
            db.commit()
            multi_badge = listing_badges(db, "boostgame", {"1234567890"})["1234567890"][0]
            assert multi_badge["count"] == 2
            assert multi_badge["reviewCount"] == 2
            assert multi_badge["mainPackId"] == earlier
            assert multi_badge["mainThumbnailUrl"].endswith(
                f"/{earlier}/1/thumbnail?v={'f'*12}")
            principal.active_tenant_id = "other-tenant"
            assert client.get(gallery_url).status_code == 404
            assert client.get(url).status_code == 404
            assert client.get(url, headers={"If-None-Match":first.headers["etag"]}).status_code == 404
            assert client.get(image["previewUrl"],
                headers={"If-None-Match":webp_response.headers["etag"]}).status_code == 404
            principal.active_tenant_id = "boostgame"
            db.delete(db.get(EtsySpyPicked, ("boostgame","1234567890")))
            db.commit()
            assert client.get(gallery_url).status_code == 404
            assert client.get(url).status_code == 404
            assert client.get(image["previewUrl"],
                headers={"If-None-Match":webp_response.headers["etag"]}).status_code == 404
    finally:
        db.close()
        engine.dispose()


def test_partial_imagegen_pack_is_visible_before_main_is_uploaded():
    # Slot 02 can finish before the Main. The Picked cell must show a real
    # saved thumbnail without pretending that slot 01 was published.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    tenant, listing = "boostgame", "1234567890"
    pack = "sp-" + "c" * 40
    url = f"/api/v1/etsy-spy/listing-images/{pack}/2/thumbnail?v=" + "e" * 12
    try:
        db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key=listing, pack_id=pack,
            slot=2, garment_code="G500",
            design_sha256="a" * 64, source_sha256="b" * 64,
            placement="front_center", output_sha256="d" * 64,
            thumbnail_sha256="e" * 64,
            drive_folder_id="oneFolderD12345",
            drive_thumbnail_folder_id="thumbFolderD12345",
            drive_file_id="remoteOriginal123456",
            drive_thumbnail_id="remoteThumb123456",
            native_width=1254, native_height=1254))
        db.commit()
        saved = listing_badges(db, tenant, {listing})
        assert saved[listing][0].pop("previewColorDisplay")["status"] == "review"
        assert saved[listing] == [{
            "garmentCode": "G500", "count": 1, "reviewCount": 1,
            "generationCounts": {"extension": 1, "muse": 0, "unknown": 0},
            "previewPackId": pack, "previewSlot": 2,
            "previewThumbnailUrl": url, "previewGenerationSource":"extension",
        }]
        assert listing_badges(db, "other-tenant", {listing}) == {}
        assert listing_badges(db, tenant, {"5555555555"}) == {}
        assert "mainThumbnailUrl" not in saved[listing][0]
    finally:
        db.close()
        engine.dispose()


def test_completed_native_preview_pack_never_claims_final_drive_manifest(monkeypatch):
    assert listing_preview_requires_review(1254, 1254)
    assert listing_preview_requires_review(None, 2000)
    assert not listing_preview_requires_review(2000, 2000)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    pack = "sp-" + "b" * 40
    tenant, listing = "boostgame", "1234567890"
    db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
    for slot in range(1, 11):
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key=listing, pack_id=pack,
            slot=slot, garment_code="C1717",
            design_sha256="c" * 64, source_sha256="d" * 64,
            placement="front_center", output_sha256=f"{slot:064x}",
            thumbnail_sha256="e" * 64,
            drive_folder_id="oneFolderD12345",
            drive_thumbnail_folder_id="thumbFolderD12345",
            drive_file_id=f"remoteOriginal{slot:02d}12345",
            drive_thumbnail_id=f"remoteThumb{slot:02d}12345",
            native_width=1254, native_height=1254))
    db.commit()

    async def must_not_store(**kwargs):
        raise AssertionError("Preview-only ten-role pack must not be finalized")
    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.store_listing_pack_manifest_to_drive",
        must_not_store)
    try:
        assert asyncio.run(_ensure_pack_manifest(
            db, tenant, listing, pack, "C1717", "c" * 64,
            "d" * 64, "front_center")) is None
        badges = listing_badges(db, tenant, {listing})[listing]
        assert badges[0]["count"] == 10
        assert badges[0]["reviewCount"] == 10
        assert db.query(EtsySpyListingImage).filter_by(
            drive_manifest_id=None).count() == 10
    finally:
        db.close()
        engine.dispose()


def test_existing_private_r2_cache_only_after_picked_acl(monkeypatch):
    """A fast R2 HIT cannot bypass the tenant/Picked check or serve PNG original."""
    from app.modules.etsy_spy import listing_image_shared_r2 as shared
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    principal = SimpleNamespace(active_tenant_id="boostgame",
        effective_permissions=frozenset({"etsy_spy.read"}),
        platform_admin=False, navigation_modules=frozenset({"etsy-spy"}))
    app = FastAPI()
    app.include_router(listing_image_router, prefix="/api/v1/etsy-spy")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_authenticated_principal] = lambda: principal
    pack = "sp-" + "b" * 40
    db.add(EtsySpyPicked(tenant_id="boostgame", listing_key="1234567890"))
    db.add(EtsySpyListingImage(
        tenant_id="boostgame", listing_key="1234567890",
        pack_id=pack, slot=1, garment_code="C1717",
        design_sha256="c" * 64, source_sha256="d" * 64,
        placement="front_center", output_sha256="e" * 64,
        thumbnail_sha256="f" * 64,
        drive_folder_id="privateDriveFolder123",
        drive_thumbnail_folder_id="privateThumbnailFolder123",
        drive_file_id="privateDriveFile123",
        drive_thumbnail_id="privateThumbnailFile123"))
    db.commit()
    config = shared.ExistingR2Config(
        bucket="creative-asset-video-cache",
        endpoint="https://example.r2.cloudflarestorage.com",
        access_key="fake", secret_key="fake",
        signing_secret="StrongTestSecret" * 5)
    requests = []
    async def cached_r2(_config, *, tenant_id, pack_id, slot, quality, sha256):
        requests.append((tenant_id, pack_id, quality))
        return b"verified-private-preview"
    async def deny_drive(**kwargs):
        raise AssertionError("Drive must not be called for a private R2 HIT")
    monkeypatch.setattr(shared, "config_for_tenant",
        lambda tenant: config if tenant == "boostgame" else None)
    monkeypatch.setattr(shared, "read_derivative", cached_r2)
    monkeypatch.setattr("app.modules.etsy_spy.imagegen_drive.read_design_from_drive",
                        deny_drive)
    image_url=f"/api/v1/etsy-spy/listing-images/{pack}/1/preview"
    try:
        with TestClient(app) as client:
            response = client.get(image_url)
            assert response.status_code == 200
            assert response.content == b"verified-private-preview"
            assert response.headers["X-CAM-Image-Cache"] == "R2-HIT"
            assert response.headers["content-type"].startswith("image/webp")
            assert requests == [("boostgame", pack, "preview")]
            assert client.get(image_url, headers={
                "If-None-Match": response.headers["ETag"]}).status_code == 304
            assert len(requests) == 1
            principal.active_tenant_id = "another-tenant"
            assert client.get(image_url).status_code == 404
            assert client.get(image_url, headers={
                "If-None-Match": response.headers["ETag"]}).status_code == 404
            assert len(requests) == 1
            principal.active_tenant_id = "boostgame"
            db.delete(db.get(EtsySpyPicked, ("boostgame", "1234567890")))
            db.commit()
            assert client.get(image_url).status_code == 404
            assert len(requests) == 1
    finally:
        db.close()
        engine.dispose()


def test_retired_v13_slot_bounds_reject_even_explicit_count():
    from fastapi import HTTPException

    with __import__("pytest").raises(HTTPException):
        verified_identity("1234567890", "sp-" + "a" * 40, 13, "C1717", expected_slots=13)
    with __import__("pytest").raises(HTTPException):
        verified_identity("1234567890", "sp-" + "a" * 40, 13, "C1717")
    with __import__("pytest").raises(HTTPException):
        verified_identity("1234567890", "sp-" + "a" * 40, 14, "C1717",
                          expected_slots=13)


def test_read_only_agent_coverage_includes_only_picked_listing_with_saved_png():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    app = FastAPI()
    app.include_router(listing_image_router, prefix="/api/v1/etsy-spy")
    app.dependency_overrides[get_db] = lambda: db
    agent, secret = create_agent(db, "boostgame", "CAM Image Agent / Coverage")
    for key in ("1234567890", "2345678901"):
        db.add(EtsySpyPicked(tenant_id="boostgame", listing_key=key))
    # 123 is Picked and has a saved PNG, 234 is Picked but image-less.
    # 345 is a saved historical image but is not currently Picked.
    for key, slot in (("1234567890", 2), ("3456789012", 1)):
        db.add(EtsySpyListingImage(
            tenant_id="boostgame", listing_key=key, pack_id="sp-" + "a" * 40,
            slot=slot, garment_code="C1717", design_sha256="a" * 64,
            source_sha256="b" * 64, placement="front_center",
            drive_folder_id="someFolder123456",
            drive_thumbnail_folder_id="thumbFolder123456",
            output_sha256="c" * 64, thumbnail_sha256="d" * 64,
            drive_file_id="someFile123456", drive_thumbnail_id="thumbFile123456",
            native_width=1254, native_height=1254))
    db.commit()
    try:
        with TestClient(app) as client:
            route = f"/api/v1/etsy-spy/image-agents/{agent.id}/listing-image-coverage"
            assert client.get(route).status_code == 401
            result = client.get(route, headers={"Authorization": "Bearer " + secret})
            assert result.status_code == 200
            assert result.json() == {
                "protocol": "cam-picked-listing-image-coverage-v1",
                "complete": True, "total": 1,
                "coveredListingIds": ["1234567890"],
                "museReservedListingIds": []}
            from app.modules.image_orchestrator import worker_driven as wd
            db.add(ProcessingJobModel(tenant_id="boostgame",job_type=wd.TYPE,
                entity_type=wd.ENTITY,entity_id="2345678901",
                idempotency_key="fixture-reservation",status="pending",
                payload_json={"protocol":wd.PROTOCOL}))
            db.commit()
            result=client.get(route,headers={"Authorization":"Bearer "+secret})
            assert result.status_code==200
            assert result.json()["museReservedListingIds"]==["2345678901"]
            assert result.json()["coveredListingIds"]==["1234567890"]
            assert result.json()["total"]==1
            assert db.query(EtsySpyListingImage).count() == 2
    finally:
        db.close()
        engine.dispose()


def test_v13_complete_preview_pack_does_not_publish_final_manifest(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    tenant, listing, pack = "boostgame", "1234567890", "sp-" + "e" * 40
    db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
    for slot in range(1, 14):
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key=listing, pack_id=pack,
            slot=slot, garment_code="C1717",
            design_sha256="c" * 64, source_sha256="d" * 64,
            placement="front_center", output_sha256=f"{slot:064x}",
            thumbnail_sha256="e" * 64, drive_folder_id="oneFolderD12345",
            drive_thumbnail_folder_id="thumbFolderD12345",
            drive_file_id=f"remoteOriginal{slot:02d}12345",
            drive_thumbnail_id=f"remoteThumb{slot:02d}12345",
            native_width=1254, native_height=1254))
    db.commit()

    async def fail_if_published(**kwargs):
        raise AssertionError("Preview PNGs must not be marked final")

    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.store_listing_pack_manifest_to_drive",
        fail_if_published)
    try:
        assert asyncio.run(_ensure_pack_manifest(
            db, tenant, listing, pack, "C1717", "c" * 64, "d" * 64,
            "front_center", expected_slots=13)) is None
        assert listing_badges(db, tenant, {listing})[listing][0]["count"] == 13
    finally:
        db.close()
        engine.dispose()



def test_delete_listing_image_removes_exact_drive_png_and_defers_regeneration(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    principal = SimpleNamespace(active_tenant_id="boostgame",
        effective_permissions=frozenset({"etsy_spy.read"}),
        platform_admin=False, navigation_modules=frozenset({"etsy-spy"}))
    app = FastAPI()
    app.include_router(listing_image_router, prefix="/api/v1/etsy-spy")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_authenticated_principal] = lambda: principal
    pack = "sp-" + "a" * 40
    listing, tenant = "1234567890", "boostgame"
    db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
    for slot in (1, 2):
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key=listing, pack_id=pack,
            slot=slot, garment_code="C1717", design_sha256="a" * 64,
            source_sha256="b" * 64, placement="front_center",
            drive_folder_id="garmentFolderD12345",
            drive_thumbnail_folder_id="thumbnailFolderD12345",
            drive_manifest_id="manifestFileD12345",
            output_sha256=(str(slot) * 64),
            thumbnail_sha256=("d" * 64),
            drive_file_id=f"originalFile{slot}123456",
            drive_thumbnail_id=f"previewFile{slot}123456",
            native_width=1254, native_height=1254))
    db.commit()
    agent, secret = create_agent(db, tenant, "CAM Image Agent / Delete Test")
    delete_url = (f"/api/v1/etsy-spy/listings/{listing}/listing-images/"
                  f"{pack}/1?sha256=" + "1" * 64)
    gallery_url = f"/api/v1/etsy-spy/listings/{listing}/listing-images"
    deleted = []

    async def delete_remote(**kwargs):
        deleted.append(kwargs)
        return {"original_deleted": True, "thumbnail_deleted": True}

    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.delete_listing_output_files_from_drive",
        delete_remote)
    try:
        with TestClient(app) as client:
            # Read-only users cannot delete media, and no Drive files are
            # touched by a forbidden, stale or cross-tenant request.
            assert client.delete(delete_url).status_code == 403
            principal.effective_permissions = frozenset({
                "etsy_spy.read", "etsy_spy.manage"})
            wrong = delete_url.replace("1" * 64, "f" * 64)
            assert client.delete(wrong).status_code == 409
            assert client.delete(delete_url.replace(listing, "9876543210")
                                 ).status_code == 404
            assert deleted == []

            async def drive_down(**kwargs):
                raise HTTPException(503, "Drive unavailable")
            monkeypatch.setattr(
                "app.modules.etsy_spy.imagegen_drive.delete_listing_output_files_from_drive",
                drive_down)
            assert client.delete(delete_url).status_code == 503
            assert client.get(gallery_url).json()["total"] == 2
            assert db.query(EtsySpyListingImageDeletion).count() == 0

            monkeypatch.setattr(
                "app.modules.etsy_spy.imagegen_drive.delete_listing_output_files_from_drive",
                delete_remote)
            response = client.delete(delete_url)
            assert response.status_code == 200, response.text
            assert response.json()["deleted"] is True
            assert response.json()["drive_deleted"] is True
            assert response.json()["auto_regenerated"] is False
            assert deleted == [{
                "tenant_id": tenant, "pack_id": pack, "slot": 1,
                "drive_file_id": "originalFile1123456",
                "drive_thumbnail_id": "previewFile1123456",
                "drive_folder_id": "garmentFolderD12345",
                "drive_thumbnail_folder_id": "thumbnailFolderD12345",
                "output_sha256": "1" * 64,
                "thumbnail_sha256": "d" * 64,
            }]
            assert db.get(EtsySpyListingImage, (tenant, listing, pack, 1)) is None
            remaining = db.get(EtsySpyListingImage, (tenant, listing, pack, 2))
            assert remaining is not None
            assert remaining.drive_manifest_id is None
            assert client.get(gallery_url).json()["total"] == 1
            assert listing_badges(db, tenant, {listing})[listing][0]["count"] == 1
            assert client.delete(delete_url).status_code == 404
            assert len(deleted) == 1

            pending = client.get(
                f"/api/v1/etsy-spy/image-agents/{agent.id}/"
                "listing-image-regeneration-pending",
                headers={"Authorization": "Bearer " + secret})
            assert pending.status_code == 200
            assert pending.json()["auto_queued"] is False
            assert pending.json()["total"] == 1
            assert pending.json()["slots"] == [{
                "listing_id": listing, "pack_id": pack, "slot": 1,
                "deleted_sha256": "1" * 64}]
            assert db.get(EtsySpyListingImageDeletion, (
                tenant, listing, pack, 1, "1" * 64)) is not None

            # Old local sync receipts must not put this same PNG back.
            upload_url = (f"/api/v1/etsy-spy/image-agents/{agent.id}/"
                          "listing-outputs")
            again = client.post(upload_url, json={
                "listing_id": listing, "pack_id": pack, "slot": 1,
                "garment_code": "C1717", "sha256": "1" * 64,
                "design_sha256": "a" * 64, "source_sha256": "b" * 64,
                "placement": "front_center",
                "drive_root_folder_id": "1JdCzemUBcLhfro5IbOq5jPze7rdDIJMl",
            }, headers={"Authorization": "Bearer " + secret})
            assert again.status_code == 409
            assert db.query(EtsySpyListingImage).count() == 1
    finally:
        db.close()
        engine.dispose()


def test_delete_listing_image_never_deletes_shared_remote_drive_asset(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyAgent.__table__, EtsySpyPicked.__table__,
        EtsySpyListingImage.__table__, EtsySpyListingImageDeletion.__table__, ProcessingJobModel.__table__])
    db = Session(engine)
    tenant, pack = "boostgame", "sp-" + "b" * 40
    principal = SimpleNamespace(active_tenant_id=tenant,
        effective_permissions=frozenset({"etsy_spy.read", "etsy_spy.manage"}),
        platform_admin=False, navigation_modules=frozenset({"etsy-spy"}))
    app = FastAPI()
    app.include_router(listing_image_router, prefix="/api/v1/etsy-spy")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_authenticated_principal] = lambda: principal
    db.add(EtsySpyPicked(tenant_id=tenant, listing_key="1234567890"))
    for slot in (1, 2):
        db.add(EtsySpyListingImage(
            tenant_id=tenant, listing_key="1234567890", pack_id=pack,
            slot=slot, garment_code="C1717", design_sha256="a" * 64,
            source_sha256="b" * 64, placement="front_center",
            drive_folder_id="garmentFolderD12345",
            drive_thumbnail_folder_id="thumbnailFolderD12345",
            output_sha256=("1" if slot == 1 else "2") * 64,
            thumbnail_sha256="d" * 64,
            drive_file_id="sharedOriginal12345",
            drive_thumbnail_id=f"thumbnail{slot}123456",
        ))
    db.commit()
    calls = []
    async def fail_if_called(**kwargs):
        calls.append(kwargs)
        raise AssertionError("must not delete shared media")
    monkeypatch.setattr(
        "app.modules.etsy_spy.imagegen_drive.delete_listing_output_files_from_drive",
        fail_if_called)
    try:
        with TestClient(app) as client:
            response = client.delete(
                f"/api/v1/etsy-spy/listings/1234567890/"
                f"listing-images/{pack}/1?sha256=" + "1" * 64)
            assert response.status_code == 409
            assert not calls
            assert db.query(EtsySpyListingImage).count() == 2
    finally:
        db.close()
        engine.dispose()
def test_generation_source_is_per_saved_image_and_legacy_lookup_is_tenant_bound():
    from datetime import datetime, timezone, timedelta
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        EtsySpyPicked.__table__, EtsySpyListingImage.__table__, ProcessingJobModel.__table__])
    tenant, listing = "boostgame", "1234567890"
    lite = "11111111-1111-4111-8111-111111111111"
    foreign = "22222222-2222-4222-8222-222222222222"
    unresolved = "33333333-3333-4333-8333-333333333333"
    pack = "sp-" + "f" * 40
    with Session(engine) as db:
        db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
        for job_id, owner in [(lite, tenant), (foreign, "other-tenant")]:
            db.add(ProcessingJobModel(id=job_id, tenant_id=owner,
                job_type="cam_muse_image_lite", entity_type="cam_muse_image",
                entity_id=listing, idempotency_key=job_id, status="completed"))
        now = datetime.now(timezone.utc)
        for slot, job_id, metadata, offset in [
            (1, None, None, 1),
            (2, "cam-image-pack-test", None, 6),
            (3, lite, None, 2),
            (4, foreign, None, 3),
            (5, unresolved, {"color_source": "generation_plan"}, 4),
            (6, unresolved, {"color_source": "verified_muse_plan"}, 5),
        ]:
            db.add(EtsySpyListingImage(
                tenant_id=tenant, listing_key=listing, pack_id=pack,
                slot=slot, garment_code="C1717", design_sha256="a"*64,
                source_sha256="b"*64, placement="front_center",
                output_sha256=str(slot)*64, thumbnail_sha256=str(slot)*64,
                drive_folder_id="folder", drive_thumbnail_folder_id="thumbfolder",
                drive_file_id=f"image{slot}", drive_thumbnail_id=f"thumb{slot}",
                native_width=1600, native_height=1600,
                source_job_id=job_id, sms_color_metadata=metadata,
                created_at=now+timedelta(seconds=offset)))
        db.commit()
        badge = listing_badges(db, tenant, {listing})[listing][0]
        assert badge["mainGenerationSource"] == "extension"
        assert badge["previewGenerationSource"] == "muse"
        assert badge["previewSlot"] == 2
        gallery = read_listing_gallery(listing, SimpleNamespace(active_tenant_id=tenant), db)
        sources = {i["slot"]: i["generationSource"] for i in gallery["groups"][0]["images"]}
        assert sources == {1:"extension", 2:"muse", 3:"muse", 4:"unknown",
                           5:"extension", 6:"muse"}
        assert "source_job_id" not in str(gallery)
        assert badge["generationCounts"] == {"extension": 2, "muse": 3, "unknown": 1}
        from sqlalchemy import select
        from app.modules.etsy_spy.listing_images import image_generation_source_expression
        sql_sources = dict(db.execute(select(
            EtsySpyListingImage.slot, image_generation_source_expression()
        ).where(EtsySpyListingImage.tenant_id == tenant)).all())
        assert sql_sources == sources
    engine.dispose()

def test_verified_native_muse_output_is_not_legacy_preview():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        EtsySpyPicked.__table__, EtsySpyListingImage.__table__,
        ProcessingJobModel.__table__])
    tenant, listing = "boostgame", "1234567890"
    pack = "sp-" + "a" * 40
    job_id = "12345678-1234-4234-8234-123456789abc"
    try:
        with Session(engine) as db:
            db.add(EtsySpyPicked(tenant_id=tenant, listing_key=listing))
            db.add(ProcessingJobModel(
                id=job_id, tenant_id=tenant, entity_id=listing,
                entity_type="cam_muse_image", job_type="cam_muse_image_worker_driven",
                idempotency_key=job_id, status="completed",
                payload_json={"packId": pack, "artworkSha256": "b"*64,
                    "sourceSha256": "c"*64, "receipts": {
                        "1": {"role":1, "imageSha256":"d"*64, "storageVerified":True,
                              "width":1600, "height":1600},
                        "2": {"role":2, "imageSha256":"a"*64, "storageVerified":True,
                              "width":1600, "height":1600},
                    }}))
            for slot, owner in ((1, "cam-image-wd-"+job_id),
                                (2, "cam-image-wd-"+job_id), (3, None)):
                db.add(EtsySpyListingImage(
                    tenant_id=tenant, listing_key=listing, pack_id=pack, slot=slot,
                    garment_code="C1717", placement="front",
                    design_sha256="b"*64, source_sha256="c"*64,
                    output_sha256="d"*64, thumbnail_sha256="e"*64,
                    drive_folder_id="folder", drive_thumbnail_folder_id="thumb",
                    drive_file_id="original", drive_thumbnail_id="thumbnail",
                    native_width=1600, native_height=1600, source_job_id=owner))
            db.commit()
            principal = SimpleNamespace(active_tenant_id=tenant)
            result = read_listing_gallery(listing, principal=principal, db=db)
            images = {image["slot"]:image for image in result["groups"][0]["images"]}
            assert images[1]["nativeMuseOutput"] is True
            assert images[1]["previewOnly"] is False
            assert images[1]["manifestReady"] is False
            assert images[2]["previewOnly"] and not images[2]["nativeMuseOutput"]
            assert images[3]["previewOnly"] and not images[3]["nativeMuseOutput"]
            badge = listing_badges(db,tenant,{listing})[listing][0]
            assert badge["count"] == 3 and badge["nativeMuseCount"] == 1
            assert badge["reviewCount"] == 2
            assert badge["generationCounts"] == {"muse":2,"extension":1,"unknown":0}
            try:
                read_listing_gallery(listing,principal=SimpleNamespace(active_tenant_id="other"),db=db)
            except HTTPException as error:
                assert error.status_code == 404
            else:
                raise AssertionError("cross-tenant gallery must be denied")
    finally:
        engine.dispose()
