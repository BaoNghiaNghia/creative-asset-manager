"""Shared, bounded creative settings for worker-driven image jobs only.

The registry is tenant-scoped, private, atomically replaced and hot-read.
A registered image worker may publish an explicitly user-requested creative
patch. This is delegated authority, not independent proof of a user's request.
No arbitrary prompts, code, credentials, renderer, quota or storage controls.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from app.modules.muse_bridge.worker_accounts import registration_file
from app.modules.muse_bridge import adult_subject

VERSION = "CAM_MUSE_IMAGE_SHARED_POLICY_V1"
BASE = "/api/v1/muse-bridge/image-policy"
MAX_HISTORY = 24
MAX_BYTES = 131072
WORKER = re.compile(r"muse-image-[0-9]{2,3}\Z")
RUNNER = r"^[A-Za-z0-9_.-]{1,100}$"
SHA = r"^[a-f0-9]{64}$"

Face = Literal["natural_visible", "mouth_down", "print_focused"]
Closeup = Literal["print_focused", "mouth_down", "chin_allowed"]
Background = Literal["occasion_aware", "lifestyle_editorial", "minimal_editorial"]
Props = Literal["occasion_aware", "minimal_relevant", "editorial_tabletop"]
Light = Literal["natural_neutral", "natural_soft", "soft_studio_neutral"]
Pose = Literal["natural_varied", "relaxed_editorial", "casual_standing"]
HeroColor = Literal["audience_and_contrast", "contrast_first", "occasion_and_contrast"]
QA = Literal["balanced", "strict_fidelity", "editorial_realism"]
Hero = Literal["on_body_editorial", "on_body_product_focused"]
Macro = Literal["ink_texture", "fabric_and_ink"]
Folded = Literal["folded_editorial", "folded_tabletop"]
Colorway = Literal["worn_varied", "worn_product_focused", "editorial_flatlay"]
Info = Literal["clean_product_grid", "editorial_product_cards"]

class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collarGapMm: int = Field(default=150, ge=75, le=200)
    minimumHemGapMm: int = Field(default=50, ge=50, le=100)
    designSizeMultiplier: float = Field(default=1.5, ge=0.5, le=2.0, allow_inf_nan=False)
    facePresentation: Face = "natural_visible"
    closeupFraming: Closeup = "chin_allowed"
    backgroundStyle: Background = "occasion_aware"
    foldedPropsStyle: Props = "occasion_aware"
    lightingStyle: Light = "natural_neutral"
    poseStyle: Pose = "natural_varied"
    heroColorStrategy: HeroColor = "audience_and_contrast"
    visualQaProfile: QA = "balanced"
    localRoleRetryLimit: int = Field(default=3, ge=1, le=6)
    heroStyle: Hero = "on_body_editorial"
    macroStyle: Macro = "ink_texture"
    foldedStyle: Folded = "folded_editorial"
    colorwayStyle: Colorway = "worn_varied"
    infographicStyle: Info = "clean_product_grid"
    # Optional for pre-upgrade snapshots; absent fields retain historical SHA.
    subjectAgeRule: adult_subject.AgeRule | None = None

class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collarGapMm: int | None = Field(default=None, ge=75, le=200)
    minimumHemGapMm: int | None = Field(default=None, ge=50, le=100)
    designSizeMultiplier: float | None = Field(default=None, ge=0.5, le=2.0, allow_inf_nan=False)
    facePresentation: Face | None = None
    closeupFraming: Closeup | None = None
    backgroundStyle: Background | None = None
    foldedPropsStyle: Props | None = None
    lightingStyle: Light | None = None
    poseStyle: Pose | None = None
    heroColorStrategy: HeroColor | None = None
    visualQaProfile: QA | None = None
    localRoleRetryLimit: int | None = Field(default=None, ge=1, le=6)
    heroStyle: Hero | None = None
    macroStyle: Macro | None = None
    foldedStyle: Folded | None = None
    colorwayStyle: Colorway | None = None
    infographicStyle: Info | None = None

class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expectedRevision: int = Field(ge=1)
    scope: Literal["all_image_workers"]
    userRequested: Literal[True]
    changes: Patch

class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    sha256: str = Field(pattern=SHA)
    runnerVersion: str = Field(pattern=RUNNER)

class Rollback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expectedRevision: int = Field(ge=1)
    rollbackRevision: int = Field(ge=1)

def now():
    return datetime.now(timezone.utc).isoformat()

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")

def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()

def snapshot(tenant, revision, settings, actor, time=None):
    core = {"policyVersion": VERSION, "tenantId": tenant, "revision": revision,
            "settings": Settings.model_validate(settings).model_dump(exclude_none=True)}
    return {**core, "sha256": digest(core), "updatedBy": actor, "updatedAtUtc": time}

def baseline(tenant):
    return snapshot(tenant, 1, Settings().model_dump(), "baseline")

def validate_snapshot(tenant, value):
    if not isinstance(value, dict) or type(value.get("revision")) is not int or value["revision"]<1:
        raise ValueError("invalid revision")
    actor=value.get("updatedBy")
    if not isinstance(actor,str) or not (actor in ("baseline","operator_rollback","operator_adult_subject") or WORKER.fullmatch(actor)):
        raise ValueError("invalid actor")
    expected=snapshot(tenant,value["revision"],value["settings"],actor,value.get("updatedAtUtc"))
    if expected!=value:
        raise ValueError("invalid snapshot")
    return expected

def check_dir(path):
    m=path.lstat()
    if not stat.S_ISDIR(m.st_mode) or stat.S_IMODE(m.st_mode)!=0o700 or m.st_uid!=os.geteuid():
        raise ValueError("image policy directory is not private")

def directory(tenant):
    # Reuse the service's writable StateDirectory, but NOT the video registry.
    # An explicit service-owned path is useful for isolated tests/installations.
    root=os.environ.get("STATE_DIRECTORY")
    if not root:
        parent=registration_file(os.environ).parent
    else:
        parent=Path(root)
        if not parent.is_absolute() or ":" in root or ".." in parent.parts:
            raise ValueError("invalid state root")
        m=parent.lstat()
        if not stat.S_ISDIR(m.st_mode) or m.st_uid!=os.geteuid():
            raise ValueError("invalid state root")
    top=parent/"muse-image-policy"
    top.mkdir(mode=0o700,exist_ok=True)
    check_dir(top)
    child=top/hashlib.sha256(tenant.encode()).hexdigest()
    child.mkdir(mode=0o700,exist_ok=True)
    check_dir(child)
    return child

def read(path,tenant):
    check_dir(path.parent)
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return {"active":baseline(tenant),"history":[],"acks":{}}
    with os.fdopen(fd,"rb") as stream:
        m=os.fstat(stream.fileno())
        if not stat.S_ISREG(m.st_mode) or m.st_uid!=os.geteuid() or m.st_mode&0o077 or m.st_size>MAX_BYTES:
            raise ValueError("invalid image policy file")
        state=json.loads(stream.read(MAX_BYTES+1))
    if not isinstance(state,dict) or set(state)!={"active","history","acks"}:
        raise ValueError("invalid registry schema")
    active=validate_snapshot(tenant,state["active"])
    history=state["history"]
    if not isinstance(history,list) or len(history)>MAX_HISTORY:
        raise ValueError("invalid history")
    revisions=[active["revision"]]
    for old in history:
        revisions.append(validate_snapshot(tenant,old)["revision"])
    if revisions!=sorted(set(revisions),reverse=True):
        raise ValueError("invalid revision ordering")
    acks=state["acks"]
    if not isinstance(acks,dict) or len(acks)>64:
        raise ValueError("invalid acknowledgments")
    for worker,ack in acks.items():
        if not WORKER.fullmatch(worker) or set(ack)!={"revision","sha256","runnerVersion","appliedAtUtc"}:
            raise ValueError("invalid acknowledgment")
        body=Ack.model_validate({k:v for k,v in ack.items() if k!="appliedAtUtc"})
        if body.revision!=active["revision"] or body.sha256!=active["sha256"]:
            raise ValueError("acknowledgment is not active")
    return state

def registry(tenant):
    try:
        return read(directory(tenant)/"registry.json",tenant)
    except (OSError,ValueError,TypeError,KeyError,ValidationError) as exc:
        raise HTTPException(503,"image_shared_policy_unavailable") from exc

def write(path,state):
    raw=canonical(state)+b"\n"
    if len(raw)>MAX_BYTES:
        raise ValueError("image policy exceeds size bound")
    fd,tmp=tempfile.mkstemp(prefix=".registry-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o600)
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
        sync=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(sync)
        finally:os.close(sync)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def mutate(tenant,expected,action):
    try:
        root=directory(tenant)
        fd=os.open(root/".lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            m=os.fstat(fd)
            if not stat.S_ISREG(m.st_mode) or m.st_uid!=os.geteuid() or m.st_mode&0o077:
                raise ValueError("invalid policy lock")
            fcntl.flock(fd,fcntl.LOCK_EX)
            path=root/"registry.json"
            state=read(path,tenant)
            if state["active"]["revision"]!=expected:
                raise HTTPException(409,{"code":"image_policy_revision_changed",
                    "activeRevision":state["active"]["revision"],"activeSha256":state["active"]["sha256"]})
            result=action(state)
            write(path,state)
            return result
        finally:
            os.close(fd)
    except HTTPException:
        raise
    except (OSError,ValueError,TypeError,KeyError,ValidationError) as exc:
        raise HTTPException(503,"image_shared_policy_unavailable") from exc

def publish(tenant,state,settings,actor):
    old=state["active"]
    # An ordinary creative rollback cannot silently weaken an active adult floor.
    if adult_subject.enabled(old):
        settings={**settings,"subjectAgeRule":adult_subject.RULE}
    values=Settings.model_validate(settings).model_dump(exclude_none=True)
    if values==old["settings"]:
        return {"status":"ALREADY_ACTIVE","active":old}
    state["history"]=([old]+state["history"])[:MAX_HISTORY]
    state["active"]=snapshot(tenant,old["revision"]+1,values,actor,now())
    state["acks"]={}
    return {"status":"PUBLISHED","active":state["active"]}

def activate_adult_subject(tenant,body):
    return mutate(tenant,body.expectedRevision,lambda state:publish(
        tenant,state,{**state["active"]["settings"],"subjectAgeRule":adult_subject.RULE},"operator_adult_subject"))

def update(tenant,worker,body):
    if not WORKER.fullmatch(worker):
        raise HTTPException(403,"image_worker_identity_required")
    changes=body.changes.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422,"image_policy_changes_required")
    return mutate(tenant,body.expectedRevision,
        lambda state:publish(tenant,state,{**state["active"]["settings"],**changes},worker))

def ack(tenant,worker,body):
    if not WORKER.fullmatch(worker):
        raise HTTPException(403,"image_worker_identity_required")
    def apply(state):
        if body.sha256!=state["active"]["sha256"]:
            raise HTTPException(409,"image_policy_sha_mismatch")
        value={**body.model_dump(),"appliedAtUtc":now()}
        previous=state["acks"].get(worker)
        if previous and all(previous[k]==v for k,v in body.model_dump().items()):
            value=previous
        state["acks"][worker]=value
        return {"status":"ACKNOWLEDGED","workerId":worker,**value}
    return mutate(tenant,body.revision,apply)

def rollback(tenant,body):
    def apply(state):
        old=next((x for x in state["history"] if x["revision"]==body.rollbackRevision),None)
        if not old:
            raise HTTPException(404,"image_policy_revision_not_retained")
        return publish(tenant,state,old["settings"],"operator_rollback")
    return mutate(tenant,body.expectedRevision,apply)

def synchronized(state,worker):
    # Acknowledgment is worker-reported, not CAM verification of execution.
    a=state["acks"].get(worker)
    return bool(a and a["revision"]==state["active"]["revision"] and a["sha256"]==state["active"]["sha256"])

def describe(state,worker,registered):
    return {**state["active"],"scope":"all_image_workers_new_packs",
        "workerAcknowledged":synchronized(state,worker),
        "workerAcks":{w:state["acks"].get(w) for w in sorted(registered)},
        "acknowledgmentAuthority":"worker_reported",
        "updatePath":BASE+"/update","ackPath":BASE+"/ack","historyPath":BASE+"/history",
        "operatorRollbackPath":BASE+"/rollback","policyPinnedAt":"first_job_claim",
        "operatorAdultSubjectPath":BASE+"/operator/subject-age",
        **({"subjectAgePolicy":adult_subject.contract(state["active"])} if adult_subject.enabled(state["active"]) else {}),
        "operatorApprovalRequiredForBoundedCreativeUpdates":False}
