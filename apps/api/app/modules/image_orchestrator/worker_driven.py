"""Worker-driven 13-image transport. CAM owns leases and storage; Muse owns
rendering, skill revisions, visual QA and local retries. No new DB table."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from app.core.database import get_db
from app.domain.processing.types import JOB_TYPES
from app.domain.providers.contracts import StorageProviderError
from app.modules.etsy_spy.model import (
    EtsySpyPicked as Picked, EtsySpyListing as Listing,
    EtsySpyListingImage as Gallery, EtsySpyListingImageDeletion as Deleted,
)
from app.modules.processing.model import ProcessingJobModel as Job
from app.modules.muse_bridge.worker_accounts import (
    DISABLED_IMAGE_WORKER, WorkerAccountConfigError, activated_image_workers, gateway_account_bindings,
    load_roster, read_registration,
)
from . import candidate_discovery, policy as p, shared_image_policy as sp
from app.modules.muse_bridge.router import _operator
from app.modules.muse_bridge import adult_subject
from app.modules.muse_bridge.worker_failover import manual_worker_allowed
from app.modules.render_resources import service as account_resources
from .identity import ImageIdentity
from .lite_api import (RedactedRoute, check, inspect_png, lock_tenant,
                       TYPE as LITE_TYPE, MAX_BYTES, private)
from .model import ImagePack, ImageFlowControl
from app.modules.etsy_spy import sms_color_v3 as colors_v3

TYPE = "cam_muse_image_worker_driven"
ENTITY = "cam_muse_image"
PROTOCOL = "CAM_MUSE_IMAGE_WORKER_DRIVEN_V1"
LEASE_RECOVERY = "CAM_IMAGE_LEASE_RECOVERY_V1"
PREFIX = "/api/v1/muse-bridge/image-jobs"
ROSTER = "muse-image-worker-driven-v1.json"
PENDING_IMAGE_WORKERS = frozenset(("muse-image-03", "muse-image-04"))
ROLE_IDS = set(range(1,13+1))
LEASE_SECONDS = 1800
PROGRESS_TIMEOUT_SECONDS = 600
POOL_PROTOCOL = "CAM_IMAGE_AUTONOMOUS_POOL_V2"
POOL_STALL_FENCE_SECONDS = 1800
POOL_EXPIRED_ISOLATION_SECONDS = 60
# Explicitly reported provider refusals require review, not another renderer.
# The generic worker_retry code does not establish a policy refusal.
HOLD_ERRORS = frozenset(("provider_policy_refusal", "integrity_check_failed",
                         "renderer_integrity_unclassified", *adult_subject.HOLD_CODES))
POOL_BREAKER_SECONDS = 600
POOL_PRESTART_RELEASE_SECONDS = 15
POOL_PRESTART_RETRY_SECONDS = 1800
# Keep the shared safety floor, then prefer a different eligible worker.
POOL_PRESTART_OWNER_AVOID_SECONDS = 3600
POOL_FAILURE_EVENTS = frozenset(("zero_output_failure", "prestart_release"))
POOL_RECOVERY_GRACE_SECONDS = 300
POOL_TRANSIENT_ERRORS = frozenset(("worker_retry","worker_stall","worker_upload_retry",
    "renderer_unavailable","renderer_failed","image_generation_failed"))
UPLOAD_SECONDS = 240
UPLOAD_FENCE_SECONDS = 600


def storage_retry_policy(exc):
    """Keep immutable upload intents; shorten only typed, safe retry classes."""
    cause = exc
    for _ in range(6):
        if isinstance(cause, StorageProviderError):
            code = cause.code
            if code in {"drive_admission_busy", "managed_storage_refresh_busy",
                        "managed_storage_refresh_lost", "managed_storage_refresh_transient"}:
                return 45, code
            if code == "drive_upload_retry_same_sha":
                return 90, code
            if code in {"managed_storage_refresh_rejected", "managed_storage_client_invalid",
                        "managed_storage_unauthorized", "managed_storage_forbidden",
                        "managed_storage_connection_changed", "drive_identity_conflict",
                        "drive_identity_journal_full", "managed_storage_object_missing"}:
                return UPLOAD_FENCE_SECONDS, code
        cause = getattr(cause, "__cause__", None)
        if cause is None:
            break
    if isinstance(exc, asyncio.TimeoutError):
        return UPLOAD_FENCE_SECONDS, "storage_timeout_ambiguous"
    if isinstance(exc, HTTPException) and exc.status_code in (409, 422):
        return UPLOAD_FENCE_SECONDS, "storage_proof_conflict"
    return UPLOAD_FENCE_SECONDS, "storage_unclassified"
STORAGE_ONLY_ERRORS = frozenset(('worker_upload_retry', 'storage_retry', 'image_upload_retry_same_sha', 'drive_upload_retry_same_sha'))
MAX_CLAIMS = 5
AUTO_MISSING_RECOVERY = "CAM_IMAGE_AUTO_MISSING_RECOVERY_V1"
AUTO_MISSING_KEY = "autoMissingRecovery"
AUTO_MISSING_PEER_SECONDS = 3600
FINAL_INFOGRAPHIC_REPAIR = "CAM_IMAGE_FINAL_INFOGRAPHIC_REPAIR_V1"
CLAIM_SCAN_LIMIT = 500
GATEWAY_OFFER_SCAN_LIMIT = 100
SHA = r"^[a-f0-9]{64}$"
WORKER = re.compile(r"muse-image-[0-9]{2,3}\Z")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{48,128})\Z")
assert TYPE not in JOB_TYPES
# Preserve the legacy error detail while exposing only allowlisted schema
# field names. Never return validation inputs, unknown keys, secrets or URLs.
_DIAGNOSTIC_FIELDS=frozenset(("expectedEpoch","expectedLeaseExpiresAt",
    "expectedCompletedRoles","priorWorkReconciled","rendererIdle","outboxResolved",
    "retryAfterSeconds","providerCooldownSeconds","lease","holdReason","epoch",
    "outcome","errorCode","providerCooldown","state","progressSeq","resumeJobId",
    "claimRequestId","claimSecret","recoverUnstarted","repairFinalInfographic","colorPlanProtocol","after","gatewayOfferId"))

from fastapi.routing import APIRoute

class WorkerRequestRoute(APIRoute):
    def get_route_handler(self):
        original=super().get_route_handler()
        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                fields=set()
                for item in exc.errors():
                    loc=item.get("loc",())
                    if len(loc)>1 and loc[0]=="body" and isinstance(loc[1],str) and loc[1] in _DIAGNOSTIC_FIELDS:
                        fields.add(loc[1])
                    else:
                        fields.add("request_schema")
                raise HTTPException(422,"invalid_image_request",headers={
                    "X-CAM-Invalid-Fields":",".join(sorted(fields))}) from None
        return handler

router = APIRouter(prefix=PREFIX,tags=["muse-image-worker-driven"],route_class=WorkerRequestRoute)
policy_router = APIRouter(prefix=sp.BASE,tags=["muse-image-shared-policy"],route_class=RedactedRoute)
Db = Annotated[Session,Depends(get_db)]


def utc():
    return datetime.now(timezone.utc)


def aware(d):
    return d.replace(tzinfo=timezone.utc) if d and d.tzinfo is None else d


def pool_enabled():
    return os.getenv("CAM_MUSE_IMAGE_AUTONOMOUS_POOL_ENABLED","true").lower().strip()=="true"


def parse_stamp(raw):
    if not isinstance(raw,str):
        return None
    try:
        value=datetime.fromisoformat(raw.replace("Z","+00:00"))
        return value if value.tzinfo else None
    except (ValueError,TypeError):
        return None


def worker_health(db,who,now=None):
    """Separate account cooldown / bounded failure circuit from pack ownership.
    Only the authenticated worker's own history is queried, within its tenant.
    No extra schema or renderer authority.
    """
    now=now or utc()
    cd=Job.payload_json["poolCooldownUntil"][who.worker].as_string()
    cooldown=parse_stamp(db.scalar(jobs(who.tenant).with_only_columns(func.max(cd))))
    if cooldown and cooldown>now:
        return {"state":"cooldown","retryAt":cooldown,"claimAllowed":False}
    if not pool_enabled():
        return {"state":"ready","retryAt":None,"claimAllowed":True}
    record=Job.payload_json["poolHealth"][who.worker]
    at=record["at"].as_string()
    kind=record["kind"].as_string()
    rows=db.execute(jobs(who.tenant).with_only_columns(at,kind).where(at.is_not(None))
                   .order_by(at.desc(),Job.id).limit(2)).all()
    return failure_circuit(rows,now) or {"state":"ready","retryAt":None,"claimAllowed":True}


def failure_circuit(rows,now):
    # The two most recent pack-local failure signals are worker-scoped.
    # A healthy receipt or success between failures breaks this streak.
    if len(rows)==2 and all(r[1] in POOL_FAILURE_EVENTS for r in rows):
        stamps=[parse_stamp(r[0]) for r in rows]
        if all(stamps) and now>=stamps[0]>=stamps[1]>=now-timedelta(hours=2):
            until=stamps[0]+timedelta(seconds=POOL_BREAKER_SECONDS)
            return {"state":"recovering" if until>now else "probe",
                    "retryAt":until if until>now else None,"claimAllowed":until<=now}
    return None


def public_worker_health(health):
    """Legacy workers use state=ready to admit a fresh claim.
    An expired breaker permits a single probe, not another wait. Expose
    compatible readiness without hiding the circuit phase or altering
    the server-side cooldown/lease checks.
    """
    if health["state"]=="probe" and health["claimAllowed"] is True:
        return {**health,"state":"ready","circuitPhase":"probe"}
    return health


def claim_admission(transport,manual,sync,health,gateway_block):
    # Same gates and order for config and discovery. Diagnostic only;
    # claim-next independently revalidates every gate under the lock.
    if not transport:return False,"image_claims_stopped"
    if not manual:return False,"image_worker_manually_paused"
    if not health["claimAllowed"]:return False,"image_worker_"+health["state"]
    if not sync:return False,"image_policy_sync_required"
    if gateway_block:return False,gateway_block
    return True,None


def health_event(job,worker,kind,now):
    events=dict(job.payload_json.get("poolHealth",{}))
    events[worker]={"kind":kind,"at":now.isoformat()}
    set_data(job,poolHealth=events)


def prestart_release(job, body, now):
    """A genuine unused active grant returned almost immediately by its owner.

    Called only after the authenticated release, lease, source, and exact
    receipt/outbox checks have passed. A refusal, provider cooldown, expired
    grant or actual renderer activity must not be relabelled as this event.
    """
    d=job.payload_json
    claimed=aware(job.claimed_at)
    expiry=aware(job.lease_expires_at)
    return bool(pool_enabled() and job.status=="processing"
        and not body.holdReason and not body.providerCooldownSeconds
        and not d.get("providerHold") and d.get("providerCooldown") is not True
        and claimed and expiry and claimed<=now<expiry
        and (now-claimed).total_seconds()<=POOL_PRESTART_RELEASE_SECONDS
        and d.get("leaseUseObserved") is False
        and d.get("lastHeartbeatAt") is None and d.get("progressSeq")==0
        and d.get("progress")=="claimed")


def record_prestart_release(job, worker, now, completed_roles):
    """Retain immutable grant identity and actual saved roles for diagnosis."""
    d=job.payload_json
    record={"at":now.isoformat(),"epoch":d.get("epoch"),"workerId":worker,
            "completedRoles":sorted(completed_roles),
            "secondsSinceClaim":(now-aware(job.claimed_at)).total_seconds(),
            "reason":"unused_grant_released_before_heartbeat",
            "retryFloorSeconds":POOL_PRESTART_RETRY_SECONDS}
    set_data(job,poolRapidRelease=record)
    health_event(job,worker,"prestart_release",now)


def record_cooldown(job,worker,until):
    history=dict(job.payload_json.get("poolCooldownUntil",{}))
    previous=parse_stamp(history.get(worker))
    history[worker]=max(until,previous or until).isoformat()
    set_data(job,poolCooldownUntil=history)


def digest(raw):
    return hashlib.sha256(raw if isinstance(raw,bytes) else raw.encode()).hexdigest()


def roster_path():
    value=os.getenv("CAM_MUSE_IMAGE_WORKER_ROSTER_FILE")
    if value:
        return Path(value)
    for parent in Path(__file__).resolve().parents:
        path=parent/"ops"/ROSTER
        if path.is_file():
            return path
    return Path.cwd()/"ops"/ROSTER


def read_roster(*, include_pending=False):
    """Private operator-owned fingerprints, read on each request."""
    try:
        fd=os.open(roster_path(),os.O_RDONLY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise HTTPException(503,"image_worker_registry_unavailable") from None
    try:
        with os.fdopen(fd,"rb") as f:
            s=os.fstat(f.fileno())
            check(stat.S_ISREG(s.st_mode) and s.st_uid in (0,os.geteuid())
                  and not (s.st_mode & 0o037) and 0<s.st_size<=32768,
                  "image_worker_registry_invalid",503)
            raw=json.loads(f.read(32769))
        check(isinstance(raw,dict) and set(raw) in ({"protocol","tenantId","enabled","workers"},
                  {"protocol","tenantId","enabled","workers","retiredJobs"})
              and raw["protocol"]==PROTOCOL and raw["tenantId"]==os.getenv("CAM_MUSE_TENANT_ID")
              and bool(raw["tenantId"]) and type(raw["enabled"]) is bool
              and isinstance(raw["workers"],dict) and 0<len(raw["workers"])<=64,
              "image_worker_registry_invalid",503)
        hashes=[]
        legacy_image=os.getenv("CAM_MUSE_IMAGE_LITE_WORKER_TOKEN_SHA256","")
        video_roster=load_roster(os.environ) or {}
        registration=read_registration(os.environ)
        existing=list(video_roster.values())
        existing.extend(v.get("token_sha256","") for v in
                        (registration or {}).get("workers",{}).values()
                        if isinstance(v,dict))
        existing.extend(digest(os.environ[key]) for key in
                        ("CAM_MUSE_BRIDGE_TOKEN","CAM_MUSE_COMMAND_TOKEN") if os.getenv(key))
        for worker,fp in raw["workers"].items():
            check(isinstance(worker,str) and WORKER.fullmatch(worker) and p.valid_sha(fp)
                  and fp not in existing and (fp!=legacy_image or worker=="muse-image-01"),
                  "image_worker_registry_invalid",503)
            hashes.append(fp)
        check(len(set(hashes))==len(hashes),"image_worker_registry_invalid",503)
        retired=raw.get("retiredJobs",{})
        check(isinstance(retired,dict) and set(retired)<=set(raw["workers"]),
              "image_worker_registry_invalid",503)
        for ids in retired.values():
            check(isinstance(ids,list) and len(ids)<=700 and all(isinstance(j,str) and str(UUID(j))==j for j in ids)
                  and len(set(ids))==len(ids),"image_worker_registry_invalid",503)
        extra=PENDING_IMAGE_WORKERS.intersection(raw["workers"])
        active_extra=(activated_image_workers(registration,os.environ,raw["tenantId"],
                      video_roster,extra) if extra else frozenset())
        active_extra = active_extra - {DISABLED_IMAGE_WORKER}
        pending=extra-active_extra
        check(not pending.intersection(retired),"image_worker_registry_invalid",503)
        # New identities remain config-only until the existing exact paired
        # account activation is verified. No second enrollment authority.
        if not include_pending:
            raw["workers"]={k:v for k,v in raw["workers"].items() if k not in pending}
            check(bool(raw["workers"]),"image_worker_registry_invalid",503)
        return raw
    except (OSError,ValueError,TypeError,KeyError,WorkerAccountConfigError):
        raise HTTPException(503,"image_worker_registry_invalid") from None


def enabled(tenant=None):
    raw=read_roster()
    return bool(raw and raw["enabled"] and tenant in (None,raw["tenantId"]))


@dataclass(frozen=True)
class RegisteredImageIdentity(ImageIdentity):
    # Bind the authenticated request to the exact credential generation.
    fingerprint: str = field(repr=False)


def _authenticate_image(authorization, x_cam_image_agent_id, *, include_pending=False):
    check(x_cam_image_agent_id is None,"image_worker_authentication_required",401)
    raw=read_roster(include_pending=True) if include_pending else read_roster()
    match=BEARER.fullmatch(authorization or "")
    check(raw is not None and match is not None,"image_worker_authentication_required",401)
    fp=digest(match.group(1))
    found=None
    for worker,expected in raw["workers"].items():
        if hmac.compare_digest(fp,expected):
            found=worker
    check(found is not None,"image_worker_authentication_required",401)
    return RegisteredImageIdentity(raw["tenantId"],found,"muse",fp)


def identity(authorization:str|None=Header(default=None),
             x_cam_image_agent_id:str|None=Header(default=None)):
    return _authenticate_image(authorization,x_cam_image_agent_id)


def config_identity(authorization:str|None=Header(default=None),
                    x_cam_image_agent_id:str|None=Header(default=None)):
    return _authenticate_image(authorization,x_cam_image_agent_id,include_pending=True)


Identity=Annotated[ImageIdentity,Depends(identity)]
ConfigIdentity=Annotated[ImageIdentity,Depends(config_identity)]
Operator=Annotated[str,Depends(_operator)]


def current_registration(who):
    roster=read_roster()
    check(roster is not None and roster["tenantId"]==who.tenant
          and who.worker in roster["workers"],"image_worker_authentication_required",401)
    if isinstance(who,RegisteredImageIdentity):
        check(hmac.compare_digest(who.fingerprint,roster["workers"][who.worker]),
              "image_worker_authentication_required",401)
    return roster


def retired_job_ids(who):
    # Internal operator/sweeper identities do not represent a remote session.
    if not isinstance(who,RegisteredImageIdentity):
        return ()
    return tuple(current_registration(who).get("retiredJobs",{}).get(who.worker,()))


def policy_state(who):
    roster=current_registration(who)
    return sp.registry(who.tenant),roster["workers"]


@policy_router.get("/", include_in_schema=False)
@policy_router.get("")
def get_shared_policy(response:Response,who:Identity):
    private(response)
    state,workers=policy_state(who)
    return sp.describe(state,who.worker,workers)


@policy_router.post("/update")
def update_shared_policy(body:sp.Update,response:Response,who:Identity,db:Db):
    private(response)
    lock_tenant(db,who.tenant)
    policy_state(who)
    result=sp.update(who.tenant,who.worker,body)
    db.commit()
    return result


@policy_router.post("/ack")
def ack_shared_policy(body:sp.Ack,response:Response,who:Identity,db:Db):
    private(response)
    lock_tenant(db,who.tenant)
    policy_state(who)
    result=sp.ack(who.tenant,who.worker,body)
    db.commit()
    return result


@policy_router.get("/history")
def shared_policy_history(response:Response,who:Identity):
    private(response)
    state,_=policy_state(who)
    return {"active":state["active"],"history":state["history"]}


@policy_router.post("/rollback")
def rollback_shared_policy(body:sp.Rollback,response:Response,tenant:Operator,db:Db):
    private(response)
    roster=read_roster()
    check(roster is not None and roster["tenantId"]==tenant,"image_worker_registry_unavailable",503)
    lock_tenant(db,tenant)
    result=sp.rollback(tenant,body)
    db.commit()
    return result


@policy_router.post("/operator/subject-age")
def activate_subject_age(body:adult_subject.Activate,response:Response,tenant:Operator,db:Db):
    private(response)
    roster=read_roster()
    check(roster is not None and roster["tenantId"]==tenant,"image_worker_registry_unavailable",503)
    lock_tenant(db,tenant)
    result=sp.activate_adult_subject(tenant,body)
    db.commit()
    return result


def job_policy(job):
    # Historical worker-driven jobs (if any) keep baseline, never adopt a
    # later policy on resume. New jobs always have the full immutable pin.
    value=job.payload_json.get("sharedImagePolicy")
    try:
        return sp.baseline(job.tenant_id) if value is None else sp.validate_snapshot(job.tenant_id,value)
    except (ValueError,TypeError,KeyError):
        raise HTTPException(503,"image_job_policy_invalid") from None



def jobs(tenant):
    return select(Job).where(Job.tenant_id==tenant,Job.job_type==TYPE,Job.entity_type==ENTITY)


def reserved(db,tenant,listing):
    # A dispatch plan fences new Muse and legacy grants even between roles.
    from app.modules.etsy_spy.picked_fleet import tracked
    if tracked(db,tenant,listing) is not None:
        return True
    # Failed or partial jobs retain immutable slot history.
    return db.scalar(jobs(tenant).with_only_columns(Job.id).where(
        Job.entity_id==listing).limit(1)) is not None


def reserved_ids(db,tenant):
    from app.modules.etsy_spy.picked_fleet import rows
    return list(db.scalars(jobs(tenant).with_only_columns(Job.entity_id).union(
        rows(tenant).with_only_columns(Job.entity_id)).limit(10001)))


def get_job(db,who,jid,*,lock=False,status=False):
    from . import full_refresh as fr
    check(jid not in retired_job_ids(who),"image_job_not_found",404)
    try:
        check(str(UUID(jid))==jid,"image_job_not_found",404)
    except (ValueError,TypeError):
        raise HTTPException(404,"image_job_not_found") from None
    query=jobs(who.tenant).where(Job.id==jid).execution_options(populate_existing=True)
    if lock: query=query.with_for_update()
    job=db.scalar(query)
    check(not job or not job.payload_json.get("pickedFleetV2") or status, "image_job_handed_off")
    check(job is not None and job.payload_json.get("protocol")==PROTOCOL,
          "image_job_not_found",404)
    check(not job.payload_json.get(fr.SUPERSEDED),"image_job_superseded",404)
    check(job.claimed_by==who.worker or (status and job.payload_json.get("lastOwner")==who.worker),
          "image_job_not_found",404)
    return job


def set_data(job,**updates):
    job.payload_json={**job.payload_json,**updates}


def source(db,job):
    from . import full_refresh as fr
    item=candidate_discovery.inspect_listing(db,job.tenant_id,job.entity_id,allow_reviewed_unknown=True)
    d=job.payload_json
    check(item.get("sourceMetadataVerified") is True
          and all(item.get(k)==d[k] for k in
                  ("artworkSha256","sourceSha256","sourceJobId","sourceAssetId")),
          "image_source_changed")
    check(db.scalar(select(ImagePack.pack_id).where(
        ImagePack.tenant_id==job.tenant_id,ImagePack.listing_key==job.entity_id).limit(1)) is None,
        "image_legacy_pack_conflict")
    check(not d.get(fr.SUPERSEDED),"image_job_superseded")
    if d.get(fr.KEY):
        fr.check_remaining(db,job)
        return item
    foreign=list(db.scalars(select(Gallery).where(Gallery.tenant_id==job.tenant_id,
        Gallery.listing_key==job.entity_id,Gallery.pack_id!=d["packId"])
        .limit(candidate_discovery.MAX_GALLERY+1)))
    pinned_preview=d.get("legacyPreviewSnapshot")
    if foreign or pinned_preview is not None:
        check(pinned_preview is not None
              and candidate_discovery.preview_gallery_snapshot(foreign)==pinned_preview,
              "image_gallery_conflict")
    pinned_deletions=d.get("historicalDeletionSnapshot")
    if pinned_deletions is not None:
        check(candidate_discovery.historical_deletion_snapshot(
            db,job.tenant_id,job.entity_id,exclude_pack=d["packId"])==pinned_deletions,
            "image_foreign_pack_deletion_changed")
    else:
        check(db.scalar(select(Deleted.slot).where(Deleted.tenant_id==job.tenant_id,
            Deleted.listing_key==job.entity_id,Deleted.pack_id!=d["packId"]).limit(1)) is None,
            "image_foreign_pack_deletion_requires_review")
    verify_auto_missing_snapshot(db,job)
    return item


def slot_deletions(db,job):
    d=job.payload_json
    rows=list(db.scalars(select(Deleted).where(Deleted.tenant_id==job.tenant_id,
        Deleted.listing_key==job.entity_id,Deleted.pack_id==d["packId"])
        .order_by(Deleted.deleted_at,Deleted.slot,Deleted.output_sha256)))
    return {(str(row.slot),row.output_sha256):row for row in rows}


def receipt_state(db,job):
    # A recorded receipt with a matching tombstone is historical, not a
    # missing storage acknowledgment. Never recreate the deleted bytes.
    d=job.payload_json
    rows=list(db.scalars(select(Gallery).where(Gallery.tenant_id==job.tenant_id,
        Gallery.listing_key==job.entity_id,Gallery.pack_id==d["packId"]).order_by(Gallery.slot)))
    recorded=d.get("receipts",{})
    pinned=job_policy(job) if d.get("sharedImagePolicy") is not None else None
    tombstones=slot_deletions(db,job)
    result={};retired={}
    known_deleted=dict(d.get("deletedReceipts",{}))
    for sha,entry in known_deleted.items():
        check(isinstance(entry,dict) and (str(entry.get("role")),sha) in tombstones
              and entry.get("receipt",{}).get("imageSha256")==sha,
              "image_deletion_history_conflict")
    for row in rows:
        rec=recorded.get(str(row.slot))
        if (row.source_job_id or "").startswith("cam-image-rerun-"):
            from .slot_rerun_worker import supersedes
            check(row.slot in ROLE_IDS and row.design_sha256==d["artworkSha256"]
                  and row.source_sha256==d["sourceSha256"] and row.garment_code=="C1717"
                  and row.placement=="front" and (str(row.slot),row.output_sha256) not in tombstones
                  and rec and rec.get("role")==row.slot and rec.get("storageVerified") is True
                  and (pinned is None or (rec.get("policyRevision")==pinned["revision"]
                      and rec.get("policySha256")==pinned["sha256"]
                      and rec.get("policyApplicationAuthority")=="worker_reported"))
                  and supersedes(db,job,row,rec),"image_receipt_conflict")
            # This is the historical saved receipt. Its bytes are retained.
            result[str(row.slot)]=rec
            continue
        check(row.slot in ROLE_IDS and row.source_job_id=="cam-image-wd-"+job.id
              and row.design_sha256==d["artworkSha256"] and row.source_sha256==d["sourceSha256"]
              and row.garment_code=="C1717" and row.placement=="front"
              and (str(row.slot),row.output_sha256) not in tombstones
              and rec and rec.get("imageSha256")==row.output_sha256
              and rec.get("width")==row.native_width and rec.get("height")==row.native_height
              and rec.get("storageVerified") is True
              and (pinned is None or (rec.get("policyRevision")==pinned["revision"]
                  and rec.get("policySha256")==pinned["sha256"]
                  and rec.get("policyApplicationAuthority")=="worker_reported")),
              "image_receipt_conflict")
        result[str(row.slot)]=rec
    for key in set(recorded)-set(result):
        rec=recorded[key]
        sha=rec.get("imageSha256")
        tombstone=tombstones.get((key,sha))
        intent=d.get("intents",{}).get(key)
        check(tombstone is not None and key in {str(x) for x in ROLE_IDS}
              and rec.get("role")==int(key) and rec.get("storageVerified") is True
              and intent and intent.get("imageSha256")==sha and intent.get("busyUntil")==0
              and (pinned is None or (rec.get("policyRevision")==pinned["revision"]
                  and rec.get("policySha256")==pinned["sha256"]
                  and rec.get("policyApplicationAuthority")=="worker_reported")),
              "image_saved_receipt_requires_reconciliation")
        retired[key]={"role":int(key),"receipt":rec,"intent":intent,
                      "deletedAt":aware(tombstone.deleted_at).isoformat()}
    # A tombstone from an unknown writer or a mismatched receipt is still
    # a real conflict. Only exact known deleted receipts can be retired.
    known={(str(v["role"]),sha) for sha,v in known_deleted.items()}
    known.update((k,v["receipt"]["imageSha256"]) for k,v in retired.items())
    check(set(tombstones)<=known,"image_deletion_history_conflict")
    return result,retired,tombstones


def receipts(db,job):
    return receipt_state(db,job)[0]


def reconcile_deleted_receipts(db,job):
    saved,retired,_=receipt_state(db,job)
    if retired:
        d=job.payload_json
        history={**d.get("deletedReceipts",{}),
                 **{v["receipt"]["imageSha256"]:v for v in retired.values()}}
        intents={k:v for k,v in d.get("intents",{}).items() if k not in retired}
        set_data(job,receipts=saved,intents=intents,deletedReceipts=history)
    return saved


def requeue_deleted_pack(db,job,*,expected_epoch,expected_saved,expected_deleted):
    """Explicit operator repair only. Caller holds tenant lock and job row lock.
    No lease grant, no new job, no resurrection of user-deleted bytes.
    A busy original owner finishes its current job before this retry.
    """
    d=job.payload_json
    check(job.status=="failed" and job.last_error_code=="image_source_or_slot_changed"
          and not job.cancellation_requested and job.lease_expires_at is None
          and d.get("leaseHash") is None and d.get("epoch")==expected_epoch
          and 0<job.attempt_count<MAX_CLAIMS and job.claimed_by==d.get("lastOwner")
          and isinstance(job.claimed_by,str) and WORKER.fullmatch(job.claimed_by),
          "image_deletion_requeue_not_eligible")
    source(db,job)
    saved,retired,tombstones=receipt_state(db,job)
    check(set(map(int,saved))==set(expected_saved)
          and {(int(k),sha) for k,sha in tombstones}==set(expected_deleted)
          and bool(retired) and not (set(d.get("intents",{}))-set(saved)-set(retired)),
          "image_deletion_requeue_evidence_changed")
    check(all(v.get("busyUntil")==0 for v in d.get("intents",{}).values()),
          "image_upload_in_progress")
    reconcile_deleted_receipts(db,job)
    now=utc()
    set_data(job,deletionRepair={"at":now.isoformat(),"priorError":job.last_error_code,
             "priorCompletedAt":aware(job.completed_at).isoformat() if job.completed_at else None,
             "epoch":expected_epoch,"savedRoles":sorted(expected_saved),
             "deletedRoles":sorted(int(k) for k in retired)},
             progress="deletion_repair_queued",leaseHash=None,providerCooldown=False)
    job.status="retry";job.next_attempt_at=now;job.completed_at=None
    job.last_error_code=None
    db.flush()
    return view(db,job)


def reject_deleted_sha(db,job,role,sha):
    # Also protects old completion/PUT replays from resurrecting an image.
    q=select(Deleted.slot).where(Deleted.tenant_id==job.tenant_id,
        Deleted.listing_key==job.entity_id,Deleted.output_sha256==sha)
    if job.payload_json.get("historicalDeletionSnapshot") is None:
        q=q.where(Deleted.pack_id==job.payload_json["packId"])
    check(db.scalar(q.limit(1)) is None,"image_deleted_sha_requires_new_render")


def available_colors():
    from app.modules.etsy_spy.sms_mockup_sync import catalog
    return [c["name"] for c in catalog()["garments"]["C1717"]["colors"]]


def progress_watchdog(job):
    """Advisory only: CAM cannot prove that the local renderer has stopped."""
    raw=job.payload_json.get("lastProgressAt")
    seconds=None
    if isinstance(raw,str):
        try:
            last=aware(datetime.fromisoformat(raw.replace("Z","+00:00")))
            seconds=max(0,int((utc()-last).total_seconds()))
        except (ValueError,TypeError):
            pass
    return {"timeoutSeconds":PROGRESS_TIMEOUT_SECONDS,"secondsWithoutProgress":seconds,
            "stalled":job.status=="processing" and seconds is not None and seconds>=PROGRESS_TIMEOUT_SECONDS,
            "automaticRelease":False,"safeReleaseRequires":["rendererIdle","outboxResolved"],
            "releaseOutcome":"retry","reconciledPoolReleaseSupported":pool_enabled()}


def auto_missing_enabled():
    return os.getenv("CAM_MUSE_IMAGE_AUTO_MISSING_RECOVERY_ENABLED","true").strip().lower()=="true"


def auto_missing_limit(job):
    mark=job.payload_json.get(AUTO_MISSING_KEY) or {}
    return bool(mark.get("protocol")==AUTO_MISSING_RECOVERY
                and mark.get("priorEpoch")==MAX_CLAIMS
                and job.max_attempts==MAX_CLAIMS+1
                and not job.payload_json.get("finalInfographicRepair"))


def claim_limit(job):
    return MAX_CLAIMS+(1 if auto_missing_limit(job)
                        or job.payload_json.get("finalInfographicRepair") else 0)


def verify_auto_missing_snapshot(db,job):
    mark=job.payload_json.get(AUTO_MISSING_KEY)
    if not mark or job.status not in ("retry","processing"):
        return
    check(auto_missing_limit(job),"image_auto_missing_budget_invalid")
    saved,retired,tombstones=receipt_state(db,job)
    prior=mark["priorReceiptShas"]
    check(not retired and not tombstones
          and all(key in saved and saved[key].get("imageSha256")==sha
                  for key,sha in prior.items()),
          "image_auto_missing_saved_roles_changed")
    if job.attempt_count==MAX_CLAIMS:
        check(set(saved)==set(prior),"image_auto_missing_roles_changed")


def final_infographic_eligible(job,saved,retired,tombstones):
    """Only a provably unused, isolated final grant with twelve saved roles.

    This is not a general retry extension or a transfer of an old renderer.
    The original owner must explicitly reconcile and opt into one new grant.
    """
    d=job.payload_json
    mark=d.get("poolStaleReservation") or {}
    intents=d.get("intents",{})
    roles=list(range(1,13))
    return bool(pool_enabled()
        and job.status=="failed" and job.last_error_code=="image_reconciliation_required"
        and not job.cancellation_requested and job.lease_expires_at is None
        and d.get("leaseHash") is None and d.get("activeClaimRequest") is None
        and job.attempt_count==MAX_CLAIMS and d.get("epoch")==MAX_CLAIMS
        and not d.get("finalInfographicRepair") and not d.get("providerHold")
        and d.get("providerCooldown") is not True
        and d.get("leaseUseObserved") is False and d.get("lastHeartbeatAt") is None
        and d.get("progressSeq")==0 and d.get("progress")=="awaiting_reconciliation"
        and job.claimed_by==d.get("lastOwner")==mark.get("workerId")
        and isinstance(job.claimed_by,str) and WORKER.fullmatch(job.claimed_by)
        and mark.get("epoch")==MAX_CLAIMS
        and mark.get("reason") in ("exhausted_closed_unused_partial_grant_isolated",
                                  "expired_unused_partial_grant_isolated")
        and mark.get("completedRoles")==roles
        and not retired and not tombstones
        and sorted(map(int,saved))==roles
        and set(saved)==set(d.get("receipts",{}))==set(intents)
        and all(v.get("busyUntil")==0 and v.get("imageSha256")==saved[k].get("imageSha256")
                for k,v in intents.items()))


def view(db,job):
    from . import full_refresh as fr
    d=job.payload_json
    pinned=job_policy(job)
    settings=pinned["settings"]
    reconciliation=False
    try:
        saved,retired,tombstones=receipt_state(db,job)
    except HTTPException as exc:
        if exc.status_code!=409:raise
        reconciliation=True
        saved={};retired={};tombstones={}
    deleted_roles={int(k) for k,_ in tombstones if k not in saved}
    return {"jobId":job.id,"jobType":"create_listing_images","listingId":job.entity_id,
        "title":d["title"],"garment":"C1717","garmentSku":"C1717",
        "targetGarment":"short-sleeve garment-dyed T-shirt",
        "availableColors":([c["name"] for c in d["smsColorPlan"]["allowedColors"]]
                            if d.get("smsColorPlan") else available_colors()),
        **({"smsColorPlan":d["smsColorPlan"]} if d.get("smsColorPlan") else {}),
        "garmentColor":((d["smsColorPlan"].get("roleColors") or {}).get("1")
                         if d.get("smsColorPlan") else
                         next((v["color"] for k,v in sorted(d.get("intents",{}).items())
                             if int(k)<=4 and v.get("color")),None)),
        "progressWatchdog":progress_watchdog(job),"placement":"front","packId":d["packId"],
        "artworkSha256":d["artworkSha256"],"sourceSha256":d["sourceSha256"],
        "artworkUrl":f"{PREFIX}/{job.id}/artwork","requiredImages":13,
        "sharedImagePolicy":pinned,
        **({"fullImageRefresh":{"protocol":fr.PROTOCOL,"generation":d[fr.KEY]["generation"],
             "skillSha256":d[fr.KEY]["skillSha256"]}} if d.get(fr.KEY) else {}),
        **({"subjectAgePolicy":adult_subject.contract(pinned)} if adult_subject.enabled(pinned) else {}),
        "legacyPreviewPreservedCount":(d.get("legacyPreviewSnapshot") or {}).get("count",0),
        "requirements":{"aspectRatio":"1:1","minimumPixels":1600,"maximumPixels":4000,
            **settings,"roleContract":p.ROLE_CONTRACT,"visualQaAuthority":"muse_worker",
            **({"subjectAgePolicy":adult_subject.contract(pinned)} if adult_subject.enabled(pinned) else {}),
            "roleNames":{"1":"hero","2":"macro","3":"worn_closeup","4":"folded_editorial",
                         **{str(i):"colorway" for i in range(5,13)},"13":"infographic"}},
        "status":job.status,"workerId":job.claimed_by,"epoch":d.get("epoch",0),
        "attempts":job.attempt_count,"maxAttempts":claim_limit(job),
        **({"autoMissingRecovery":{"protocol":AUTO_MISSING_RECOVERY,
            "priorEpoch":d[AUTO_MISSING_KEY]["priorEpoch"],
            "completedRoles":d[AUTO_MISSING_KEY]["completedRoles"],
            "additionalClaims":1}} if auto_missing_limit(job) else {}),
        "finalInfographicRepairEligible":not reconciliation and final_infographic_eligible(job,saved,retired,tombstones),
        **({"finalInfographicRepair":d["finalInfographicRepair"]} if d.get("finalInfographicRepair") else {}),
        "leaseExpiresAt":aware(job.lease_expires_at),
        "completedRoles":sorted(map(int,saved)),
        "missingRoles":[] if reconciliation else sorted(ROLE_IDS-set(map(int,saved))),
        "reconciliationRequired":reconciliation,
        "localReconciliationRequired":(job.status=="failed" and job.last_error_code=="image_reconciliation_required")
            or bool((d.get("camReceiptCompletion") or {}).get("localReconciliationPending")),
        **({"camReceiptCompletion":d["camReceiptCompletion"]} if d.get("camReceiptCompletion") else {}),
        **({"staleReservation":d["poolStaleReservation"]} if job.last_error_code=="image_reconciliation_required"
           and d.get("poolStaleReservation") else {}),
        "receipts":saved,"pendingUploads":{r:{"imageSha256":v["imageSha256"],
            "color":v["color"]} for r,v in d.get("intents",{}).items()
            if r not in saved and r not in retired},
        "storageRetry":{r:{"attempts":v.get("storageAttempts",1),
            "retryAt":v.get("storageRetryAt"),"reason":v.get("storageRetryReason","storage_unknown"),
            "class":"storage","renderRetryAllowed":False}
            for r,v in d.get("intents",{}).items() if r not in saved and r not in retired and v.get("storageRetryAt")},
        "deletedRoles":sorted(deleted_roles),
        "deletedImageShas":{str(role):sorted(sha for k,sha in tombstones if int(k)==role)
                           for role in sorted(deleted_roles)},
        "lastProgressAt":d.get("lastProgressAt"),"progress":d.get("progress"),
        "leaseUseObserved":d.get("leaseUseObserved"),
        "unstartedRecoveryEligible":not reconciliation and unstarted_eligible(job,saved,retired,tombstones),
        **({"providerHold":d["providerHold"]} if d.get("providerHold") else {}),
        "lastErrorCode":job.last_error_code,"retryAt":aware(job.next_attempt_at)}


def claim_enabled(db,who,*,lock=False):
    from app.modules.muse_bridge.router import _muse_holds_disabled
    if _muse_holds_disabled(who.tenant):
        return False
    if isinstance(who,RegisteredImageIdentity):
        current_registration(who)
    if not enabled(who.tenant):
        return False
    q=select(ImageFlowControl).where(ImageFlowControl.tenant_id==who.tenant)
    if lock:q=q.with_for_update().execution_options(populate_existing=True)
    flow=db.scalar(q)
    return bool(flow and flow.running)


def same_lease(job,who,epoch,lease):
    d=job.payload_json
    return (job.claimed_by==who.worker and d.get("epoch")==epoch
            and isinstance(d.get("leaseHash"),str)
            and hmac.compare_digest(d["leaseHash"],digest(lease)))


def own(job,who,epoch,lease,*,completed=False):
    from . import full_refresh as fr
    check(not job.payload_json.get(fr.SUPERSEDED),"image_job_superseded",404)
    check(same_lease(job,who,epoch,lease),"image_job_lease_invalid")
    if completed and job.status=="completed":
        return
    check(job.status=="processing" and not job.cancellation_requested
          and aware(job.lease_expires_at) is not None
          and aware(job.lease_expires_at)>utc(),"image_job_lease_expired")


class Claim(BaseModel):
    model_config=ConfigDict(extra="forbid")
    colorPlanProtocol:Literal["CAM_SMS_COLOR_PLAN_V1"]|None=None
    slotRerunProtocol:Literal["CAM_MUSE_IMAGE_SLOT_RERUN_V1"]|None=None
    fullRefreshProtocol:Literal["CAM_MUSE_IMAGE_FULL_REFRESH_V2"]|None=None
    fullRefreshSkillSha256:str|None=Field(default=None,pattern=SHA)
    after:str=Field(default="",pattern=r"^([0-9]{5,20})?$")
    gatewayOfferId:str|None=Field(default=None,max_length=100,pattern=r"^(?:(?:retry|rerun)-[a-f0-9-]{36}|new-[0-9]{5,20}-[a-f0-9]{64})$")
    resumeJobId:str|None=Field(default=None,max_length=36)
    priorWorkReconciled:bool=False
    claimRequestId:str|None=Field(default=None,pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    claimSecret:SecretStr|None=None
    recoverUnstarted:bool=Field(default=False,strict=True)
    repairFinalInfographic:bool=Field(default=False,strict=True)
    expectedEpoch:int|None=Field(default=None,ge=1,strict=True)
    rendererIdle:bool=Field(default=False,strict=True)
    outboxResolved:bool=Field(default=False,strict=True)


def claim_request(who,body):
    """Client persists a unique request ID and a fresh random 32-byte secret
    BEFORE sending. CAM stores only fingerprints, never either raw secret or
    the resulting lease. Identical replay returns the same grant, not a new
    attempt. The secret is scoped to the job/epoch by HMAC derivation.
    """
    check((body.fullRefreshProtocol is None)==(body.fullRefreshSkillSha256 is None),
          "image_refresh_skill_fields_required",422)
    if body.fullRefreshProtocol:
        check(body.claimRequestId is not None and body.colorPlanProtocol==colors_v3.PLAN,
              "image_refresh_replay_and_color_plan_required",422)
    check((body.claimRequestId is None)==(body.claimSecret is None),
          "image_claim_replay_fields_required",422)
    check(not (body.recoverUnstarted and body.repairFinalInfographic),
          "image_recovery_modes_conflict",422)
    if body.recoverUnstarted or body.repairFinalInfographic:
        check(body.claimRequestId and body.resumeJobId and body.expectedEpoch
              and body.priorWorkReconciled is True and body.rendererIdle is True
              and body.outboxResolved is True,
              "image_unstarted_recovery_evidence_required",422)
    else:
        check(body.expectedEpoch is None and not body.rendererIdle and not body.outboxResolved,
              "image_unstarted_recovery_fields_invalid",422)
    if body.gatewayOfferId is not None:
        check(body.claimRequestId and not body.after and not body.resumeJobId
              and not body.priorWorkReconciled and not body.recoverUnstarted
              and not body.repairFinalInfographic,
              "image_gateway_offer_requires_exact_fresh_claim",422)
    if body.claimRequestId is None:return None
    secret=body.claimSecret.get_secret_value()
    check(re.fullmatch(r"[a-f0-9]{64}",secret) is not None,"image_claim_secret_invalid",422)
    key=digest(who.worker+":"+body.claimRequestId)
    fingerprint=digest(json.dumps({
        "worker":who.worker,"id":body.claimRequestId,"secretSha256":digest(secret),
        "after":body.after,"resumeJobId":body.resumeJobId,
        "priorWorkReconciled":body.priorWorkReconciled,"recoverUnstarted":body.recoverUnstarted,
        "expectedEpoch":body.expectedEpoch,"rendererIdle":body.rendererIdle,
        **({"repairFinalInfographic":True} if body.repairFinalInfographic else {}),
        "outboxResolved":body.outboxResolved,
        **({"gatewayOfferId":body.gatewayOfferId} if body.gatewayOfferId else {}),
        **({"colorPlanProtocol":body.colorPlanProtocol} if body.colorPlanProtocol else {}),
        **({"slotRerunProtocol":body.slotRerunProtocol} if body.slotRerunProtocol else {}),
        **({"fullRefreshProtocol":body.fullRefreshProtocol,
            "fullRefreshSkillSha256":body.fullRefreshSkillSha256} if body.fullRefreshProtocol else {})
        },sort_keys=True,separators=(",",":")))
    return key,fingerprint,secret


def request_lease(who,job,epoch,request):
    context=json.dumps([LEASE_RECOVERY,who.tenant,who.worker,job.id,epoch,request[0]],
                       separators=(",",":")).encode()
    return hmac.new(bytes.fromhex(request[2]),context,hashlib.sha256).hexdigest()


def replay_claim(db,who,request):
    if request is None:return None
    key,fingerprint,_=request
    # Retain all request fingerprints for the bounded lifetime of this job.
    # A consumed request cannot claim another listing after expiry or finish.
    rows=list(db.scalars(jobs(who.tenant).where(
        Job.payload_json["claimRequests"][key].as_string().is_not(None))
        .limit(2).with_for_update().execution_options(populate_existing=True)))
    if not rows:return None
    check(len(rows)==1,"image_claim_request_conflict")
    job=rows[0];d=job.payload_json
    check(job.id not in retired_job_ids(who),"image_claim_request_consumed")
    check(hmac.compare_digest(d["claimRequests"][key],fingerprint),
          "image_claim_request_changed")
    check(d.get("activeClaimRequest")==key and job.claimed_by==who.worker
          and job.status=="processing" and not job.cancellation_requested
          and aware(job.lease_expires_at) is not None and aware(job.lease_expires_at)>utc(),
          "image_claim_request_consumed")
    lease=request_lease(who,job,d["epoch"],request)
    own(job,who,d["epoch"],lease)
    check_gateway_claim(db,job,who)
    return {"status":"claimed","job":view(db,job),"lease":lease,"replayed":True}


def unstarted_eligible(job,saved,retired,tombstones):
    d=job.payload_json
    intents=d.get("intents",{})
    # The current grant has never authorized any renderer input or upload.
    # A resumed partial pack may contain receipts from older epochs. Do not
    # require those receipts to be absent; require exact verified closure.
    return bool(job.status=="processing" and not job.cancellation_requested
          and aware(job.lease_expires_at) is not None
          and aware(job.lease_expires_at)>utc()
          and 0<job.attempt_count<MAX_CLAIMS and job.attempt_count==d.get("epoch")
          and d.get("leaseUseObserved") is False and not d.get("providerHold")
          and d.get("providerCooldown") is not True
          and d.get("lastHeartbeatAt") is None and d.get("progressSeq")==0
          and d.get("progress")=="claimed" and not retired and not tombstones
          and set(intents)==set(saved)==set(d.get("receipts",{}))
          and all(v.get("busyUntil")==0 for v in intents.values())
          and (job.attempt_count==1 or bool(saved)))


def unstarted_recovery(db,job,who,body,request):
    # Require explicit local reconciliation, exact owner/epoch and a
    # server-observed no-use marker for the CURRENT grant. Old verified
    # receipts are preserved; unresolved or retired receipts fail closed.
    check(job.id==body.resumeJobId and job.claimed_by==who.worker
          and job.payload_json.get("epoch")==body.expectedEpoch,
          "image_unstarted_recovery_not_safe")
    source(db,job)
    saved,retired,tombstones=receipt_state(db,job)
    check(unstarted_eligible(job,saved,retired,tombstones),"image_unstarted_recovery_not_safe")
    return bind(db,job,who,request)


class Lease(BaseModel):
    model_config=ConfigDict(extra="forbid")
    epoch:int=Field(ge=1,strict=True)
    lease:SecretStr
    def token(self):
        value=self.lease.get_secret_value()
        check(BEARER.fullmatch("Bearer "+value) is not None,"image_job_lease_invalid",422)
        return value


class Heartbeat(Lease):
    state:Literal["rendering","qa","uploading","recovering","waiting"]
    progressSeq:int=Field(ge=0,le=1_000_000,strict=True)


class AbandonExpired(BaseModel):
    # The worker already has authority to fail its own live job. This route
    # allows the equivalent terminal decision after expiry, without issuing
    # a new renderer grant. Require explicit user intent and reconciled work.
    model_config=ConfigDict(extra="forbid")
    expectedEpoch:int=Field(ge=1,strict=True)
    expectedLeaseExpiresAt:AwareDatetime
    expectedCompletedRoles:list[int]=Field(max_length=13)
    expectedPendingUploads:dict[str,str]=Field(max_length=13)
    userRequested:Literal[True]
    priorWorkReconciled:Literal[True]
    rendererIdle:Literal[True]
    outboxReconciled:Literal[True]


class ReconciledRelease(BaseModel):
    model_config=ConfigDict(extra="forbid")
    expectedEpoch:int=Field(ge=1,strict=True)
    # null is meaningful only for an already released, owned deferred job.
    expectedLeaseExpiresAt:AwareDatetime|None
    holdReason:Literal["provider_policy_refusal","integrity_check_failed","renderer_integrity_unclassified","subject_age_minor","subject_age_uncertain"]|None=None
    expectedCompletedRoles:list[int]=Field(max_length=13)
    priorWorkReconciled:Literal[True]
    rendererIdle:Literal[True]
    outboxResolved:Literal[True]
    lease:SecretStr|None=None
    retryAfterSeconds:int=Field(default=60,ge=60,le=86400)
    providerCooldownSeconds:int=Field(default=0,ge=0,le=86400)


class Finish(Lease):
    outcome:Literal["success","retry","deferred","failed"]
    rendererIdle:bool
    outboxResolved:bool=False
    retryAfterSeconds:int=Field(default=300,ge=60,le=86400)
    providerCooldown:bool=False
    errorCode:str=Field(default="worker_retry",pattern=r"^[a-z0-9_]{1,80}$")


def candidate_keys(db,tenant,after,*,only=None):
    old=exists(select(Job.id).where(Job.tenant_id==tenant,
        Job.entity_id==Picked.listing_key,Job.job_type.in_((TYPE,LITE_TYPE))))
    from .slot_rerun import TYPE as RERUN_TYPE
    rerun=exists(select(Job.id).where(Job.tenant_id==tenant,Job.entity_id==Picked.listing_key,
        Job.job_type==RERUN_TYPE,Job.status.in_(("pending","processing","retry"))))
    central=exists(select(ImagePack.pack_id).where(ImagePack.tenant_id==tenant,
        ImagePack.listing_key==Picked.listing_key))
    deleted=exists(select(Deleted.slot).where(Deleted.tenant_id==tenant,
        Deleted.listing_key==Picked.listing_key))
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed
    gallery=exists(select(Gallery.slot).where(Gallery.tenant_id==tenant,
        Gallery.listing_key==Picked.listing_key))
    deletion_gate=(or_(~deleted,~gallery) if candidate_discovery.empty_gallery_recovery_enabled()
                   else ~deleted)
    q=select(Picked.listing_key).where(Picked.tenant_id==tenant,
        Picked.listing_key>after,~old,~central,deletion_gate,~rerun,
        render_allowed(tenant, Picked.listing_key))
    if only is not None:q=q.where(Picked.listing_key==only)
    return list(db.scalars(q.order_by(Picked.listing_key).limit(CLAIM_SCAN_LIMIT+1)))


def gateway_claim_block(db, who, now):
    try:
        return account_resources.claim_block_reason(
            db, who.tenant, who.worker, "image", int(now.timestamp()), environ=os.environ)
    except account_resources.ResourceConflict as exc:
        return str(exc)


def reserve_gateway_claim(db, job, who, now):
    """Same transaction as the worker-driven business grant."""
    try:
        return account_resources.reserve_claim_account(
            db, who.tenant, who.worker, "image", job.id, int(now.timestamp()),
            environ=os.environ,
            previous=job.payload_json.get(account_resources.ACCOUNT_LEASE_KEY))
    except account_resources.ResourceConflict as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


def check_gateway_claim(db, job, who, *, renew=False):
    """Replay/source grants must still own the pin; heartbeat never reallocates."""
    check_fn = (account_resources.renew_claim_account if renew
                else account_resources.check_claim_account)
    try:
        return check_fn(
            db, who.tenant, who.worker, "image", job.id,
            job.payload_json.get(account_resources.ACCOUNT_LEASE_KEY),
            int(utc().timestamp()), environ=os.environ)
    except account_resources.ResourceConflict as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


def bind(db,job,who,request=None,*,final_infographic=False):
    from . import full_refresh as fr
    check(not job.payload_json.get(fr.SUPERSEDED),"image_job_superseded",404)
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked, RENDER_HOLD_REASON
    check(not render_blocked(db, who.tenant, job.entity_id), RENDER_HOLD_REASON)
    check(job.id not in retired_job_ids(who),"image_job_not_found",404)
    limit=MAX_CLAIMS+1 if final_infographic else claim_limit(job)
    check(job.attempt_count<limit,"image_job_attempt_limit")
    verify_auto_missing_snapshot(db,job)
    epoch=job.payload_json.get("epoch",0)+1
    token=request_lease(who,job,epoch,request) if request else secrets.token_urlsafe(48)
    previous=dict(job.payload_json.get("claimRequests",{}))
    if request:
        check(request[0] not in previous and len(previous)<limit,
              "image_claim_request_consumed")
        previous[request[0]]=request[1]
    now=utc()
    account_pin=reserve_gateway_claim(db,job,who,now)
    job.claimed_by=who.worker
    job.status="processing";job.claimed_at=now;job.completed_at=None
    job.lease_expires_at=now+timedelta(seconds=LEASE_SECONDS)
    job.attempt_count+=1;job.last_error_code=None
    set_data(job,epoch=epoch,leaseHash=digest(token),claimRequests=previous,
             activeClaimRequest=request[0] if request else None,
             leaseUseObserved=False,lastHeartbeatAt=None,
             lastOwner=who.worker,progressSeq=0,lastProgressAt=now.isoformat(),
             progress="claimed",providerCooldown=False,
             poolStaleReservation=None,
             **({account_resources.ACCOUNT_LEASE_KEY:account_pin} if account_pin else {}),
             **({"previousStaleReservation":job.payload_json["poolStaleReservation"]}
                if job.payload_json.get("poolStaleReservation") else {}))
    reconcile_deleted_receipts(db,job)
    db.flush()
    result=view(db,job)
    check(not result["reconciliationRequired"],"image_saved_receipt_requires_reconciliation")
    db.commit()
    return {"status":"claimed","job":result,"lease":token}


@router.get("/config")
def config(response:Response,who:ConfigIdentity,db:Db):
    private(response)
    if who.worker == DISABLED_IMAGE_WORKER:
        # Retain only a read-only stop signal for the old credential.
        return {"protocol": PROTOCOL, "workerId": who.worker,
                "registrationStatus": "DISABLED", "executionStatus": "DISABLED",
                "accountBindingRegistered": False, "accountId": None,
                "readOnlyPreflight": True, "claimAllowed": False,
                "resumeAllowed": False, "imageClaimAllowed": False,
                "claimBlockedReason": "video_only_worker"}
    binding_fields = {}
    if who.worker in PENDING_IMAGE_WORKERS:
        try:
            binding = next((item for item in gateway_account_bindings(os.environ, who.tenant)
                            if item.image_worker_id == who.worker), None)
        except WorkerAccountConfigError:
            raise HTTPException(503, "image_worker_registry_invalid") from None
        binding_fields = {"accountBindingRegistered": binding is not None,
                          "accountId": binding.account_id if binding else None}
    if who.worker in PENDING_IMAGE_WORKERS and who.worker not in (read_roster() or {}).get("workers",{}):
        return {"protocol":PROTOCOL,"workerId":who.worker,**binding_fields,
                "registrationStatus":"REGISTERED_PENDING_ACTIVATION",
                "executionStatus":"PENDING_INTEGRATION_VERIFICATION",
                "readOnlyPreflight":True,"claimAllowed":False,
                "resumeAllowed":False,"imageClaimAllowed":False}

    from . import interrupted_upload, full_refresh as fr
    state,workers=policy_state(who)
    transport=claim_enabled(db,who)
    sync=sp.synchronized(state,who.worker)
    health=worker_health(db,who)
    gateway_block=gateway_claim_block(db,who,utc())
    allowed,blocked=claim_admission(transport,manual_worker_allowed(who.tenant,who.worker),
                                    sync,health,gateway_block)
    return {"protocol":PROTOCOL,"workerId":who.worker,"jobType":"create_listing_images",
        **binding_fields, "registrationStatus":"ACTIVE", "readOnlyPreflight":False,
        "executionStatus":"READY" if allowed else "BLOCKED",
        "imageClaimAllowed":allowed,
        "sharedImagePolicy":sp.describe(state,who.worker,workers),
        "policySyncRequired":not sync,"resumeAllowed":transport,
        "availableColors":available_colors(),
        "smsColorPlan":{"protocol":colors_v3.PLAN,"claimOptIn":True,
            "claimField":"colorPlanProtocol","newJobsOnly":True,
            "defaultPrintColorCount":len(colors_v3.print_palette()),
            "selectionPath":PREFIX+"/{jobId}/color-plan",
            "instructions":"Follow locked roleColors; when selection is required, review exact Native Master and SMS reference images and submit nine distinct allowed colors before rendering. Do not select randomly. Existing jobs keep their original contract."},
        "progressTimeoutSeconds":PROGRESS_TIMEOUT_SECONDS,
        "stallReleaseRequiresWorkerReconciliation":True,
        "claimAllowed":allowed,
        "claimBlockedReason":blocked,
        **({"gatewayClaimBlockedReason":gateway_block} if gateway_block else {}),
        "rendererManagedBy":"muse",
        "workerHealth":public_worker_health(health),
        "queueDiscovery":{"itemsScope":"owned_reservations_only",
            "freshClaimWhenItemsEmpty":True,"localJournalMustBeSettled":True,
            "claimNextPath":PREFIX+"/claim-next"},
        "autonomousPool":{"protocol":POOL_PROTOCOL,"enabled":pool_enabled(),
            "releaseReconciledPath":PREFIX+"/{jobId}/release-reconciled",
            "watchdogSeconds":60,"localRecoverySeconds":PROGRESS_TIMEOUT_SECONDS,
            "stallLeaseFenceSeconds":POOL_STALL_FENCE_SECONDS,
            "expiredUsedReservationIsolationSeconds":POOL_EXPIRED_ISOLATION_SECONDS,
            "isolatedPackRequiresOwnerReconciliation":True,
            "isolatedPackResumeSupported":True,
            "unusedGrantRecoverySeconds":PROGRESS_TIMEOUT_SECONDS,
            "verifiedReceiptCompletionSupported":True,
            "verifiedReceiptCompletionRequiresLocalReconciliation":True,
            "finalInfographicRepair":{"protocol":FINAL_INFOGRAPHIC_REPAIR,
                "claimField":"repairFinalInfographic","additionalClaims":1,
                "requiredCompletedRoles":list(range(1,13)),"authorizedRoles":[13],
                "originalOwnerOnly":True,"requiresReconciledIdleOutbox":True},
            "freshClaimRequiresLocalSingleRenderer":True,
            "preserveVerifiedRoles":True,"providerCooldownPerWorker":True,
            "automaticMissingRecovery":{"protocol":AUTO_MISSING_RECOVERY,
                "enabled":auto_missing_enabled(),"additionalClaims":1,
                "preserveVerifiedRoles":True,"peerPreferenceSeconds":AUTO_MISSING_PEER_SECONDS},
            "prestartReleaseRetryFloorSeconds":POOL_PRESTART_RETRY_SECONDS,
            "prestartReleaseOwnerAvoidSeconds":POOL_PRESTART_OWNER_AVOID_SECONDS,
            "interruptedUploadReadbackEnabled":interrupted_upload.enabled(),
            "interruptedUploadReadbackSeconds":interrupted_upload.INTERVAL,
            "reconciledDeferredHoldSupported":True,
            "holdReasons":sorted(HOLD_ERRORS),
            "holdRequiresRendererIdleAndResolvedOutbox":True},
        "bundlePinRequired":False,"visualQaAuthority":"muse_worker",
        "visualQaMode":"advisory","acceptedVisualQaHeaders":["pass","warn"],
        "visualQaInstructions":"Creative or aesthetic warnings must not block a valid image. Use X-CAM-Image-QA: warn to save it without falsely reporting pass. Source identity, garment/color contract, PNG, SHA, storage, provider policy and lease checks remain mandatory.",
        "leaseSeconds":LEASE_SECONDS,"heartbeatSeconds":60,"idlePollSeconds":60 if pool_enabled() else 120,
        "leaseRecovery":{"protocol":LEASE_RECOVERY,"claimRequestIdRequiredForReplay":True,
            "claimSecretFormat":"32_random_bytes_lowercase_hex",
            "replayExtendsLease":False,"unstartedRecoverySupported":True,
            "unstartedPartialRecoverySupported":True,
            "unstartedRecoveryConsumesClaimAttempt":True,
            "validationErrorFieldsHeader":"X-CAM-Invalid-Fields",
            "expiredAbandonSupported":True,"expiredAbandonPath":PREFIX+"/{jobId}/abandon-expired"},
        "slotRerun":{"protocol":"CAM_MUSE_IMAGE_SLOT_RERUN_V1",
            "claimField":"slotRerunProtocol","explicitOptIn":True,
            "requiredImages":1,"priority":"highest","preserveOldUntilComplete":True,
            "claimReplayRequired":True,"useJobEndpointPaths":True},
        **({"fullRefresh":{"protocol":fr.PROTOCOL,"claimField":"fullRefreshProtocol",
            "skillField":"fullRefreshSkillSha256","uploadSkillHeader":"X-CAM-Full-Refresh-Skill-Sha256",
            "workerAttestationRequired":True,"oldBytesPurgedOnlyAfterVerifiedReplacement":True,
            "automaticAdmission":fr.auto_enabled(),"automaticPriority":"after_missing_and_fresh",
            "oneUnpurgedGenerationPerTenant":True,"automaticPhysicalDeletion":False,
            "skillAttestationAuthority":"authenticated_worker_report"}}
            if fr.enabled() else {}),
        "requiredImages":13,"minimumPixels":1600,"maximumPixels":4000,
        "aspectRatio":"1:1","claimNextPath":PREFIX+"/claim-next"}


def gateway_offer_binding(who):
    # Existing authenticated worker identity and protected activation are the
    # only admission authorities. An offer is not a lease.
    try:
        binding=account_resources._claim_binding(os.environ,who.tenant,who.worker,"image")
    except account_resources.ResourceConflict as exc:
        raise HTTPException(409,str(exc)) from None
    check(binding is not None,"image_gateway_offer_not_admitted")
    return binding


def retry_candidates(db,who,now,retired,*,lock=False,only=None,refresh_skill=None,auto_missing="all"):
    from . import full_refresh as fr
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed
    q=jobs(who.tenant).where(render_allowed(who.tenant, Job.entity_id),
        Job.payload_json["pickedFleetV2"]["plan"].as_string().is_(None),
        Job.id.notin_(retired),Job.status=="retry",
        Job.claimed_by.is_(None),Job.next_attempt_at<=now,
        Job.cancellation_requested.is_(False))
    recovery=Job.payload_json[AUTO_MISSING_KEY]["protocol"].as_string()
    extra=(Job.attempt_count==MAX_CLAIMS) & (Job.max_attempts==MAX_CLAIMS+1) & (recovery==AUTO_MISSING_RECOVERY)
    q=q.where(or_(Job.attempt_count<MAX_CLAIMS,extra) if auto_missing_enabled()
              else Job.attempt_count<MAX_CLAIMS)
    if auto_missing=="exclude":q=q.where(recovery.is_(None))
    if auto_missing=="only":q=q.where(recovery==AUTO_MISSING_RECOVERY)
    skill=Job.payload_json[fr.KEY]["skillSha256"].as_string()
    q=q.where(Job.payload_json[fr.SUPERSEDED].as_string().is_(None))
    q=q.where(or_(skill.is_(None),skill==refresh_skill) if fr.enabled() and refresh_skill else skill.is_(None))
    if only is not None:q=q.where(Job.id==only)
    q=q.order_by(Job.next_attempt_at,Job.id).limit(20)
    if lock:q=q.with_for_update()
    retry=list(db.scalars(q))
    if pool_enabled():
        retry.sort(key=lambda j:(-len(j.payload_json.get("receipts",{})),
                                 aware(j.next_attempt_at),j.id))
    return retry


def retry_worker_eligible(job,who,now):
    d=job.payload_json
    mark=d.get(AUTO_MISSING_KEY) or {}
    if auto_missing_limit(job):
        if not auto_missing_enabled():
            return False
        stamp=parse_stamp(mark.get("at"))
        if (stamp and mark.get("previousWorker")==who.worker
                and now<stamp+timedelta(seconds=AUTO_MISSING_PEER_SECONDS)):
            return False
    # Only a worker-reconciled release of the current epoch qualifies.
    # Stale markers from earlier claims must not suppress a new owner.
    rapid=d.get("poolRapidRelease") or {}
    closure=d.get("poolRelease") or {}
    at=parse_stamp(rapid.get("at"))
    if (pool_enabled() and job.status=="retry" and job.claimed_by is None
            and job.lease_expires_at is None and d.get("leaseHash") is None
            and rapid.get("reason")=="unused_grant_released_before_heartbeat"
            and rapid.get("epoch")==d.get("epoch")
            and rapid.get("workerId")==closure.get("workerId")==who.worker
            and rapid.get("at")==closure.get("at")
            and (closure.get("evidence") or {}).get("epoch")==d.get("epoch")
            and at and at<=now<at+timedelta(seconds=POOL_PRESTART_OWNER_AVOID_SECONDS)):
        return False
    released=d.get("poolUnusedRecovery") or {}
    initial=job.payload_json.get("poolAutoRecovery") or {}
    if not released and initial.get("reason")=="unused_grant_stalled":
        released=initial
    released_at=parse_stamp(released.get("at"))
    return not (pool_enabled() and released.get("previousWorker")==who.worker
                and released_at and released_at+timedelta(minutes=15)>now)


def near_complete_after_empty_failure(db,who):
    """One short recovery probe after a verified empty failure, then return
    to normal priority. Never bypass the worker circuit or another owner."""
    prior=db.scalar(jobs(who.tenant).where(
        Job.claimed_at.is_not(None),
        Job.payload_json["lastOwner"].as_string()==who.worker
    ).order_by(Job.claimed_at.desc(),Job.id.desc()).limit(1))
    if prior is None or prior.status not in ("failed","retry"):
        return False
    d=prior.payload_json
    mark=d.get("poolClosedReconciled") or {}
    epoch=d.get("epoch")
    return bool(not d.get(AUTO_MISSING_KEY) and not d.get("receipts")
        and not d.get("intents") and not d.get("providerHold")
        and not prior.cancellation_requested and prior.lease_expires_at is None
        and d.get("leaseHash") is None and d.get("providerCooldown") is not True
        and mark.get("workerId")==who.worker and mark.get("epoch")==epoch
        and mark.get("completedRoles")==[] and parse_stamp(mark.get("at"))
        and (prior.last_error_code in POOL_TRANSIENT_ERRORS or
             (prior.status=="retry" and (d.get("poolAutoRecovery") or {}).get("reason")
                  =="worker_reconciled_failure")))


def new_offer_id(listing,item):
    # Bind the exact selected Native Master, not merely the listing ID.
    identity=[item.get(k) for k in ("artworkSha256","sourceSha256","sourceJobId",
                                   "sourceAssetId","legacyPreviewSnapshot")]
    if item.get("historicalDeletionSnapshot") is not None:
        identity.append(item["historicalDeletionSnapshot"])
    return "new-"+listing+"-"+digest(json.dumps(identity,sort_keys=True,separators=(",",":")))


def fresh_candidate(db,who,listing):
    if not p._LISTING.fullmatch(listing):return None
    try:
        item=candidate_discovery.inspect_worker_listing(db,who.tenant,listing)
    except HTTPException as exc:
        # Pick/Later can change between the bounded listing scan and inspection.
        # Only the exact missing-candidate response is an ordinary stale offer.
        if exc.status_code==404 and exc.detail=="image_candidate_not_found":return None
        raise
    if item.get("reason")!="NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE":return None
    title=db.scalar(select(Listing.title).where(Listing.tenant_id==who.tenant,
        Listing.listing_key==listing).order_by(Listing.observed_at.desc().nullslast()).limit(1))
    if not title:return None
    identity="cam-image-wd:"+who.tenant+":"+listing+":"+item["artworkSha256"]
    history=item.get("historicalDeletionSnapshot")
    if history is not None:
        identity+=":after-delete:"+history["sha256"]
    pack="sp-"+digest(identity)[:40]
    preview=item.get("legacyPreviewSnapshot")
    if preview is not None and pack in preview["packIds"]:return None
    if history is not None and pack in history["packIds"]:return None
    return item,title,pack,preview


def gateway_image_offers(db,who,now,retired,*,after=""):
    from . import slot_rerun as sr, slot_rerun_worker as reruns
    binding=gateway_offer_binding(who)
    # Never advertise fresh work while any owned retry/reservation is unresolved.
    if (db.scalar(jobs(who.tenant).where(Job.claimed_by==who.worker,
            Job.status.in_(("processing","retry"))).limit(1)) is not None
            or db.scalar(sr.query(who.tenant).where(Job.claimed_by==who.worker,
            Job.status.in_(("processing","retry"))).limit(1)) is not None):
        return [],None
    offers=[]
    def add(work_id,ready,priority=0,rerun=False):
        offers.append({"accountId":binding.account_id,"workerId":who.worker,
            "flow":"image","workId":work_id,"readySince":max(0,min(int(now.timestamp()),
                 int(aware(ready).timestamp()))),"priority":max(0,min(2147483647,priority)),
            "rerun":rerun})
    for job in sr.ordered_pending(db,who.tenant,now,lock=False):
        if (job.id in retired or job.payload_json.get(account_resources.ACCOUNT_LEASE_KEY)
                is not None or reruns.conflicting_pack(db,job)):continue
        try:reruns.current_target(db,job,lock=False)
        except HTTPException as exc:
            if exc.status_code not in (404,409):raise
            continue
        add("rerun-"+job.id,job.created_at,job.priority,True)
    for job in retry_candidates(db,who,now,retired):
        if (job.payload_json.get(account_resources.ACCOUNT_LEASE_KEY) is not None
                or not retry_worker_eligible(job,who,now)):continue
        try:source(db,job);receipts(db,job)
        except HTTPException as exc:
            if exc.status_code not in (404,409):raise
            continue
        add("retry-"+job.id,job.next_attempt_at,job.priority)
    # Include normal candidates even when many reruns exist. The bounded
    # age ordering is shared with the dual-flow matching policy.
    keys=candidate_keys(db,who.tenant,after)
    scanned=0
    for listing in keys[:GATEWAY_OFFER_SCAN_LIMIT]:
        if sum(x["workId"].startswith("new-") for x in offers)>=20:break
        scanned+=1
        fresh=fresh_candidate(db,who,listing)
        if fresh is None:continue
        picked=db.get(Picked,(who.tenant,listing))
        if picked is None:continue
        add(new_offer_id(listing,fresh[0]),picked.picked_at)
    from app.modules.muse_bridge.command_queue import GATEWAY_AGE_SECONDS
    def rank(o):
        tier=(int(now.timestamp())-o["readySince"])//GATEWAY_AGE_SECONDS+int(o["rerun"])
        return (-tier,not o["rerun"],-o["priority"],o["readySince"],o["workId"])
    next_after=keys[scanned-1] if scanned and len(keys)>scanned else None
    return sorted(offers,key=rank)[:20],next_after


@router.get("/", include_in_schema=False)
@router.get("")
def work(response:Response,who:Identity,db:Db,gatewayOffers:bool=False,
         gatewayAfter:str=""):
    private(response);lock_tenant(db,who.tenant)
    retired=retired_job_ids(who)
    rows=list(db.scalars(jobs(who.tenant).where(Job.id.notin_(retired),Job.claimed_by==who.worker,
        Job.status.in_(("processing","retry"))).order_by(
            (Job.status=="processing").desc(),Job.created_at).limit(20)))
    isolated=list(db.scalars(jobs(who.tenant).where(Job.id.notin_(retired),Job.claimed_by==who.worker,
        or_(
            (Job.status=="failed") & (Job.last_error_code=="image_reconciliation_required"),
            (Job.status=="completed") &
            (Job.payload_json["camReceiptCompletion"]["localReconciliationPending"].as_boolean().is_(True)))
        ).order_by(Job.updated_at.desc()).limit(20)))
    state,_=policy_state(who)
    transport=claim_enabled(db,who)
    health=worker_health(db,who)
    gateway_block=gateway_claim_block(db,who,utc())
    sync=sp.synchronized(state,who.worker)
    allowed,blocked=claim_admission(transport,manual_worker_allowed(who.tenant,who.worker),
                                    sync,health,gateway_block)
    offers=[]
    next_after=None
    if gatewayOffers:
        gateway_offer_binding(who)
        check(re.fullmatch(r"(?:[0-9]{5,20})?",gatewayAfter) is not None,
              "image_gateway_offer_cursor_invalid",422)
        if allowed and not rows and not isolated:
            offers,next_after=gateway_image_offers(db,who,utc(),retired,after=gatewayAfter)
    return {"protocol":PROTOCOL,"workerId":who.worker,"claimAllowed":allowed,
        "claimBlockedReason":blocked,
        **({"gatewayOffers":offers,"gatewayNextAfter":next_after,
            "gatewayOfferProtocol":"CAM_MUSE_GATEWAY_OFFER_V1"} if gatewayOffers else {}),
        **({"gatewayClaimBlockedReason":gateway_block} if gateway_block else {}),
        "workerHealth":public_worker_health(health),
        "resumeAllowed":transport,"policySyncRequired":not sync,
        "items":[view(db,j) for j in rows],
        "reconciliationItems":[view(db,j) for j in isolated],
        "queueDiscovery":{"itemsScope":"owned_reservations_only",
            "ownedCount":len(rows),"reconciliationCount":len(isolated),
            "freshClaimWhenItemsEmpty":True,"localJournalMustBeSettled":True,
            "directClaimProbeAllowed":bool(allowed and not rows and not gatewayOffers),
            "gatewayReconciliationRequired":bool(gatewayOffers and isolated),
            "claimNextPath":PREFIX+"/claim-next"},
        "claimNextPath":PREFIX+"/claim-next"}


@router.post("/claim-next")
def claim_next(body:Claim,response:Response,who:Identity,db:Db):
    private(response);lock_tenant(db,who.tenant)
    check(claim_enabled(db,who,lock=True),"image_claims_stopped")
    retired=retired_job_ids(who)
    check(body.resumeJobId not in retired,"image_job_not_found",404)
    request=claim_request(who,body)
    from . import slot_rerun_worker as reruns, full_refresh as fr
    replay=reruns.replay(db,who,request,body.slotRerunProtocol)
    if replay is not None:return replay
    existing_rerun=reruns.existing(db,who,body,request)
    if existing_rerun is not None:return existing_rerun
    replay=replay_claim(db,who,request)
    if replay is not None:return replay
    now=utc()
    owned=list(db.scalars(jobs(who.tenant).where(Job.id.notin_(retired),Job.claimed_by==who.worker,
        Job.status.in_(("processing","retry"))).order_by(Job.created_at)
        .with_for_update().execution_options(populate_existing=True)))
    for j in owned:
        fr.validate_claim(j,body)
    if body.repairFinalInfographic:
        check(manual_worker_allowed(who.tenant, who.worker),"image_worker_manually_paused")
        # A scoped explicit repair never claims fresh work as a side effect.
        check(not owned and pool_enabled(),"image_final_infographic_worker_busy")
        check(worker_health(db,who,now)["claimAllowed"],"image_worker_recovery_or_cooldown")
        state,_=policy_state(who)
        check(sp.synchronized(state,who.worker),"image_policy_sync_required")
        job=db.scalar(jobs(who.tenant).where(Job.id==body.resumeJobId,
            Job.claimed_by==who.worker).with_for_update().execution_options(populate_existing=True))
        check(job is not None and job.payload_json.get("epoch")==body.expectedEpoch,
              "image_final_infographic_not_eligible")
        fr.validate_claim(job,body)
        source(db,job)
        saved,retired,tombstones=receipt_state(db,job)
        check(final_infographic_eligible(job,saved,retired,tombstones),
              "image_final_infographic_not_eligible")
        set_data(job,finalInfographicRepair={"protocol":FINAL_INFOGRAPHIC_REPAIR,
            "at":now.isoformat(),"workerId":who.worker,"priorEpoch":body.expectedEpoch,
            "epoch":body.expectedEpoch+1,"completedRoles":list(range(1,13)),
            "authorizedRoles":[13],"priorWorkReconciledByWorker":True,
            "priorReceiptShas":{key:rec["imageSha256"] for key,rec in saved.items()}})
        return bind(db,job,who,request,final_infographic=True)
    # Cancelled grants are already fenced by own() and replay_claim(). Close
    # them under the same row/tenant lock instead of making the worker wait
    # for lease expiry or allowing a cancelled explicit resume to bind again.
    # Preserve the owner, epoch, receipts, pending intents and replay history.
    # Return a terminal result (not another lease) so the worker reconciles
    # its actual local renderer and durable outbox before its next claim.
    for j in owned:
        if not j.cancellation_requested:
            continue
        if j.status=="retry" and j.payload_json.get("providerCooldown") is True and aware(j.next_attempt_at)>now:
            return {"status":"cooldown","retryAt":aware(j.next_attempt_at)}
        j.status="failed";j.lease_expires_at=None;j.completed_at=now
        j.last_error_code="operation_cancelled"
        set_data(j,leaseHash=None,activeClaimRequest=None,progress="quarantined")
        db.commit()
        return {"status":"quarantined","jobId":j.id,"reason":"operation_cancelled"}
    for j in owned:
        if j.status=="processing" and (j.lease_expires_at is None or aware(j.lease_expires_at)>now):
            if body.recoverUnstarted:
                return unstarted_recovery(db,j,who,body,request)
            return {"status":"active_job","job":view(db,j)}
        if j.status=="retry" and j.payload_json.get("providerCooldown") is True and aware(j.next_attempt_at)>now:
            return {"status":"cooldown","retryAt":aware(j.next_attempt_at)}
    if body.recoverUnstarted:
        # A stale explicit early-recovery request is not ordinary resume.
        raise HTTPException(409,"image_unstarted_recovery_not_active")
    if body.resumeJobId:
        j=next((x for x in owned if x.id==body.resumeJobId),None)
        if j is None and body.priorWorkReconciled and pool_enabled():
            # The existing explicit resume request already attests that the
            # prior local renderer and outbox were reconciled. Accept it for
            # an isolated expired reservation too, without a second release
            # call or a new gate. The old pack has not been transferred.
            isolated=db.scalar(jobs(who.tenant).where(Job.id==body.resumeJobId,
                Job.claimed_by==who.worker,Job.status=="failed",
                Job.last_error_code=="image_reconciliation_required")
                .with_for_update().execution_options(populate_existing=True))
            if isolated is not None:
                d=isolated.payload_json
                mark=d.get("poolStaleReservation") or {}
                saved=receipts(db,isolated)
                intents=d.get("intents",{})
                if (not isolated.cancellation_requested and isolated.lease_expires_at is None
                        and d.get("leaseHash") is None and not d.get("providerHold")
                        and d.get("providerCooldown") is not True
                        and mark.get("workerId")==who.worker
                        and mark.get("epoch")==d.get("epoch")
                        and mark.get("completedRoles")==sorted(map(int,saved))
                        and set(intents)==set(saved)
                        and all(v.get("busyUntil")==0 for v in intents.values())):
                    j=isolated
        check(j is not None and body.priorWorkReconciled,"image_resume_evidence_required")
        fr.validate_claim(j,body)
        check(j.status in ("processing","failed") or aware(j.next_attempt_at)<=now,"image_retry_not_due")
        if j.attempt_count>=claim_limit(j):
            j.status="failed";j.lease_expires_at=None;j.completed_at=now
            j.last_error_code="image_job_attempt_limit"
            set_data(j,leaseHash=None,progress="quarantined")
            db.commit()
            return {"status":"quarantined","jobId":j.id}
        try:
            source(db,j)
            receipts(db,j)
        except HTTPException as exc:
            if exc.status_code not in (404,409):raise
            j.status="failed";j.lease_expires_at=None;j.completed_at=now
            j.last_error_code="image_source_or_slot_changed"
            set_data(j,leaseHash=None,progress="quarantined")
            db.commit()
            return {"status":"quarantined","jobId":j.id}
        return bind(db,j,who,request)
    # Expired reservations never automatically transfer to another renderer.
    for j in owned:
        if j.status=="processing" or aware(j.next_attempt_at)<=now:
            return {"status":"resume_required","job":view(db,j)}
    # Account cooldown and circuit apply only to new grants, never delivery,
    # explicit reconciliation, or already-owned active jobs.
    if not manual_worker_allowed(who.tenant, who.worker):
        return {"status":"paused","reason":"image_worker_manually_paused"}
    health=worker_health(db,who,now)
    if not health["claimAllowed"]:
        return {"status":"cooldown","retryAt":health["retryAt"],"reason":health["state"]}
    # All policy writers and claims share the same tenant transaction lock.
    # The exact active snapshot is selected once; no config/read-only ACK.
    state,_=policy_state(who)
    check(sp.synchronized(state,who.worker),"image_policy_sync_required")
    # User-requested exact-slot work precedes normal pack retries/fresh work,
    # but only for a runner which explicitly negotiates the new contract.
    gateway_block=gateway_claim_block(db,who,now)
    if gateway_block:
        db.rollback()
        raise HTTPException(409,gateway_block)
    offer=body.gatewayOfferId
    if offer:
        gateway_offer_binding(who)
        check(db.scalar(jobs(who.tenant).where(Job.claimed_by==who.worker,
            Job.id.notin_(retired),or_(
                (Job.status=="failed") & (Job.last_error_code=="image_reconciliation_required"),
                (Job.status=="completed") &
                (Job.payload_json["camReceiptCompletion"]["localReconciliationPending"].as_boolean().is_(True))
            )).limit(1)) is None,"image_gateway_offer_reconciliation_required")
    if offer is None or offer.startswith("rerun-"):
        rerun=reruns.claim_due(db,who,body,request,state,now,
                               only=offer[6:] if offer else None)
        if rerun is not None:return rerun
        if offer:raise HTTPException(409,"image_gateway_offer_stale")
    # After a reconciled zero-output failure, try a nearly complete pack
    # before spending another full-pack attempt. This remains one normal
    # leased grant with the same bounded recovery budget.
    if (offer is None and not body.after and auto_missing_enabled()
            and pool_enabled() and near_complete_after_empty_failure(db,who)):
        for j in retry_candidates(db,who,now,retired,lock=True,auto_missing="only"):
            mark=j.payload_json.get(AUTO_MISSING_KEY) or {}
            if len(mark.get("completedRoles",[]))!=12 or not retry_worker_eligible(j,who,now):
                continue
            try:
                source(db,j)
            except HTTPException as exc:
                if exc.status_code not in (404,409):raise
                j.status="failed";j.completed_at=now;j.last_error_code="image_source_or_slot_changed"
                continue
            return bind(db,j,who,request)
    retry=(retry_candidates(db,who,now,retired,lock=True,only=offer[6:] if offer else None,
             refresh_skill=body.fullRefreshSkillSha256,
             auto_missing="exclude" if offer is None else "all")
           if offer is None or offer.startswith("retry-") else [])
    for j in retry:
        # A worker that just lost a provably unused recovered grant must
        # advance to other work rather than immediately consume its last
        # claim on the same pack. Another ready worker may claim at once.
        # The exclusion is bounded so a single healthy worker cannot starve
        # this listing indefinitely.
        if not retry_worker_eligible(j,who,now):continue
        fr.validate_claim(j,body)
        if offer and j.payload_json.get(account_resources.ACCOUNT_LEASE_KEY) is not None:continue
        try:
            source(db,j)
            receipts(db,j)
        except HTTPException as e:
            if e.status_code not in (404,409):raise
            if offer:raise HTTPException(409,"image_gateway_offer_stale") from None
            j.status="failed";j.completed_at=now;j.last_error_code="image_source_or_slot_changed"
            continue
        return bind(db,j,who,request)
    if offer and not offer.startswith("new-"):
        raise HTTPException(409,"image_gateway_offer_stale")
    keys=(candidate_keys(db,who.tenant,body.after,only=offer.split("-")[1])
          if offer else candidate_keys(db,who.tenant,body.after))
    for listing in keys[:CLAIM_SCAN_LIMIT]:
        fresh=fresh_candidate(db,who,listing)
        if fresh is None:continue
        item,title,pack,preview=fresh
        if offer and offer!=new_offer_id(listing,item):continue
        jid=str(uuid4())
        payload={"protocol":PROTOCOL,"packId":pack,"title":title,"epoch":0,
            **({"legacyPreviewSnapshot":preview} if preview is not None else {}),
            **({"historicalDeletionSnapshot":item["historicalDeletionSnapshot"]}
               if item.get("historicalDeletionSnapshot") is not None else {}),
            "sharedImagePolicy":state["active"],
            **{key:item[key] for key in ("artworkSha256","sourceSha256","sourceJobId","sourceAssetId")},
            "intents":{},"receipts":{}}
        if body.colorPlanProtocol==colors_v3.PLAN:
            extraction=db.get(Job,item["sourceJobId"])
            raw=extraction.payload_json if extraction is not None and extraction.tenant_id==who.tenant and extraction.entity_id==listing else {}
            assets=raw.get("design_assets",[]) if isinstance(raw,dict) else []
            matches=[a for a in assets if isinstance(a,dict)
                     and a.get("id")==item["sourceAssetId"]
                     and a.get("output_sha256")==item["artworkSha256"]] if isinstance(assets,list) else []
            cm=matches[0].get("color_match") if len(matches)==1 else None
            payload["smsColorPlan"]=colors_v3.new_plan(item["artworkSha256"],cm)
        job=Job(id=jid,tenant_id=who.tenant,job_type=TYPE,entity_type=ENTITY,
            entity_id=listing,idempotency_key=("cam-image-wd-after-delete:"+pack
                if item.get("historicalDeletionSnapshot") is not None
                else "cam-image-wd:"+listing+":"+item["artworkSha256"]),
            payload_json=payload,status="pending",provider_key="muse_image_worker_driven",
            provider_scope="external",concurrency_accounted=False,max_attempts=MAX_CLAIMS)
        db.add(job);db.flush()
        return bind(db,job,who,request)
    if offer:raise HTTPException(409,"image_gateway_offer_stale")
    # Fresh listings take precedence over bounded recovery grants.
    if len(keys)<=CLAIM_SCAN_LIMIT:
        for j in retry_candidates(db,who,now,retired,lock=True,auto_missing="only"):
            if not retry_worker_eligible(j,who,now):continue
            try:
                source(db,j)
            except HTTPException as exc:
                if exc.status_code not in (404,409):raise
                j.status="failed";j.completed_at=now;j.last_error_code="image_source_or_slot_changed"
                continue
            return bind(db,j,who,request)
        # No ordinary or missing-role work available on this completed scan.
        # A capable worker can initiate a single safe refresh canary itself.
        refresh=fr.auto_enqueue(db,who,body,state["active"],retired=retired)
        if refresh is not None:
            fr.validate_claim(refresh,body)
            return bind(db,refresh,who,request)
    db.commit()
    return {"status":"empty","nextAfter":keys[CLAIM_SCAN_LIMIT-1] if len(keys)>CLAIM_SCAN_LIMIT else None}


class SelectColorPlan(Lease):
    colors:list[str]=Field(min_length=9,max_length=9)
    contrastReviewed:Literal[True]


@router.post("/{jid}/color-plan")
def lock_color_plan(jid:str,body:SelectColorPlan,response:Response,who:Identity,db:Db):
    private(response);lock_tenant(db,who.tenant)
    job=get_job(db,who,jid,lock=True)
    own(job,who,body.epoch,body.token())
    source(db,job)
    d=job.payload_json;plan=d.get("smsColorPlan")
    check(plan is not None,"image_color_plan_not_enabled")
    try:
        proposed=colors_v3.role_colors(body.colors)
        if plan.get("roleColors")==proposed:
            return {"status":"locked","smsColorPlan":plan}
        check(not d.get("intents") and not d.get("receipts"),"image_color_plan_already_used")
        updated=colors_v3.select_worker_plan(plan,body.colors)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    set_data(job,smsColorPlan=updated)
    db.commit()
    return {"status":"locked","smsColorPlan":updated}


@router.get("/{jid}/status")
def status(jid:str,response:Response,who:Identity,db:Db):
    private(response);lock_tenant(db,who.tenant)
    return view(db,get_job(db,who,jid,status=True))


@router.post("/{jid}/abandon-expired")
def abandon_expired(jid:str,body:AbandonExpired,response:Response,who:Identity,db:Db):
    private(response);lock_tenant(db,who.tenant)
    job=get_job(db,who,jid,lock=True)
    d=job.payload_json
    check(job.claimed_by==who.worker and d.get("epoch")==body.expectedEpoch,
          "image_abandon_identity_changed")
    saved,retired,_=receipt_state(db,job)
    pending={k:v["imageSha256"] for k,v in d.get("intents",{}).items()
             if k not in saved and k not in retired}
    evidence={"epoch":body.expectedEpoch,
              "leaseExpiresAt":body.expectedLeaseExpiresAt.isoformat(),
              "completedRoles":sorted(body.expectedCompletedRoles),
              "pendingUploads":body.expectedPendingUploads}
    check(evidence["completedRoles"]==sorted(map(int,saved)) and pending==body.expectedPendingUploads,
          "image_abandon_receipts_changed")
    if (job.status=="failed" and job.cancellation_requested
            and job.last_error_code=="operation_cancelled" and job.lease_expires_at is None):
        marker=d.get("expiredAbandon")
        check(isinstance(marker,dict) and marker.get("evidence")==evidence,
              "image_abandon_already_terminal")
        return {"status":"quarantined","reason":"operation_cancelled","job":view(db,job)}
    now=utc()
    expiry=aware(job.lease_expires_at)
    check(job.status=="processing" and expiry is not None and expiry<=now
          and expiry==body.expectedLeaseExpiresAt,"image_abandon_lease_changed")
    check(not any(d["intents"][k].get("busyUntil",0)>int(now.timestamp()) for k in pending),
          "image_abandon_upload_busy")
    # Do not retry, clear receipt bytes, change owner or increment the epoch.
    # The worker must have archived its local unresolved outbox before calling.
    job.cancellation_requested=True
    job.cancel_requested_at=job.cancel_requested_at or now
    job.cancel_requested_by=job.cancel_requested_by or who.worker
    job.cancellation_reason=job.cancellation_reason or "Worker-reconciled user-requested abandonment after lease expiry."
    job.status="failed";job.completed_at=now;job.lease_expires_at=None
    job.last_error_code="operation_cancelled"
    set_data(job,leaseHash=None,activeClaimRequest=None,progress="quarantined",
             expiredAbandon={"at":now.isoformat(),"workerId":who.worker,"evidence":evidence})
    db.flush()
    result=view(db,job)
    db.commit()
    return {"status":"quarantined","reason":"operation_cancelled","job":result}


@router.post("/{jid}/release-reconciled")
def release_reconciled(jid:str,body:ReconciledRelease,response:Response,who:Identity,db:Db):
    """Worker-owned, exact-evidence release, including a lost/expired lease.
    A heartbeat or mere expiry is never proof that the renderer is idle.
    """
    private(response);lock_tenant(db,who.tenant)
    check(pool_enabled(),"image_pool_disabled")
    job=get_job(db,who,jid,lock=True,status=True);d=job.payload_json
    check(job.claimed_by==who.worker or (job.claimed_by is None and d.get("lastOwner")==who.worker),
          "image_pool_owner_changed")
    evidence={"epoch":body.expectedEpoch,"leaseExpiresAt":body.expectedLeaseExpiresAt.isoformat() if body.expectedLeaseExpiresAt else None,
              "completedRoles":sorted(body.expectedCompletedRoles),
              "retryAfterSeconds":body.retryAfterSeconds,
              "providerCooldownSeconds":body.providerCooldownSeconds,
              **({"holdReason":body.holdReason} if body.holdReason else {})}
    marker=d.get("poolRelease")
    if (job.status in ("retry","failed","completed") and job.lease_expires_at is None
            and d.get("epoch")==body.expectedEpoch
            and isinstance(marker,dict) and marker.get("workerId")==who.worker
            and marker.get("evidence")==evidence):
        return {"status":job.status,"job":view(db,job),"replayed":True}
    completion=d.get("camReceiptCompletion")
    if (job.status=="completed" and isinstance(completion,dict)
            and completion.get("localReconciliationPending") is True):
        # Media completion was decided by CAM's durable ledger, not by an
        # invented local renderer-idle assertion. Only the authenticated
        # original owner can acknowledge actual local cleanup.
        check(job.lease_expires_at is None and d.get("leaseHash") is None
              and not job.cancellation_requested and not body.holdReason
              and not body.providerCooldownSeconds and completion.get("workerId")==who.worker
              and completion.get("epoch")==body.expectedEpoch==d.get("epoch")
              and completion.get("completedRoles")==evidence["completedRoles"]==list(range(1,14))
              and (body.expectedLeaseExpiresAt is None or
                   parse_stamp((d.get("poolStaleReservation") or {}).get("leaseExpiresAt"))==body.expectedLeaseExpiresAt),
              "image_pool_completion_evidence_changed")
        saved,retired,tombstones=receipt_state(db,job)
        check(not retired and not tombstones and set(map(int,saved))==ROLE_IDS,
              "image_pool_release_receipts_changed")
        set_data(job,camReceiptCompletion={**completion,"localReconciliationPending":False,
            "localReconciledAt":utc().isoformat()},
            poolRelease={"workerId":who.worker,"at":utc().isoformat(),"evidence":evidence})
        result=view(db,job);db.commit()
        return {"status":"completed","job":result}
    expiry=aware(job.lease_expires_at)
    closed_deferred=(body.expectedLeaseExpiresAt is None
        and job.status=="retry" and job.claimed_by==who.worker
        and d.get("progress")=="deferred" and expiry is None
        and d.get("leaseHash") is None and d.get("providerCooldown") is not True
        and (body.holdReason is not None or job.last_error_code not in HOLD_ERRORS))
    isolated=d.get("poolStaleReservation")
    closed_isolated=(job.status=="failed" and job.last_error_code=="image_reconciliation_required"
        and job.claimed_by==who.worker and expiry is None and d.get("leaseHash") is None
        and isinstance(isolated,dict) and isolated.get("workerId")==who.worker
        and isolated.get("epoch")==body.expectedEpoch
        and isolated.get("completedRoles")==evidence["completedRoles"]
        and (body.expectedLeaseExpiresAt is None or
             parse_stamp(isolated.get("leaseExpiresAt"))==body.expectedLeaseExpiresAt)
        and not d.get("providerHold") and d.get("providerCooldown") is not True)
    check(not job.cancellation_requested and d.get("epoch")==body.expectedEpoch
          and ((job.status=="processing" and expiry is not None
                and expiry==body.expectedLeaseExpiresAt) or closed_deferred or closed_isolated),
          "image_pool_release_evidence_changed")
    # A HOLD never bypasses an existing provider cooldown or creates a new grant.
    now=utc()
    if expiry is not None and expiry>now:
        check(body.lease is not None and same_lease(job,who,body.expectedEpoch,body.lease.get_secret_value()),
              "image_job_lease_invalid")
    source(db,job)
    saved,retired,_=receipt_state(db,job)
    check(not retired and sorted(map(int,saved))==evidence["completedRoles"],
          "image_pool_release_receipts_changed")
    intents=d.get("intents",{})
    check(set(intents)==set(saved) and all(v.get("busyUntil")==0 for v in intents.values()),
          "image_pool_release_outbox_pending")
    rapid=prestart_release(job,body,now) and len(saved)<13
    if rapid:
        record_prestart_release(job,who.worker,now,map(int,saved))
    if body.providerCooldownSeconds:
        record_cooldown(job,who.worker,now+timedelta(seconds=body.providerCooldownSeconds))
    job.lease_expires_at=None
    set_data(job,poolRelease={"workerId":who.worker,"at":now.isoformat(),"evidence":evidence},
             leaseHash=None,activeClaimRequest=None,providerCooldown=False)
    if len(saved)==13:
        job.status="completed";job.completed_at=now;job.last_error_code=None
        set_data(job,progress="complete")
        health_event(job,who.worker,"success",now)
    elif body.holdReason:
        job.status="failed";job.completed_at=now;job.last_error_code=body.holdReason
        set_data(job,progress="provider_hold",
                 providerHold={"reason":body.holdReason,"at":now.isoformat(),
                               "epoch":d.get("epoch"),"completedRoles":sorted(map(int,saved))})
    elif job.attempt_count<claim_limit(job):
        delay=max(body.retryAfterSeconds,POOL_PRESTART_RETRY_SECONDS) if rapid else body.retryAfterSeconds
        job.status="retry";job.claimed_by=None;job.next_attempt_at=now+timedelta(seconds=delay)
        job.completed_at=None;job.last_error_code="worker_stall"
        set_data(job,progress="pool_requeued")
    else:
        job.status="failed";job.completed_at=now;job.last_error_code="image_job_attempt_limit"
        set_data(job,progress="quarantined")
    result=view(db,job);db.commit()
    return {"status":job.status,"job":result}


@router.get("/{jid}/artwork")
async def artwork(jid:str,who:Identity,db:Db,
                  epoch:Annotated[int,Header(alias="X-CAM-Epoch",ge=1)],
                  lease:Annotated[str,Header(alias="X-CAM-Image-Lease")]):
    # Fence unstarted recovery before any source bytes can leave CAM.
    # Commit the marker even if provider fetch later fails.
    job=get_job(db,who,jid,lock=True);own(job,who,epoch,lease)
    check_gateway_claim(db,job,who)
    source(db,job);listing=job.entity_id;sha=job.payload_json["artworkSha256"]
    if job.payload_json.get("leaseUseObserved") is not True:
        set_data(job,leaseUseObserved=True)
    db.commit()
    result,_=await candidate_discovery.load_original(db,who.tenant,listing,sha,allow_reviewed_unknown=True)
    db.rollback()
    job=get_job(db,who,jid);own(job,who,epoch,lease)
    check_gateway_claim(db,job,who);source(db,job)
    result.headers["Cache-Control"]="private, no-store"
    return result


@router.post("/{jid}/heartbeat")
def heartbeat(jid:str,body:Heartbeat,response:Response,who:Identity,db:Db):
    private(response);job=get_job(db,who,jid,lock=True)
    own(job,who,body.epoch,body.token())
    now=utc()
    if body.progressSeq>job.payload_json.get("progressSeq",0):
        set_data(job,progressSeq=body.progressSeq,lastProgressAt=now.isoformat(),progress=body.state)
    d=job.payload_json
    last=parse_stamp(d.get("lastProgressAt"))
    elapsed=(now-last).total_seconds() if last else None
    pending=set(d.get("intents",{}))-set(d.get("receipts",{}))
    # A pending intent protects the exact SHA, not indefinite lease renewal.
    # Honor an in-flight upload fence; after it expires, heartbeat-only
    # traffic must not extend a stalled reservation forever. Never shorten
    # the current lease, discard an intent, or transfer an unreconciled pack.
    upload_busy=any(d["intents"][k].get("busyUntil",0)>int(now.timestamp()) for k in pending)
    stalled=pool_enabled() and elapsed is not None and elapsed>=PROGRESS_TIMEOUT_SECONDS
    renew=not(pool_enabled() and elapsed is not None and elapsed>=POOL_STALL_FENCE_SECONDS and not upload_busy)
    if renew:
        check_gateway_claim(db,job,who,renew=True)
        job.lease_expires_at=now+timedelta(seconds=LEASE_SECONDS)
    set_data(job,lastHeartbeatAt=now.isoformat(),leaseUseObserved=True)
    db.commit()
    return {"status":"active","leaseExpiresAt":aware(job.lease_expires_at),
            "leaseRenewed":renew,"recoveryRequired":stalled}


def color_metadata(job,role,sha,color):
    from app.modules.etsy_spy.sms_mockup_sync import metadata
    d=job.payload_json
    try:
        return metadata(sku="C1717",slot=role,design_sha=d["artworkSha256"],
            image_sha=sha,color_name=color,source="muse_worker_reported")
    except (ValueError,TypeError):
        raise HTTPException(422,"image_color_invalid") from None


def check_palette(job,role,color):
    try:
        colors_v3.check_role(job.payload_json.get("smsColorPlan"),role,color)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    if role==13:return
    for key,rec in job.payload_json.get("intents",{}).items():
        other=int(key)
        if other==role or other==13:continue
        if role<=4 and other<=4:
            check(rec["color"]==color,"image_base_color_mismatch",422)
        else:
            check(rec["color"]!=color,"image_colorway_duplicate",422)


async def store(job_data,role,sha,png):
    from app.modules.etsy_spy.imagegen_drive import store_listing_output_to_drive,read_design_from_drive
    remote=await store_listing_output_to_drive(tenant_id=job_data["tenant"],pack_id=job_data["packId"],
        slot=role,digest=sha,png=png,listing_id=job_data["listingId"],
        design_sha256=job_data["artworkSha256"],placement="front",garment_code="C1717",
        expected_slots=13,role_contract=p.ROLE_CONTRACT)
    for label,key,expected,limit in (("original","drive_file_id",sha,MAX_BYTES),
           ("thumbnail","drive_thumbnail_id",remote["thumbnail_sha256"],2*1024*1024+1)):
        if (remote.get("drive_checksum_verified") or {}).get(label) is True:
            continue
        raw=await read_design_from_drive(tenant_id=job_data["tenant"],
            asset_id=f"{job_data['packId']}:listing-{role:02d}:{label}",
            remote_id=remote[key],sha256=expected,max_bytes=limit)
        check(digest(raw)==expected,"image_storage_readback_failed",503)
    return remote


def gateway_direct_image_import(db, job, who, epoch, role, sha, *, confirm=False):
    # The business upload receiver remains the only authority for its
    # existing SHA/role/source/policy/storage checks. Join its journal only
    # for pinned, explicitly journaled units; never invent provider lineage
    # for legacy outputs or local infographic generation.
    from app.modules.muse_bridge import gateway_submission as journal
    d=job.payload_json
    if d.get(account_resources.ACCOUNT_LEASE_KEY) is None:
        return
    unit=f"role-{role:02d}"
    work=journal.Work(who.tenant,who.worker,"image",job.id,epoch,unit)
    try:
        selected=journal.direct_import_work(db,work,sha,int(utc().timestamp()),environ=os.environ)
        if confirm and selected is not None:
            db.flush()
            journal.confirm_image_import(db,selected,int(utc().timestamp()),environ=os.environ)
    except account_resources.ResourceConflict as exc:
        db.rollback()
        raise HTTPException(409,str(exc)) from None


@router.put("/{jid}/images/{role}")
async def upload(jid:str,role:int,request:Request,response:Response,who:Identity,db:Db,
    epoch:Annotated[int,Header(alias="X-CAM-Epoch",ge=1)],
    lease:Annotated[str,Header(alias="X-CAM-Image-Lease")],
    sha:Annotated[str,Header(alias="X-CAM-Image-Sha256",pattern=SHA)],
    art_sha:Annotated[str,Header(alias="X-CAM-Artwork-Sha256",pattern=SHA)],
    qa:Annotated[Literal["pass","warn"],Header(alias="X-CAM-Image-QA")],
    color:Annotated[str|None,Header(alias="X-CAM-Color",max_length=80)]=None,
    runner:Annotated[str|None,Header(alias="X-CAM-Runner-Version",pattern=r"^[A-Za-z0-9_.-]{1,100}$")]=None,
    policy_revision:Annotated[int|None,Header(alias="X-CAM-Policy-Revision",ge=1)]=None,
    policy_sha:Annotated[str|None,Header(alias="X-CAM-Policy-Sha256",pattern=SHA)]=None,
    subject_age_qa:Annotated[adult_subject.AgeQa|None,Header(alias=adult_subject.HEADER)]=None,
    refresh_skill:Annotated[str|None,Header(alias="X-CAM-Full-Refresh-Skill-Sha256",pattern=SHA)]=None):
    from . import full_refresh as fr
    private(response);check(role in ROLE_IDS,"image_role_invalid",422)
    job=get_job(db,who,jid);own(job,who,epoch,lease,completed=True)
    fr.validate_upload(job,role,sha,refresh_skill,qa)
    repair=job.payload_json.get("finalInfographicRepair")
    if repair:
        check(repair.get("epoch")==epoch and role==13,"image_final_infographic_role_scope")
    check(job.payload_json["artworkSha256"]==art_sha,"image_source_changed")
    pinned=job_policy(job)
    if job.payload_json.get("sharedImagePolicy") is not None:
        check(policy_revision==pinned["revision"] and policy_sha==pinned["sha256"],
              "image_job_policy_mismatch")
    check(request.headers.get("content-type","").split(";")[0].strip()=="image/png","image_png_required",415)
    db.rollback()
    data=bytearray()
    async for chunk in request.stream():
        check(len(data)+len(chunk)<=MAX_BYTES,"image_png_too_large",413)
        data.extend(chunk)
    png=bytes(data);width,height=inspect_png(png,sha)
    lock_tenant(db,who.tenant);job=get_job(db,who,jid,lock=True)
    own(job,who,epoch,lease,completed=True)
    fr.validate_upload(job,role,sha,refresh_skill,qa)
    check(job_policy(job)==pinned,"image_job_policy_mismatch")
    source(db,job)
    meta=color_metadata(job,role,sha,color);normalized=meta["color_name"]
    reject_deleted_sha(db,job,role,sha)
    saved=reconcile_deleted_receipts(db,job);key=str(role)
    if repair:
        check(repair.get("epoch")==epoch and role==13 and
              all(saved.get(k,{}).get("imageSha256")==sha0
                  for k,sha0 in repair["priorReceiptShas"].items()),
              "image_final_infographic_receipts_changed")
    if key in saved:
        rec=saved[key];check(rec["imageSha256"]==sha and rec["color"]==normalized,"image_slot_immutable")
        if job.payload_json.get(account_resources.ACCOUNT_LEASE_KEY) is not None:
            gateway_direct_image_import(db,job,who,epoch,role,sha,confirm=True)
            db.commit()
        return rec
    check(job.status=="processing","image_job_already_completed")
    gateway_direct_image_import(db,job,who,epoch,role,sha)
    age_evidence=adult_subject.check_upload(pinned,subject_age_qa,
        person_required=adult_subject.image_person_required(pinned,role))
    check_palette(job,role,normalized)
    check(not any(k!=key and v.get("imageSha256")==sha
                  for k,v in job.payload_json.get("intents",{}).items()),"image_duplicate_role_bytes",422)
    now=utc();d=job.payload_json
    intents=dict(d.get("intents",{}));prior=intents.get(key)
    if prior:
        check(prior["imageSha256"]==sha and prior["color"]==normalized,"image_upload_intent_immutable")
        if adult_subject.enabled(pinned):
            check(prior.get("subjectAgeQa")==age_evidence,"image_subject_age_qa_intent_immutable")
        check(prior.get("busyUntil",0)<=int(now.timestamp()),"image_upload_in_progress")
    op=uuid4().hex
    intents[key]={"imageSha256":sha,"color":normalized,"operationId":op,
        "busyUntil":int(now.timestamp())+UPLOAD_FENCE_SECONDS,
        "storageAttempts":int((prior or {}).get("storageAttempts",0))+1,
        "workerQa":qa,"runnerVersion":runner,"workerId":who.worker,"epoch":epoch,
        **({"fullRefreshSkillSha256":refresh_skill} if d.get(fr.KEY) else {}),
        **({"subjectAgeQa":age_evidence} if age_evidence else {}),
        **({"policyRevision":pinned["revision"],"policySha256":pinned["sha256"]}
           if job.payload_json.get("sharedImagePolicy") is not None else {})}
    set_data(job,intents=intents,leaseUseObserved=True)
    job.lease_expires_at=now+timedelta(seconds=LEASE_SECONDS)
    job_data={**d,"tenant":who.tenant,"listingId":job.entity_id}
    db.commit()
    try:
        remote=await asyncio.wait_for(store(job_data,role,sha,png),UPLOAD_SECONDS)
        check((remote["native_width"],remote["native_height"])==(width,height),
              "image_storage_dimensions_mismatch",503)
        from .storage import DriveEvidence
        DriveEvidence(**{k:remote[k] for k in DriveEvidence.__dataclass_fields__})
    except (HTTPException,asyncio.TimeoutError,p.Conflict,StorageProviderError) as exc:
        # Storage attempts are independent of claims/rendering. Preserve SHA,
        # epoch and ownership. Shorten typed admission/refresh waits and
        # journaled retries; unknown or timed-out writes retain the fence.
        delay, storage_reason = storage_retry_policy(exc)
        try:
            db.rollback()
            lock_tenant(db,who.tenant);failed=get_job(db,who,jid,lock=True)
            current=failed.payload_json
            intents=dict(current.get("intents",{}))
            item=intents.get(key,{})
            if (failed.status=="processing" and failed.claimed_by==who.worker
                    and current.get("epoch")==epoch and item.get("operationId")==op
                    and item.get("imageSha256")==sha and key not in current.get("receipts",{})):
                retry_time=min(int(utc().timestamp())+delay, item["busyUntil"])
                intents[key]={**item,"busyUntil":retry_time,"storageRetryReason":storage_reason,
                    "storageRetryAt":datetime.fromtimestamp(retry_time,timezone.utc).isoformat()}
                set_data(failed,intents=intents)
                db.commit()
                delay=max(1,retry_time-int(utc().timestamp()))
            else:
                db.rollback()
        except (HTTPException,SQLAlchemyError):
            db.rollback() # Original durable intent remains available for recovery.
        raise HTTPException(503,"image_upload_retry_same_sha",headers={
            "Retry-After":str(delay),"X-CAM-Retry-Class":"storage",
            "X-CAM-Storage-Retry-Reason":storage_reason,
            "X-CAM-Render-Retry-Allowed":"false"}) from None
    from app.modules.etsy_spy.garment_color_observation import safe_observe
    observation=await asyncio.to_thread(safe_observe,png,sku="C1717",slot=role,image_sha=sha)
    lock_tenant(db,who.tenant);job=get_job(db,who,jid,lock=True)
    own(job,who,epoch,lease);source(db,job)
    fr.validate_upload(job,role,sha,refresh_skill,qa)
    check(job_policy(job)==pinned,"image_job_policy_mismatch")
    d=job.payload_json
    intent=d.get("intents",{}).get(key,{})
    check(intent.get("operationId")==op and intent.get("imageSha256")==sha,"image_upload_fence_changed")
    gateway_direct_image_import(db,job,who,epoch,role,sha)
    reject_deleted_sha(db,job,role,sha)
    saved=reconcile_deleted_receipts(db,job)
    check(key not in saved,"image_slot_immutable")
    fr.replace_slot(db,job,role,sha)
    db.add(Gallery(tenant_id=who.tenant,listing_key=job.entity_id,pack_id=d["packId"],slot=role,
        garment_code="C1717",placement="front",design_sha256=art_sha,source_sha256=d["sourceSha256"],
        output_sha256=sha,thumbnail_sha256=remote["thumbnail_sha256"],
        drive_file_id=remote["drive_file_id"],drive_thumbnail_id=remote["drive_thumbnail_id"],
        drive_folder_id=remote["drive_folder_id"],drive_thumbnail_folder_id=remote["drive_thumbnail_folder_id"],
        native_width=width,native_height=height,source_job_id="cam-image-wd-"+job.id,
        sms_color_metadata=meta,garment_color_observation=observation))
    rec={"role":role,"imageSha256":sha,"width":width,"height":height,"color":normalized,
        "workerId":who.worker,"workerQa":qa,"independentCamVisualQa":False,
        "storageVerified":True,"runnerVersion":runner,"savedAt":utc().isoformat(),
        **({"fullRefreshSkillSha256":refresh_skill} if d.get(fr.KEY) else {}),
        **({"subjectAgeQa":age_evidence} if age_evidence else {}),
        **({"policyRevision":pinned["revision"],"policySha256":pinned["sha256"],
            "policyApplicationAuthority":"worker_reported"}
           if d.get("sharedImagePolicy") is not None else {})}
    intents=dict(d["intents"]);intents[key]={**intent,"busyUntil":0}
    set_data(job,receipts={**saved,key:rec},intents=intents,lastProgressAt=utc().isoformat(),
             progress="uploading")
    gateway_direct_image_import(db,job,who,epoch,role,sha,confirm=True)
    db.commit()
    return rec


@router.post("/{jid}/complete")
def complete(jid:str,body:Finish,response:Response,who:Identity,db:Db):
    private(response);lock_tenant(db,who.tenant);job=get_job(db,who,jid,lock=True)
    own(job,who,body.epoch,body.token(),completed=True)
    if job.status=="completed":
        check(body.outcome=="success","image_job_already_completed")
        result=view(db,job)
        check(not result["reconciliationRequired"] and len(result["completedRoles"])==13,
              "image_pack_incomplete_after_deletion")
        return result
    check(body.rendererIdle,"image_renderer_not_idle")
    try:
        saved=reconcile_deleted_receipts(db,job)
    except HTTPException as exc:
        if exc.status_code!=409 or body.outcome!="failed" or body.errorCode in HOLD_ERRORS:raise
        saved=job.payload_json.get("receipts",{})
    d=job.payload_json
    pending=set(d.get("intents",{}))-set(saved)
    now=utc()
    check(not any(v.get("busyUntil",0)>int(now.timestamp()) for k,v in d.get("intents",{}).items()
                  if k in pending),"image_upload_in_progress")
    if body.outcome!="success" and body.errorCode in STORAGE_ONLY_ERRORS and pending:
        raise HTTPException(409,"image_upload_retry_same_sha",headers={
            "Retry-After":"45","X-CAM-Retry-Class":"storage","X-CAM-Render-Retry-Allowed":"false"})
    if body.outcome!="success" and body.errorCode in HOLD_ERRORS:
        # A renderer refusal is a pack-local HOLD, never an account circuit
        # event or an invitation to transfer the same request to another worker.
        check(body.outboxResolved and not pending,"image_outbox_reconciliation_required")
        if body.providerCooldown:
            record_cooldown(job,who.worker,now+timedelta(seconds=body.retryAfterSeconds))
        job.status="failed";job.completed_at=now;job.last_error_code=body.errorCode
        set_data(job,leaseHash=None,activeClaimRequest=None,providerCooldown=False,
                 progress="provider_hold",providerHold={"reason":body.errorCode,
                     "at":now.isoformat(),"epoch":d.get("epoch"),
                     "completedRoles":sorted(map(int,saved))})
    elif body.outcome=="success":
        source(db,job)
        check(len(saved)==13 and not pending and body.outboxResolved,"image_pack_incomplete")
        job.status="completed";job.completed_at=now
        set_data(job,progress="complete")
        health_event(job,who.worker,"success",now)
    elif body.outcome=="retry":
        check(body.outboxResolved and not pending and not body.providerCooldown,
              "image_outbox_reconciliation_required")
        job.status="retry" if job.attempt_count<claim_limit(job) else "failed"
        job.next_attempt_at=now+timedelta(seconds=body.retryAfterSeconds)
        job.last_error_code=body.errorCode
        if job.status=="retry":job.claimed_by=None
        else:job.completed_at=now
        set_data(job,leaseHash=None,progress=job.status)
    elif body.outcome=="deferred":
        job.status="retry";job.next_attempt_at=now+timedelta(seconds=body.retryAfterSeconds)
        job.last_error_code=body.errorCode
        set_data(job,leaseHash=None,progress="deferred",providerCooldown=body.providerCooldown)
        # A reconciled deferred pack must not monopolize a worker; respect
        # actual retry delay for ordinary deferrals, and worker-local cooldown
        # for provider rate limits. Unresolved legacy outboxes stay owned.
        if pool_enabled() and body.outboxResolved and not pending:
            if body.providerCooldown:
                record_cooldown(job,who.worker,job.next_attempt_at)
                job.next_attempt_at=now
            if job.attempt_count<claim_limit(job):
                job.claimed_by=None
                set_data(job,progress="pool_requeued",providerCooldown=False,activeClaimRequest=None)
            else:
                # A reconciled terminal deferral must not reserve the worker
                # indefinitely. Preserve the receipts, owner and attempt cap.
                job.status="failed";job.completed_at=now
                job.last_error_code="image_job_attempt_limit"
                set_data(job,progress="quarantined",providerCooldown=False,activeClaimRequest=None,
                         poolClosedReconciled={"at":now.isoformat(),"epoch":d.get("epoch"),
                             "workerId":who.worker,"completedRoles":sorted(map(int,saved))})
    else:
        job.status="failed";job.completed_at=now;job.last_error_code=body.errorCode
        set_data(job,leaseHash=None,progress="quarantined")
        if pool_enabled() and body.errorCode in POOL_TRANSIENT_ERRORS:
            if not saved and not pending:
                health_event(job,who.worker,"zero_output_failure",now)
            if body.outboxResolved and not pending:
                set_data(job,poolClosedReconciled={"at":now.isoformat(),"epoch":d.get("epoch"),
                    "workerId":who.worker,"completedRoles":sorted(map(int,saved))})
    job.lease_expires_at=None
    result=view(db,job);db.commit()
    return result
