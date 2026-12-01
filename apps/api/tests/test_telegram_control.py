from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
import pytest

from app.operations import telegram_control as bot

@pytest.mark.parametrize("text,expected",[
    ("Tiến độ tạo ảnh và video hiện tại","status"),
    ("Tổng quan","status"),("🔄 Làm mới","status"),
    ("Hôm nay tạo được bao nhiêu ảnh?","today"),
    ("Còn bao nhiêu sản phẩm thiếu video?","video"),
    ("Bao nhiêu SP đủ 13 ảnh?","image"),
    ("Các Muse đang chạy không?","workers"),
    ("Đang kẹt ở đâu?","errors"),
    ("Còn bao nhiêu job?","queue"),
    ("Kiểm tra Image Extension","extension"),
    ("Kiểm tra nguồn Native Master","source"),
    ("Tình trạng VPS","server"),
    ("/start","help"),("/status@CamBot","status"),
    ("/status@OtherBot",None),("reset lease",None),
    ("xóa job",None),("SQL select *",None),
    ("token bot là gì",None),("chạy lệnh restart",None),
])
def test_intent(text,expected):
    assert bot.intent(text,"CamBot")==expected

def msg(chat_id=1234,user_id=1234,chat_type="private",is_bot=False,**kw):
    return {"chat":{"id":chat_id,"type":chat_type},"from":{"id":user_id,"is_bot":is_bot},**kw}

def test_private_chat_fails_closed():
    tg=Mock()
    assert bot.authorized(msg(),1234,set(),tg)
    assert not bot.authorized(msg(user_id=99),1234,set(),tg)
    assert not bot.authorized(msg(chat_id=99),1234,set(),tg)
    assert not bot.authorized(msg(is_bot=True),1234,set(),tg)
    assert not bot.authorized(msg(sender_chat={"id":1234}),1234,set(),tg)
    assert not bot.authorized(msg(),1234,{99},tg)
    tg.call.assert_not_called()

def test_group_admin_or_explicit_allowlist():
    tg=Mock()
    m=msg(chat_id=-1234,user_id=99,chat_type="supergroup")
    tg.call.return_value={"status":"member"}
    assert not bot.authorized(m,-1234,set(),tg)
    tg.call.return_value={"status":"administrator"}
    assert bot.authorized(m,-1234,set(),tg)
    tg.call.side_effect=bot.TelegramError(403)
    assert not bot.authorized(m,-1234,set(),tg)
    assert bot.authorized(m,-1234,{99},tg)
    assert not bot.authorized(m,-1234,{77},tg)
    assert not bot.authorized(m,-7777,{99},tg)
    assert not bot.authorized(msg(chat_id=-1234,chat_type="channel"),-1234,{1234},tg)

def test_cursor(tmp_path):
    p=tmp_path/"offset"
    assert bot.cursor_read(p)==0
    bot.cursor_write(p,123456)
    assert bot.cursor_read(p)==123456
    assert not p.with_suffix(".tmp").exists()

def fixture():
    now=datetime(2026,12,1,5,30,tzinfo=timezone.utc)
    return {"now":now,"picked":361,
       "video":{"both":280,"one":12,"none":69,"total":572,"vertical":292,"horizontal":280,"qa_hold":46},
       "image":{"complete":30,"complete_packs":30,"complete_c1717":30,"with_images":295,"total":1324,"today":188},
       "sources":[{"producer":"extension","total":934,"today":0},{"producer":"muse-image-02","total":383,"today":188},{"producer":"muse-image-01","total":7,"today":0}],
       "events":[{"worker":"muse-01","today":6,"heartbeat":now,"last_saved":now},{"worker":"muse-02","today":2,"heartbeat":now}],
       "active_video":[{"worker":"muse-02","listing":"4597397737","phase":"create_video"}],
       "active_image":[{"worker":"muse-image-02","job_type":"cam_muse_image_worker_driven","listing":"1595331508","saved":2,"attempts":1,"heartbeat":now.isoformat(),"expiry":now},
          {"worker":"ext","job_type":"etsy_design_extract","listing":"1109603810","claimed_at":now,"picked":False}],
       "queue":{"due":19,"last_done":now},
       "sweep":{"received_at":now,"ready":1,"active":1,"review":1,"missing_source":40},"alerts":{}}

def test_status_counts_and_safe_formatting():
    s=bot.format_report(fixture(),"status")
    for fragment in ("280/361","572","150 video","+8 video","30/361","1324","+188","4597397737","2/13","40 SP","ngoài Picked","12:30:00 ICT"):
        assert fragment in s
    assert len(s)<4096

@pytest.mark.parametrize("kind",sorted(bot.COMMANDS-{"help","errors"}))
def test_reports(kind):
    assert bot.format_report(fixture(),kind).startswith("📊 CAM PRODUCTION")

def test_worker_report_separates_expired_retry_and_idle():
    f=fixture(); now=f["now"]
    f["active_video"]=[]
    f["events"]=[{"worker":w,"today":2,"heartbeat":now,"poll_at":now,
                  "offered":"0","discovery":"true"} for w in ("muse-01","muse-02")]
    f["sweep"]={**f["sweep"],"ready":0,"review":0,"active":0}
    f["video_cooldowns"]={"muse-01":{"cooldownActive":False},
                            "muse-02":{"cooldownActive":False}}
    f["active_image"]=[
        {"worker":"muse-image-01","job_type":"cam_muse_image_worker_driven",
         "listing":"1205022044","status":"processing","attempts":4,"saved":0,
         "expiry":now-timedelta(hours=3),"heartbeat":None,"progress_at":None},
        {"worker":"muse-image-02","job_type":"cam_muse_image_worker_driven",
         "listing":"1646409023","status":"retry","attempts":2,"saved":3,
         "retry_at":now-timedelta(minutes=2),"error_code":"worker_retry"}]
    f["image_workers"]=[{"worker":"muse-image-01","today_packs":0,"flow_running":True},
                       {"worker":"muse-image-02","today_packs":22,"last_done":now,
                        "flow_running":True,"heartbeat":now}]
    report=bot.format_report(f,"workers")
    assert report.count("ONLINE — chưa có job đủ điều kiện")==2
    assert "Image 1: 🔴 LEASE HẾT HẠN" in report
    assert "1205022044 | 0/13 | lần 4/5" in report
    assert "Image 2: 🟠 RETRY ĐẾN HẠN" in report
    assert "1646409023 | 3/13 | lần 2/5" in report
    assert "Hôm nay 22 bộ hoàn thành" in report
    assert "Lỗi: worker_retry" in report

def test_worker_report_cooldown_and_stall():
    f=fixture();now=f["now"]; f["active_video"]=[]
    f["video_cooldowns"]={"muse-01":{"cooldownActive":True,
                                   "cooldownUntilUtc":now+timedelta(days=1)},
                          "muse-02":{"unavailable":True}}
    f["active_image"]=[{"worker":"muse-image-01","job_type":"cam_muse_image_worker_driven",
                        "listing":"1205022044","status":"processing","saved":2,"attempts":1,
                        "expiry":now+timedelta(minutes=20),"heartbeat":now,
                        "progress_at":now-timedelta(minutes=12)}]
    f["image_workers"]=[{"worker":"muse-image-02","cooldown_until":(now+timedelta(hours=1)).isoformat()}]
    s=bot.format_report(f,"workers")
    assert "Video 1: 🟡 COOLDOWN" in s and "Cooldown đến 02/12" in s
    assert "Cooldown: chưa xác minh" in s
    assert "Image 1: 🔴 KHÔNG TIẾN TRIỂN" in s
    assert "Image 2: 🟡 COOLDOWN" in s

def test_fresh_old_job_does_not_make_new_lease_online():
    f=fixture(); now=f["now"]
    f["active_image"]=[{"worker":"muse-image-01","job_type":"cam_muse_image_worker_driven",
                        "listing":"1205022044","status":"processing","saved":0,"attempts":1,
                        "expiry":now+timedelta(minutes=20),"heartbeat":None,"progress_at":now}]
    f["image_workers"]=[{"worker":"muse-image-01","heartbeat":now},
                       {"worker":"muse-image-02","heartbeat":now}]
    s=bot.format_report(f,"workers")
    assert "Image 1: 🟠 CÓ LEASE, HB cũ/chưa rõ" in s
    assert "Image 2: ⚪ CHƯA CÓ LEASE" in s

def test_future_heartbeat_is_not_fresh():
    now=fixture()["now"]
    assert bot.age(now,now+timedelta(hours=1)) is None

def test_empty_catalogue():
    f=fixture();f["picked"]=0
    f["video"]={k:0 for k in f["video"]}
    f["image"]={k:0 for k in f["image"]}
    assert "0/0" in bot.format_report(f,"status")
