"""Bounded image-only deadline maintenance for a trusted future scheduler.

No admission, renderer, storage, resource release or activation. Transactions
are caller-owned. Periodic deadline evaluation preserves in-flight leases and
the repository's immutable wave release decision. Scheduler installation is
separate from this module.
"""
from sqlalchemy import String, cast, or_, select
from . import policy as p, repository as repo
from .model import ImageBatch

def advance_due_barriers(db, tenant: str, now: int, *, limit: int=20,
                         test_sqlite: bool=False) -> dict:
    p.require(type(now) is int and now>=0 and type(limit) is int
              and 1<=limit<=20, "image_maintenance_input_invalid")
    flags={"test_sqlite":test_sqlite}
    flow=repo.lock_flow(db,tenant,**flags)
    if not flow.running:
        return {"flowRunning":False,"evaluated":0,"released":[],"moreDue":False}
    # JSON null and SQL NULL are both historical unset representations.
    # Bounded, oldest first; released rows fall out of the next tick.
    ids=list(db.scalars(select(ImageBatch.batch_id).where(
        ImageBatch.tenant_id==tenant,
        ImageBatch.created_at<=now-p.BARRIER_SECONDS,
        or_(ImageBatch.release_decision.is_(None),
            cast(ImageBatch.release_decision,String)=="null")
    ).order_by(ImageBatch.created_at,ImageBatch.batch_id).limit(limit+1)))
    released=[]
    for bid in ids[:limit]:
        result=repo.release_barrier(db,tenant,bid,now,**flags)
        p.require(result["open"],"due_barrier_did_not_open")
        released.append({"batchId":bid,"wave2Eligible":result["wave2_eligible"],
                         "isolated":result["isolated"]})
    return {"flowRunning":True,"evaluated":min(limit,len(ids)),
            "released":released,"moreDue":len(ids)>limit}

def resume_one(db,tenant,now,*,identity,resource_id,test_sqlite=False):
    """Bounded routine maintenance, before admission. No renderer or Drive calls.

    Expired unresolved dispatch remains fenced for recovery evidence. An
    already resolved adaptive command may resume from its durable receipts.
    An idle, formerly isolated single pack can re-enter Wave 2 without
    changing its pack identity, role attempts or old barrier receipt.
    """
    from . import recovery, live_runtime
    from .model import ImageCommand,ImagePack,ImageRole,ImageUploadIntent
    from app.modules.render_resources.model import RenderResource
    repo._transaction(db,test_sqlite=test_sqlite)
    resource=db.get(RenderResource,(tenant,resource_id))
    if (resource is None or resource.shared_with_video or not resource.integration_verified
        or identity.tenant!=tenant):
        return {"action":"resource_unverified"}
    if resource.owner_flow is not None:
        if (resource.owner_flow!="image" or resource.owner_worker!=identity.worker
                or resource.expires_at is None):
            return {"action":"resource_busy"}
        if resource.expires_at>now:
            return {"action":"active"}
        cmd=db.get(ImageCommand,(tenant,resource.owner_operation))
        if cmd is None or cmd.status!="claimed":
            return {"action":"awaiting_reconciliation"}
        return recovery.recover_expired(db,tenant,cmd.command_id,now,
            test_sqlite=test_sqlite,routine=True)
    candidates=db.execute(select(ImageCommand,ImagePack).join(ImagePack,
        (ImageCommand.tenant_id==ImagePack.tenant_id)&
        (ImageCommand.pack_id==ImagePack.pack_id))
        .join(ImageBatch,(ImageBatch.tenant_id==ImagePack.tenant_id)&
              (ImageBatch.batch_id==ImagePack.batch_id))
        .where(ImageCommand.tenant_id==tenant,ImageCommand.wave==2,
            ImageCommand.status=="pending",ImagePack.garment_sku=="C1717")
        .order_by(ImageBatch.created_at.desc(),ImagePack.listing_key,
                  ImageCommand.command_id).limit(100)).all()
    for cmd,pack in candidates:
        if pack.lease_state is not None or not live_runtime.admission_ready(db,identity,pack):
            continue
        batch=db.get(ImageBatch,(tenant,pack.batch_id))
        if batch is None or len(batch.pack_ids)!=1 or batch.pack_ids!=[pack.pack_id]:
            continue
        decision=batch.release_decision
        if decision and pack.pack_id not in decision.get("isolated",[]):
            continue
        roles=list(db.scalars(select(ImageRole).where(ImageRole.tenant_id==tenant,
            ImageRole.pack_id==pack.pack_id).order_by(ImageRole.role)))
        if ([x.role for x in roles]!=list(range(1,14))
            or not all(x.status=="verified" for x in roles[:4])
            or not all(x.status in ("verified","pending") for x in roles)
            or db.scalar(select(ImageCommand.command_id).where(
                ImageCommand.tenant_id==tenant,ImageCommand.pack_id==pack.pack_id,
                ImageCommand.status.in_(("claimed","hold"))).limit(1)) is not None
            or db.scalar(select(ImageUploadIntent.attempt_id).where(
                ImageUploadIntent.tenant_id==tenant,ImageUploadIntent.pack_id==pack.pack_id,
                ImageUploadIntent.status.in_(("pending","reconcile_required"))).limit(1)) is not None):
            continue
        # Both release and isolated recovery independently recheck the
        # locked aggregate. Existing barrier history is never overwritten.
        if decision:
            new_id="resume-"+p.canonical_sha([tenant,pack.pack_id,batch.batch_id])[:40]
            result=recovery.requeue_isolated(db,tenant,pack.pack_id,new_id,now,
                                            test_sqlite=test_sqlite)
            if result["action"]!="requeued_isolated":
                return result
            bid=new_id
        else:
            bid=batch.batch_id
        result=repo.release_barrier(db,tenant,bid,now,test_sqlite=test_sqlite)
        p.require(result["open"] and pack.pack_id in result["wave2_eligible"],
                  "routine_wave2_release_failed")
        return {"action":"wave2_resumed","listingId":pack.listing_key}
    return {"action":"idle"}
