"""CAM Telegram Control V1: strictly read-only production reporting.

Existing alert credentials are reused, never logged. A separate polling service
does not run in the API process. No job mutation or arbitrary user SQL.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import time
import unicodedata
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

LOG = logging.getLogger("cam.telegram.control")
ICT = ZoneInfo("Asia/Ho_Chi_Minh")
VERSION = "CAM_TELEGRAM_CONTROL_BOT_V2"
WORKER_FRESH_SECONDS = 180
IMAGE_STALL_SECONDS = 600
HELP = """🤖 CAM Control Bot — chỉ đọc

/status — Tổng quan ảnh + video
/today — Sản lượng hôm nay
/video — Tiến độ video
/image — Tiến độ bộ 13 ảnh
/workers — 4 Muse: tiến độ, lease, retry, cooldown + Extension
/errors — Cảnh báo và điểm nghẽn
/queue — Job và nguồn design
/extension — Image Extension
/source — Native Master
/server — Tình trạng VPS
/help — Menu

Bạn cũng có thể hỏi: “Tiến độ tạo ảnh và video hiện tại”, “Hôm nay tạo được bao nhiêu ảnh?”, “Các Muse đang kẹt ở đâu?”."""
KEYBOARD = {"keyboard":[["📊 Tổng quan","📅 Hôm nay"],["🎬 Video","🖼️ Image"],["🤖 Workers","⚠️ Lỗi hệ thống"],["📋 Queue","🔄 Làm mới"]], "resize_keyboard":True, "is_persistent":True}
COMMANDS = frozenset(("status","today","video","image","workers","errors","queue","extension","source","server","help"))
MAX_AGE = 300

def normalize(s):
    return " ".join("".join(c for c in unicodedata.normalize("NFD",s.casefold().replace("đ","d")) if unicodedata.category(c)!="Mn").split())

def intent(text, username=""):
    if not isinstance(text,str) or len(text)>400:
        return None
    s=normalize(text).strip()
    if s.startswith("/"):
        head=s.split()[0][1:]
        command,sep,mention=head.partition("@")
        if sep and mention.casefold()!=username.casefold():
            return None
        return "help" if command=="start" else command if command in COMMANDS else "help"
    if username:
        s=s.replace("@"+username.casefold(),"").strip()
    # Only a fixed intent catalogue, not a general agent or SQL interpreter.
    if any(x in s for x in ("reset","restart","xoa","delete","shutdown","sql","token","mat khau","password","secret","credential","chay lenh","kill","revoke","deploy")):
        return None
    if "hom nay" in s or "today" in s or "san luong" in s:
        return "today"
    if "extension" in s or "tach design" in s:
        return "extension"
    if any(x in s for x in ("native master","nguon design","nguon artwork","thieu nguon")):
        return "source"
    if any(x in s for x in ("loi","nghen","ket","blocker","hold","errors")):
        return "errors"
    if any(x in s for x in ("workers","worker","heartbeat","muse dang","muse co","cac muse","trang thai muse")):
        return "workers"
    if any(x in s for x in ("queue","hang doi","bao nhieu job","con job")):
        return "queue"
    if any(x in s for x in ("server","vps","disk","may chu","dung luong")):
        return "server"
    if ("video" in s and ("anh" in s or "image" in s)) or any(x in s for x in ("tong quan","lam moi","status","refresh")):
        return "status"
    if "video" in s:
        return "video"
    if "anh" in s or "image" in s or "13/13" in s:
        return "image"
    if "tien do" in s:
        return "status"
    if "help" in s or "menu" in s or "huong dan" in s:
        return "help"
    return None

class StopPolling(Exception): pass
class TelegramError(Exception):
    def __init__(self,status,delay=0):
        self.status=status
        self.delay=delay
        super().__init__(f"Telegram HTTP {status}")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}",token):
            raise StopPolling("invalid bot configuration")
        self.base="https://api.telegram.org/bot"+token+"/"
        self.opener=build_opener(ProxyHandler({}),NoRedirect())
    def call(self,method,body=None,timeout=10):
        if method not in {"getMe","getWebhookInfo","getChat","getChatMember","getUpdates","sendMessage"}:
            raise ValueError("unapproved Telegram method")
        req=Request(self.base+method,data=json.dumps(body or {}).encode(),
                    headers={"Content-Type":"application/json"},method="POST")
        try:
            with self.opener.open(req,timeout=timeout) as response:
                raw=response.read(524289)
                if len(raw)>524288:
                    raise TelegramError(502)
                value=json.loads(raw)
        except HTTPError as exc:
            delay=0
            try:
                delay=int(exc.headers.get("Retry-After","0"))
                detail=json.loads(exc.read(4096))
                delay=max(delay,int(detail.get("parameters",{}).get("retry_after",0)))
            except Exception:
                pass
            raise TelegramError(exc.code,delay) from None
        except TelegramError:
            raise
        except Exception:
            raise TelegramError(503) from None
        if not isinstance(value,dict) or value.get("ok") is not True:
            raise TelegramError(502)
        return value.get("result")

def authorized(message,chat_id,allowed_users,telegram):
    if not isinstance(message,dict) or message.get("sender_chat") is not None:
        return False
    chat=message.get("chat")
    user=message.get("from")
    if not isinstance(chat,dict) or not isinstance(user,dict) or user.get("is_bot") is not False:
        return False
    uid=user.get("id")
    if type(uid) is not int or chat.get("id")!=chat_id:
        return False
    if chat.get("type")=="private":
        return uid==chat_id and (not allowed_users or uid in allowed_users)
    if chat.get("type") not in ("group","supergroup"):
        return False
    if allowed_users:
        return uid in allowed_users
    # The existing configured alert destination is the sole group that may
    # receive reports. If no explicit operator IDs are set, verify admin
    # membership through Telegram; do not trust sender names/anonymous admins.
    try:
        member=telegram.call("getChatMember",{"chat_id":chat_id,"user_id":uid})
        return isinstance(member,dict) and member.get("status") in ("creator","administrator")
    except TelegramError:
        return False

# All SQL is authored here; no interpolation of chat text or user identifiers.
# Scope from server-side CAM_MUSE_TENANT_ID only.
VIDEO_SQL = """
WITH jobs AS (
 SELECT j.*, 'listing_'||listing_key||'/design_'||left(artwork_sha256,16)||'_front/video_ugc' AS folder
 FROM cam_muse_jobs j JOIN etsy_spy_picked p USING(tenant_id,listing_key) WHERE j.tenant_id=:tenant
), per_aspect AS (
 SELECT listing_key,r.ratio,output_receipts->'drive_uploads'->r.ratio AS item,folder
 FROM jobs CROSS JOIN (VALUES ('9:16'),('16:9')) r(ratio)
), verified AS (
 SELECT listing_key,ratio FROM per_aspect WHERE item->>'storageVerified'='true'
 AND item->>'storage_provider'='google_drive_managed' AND item->>'relativeFolder'=folder
 AND json_typeof(item->'drive_file_id')='string' AND json_typeof(item->'drive_folder_id')='string'
 AND item->>'sha256'~'^[a-f0-9]{64}$'
), per_job AS (
 SELECT listing_key,status,count(ratio) AS n FROM jobs LEFT JOIN verified USING(listing_key) GROUP BY 1,2
)
SELECT count(*) FILTER(WHERE n=2) AS both,count(*) FILTER(WHERE n=1) AS one,
 count(*) FILTER(WHERE n=0) AS none,coalesce(sum(n),0) AS total,
 count(*) FILTER(WHERE status='qa_hold') AS qa_hold,
 (SELECT count(*) FROM verified WHERE ratio='9:16') AS vertical,
 (SELECT count(*) FROM verified WHERE ratio='16:9') AS horizontal FROM per_job
"""
IMAGE_SQL = """
WITH g AS (
 SELECT i.* FROM etsy_spy_listing_images i JOIN etsy_spy_picked p USING(tenant_id,listing_key)
 WHERE i.tenant_id=:tenant
), packs AS (
 SELECT listing_key,pack_id,garment_code,placement,count(DISTINCT slot) AS n
 FROM g WHERE slot BETWEEN 1 AND 13 GROUP BY 1,2,3,4
)
SELECT (SELECT count(*) FROM g) AS total,
 (SELECT count(*) FROM g WHERE created_at>=:today) AS today,
 (SELECT count(DISTINCT listing_key) FROM g) AS with_images,
 count(DISTINCT listing_key) FILTER(WHERE n=13) AS complete,
 count(*) FILTER(WHERE n=13) AS complete_packs,
 count(DISTINCT listing_key) FILTER(WHERE n=13 AND garment_code='C1717') AS complete_c1717
 FROM packs
"""
SOURCE_SQL = """
WITH g AS (
 SELECT i.*, j.job_type, j.payload_json->'receipts'->i.slot::text AS receipt,
 CASE WHEN i.sms_color_metadata->>'color_source'='verified_muse_plan' OR i.source_job_id LIKE 'cam-image-%'
      OR j.job_type='cam_muse_image_lite' THEN 'muse'
      WHEN i.sms_color_metadata->>'color_source'='generation_plan' THEN 'extension'
      WHEN i.source_job_id~*'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' THEN 'unknown'
      ELSE 'extension' END AS source
 FROM etsy_spy_listing_images i JOIN etsy_spy_picked p USING(tenant_id,listing_key)
 LEFT JOIN processing_jobs j ON j.tenant_id=i.tenant_id AND j.entity_id=i.listing_key
 AND (j.id=i.source_job_id OR i.source_job_id='cam-image-wd-'||j.id)
 WHERE i.tenant_id=:tenant
), s AS (
 SELECT *, CASE WHEN source='muse' AND receipt->>'storageVerified'='true'
   AND receipt->>'workerId' IN ('muse-image-01','muse-image-02') THEN receipt->>'workerId' ELSE source END AS producer
 FROM g
)
SELECT producer,count(*) AS total,count(*) FILTER(WHERE created_at>=:today) AS today,
 max(created_at) AS last_saved FROM s GROUP BY 1
"""
EVENT_SQL = """
WITH e AS (
 SELECT l.event_type,l.occurred_at,l.received_at,l.payload_json AS p FROM application_logs l
 JOIN log_applications a ON a.id=l.application_id AND a.tenant_id=l.tenant_id
 WHERE l.tenant_id=:tenant AND a.slug='cam-muse-observability-v2'
 AND (l.occurred_at>=:today OR l.received_at>=now()-interval '30 minutes')
)
SELECT p->>'workerId' AS worker,
 count(*) FILTER(WHERE p->>'newVideoStorageVerified'='true' AND occurred_at>=:today) AS today,
 max(occurred_at) FILTER(WHERE event_type='WORKER_HEARTBEAT') AS heartbeat,
 max(received_at) FILTER(WHERE event_type='CAM_API_RESULT' AND p->>'httpStatus'='200' AND p->>'route'<>'worker_config') AS api,
 max(occurred_at) FILTER(WHERE p->>'newVideoStorageVerified'='true') AS last_saved,
 max(received_at) FILTER(WHERE event_type='CAM_API_RESULT' AND p->>'httpStatus'='200'
   AND p->>'route' IN ('video_poll','command_poll')) AS poll_at,
 (array_agg(p->>'videoCandidatesOffered' ORDER BY received_at DESC) FILTER(
   WHERE event_type='CAM_API_RESULT' AND p->>'httpStatus'='200'
     AND p->>'route' IN ('video_poll','command_poll')))[1] AS offered,
 (array_agg(p->>'videoDiscoveryAllowed' ORDER BY received_at DESC) FILTER(
   WHERE event_type='CAM_API_RESULT' AND p->>'httpStatus'='200'
     AND p->>'route' IN ('video_poll','command_poll')))[1] AS discovery
 FROM e WHERE p->>'workerId' IN ('muse-01','muse-02','legacy') GROUP BY 1
"""
ACTIVE_VIDEO_SQL = """
SELECT c.details->>'museWorkerOwner' AS worker,c.listing_key AS listing,c.phase,c.lease_expires_at AS expiry,
 c.attempts AS attempts
 FROM cam_muse_commands c WHERE c.tenant_id=:tenant AND c.status='claimed'
 AND c.phase IN ('create_video','review_artwork')
 ORDER BY (c.lease_expires_at>now()) DESC NULLS LAST,c.lease_expires_at DESC NULLS LAST LIMIT 20
"""
ACTIVE_IMAGE_SQL = """
SELECT j.job_type,j.claimed_by AS worker,j.entity_id AS listing,j.attempt_count AS attempts,j.claimed_at,
 j.status,j.next_attempt_at AS retry_at,j.last_error_code AS error_code,
 j.lease_expires_at AS expiry,j.payload_json->>'lastHeartbeatAt' AS heartbeat,
 j.payload_json->>'lastProgressAt' AS progress_at,j.payload_json->>'progress' AS phase,
 j.payload_json->'sharedImagePolicy'->>'revision' AS policy_revision,
 j.payload_json->'smsColorPlan'->>'mode' AS color_mode,
 (SELECT count(DISTINCT i.slot) FROM etsy_spy_listing_images i WHERE i.tenant_id=j.tenant_id
 AND i.listing_key=j.entity_id AND i.pack_id=j.payload_json->>'packId'
 AND (j.job_type<>'cam_muse_image_worker_driven' OR (
   i.source_job_id='cam-image-wd-'||j.id AND i.slot BETWEEN 1 AND 13
   AND i.design_sha256=j.payload_json->>'artworkSha256'
   AND i.source_sha256=j.payload_json->>'sourceSha256'
   AND i.output_sha256=j.payload_json->'receipts'->i.slot::text->>'imageSha256'
   AND j.payload_json->'receipts'->i.slot::text->>'storageVerified'='true'))) AS saved,
 EXISTS(SELECT 1 FROM etsy_spy_picked p WHERE p.tenant_id=j.tenant_id AND p.listing_key=j.entity_id) AS picked
 FROM processing_jobs j WHERE j.tenant_id=:tenant AND NOT j.cancellation_requested
 AND (j.status='processing' OR (j.job_type='cam_muse_image_worker_driven'
     AND j.status='retry' AND j.claimed_by IN ('muse-image-01','muse-image-02')))
 AND j.job_type IN ('cam_muse_image_worker_driven','cam_muse_image_lite','etsy_design_extract')
 ORDER BY j.job_type,(j.status='processing') DESC,j.claimed_at DESC NULLS LAST LIMIT 50
"""
# Account activity and completions, including jobs whose lease is now closed.
# Worker identity is fixed, never supplied by chat text.
IMAGE_WORKER_SQL = """
WITH w(worker) AS (VALUES ('muse-image-01'),('muse-image-02')),
 jobs AS (
 SELECT j.* FROM processing_jobs j WHERE j.tenant_id=:tenant
 AND j.job_type='cam_muse_image_worker_driven' AND j.entity_type='cam_muse_image'
 )
SELECT w.worker,
 (SELECT count(*) FROM jobs j WHERE j.claimed_by=w.worker AND j.status='completed'
   AND j.completed_at>=:today) AS today_packs,
 (SELECT max(j.completed_at) FROM jobs j WHERE j.claimed_by=w.worker AND j.status='completed') AS last_done,
 (SELECT max(j.payload_json->>'lastHeartbeatAt') FROM jobs j WHERE j.claimed_by=w.worker
   OR j.payload_json->>'lastOwner'=w.worker) AS heartbeat,
 (SELECT max(j.payload_json->>'lastProgressAt') FROM jobs j WHERE j.claimed_by=w.worker
   OR j.payload_json->>'lastOwner'=w.worker) AS progress_at,
 (SELECT max(j.payload_json->'poolCooldownUntil'->>w.worker) FROM jobs j) AS cooldown_until,
 (SELECT count(*) FROM jobs j WHERE j.claimed_by=w.worker AND j.status='failed'
   AND j.last_error_code IN ('provider_policy_refusal','integrity_check_failed','renderer_integrity_unclassified')) AS provider_holds,
 (SELECT array_agg(h.kind ORDER BY h.at DESC,h.id) FROM
   (SELECT j.id,j.payload_json->'poolHealth'->w.worker->>'kind' AS kind,
     j.payload_json->'poolHealth'->w.worker->>'at' AS at FROM jobs j
    WHERE j.payload_json->'poolHealth'->w.worker->>'at' IS NOT NULL
    ORDER BY at DESC,j.id LIMIT 2) h) AS health_kinds,
 (SELECT array_agg(h.at ORDER BY h.at DESC,h.id) FROM
   (SELECT j.id,j.payload_json->'poolHealth'->w.worker->>'at' AS at FROM jobs j
    WHERE j.payload_json->'poolHealth'->w.worker->>'at' IS NOT NULL
    ORDER BY at DESC,j.id LIMIT 2) h) AS health_times,
 (SELECT running FROM cam_image_flow_controls WHERE tenant_id=:tenant) AS flow_running
 FROM w
"""
QUEUE_SQL = """
SELECT count(*) FILTER(WHERE j.status IN ('pending','retry') AND j.next_attempt_at<=now() AND j.attempt_count<j.max_attempts) AS due,
 max(j.completed_at) FILTER(WHERE j.status='completed') AS last_done
 FROM processing_jobs j JOIN etsy_spy_picked p ON p.tenant_id=j.tenant_id AND p.listing_key=j.entity_id
 WHERE j.tenant_id=:tenant AND j.job_type='etsy_design_extract' AND NOT j.cancellation_requested
"""
SWEEP_SQL = """
SELECT l.received_at,l.payload_json->'readyVideoListings' AS ready,l.payload_json->'activeVideoListings' AS active,
 l.payload_json->'missingVideoSourceListings' AS missing_source,l.payload_json->'readyReviewListings' AS review
 FROM application_logs l JOIN log_applications a ON a.id=l.application_id AND a.tenant_id=l.tenant_id
 WHERE l.tenant_id=:tenant AND a.slug='cam-muse-observability-v2' AND l.event_type='CAM_RECOVERY_SWEEP'
 ORDER BY l.received_at DESC LIMIT 1
"""
ALERT_SQL = """
SELECT l.payload_json->'active' AS active FROM application_logs l
 JOIN log_applications a ON a.id=l.application_id AND a.tenant_id=l.tenant_id
 WHERE l.tenant_id=:tenant AND a.slug='cam-muse-observability-v2' AND l.event_type='CAM_WATCHDOG_STATE'
 ORDER BY l.received_at DESC LIMIT 1
"""

def snapshot(tenant):
    from sqlalchemy import text
    from app.core.database import engine
    if engine.dialect.name!="postgresql":
        raise RuntimeError("production PostgreSQL required")
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '4s'"))
        conn.execute(text("SET LOCAL lock_timeout = '1s'"))
        now=conn.scalar(text("SELECT now()"))
        params={"tenant":tenant,"today":now.astimezone(ICT).replace(hour=0,minute=0,second=0,microsecond=0)}
        def rows(sql):
            return [dict(r) for r in conn.execute(text(sql),params).mappings()]
        picked=conn.scalar(text("SELECT count(*) FROM etsy_spy_picked WHERE tenant_id=:tenant"),params)
        return {"now":now,"picked":picked,"video":rows(VIDEO_SQL)[0],"image":rows(IMAGE_SQL)[0],
                "sources":rows(SOURCE_SQL),"events":rows(EVENT_SQL),"active_video":rows(ACTIVE_VIDEO_SQL),
                "active_image":rows(ACTIVE_IMAGE_SQL),"image_workers":rows(IMAGE_WORKER_SQL),
                "video_cooldowns":video_cooldowns(now),"queue":rows(QUEUE_SQL)[0],
                "sweep":next(iter(rows(SWEEP_SQL)),{}),"alerts":next(iter(rows(ALERT_SQL)),{}).get("active") or {}}

def n(x):
    return int(x or 0)
def stamp(x):
    if isinstance(x,str):
        try: return datetime.fromisoformat(x.replace("Z","+00:00"))
        except ValueError: return None
    return x if isinstance(x,datetime) else None
def age(now,x):
    x=stamp(x)
    if not x or not x.tzinfo:return None
    seconds=int((now-x).total_seconds())
    return max(0,seconds) if seconds>=-30 else None
def clock(x):
    x=stamp(x)
    return x.astimezone(ICT).strftime("%H:%M:%S") if x and x.tzinfo else "chưa có"
def pct(num,den):
    return f"{100*num/den:.1f}%" if den else "0%"
def label(w):
    return {"muse-01":"Video 1","muse-02":"Video 2","muse-image-01":"Image 1",
            "muse-image-02":"Image 2","extension":"Extension","legacy":"Video legacy",
            "muse":"Muse khác","unknown":"Không rõ nguồn"}.get(w,"Worker")
def listing(x):
    return x if isinstance(x,str) and re.fullmatch(r"[0-9]{5,20}",x) else "—"
def bar(num,den):
    filled=min(10,max(0,int(10*num/den))) if den else 0
    return "█"*filled+"░"*(10-filled)

def video_cooldowns(now):
    """Read the actual API cooldown store; never create a second store."""
    from app.modules.muse_bridge.worker_failover import cooldown_status
    from app.modules.muse_bridge.worker_accounts import WorkerAccountConfigError
    env=dict(os.environ)
    api_root=env.get("CAM_TELEGRAM_VIDEO_API_STATE_DIRECTORY")
    if api_root:
        env["STATE_DIRECTORY"]=api_root
    elif not env.get("CAM_MUSE_COOLDOWN_STATE_DIR"):
        return {}
    result={}
    for worker in ("muse-01","muse-02"):
        try:
            result[worker]=cooldown_status(env,worker,now=now,read_only=True)
        except (WorkerAccountConfigError,OSError,ValueError):
            result[worker]={"unavailable":True}
    return result


def elapsed(seconds):
    if seconds is None:return "chưa rõ"
    if seconds<60:return f"{seconds}s"
    if seconds<3600:return f"{seconds//60}p"
    return f"{seconds//3600}h{seconds%3600//60:02d}p"


def deadline(x):
    x=stamp(x)
    return x.astimezone(ICT).strftime("%d/%m %H:%M:%S") if x and x.tzinfo else "chưa rõ"


def fresh(seconds):
    return seconds is not None and seconds<=WORKER_FRESH_SECONDS


def remaining(now,x):
    x=stamp(x)
    return int((x-now).total_seconds()) if x and x.tzinfo else None


def image_breaker(now,stats):
    kinds=stats.get("health_kinds") or []
    times=stats.get("health_times") or []
    if list(kinds)!=["zero_output_failure","zero_output_failure"] or len(times)!=2:
        return None
    recent=age(now,times[0]); older=age(now,times[1])
    if recent is not None and older is not None and older<=7200 and recent<600:
        return 600-recent
    return None


def video_worker_lines(s,w,events):
    now=s["now"]; e=events.get(w,{})
    hb=age(now,e.get("heartbeat")); api=age(now,e.get("api"))
    poll=age(now,e.get("poll_at")); online=fresh(hb) or fresh(api)
    jobs=[j for j in s["active_video"] if j.get("worker")==w]
    job=next((j for j in jobs if (remaining(now,j.get("expiry")) or 0)>0),None)
    expired=next((j for j in jobs if (remaining(now,j.get("expiry")) or 0)<=0),None)
    cooldown=s.get("video_cooldowns",{}).get(w,{})
    cd_known=bool(cooldown) and not cooldown.get("unavailable")
    cd=cooldown.get("cooldownActive") is True
    sweep=s.get("sweep") or {}
    sweep_fresh=age(now,sweep.get("received_at"))
    if job:
        phase="REVIEW" if job.get("phase")=="review_artwork" else "ĐANG XỬ LÝ VIDEO"
        state=("🟢 "+phase) if online else "🟠 CÓ LEASE, MẤT TÍN HIỆU"
    elif expired:
        state="🔴 LEASE HẾT HẠN — cần reconcile"
    elif cd:
        state="🟡 COOLDOWN"
    elif not online:
        state="⚪ CHƯA XÁC NHẬN ONLINE"
    elif fresh(poll) and e.get("discovery")=="false":
        state="🟡 ONLINE — CAM chưa cho discovery"
    elif fresh(poll) and e.get("offered")=="0":
        if sweep_fresh is not None and sweep_fresh<=300 and n(sweep.get("ready"))==0 and n(sweep.get("review"))==0:
            state="🟡 ONLINE — chưa có job đủ điều kiện"
        else:
            state="🟡 ONLINE — lượt poll không có việc"
    else:
        state="🟢 ONLINE — chờ claim"
    lines=[f"{label(w)}: {state}"]
    shown=job or expired
    if shown:
        lines.append(f"  SP {listing(shown.get('listing'))} | lần {n(shown.get('attempts'))} | lease {deadline(shown.get('expiry'))}")
    signal=f"  HB {elapsed(hb)} | poll {elapsed(poll)}"
    offered=e.get("offered")
    if fresh(poll) and isinstance(offered,str) and re.fullmatch(r"[0-9]{1,6}",offered):
        signal+=f" | CAM cấp {offered}"
    lines.append(signal)
    if cd:
        lines.append(f"  Cooldown đến {deadline(cooldown.get('cooldownUntilUtc'))}")
    elif not cd_known:
        lines.append("  Cooldown: chưa xác minh")
    lines.append(f"  Hôm nay +{n(e.get('today'))} video (event) | lưu cuối {clock(e.get('last_saved'))}")
    return lines


def image_worker_lines(s,w,sources,stats_by_worker):
    now=s["now"]; stats=stats_by_worker.get(w,{}); src=sources.get(w,{})
    jobs=[j for j in s["active_image"] if j.get("worker")==w
          and j.get("job_type")=="cam_muse_image_worker_driven"]
    active=next((j for j in jobs if j.get("status","processing")=="processing"),None)
    deferred=[j for j in jobs if j.get("status")=="retry"]
    job=active or (deferred[0] if deferred else None)
    hb=age(now,active.get("heartbeat") if active else stats.get("heartbeat"))
    prog=age(now,active.get("progress_at") if active else stats.get("progress_at"))
    cd_left=remaining(now,stats.get("cooldown_until"))
    cd=cd_left is not None and cd_left>0
    breaker=image_breaker(now,stats) if os.getenv("CAM_MUSE_IMAGE_AUTONOMOUS_POOL_ENABLED","true").strip().lower()=="true" else None
    if active:
        lease=remaining(now,active.get("expiry"))
        if lease is None or lease<=0:
            state="🔴 LEASE HẾT HẠN — cần reconcile"
        elif prog is not None and prog>=IMAGE_STALL_SECONDS:
            state="🔴 KHÔNG TIẾN TRIỂN — cần kiểm tra"
        elif not fresh(hb):
            state="🟠 CÓ LEASE, HB cũ/chưa rõ"
        else:
            state="🟢 ĐANG XỬ LÝ"
    elif cd:
        state="🟡 COOLDOWN"
    elif breaker is not None:
        state="🟡 RECOVERING — circuit"
    elif stats.get("flow_running") is False:
        state="🟡 CAM đã dừng cấp ảnh"
    elif deferred:
        retry_left=remaining(now,deferred[0].get("retry_at"))
        if retry_left is None:
            state="🟠 DEFERRED — chưa rõ hạn retry"
        elif retry_left<=0:
            state="🟠 RETRY ĐẾN HẠN — chờ reconcile/resume"
        else:
            state="🟡 DEFERRED — chờ retry"
    else:
        state="⚪ CHƯA CÓ LEASE — chưa rõ runner idle/online"
    lines=[f"{label(w)}: {state}"]
    if job:
        line=f"  SP {listing(job.get('listing'))} | {n(job.get('saved'))}/13 | lần {n(job.get('attempts'))}/5"
        if job.get("status")=="retry":line+=f" | retry {deadline(job.get('retry_at'))}"
        else:line+=f" | lease {deadline(job.get('expiry'))}"
        lines.append(line)
        error=job.get("error_code")
        if isinstance(error,str) and re.fullmatch(r"[a-z0-9_]{1,80}",error):
            lines.append(f"  Lỗi: {error}")
    lines.append(f"  HB {elapsed(hb)} | tiến triển {elapsed(prog)} trước")
    if active and deferred:
        retry=deferred[0]
        lines.append(f"  Deferred: {listing(retry.get('listing'))} ({n(retry.get('saved'))}/13), {len(deferred)} pack")
    if cd:
        lines.append(f"  Cooldown đến {deadline(stats.get('cooldown_until'))}")
    elif breaker is not None:
        lines.append(f"  Circuit còn {elapsed(breaker)}")
    if n(stats.get("provider_holds")):
        lines.append(f"  Provider HOLD: {n(stats.get('provider_holds'))} pack")
    lines.append(f"  Hôm nay {n(stats.get('today_packs'))} bộ hoàn thành | +{n(src.get('today'))} ảnh lưu | xong cuối {clock(stats.get('last_done'))}")
    return lines


def format_report(s,kind):
    now=s["now"]; picked=n(s["picked"]); v=s["video"]; i=s["image"]; q=s["queue"]; sweep=s["sweep"]
    both=n(v["both"]); one=n(v["one"]); total=n(v["total"]); complete=n(i["complete"])
    events={x["worker"]:x for x in s["events"]}; sources={x["producer"]:x for x in s["sources"]}
    daily=sum(n(x["today"]) for x in events.values())
    lines=["📊 CAM PRODUCTION — "+now.astimezone(ICT).strftime("%d/%m/%Y %H:%M:%S ICT")]
    if kind in ("status","video","today"):
        lines += ["",f"🎬 VIDEO {pct(both,picked)}  {bar(both,picked)}",
                  f"Đủ 2 tỷ lệ: {both}/{picked} SP | Có 1: {one} | Chưa có: {max(0,picked-both-one)}",
                  f"9:16: {n(v['vertical'])}/{picked} | 16:9: {n(v['horizontal'])}/{picked}",
                  f"Đã lưu: {total} | Thiếu: {max(0,picked*2-total)} video",
                  f"Hôm nay: +{daily} video (telemetry; có thể thiếu event)"]
        for w in ("muse-01","muse-02","legacy"):
            if w=="legacy" and w not in events: continue
            e=events.get(w,{})
            lines.append(f"• {label(w)}: +{n(e.get('today'))} | lưu cuối {clock(e.get('last_saved'))}")
    if kind in ("status","image","today"):
        lines += ["",f"🖼️ IMAGE {pct(complete,picked)}  {bar(complete,picked)}",
                  f"Đủ 13/13: {complete}/{picked} SP | Có ảnh chưa đủ: {max(0,n(i['with_images'])-complete)} | Chưa ảnh: {max(0,picked-n(i['with_images']))}",
                  f"Đã lưu: {n(i['total'])} ảnh | Hôm nay: +{n(i['today'])}",
                  f"Đủ bộ C1717: {n(i['complete_c1717'])} SP"]
        for w in ("extension","muse-image-01","muse-image-02","muse","unknown"):
            if w not in sources and w in ("muse","unknown"): continue
            e=sources.get(w,{})
            lines.append(f"• {label(w)}: {n(e.get('total'))} ảnh | +{n(e.get('today'))} hôm nay")
    if kind in ("status","workers","video","image","extension"):
        lines+=["","🤖 WORKERS"]
        if kind in ("status","workers","video"):
            for w in ("muse-01","muse-02"):
                lines.extend(video_worker_lines(s,w,events))
        if kind in ("status","workers","image"):
            stats_by_worker={x["worker"]:x for x in s.get("image_workers",[])}
            for w in ("muse-image-01","muse-image-02"):
                lines.extend(image_worker_lines(s,w,sources,stats_by_worker))
        if kind in ("status","workers","image","extension"):
            ext=[x for x in s["active_image"] if x["job_type"]=="etsy_design_extract"]
            for x in ext[:3]:
                secs=age(now,x["claimed_at"])
                lines.append(f"{'🟡' if secs is None or secs>=600 else '🟢'} Extension: SP {listing(x['listing'])} | giữ job {secs//60 if secs is not None else '?'} phút"+(" (ngoài Picked)" if not x["picked"] else ""))
            if not ext: lines.append("⚪ Extension: không có lease tách design quan sát được")
            lines.append(f"Extraction Picked chờ: {n(q['due'])} | lần hoàn tất cuối {clock(q['last_done'])}")
    if kind in ("status","video","errors","queue","source"):
        lines+=["","⚠️ HÀNG ĐỢI / NGUỒN"]
        lines.append(f"Video còn thiếu: {max(0,picked-both)} SP | QA HOLD: {n(v['qa_hold'])}")
        if sweep:
            lines.append(f"Quét CAM {clock(sweep['received_at'])}: sẵn sàng {n(sweep['ready'])}, active {n(sweep['active'])}, review {n(sweep['review'])}")
            lines.append(f"Nguồn video thiếu/lỗi thời: {n(sweep['missing_source'])} SP")
        else: lines.append("Chưa có snapshot queue recovery.")
        lines.append(f"Tách design Picked đang chờ: {n(q['due'])}")
    if kind=="errors":
        from app.modules.muse_bridge.telegram_text import short
        entries=s["alerts"]
        if isinstance(entries,dict):
            lines+=["","Cảnh báo watchdog đang mở: "+str(len(entries))]
            for key,entry in list(sorted(entries.items()))[:8]:
                if isinstance(entry,dict):
                    lines.append("• "+short(key,entry))
    if kind=="server":
        disk=shutil.disk_usage(".")
        lines+=["","🖥️ VPS",f"DB read-only: OK | Tổng Picked: {picked}",
                f"Disk trống: {disk.free/1024**3:.1f} GiB / {disk.total/1024**3:.1f} GiB",
                f"Load 1/5/15 phút: {' / '.join(f'{x:.2f}' for x in os.getloadavg())}"]
    return "\n".join(lines)[:3900]

def cursor_read(path):
    try:
        s=path.read_text().strip()
        return int(s) if s.isdigit() else 0
    except FileNotFoundError:
        return 0
def cursor_write(path,offset):
    tmp=path.with_suffix(".tmp")
    with tmp.open("w") as f:
        f.write(str(offset)); f.flush(); os.fsync(f.fileno())
    os.replace(tmp,path)

def main():
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(message)s")
    if os.getenv("CAM_MUSE_TELEGRAM_ENABLED","false").strip().lower()!="true":
        raise StopPolling("existing alerts not enabled")
    tenant=os.getenv("CAM_MUSE_TENANT_ID","").strip()
    raw_chat=os.getenv("CAM_MUSE_TELEGRAM_CHAT_ID","").strip()
    raw_users=os.getenv("CAM_TELEGRAM_CONTROL_ALLOWED_USER_IDS","").strip()
    if not tenant or not re.fullmatch(r"-?[0-9]{3,24}",raw_chat):
        raise StopPolling("missing tenant or chat")
    if raw_users and not re.fullmatch(r"[0-9]+(?:\s*,\s*[0-9]+)*",raw_users):
        raise StopPolling("invalid operator allowlist")
    chat_id=int(raw_chat); allowed_users={int(x) for x in raw_users.split(",")} if raw_users else set()
    tg=Telegram(os.getenv("CAM_MUSE_TELEGRAM_BOT_TOKEN",""))
    me=tg.call("getMe")
    username=me.get("username","") if isinstance(me,dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9_]{5,64}",username):
        raise StopPolling("invalid bot identity")
    webhook=tg.call("getWebhookInfo")
    if not isinstance(webhook,dict) or webhook.get("url"):
        raise StopPolling("webhook present; never replace it")
    chat=tg.call("getChat",{"chat_id":chat_id})
    chat_type=chat.get("type") if isinstance(chat,dict) else None
    if chat_type not in ("private","group","supergroup"):
        raise StopPolling("configured chat unsupported")
    # Verify live DB read and report rendering before consuming updates.
    data=snapshot(tenant)
    format_report(data,"status")
    LOG.info("%s READY bot=@%s chat_type=%s webhook=none db_read_only=ok picked=%s",
             VERSION,username,chat_type,data["picked"])
    if "--probe" in sys.argv:
        return
    state=Path(os.environ.get("STATE_DIRECTORY","/var/lib/cam-telegram-control"))
    with (state/"poll.lock").open("a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise StopPolling("another local poller active") from None
        offset=cursor_read(state/"offset")
        last_report=0.0; backoff=2
        while True:
            try:
                req={"timeout":25,"limit":20,"allowed_updates":["message"]}
                if offset: req["offset"]=offset
                updates=tg.call("getUpdates",req,timeout=35)
                if not isinstance(updates,list): raise TelegramError(502)
                backoff=2
                for update in updates:
                    if not isinstance(update,dict) or type(update.get("update_id")) is not int: continue
                    uid=update["update_id"]
                    if uid<offset: continue
                    msg=update.get("message",{})
                    date=msg.get("date") if isinstance(msg,dict) else None
                    # At-most-once requests; operator can repeat after a crash.
                    offset=uid+1;cursor_write(state/"offset",offset)
                    if type(date) is not int or abs(time.time()-date)>MAX_AGE: continue
                    if not authorized(msg,chat_id,allowed_users,tg): continue
                    kind=intent(msg.get("text"),username)
                    if kind is None: continue
                    if time.monotonic()-last_report<2: continue
                    last_report=time.monotonic()
                    try:
                        message=HELP if kind=="help" else format_report(snapshot(tenant),kind)
                    except Exception:
                        LOG.warning("report failed kind=%s (details suppressed)",kind)
                        message="⚠️ CAM chưa đọc được dữ liệu hiện tại. Vui lòng hỏi lại."
                    tg.call("sendMessage",{"chat_id":chat_id,"text":message,
                            "disable_web_page_preview":True,"reply_markup":KEYBOARD})
                    LOG.info("report delivered kind=%s",kind)
            except TelegramError as exc:
                if exc.status in (401,403,409):
                    raise StopPolling("Telegram authentication or poller conflict; stopped safely") from None
                LOG.warning("Telegram temporarily unavailable HTTP %s",exc.status)
                time.sleep(min(300,max(backoff,exc.delay)));backoff=min(60,backoff*2)

if __name__=="__main__":
    try: main()
    except StopPolling as exc:
        LOG.error("%s",exc);sys.exit(78)
    except TelegramError as exc:
        LOG.error("Telegram startup HTTP %s",exc.status)
        sys.exit(78 if exc.status in (401,403,409) else 1)
    except Exception:
        LOG.error("Control startup failed (details suppressed)")
        sys.exit(1)
