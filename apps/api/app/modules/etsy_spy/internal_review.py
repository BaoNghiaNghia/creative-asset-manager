"""Private, immutable review receipts, isolated from printable designs and listing packs."""
import asyncio
import base64
import binascii
import hashlib
import io
import logging
import os
import re
import tempfile

from . import picked_neck as neck, picked_stock as stock
from uuid import uuid4

from fastapi import HTTPException, Response
from starlette.concurrency import run_in_threadpool
from PIL import Image
from sqlalchemy import select

from app.modules.processing.model import ProcessingJobModel as Job
from .extraction import EXTRACTION_JOB_TYPE, extraction_job_allowed
from .model import EtsySpyPicked as Picked, EtsySpyListingImageDeletion as Deleted
from .sms_listing_idea_lifecycle import render_blocked

REVIEW = "etsy_internal_png_review"
LIMIT = 20 * 1024 * 1024
SHA = re.compile("[a-f0-9]{64}")


# Pinned SHA-256 of (set id | existing held dispatch). Review-only pilot.
# No bearer, reservation, or right to generate is represented by these bindings.
SET_PILOTS = frozenset({
    "2fecf7302b1f64f4dc5b1e25b79eaee57ba163f0987b11128b758c70290b3807",
    "96868e8a3f454bbbb90563a829f5f86afb5eb38b26b945ee1f8e3c7cbb8ca307",
    "cf2cd9217eeb524bf4bab8a9fbbcbef2aed047615868aef3017a04a2b5c7cffc",
})


def _set_evidence(data, evidence, slot):
    batch, anchor = data.get("set_id"), data.get("parent_job_id")
    if (not isinstance(batch, str) or not re.fullmatch("set10-[a-f0-9]{40}", batch)
            or not isinstance(anchor, str) or not re.fullmatch("sg-[a-f0-9]{40}", anchor)
            or slot == 1 or evidence["source_job_id"] != f"{batch}-{slot:02d}"):
        raise HTTPException(422, "Invalid Picked set identity")
    evidence.update(set_id=batch, parent_job_id=anchor, label=f"Bộ 10 · C1717 · Ảnh {slot}")
    if slot == 3:
        refs = data.get("source_hashes")
        if (not isinstance(refs, list) or len(refs) != 4
                or not all(isinstance(v, str) and SHA.fullmatch(v) for v in refs) or len(set(refs)) != 4):
            raise HTTPException(422, "Invalid benefit references")
        evidence["source_hashes"] = refs


def _set_allowed(db, tenant, listing, item, d, pf):
    batch, child = item["set_id"], item["parent_job_id"]
    if hashlib.sha256(f"{batch}|{child}".encode()).hexdigest() not in SET_PILOTS:
        return False
    main = db.get(pf.Image, (tenant, listing, d["pack"], 1))
    if (not main or main.output_sha256 != d.get("qa", {}).get("1")
            or main.output_sha256 != d.get("visual_passes", {}).get("1")
            or main.source_sha256 != d["source"] or main.design_sha256 != d["design"]
            or main.output_sha256 == item["output_sha256"]):
        return False
    refs = {}
    for row in db.scalars(_query(tenant).where(Job.entity_id == listing)):
        old = row.payload_json
        if old.get("kind") != "picked_preview" or old.get("pack_id") != d["pack"]:
            continue
        if old["slot"] != item["slot"] and old["output_sha256"] == item["output_sha256"]:
            return False
        if old.get("set_id") == batch and old.get("parent_job_id") == child:
            refs[old["slot"]] = old["output_sha256"]
    return item["slot"] != 3 or [refs.get(i) for i in (4, 5, 6, 7)] == item["source_hashes"]


def _parse(data):
    kind = data.get("kind")
    listing = data.get("listing_id")
    source = data.get("source_sha256")
    digest = data.get("output_sha256")
    if (kind not in ("opaque_design", "held_design", "muse_preview", "picked_preview")
            or not isinstance(listing, str) or not re.fullmatch("[0-9]{5,20}", listing)
            or not all(isinstance(x, str) and SHA.fullmatch(x) for x in (digest, source))
            or data.get("print_ready") is not False or data.get("review_only") is not True):
        raise HTTPException(422, "Invalid review identity")
    evidence = {"kind": kind, "source_sha256": source, "output_sha256": digest,
                "print_ready": False, "rights_status": "unverified", "review_only": True}
    if kind in ("opaque_design", "held_design"):
        from .design_artifacts import DESIGN_POSITIONS
        from .image_recovery import UUID
        job, position, variant = (data.get(k) for k in ("job_id", "position", "variant"))
        if (not isinstance(job, str) or not re.fullmatch(UUID, job)
                or not isinstance(position, str) or position not in DESIGN_POSITIONS
                or type(variant) is not int or not 1 <= variant <= 12):
            raise HTTPException(422, "Invalid review position")
        evidence.update(job_id=job, position=position, variant=variant, label=f"{position} · V{variant}")
        key = f"{job}:{position}:{variant}"
    else:
        from .listing_images import verified_identity, _PLACEMENT
        pack, slot, garment, placement, design = (data.get(k) for k in
            ("pack_id", "slot", "garment_code", "placement", "design_sha256"))
        if (not all(isinstance(x, str) for x in (pack, garment, placement, design))
                or not _PLACEMENT.fullmatch(placement) or not SHA.fullmatch(design)):
            raise HTTPException(422, "Invalid preview evidence")
        picked = kind == "picked_preview"
        verified_identity(listing, pack, slot, garment, expected_slots=10)
        if picked:
            child = data.get("source_job_id")
            if (garment not in ("C1717", "G180", "G185", "G500") or not isinstance(child, str)
                    or ("set_id" not in data and not re.fullmatch("sg-[0-9a-f]{40}", child))
                    or digest in (design, source)):
                raise HTTPException(422, "Invalid Picked review evidence")
            evidence["source_job_id"] = child
        evidence.update(pack_id=pack, slot=slot, garment_code=garment, placement=placement,
                        design_sha256=design, label=f"{garment} · Ảnh {slot}")
        if picked:
            evidence["label"] = f"Picked · {garment} · Ảnh {slot}"
            if "set_id" in data:
                _set_evidence(data, evidence, slot)
        # One immutable receipt per pack slot across all delivery paths.
        key = f"{pack}:{slot}"
        if "stock_main" in data:
            if not picked or slot != 1 or garment not in ("C1717", "G180", "G185", "G500"):
                raise HTTPException(422, "Invalid stock role")
            stock.parse(listing, evidence, data)
            key += ":stock:" + evidence["stock_main"]["dispatch"]
        if picked and slot == 1 and "neck_review" in data:
            evidence["neck_review"] = data["neck_review"]
            if not neck.verified(listing, evidence):
                raise HTTPException(422, "Invalid collar review")
            key += ":" + child
    return listing, evidence, f"{REVIEW}:{listing}:{kind}:{key}"


def _picked_allowed(db, tenant, listing, item, owner, lock, ticket):
    """Private view of a held dispatch only. Never acquire, resume or acknowledge a role."""
    from . import picked_fleet as pf
    from .garment_bundles import plan_entity_id
    sku = item.get("garment_code") or "C1717"
    plan_eid = plan_entity_id(listing, sku)
    q = pf.rows(tenant).where(Job.entity_id == plan_eid).execution_options(populate_existing=True)
    plan = db.scalar(q.with_for_update() if lock else q)
    if not plan or not plan.claimed_by or owner != "etsy-image:" + plan.claimed_by:
        return False
    d, slot = plan.payload_json, item["slot"]
    if (d.get("garment_code") or "C1717") != sku:
        return False
    revising = slot == 1 and neck.active(tenant, listing, d)
    is_set = "set_id" in item
    child = item["parent_job_id"] if is_set else item["source_job_id"]
    parent_slot = 2 if is_set else slot
    if "stock_main" in item:
        if sku not in ("C1717", "G180", "G185", "G500") or not stock.allowed(tenant, listing, d, item, pf):
            return False
        parent_slot, child = d["slot"], item["stock_main"]["dispatch"]
        revising = revising or parent_slot != 1
    elif neck.front(tenant, slot, item["placement"], sku):
        if tenant == stock.REQUIRED or not neck.verified(listing, item):
            return False
    if (d.get("state") != "review" or d.get("reason") != "unconfirmed"
            or d.get("visual_policy") != pf.VISUAL or d.get("child") != child
            or d.get("slot") != parent_slot or (not revising and str(slot) in d.get("saved", {}))
            or d.get("pack") != item["pack_id"] or d.get("design") != item["design_sha256"]
            or d.get("placement") != item["placement"] or d.get("source") != item["source_sha256"]):
        return False
    if ticket is not None:
        import secrets
        if not (isinstance(ticket, str) and re.fullmatch("[a-f0-9]{48}", ticket)
                and secrets.compare_digest(pf.proof(ticket), d.get("token_hash", ""))):
            return False
    dispatch = db.scalar(pf.rows(tenant, pf.SEND).where(Job.entity_id == child,
                         Job.claimed_by == plan.claimed_by).execution_options(populate_existing=True))
    if not dispatch or dispatch.payload_json != dict(plan=plan.id, listing=plan_eid, slot=parent_slot):
        return False
    if is_set and not _set_allowed(db, tenant, listing, item, d, pf):
        return False
    from .garment_bundles import picked_garments
    picked = db.scalar(select(Picked).where(Picked.tenant_id == tenant, Picked.listing_key == listing))
    del_q = select(Deleted.listing_key).where(Deleted.tenant_id == tenant, Deleted.listing_key == listing)
    if picked is not None and picked_garments(picked) != ["C1717"]:
        del_q = del_q.where(Deleted.pack_id == d["pack"])
    return (picked is not None and pf.when(picked.picked_at).isoformat() == d.get("picked_at")
            and ((db.get(pf.Image, (tenant, listing, d["pack"], slot)) is not None) == revising)
            and not db.scalar(del_q.limit(1)))


def _allowed(db, tenant, listing, item, owner, *, lock=False, ticket=None):
    if item["kind"] == "picked_preview":
        return (not render_blocked(db, tenant, listing)
                and _picked_allowed(db, tenant, listing, item, owner, lock, ticket))
    if render_blocked(db, tenant, listing):
        from .internal_review_approvals import approved
        # Existing, explicitly approved previews can be inspected during a render hold.
        # All normal tenant, Picked, Muse reservation and deletion checks still apply.
        if not approved(tenant, owner, listing, item):
            return False
    if item["kind"] == "muse_preview":
        from app.modules.image_orchestrator.lite_api import reservation_blocks_legacy
        q = select(Picked).where(Picked.tenant_id == tenant, Picked.listing_key == listing)
        picked = db.scalar(q.with_for_update() if lock else q)
        return (picked is not None and reservation_blocks_legacy(db, tenant, listing)
                and db.get(Deleted, (tenant, listing, item["pack_id"], item["slot"],
                                     item["output_sha256"])) is None)
    q = select(Job).where(Job.id == item["job_id"], Job.tenant_id == tenant,
        Job.entity_id == listing, Job.entity_type == "etsy_listing", Job.job_type == EXTRACTION_JOB_TYPE,
        Job.claimed_by == owner, Job.status == "completed", Job.cancellation_requested.is_(False))
    job = db.scalar(q.with_for_update() if lock else q)
    if not job or not extraction_job_allowed(db, tenant, job):
        return False
    payload = job.payload_json or {}
    result = payload.get("result") or {}
    return (payload.get("execution_provider") != "gemini_web" and not payload.get("source_review")
            and result.get("status") == "needs_ai" and result.get("engine") == "ai_review"
            and result.get("source_sha256") == item["source_sha256"])


def _decode(encoded, item):
    reason = "encoding"
    try:
        if not isinstance(encoded, str) or len(encoded) > 4*((LIMIT+2)//3):
            raise ValueError
        png = base64.b64decode(encoded, validate=True)
        reason = "size"
        if not 57 <= len(png) <= LIMIT:
            raise ValueError
        reason = "sha_mismatch"
        if hashlib.sha256(png).hexdigest() != item["output_sha256"]:
            raise ValueError
        reason = "png_header"
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            w, h = image.size
            # Small sleeve artwork may be useful for inspection even if unprintable.
            minimum = 1 if item["kind"] == "held_design" else 256
            reason = "dimensions"
            if not minimum <= min(w,h) or max(w,h) > 4096:
                raise ValueError
            reason = "png_format"
            if (image.is_animated
                    or image.mode not in ("RGBA", "RGB", "P") or not png.endswith(b"IEND\xaeB\x60\x82")):
                raise ValueError
            reason = "png_integrity"
            image.verify()
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            image.load()
            reason = "alpha"
            if item["kind"] == "opaque_design":
                if image.convert("RGBA").getchannel("A").getextrema() != (255,255):
                    raise ValueError
            elif item["kind"] == "held_design":
                # Keep fully opaque images on the existing immutable receipt path.
                lo, hi = image.convert("RGBA").getchannel("A").getextrema()
                if lo == 255 or hi == 0:
                    raise ValueError
            elif w != h or (w >= 2000 and item["kind"] != "picked_preview"):
                reason = "non_square" if w != h else "preview_resolution"
                raise ValueError
        item.update(width=w, height=h)
        return png
    except (ValueError, TypeError, OSError, SyntaxError, binascii.Error, Image.DecompressionBombError):
        # Only fixed reason codes. Never log submitted bytes, names or hashes.
        logging.getLogger("uvicorn.error").info("internal_review rejected image=%s", reason)
        raise HTTPException(422, "Invalid internal review PNG or SHA") from None


def _persist(tenant, identity, png):
    from .image_agent import _storage_path, storage_capacity
    target = _storage_path(tenant, identity)
    if target.exists():
        if target.is_symlink() or target.read_bytes() != png:
            raise HTTPException(409, "Review data conflict")
        return
    capacity = storage_capacity(len(png))
    if not capacity["ready"]:
        from .image_agent import storage_error
        raise storage_error(capacity.get("reason", "storage_unavailable"))
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pending") as tmp:
        tmp.write(png)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, target)


def prepare(db, device, data):
    tenant, owner = device.tenant_id, "etsy-image:" + device.id
    listing, item, key = _parse(data)
    ticket = (data.get("fleet_ticket") or "") if item["kind"] == "picked_preview" else None
    if not _allowed(db, tenant, listing, item, owner, ticket=ticket):
        raise HTTPException(409, "Review source unavailable")
    png = _decode(data.get("png_base64"), item)
    if "stock_main" in item:
        stock.verify(listing, item, data, png)
    return tenant, owner, listing, item, key, ticket, png


# Bound peak decoded PNG memory independently of the general HTTP pool.
_REVIEW_DECODE = asyncio.Semaphore(2)


def _prepare_managed(db, device, data):
    prepared = prepare(db, device, data)
    tenant, owner, listing, item, key, ticket, png = prepared
    old = db.scalar(select(Job).where(Job.tenant_id == tenant, Job.idempotency_key == key))
    if old and (old.job_type != REVIEW or old.entity_id != listing or old.claimed_by != owner
                or old.cancellation_requested or old.status != "completed" or old.payload_json != item):
        raise HTTPException(409, "Immutable review receipt changed")
    # No long-lived DB locks during network I/O. Retry finds the same Drive identity.
    db.rollback()
    return prepared


async def receive_managed(db, device, data):
    from . import private_review_drive as remote
    if device.tenant_id != remote.TENANT:
        return receive(db, device, data)
    # Run the synchronous permission checks, PNG decoding and initial
    # receipt lookup off the API event loop. The DB session is never shared
    # concurrently, and Drive I/O starts only after releasing the transaction.
    async with _REVIEW_DECODE:
        prepared = await run_in_threadpool(_prepare_managed, db, device, data)
    tenant, _, _, item, key, _, png = prepared
    ref = await remote.put(tenant, key, item["output_sha256"], png)
    return await run_in_threadpool(finish, db, prepared, ref)


def receive(db, device, data):
    from .private_review_drive import TENANT
    if device.tenant_id == TENANT:
        raise HTTPException(503, "Managed review required")
    return finish(db, prepare(db, device, data), None)


def finish(db, prepared, ref):
    tenant, owner, listing, item, key, ticket, png = prepared
    # Revalidate the source, dispatch, pack and tenant after Drive I/O.
    if not _allowed(db, tenant, listing, item, owner, lock=True, ticket=ticket):
        raise HTTPException(409, "Review source unavailable")
    old = db.scalar(select(Job).where(Job.tenant_id == tenant, Job.idempotency_key == key))
    if old and (old.job_type != REVIEW or old.entity_id != listing or old.claimed_by != owner
                or old.cancellation_requested or old.status != "completed" or old.payload_json != item):
        raise HTTPException(409, "Immutable review receipt changed")
    # Serialize the shared on-disk quota across tenants and API processes.
    if ref is None and db.get_bind().dialect.name == "postgresql":
        from sqlalchemy import func
        db.scalar(select(func.pg_advisory_xact_lock(78090124471192)))
    identity = old.id if old else str(uuid4())
    if not old:
        db.add(Job(id=identity, tenant_id=tenant, job_type=REVIEW, entity_type="etsy_internal_review",
                   entity_id=listing, idempotency_key=key, status="completed", claimed_by=owner,
                   provider_key="internal_review", provider_scope="external", payload_json=item))
        db.flush()
    try:
        if ref is None:
            _persist(tenant, identity, png)
        else:
            from .private_png_locations import attach
            attach(db, tenant, identity, key, item["output_sha256"], ref)
    except OSError:
        from .image_agent import storage_error
        raise storage_error() from None
    db.commit()
    return dict(ok=True, review_id=identity, listing_id=listing, output_sha256=item["output_sha256"],
                status="internal_review", print_ready=False, already_saved=bool(old))


def _query(tenant):
    return select(Job).where(Job.tenant_id == tenant, Job.job_type == REVIEW,
        Job.entity_type == "etsy_internal_review", Job.status == "completed",
        Job.cancellation_requested.is_(False))


def summaries(db, tenant, listings, *, designs=None):
    groups = {}
    if listings:
        from .picked_native_approval import approved_keys
        approved = approved_keys(db, tenant, listings)
        rows = db.scalars(_query(tenant).where(Job.entity_id.in_(listings)).order_by(Job.idempotency_key))
        for row in rows:
            data = row.payload_json
            if data.get("kind") == "picked_preview" and (
                    row.entity_id, data["pack_id"], data["slot"], data["output_sha256"]) in approved:
                continue
            # A later validated mapping supersedes the exact same preview in the UI.
            if data["kind"] not in ("muse_preview", "picked_preview") and designs and any(
                x.get("output_sha256") == data["output_sha256"]
                for x in designs.get(row.entity_id, ())
            ):
                continue
            groups.setdefault(row.entity_id, []).append(dict(id=row.id, kind=data["kind"],
                label=data["label"], width=data["width"], height=data["height"], print_ready=False))
    return groups


async def original(db, tenant, review_id, *, thumbnail=False):
    from .image_agent import _storage_path
    job = db.scalar(_query(tenant).where(Job.id == review_id))
    if not job or not _allowed(db, tenant, job.entity_id, job.payload_json, job.claimed_by):
        raise HTTPException(404, "Review not found")
    from .private_png_locations import pointer
    from .private_review_drive import read
    location = pointer(db, tenant, job.id)
    sha = job.payload_json["output_sha256"]
    if location:
        ref, key = location.payload_json, job.idempotency_key
        db.rollback()
        png = await read(tenant, key, sha, ref)
        job = db.scalar(_query(tenant).where(Job.id == review_id))
        if (not job or job.payload_json["output_sha256"] != sha
                or not _allowed(db, tenant, job.entity_id, job.payload_json, job.claimed_by)):
            raise HTTPException(404, "Review not found")
    else:
        target = _storage_path(tenant, job.id)
        if not target.is_file() or target.is_symlink() or target.stat().st_size > LIMIT:
            raise HTTPException(404, "Review unavailable")
        png = target.read_bytes()
    if hashlib.sha256(png).hexdigest() != sha:
        raise HTTPException(409, "Review checksum mismatch")
    if thumbnail:
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            image.thumbnail((448, 228), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            png = buffer.getvalue()
    return Response(png, media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": 'inline; filename="internal-review.png"'})
