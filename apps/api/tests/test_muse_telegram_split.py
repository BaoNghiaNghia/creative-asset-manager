from datetime import datetime,timezone,timedelta
from app.modules.muse_bridge import alerting as a, video_lease_watch as v, telegram_text as msg

NOW=datetime(2026,12,1,3,35,tzinfo=timezone.utc)
IMAGE="image-qa:muse-image-01"
VIDEO="muse-02:signal"


def test_independent_lanes_dedupe_recovery_and_retry():
    state={"active":{IMAGE:{"severity":"warning","message":"muse-image-01: 2 recent zero-receipt pack failures."},
                     VIDEO:{"severity":"error","message":"muse-02 has no recent runner signal."}}}
    i=a.reserve_delivery(state,NOW,True,"image")
    r=a.reserve_delivery(state,NOW,True,"video")
    assert "MUSE IMAGE" in i["message"] and "2 job" in i["message"]
    assert "MUSE VIDEO" in r["message"] and "Video 2" in r["message"]
    assert "MUSE VIDEO" not in i["message"] and "Image 1" not in r["message"]
    assert a.finish_delivery(state,i,NOW,False)
    assert a.finish_delivery(state,r,NOW,True)
    state["active"].pop(VIDEO)
    t=NOW+timedelta(minutes=6)
    recovered=a.reserve_delivery(state,t,True,"video")
    assert recovered["message"].startswith("✅ MUSE VIDEO")
    assert a.finish_delivery(state,recovered,t,True)
    assert a.reserve_delivery(state,t+timedelta(hours=5),True,"video") is None


def test_legacy_migration_refreshes_only_active_lane():
    state={"active":{IMAGE:{"severity":"warning","message":"muse-image-01: 2 recent zero-receipt pack failures."}},
           "delivery":{"status":"sent","sentIds":[IMAGE],"sentFingerprint":"old"}}
    r=a.reserve_delivery(state,NOW,True,"image")
    assert r and "MUSE IMAGE" in r["message"]
    assert a.reserve_delivery(state,NOW,True,"video") is None
    assert a.finish_delivery(state,r,NOW,True)
    assert a.reserve_delivery(state,NOW+timedelta(minutes=6),True,"image") is None
    assert a.reserve_delivery(state,NOW+timedelta(hours=4),True,"image") is not None


def test_video_stall_requires_continuous_observed_claim_and_new_storage():
    row={"key":"command:fixture-job","generation":"1:1","worker":"muse-01",
         "listing":"1234567890","saved":[]}
    state,alerts=v.evaluate({},[row],NOW)
    assert alerts==[]
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=31))
    assert len(alerts)==1 and alerts[0]["severity"]=="warning"
    assert alerts[0]["id"].startswith("video-lease:")
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=61))
    assert alerts[0]["severity"]=="error"
    row["saved"]=["9:16:"+"a"*64]
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=62))
    assert alerts==[]
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=93))
    assert alerts and "1/2" in alerts[0]["telegram"]
    # Removal and repeat of the same identity do not reset progress.
    row["saved"]=[]
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=94))
    row["saved"]=["9:16:"+"a"*64]
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=95))
    assert alerts
    row["generation"]="2:2"
    state,alerts=v.evaluate(state,[row],NOW+timedelta(minutes=96))
    assert alerts==[]
    state,alerts=v.evaluate(state,[],NOW+timedelta(minutes=97))
    assert state=={} and alerts==[]


def test_video_reminder_separate_from_image_reminder():
    state={"active":{VIDEO:{"severity":"error","message":"muse-02 has no recent runner signal."}}}
    r=a.reserve_delivery(state,NOW,True,"video")
    assert a.finish_delivery(state,r,NOW,True)
    assert a.reserve_delivery(state,NOW+timedelta(hours=3),True,"video") is None
    assert a.reserve_delivery(state,NOW+timedelta(hours=4),True,"video") is not None


def test_shared_bot_respects_provider_retry_after():
    state={"active":{IMAGE:{"severity":"warning","message":"image fault"},
                     VIDEO:{"severity":"error","message":"video fault"}}}
    r=a.reserve_delivery(state,NOW,True,"image")
    assert a.finish_delivery(state,r,NOW,False,1800)
    assert a.reserve_delivery(state,NOW+timedelta(seconds=1799),True,"video") is None
    assert a.reserve_delivery(state,NOW+timedelta(seconds=1800),True,"video") is not None


def test_image_source_message_is_short_and_does_not_include_uuid():
    id="image-extract:123e4567-e89b-12d3-a456-426614174000"
    value={"severity":"error","message":"Image Extension listing 1109603810: no observed progress for 2419 min; heartbeat is not completion."}
    message=msg.render("image",{id:value},[])
    assert message=="🚨 MUSE IMAGE\n• Extension | SP 1109603810: kẹt 2419 phút."
    assert id not in message