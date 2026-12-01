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
VERSION = "CAM_TELEGRAM_CONTROL_BOT_V1"
HELP = """🤖 CAM Control Bot — chỉ đọc

/status — Tổng quan ảnh + video
/today — Sản lượng hôm nay
/video — Tiến độ video
/image — Tiến độ bộ 13 ảnh
/workers — Trạng thái 4 Muse + Extension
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
 max(occurred_at) FILTER(WHERE p->>'newVideoStorageVerified'='true') AS last_saved
 FROM e WHERE p->>'workerId' IN ('muse-01','muse-02','legacy') GROUP BY 1
"""
ACTIVE_VIDEO_SQL = """
SELECT c.details->>'museWorkerOwner' AS worker,c.listing_key AS listing,c.phase,c.lease_expires_at AS expiry
 FROM cam_muse_commands c WHERE c.tenant_id=:tenant AND c.status='claimed'
 AND c.phase IN ('create_video','review_artwork') AND c.lease_expires_at>now() ORDER BY 1 LIMIT 20
"""
ACTIVE_IMAGE_SQL = """
SELECT j.job_type,j.claimed_by AS worker,j.entity_id AS listing,j.attempt_count AS attempts,j.claimed_at,
 j.lease_expires_at AS expiry,j.payload_json->>'lastHeartbeatAt' AS heartbeat,
 (SELECT count(*) FROM etsy_spy_listing_images i WHERE i.tenant_id=j.tenant_id
 AND i.listing_key=j.entity_id AND i.pack_id=j.payload_json->>'packId') AS saved,
 EXISTS(SELECT 1 FROM etsy_spy_picked p WHERE p.tenant_id=j.tenant_id AND p.listing_key=j.entity_id) AS picked
 FROM processing_jobs j WHERE j.tenant_id=:tenant AND j.status='processing' AND NOT j.cancellation_requested
 AND j.job_type IN ('cam_muse_image_worker_driven','cam_muse_image_lite','etsy_design_extract')
 ORDER BY j.job_type,j.claimed_at LIMIT 50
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
                "active_image":rows(ACTIVE_IMAGE_SQL),"queue":rows(QUEUE_SQL)[0],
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
    return max(0,int((now-x).total_seconds())) if x and x.tzinfo else None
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
                e=events.get(w,{}); hb=age(now,e.get("heartbeat")); api=age(now,e.get("api"))
                job=next((x for x in s["active_video"] if x["worker"]==w),None)
                signal="🟢" if hb is not None and hb<=180 else "🟡" if api is not None and api<=180 else "⚪"
                lines.append(f"{signal} {label(w)}: "+(f"SP {listing(job['listing'])} ({'review' if job['phase']=='review_artwork' else 'claim'})" if job else "không có lease video")+
                             f" | HB {str(hb)+'s' if hb is not None else 'chưa rõ'}")
        if kind in ("status","workers","image"):
            for w in ("muse-image-01","muse-image-02"):
                job=next((x for x in s["active_image"] if x["worker"]==w and x["job_type"]=="cam_muse_image_worker_driven"),None)
                if job:
                    a=age(now,job["heartbeat"]); lease=age(job["expiry"],now) if job.get("expiry") else None
                    valid=job.get("expiry") and job["expiry"]>now
                    signal="🟢" if valid and a is not None and a<=180 else "🟡"
                    lines.append(f"{signal} {label(w)}: SP {listing(job['listing'])} | {n(job['saved'])}/13 | lần {n(job['attempts'])} | HB {str(a)+'s' if a is not None else 'chưa rõ'}")
                else:
                    lines.append(f"⚪ {label(w)}: không có lease Worker-Driven")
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
