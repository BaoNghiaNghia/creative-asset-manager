"""Authenticated, bounded V7 private replay staging endpoints.

These routes do not open the production gate. They only accept byte-identical
existing canary assets under an operator-issued expiring replay lease.
"""
from __future__ import annotations

import json
import re
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.muse_bridge.router import _operator
from . import policy as p, v7_binary_stage as binary, v7_stage_store as stage
from .central_read_api import Database, read_api_enabled
from .lite_api import lite_identity
from .identity import ImageIdentity
from .model import ImagePack, ImageRole
from . import approvals, admission
from .readiness import schema_evidence

router = APIRouter(prefix="/api/v1/muse-bridge", tags=["image-orchestrator"],
                   dependencies=[Depends(read_api_enabled)])
Worker = Annotated[ImageIdentity, Depends(lite_identity)]
Operator = Annotated[str, Depends(_operator)]

def get_store():
    return stage.ReplayStore()

Store = Annotated[stage.ReplayStore, Depends(get_store)]

def _private(response):
    response.headers["Cache-Control"]="private, no-store"

def _live(db, tenant, role):
    p.require(tenant==stage.TENANT and type(role) is int and role in stage.OUTPUTS,
              "v7_replay_scope_unavailable")
    p.require(schema_evidence(db)["centralSchemaReady"],"image_central_schema_unverified")
    pack=db.get(ImagePack,(tenant,stage.PACK))
    p.require(pack is not None and pack.listing_key==stage.LISTING
              and pack.artwork_sha256==stage.ARTWORK and pack.placement_sha256==stage.LOCK
              and pack.epoch==2 and pack.lease_state is None
              and approvals.preview_canary(db,pack),"v7_replay_live_pack_changed")
    rows={n:db.get(ImageRole,(tenant,stage.PACK,n)) for n in (1,2,3,4)}
    p.require(all(r is not None for r in rows.values())
              and all(rows[n].status=="hold" for n in (1,3))
              and all(rows[n].status=="verified" for n in (2,4)),
              "v7_replay_live_pack_changed")
    admission.inspect_current(db,tenant,pack)

def _run(fn):
    try:
        return fn()
    except p.Conflict as exc:
        code=str(exc)
        if not re.fullmatch(r"[a-z0-9_]{1,100}",code):
            code="v7_replay_rejected"
        status=404 if code.endswith("not_found") else 409
        raise HTTPException(status,code) from None
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        raise HTTPException(422,"v7_replay_request_or_storage_invalid") from None

async def _body(request,cap):
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>cap:
            raise HTTPException(413,"v7_stage_body_too_large")
        raw.extend(chunk)
    return bytes(raw)

async def _json(request):
    if request.headers.get("content-type","").split(";")[0].strip().lower()!="application/json":
        raise HTTPException(415,"v7_stage_json_required")
    raw=await _body(request,stage.MAX_METADATA)
    def parse():
        obj=json.loads(raw.decode("utf-8"),object_pairs_hook=binary._strict_pairs,
                       parse_constant=binary._reject_json_constant)
        p.require(isinstance(obj,dict),"v7_stage_json_required")
        return obj
    return _run(parse)

def _bindings(request,listing,stage_id=None):
    h=request.headers
    def read(name):
        values=h.getlist(binary.HEADERS[name])
        p.require(len(values)==1,"v7_stage_binding_header_required")
        return values[0]
    p.require(listing==stage.LISTING,"v7_replay_scope_unavailable")
    role=read("role");epoch=read("epoch")
    p.require(role in ("1","3") and epoch=="2","v7_replay_binding_mismatch")
    binding={"v7ClaimId":read("claim"),"epoch":2,"role":int(role),
             "attemptId":read("attempt"),"artworkSha256":read("artwork"),
             "placementLockSha256":read("placement")}
    sha=read("stage")
    p.require(p.valid_sha(sha) and (stage_id is None or stage_id==sha),
              "v7_stage_id_invalid")
    return int(role),sha,read("lease"),binding

def _worker(identity):
    if identity.kind!="muse" or identity.worker!=stage.WORKER or identity.tenant!=stage.TENANT:
        raise HTTPException(403,"dedicated_image_worker_required")

@router.get("/v7/private-replay-contract")
def replay_contract(response:Response,identity:Worker):
    _worker(identity);_private(response)
    return stage.contract()

@router.post("/image-runtime/operator/v7-replay-grant")
async def issue(request:Request,response:Response,tenant:Operator,db:Database,store:Store):
    _private(response)
    value=await _json(request)
    def op():
        p.require(set(value)=={"manifest","rotate"} and type(value["rotate"]) is bool,
                  "v7_replay_grant_request_invalid")
        m=value["manifest"];stage.validate_replay_manifest(tenant,m)
        _live(db,tenant,m["scope"]["role"])
        return store.issue(tenant,m,int(time.time()),rotate=value["rotate"])
    return _run(op)

@router.post("/jobs/{listing_id}/v7-stage")
async def begin(listing_id:str,request:Request,response:Response,identity:Worker,db:Database,store:Store):
    _worker(identity);_private(response)
    role,sid,lease,binding=_run(lambda:_bindings(request,listing_id))
    _run(lambda:_live(db,identity.tenant,role))
    m=await _json(request)
    return _run(lambda:store.begin(identity,listing_id,role,sid,lease,int(time.time()),binding,m))

@router.get("/jobs/{listing_id}/v7-stage/{stage_id}")
def status(listing_id:str,stage_id:str,request:Request,response:Response,identity:Worker,db:Database,store:Store):
    _worker(identity);_private(response)
    role,sid,lease,binding=_run(lambda:_bindings(request,listing_id,stage_id))
    _run(lambda:_live(db,identity.tenant,role))
    return _run(lambda:store.status(identity,listing_id,role,sid,lease,int(time.time()),binding))

@router.put("/jobs/{listing_id}/v7-stage/{stage_id}/{artifact}")
async def upload(listing_id:str,stage_id:str,artifact:str,request:Request,response:Response,
                 identity:Worker,db:Database,store:Store):
    _worker(identity);_private(response)
    role,sid,lease,binding=_run(lambda:_bindings(request,listing_id,stage_id))
    _run(lambda:_live(db,identity.tenant,role))
    # Reject invalid leases or unknown names before buffering request bytes.
    existing=_run(lambda:store.status(identity,listing_id,role,sid,lease,int(time.time()),binding))
    if artifact not in existing["receivedArtifacts"]+existing["missingArtifacts"]:
        raise HTTPException(409,"v7_stage_artifact_not_declared")
    values=request.headers.getlist(binary.HEADERS["artifact"])
    if len(values)!=1 or not p.valid_sha(values[0]):
        raise HTTPException(422,"v7_stage_artifact_sha_invalid")
    cap=binary.PNG_CAP if artifact.endswith(".png") else binary.EVIDENCE_CAP
    raw=await _body(request,cap)
    # Recheck the live immutable pack after the upload, before disk mutation.
    db.expire_all()
    _run(lambda:_live(db,identity.tenant,role))
    return _run(lambda:store.put(identity,listing_id,role,sid,lease,int(time.time()),binding,
        artifact,raw,request.headers.get("content-type",""),values[0]))
