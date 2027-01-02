"""Isolated multi-print drafts. Never write to listing, SMS or paid video receipts."""
import hashlib
import io
import secrets
import time
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Response
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import picked_fleet as pf, print_review as pr, picked_colors
from .sms_listing_idea_lifecycle import render_blocked

KIND = "picked_multi_print_v1"
PROTOCOL = "2"
LEASE = 300
MAX_RUN = 1800


def expired(d):
    return d["state"] == "running" and time.time() >= d.get("expires", 0)


def release(d):
    # Only a preparation with a known version and no start is transferable.
    safe = d.get("protocol") == PROTOCOL and d.get("started") is False
    return {**d, "state": "queued" if safe else "failed", "ticket": None,
            "failure": None if safe else "check_before_retry"}


def advance(d, sha):
    slot = d["slot"]
    state = "review_main" if slot == 1 else "complete" if slot == 10 else "queued"
    return {**d, "slot": min(slot + 1, 10), "state": state, "outputs": d["outputs"] + [sha],
            "ticket": None, "offered": None, "failure": None}


def retry(t, d):
    # A crash between file persistence and commit leaves an orphan. Only adopt
    # the bytes whose exact digest passed the current slot's explicit QA.
    path = target(t, d, d["slot"])
    if path.exists():
        pf.require(d.get("offered") and path.stat().st_size <= 20*1024*1024 and
                   hashlib.sha256(path.read_bytes()).hexdigest() == d["offered"],
                   "unmatched_draft_file")
        return advance(d, d["offered"])
    return {**d, "state": "queued", "ticket": None, "offered": None, "failure": None}



class RequestDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern="^[a-f0-9]{64}$")
    positions: list[str] = Field(min_length=2, max_length=6)
    action: Literal["create", "continue", "stop", "retry"]
    main: str = ""
    batch: str = ""


def shape(a, ids):
    chosen = [v for v in a["views"] if v["id"] in ids]
    # Validate print compatibility independently of the final real-photo evidence.
    pf.require(len(ids) >= 2 and len(ids) == len(chosen) and any(v["primary"] for v in chosen)
               and all(v["position"] in pr.SIDES for v in chosen)
               and len({v["position"] for v in chosen}) == len(chosen)
               and len({(v["group"], v["set"]) for v in chosen}) == 1
               and (chosen[0]["group"] or len({v["variant"] for v in chosen}) == 1)
               and next(v["position"] for v in chosen if v["primary"]) == a["placement"],
               "incompatible_prints")
    return sorted(chosen, key=lambda v: pr.SIDES.index(v["position"]))


def row_for(db, t, k, sku, lock=False):
    q = pf.rows(t, KIND).where(pf.Job.entity_id == pr.plan_entity_id(k, sku))
    return db.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)


def summary(row, audit):
    if not row:
        return None
    d = row.payload_json
    if expired(d):
        d = release(d)
    return dict(state=d["state"] if d["scope"] == audit["scope"] else "stale",
                ids=d["ids"], outputs=d["outputs"], slot=d["slot"], batch=d["batch"])


def eligible(db, t, k, sku):
    pf.require(not render_blocked(db, t, k), "discarded")
    a = pr.review(db, t, k, sku)
    pf.require(a["state"] != "hold", "print_hold")
    return a


def change(db, t, k, sku, req, actor):
    from . import image_agent as ia
    pf.lock(db, t)
    a = eligible(db, t, k, sku)
    pf.require(req.version == a["version"], "review_changed")
    views = shape(a, req.positions)
    ids = [v["id"] for v in views]
    row = row_for(db, t, k, sku, True)
    d = dict(row.payload_json) if row else {}
    pf.require(req.batch == d.get("batch",""), "draft_changed")
    if req.action == "create":
        pf.require(not row or d["scope"] != a["scope"] or d["state"] == "stopped", "existing_draft")
        plan = db.scalar(pf.rows(t).where(pf.Job.entity_id == pr.plan_entity_id(k, sku))).payload_json
        colors = (plan.get("picked_ten_plan") or {}).get("shades") or plan.get("anchor_shades")
        try:
            picked_colors.swatch(1, colors, sku)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(409, "palette_required") from None
        ia.reserve_review(db, 8_000_000)
        d = dict(scope=a["scope"], listing=k, sku=sku, ids=ids, slot=1, colors=colors,
                 batch=uuid4().hex, outputs=[], job=plan["job"], state="queued")
        if not row:
            row = pf.record(db, t, KIND, pr.plan_entity_id(k, sku), d)
    else:
        pf.require(row and d["scope"] == a["scope"] and ids == d["ids"], "draft_changed")
        if req.action == "continue":
            pf.require(d["state"] == "review_main" and req.main == d["outputs"][0], "main_changed")
            d.update(state="queued", approved_by=str(actor))
        elif req.action == "retry":
            if expired(d):
                d = release(d)
            pf.require(d["state"] == "failed", "not_failed")
            d = retry(t, d)
        else:
            d.update(state="stopped", ticket=None)
    d.update(actor=str(actor), changed=pf.utcnow().isoformat())
    row.payload_json = d
    result = summary(row, a)
    db.commit()
    return result


def current(db, t, d):
    a = eligible(db, t, d["listing"], d["sku"])
    pf.require(a["scope"] == d["scope"], "stale_draft")
    return shape(a, d["ids"])


def claim(db, device):
    t = device.tenant_id
    state = pf.Job.payload_json["state"].as_string()
    # Gate every send on a separate start acknowledgement. Expired tickets
    # cannot upload or start, including after reassignment to the same device.
    leases = pf.rows(t, KIND).where(state == "running").with_for_update(skip_locked=True)
    for old in db.scalars(leases.execution_options(populate_existing=True)):
        if expired(old.payload_json):
            old.payload_json = release(old.payload_json)
    db.flush()
    q = pf.rows(t, KIND).where(state == "queued")
    row = db.scalar(q.order_by(pf.Job.created_at).limit(1).with_for_update(skip_locked=True))
    if not row:
        db.commit()
        return None
    d = dict(row.payload_json)
    try:
        views = current(db, t, d)
    except HTTPException:
        row.payload_json = {**d, "state": "failed"}
        db.commit()
        return None
    ticket = secrets.token_hex(24)
    now = int(time.time())
    row.payload_json = {**d, "state":"running", "worker":device.id, "ticket":pf.proof(ticket),
                        "protocol": PROTOCOL, "expires": now + LEASE, "deadline": now + MAX_RUN,
                        "started": False, "offered": None, "failure": None}
    result = dict(protocol=PROTOCOL, key=row.entity_id, ticket=ticket, slot=d["slot"], colors=d["colors"], sku=d["sku"],
                  inputs=[dict(position=v["position"], sha=v["sha"]) for v in views],
                  main=d["outputs"][0] if d["outputs"] else None)
    db.commit()
    return result


def owned(db, device, key, ticket):
    row = db.scalar(pf.rows(device.tenant_id, KIND).where(pf.Job.entity_id == key)
                    .with_for_update().execution_options(populate_existing=True))
    d = row.payload_json if row else {}
    pf.require(d.get("state") == "running" and not expired(d) and d.get("protocol") == PROTOCOL
               and d["worker"] == device.id and
               secrets.compare_digest(d["ticket"], pf.proof(ticket)), "closed_draft")
    return row, d


def progress(db, device, key, ticket, action, qa="", digest=""):
    row, d = owned(db, device, key, ticket)
    lease = {**d, "expires": min(int(time.time()) + LEASE, d["deadline"])}
    if action == "start":
        current(db, device.tenant_id, d)
        pf.require(not d["started"], "already_started")
        lease["started"] = True
    elif action == "stage":
        views = current(db, device.tenant_id, d)
        pf.require(d["started"] and qa == "pass" and pr.SHA.fullmatch(digest)
                   and d.get("offered") in (None, digest), "draft_qa_required")
        pf.require(digest not in d["outputs"] and all(v["sha"] != digest for v in views),
                   "duplicate_image")
        lease["offered"] = digest
    else:
        pf.require(action == "heartbeat", "bad_progress")
    row.payload_json = lease
    db.commit()
    return {"ok": True}


def target(t, d, slot):
    from .image_agent import _storage_path
    from uuid import UUID
    return _storage_path(t, str(UUID(pr.digest([KIND,d["batch"],slot])[:32])))


def photo(t, d, slot):
    pf.require(1 <= slot <= len(d["outputs"]), "missing_draft")
    data = target(t, d, slot).read_bytes()
    pf.require(hashlib.sha256(data).hexdigest() == d["outputs"][slot-1], "draft_mismatch")
    return Response(data, media_type="image/png", headers={"Cache-Control":"private, no-store"})


async def source(db, device, key, ticket, index):
    from . import image_agent as ia
    from .imagegen_drive import read_design_from_drive
    _, d = owned(db, device, key, ticket)
    t = device.tenant_id
    views = current(db, t, d)
    if index == 0:
        return photo(t, d, 1)
    pf.require(1 <= index <= len(views), "invalid_index")
    v = views[index-1]
    job, asset = d["job"], v["id"]
    remote = ia._private_drive_design(job, asset, t, db)
    if remote:
        db.rollback()
        data = await read_design_from_drive(tenant_id=t, asset_id=job+":"+asset+":original",
            remote_id=remote["drive_file_id"], sha256=v["sha"], max_bytes=80*1024*1024)
        owned(db, device, key, ticket)
    else:
        data = ia._checked_design_media(job, asset, db, t)[0].read_bytes()
    pf.require(hashlib.sha256(data).hexdigest() == v["sha"], "design_changed")
    return Response(data, media_type="image/png", headers={"Cache-Control":"private, no-store"})


def finish(db, device, key, ticket, data, *, reason="failed"):
    from . import image_agent as ia
    row, d = owned(db, device, key, ticket)
    if not data:
        row.payload_json = {**d, "state":"failed", "ticket":None,
                            "failure":"qa_hold" if reason == "qa_hold" else "failed"}
    else:
        t = device.tenant_id
        views = current(db, t, d)
        sha = hashlib.sha256(data).hexdigest()
        pf.require(d.get("started") and d.get("offered") == sha, "draft_qa_required")
        pf.require(sha not in d["outputs"] and all(v["sha"] != sha for v in views), "duplicate_image")
        try:
            with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
                pf.require(im.size == (2000,2000) and not im.is_animated, "wrong_dimensions")
                im.verify()
            with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
                im.load()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise HTTPException(422, "invalid_draft_png") from None
        slot = d["slot"]
        path = target(t, d, slot)
        ia.persist_pending(db, path, path.with_suffix(".pending"), data)
        row.payload_json = advance(d, sha)
    db.commit()
    return {"ok":True}
