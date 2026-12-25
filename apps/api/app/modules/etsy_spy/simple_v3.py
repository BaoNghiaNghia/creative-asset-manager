"""ImageGen Simple V3. Read models never enqueue, acknowledge or replay work."""
from collections import Counter
from hashlib import sha256

from sqlalchemy import or_, select

from . import picked_fleet as pf
from .design_artifacts import project_design_assets
from .extension_observations import projection
from .model import EtsySpyAgent, utcnow


RETRY_ENTITY = "etsy_picked_operator_retry"
RETRY_CHILDREN = {
    ("4439621448", 2): ("sp-8b75b3f3a2814bc099f202d610cda736e5184e91", "sg-630742d04d8e907624f0da5aa9b1cb7022297cd9", "sg-8a1b31d79c23bbf71a54d6086115ce2ee2687b63"),
    ("4312930796", 2): ("sp-02ebbc85dd657c6b478e9f2b2ef9d79bc0ede03e", "sg-2f0ce5e34d78f0053b41a00dfce42c9142f84a93", "sg-039aa1def784f31fdf127d9c59d95b932ef275ad"),
    ("4514720716", 4): ("sp-53debe22afb8a83514d889e3367794b638e03e2c", "sg-f0611889f9a5c5789376e4b96ba40ff81bf14b3b", "sg-8a94c9849904aeb189b3790af6239d6cf8190326"),
}


def retry_approval(db, tenant, row, slot, child=None):
    target = RETRY_CHILDREN.get((row.entity_id, slot)) if row else None
    if tenant != "creative-assets-prod" or not target:
        return None
    pack, old, expected = target
    d = row.payload_json
    if (d.get("operator_retry") != expected or d.get("pack") != pack or d.get("slot") != slot
            or child is not None and child != expected):
        return None
    event = db.scalar(pf.rows(tenant, RETRY_ENTITY).where(pf.Job.entity_id == expected))
    fields = dict(state="approved", listing=row.entity_id, slot=slot, pack=pack, prior=old,
                  child=expected, prior_plan=row.id, design=d.get("design"), source=d.get("source"),
                  main=d.get("qa", {}).get("1"))
    if (not event or not fields["main"] or fields["main"] != d.get("visual_passes", {}).get("1")
            or any(event.payload_json.get(k) != v for k, v in fields.items())):
        return None
    j = pf.Job
    sends = db.scalars(select(j).where(j.tenant_id == tenant, j.job_type == pf.KIND, j.entity_type == pf.SEND,
        or_(j.entity_id == expected, (j.payload_json["listing"].as_string() == row.entity_id)
            & (j.payload_json["slot"].as_integer() == slot)))).all()
    if (len(sends) != 1 or sends[0].entity_id != old or sends[0].payload_json.get("plan") != row.id
            or sends[0].cancellation_requested or sends[0].claimed_by != event.payload_json.get("prior_worker")):
        return None
    from . import internal_review as ir
    if db.scalar(ir._query(tenant).with_only_columns(j.id).where(j.entity_id == row.entity_id,
            j.payload_json["pack_id"].as_string() == pack, j.payload_json["slot"].as_integer() == slot).limit(1)):
        return None
    return event


def ensure_unsent(db, tenant, row, child):
    job = pf.Job
    # Called under the same tenant lock and in the same transaction as SEND.
    prior = select(job.id).where(
        job.tenant_id == tenant, job.job_type == pf.KIND, job.entity_type == pf.SEND,
        or_(job.entity_id == child,
            (job.payload_json["listing"].as_string() == row.entity_id) &
            (job.payload_json["slot"].as_integer() == row.payload_json["slot"]) &
            job.entity_id.not_in(pf.prior_children(row))))
    target = RETRY_CHILDREN.get((row.entity_id, row.payload_json.get("slot")))
    if target and row.payload_json.get("operator_retry") == target[2]:
        approval = retry_approval(db, tenant, row, row.payload_json["slot"], child)
        pf.require(approval is not None, "prior_dispatch")
        approval.payload_json = {**approval.payload_json, "state": "dispatched", "at": pf.utcnow().isoformat()}
    else:
        pf.require(not db.scalar(prior.limit(1)), "prior_dispatch")
    pf.require(not db.scalar(select(pf.Image.slot).where(
        pf.Image.tenant_id == tenant, pf.Image.source_job_id == child).limit(1)), "already_received")


def delivered_slots(job):
    """Join the projected PNG to the same parent, source and storage receipt."""
    from .design_artifacts import design_asset_id
    payload = job.payload_json or {}
    result = payload.get("result") or {}
    source = result.get("source_sha256")
    status = result.get("status")
    receipt = sha256(f"{job.tenant_id}:{job.id}:{status}:{result.get('output_sha256') or ''}".encode()).hexdigest()[:40]
    if (status not in ("needs_ai", "needs_review") or receipt != result.get("receipt_id")
            or not pf.SHA.fullmatch(str(source or ""))):
        return 0
    mapped = {(a["id"], a["position"], a["variant"], a["output_sha256"])
              for a in project_design_assets(job) if a.get("source") == "mapped"}
    slots, hashes, files = set(), set(), set()
    for raw in payload.get("design_assets") or []:
        if not isinstance(raw, dict) or raw.get("source_sha256") != source:
            continue
        digest, pos, variant = raw.get("output_sha256"), raw.get("position"), raw.get("variant")
        ref = raw.get("drive_file_id")
        if (not isinstance(digest, str) or not pf.SHA.fullmatch(digest)
                or not isinstance(pos, str) or type(variant) is not int or variant < 1
                or not isinstance(raw.get("id"), str)
                or (raw["id"], pos, variant, digest) not in mapped
                or design_asset_id(job.id, pos, variant, digest) != raw["id"]
                or raw.get("storage_provider") != "google_drive_managed"
                or not isinstance(ref, str) or not ref.strip()
                or not raw.get("drive_thumbnail_id") or raw["drive_thumbnail_id"] == ref
                or type(raw.get("storage_size_bytes")) is not int or raw["storage_size_bytes"] < 1
                or not pf.SHA.fullmatch(str(raw.get("thumbnail_sha256") or ""))):
            continue
        if (pos, variant) in slots or digest in hashes or ref in files:
            return 0  # conflicting receipts need review
        slots.add((pos, variant))
        hashes.add(digest)
        files.add(ref)
    return len(slots)


def delivery(jobs):
    now = utcnow()
    counts = dict(complete=0, partial=0, missing=0, unknown_expected=0)
    for job in jobs:
        progress = projection(job, now).get("extension_progress", {})
        expected = progress.get("expected")
        accepted = min(delivered_slots(job), progress.get("accepted", 0))
        if not accepted:
            counts["missing"] += 1
        elif not expected or accepted > expected:
            counts["unknown_expected"] += 1
        elif accepted == expected:
            counts["complete"] += 1
        else:
            counts["partial"] += 1
    return counts


def reconciliation(db, tenant):
    """Re-evaluate original child, owner, gallery and saved receipt together."""
    plans = [r for r in db.scalars(pf.rows(tenant))
             if r.payload_json.get("state") == "review" and r.payload_json.get("reason") == "unconfirmed"]
    if not plans:
        return []
    dispatches = {s.entity_id: s for s in db.scalars(pf.rows(tenant, pf.SEND).where(
        pf.Job.entity_id.in_([r.payload_json.get("child") for r in plans])))}
    gallery = {(i.listing_key, i.pack_id, i.slot): i for i in db.scalars(select(pf.Image).where(
        pf.Image.tenant_id == tenant, pf.Image.listing_key.in_([r.entity_id for r in plans])))}
    report = []
    for row in plans:
        d = row.payload_json
        slot, child = d.get("slot"), d.get("child")
        s = dispatches.get(child)
        image = gallery.get((row.entity_id, d.get("pack"), slot))
        state = "conflict"
        if (child and row.claimed_by and s and s.claimed_by == row.claimed_by and
                s.payload_json.get("plan") == row.id and s.payload_json.get("listing") == row.entity_id and
                s.payload_json.get("slot") == slot):
            saved = d.get("saved", {}).get(str(slot))
            if not image and not saved:
                state = "missing_receipt"
            elif (image and image.source_job_id == child and image.source_sha256 == d.get("source") and
                  image.design_sha256 == d.get("design") and image.placement == d.get("placement") and
                  saved == [s.claimed_by, d.get("token_hash"), child, image.output_sha256]):
                state = "verified_receipt"
        report.append(dict(listing=row.entity_id, slot=slot, child_sha=sha256((child or "").encode()).hexdigest(),
                           status=state, replay=False))
    return sorted(report, key=lambda x: x["listing"])


def dashboard(db, tenant):
    from . import image_agent as ia
    from .extraction import eligible_available_count
    now = utcnow()
    agents = db.scalars(select(EtsySpyAgent).where(
        EtsySpyAgent.tenant_id == tenant, EtsySpyAgent.active.is_(True),
        EtsySpyAgent.name.startswith(ia.IMAGE_AGENT_NAME_PREFIX)).order_by(EtsySpyAgent.name)).all()
    overview = ia.extraction_overview(db, tenant)
    reviews = reconciliation(db, tenant)
    jobs = pf.Job
    from . import design_health
    owned, expired = design_health.workload(db, tenant, now)
    scores = design_health.signals(db, tenant, now)
    overview = dict(overview, active_extractions=sum(owned.values()),
                    expired_extractions=sum(expired.values()))
    review_holds = db.scalars(select(jobs.entity_id).where(
        jobs.tenant_id == tenant, jobs.job_type == pf.EXTRACTION_JOB_TYPE,
        jobs.entity_type == "etsy_listing", jobs.status == "failed",
        jobs.last_error_code == "design_expired_review",
        jobs.cancellation_requested.is_(False)).order_by(jobs.completed_at.desc()).limit(50)).all()
    for plan in db.scalars(pf.rows(tenant)):
        if plan.payload_json.get("state") == "started" or (plan.payload_json.get("state") == "reserved"
                and plan.lease_expires_at and pf.when(plan.lease_expires_at) > now):
            owned["etsy-image:" + str(plan.claimed_by)] += 1
    roster = {r.entity_id:r for r in db.scalars(pf.rows(tenant, pf.ROSTER))}
    workers = []
    for a in agents:
        age = max(0, int((now - pf.when(a.last_seen_at)).total_seconds())) if a.last_seen_at else None
        gemini = ia._gemini_web_agent(a)
        name = a.name.removeprefix(ia.IMAGE_AGENT_NAME_PREFIX).strip()
        slot = pf.codex_slot(a)
        if slot:
            name = f"Codex {slot}"
        elif tenant == "creative-assets-prod":
            name = {"DESKTOP-3FR0LF0-Gemini-Web": "Gemini 05",
                    **{"DESKTOP-KLNUCK8-G0" + str(i) + "-Gemini-Web": "Gemini 0" + str(i) for i in (6, 7, 8)}}.get(name, name)
        if gemini and tenant == "creative-assets-prod":
            name = {"DESKTOP-3FR0LF0-G09-Gemini-Web": "Gemini 09",
                    "DESKTOP-KLNUCK8-G10-Gemini-Web": "Gemini 10"}.get(name, name)
        key = "etsy-image:" + a.id
        score = scores.get(key, {}) if gemini else {}
        status = capacity(roster.get(a.id), now)
        if score.get("resume") and design_health.enabled(tenant) and not owned[key]:
            status = dict(state="cooldown", retry=score["resume"])
        if status.get("at"):
            age = max(0, int(now.timestamp() - status["at"]))
        workers.append(dict(name=name, availability=status.get("state"), retry=status.get("retry"), lane="extraction" if gemini else pf.lane(a),
                            age=age, busy=owned[key], expired=expired[key], health=score,
                            fresh=age is not None and age <= 240))
    return dict(at=now.isoformat(), workers=sorted(workers, key=lambda x: x["name"]),
                overview=overview, review_storage=ia.storage_capacity(), reviews=reviews, review_holds=review_holds,
                eligible=eligible_available_count(db, tenant))


def capacity(row, now):
    info = (row.payload_json or {}).get("v3_capacity") if row else None
    return info if info and 0 <= now.timestamp() - info.get("at", 0) <= 150 else {}


def unavailable(row, now):
    # A pulse can only veto a new grant. It never establishes eligibility.
    state = capacity(row, now).get("state")
    return "worker_" + state if state in {"quota", "busy", "paused"} else None


def html(data):
    from html import escape
    from datetime import datetime
    from .image_agent import VN_TIMEZONE
    overview = data["overview"]
    received = overview["delivery_today"]
    total = len(data["workers"])
    storage = data["review_storage"]
    stamp = datetime.fromisoformat(data["at"]).astimezone(VN_TIMEZONE).strftime("%H:%M:%S · %d/%m/%Y")
    lines = []
    for w in data["workers"]:
        age = w["age"]
        delay = "Chưa có tín hiệu" if age is None else (f"{age} giây trước" if age < 60 else f"{divmod(age, 60)[0]} phút trước")
        label = {"busy": "Đang bận", "paused": "Tạm dừng", "quota": "Chờ hạn mức",
                 "ready": "Sẵn sàng"}.get(w["availability"], "Có tín hiệu" if w["fresh"] else "Mất nhịp")
        score = w.get("health", {})
        if w["availability"] == "cooldown":
            label = "Tạm nghỉ do lỗi nhận ảnh"
        if w["busy"]:
            label = "Đang giữ job" if w["fresh"] else "Mất nhịp khi giữ job"
        if w["retry"]:
            label += " · " + datetime.fromtimestamp(w["retry"], VN_TIMEZONE).strftime("%H:%M")
        lane = {"extraction": "Tách thiết kế", "listing": "Ưu tiên listing", "shared": "Dùng chung"}[w["lane"]]
        color = "ok" if w["fresh"] and w["availability"] not in {"quota", "paused"} else "hold"
        if w.get("expired"):
            label += f' · {w["expired"]} lượt hết hạn'
            color = "hold"
        detail = ""
        if score:
            detail = f'<p>Có ảnh {score["received"]}/{score["samples"]} lượt gần nhất</p>'
            if score["warning"]:
                detail += f'<strong>Chờ ảnh quá hạn {score["streak"]} lần liên tiếp</strong>'
                color = "hold"
        lines.append(f'<article><h2>{escape(w["name"])}</h2><b class="{color}">{label}</b>'
                     f'<p>{lane} · {w["busy"]} lượt đang chạy</p>{detail}<small>{delay}</small></article>')
    values = [("Lượt đã cấp hôm nay", str(overview["claimed_today"]) + " / " + str(overview["daily_cap"])),
              ("Eligible chưa cấp", data["eligible"]), ("Đang tách", overview.get("active_extractions", 0)),
              ("Hết hạn xử lý", overview.get("expired_extractions", 0)),
              ("Có ảnh hôm nay", received["complete"] + received["partial"] + received["unknown_expected"]),
              ("Đủ ảnh theo số đã biết", received["complete"]), ("Nhận một phần", received["partial"]),
              ("Chưa nhận ảnh", received["missing"]), ("Chưa rõ số ảnh cần nhận", received["unknown_expected"]),
              ("Lượt cần đối soát", len(data["reviews"]))]
    stats = "".join(f"<div><small>{label}</small><strong>{value}</strong></div>" for label, value in values)
    rows = "".join(f'<li>{escape(x["listing"])} · Ảnh {int(x["slot"])} · ' +
                   {"missing_receipt": "Thiếu biên nhận", "verified_receipt": "Khớp biên nhận",
                    "conflict": "Cần kiểm tra"}[x["status"]] + "</li>" for x in data["reviews"])
    holds = data.get("review_holds", ())
    if holds:
        stats += '<div><small>Chờ đối soát ảnh cũ</small><p>' + ", ".join(escape(k) for k in holds) + '</p></div>'
    disk = "Sẵn sàng" if storage["ready"] else escape(storage["reason"])
    drive = "Sẵn sàng" if overview["storage"]["ready"] else escape(overview["storage"]["reason"])
    return f"""<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport"
 content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="90">
<title>CAM · ImageGen Simple V3</title><style>
*{{box-sizing:border-box}}body{{background:#f1f5f6;color:#173344;font:16px/1.5 system-ui;margin:auto;max-width:1180px;padding:clamp(14px,3vw,40px)}}
h1{{font-size:clamp(24px,4vw,36px);letter-spacing:-.035em;margin:10px 0}}h2{{font-size:18px;margin:0 0 10px}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr));gap:12px;margin:18px 0 28px}}
div,article,details{{padding:18px;background:white;border-radius:14px;border:1px solid #d5e1e5;overflow-wrap:anywhere}}
small{{color:#476172;font-size:14px}}strong{{display:block;font-size:26px}}.ok{{color:#076953}}.hold{{color:#944409}}
summary{{cursor:pointer;min-height:44px;padding:10px 0}}summary:focus-visible{{outline:3px solid #027897}}
li{{margin:6px 0}}p{{margin:10px 0}}header{{border-bottom:1px solid #c2d3d8;padding-bottom:16px}}</style>
<header><small>CAM &nbsp; / &nbsp; VẬN HÀNH</small><h1>ImageGen Simple V3</h1>
Cập nhật lúc {stamp} (Việt Nam) · Làm mới sau 90 giây</header>
<section>{stats}</section><h2>{total} worker đã ghép nối</h2><section>{"".join(lines) or "Chưa có worker"}</section>
<p>Kho ảnh duyệt trên VPS · {disk} &nbsp; / &nbsp; Kho thiết kế · {drive}</p>
<details><summary>Đối soát lượt chưa xác nhận ({len(data["reviews"])})</summary>
Không tự gửi lại job. <ul>{rows}</ul></details></html>"""
