"""Offline. No real provider, wallet, Drive, CAM tenant or render."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch, AsyncMock

import pytest
from fastapi import HTTPException

from app.operations import jenca_auto as auto, jenca_batch as batch, jenca_portrait as op
from app.modules.muse_bridge import jenca_mcp as mcp
from tests import test_jenca_portrait as regular


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    return tmp_path


def client(credits, cost=480):
    api = mcp.Jenca("fixture")
    api.connect = Mock()
    api.quote = Mock(return_value=({}, cost))
    api.balance = Mock(return_value=credits)
    return api


def test_before_prepare_no_upload_or_debit(state):
    api = client(479)
    api._http = Mock()
    with pytest.raises(mcp.PreflightHold) as caught:
        api.prepare(op.v.MODEL, op.RATIO, 480, b"image", "image/png", "x")
    assert caught.value.reason == "waiting_for_credit"
    api._http.assert_not_called()
    api.balance.return_value = 480
    assert api.funded_quote(op.v.MODEL, op.RATIO, None)[1] == 480
    api.quote.return_value = {}, 520
    api.balance.return_value = 900
    with pytest.raises(mcp.PreflightHold) as caught:
        api.funded_quote(op.v.MODEL, op.RATIO, 480)
    assert caught.value.reason == "price_above_cap"
    assert api.funded_quote(op.v.MODEL, op.RATIO, None)[1] == 520
    with pytest.raises(mcp.Refusal):
        api.prepare(op.v.MODEL, op.RATIO, None, b"image", "image/png", "x")


@pytest.mark.parametrize("code,reason,wait", [(402, "waiting_for_credit", 600),
                          (401, "authentication_failed", 900), (429, "provider_rate_limit", 740)])
def test_status_and_retry_after(state, code, reason, wait):
    api = client(0)
    api.connect.side_effect = mcp.Rejected(status=code, delay=740 if code == 429 else 30)
    with pytest.raises(mcp.PreflightHold) as caught:
        api.funded_quote(op.v.MODEL, op.RATIO, None)
    with patch.object(batch.time, "time", return_value=5000):
        batch.defer_start("12345", caught.value)
        assert batch.delay() == wait
    data = batch.previous()
    assert data["state"] == reason and data["nextCheck"] == 5000 + wait
    assert "balance" not in data and "wallet" not in data


def test_wait_survives_restart_and_checks_at_ten_minutes(state):
    job = SimpleNamespace(listing_key="1234567890")
    error = mcp.PreflightHold("waiting_for_credit", cost=480)
    with patch.object(batch, "_start", new_callable=AsyncMock, side_effect=[error, error, None]) as run:
        for now, calls in [(1000, 1), (1599, 1), (1600, 2), (2199, 2), (2200, 3)]:
            with patch.object(batch.time, "time", return_value=now):
                asyncio.run(batch.start(None, "tenant", None, job, automatic=True))
                assert run.await_count == calls
                if now == 1599:
                    assert batch.delay() == 1
    assert batch.remaining({"state": "poll", "at": 0, "nextCheck": 9999}, 5) == 0


def permit():
    return dict(tenant="tenant", enabled=True, campaign=auto.CAMPAIGN, model=op.v.MODEL,
        scope="all_eligible_front_c1717", motion=auto.MOTION, budget="available_wallet",
        creditCheckSeconds=600, pilotRequired=True, delivery="private_drive_review", recharge=False)


def test_explicit_amendment_required(state):
    file = batch.folder().joinpath(auto.APPROVAL)
    with pytest.raises(FileNotFoundError):
        auto.grant("tenant")
    batch.control.write_private(file, permit())
    assert auto.grant("tenant")["pilotRequired"]
    for key, value in (("tenant", "other"), ("enabled", False), ("model", "x"), ("motion", "old"),
                       ("recharge", True), ("delivery", "public"), ("pilotRequired", False),
                       ("creditCheckSeconds", 60), ("budget", "unknown")):
        batch.control.write_private(file, dict(permit(), **{key: value}))
        with pytest.raises(HTTPException):
            auto.grant("tenant")


def test_prompt_anchors_ink_keeps_listing_data_private():
    job = SimpleNamespace(title="PRIVATE tshirt", keyword="PRIVATE", listing_key="12345", artwork_sha256="h")
    p = auto.plan(job, "outdoors")
    assert "PRIVATE" not in p["prompt"] and "PRIVATE" not in p["referenceImagePrompt"]
    assert "phone" in p["prompt"] and auto.PAYOFF in p["prompt"] and auto.ACTION in p["prompt"]
    assert "HARD CUT" not in p["prompt"] and not p["plannedCutsSeconds"]


def proof():
    return dict(campaign=auto.CAMPAIGN, direction=dict(motion=auto.MOTION), state="operator_review",
        id="543", model=op.v.MODEL, sha256="d", main="a", listing="12345",
        visual=dict(issues=[], samples=90, sha256="d", main="a"),
        reviewDrive=dict(storageVerified=True, drive_file_id="file", sha256="d", qaStatus="pending_review"))


def test_never_advance_on_unverified_drive_but_ignore_visual_issues(state):
    p = proof()
    assert auto.verified(p)
    for allowed_change in (
        {"visual": {}},
        {"visual": dict(p["visual"], issues=["design"])},
        {"visual": dict(p["visual"], issues=["silent", "adult", "solo"])},
        {"visual": dict(p["visual"], samples=89)},
    ):
        assert auto.verified(dict(p, **allowed_change))
        assert auto.rollout_ready(dict(p, **allowed_change))
    for change in (
        {"main": "wrong"},
        {"sha256": "wrong"},
        {"reviewDrive": {}},
        {"state": "operator_accepted"},
        {"direction": {"motion": batch.single.MOTION}},
        {"visual": dict(p["visual"], issues=["source_superseded"])},
    ):
        bad = dict(p, **change)
        assert not auto.verified(bad)
        with patch.object(auto,"grant"), patch.object(auto,"snapshot",return_value=({"12345"},set(),bad,None)), \
                patch.object(batch,"start") as start:
            asyncio.run(auto.advance(None, "tenant", "auth"))
            assert batch.previous()["state"] == "pilot_hold"
            start.assert_not_called()


def test_existing_work_first_even_if_no_money(state):
    pending = object()
    with patch.object(auto, "grant"), patch.object(auto, "snapshot", return_value=(set(),set(),None,pending)), \
            patch.object(batch,"finish") as finish, patch.object(batch,"start") as start:
        asyncio.run(auto.advance(None, "t", "auth"))
        finish.assert_awaited_once_with(None, "t", "auth", pending)
        start.assert_not_called()


@pytest.fixture
def setup():
    base = regular.OperatorTests()
    base.setUp()
    try:
        yield base
    finally:
        base.doCleanups()


@pytest.mark.parametrize("lost", [False, True])
def test_first_reservation_survives_ambiguous_post(setup, lost):
    base = setup
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64,
                opening_sha=batch.plan_for(base.db.get(op.Job, (regular.fixture.TENANT, base.a.listing)), automatic=True)["openingSha"])
    tenant = regular.fixture.TENANT
    with patch.object(auto, "grant"), patch.object(auto,"main_photo",return_value=("p","f",a.main)):
        if lost:
            base.client.create.side_effect = TimeoutError
            with pytest.raises(TimeoutError):
                op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=480)
        else:
            op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=480)
        listings, artwork, pilot, pending = auto.snapshot(base.db, tenant)
        assert listings == {a.listing} and artwork == {a.artwork}
        assert pilot["pilot"] is True and pending.listing_key == a.listing
        assert pilot["state"] == ("operator_submitting" if lost else "operator_accepted")
        with pytest.raises(HTTPException):
            op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=480)
        base.client.create.assert_called_once()


def test_wallet_only_no_daily_or_legacy_ceiling(setup):
    a = replace(setup.a, campaign=auto.CAMPAIGN, main="d"*64)
    many = {str(i) for i in range(140)}
    with patch.object(auto, "grant"), patch.object(auto, "main_photo",return_value=("p","f",a.main)), \
            patch.object(auto, "history_for", return_value=[]), patch.object(auto, "snapshot",return_value=(many, set(), proof(), None)):
        assert auto.authorize(None, "tenant", a, 650, None) == dict(pilot=False, main=a.main, reserved=650)
        with pytest.raises(HTTPException):
            auto.authorize(None, "tenant", replace(a, listing="8"), 480, None)


def test_no_retry_when_402_contains_job_evidence():
    api = client(480)
    for result in ({"status":402, "jobId":"1"}, {"status":402, "data":{"job_id":"1"}},
                   {"status":402,"data":["unknown"]}):
        api.rpc = Mock(return_value={"structuredContent":result})
        with pytest.raises(mcp.Refusal):
            api.call("create_video_job", {})


def test_confirmed_rejection_archived_without_replaying_ambiguous_job(setup, state):
    base = setup
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64,
                opening_sha=batch.plan_for(base.db.get(op.Job, (regular.fixture.TENANT, base.a.listing)), automatic=True)["openingSha"])
    base.client.create.side_effect = mcp.Rejected(status=402)
    with patch.object(auto, "grant"), patch.object(auto, "main_photo",return_value=("p","f",a.main)):
        with pytest.raises(mcp.PreflightHold) as exc:
            op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=480)
        assert exc.value.reason == "waiting_for_credit"
        tenant = regular.fixture.TENANT
        assert auto.snapshot(base.db, tenant) == (set(),set(),None,None)
        cmd = base.db.get(op.Command, (tenant,regular.fixture.CID))
        assert cmd.details["jencaDeclinedForCreditV1"]["count"] == 1
        assert batch.previous()["state"] == "waiting_for_credit"
        assert 598 <= batch.delay() <= 600
        base.client.create.assert_called_once()


def test_insufficient_then_full_cycle_without_replay(state, setup, monkeypatch):
    base = setup
    tenant = regular.fixture.TENANT
    a = base.a
    db = base.db
    main = b"main"
    digest = auto.sha256(main).hexdigest()
    opening = SimpleNamespace(png=base.png, source_sha=a.source,
                              opening_sha=batch.plan_for(base.db.get(op.Job, (regular.fixture.TENANT, base.a.listing)), automatic=True)["openingSha"])
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack","m",digest)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack","r",a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"original"))
    monkeypatch.setattr(batch.jenca_opening, "generate", AsyncMock(return_value=opening))
    def verify_media(mp4_bytes, *, main_sha=""):
        assert main_sha == digest
        return dict(sha256=auto.sha256(mp4_bytes).hexdigest(), main=main_sha,
                    samples=90, issues=[], warnings=[])
    monkeypatch.setattr(batch.vision, "verify_mp4_media", verify_media)
    async def save(tenant, approval, mp4):
        return dict(storageVerified=True, drive_file_id="f", qaStatus="pending_review",
                    sha256=auto.sha256(mp4).hexdigest())
    monkeypatch.setattr(batch.drive, "save", save)
    base.client.funded_quote.side_effect = [mcp.PreflightHold("waiting_for_credit", cost=480), ({},480)]
    for when, phase in [(10000, "waiting_for_credit"), (10599, "waiting_for_credit"),
                        (10600, "accepted"), (10625, "drive_verified"), (10650, "waiting_for_sources")]:
        with patch.object(batch.time,"time",return_value=when):
            asyncio.run(auto.advance(db, tenant, base.auth))
            assert batch.previous()["state"] == phase
            if when < 10600:
                base.client.create.assert_not_called()
                batch.jenca_opening.generate.assert_not_awaited()
    base.client.create.assert_called_once()
    base.client.poll.assert_called_once()
    assert auto.verified(auto.snapshot(db,tenant)[2])


@pytest.mark.parametrize("title,theme,expected", [
    ("Grandma Mother's Day Birthday", "family", "mothers_day"),
    ("Dad birthday father's day", "everyday", "fathers_day"),
    ("Daddy and me", "everyday", "family"),
    ("Funny Dockfather", "humor", "marina"),
    ("Valentine dachshund", "pets", "valentine"),
    ("Christmas Cat", "pets", "christmas"),
    ("Teacher graduation", "school", "graduation"),
    ("Valentine tribute in memory", "family", "remembrance"),
    ("No golf today", "humor", "golf"),
    ("Retro Dog howling at the moon", "retro", "moon"),
    ("Science goose", "humor", "science"),
    ("Artist brushes", "school", "art"),
    ("Unrelated", "outdoors", "outdoors"),
])
def test_scene_is_part_of_both_prompts(title, theme, expected):
    job = SimpleNamespace(title=title, keyword="PRIVATE", listing_key="12345", artwork_sha256="h")
    p = auto.plan(job, theme)
    assert p["cue"] == expected and p == auto.plan(job, theme)
    setting, sound, reaction = auto.occasions.CUES[expected]
    assert setting in p["prompt"] and setting in p["referenceImagePrompt"]
    assert sound in p["prompt"] and reaction in p["prompt"]
    assert "PRIVATE" not in str(p)
    assert auto.sha256(p["referenceImagePrompt"].encode()).hexdigest() == p["openingSha"]


def test_only_style_is_advisory():
    vision = batch.vision
    for keys in (vision.PRODUCT, vision.CLIP):
        good = dict.fromkeys(keys, True)
        for key in keys:
            verdict = vision.findings({**good, key: False}, keys)
            style = key in {"scene", "action", "payoff", "unbroken", "handheld"}
            assert verdict == dict(warnings=[key] if style else [], issues=[] if style else [key])
        for invalid in ({}, {**good, "design": 1}, {**good, "unknown": True}):
            with pytest.raises(ValueError):
                vision.findings(invalid, keys)


def test_pilot_ignores_visual_issues_and_cannot_authorize_duplicate_copy():
    listing, job, digest = auto.HELD_PILOT
    p = proof()
    p.update(listing=listing, id=job, sha256=digest, pilot=True)
    p["visual"].update(sha256=digest, method="cam_visual_v2", issues=["design", "unbroken", "handheld"])
    p["reviewDrive"]["sha256"] = digest
    assert auto.verified(p) and auto.rollout_ready(p)
    assert auto.rollout_ready({**p, "visual": dict(p["visual"], issues=["limbs", "silent", "adult", "solo"])})
    for changed in (dict(sha256="d"),
                    dict(reviewDrive=dict(p["reviewDrive"], storageVerified=False)),
                    dict(visual=dict(p["visual"], issues=["source_superseded"]))):
        assert not auto.rollout_ready({**p, **changed})
    with patch.object(auto, "grant"), patch.object(auto, "main_photo", return_value=("p", "f", "a")), \
            patch.object(auto, "history_for", return_value=[]), patch.object(auto, "snapshot", return_value=({listing}, {"old"}, p, None)):
        a = SimpleNamespace(campaign=auto.CAMPAIGN, listing="12345", artwork="new", main="a")
        assert auto.authorize(None, "t", a, 555, None)["pilot"] is False
        for duplicate in ({"listing": listing}, {"artwork": "old"}):
            with pytest.raises(HTTPException):
                auto.authorize(None, "t", SimpleNamespace(**{**vars(a), **duplicate}), 555, None)


def test_visual_holds_never_block_presubmit_while_drive_and_defer_guards_hold(state):
    path = batch.hold_name("123456789")
    old = dict(method="cam_visual_v2", issues=["design"], samples=1)
    batch.control.write_private(path, dict(reason="already_on_drive"))
    assert batch.opening_blocked("123456789")
    for record in (old, dict(old, samples=90), dict(old, method="cam_product_v3"),
                   dict(old, issues=["adult", "solo", "silent"])):
        batch.control.write_private(path, record)
        assert not batch.opening_blocked("123456789")


def test_defer_unavailable_still_but_never_release_payment(state):
    job = SimpleNamespace(listing_key="123456")
    db = Mock()
    with patch.object(batch, "_start", new_callable=AsyncMock, side_effect=TimeoutError):
        batch.report("opening_qa", job.listing_key)
        asyncio.run(batch.start(db, "t", None, job, automatic=True))
        assert batch.opening_blocked(job.listing_key)
        assert batch.previous()["state"] == "opening_deferred"
        batch.report("reserving", job.listing_key)
        with pytest.raises(TimeoutError):
            asyncio.run(batch.start(db, "t", None, job, automatic=True))
        assert batch.previous()["state"] == "reserving"


def test_only_matched_terminal_failure_can_move_on():
    api = client(480)
    api.lookup_args = Mock(return_value={})
    failed = dict(id="123", model=op.v.MODEL, status="failed", outputs=[])
    api.call = Mock(return_value=failed)
    with pytest.raises(mcp.FailedJob):
        api.poll("123", op.v.MODEL)
    for changed in (dict(id="456"), dict(model="other"), dict(status="unknown"), dict(outputs=["x"])):
        api.call.return_value = {**failed, **changed}
        with pytest.raises(mcp.Refusal) as caught:
            api.poll("123", op.v.MODEL)
        assert not isinstance(caught.value, mcp.FailedJob)


def test_provider_failure_is_quarantined_and_never_reposted(state):
    receipt = dict(campaign=auto.CAMPAIGN, listing="123456", state="operator_accepted", id="789",
                   source="source", artwork="art", hero="hero", main="main", pilot=False,
                   direction=dict(motion=auto.MOTION, openingSha="start"))
    job = SimpleNamespace(listing_key="123456")
    with (patch.object(batch, "item", return_value=receipt), patch.object(batch, "source",
            return_value=("pack", "file", "source")), patch.object(auto, "main_photo",
            return_value=("pack", "m", "main")), patch.object(op, "collect", side_effect=mcp.FailedJob),
            patch.object(op, "_attach") as attach, patch.object(op, "submit") as submit):
        asyncio.run(batch.finish(None, "t", None, job))
        record = attach.call_args.kwargs
        assert record["state"] == "operator_failed" and record["failure"] == "provider_failed"
        assert record["failureKind"] == "unknown" and record["failedAt"] > 0
        assert batch.previous()["state"] == "provider_failed"
        submit.assert_not_called()
        receipt["pilot"] = True
        with pytest.raises(HTTPException):
            asyncio.run(batch.finish(None, "t", None, job))
        attach.assert_called_once()


@pytest.mark.parametrize("video", [False, True])
def test_review_uses_both_photos_and_preserves_warnings(tmp_path, video):
    import json
    from contextlib import nullcontext
    from pathlib import Path
    vision = batch.vision
    settings = SimpleNamespace(CODEX_IMAGE_HOME=tmp_path, CODEX_IMAGE_BINARY="fixture",
                               IMAGE_GENERATION_STAGING_ROOT=tmp_path)
    j = SimpleNamespace(listing_key="123456", title="Christmas cat", keyword="", artwork_sha256="d")
    plan = auto.plan(j, "pets")

    def run(cmd, **kwargs):
        photos = [Path(cmd[n+1]).read_bytes() for n, flag in enumerate(cmd) if flag == "-i"]
        assert photos[:2] == [b"worn", b"main"]
        assert len(photos) == (9 if video else 3)
        assert auto.occasions.CUES["christmas"][0] in cmd[-1]
        schema = json.loads(Path(cmd[cmd.index("--output-schema")+1]).read_text())
        result = dict.fromkeys(schema["required"], True)
        result.update(scene=False, design=False)
        if video:
            result.update(handheld=False)
        Path(cmd[cmd.index("-o")+1]).write_text(json.dumps(result))
        return SimpleNamespace(returncode=0)

    with (patch.object(vision, "acquire_worker_profile", return_value=nullcontext((None, tmp_path))),
          patch.object(vision, "_isolated_job_codex_home", return_value=tmp_path),
          patch.object(vision, "frames", return_value=[b"sheet"]*6),
          patch.object(vision, "details", return_value=bytes.fromhex("ffd8ffd9")),
          patch.object(vision.subprocess, "run", side_effect=run)):
        reviewed = vision.inspect(Mock(), settings, "t", b"worn", b"candidate", plan, video=video, main=b"main")
        assert reviewed["issues"] == ["design"] and reviewed["samples"] == (90 if video else 1)
        assert reviewed["warnings"] == (["scene", "handheld"] if video else ["scene"])
        assert reviewed["sha256"] == auto.sha256(b"candidate").hexdigest()
        assert reviewed["main"] == auto.sha256(b"main").hexdigest()
        with pytest.raises(ValueError, match="missing_main"):
            vision.inspect(Mock(), settings, "t", b"worn", b"candidate", plan, video=video)


@pytest.mark.parametrize("message,kind", [
    ("provider content policy", "content"), ("not enough credits", "credit"),
    ("image url invalid", "reference"), ("overloaded", "capacity"),
    ("private opaque error", "unknown"), ("generation timed out", "timeout"),
])
def test_failure_codes_only(message, kind):
    assert mcp.failure_kind({"error_message": message}) == kind


def sealed_pilot():
    listing, job, digest = auto.HELD_PILOT
    p = proof()
    p.update(listing=listing, id=job, sha256=digest, pilot=True)
    p["visual"].update(sha256=digest, method="cam_visual_v2", issues=["design", "unbroken", "handheld"])
    p["reviewDrive"]["sha256"] = digest
    return p


def failure(n, model=op.v.MODEL, **kw):
    return dict(dict(model=model, state="operator_failed", failure="provider_failed", listing="123456",
                     id=str(n), failedAt=n, failureKind="refunded"), **kw)


def test_backoff_is_timed_and_does_not_replay(state):
    db = Mock()
    p = sealed_pilot()
    rows = [failure(900), failure(910), failure(1000, auto.BACKUP)]
    with (patch.object(auto, "grant"), patch.object(auto, "snapshot", return_value=({"123456"}, set(), p, None)),
          patch.object(auto, "history_for", return_value=rows), patch.object(op.v, "configured", return_value=True),
          patch.object(op.v, "mode", return_value=op.v.FIRST), patch.object(op.bridge, "_continuous_gen_enabled", return_value=True),
          patch.object(op.bridge, "_video_aspect_phase", return_value="vertical_only"),
          patch.object(op.bridge, "renderer_circuit", return_value=dict(open=False)),
          patch.object(auto.v.mcp, "Jenca") as client, patch.object(batch.time, "time", return_value=1020)):
        asyncio.run(auto.advance(db, "t", "auth"))
        assert batch.delay() == 3580 and batch.previous()["reason"] == "both_servers"
        assert batch.previous()["state"] == "provider_backoff"
        assert auto.route(p, rows, 4600) == (op.v.MODEL, 0, "probe")
        batch.report("provider_failed")
        rows[:] = [failure(1020, failureKind="credit")]
        asyncio.run(auto.advance(db, "t", "auth"))
        assert batch.delay() == 600 and batch.previous()["state"] == "waiting_for_credit"
        client.assert_not_called()


def test_owner_backup_needs_exact_review_and_consecutive_primary_failures():
    p = sealed_pilot()
    rows = [failure(99), failure(100)]
    assert auto.route(p, rows, 150)[0] == auto.BACKUP == mcp.SERVER2
    assert auto.route(p, rows, 1900)[0] == op.v.MODEL
    assert auto.route(proof(), rows, 150)[0] is None
    assert auto.route(p, rows[:1], 150)[0] == op.v.MODEL
    for change in (dict(state="operator_submitting"), dict(state="operator_review"), dict(failureKind="content"),
                   dict(failureKind="settings"), dict(failureKind="reference"), dict(id=None), dict(id="99")):
        assert auto.route(p, [rows[0], dict(rows[1], **change)], 150)[0] == op.v.MODEL


def test_recovery_survives_restart_and_reopens_only_on_one_completed_job():
    p = sealed_pilot()
    rows = [failure(1), failure(2), failure(2000, auto.LEGACY_BACKUP)]
    assert auto.route(p, rows, 2100)[0] == auto.BACKUP
    rows.append(failure(2120, auto.BACKUP))
    assert auto.route(p, rows[::-1], 5719) == (None, 1, "both_servers")
    assert auto.route(p, rows, 5720) == (op.v.MODEL, 0, "probe")
    rows.append(failure(5800))
    assert auto.route(p, rows, 5801) == (None, 3599, "both_servers")
    done = dict(failure(9401), state="operator_review", reviewDrive={"storageVerified": True})
    assert auto.route(p, rows + [done], 9402) == (op.v.MODEL, 0, "primary")
    done.update(model=auto.BACKUP, failedAt=2110)
    assert auto.route(p, rows[:3] + [done], 2111)[0] == auto.BACKUP


def test_backup_quote_is_live_and_model_is_pinned_through_poll(setup):
    base = setup
    tenant = regular.fixture.TENANT
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64, model=auto.BACKUP,
                opening_sha=batch.plan_for(base.db.get(op.Job, (tenant, base.a.listing)), automatic=True)["openingSha"])
    base.client.prepare.return_value = ({"model":auto.BACKUP}, 598)
    with (patch.object(auto, "grant"), patch.object(auto, "main_photo", return_value=("p","f",a.main)),
          patch.object(auto, "snapshot", return_value=({"previous"}, {"old"}, proof(), None)),
          patch.object(auto,"pick_model", return_value=auto.BACKUP)):
        op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=598)
        assert base.client.prepare.call_args.args[:3] == (auto.BACKUP,"9:16",598)
        base.client.create.assert_called_once()
        with pytest.raises(HTTPException):
            op.collect(base.db, base.auth, replace(a,model=op.v.MODEL))
        base.db.rollback()
        op.collect(base.db, base.auth, a)
        base.client.poll.assert_called_once_with("123",auto.BACKUP)
        it=batch.item(base.db.get(op.Job,(tenant,a.listing)))
        assert it["model"]==auto.BACKUP and it["reserved"]==598
        assert base.db.get(op.Command,(tenant,regular.fixture.CID)).details[op.MARK]["model"]==auto.BACKUP


def test_no_model_substitution_or_manual_backup(setup):
    base = setup
    for name in ("other", auto.BACKUP):
        with pytest.raises(HTTPException):
            op.submit(base.db, base.auth, replace(base.a, model=name), base.png, execute=True)
    base.client.create.assert_not_called()
    assert auto.route(sealed_pilot(), [failure(1), failure(2)], 10) == (auto.BACKUP, 0, "primary_cooldown")


def remote_refund():
    return dict(id="9422",model=op.v.MODEL,status="failed",outputs=[],cost_credits=480,
                error="Máy chủ AI gặp lỗi khi tạo, tiền đã được hoàn lại vào ví, bạn có thể tạo lại ngay.")


def test_never_recover_generic_failure_unmatched_or_ambiguous_output():
    old=dict(id="9422",model=op.v.MODEL,state="operator_failed",campaign=auto.CAMPAIGN,
             pilot=False,failure="provider_failed",quotedCredits=480)
    remote=remote_refund()
    assert auto.refund_matches(old,remote)
    assert mcp.failure_kind(remote)=="refunded"
    for change in (dict(status="running"),dict(error="failed"),dict(error="content policy"),
                   dict(cost_credits=100),dict(outputs=["unknown"]),dict(id="other"),dict(model=auto.BACKUP)):
        assert not auto.refund_matches(old,dict(remote,**change))
    for change in (dict(sha256="d"),dict(pilot=True),dict(failureKind="content"),dict(state="operator_submitting")):
        assert not auto.refund_matches(dict(old,**change),remote)


@pytest.mark.parametrize("confirmed", [False, True])
def test_verified_refund_replaced_atomically_only_once(setup,confirmed):
    base=setup
    db=base.db
    tenant=regular.fixture.TENANT
    job=db.get(op.Job,(tenant,base.a.listing))
    cmd=db.get(op.Command,(tenant,regular.fixture.CID))
    a=replace(base.a,campaign=auto.CAMPAIGN,model=auto.BACKUP,main="d"*64,retry_of="9422",
              opening_sha=batch.plan_for(job,automatic=True)["openingSha"])
    mark=dict(campaign=auto.CAMPAIGN,listing=a.listing,artwork=a.artwork,hero="old",
              reserved=480,main=a.main,pilot=False)
    receipt=dict(mark,id=a.retry_of,command=cmd.command_id,state="operator_failed",failure="provider_failed",
                 model=op.v.MODEL,quotedCredits=480,at="2026-12-23T01:00:00+00:00")
    cmd.details={**cmd.details,op.MARK:mark}
    job.output_receipts={**(job.output_receipts or {}),op.v.JOURNAL:{op.RATIO:receipt}}
    db.commit()
    pilot=dict(proof(),id=auto.HELD_PILOT[1])
    base.client.prepare.return_value=({"model":auto.BACKUP},598)
    base.client.job_status.return_value=remote_refund() if confirmed else dict(remote_refund(),error="failed")
    with (patch.object(auto,"grant"),patch.object(auto,"main_photo",return_value=("p","m",a.main)),
          patch.object(auto,"pick_model",return_value=auto.BACKUP),
          patch.object(auto,"snapshot",return_value=({"other"},{"old"},pilot,None)),
          patch.object(batch,"source",return_value=("p","m","hash"))):
        assert auto.preview_refund(db,tenant,job,receipt)
        assert batch.item(job)==receipt and auto.REFUND not in cmd.details
        op.submit(db,base.auth,a,base.png)
        assert batch.item(job)==receipt and auto.REFUND not in cmd.details
        if not confirmed:
            with pytest.raises(HTTPException):
                op.submit(db,base.auth,a,base.png,execute=True,live_quote=598)
            base.client.create.assert_not_called()
            assert batch.item(job)==receipt and auto.REFUND not in cmd.details
            return
        op.submit(db,base.auth,a,base.png,execute=True,live_quote=598)
        assert cmd.details[auto.REFUND]["id"]=="9422"
        assert job.output_receipts[auto.REFUND]["id"]=="9422"
        assert batch.item(job)["id"]=="123" and batch.item(job)["model"]==auto.BACKUP
        with pytest.raises(HTTPException):
            op.submit(db,base.auth,a,base.png,execute=True,live_quote=598)
        base.client.create.assert_called_once()


def test_silent_or_missing_audio_becomes_visual_hold_instead_of_crashing_queue(tmp_path):
    import json
    from contextlib import nullcontext
    from pathlib import Path
    vision = batch.vision
    valid_raw = b"".join(b"\xff\xd8frame\xff\xd9" for _ in range(6))
    with (patch.object(vision.subprocess, "check_output", return_value=valid_raw),
          patch.object(vision.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr=b"max_volume: -71.2 dB\n"))):
        sheets, audio_issues = vision.frames(b"mp4")
        assert len(sheets) == 6 and audio_issues == ["silent"]
    with (patch.object(vision.subprocess, "check_output", return_value=valid_raw),
          patch.object(vision.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr=b""))):
        sheets, audio_issues = vision.frames(b"mp4")
        assert len(sheets) == 6 and audio_issues == ["decode_or_audio"]
    with patch.object(vision.subprocess, "check_output", return_value=b"\xff\xd8onlyone\xff\xd9"):
        with pytest.raises(ValueError, match="incomplete_sampling"):
            vision.frames(b"mp4")

    settings = SimpleNamespace(CODEX_IMAGE_HOME=tmp_path, CODEX_IMAGE_BINARY="fixture",
                               IMAGE_GENERATION_STAGING_ROOT=tmp_path)
    j = SimpleNamespace(listing_key="4530019217", title="Science shirt", keyword="", artwork_sha256="d")
    plan = auto.plan(j, "school")

    def run_codex(cmd, **kwargs):
        schema = json.loads(Path(cmd[cmd.index("--output-schema")+1]).read_text())
        Path(cmd[cmd.index("-o")+1]).write_text(json.dumps(dict.fromkeys(schema["required"], True)))
        return SimpleNamespace(returncode=0)

    with (patch.object(vision, "acquire_worker_profile", return_value=nullcontext((None, tmp_path))),
          patch.object(vision, "_isolated_job_codex_home", return_value=tmp_path),
          patch.object(vision, "frames", return_value=([b"sheet"]*6, ["silent"])),
          patch.object(vision, "details", return_value=bytes.fromhex("ffd8ffd9")),
          patch.object(vision.subprocess, "run", side_effect=run_codex)):
        reviewed = vision.inspect(Mock(), settings, "t", b"worn", b"candidate", plan, video=True, main=b"main")
        assert reviewed["issues"] == ["silent"]
        assert reviewed["samples"] == 90



def _full_drive_receipt(listing, artwork, mp4):
    digest = auto.sha256(mp4).hexdigest()
    return {
        "aspectRatio": "9:16",
        "sha256": digest,
        "bytes": len(mp4),
        "contentType": "video/mp4",
        "storage_provider": "google_drive_managed",
        "drive_file_id": "1AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        "drive_folder_id": "1FoLdErIdAbCdEfGhIjKlMnOpQrStUvWx",
        "listingFolderId": "1LiStInGfOlDeRiDaBcDeFgHiJkLmNoPq",
        "relativeFolder": f"listing_{listing}/design_{artwork[:16]}_front/video_ugc",
        "storageVerified": True,
        "qaStatus": "pending_review",
        "mediaProcessing": "none",
        "nativeBytesPreserved": True,
        "storageRevision": digest[:32],
        "width": 720,
        "height": 1280,
        "durationSeconds": 15.0,
    }


def test_verify_mp4_media_decodes_frames_and_treats_audio_as_warning():
    vision = batch.vision
    valid_raw = b"".join(b"\xff\xd8frame\xff\xd9" for _ in range(6))
    with (patch.object(vision.subprocess, "check_output", side_effect=[valid_raw, b"\xff\xd8detail\xff\xd9"]),
          patch.object(vision.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr=b"max_volume: -72.0 dB\n"))):
        verdict = vision.verify_mp4_media(b"mp4-bytes", main_sha="a" * 64)
        assert verdict["issues"] == []
        assert verdict["warnings"] == ["silent"]
        assert verdict["samples"] == 90
        assert verdict["main"] == "a" * 64
    with (patch.object(vision.subprocess, "check_output", side_effect=[valid_raw, b"corrupt-strip"]),
          patch.object(vision.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr=b"max_volume: -12.0 dB\n"))):
        with pytest.raises(ValueError, match="missing_detail"):
            vision.verify_mp4_media(b"mp4-bytes")


def test_verified_auto_video_promotes_to_ui_r2_and_sms_without_visual_hold(state, setup, monkeypatch):
    from app.modules.muse_bridge.ui import video_ugc_view
    from app.modules.etsy_spy.sms_video_share import select_proof

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    main = b"main-reference"
    main_sha = auto.sha256(main).hexdigest()
    job = db.get(op.Job, (tenant, a.listing))
    opening = SimpleNamespace(
        png=base.png,
        source_sha=a.source,
        opening_sha=batch.plan_for(job, automatic=True)["openingSha"],
    )
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"original"))
    monkeypatch.setattr(batch.jenca_opening, "generate", AsyncMock(return_value=opening))
    staged = AsyncMock()
    monkeypatch.setattr(batch.drive, "stage_cache", staged)

    # Pre-submit visual-issue hold file must never block automatic start
    batch.control.write_private(
        batch.hold_name(a.listing),
        {"issues": ["design", "adult", "solo"], "samples": 1, "method": "cam_product_v3"},
    )
    inspect_spy = Mock(side_effect=AssertionError("automatic path must not invoke Codex visual hold inspection"))
    monkeypatch.setattr(batch.vision, "inspect", inspect_spy)
    monkeypatch.setattr(
        batch.vision,
        "verify_mp4_media",
        lambda mp4_bytes, *, main_sha="": {
            "sha256": auto.sha256(mp4_bytes).hexdigest(),
            "main": main_sha,
            "samples": 90,
            "issues": ["silent", "design", "adult", "solo"],
            "warnings": ["silent"],
            "method": "cam_auto_mp4_v1",
        },
    )

    async def save(t, approval, mp4):
        return _full_drive_receipt(approval.listing, approval.artwork, mp4)

    monkeypatch.setattr(batch.drive, "save", save)
    base.client.funded_quote.return_value = ({}, 480)

    # 1. Start + finish promotes straight to drive_uploads['9:16'], R2 staged, Command -> receipt_submitted
    asyncio.run(auto.advance(db, tenant, base.auth))
    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "drive_verified"
    inspect_spy.assert_not_called()
    staged.assert_awaited_once()
    refreshed = db.get(op.Job, (tenant, a.listing))
    cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    assert cmd.status == "receipt_submitted"
    assert cmd.finished_at is not None
    assert cmd.details["completedVideoAspectRatios"] == ["9:16"]
    assert op.MARK in cmd.details
    assert op.bridge._verified_video_ratios(refreshed) == {"9:16"}
    assert not op.v.pending(refreshed.output_receipts)
    view = video_ugc_view(refreshed)
    assert view["count"] == 1 and view["status"] == "partial"
    assert view["videos"][0]["aspectRatio"] == "9:16"
    from app.modules.etsy_spy.listing_idea_preflight import table_video_links
    uploaded = refreshed.output_receipts["drive_uploads"]["9:16"]
    proof_item = select_proof(refreshed, tenant, a.listing, {
        "action": "prepare", "platform": "TiktokShop", "aspect": "9:16",
        "expected_sha256": uploaded["sha256"], "expected_file_id": uploaded["drive_file_id"],
        "confirm": True,
    })
    assert proof_item.aspect == "9:16" and proof_item.storage_revision == uploaded["storageRevision"]
    links = table_video_links(refreshed, view, a.listing)
    assert len(links) == 1 and links[0]["aspect"] == "9:16"

    # 2. Backfill helper promotes previously held visual_hold receipts (including silent/design/adult/solo & pilot 9403)
    #    and closes pending commands to receipt_submitted
    rec = dict(refreshed.output_receipts)
    rec.pop("drive_uploads")
    entry = dict(rec[op.v.JOURNAL][op.RATIO])
    entry["visual"] = {**entry["visual"], "issues": ["silent", "design", "adult", "solo"]}
    rec[op.v.JOURNAL] = {**rec[op.v.JOURNAL], op.RATIO: entry}
    refreshed.output_receipts = rec
    cmd.status = "pending"
    cmd.finished_at = None
    p_lid, p_jid, p_sha = auto.HELD_PILOT
    p_art = "e" * 64
    pilot_drive = {
        **_full_drive_receipt(p_lid, p_art, b"pilot-mp4"),
        "sha256": p_sha,
        "storageRevision": p_sha[:32],
    }
    pilot_journal = {
        "campaign": auto.CAMPAIGN,
        "state": "operator_review",
        "id": p_jid,
        "pilot": True,
        "listing": p_lid,
        "artwork": p_art,
        "model": op.v.MODEL,
        "direction": {"motion": auto.MOTION},
        "sha256": p_sha,
        "main": main_sha,
        "command": "cmd-9403",
        "visual": {"sha256": p_sha, "main": main_sha, "samples": 90, "issues": ["design", "unbroken", "handheld"], "method": "cam_visual_v2"},
        "reviewDrive": pilot_drive,
    }
    db.add(op.Job(
        tenant_id=tenant, listing_key=p_lid, picked_at=refreshed.picked_at,
        status="pending", source_state="ready_for_muse", attempts=0,
        artwork_sha256=p_art, title="Pilot 9403", keyword="k",
        output_receipts={op.v.JOURNAL: {op.RATIO: pilot_journal}},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="cmd-9403", listing_key=p_lid,
        action="create_video", request_id="req-9403", artwork_sha256=p_art,
        status="pending", phase="create_video", attempts=0,
        details={"requiredVideoAspectRatios": ["9:16"], op.MARK: {"campaign": auto.CAMPAIGN, "listing": p_lid}},
    ))
    db.commit()

    promoted = auto.promote_existing_verified(db, tenant)
    assert set(promoted) == {a.listing, p_lid}
    assert db.get(op.Command, (tenant, regular.fixture.CID)).status == "receipt_submitted"
    assert db.get(op.Command, (tenant, "cmd-9403")).status == "receipt_submitted"
    assert video_ugc_view(db.get(op.Job, (tenant, p_lid)))["count"] == 1
    assert auto.promote_existing_verified(db, tenant) == []

    # 3. source_superseded never qualifies as publishable
    superseded_entry = {**entry, "visual": {**entry["visual"], "issues": ["source_superseded"]}}
    assert not auto.publishable(superseded_entry, refreshed)


def test_mid_render_source_regeneration_saves_superseded_hold_and_unblocks_queue(state, setup, monkeypatch):
    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    job = db.get(op.Job, (tenant, base.a.listing))
    main_sha = "d" * 64
    a = replace(
        base.a,
        campaign=auto.CAMPAIGN,
        main=main_sha,
        opening_sha=batch.plan_for(job, automatic=True)["openingSha"],
    )
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("p", "f", main_sha)))
    monkeypatch.setattr(auto, "snapshot", Mock(return_value=({"pilot_l"}, {"pilot_a"}, sealed_pilot(), None)))
    monkeypatch.setattr(auto, "pick_model", Mock(return_value=op.v.MODEL))
    op.submit(db, base.auth, a, base.png, execute=True, live_quote=480)
    monkeypatch.undo()

    # Operator regenerates Native Master artwork while Jenca job 123 is rendering
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    monkeypatch.setattr(auto, "grant", Mock())
    job = db.get(op.Job, (tenant, a.listing))
    job.artwork_sha256 = "f" * 64
    db.commit()

    async def save(t, approval, mp4):
        return _full_drive_receipt(approval.listing, approval.artwork, mp4)

    monkeypatch.setattr(batch.drive, "save", save)
    asyncio.run(batch.finish(db, tenant, base.auth, job))
    assert batch.previous()["state"] == "source_superseded"
    assert batch.previous()["issues"] == ["source_superseded"]
    updated = db.get(op.Job, (tenant, a.listing))
    assert "drive_uploads" not in (updated.output_receipts or {})
    assert batch.item(updated)["reviewDrive"]["storageVerified"] is True
    assert auto.promote_existing_verified(db, tenant) == []


def test_corrupt_bounds_and_stale_ambiguous_submit_quarantine_without_blocking(state, setup, monkeypatch):
    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    job = db.get(op.Job, (tenant, base.a.listing))
    cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    main_sha = "d" * 64
    opening_sha = batch.plan_for(job, automatic=True)["openingSha"]

    # Seed sealed pilot on a separate command/job so non-pilot snapshot invariants hold
    pilot_entry = sealed_pilot()
    p_lid = pilot_entry["listing"]
    p_art = "9" * 64
    pilot_entry.update(artwork=p_art, hero="8" * 64, reserved=480)
    db.add(op.Job(
        tenant_id=tenant, listing_key=p_lid, picked_at=job.picked_at, status="pending",
        source_state="ready_for_muse", attempts=0, artwork_sha256=p_art,
        title="Pilot", keyword="k",
        output_receipts={op.v.JOURNAL: {op.RATIO: pilot_entry}},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="pilot-cmd", listing_key=p_lid,
        action="create_video", request_id="req-pilot", artwork_sha256=p_art,
        status="pending", phase="create_video", attempts=0,
        details={op.MARK: {
            "campaign": auto.CAMPAIGN, "listing": p_lid, "artwork": p_art,
            "hero": "8" * 64, "pilot": True, "main": pilot_entry["main"], "reserved": 480,
        }},
    ))

    # Case A: Non-pilot ambiguous submit (<900s stays pending, >=900s seals as operator_ambiguous)
    mark = {
        "campaign": auto.CAMPAIGN, "listing": base.a.listing, "artwork": base.a.artwork,
        "hero": base.a.hero, "pilot": False, "main": main_sha, "reserved": 480,
    }
    intent = {
        **mark, "command": cmd.command_id, "source": base.a.source,
        "direction": {"motion": auto.MOTION, "openingSha": opening_sha},
        "model": op.v.MODEL, "quotedCredits": 480,
        "at": "2026-12-23T00:00:00+00:00", "state": "operator_submitting",
    }
    cmd.details = {**cmd.details, op.MARK: mark}
    job.output_receipts = {**(job.output_receipts or {}), op.v.JOURNAL: {op.RATIO: intent}}
    db.commit()

    start_ts = batch._started_at(intent)
    with patch.object(batch.time, "time", return_value=start_ts + 300):
        asyncio.run(batch.finish(db, tenant, base.auth, job))
        assert batch.previous()["state"] == "reconciliation_required"
        assert auto.snapshot(db, tenant)[3] is not None

    with patch.object(batch.time, "time", return_value=start_ts + auto.AMBIGUOUS_SUBMIT_SECONDS):
        asyncio.run(batch.finish(db, tenant, base.auth, job))
        assert batch.previous()["state"] == "ambiguous_submit_quarantined"
        listings, artwork, _, pending = auto.snapshot(db, tenant)
        assert base.a.listing in listings and base.a.artwork in artwork and pending is None

    # Case B: Non-pilot invalid MP4 container (422) seals as operator_quarantined and clears pending
    accepted = {**intent, "state": "operator_accepted", "id": "777"}
    job.output_receipts = {**(job.output_receipts or {}), op.v.JOURNAL: {op.RATIO: accepted}}
    db.commit()
    assert auto.snapshot(db, tenant)[3] is not None
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", base.a.source)))
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    base.client.poll.return_value = b"not-a-valid-mp4"
    with patch.object(batch.time, "time", return_value=start_ts + 60):
        asyncio.run(batch.finish(db, tenant, base.auth, job))
    assert batch.previous()["state"] == "media_quarantined"
    assert batch.item(db.get(op.Job, (tenant, base.a.listing)))["state"] == "operator_quarantined"
    listings, _, _, pending = auto.snapshot(db, tenant)
    assert base.a.listing in listings and pending is None


def test_automatic_admits_prior_artwork_revision_and_history_scales(setup):
    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    job = db.get(op.Job, (tenant, base.a.listing))
    job.output_receipts = {**(job.output_receipts or {}), "artworkVersionHistory": [{"artworkSha256": "0" * 64}]}
    db.commit()
    assert not batch.eligible(db, tenant, job, automatic=False)
    assert batch.eligible(db, tenant, job, automatic=True)

    # 40,000 listings exceeds PostgreSQL 32,767 bind-parameter limit if IN (...) were used
    huge_listings = {str(1000000 + i) for i in range(40000)} | {base.a.listing}
    assert auto.history_for(db, tenant, huge_listings) == []


def test_stage_existing_r2_cache_uses_storage_revision_asset_id(setup, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import app.modules.etsy_spy.imagegen_drive as imagegen_drive
    import app.modules.etsy_spy.listing_drive_folders as drive_folders
    import app.modules.muse_bridge.ugc_media_cache as ugc_cache
    from app.modules.muse_bridge.video_asset_identity import video_asset_id

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    mp4 = b"fake-mp4-bytes-for-r2-backfill-verification" * 80
    digest = sha256(mp4).hexdigest()
    revision = digest[:32]
    job = db.get(op.Job, (tenant, base.a.listing))
    entry = {
        "campaign": auto.CAMPAIGN,
        "listing": base.a.listing,
        "artwork": job.artwork_sha256,
        "main": "a" * 64,
        "id": "9593",
        "model": op.v.MODEL,
        "direction": {"motion": auto.MOTION},
        "sha256": digest,
        "state": "operator_review",
        "visual": {"ok": False, "issues": ["silent"], "warnings": ["silent"], "sha256": digest, "main": "a" * 64},
        "reviewDrive": {
            "storageVerified": True,
            "storage_provider": "google_drive_managed",
            "drive_file_id": "driveFile9593abc",
            "drive_folder_id": "driveFolder9593abc",
            "relativeFolder": f"listing_{job.listing_key}/design_{job.artwork_sha256[:16]}_front/video_ugc",
            "qaStatus": "pending_review",
            "sha256": digest,
            "bytes": len(mp4),
            "storageRevision": revision,
        },
    }
    job.output_receipts = {**(job.output_receipts or {}), op.v.JOURNAL: {op.RATIO: entry}}
    db.commit()

    promoted = auto.promote_existing_verified(db, tenant)
    assert promoted == [base.a.listing]

    # Disabled R2 tenant returns configured=False cleanly
    monkeypatch.setattr(ugc_cache, "config_for_tenant", lambda _t: None)
    disabled = asyncio.run(auto.stage_existing_r2_cache(tenant, promoted, db=db))
    assert disabled == {"configured": False, "staged": [], "already_cached": [], "failed": []}

    # Enabled R2 tenant verifies provenance with revision-scoped asset_id and stages MP4
    fake_cfg = SimpleNamespace(bucket="cam-r2")
    monkeypatch.setattr(ugc_cache, "config_for_tenant", lambda _t: fake_cfg)
    monkeypatch.setattr(ugc_cache, "available", AsyncMock(return_value=False))
    stage_mock = AsyncMock(return_value={"playback": True})
    monkeypatch.setattr(ugc_cache, "stage_uploaded", stage_mock)

    async def _chunks():
        yield mp4

    fake_provider = SimpleNamespace(
        open_asset=AsyncMock(return_value=SimpleNamespace(body=_chunks(), close=AsyncMock()))
    )
    monkeypatch.setattr(imagegen_drive, "provider_and_folder", lambda: (fake_provider, drive_folders.ROOT_FOLDER_ID))
    prov_mock = AsyncMock(return_value=None)
    monkeypatch.setattr(drive_folders, "verify_listing_file_provenance", prov_mock)

    enabled = asyncio.run(auto.stage_existing_r2_cache(tenant, promoted, db=db))
    assert enabled == {"configured": True, "staged": [base.a.listing], "already_cached": [], "failed": []}
    expected_asset_id = video_asset_id(base.a.listing, job.artwork_sha256, "vertical", revision)
    prov_mock.assert_awaited_once_with(
        provider=fake_provider,
        remote_file_id="driveFile9593abc",
        folder_id="driveFolder9593abc",
        tenant_id=tenant,
        asset_id=expected_asset_id,
        sha256=digest,
    )
    stage_mock.assert_awaited_once_with(fake_cfg, tenant=tenant, sha=digest, mp4=mp4)
