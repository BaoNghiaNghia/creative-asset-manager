"""Single-product admission guard; terminal jobs must not stop the queue.

No reset, deletion, new attempt or state mutation. Only a quiescent pack with
an irrecoverably held role may be skipped. An outstanding lease, claim,
uncertain dispatch or storage intent always blocks automatic admission.
"""
from sqlalchemy import select
from . import policy as p
from .model import ImagePack, ImageRole, ImageCommand, ImageUploadIntent

UNCERTAIN = frozenset(("dispatch_uncertain","upload_pending","reconcile_required"))

def terminal_blocked(db, pack):
    if pack.lease_state is not None:
        return False
    rows=list(db.scalars(select(ImageRole).where(
        ImageRole.tenant_id==pack.tenant_id,ImageRole.pack_id==pack.pack_id)
        .order_by(ImageRole.role)))
    if [r.role for r in rows]!=list(range(1,14)):
        return False
    if any(r.status in UNCERTAIN for r in rows):
        return False
    if db.scalar(select(ImageCommand.command_id).where(
        ImageCommand.tenant_id==pack.tenant_id,ImageCommand.pack_id==pack.pack_id,
        ImageCommand.status=="claimed").limit(1)) is not None:
        return False
    if db.scalar(select(ImageUploadIntent.attempt_id).where(
        ImageUploadIntent.tenant_id==pack.tenant_id,ImageUploadIntent.pack_id==pack.pack_id,
        ImageUploadIntent.status.in_(("pending","reconcile_required"))).limit(1)) is not None:
        return False
    # Exhausted wave claims can strand a pack without an exhausted role.
    commands=list(db.scalars(select(ImageCommand).where(
        ImageCommand.tenant_id==pack.tenant_id,ImageCommand.pack_id==pack.pack_id)))
    for cmd in commands:
        if (cmd.status=="hold" and cmd.wave in p.WAVES
            and (pack.wave_claims or {}).get(str(cmd.wave),0)>=p.MAX_WAVE_CLAIMS
            and any(rows[n-1].status!="verified" for n in p.WAVES[cmd.wave])):
            return True
    repair=(pack.ack_state or {}).get(p.REPAIR_METADATA_KEY)
    # A HOLD at any mandatory role prevents 13/13. Explicitly granted repair
    # changes it back to pending; an unconsumed repair slot is never ignored.
    for r in rows:
        if r.status!="hold":
            continue
        slot=p.repair_slot(repair,r.role)
        if slot is not None and slot.get("repairAttemptId") is None:
            continue
        stats=p.attempt_stats(r.status,r.attempts,repair,r.role)
        if stats["attemptCount"]>=stats["attemptLimit"]:
            return True
    return False

def another_working_pack(db, tenant, *, exclude_pack_id=None):
    """Call under the existing tenant admission lock.

    All incomplete packs except conclusively quiescent exhausted holds block
    new single-product admission. Stream the rows to avoid a fixed history cap.
    """
    incomplete=select(ImageRole.pack_id).where(
        ImageRole.tenant_id==tenant,ImageRole.status!="verified").distinct()
    query=select(ImagePack).where(
        ImagePack.tenant_id==tenant,ImagePack.pack_id.in_(incomplete))
    if exclude_pack_id is not None:
        query=query.where(ImagePack.pack_id!=exclude_pack_id)
    packs=db.scalars(query.execution_options(yield_per=100))
    try:
        return any(not terminal_blocked(db,row) for row in packs)
    finally:
        packs.close()