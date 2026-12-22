"""Tenant-local pointers. Never mix immutable review payloads and media locations."""
from sqlalchemy import select
from .internal_review import Job
from .private_review_drive import asset, require

KIND = "etsy_private_png_location_v1"


def pointer(db, tenant, identity):
    return db.scalar(select(Job).where(
        Job.job_type == KIND, Job.entity_type == "private_png", Job.tenant_id == tenant,
        Job.entity_id == identity, Job.idempotency_key == KIND + ":" + identity,
        Job.status == "completed", Job.cancellation_requested.is_(False)))


def attach(db, tenant, identity, key, sha, ref):
    require(ref.get("asset") == asset(key, sha) and ref.get("sha") == sha)
    old = pointer(db, tenant, identity)
    if old:
        require(old.payload_json == ref)
    else:
        db.add(Job(job_type=KIND, entity_type="private_png", tenant_id=tenant,
                   entity_id=identity, idempotency_key=KIND + ":" + identity, status="completed",
                   provider_key="private_drive", provider_scope="external", payload_json=ref))
        db.flush()


def lookup(db, tenant, identity, sha):
    from .internal_review import _query
    job = db.scalar(_query(tenant).where(Job.id == identity))
    require(job is not None and job.payload_json["output_sha256"] == sha)
    row = pointer(db, tenant, identity)
    return (job.idempotency_key, row.payload_json) if row else None

def design_key(job_id, asset_id, part="original"):
    return f"design:{job_id}:{asset_id}:{part}"


def design(db, tenant, job_id, asset_id, sha):
    from .private_review_drive import TENANT
    if tenant != TENANT:
        return None
    key = design_key(job_id,asset_id)
    found = pointer(db,tenant,key)
    if not found:
        return None
    ref = found.payload_json
    require(ref.get("asset") == asset(key,sha) and ref.get("sha") == sha)
    result = dict(drive_file_id=ref["remote"],output_sha256=sha)
    name = design_key(job_id, asset_id, "thumbnail")
    thumb = pointer(db,tenant,name)
    if thumb:
        t = thumb.payload_json
        require(t["asset"] == asset(name,t["sha"]))
        result.update(drive_thumbnail_id=t["remote"],thumbnail_sha256=t["sha"])
    return result


async def save_single(db, tenant, job_id, asset_id, sha, raw):
    from . import private_review_drive as storage
    key = design_key(job_id, asset_id)
    ref = await storage.put(tenant, key, sha, raw)
    attach(db,tenant,key,key,sha,ref)
