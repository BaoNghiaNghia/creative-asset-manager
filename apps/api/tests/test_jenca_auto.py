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
    assert "phone" in p["prompt"].lower()
    assert "0-3s HOOK:" in p["prompt"] and "3-6s ACTION:" in p["prompt"] and "6-8s PAYOFF:" in p["prompt"]
    assert p["storyBeats"]["hook"] in p["prompt"]
    assert p["storyBeats"]["action"] in p["prompt"]
    assert p["storyBeats"]["payoff"] in p["prompt"]
    assert "shoulders still" not in p["prompt"].lower()
    assert len(p["prompt"]) <= 1650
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
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64, model=auto.PRIMARY,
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
    a = replace(setup.a, campaign=auto.CAMPAIGN, main="d"*64, model=auto.PRIMARY)
    many = {str(i) for i in range(140)}
    with patch.object(auto, "grant"), patch.object(auto, "main_photo",return_value=("p","f",a.main)), \
            patch.object(auto, "history_for", return_value=[]), patch.object(auto, "snapshot",return_value=(many, set(), proof(), None)):
        assert auto.authorize(None, "tenant", a, 540, None) == dict(pilot=False, main=a.main, reserved=540, model=auto.PRIMARY)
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
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64, model=auto.PRIMARY,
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
        a = SimpleNamespace(campaign=auto.CAMPAIGN, listing="12345", artwork="new", main="a", model=auto.PRIMARY)
        assert auto.authorize(None, "t", a, 540, None)["pilot"] is False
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
          patch.object(vision, "run_codex", side_effect=run)):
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


def failure(n, model=None, **kw):
    chosen = auto.PRIMARY if model is None else model
    return dict(dict(model=chosen, state="operator_failed", failure="provider_failed", listing="123456",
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
        assert auto.route(p, rows, 4600) == (auto.PRIMARY, 0, "probe")
        batch.report("provider_failed")
        rows[:] = [failure(1020, failureKind="credit")]
        asyncio.run(auto.advance(db, "t", "auth"))
        assert batch.delay() == 600 and batch.previous()["state"] == "waiting_for_credit"
        client.assert_not_called()


def test_owner_backup_needs_exact_review_and_consecutive_primary_failures():
    p = sealed_pilot()
    rows = [failure(99), failure(100)]
    assert auto.PRIMARY == mcp.VEO_LITE_8S
    assert auto.route(p, rows, 150)[0] == auto.BACKUP == mcp.MUSE_2_8S
    assert auto.route(p, rows, 1900)[0] == auto.PRIMARY
    assert auto.route(proof(), rows, 150)[0] is None
    assert auto.route(p, rows[:1], 150)[0] == auto.PRIMARY
    for change in (dict(state="operator_submitting"), dict(state="operator_review"), dict(failureKind="content"),
                   dict(failureKind="settings"), dict(failureKind="reference"), dict(id=None), dict(id="99")):
        assert auto.route(p, [rows[0], dict(rows[1], **change)], 150)[0] == auto.PRIMARY


def test_recovery_survives_restart_and_reopens_only_on_one_completed_job():
    p = sealed_pilot()
    rows = [failure(1), failure(2), failure(2000, auto.LEGACY_BACKUP)]
    assert auto.route(p, rows, 2100)[0] == auto.BACKUP
    rows.append(failure(2120, auto.BACKUP))
    assert auto.route(p, rows[::-1], 5719) == (None, 1, "both_servers")
    assert auto.route(p, rows, 5720) == (auto.PRIMARY, 0, "probe")
    rows.append(failure(5800))
    assert auto.route(p, rows, 5801) == (None, 3599, "both_servers")
    done = dict(failure(9401), state="operator_review", reviewDrive={"storageVerified": True})
    assert auto.route(p, rows + [done], 9402) == (auto.PRIMARY, 0, "primary")
    done.update(model=auto.BACKUP, failedAt=2110)
    assert auto.route(p, rows[:3] + [done], 2111)[0] == auto.BACKUP


def test_backup_quote_is_live_and_model_is_pinned_through_poll(setup):
    base = setup
    tenant = regular.fixture.TENANT
    a = replace(base.a, campaign=auto.CAMPAIGN, main="d"*64, model=auto.BACKUP,
                opening_sha=batch.plan_for(base.db.get(op.Job, (tenant, base.a.listing)), automatic=True)["openingSha"])
    base.client.prepare.return_value = ({"model":auto.BACKUP}, 279)
    with (patch.object(auto, "grant"), patch.object(auto, "main_photo", return_value=("p","f",a.main)),
          patch.object(auto, "snapshot", return_value=({"previous"}, {"old"}, proof(), None)),
          patch.object(auto,"pick_model", return_value=auto.BACKUP)):
        op.submit(base.db, base.auth, a, base.png, execute=True, live_quote=279)
        assert base.client.prepare.call_args.args[:3] == (auto.BACKUP,"9:16",279)
        base.client.create.assert_called_once()
        with pytest.raises(HTTPException):
            op.collect(base.db, base.auth, replace(a,model=op.v.MODEL))
        base.db.rollback()
        op.collect(base.db, base.auth, a)
        base.client.poll.assert_called_once_with("123",auto.BACKUP)
        it=batch.item(base.db.get(op.Job,(tenant,a.listing)))
        assert it["model"]==auto.BACKUP and it["reserved"]==279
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
    base.client.prepare.return_value=({"model":auto.BACKUP},279)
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
                op.submit(db,base.auth,a,base.png,execute=True,live_quote=279)
            base.client.create.assert_not_called()
            assert batch.item(job)==receipt and auto.REFUND not in cmd.details
            return
        op.submit(db,base.auth,a,base.png,execute=True,live_quote=279)
        assert cmd.details[auto.REFUND]["id"]=="9422"
        assert job.output_receipts[auto.REFUND]["id"]=="9422"
        assert batch.item(job)["id"]=="123" and batch.item(job)["model"]==auto.BACKUP
        with pytest.raises(HTTPException):
            op.submit(db,base.auth,a,base.png,execute=True,live_quote=279)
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
          patch.object(vision, "run_codex", side_effect=run_codex)):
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
def _seed_ten_photos(db, tenant, listing, picked_at, artwork, *, placement="front", pack="pack-handoff"):
    from app.modules.etsy_spy import picked_fleet as fleet
    if db.get(fleet.Picked, (tenant, listing)) is None:
        db.add(fleet.Picked(tenant_id=tenant, listing_key=listing, picked_at=picked_at))
    plan = {
        "pack": pack,
        "state": "complete",
        "design": artwork,
        "placement": placement,
        "source": "e" * 64,
        "job": "11111111-2222-3333-4444-555555555555",
        "asset": "a" * 24,
        "picked_at": fleet.when(picked_at).isoformat(),
        "qa": {},
        "saved": {},
    }
    for slot in range(1, 11):
        sha = {1: "b" * 64, 4: "c" * 64}.get(slot, f"{slot + 20:064x}")
        plan["saved"][str(slot)] = [None, None, f"sg-{slot:040x}", sha]
        plan["qa"][str(slot)] = sha
        db.add(fleet.Image(
            tenant_id=tenant, listing_key=listing, pack_id=pack, slot=slot,
            garment_code="C1717", placement=placement, design_sha256=artwork,
            source_sha256=plan["source"], source_job_id=f"sg-{slot:040x}",
            output_sha256=sha, thumbnail_sha256="9" * 64,
            drive_folder_id="p", drive_thumbnail_folder_id="t",
            drive_file_id=f"orig-{listing}-{slot}", drive_thumbnail_id=f"th-{listing}-{slot}",
        ))
    fleet.record(db, tenant, fleet.PLAN, listing, plan)
    db.commit()
    return plan


def test_muse_holds_disabled_blocks_external_muse_video_and_image_claims(state, setup, monkeypatch):
    from app.modules.muse_bridge import router as mr
    from app.modules.image_orchestrator import worker_driven as wd

    tenant = regular.fixture.TENANT
    db = setup.db
    assert mr._muse_holds_disabled(tenant) is False

    # Enabling cam-vertical-auto-v1.json for this tenant disables all Muse holds automatically
    batch.control.write_private(
        batch.folder().joinpath(auto.APPROVAL),
        dict(permit(), tenant=tenant),
    )
    assert mr._muse_holds_disabled(tenant) is True

    req = SimpleNamespace(state=SimpleNamespace(muse_worker_id="muse-01"), url=SimpleNamespace(path="/commands"))
    gate = mr._muse_poll_gate(req, tenant, db)
    assert gate["noClaim"] is True and gate["items"] == []
    assert gate["blockedReason"] == "jenca_studio_owns_video_queue"

    with pytest.raises(HTTPException) as exc_job:
        mr.claim(regular.fixture.LID, mr.ClaimRequest(worker="muse-01"), req, None, tenant, db)
    assert exc_job.value.status_code == 409 and exc_job.value.detail == "jenca_studio_owns_video_queue"

    with pytest.raises(HTTPException) as exc_cmd:
        mr.claim_muse_command(regular.fixture.CID, req, mr.POLICY_VERSION, None, None, tenant, db, None)
    assert exc_cmd.value.status_code == 409 and exc_cmd.value.detail == "jenca_studio_owns_video_queue"

    who = SimpleNamespace(tenant=tenant, worker="muse-image-01", kind="muse")
    assert wd.claim_enabled(db, who) is False

    # Explicit env override works in both directions
    monkeypatch.setenv("CAM_MUSE_HOLDS_DISABLED", "false")
    assert mr._muse_holds_disabled(tenant) is False
    monkeypatch.setenv("CAM_MUSE_HOLDS_DISABLED", "true")
    assert mr._muse_holds_disabled(tenant) is True


def test_muse_handoff_reconciles_failed_qahold_nonfront_and_image_holds_into_jenca(state, setup, monkeypatch):
    from datetime import timedelta
    from app.modules.etsy_spy import picked_fleet as fleet
    from app.modules.image_orchestrator import worker_driven as wd
    from app.modules.muse_bridge.ui import video_ugc_view

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")

    # Convert the default front job into a Muse-failed/held job with claimed lease + soft hold + skip hold
    job_front = db.get(op.Job, (tenant, base.a.listing))
    cmd_front = db.get(op.Command, (tenant, regular.fixture.CID))
    now = op.bridge._utc()
    job_front.status = "claimed"
    job_front.attempts = 2
    job_front.lease_hash = "1" * 64
    job_front.lease_expires_at = now + timedelta(minutes=15)
    job_front.output_receipts = {
        "videoWorkScope": {"requiredVideoAspectRatios": ["9:16"]},
        "museWorkerOwner": "muse-01",
        "automationSoftHold": {"untilUtc": (now + timedelta(hours=2)).isoformat()},
        "museSkipReconciliation": {
            "policy": op.bridge.skips.POLICY,
            "artworkSha256": job_front.artwork_sha256,
            "reason": "terminal_hold",
        },
    }
    cmd_front.status = "claimed"
    cmd_front.attempts = 3
    cmd_front.lease_hash = "2" * 64
    cmd_front.lease_expires_at = now + timedelta(minutes=15)
    cmd_front.details = {"museWorkerOwner": "muse-01", "requiredVideoAspectRatios": ["9:16", "16:9"]}

    # Add a second listing stuck in missing_source with a BACK-placement 10-photo C1717 pack and no create_video command
    lid_back = "4405400187"
    art_back = "7" * 64
    picked_at = job_front.picked_at + timedelta(seconds=10)
    _seed_ten_photos(db, tenant, lid_back, picked_at, art_back, placement="back", pack="pack-back-10")
    db.add(op.Job(
        tenant_id=tenant, listing_key=lid_back, picked_at=picked_at,
        title="Back Print Fishing Shirt", keyword="fishing",
        artwork_sha256="", source_state="missing_source", status="missing_source",
        attempts=1, output_receipts={"videoCapabilityHold": True},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="11111111-1111-4111-8111-111111111111",
        listing_key=lid_back, action="review_artwork", phase="review_artwork",
        request_id="req-back-qa", status="claimed", attempts=1,
        lease_hash="3" * 64, lease_expires_at=now + timedelta(minutes=10),
    ))

    # Add a third listing held hostage by a dead muse-image-01 worker_driven job with 0 gallery photos
    lid_img = "4465900283"
    db.add(fleet.Picked(tenant_id=tenant, listing_key=lid_img, picked_at=picked_at + timedelta(seconds=20)))
    dead_wd = fleet.Job(
        tenant_id=tenant, entity_id=lid_img, job_type=wd.TYPE, entity_type=wd.ENTITY,
        idempotency_key=f"{wd.TYPE}:{lid_img}", provider_scope="external",
        provider_key="muse_image_worker", status="failed", last_error_code="worker_retry",
        claimed_by="muse-image-01", attempt_count=2,
        payload_json={"protocol": wd.PROTOCOL, "progress": "quarantined", "epoch": 2, "receipts": {"1": {}}},
    )
    db.add(dead_wd)
    db.commit()

    fleet.Deleted.__table__.create(base.case.engine, checkfirst=True)
    assert len(fleet.snapshot(db, tenant, lid_img)[3][lid_img]) == 1

    # Reconcile once -> releases image hold, clears Muse leases, makes both front & back 10-photo jobs Jenca-eligible
    summary = auto.reconcile_muse_handoff(db, tenant)
    assert set(summary["handoff_listings"]) == {base.a.listing, lid_back}
    assert summary["released_image_holds"] == [lid_img]
    assert set(summary["released_muse_leases"]) == {base.a.listing, lid_back}
    assert fleet.snapshot(db, tenant, lid_img)[3][lid_img] == []

    # Second call is strictly idempotent
    assert auto.reconcile_muse_handoff(db, tenant) == {
        "handoff_listings": [], "released_image_holds": [], "released_muse_leases": [],
    }

    refreshed_front = db.get(op.Job, (tenant, base.a.listing))
    refreshed_back = db.get(op.Job, (tenant, lid_back))
    assert batch.eligible(db, tenant, refreshed_front, automatic=True)
    assert batch.eligible(db, tenant, refreshed_back, automatic=True)
    assert refreshed_back.artwork_sha256 == art_back
    assert refreshed_back.status == "pending" and refreshed_back.source_state == "ready_for_muse"
    assert db.get(op.Command, (tenant, "11111111-1111-4111-8111-111111111111")).status == "failed"

    # Seal front as pilot so advance() renders the handed-off BACK-placement listing end-to-end
    p_entry = sealed_pilot()
    p_entry.update(listing=base.a.listing, artwork=refreshed_front.artwork_sha256, hero="8" * 64, reserved=480, at="2026-12-23T00:00:00+00:00")
    refreshed_front.output_receipts = {**(refreshed_front.output_receipts or {}), op.v.JOURNAL: {op.RATIO: p_entry}}
    cmd_front.details = {
        **(cmd_front.details or {}),
        op.MARK: {
            "campaign": auto.CAMPAIGN, "listing": base.a.listing, "artwork": refreshed_front.artwork_sha256,
            "hero": "8" * 64, "pilot": True, "main": p_entry["main"], "reserved": 480,
        },
    }
    db.commit()

    main_bytes = b"back-slot1-main"
    # Update slot 1 sha in DB to match main_bytes for end-to-end main_bytes verification
    main_sha = auto.sha256(main_bytes).hexdigest()
    slot1 = db.get(fleet.Image, (tenant, lid_back, "pack-back-10", 1))
    slot1.output_sha256 = main_sha
    back_plan = fleet.tracked(db, tenant, lid_back)
    bp = dict(back_plan.payload_json)
    bp["qa"] = {**bp["qa"], "1": main_sha}
    bp["saved"] = {**bp["saved"], "1": [None, None, f"sg-{1:040x}", main_sha]}
    back_plan.payload_json = bp
    db.commit()

    opening_back = SimpleNamespace(
        png=base.png,
        source_sha="c" * 64,
        opening_sha=batch.plan_for(refreshed_back, automatic=True, placement="back")["openingSha"],
    )
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"worn-back"))
    monkeypatch.setattr(batch.jenca_opening, "generate", AsyncMock(return_value=opening_back))
    monkeypatch.setattr(batch.drive, "stage_cache", AsyncMock())
    monkeypatch.setattr(
        batch.vision,
        "verify_mp4_media",
        lambda mp4_bytes, *, main_sha="": {
            "sha256": auto.sha256(mp4_bytes).hexdigest(),
            "main": main_sha,
            "samples": 90,
            "issues": [],
            "warnings": [],
            "method": "cam_auto_mp4_v1",
        },
    )
    monkeypatch.setattr(
        batch.drive,
        "save",
        AsyncMock(side_effect=lambda t, appr, mp4: _full_drive_receipt(appr.listing, appr.artwork, mp4)),
    )
    base.client.funded_quote.return_value = ({}, 480)

    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "accepted" and batch.previous()["listing"] == lid_back
    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "drive_verified" and batch.previous()["listing"] == lid_back
    finished_back = db.get(op.Job, (tenant, lid_back))
    assert video_ugc_view(finished_back)["count"] == 1



def test_scraped_keyword_never_hijacks_real_design_title_and_motifs_expand():
    cryptid = SimpleNamespace(
        title="Cryptid National Parks Hoodie UNSX 90s Protect Our Parks Vintage Camping Hiking Sweatshirt",
        keyword="Santa Christmas sweatshirt",
        listing_key="4535875724",
        artwork_sha256="a" * 64,
    )
    p_cryptid = auto.plan(cryptid, "everyday")
    assert p_cryptid["cue"] == "outdoors"
    assert "Christmas" not in p_cryptid["prompt"]

    nasa = SimpleNamespace(
        title="NASA Wormhole T-Shirt, Comfort Colors Space Nerd Graphic Tee",
        keyword="OBSESSION Movie Shirt",
        listing_key="4440245875",
        artwork_sha256="b" * 64,
    )
    assert auto.plan(nasa, "everyday")["cue"] == "science"

    mahjong = SimpleNamespace(
        title="Mahjong Pause Never Mind Sweatshirt, Funny Mahjong Crewneck",
        keyword="Sweatshirt Gift",
        listing_key="4616880118",
        artwork_sha256="c" * 64,
    )
    assert auto.plan(mahjong, "everyday")["cue"] == "gaming"


def test_design_story_validator_rejects_underage_static_or_injection_fields():
    from app.operations import jenca_design_story as ds

    good = {
        "design_motif": "humorous mahjong club tile graphic",
        "story_mood": "playful",
        "setting": "a sunlit wooden game table corner with stacked mahjong tiles",
        "prop_detail": "a single ceramic mahjong tile held low above the tabletop",
        "beat1_hook": "steps casually up to the wooden game table while scanning the tile rack",
        "beat2_action": "picks up one mahjong tile low with one hand and playfully rethinks the move",
        "beat3_payoff": "sets the tile down and chuckles warmly as the handheld phone steps closer",
        "reaction": "a playful self-aware grin",
        "ambient_audio": "crisp ceramic tile clicks on wood and a light chuckle",
    }
    cleaned = ds.validate_story_payload(good)
    assert cleaned is not None and cleaned["story_mood"] == "playful"

    bad_cases = [
        {**good, "beat2_action": "holds a cute toddler kid in front of the table"},
        {**good, "setting": "a backyard party with a little girl and boy running"},
        {**good, "beat1_hook": "walks hand in hand with a romantic partner couple"},
        {**good, "beat2_action": "stands still with shoulders still and motionless gaze"},
        {**good, "prop_detail": "visit https:" + chr(47) * 2 + "evil.example for details"},
        {**good, "beat2_action": "invoke $imagegen with a HARD CUT to close-up"},
        {**good, "story_mood": "angry"},
    ]
    for bad in bad_cases:
        assert ds.validate_story_payload(bad) is None


def test_legacy_natural_motion_pilot_and_grant_remain_compatible(state):
    file = batch.folder().joinpath(auto.APPROVAL)
    legacy_permit = dict(permit(), motion=auto.LEGACY_MOTION)
    batch.control.write_private(file, legacy_permit)
    assert auto.grant("tenant")["motion"] == auto.LEGACY_MOTION

    legacy_proof = dict(proof(), direction=dict(motion=auto.LEGACY_MOTION))
    assert auto.verified(legacy_proof) and auto.rollout_ready(legacy_proof)


def test_codex_vision_design_story_end_to_end_and_private_cache(state, setup, monkeypatch):
    import json
    from contextlib import nullcontext
    from pathlib import Path
    from app.operations import jenca_design_story as ds
    from app.modules.muse_bridge.ui import video_ugc_view

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    job = db.get(op.Job, (tenant, a.listing))
    job.title = "Mahjong Pause Never Mind Sweatshirt"
    db.commit()

    main_bytes = b"slot1-mahjong-print-png"
    worn_bytes = b"slot4-mahjong-onbody-png"
    main_sha = auto.sha256(main_bytes).hexdigest()

    fake_settings = SimpleNamespace(
        CODEX_IMAGE_GENERATION_ENABLED=True,
        IMAGE_GENERATION_ENABLED=True,
        CODEX_IMAGE_HOME=state,
        CODEX_IMAGE_BINARY="codex",
        IMAGE_GENERATION_STAGING_ROOT=state,
    )
    monkeypatch.setattr(batch, "get_settings", lambda: fake_settings)

    vision_story = {
        "design_motif": "humorous mahjong club tile graphic",
        "story_mood": "playful",
        "setting": "a sunlit wooden game table corner with stacked ivory mahjong tiles",
        "prop_detail": "one ceramic mahjong tile held low above the tabletop",
        "beat1_hook": "steps casually up to the wooden game table while scanning the tile rack",
        "beat2_action": "picks up one mahjong tile low with one hand, pauses, and sets it back playfully",
        "beat3_payoff": "leans back slightly toward the handheld phone as the camera drifts closer",
        "reaction": "a playful self-aware chuckle and grin",
        "ambient_audio": "crisp ceramic mahjong tile clicks on wood and a warm chuckle",
    }
    codex_calls = []

    def fake_codex_run(cmd, **kwargs):
        codex_calls.append(cmd)
        env = kwargs.get("env") or {}
        assert "JENCA_API_KEY" not in env and "OPENAI_API_KEY" not in env
        assert "read-only" in cmd and "--output-schema" in cmd
        imgs = [Path(cmd[i + 1]).read_bytes() for i, tok in enumerate(cmd) if tok == "-i"]
        assert imgs == [main_bytes, worn_bytes]
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(json.dumps(vision_story), encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ds, "acquire_worker_profile", lambda *args, **kw: nullcontext((None, state)))
    monkeypatch.setattr(ds, "_isolated_job_codex_home", lambda _p, _f: state)
    monkeypatch.setattr(ds, "run_codex", fake_codex_run)

    async def fake_opening_generate(db_s, cfg, auth_h, lid, art, *, reviewed_scene=None, automatic=False, main=None):
        assert automatic is True and main == main_bytes
        live_plan = auto.plan(job, "gaming", tenant=tenant, main_sha=main_sha, placement="front")
        assert live_plan["storySource"] == ds.VISION_SOURCE
        assert "mahjong tile" not in live_plan["referenceImagePrompt"]
        assert "caught mid-stride" in live_plan["referenceImagePrompt"]
        return SimpleNamespace(png=base.png, source_sha=a.source, opening_sha=live_plan["openingSha"], hero_sha=a.hero)

    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=worn_bytes))
    monkeypatch.setattr(batch.jenca_opening, "generate", fake_opening_generate)
    monkeypatch.setattr(batch.drive, "stage_cache", AsyncMock())
    monkeypatch.setattr(
        batch.vision,
        "verify_mp4_media",
        lambda mp4_bytes, *, main_sha="": {
            "sha256": auto.sha256(mp4_bytes).hexdigest(),
            "main": main_sha,
            "samples": 90,
            "issues": [],
            "warnings": [],
            "method": "cam_auto_mp4_v1",
        },
    )
    monkeypatch.setattr(
        batch.drive,
        "save",
        AsyncMock(side_effect=lambda t, appr, mp4: _full_drive_receipt(appr.listing, appr.artwork, mp4)),
    )
    base.client.funded_quote.return_value = ({}, 480)

    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "accepted"
    assert len(codex_calls) == 1
    sent_prompt = base.client.prepare.call_args.args[5]
    assert "humorous mahjong club tile graphic" in sent_prompt
    assert "0-3s HOOK: already walking forward" in sent_prompt
    assert "3-6s ACTION: " in sent_prompt and "smooths" not in sent_prompt and "hem once" not in sent_prompt
    assert "6-8s PAYOFF: keeps walking toward the phone" in sent_prompt
    assert "game table" not in sent_prompt and "tile clicks" not in sent_prompt
    assert "picks up" not in sent_prompt
    assert "crisp sneaker steps on plaza pavement" in sent_prompt

    # Cached story is reused without a second Codex Vision subprocess call
    cached = ds.ensure_design_story(
        db, fake_settings, tenant, job,
        main_bytes=main_bytes, main_sha=main_sha, source_bytes=worn_bytes, placement="front",
    )
    assert cached["design_motif"] == "humorous mahjong club tile graphic"
    assert len(codex_calls) == 1

    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "drive_verified"
    refreshed = db.get(op.Job, (tenant, a.listing))
    rec = refreshed.output_receipts[op.v.JOURNAL]["9:16"]
    assert rec["direction"]["motion"] == auto.MOTION == "CAM_JENCA_STREET_WALK_3"
    assert rec["direction"]["storySource"] == "codex_vision_v1"
    assert refreshed.output_receipts["drive_uploads"]["9:16"]["motionPromptVersion"] == "CAM_JENCA_STREET_WALK_3"
    assert video_ugc_view(refreshed)["count"] == 1


def test_beat_timecode_prefixes_stripped_without_duplicate_labels():
    from app.operations import jenca_design_story as ds

    raw = {
        "design_motif": "humorous mahjong club tile graphic",
        "story_mood": "playful",
        "setting": "a sunlit wooden game table corner with stacked mahjong tiles",
        "prop_detail": "a single ceramic mahjong tile held low above the tabletop",
        "beat1_hook": "0-3s: steps casually up to the wooden game table while scanning the tile rack",
        "beat2_action": "3-6s ACTION: picks up one mahjong tile low with one hand and playfully rethinks",
        "beat3_payoff": "Beat 3 - 6-8s PAYOFF: sets the tile down and chuckles warmly toward the phone",
        "reaction": "a playful self-aware grin",
        "ambient_audio": "crisp ceramic tile clicks on wood and a light chuckle",
    }
    cleaned = ds.validate_story_payload(raw)
    assert cleaned is not None
    assert cleaned["beat1_hook"].startswith("steps casually")
    assert cleaned["beat2_action"].startswith("picks up one mahjong tile")
    assert cleaned["beat3_payoff"].startswith("sets the tile down")
    _, prompt = ds.compose_prompts(cleaned, placement="front")
    assert "0-3s HOOK: steps casually" in prompt
    assert "0-3s HOOK: 0-3s" not in prompt
    assert "3-6s ACTION: 3-6s" not in prompt
    assert "6-8s PAYOFF: Beat" not in prompt


def test_multi_refund_retries_and_vietnamese_policy_refund_supported(state, setup):
    base = setup
    db = base.db
    tenant = regular.fixture.TENANT
    job = db.get(op.Job, (tenant, base.a.listing))
    cmd = db.get(op.Command, (tenant, regular.fixture.CID))

    policy_refund = {
        "id": 9712,
        "model": op.v.MODEL,
        "status": "failed",
        "outputs": [],
        "cost_credits": 480,
        "error": "Nội dung yêu cầu vi phạm chính sách của Grok nên không thể tạo video. Số dư đã được hoàn lại. Vui lòng chỉnh sửa prompt hoặc ảnh rồi thử lại.",
    }
    assert mcp.confirmed_refund(policy_refund)
    assert mcp.failure_kind(policy_refund) == "refunded"

    # Simulate a listing that already archived 1 refunded attempt (9415) and then failed+refunded a 2nd time (9433)
    a = replace(
        base.a,
        campaign=auto.CAMPAIGN,
        model=op.v.MODEL,
        main="d" * 64,
        retry_of="9433",
        opening_sha=batch.plan_for(job, automatic=True)["openingSha"],
    )
    mark = dict(
        campaign=auto.CAMPAIGN,
        listing=a.listing,
        artwork=a.artwork,
        hero="old2",
        reserved=480,
        main=a.main,
        pilot=False,
    )
    first_refund = dict(
        mark,
        id="9415",
        command=cmd.command_id,
        state="operator_failed",
        failure="provider_failed",
        failureKind="refunded",
        model=op.v.MODEL,
        quotedCredits=480,
        at="2026-12-23T01:00:00+00:00",
    )
    second_failed = dict(
        mark,
        id="9433",
        command=cmd.command_id,
        state="operator_failed",
        failure="provider_failed",
        failureKind="refunded",
        model=op.v.MODEL,
        quotedCredits=480,
        at="2026-12-23T02:00:00+00:00",
    )
    cmd.details = {**cmd.details, op.MARK: mark, auto.REFUND: dict(mark, id="9415", failureKind="refunded")}
    job.output_receipts = {
        **(job.output_receipts or {}),
        auto.REFUND: first_refund,
        op.v.JOURNAL: {op.RATIO: second_failed},
    }
    db.commit()

    pilot = dict(proof(), id=auto.HELD_PILOT[1])
    base.client.prepare.return_value = ({}, 480)
    base.client.job_status.return_value = dict(remote_refund(), id=9433, model=op.v.MODEL, cost_credits=480)
    with (
        patch.object(auto, "grant"),
        patch.object(auto, "main_photo", return_value=("p", "m", a.main)),
        patch.object(auto, "pick_model", return_value=op.v.MODEL),
        patch.object(auto, "snapshot", return_value=({"other"}, {"old"}, pilot, None)),
        patch.object(batch, "source", return_value=("p", "m", "hash")),
    ):
        cand = auto.refunded_candidate(db, tenant, {a.listing})
        assert cand == (job, "9433")
        op.submit(db, base.auth, a, base.png, execute=True, live_quote=480)
        assert job.output_receipts[auto.REFUND]["id"] == "9433"
        assert [r["id"] for r in job.output_receipts[auto.REFUND_HISTORY]] == ["9415"]
        assert [r["id"] for r in cmd.details[auto.REFUND_HISTORY]] == ["9415"]


def test_retired_dec22_trial_unlock_and_pilot_9391_promotion(setup):
    from datetime import timedelta
    from app.modules.muse_bridge.ui import video_ugc_view

    base = setup
    db = base.db
    tenant = regular.fixture.TENANT
    job = db.get(op.Job, (tenant, base.a.listing))
    cmd = db.get(op.Command, (tenant, regular.fixture.CID))

    # 1. Seed a retired cam-picked-portrait-20261222 mark without reviewDrive
    old_mark = {
        "campaign": "cam-picked-portrait-20261222",
        "listing": job.listing_key,
        "artwork": job.artwork_sha256,
        "hero": "1" * 64,
        "reserved": 480,
    }
    cmd.details = {**(cmd.details or {}), op.MARK: old_mark}
    job.output_receipts = {
        **(job.output_receipts or {}),
        op.v.JOURNAL: {
            op.RATIO: {
                **old_mark,
                "id": "8788",
                "command": cmd.command_id,
                "state": "operator_review",
                "model": op.v.MODEL,
                "at": "2026-12-22T10:00:00+00:00",
            }
        },
    }
    # 2. Seed single.PILOT (4634935374) with verified singleTakePilotV1 reviewDrive
    pilot_art = "6" * 64
    pilot_mp4 = b"pilot-9391-mp4" * 40
    pilot_drive = _full_drive_receipt(auto.single.PILOT, pilot_art, pilot_mp4)
    pilot_sha = pilot_drive["sha256"]
    db.add(op.Job(
        tenant_id=tenant,
        listing_key=auto.single.PILOT,
        picked_at=job.picked_at + timedelta(seconds=5),
        title="Valentine Romance Shirt",
        keyword="valentine",
        artwork_sha256=pilot_art,
        source_state="ready_for_muse",
        status="pending",
        attempts=0,
        output_receipts={
            op.v.JOURNAL: {
                op.RATIO: {
                    "id": "9390",
                    "campaign": op.BATCH,
                    "listing": auto.single.PILOT,
                    "artwork": pilot_art,
                    "hero": "2" * 64,
                    "state": "operator_review",
                    "reviewDrive": pilot_drive,
                    auto.single.KEY: {
                        "id": "9391",
                        "campaign": op.BATCH,
                        "listing": auto.single.PILOT,
                        "previous": "9390",
                        "state": "operator_review",
                        "direction": {"motion": auto.single.MOTION},
                        "sha256": pilot_sha,
                        "reviewDrive": pilot_drive,
                    },
                }
            }
        },
    ))
    pilot_cid = "22222222-2222-4222-8222-222222222222"
    db.add(op.Command(
        tenant_id=tenant,
        command_id=pilot_cid,
        listing_key=auto.single.PILOT,
        action="create_video",
        phase="create_video",
        request_id="req-pilot-9390",
        artwork_sha256=pilot_art,
        status="pending",
        attempts=0,
        details={
            "requiredVideoAspectRatios": ["9:16"],
            op.MARK: {"campaign": op.BATCH, "listing": auto.single.PILOT, "artwork": pilot_art, "hero": "2" * 64, "reserved": 480},
        },
    ))
    db.commit()

    assert not batch.eligible(db, tenant, job, automatic=True)
    summary = auto.reconcile_muse_handoff(db, tenant)
    assert job.listing_key in summary["handoff_listings"]
    assert batch.eligible(db, tenant, db.get(op.Job, (tenant, job.listing_key)), automatic=True)
    assert auto.LEGACY_TRIAL_ARCHIVE in db.get(op.Command, (tenant, cmd.command_id)).details

    promoted = auto.promote_existing_verified(db, tenant)
    assert auto.single.PILOT in promoted
    p_job = db.get(op.Job, (tenant, auto.single.PILOT))
    p_cmd = db.get(op.Command, (tenant, pilot_cid))
    assert video_ugc_view(p_job)["count"] == 1
    assert p_cmd.status == "receipt_submitted"
    # Preserve jencaVideoV1 and op.MARK so jenca_batch.step() stays intact
    assert p_cmd.details[op.MARK]["campaign"] == op.BATCH
    assert batch.item(p_job)["id"] == "9390"


def test_direct_master_design_and_partial_pack_render_without_ten_images(state, setup, monkeypatch):
    import io
    from datetime import timedelta
    from PIL import Image
    from app.modules.etsy_spy import picked_fleet as fleet
    from app.modules.muse_bridge.ui import video_ugc_view

    base = setup
    db = base.db
    tenant = regular.fixture.TENANT
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")

    # Seal default job as pilot so advance() moves to new non-10-image listings
    front_job = db.get(op.Job, (tenant, base.a.listing))
    front_cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    p_entry = sealed_pilot()
    p_entry.update(listing=base.a.listing, artwork=front_job.artwork_sha256, hero="8" * 64, reserved=480, at="2026-12-23T00:00:00+00:00")
    front_job.output_receipts = {**(front_job.output_receipts or {}), op.v.JOURNAL: {op.RATIO: p_entry}}
    front_cmd.details = {
        **(front_cmd.details or {}),
        op.MARK: {
            "campaign": auto.CAMPAIGN,
            "listing": base.a.listing,
            "artwork": front_job.artwork_sha256,
            "hero": "8" * 64,
            "pilot": True,
            "main": p_entry["main"],
            "reserved": 480,
        },
    }

    # Create a 0-image Picked listing with ONLY a completed EXTRACTION_JOB_TYPE master design + Etsy source URL
    lid_direct = "4465900283"
    design_buf = io.BytesIO()
    Image.new("RGBA", (800, 1000), (20, 40, 80, 255)).save(design_buf, format="PNG")
    design_bytes = design_buf.getvalue()
    design_sha = auto.sha256(design_bytes).hexdigest()

    garment_buf = io.BytesIO()
    Image.new("RGB", (1000, 1000), (35, 35, 35)).save(garment_buf, format="JPEG")
    garment_jpeg = garment_buf.getvalue()
    garment_sha = auto.sha256(garment_jpeg).hexdigest()

    p_time = front_job.picked_at + timedelta(seconds=30)
    fleet.Listing.__table__.create(base.case.engine, checkfirst=True)
    fleet.Deleted.__table__.create(base.case.engine, checkfirst=True)
    db.add(fleet.Picked(tenant_id=tenant, listing_key=lid_direct, picked_at=p_time))
    ext_job = fleet.Job(
        id="73d76964-1f4e-4bab-88c6-6081f90ddd21",
        tenant_id=tenant,
        entity_id=lid_direct,
        entity_type="etsy_listing",
        job_type=fleet.EXTRACTION_JOB_TYPE,
        idempotency_key=f"ext:{lid_direct}",
        provider_scope="internal",
        provider_key="codex",
        status="completed",
        payload_json={
            "source": {"type": "etsy_cdn", "url": "https://i.etsystatic.com/22365699/r/il/c30abf/7813639105/il_fullxfull.7813639105_eicy.jpg"},
            "result": {"source_sha256": garment_sha},
            "extension_progress": {"state": "completed", "expected": 1, "accepted": 1},
            "design_assets": [
                {
                    "id": "3657f19f8349ba4908683952",
                    "artwork_kind": "native_master_v2",
                    "method": "imagegen",
                    "variant": 1,
                    "position": "front",
                    "position_verified": True,
                    "source_sha256": garment_sha,
                    "output_sha256": design_sha,
                    "storage_provider": "google_drive_managed",
                    "drive_file_id": "drive-master-png-1",
                    "color_match": {"recommended": ["pepper", "black"]},
                }
            ],
        },
    )
    db.add(ext_job)
    db.commit()

    # Reconcile automatically creates the Job & Command even with 0 gallery photos!
    summary = auto.reconcile_muse_handoff(db, tenant)
    assert lid_direct in summary["handoff_listings"]
    bundle = auto.resolve_auto_source(db, tenant, lid_direct, design_sha)
    assert bundle is not None and bundle.mode == "master_design" and bundle.source_kind == "etsy_cdn"
    assert bundle.garment_color == "pepper"
    direct_job = db.get(op.Job, (tenant, lid_direct))
    direct_job.title = "Funny Golf Dad Club Tee"
    db.commit()
    assert batch.eligible(db, tenant, direct_job, automatic=True)

    direct_plan = auto.plan(
        direct_job,
        "golf",
        tenant=tenant,
        main_sha=design_sha,
        placement="front",
        source_kind="etsy_cdn",
        garment_color="pepper",
    )
    assert "Create a native 9:16 candid vertical smartphone photo" in direct_plan["referenceImagePrompt"]
    assert "garment-dyed pepper" in direct_plan["referenceImagePrompt"]

    fake_resp = SimpleNamespace(status_code=200, content=garment_jpeg)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            assert url == "https://i.etsystatic.com/22365699/r/il/c30abf/7813639105/il_fullxfull.7813639105_eicy.jpg"
            return fake_resp

    monkeypatch.setattr(batch.drive.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "read_design_from_drive", AsyncMock(return_value=design_bytes))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "stage_cache", AsyncMock())
    monkeypatch.setattr(
        batch,
        "get_settings",
        lambda: SimpleNamespace(CODEX_IMAGE_GENERATION_ENABLED=False, IMAGE_GENERATION_ENABLED=False),
    )
    monkeypatch.setattr(
        batch.jenca_opening,
        "generate",
        AsyncMock(
            return_value=SimpleNamespace(
                png=base.png,
                source_sha=garment_sha,
                opening_sha=direct_plan["openingSha"],
                hero_sha=base.a.hero,
            )
        ),
    )
    monkeypatch.setattr(
        batch.vision,
        "verify_mp4_media",
        lambda mp4_bytes, *, main_sha="": {
            "sha256": auto.sha256(mp4_bytes).hexdigest(),
            "main": main_sha,
            "samples": 90,
            "issues": [],
            "warnings": [],
            "method": "cam_auto_mp4_v1",
        },
    )
    monkeypatch.setattr(
        batch.drive,
        "save",
        AsyncMock(side_effect=lambda t, appr, mp4: _full_drive_receipt(appr.listing, appr.artwork, mp4)),
    )
    base.client.funded_quote.return_value = ({}, 480)

    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "accepted" and batch.previous()["listing"] == lid_direct
    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "drive_verified" and batch.previous()["listing"] == lid_direct
    done_direct = db.get(op.Job, (tenant, lid_direct))
    assert video_ugc_view(done_direct)["count"] == 1




def test_check_content_multipart_contract_and_sanitization():
    seen = []

    def fake_http(method, path, headers, body, limit, **kw):
        seen.append((method, path, headers, body, limit))
        return {}, fake_reply[0]

    fake_reply = [b'{"allowed":true}']
    api = mcp.Jenca("secret_test_key", transport=fake_http)
    ok_res = api.check_content(prompt="A ceramic cup", image=b"webp-bytes", mime="image/webp")
    assert ok_res == {"allowed": True, "source": None, "category": None}
    method, path, headers, body, limit = seen[-1]
    assert method == "POST" and path == "/v1/check-content" and limit == 65536
    assert headers["Authorization"] == "Bearer secret_test_key"
    assert b'name="prompt"' in body and b"A ceramic cup" in body
    assert b'name="image"; filename="reference.webp"' in body
    assert b"Content-Type: image/webp" in body and b"webp-bytes" in body

    fake_reply[0] = b'{"data":{"allowed":false,"source":"IMAGE!!","category":" Identity / Document (Unsafe!) "}}'
    verdict = api.check_content(prompt="check only", raise_on_reject=False)
    assert verdict == {"allowed": False, "source": "image", "category": "identity_document_unsafe"}
    with pytest.raises(mcp.ContentRejected) as rejected:
        api.check_content(image=b"jpg-bytes", mime="image/jpeg")
    assert (rejected.value.source, rejected.value.category) == ("image", "identity_document_unsafe")

    for bad_kwargs in (
        {},
        {"prompt": ""},
        {"prompt": "   "},
        {"prompt": "x" * (mcp.MAX_PROMPT_CHARS + 1)},
        {"image": b""},
        {"image": b"x" * (mcp.MAX_REFERENCE + 1)},
        {"image": b"ok", "mime": "image/gif"},
    ):
        with pytest.raises(mcp.Refusal):
            api.check_content(**bad_kwargs)

    for bad_body in (b"not-json", b"[]", b'{"allowed":"yes"}', b'{"error":"bad"}'):
        fake_reply[0] = bad_body
        with pytest.raises(mcp.Refusal):
            api.check_content(prompt="valid prompt")


def test_content_policy_rejection_holds_only_offending_listing_and_unblocks_on_new_artwork(state, setup, monkeypatch):
    from datetime import timedelta

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")
    first_job = db.get(op.Job, (tenant, a.listing))
    first_cmd = db.get(op.Command, (tenant, regular.fixture.CID))

    # Seal pilot on a separate listing so non-pilot queue routing is active
    pilot_entry = sealed_pilot()
    p_lid = pilot_entry["listing"]
    p_art = "9" * 64
    pilot_entry.update(artwork=p_art, hero="8" * 64, reserved=480, at="2026-12-23T00:00:00+00:00")
    db.add(op.Job(
        tenant_id=tenant, listing_key=p_lid, picked_at=first_job.picked_at - timedelta(seconds=30),
        status="pending", source_state="ready_for_muse", attempts=0, artwork_sha256=p_art,
        title="Pilot", keyword="k", output_receipts={op.v.JOURNAL: {op.RATIO: pilot_entry}},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="cmd-pilot-policy", listing_key=p_lid,
        action="create_video", request_id="req-pilot-policy", artwork_sha256=p_art,
        status="pending", phase="create_video", attempts=0,
        details={op.MARK: {
            "campaign": auto.CAMPAIGN, "listing": p_lid, "artwork": p_art,
            "hero": "8" * 64, "pilot": True, "main": pilot_entry["main"], "reserved": 480,
        }},
    ))

    # Add a second eligible listing behind first_job
    lid2 = "4599887766"
    art2 = "5" * 64
    _seed_ten_photos(db, tenant, lid2, first_job.picked_at + timedelta(seconds=20), art2, pack="pack-second")
    db.add(op.Job(
        tenant_id=tenant, listing_key=lid2, picked_at=first_job.picked_at + timedelta(seconds=20),
        status="pending", source_state="ready_for_muse", attempts=0, artwork_sha256=art2,
        title="Safe Outdoor Hiking Shirt", keyword="hiking", output_receipts={},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="cmd-second-safe", listing_key=lid2,
        action="create_video", phase="create_video", request_id="req-second-safe",
        artwork_sha256=art2, status="pending", attempts=0,
        details={"requiredVideoAspectRatios": ["9:16"]},
    ))
    db.commit()

    main_bytes = b"main-photo-bytes"
    main_sha = auto.sha256(main_bytes).hexdigest()
    second_job = db.get(op.Job, (tenant, lid2))
    opening2 = SimpleNamespace(
        png=base.png,
        source_sha="c" * 64,
        opening_sha=batch.plan_for(second_job, automatic=True, tenant=tenant, main_sha=main_sha)["openingSha"],
    )

    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", "c" * 64)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"worn-photo"))
    monkeypatch.setattr(
        batch,
        "get_settings",
        lambda: SimpleNamespace(CODEX_IMAGE_GENERATION_ENABLED=False, IMAGE_GENERATION_ENABLED=False),
    )
    gen_mock = AsyncMock(return_value=opening2)
    monkeypatch.setattr(batch.jenca_opening, "generate", gen_mock)
    base.client.funded_quote.return_value = ({}, 480)

    # 1. First listing fails early prompt policy check -> skips $imagegen, writes artwork-scoped hold, 0 reservations
    base.client.preflight_content.side_effect = [
        mcp.ContentRejected(source="prompt", category="restricted_content"),
        {"allowed": True, "source": None, "category": None},
    ]
    asyncio.run(auto.advance(db, tenant, base.auth))
    status1 = batch.previous()
    assert status1["state"] == "content_rejected" and status1["listing"] == a.listing
    assert status1["reason"] == "content"
    assert status1["policySource"] == "prompt" and status1["policyCategory"] == "restricted_content"
    assert batch.delay() == 15
    gen_mock.assert_not_awaited()
    base.client.create.assert_not_called()
    assert op.MARK not in (db.get(op.Command, (tenant, first_cmd.command_id)).details or {})
    assert batch.opening_blocked(a.listing)
    assert batch.opening_blocked(a.listing, first_job.artwork_sha256)
    assert not batch.opening_blocked(a.listing, "1" * 64)

    # 2. Next queue tick skips held first listing; if image+prompt check in prepare rejects lid2, no reservation or create occurs
    base.client.prepare.side_effect = [
        mcp.ContentRejected(source="image", category="identity_document"),
        ({}, 480),
    ]
    asyncio.run(auto.advance(db, tenant, base.auth))
    status2 = batch.previous()
    assert status2["state"] == "content_rejected" and status2["listing"] == lid2
    assert status2["policySource"] == "image" and status2["policyCategory"] == "identity_document"
    gen_mock.assert_awaited_once()
    base.client.create.assert_not_called()
    assert batch.opening_blocked(lid2, art2)
    assert not batch.opening_blocked(lid2, "2" * 64)

    # 3. Once hold is cleared, lid2 reuses cached opening frame and submits cleanly
    batch.hold_name(lid2).unlink()
    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "accepted" and batch.previous()["listing"] == lid2
    gen_mock.assert_awaited_once()
    base.client.create.assert_called_once()


def test_jenca_opening_and_video_prompts_enforce_15_percent_reduction_and_top_alignment():
    from app.operations import jenca_design_story as ds

    job = SimpleNamespace(
        title="Funny Retro Cat Coffee Shirt",
        keyword="coffee",
        listing_key="1234567890",
        artwork_sha256="a" * 64,
    )

    # 1. Existing 80% Slot 4 packs (drive_slot4 without C1717_STOCK_INK_3):
    #    must actually hit the drive_slot4 branch (not overwritten by storySource) and shrink print by 15% + top-align
    p_legacy_slot4 = auto.plan(job, "coffee", placement="front", source_kind="drive_slot4")
    assert p_legacy_slot4["storySource"] == ds.FALLBACK_SOURCE
    assert "Extend the first on-body photo vertically into a native 9:16 candid phone still." in p_legacy_slot4["referenceImagePrompt"]
    assert "85% of its width and 85% of its height" in p_legacy_slot4["referenceImagePrompt"]
    assert "15% smaller" in p_legacy_slot4["referenceImagePrompt"]
    assert "top-aligned" in p_legacy_slot4["referenceImagePrompt"]
    assert "centered horizontally" in p_legacy_slot4["referenceImagePrompt"]
    assert "at frame one's reduced size, horizontal center and collar-to-ink gap" in p_legacy_slot4["prompt"]
    assert len(p_legacy_slot4["prompt"]) <= 1650

    # 2. Newly generated C1717_STOCK_INK_3 Slot 4 packs: preserve already-reduced 68% top-aligned scale without double-shrinking
    p_v3_slot4 = auto.plan(
        job,
        "coffee",
        placement="front",
        source_kind="drive_slot4",
        stock_renderer="C1717_STOCK_INK_3",
    )
    assert "Extend the first on-body photo vertically into a native 9:16 candid phone still." in p_v3_slot4["referenceImagePrompt"]
    assert "already-reduced compact print scale, horizontal centering, and uniform top-aligned collar-to-first-ink clearance intact" in p_v3_slot4["referenceImagePrompt"]
    assert "85% of its width" not in p_v3_slot4["referenceImagePrompt"]

    # 2b. Newly generated C1717_STOCK_INK_4 Slot 4 packs: preserve 68% scale + expanded ~6-6.5 cm collar clearance
    p_v4_slot4 = auto.plan(
        job,
        "coffee",
        placement="front",
        source_kind="drive_slot4",
        stock_renderer="C1717_STOCK_INK_4",
    )
    assert "already-reduced compact print scale, horizontal centering, and uniform top-aligned collar-to-first-ink clearance intact" in p_v4_slot4["referenceImagePrompt"]
    assert "~6-6.5 cm" in p_v4_slot4["referenceImagePrompt"]
    assert "three-to-four finger widths" in p_v4_slot4["referenceImagePrompt"]
    assert "85% of its width" not in p_v4_slot4["referenceImagePrompt"]

    p_v5 = auto.plan(job, "coffee", placement="front", source_kind="drive_slot4",
                     stock_renderer="C1717_STOCK_INK_5")
    assert "Front or Middle Chest" in p_v5["referenceImagePrompt"]
    assert "85% of its width" not in p_v5["referenceImagePrompt"]
    assert "three-to-four finger widths" not in p_v5["referenceImagePrompt"]

    for g_sku in ("G180", "G185", "G500"):
        p_mg = auto.plan(job, "coffee", placement="front", source_kind="drive_slot4",
                         garment_code=g_sku)
        assert "Front or Middle Chest" in p_mg["referenceImagePrompt"]
        assert "never resize the print again" in p_mg["referenceImagePrompt"]
        if g_sku == "G185":
            assert "kangaroo pouch pocket" in p_mg["referenceImagePrompt"]

    # 3. Direct master design (etsy_cdn / drive_slot1): compact 15%-reduced footprint + horizontal center + top-aligned below collar
    for sk in ("etsy_cdn", "drive_slot1"):
        p_direct = auto.plan(job, "coffee", placement="front", source_kind=sk, garment_color="pepper")
        assert "Create a native 9:16 candid vertical smartphone photo" in p_direct["referenceImagePrompt"]
        assert "15%-reduced commercial tee footprint" in p_direct["referenceImagePrompt"]
        assert "top-aligned" in p_direct["referenceImagePrompt"]
        assert "centered horizontally" in p_direct["referenceImagePrompt"]

    # 4. Every cue across all placements stays within the 1650-char provider prompt cap
    for cue in ds.CUE_STORIES:
        for pl in ("front", "back", "left_chest", "right_chest"):
            _, _, _, _, st_dict = ds.fallback_story(job, cue, placement=pl)
            _, pr = ds.compose_prompts(st_dict, placement=pl, source_kind="drive_slot4")
            assert len(pr) <= 1650


def test_physical_logic_validator_and_negative_vision_fallback_marker(state):
    from contextlib import nullcontext
    from pathlib import Path
    from app.operations import jenca_design_story as ds

    base_good = {
        "design_motif": "funny retro dachshund dog and cat coffee tee",
        "story_mood": "grounded",
        "setting": "a sunlit wooden kitchen counter corner in morning daylight",
        "prop_detail": "a plain ceramic mug resting low on the counter edge",
        "beat1_hook": "shifts weight naturally beside the sunlit counter with calm everyday posture",
        "beat2_action": "turns the ceramic mug slightly on the low wooden counter with one hand",
        "beat3_payoff": "settles comfortably facing the steady handheld phone with hands kept low",
        "reaction": "a calm natural half-smile",
        "ambient_audio": "soft ceramic mug contact on wood and quiet room tone",
    }
    assert ds.validate_story_payload(base_good) is not None

    for illogical in (
        {**base_good, "prop_detail": "a braided dog leash and treat pouch held low"},
        {**base_good, "beat2_action": "pets a cute puppy curling beside the bench"},
        {**base_good, "ambient_audio": "a faint collar jingle and soft barking"},
        {**base_good, "beat2_action": "takes a slow sip from the hot coffee mug"},
        {**base_good, "beat2_action": "inhales the aroma deeply near the cup"},
        {**base_good, "beat2_action": "hugs the gift box tightly against the chest"},
        {**base_good, "beat2_action": "puts on a hoodie and crosses arms"},
        {**base_good, "prop_detail": "a glass beaker and microscope on the study desk"},
        {**base_good, "prop_detail": "a foam pennant waved beside empty bleachers"},
        {**base_good, "setting": "a lonely ceremony under a wedding arch"},
    ):
        assert ds.validate_story_payload(illogical) is None

    # Negative fallback marker prevents repeated 120s Codex Vision stalls when Vision outputs an illogical story
    fake_settings = SimpleNamespace(
        CODEX_IMAGE_GENERATION_ENABLED=True,
        IMAGE_GENERATION_ENABLED=True,
        CODEX_IMAGE_HOME=state,
        CODEX_IMAGE_BINARY="codex",
        IMAGE_GENERATION_STAGING_ROOT=state,
    )
    job = SimpleNamespace(listing_key="4512345678", artwork_sha256="a" * 64, title="Funny Dog Tee", keyword="")
    calls = []

    def bad_codex_run(cmd, **kw):
        import json
        calls.append(1)
        out_p = Path(cmd[cmd.index("-o") + 1])
        out_p.write_text(
            json.dumps({**base_good, "prop_detail": "a braided dog leash held low"}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)

    with (
        patch.object(ds, "acquire_worker_profile", lambda *a, **k: nullcontext((None, state))),
        patch.object(ds, "_isolated_job_codex_home", lambda _p, _f: state),
        patch.object(ds, "run_codex", side_effect=bad_codex_run),
    ):
        res1 = ds.ensure_design_story(
            None, fake_settings, "t1", job,
            main_bytes=b"m", main_sha="b" * 64, source_bytes=b"s",
        )
        res2 = ds.ensure_design_story(
            None, fake_settings, "t1", job,
            main_bytes=b"m", main_sha="b" * 64, source_bytes=b"s",
        )
        assert res1 is None and res2 is None
        assert len(calls) == 1
        assert ds.load_cached_story("t1", job.listing_key, job.artwork_sha256, "b" * 64) is None


def test_backup_story_ladder_rotates_on_content_rejection_and_seals_after_exhaustion(state, setup, monkeypatch):
    from datetime import timedelta
    from app.operations import jenca_design_story as ds

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")

    target_job = db.get(op.Job, (tenant, a.listing))
    target_job.title = "Mahjong Club Funny Shirt"
    pilot_entry = sealed_pilot()
    p_lid = pilot_entry["listing"]
    p_art = "9" * 64
    pilot_entry.update(artwork=p_art, hero="8" * 64, reserved=480, at="2026-12-23T00:00:00+00:00")
    db.add(op.Job(
        tenant_id=tenant, listing_key=p_lid, picked_at=target_job.picked_at - timedelta(seconds=30),
        status="pending", source_state="ready_for_muse", attempts=0, artwork_sha256=p_art,
        title="Pilot", keyword="k", output_receipts={op.v.JOURNAL: {op.RATIO: pilot_entry}},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="cmd-pilot-bkp", listing_key=p_lid,
        action="create_video", request_id="req-pilot-bkp", artwork_sha256=p_art,
        status="pending", phase="create_video", attempts=0,
        details={op.MARK: {
            "campaign": auto.CAMPAIGN, "listing": p_lid, "artwork": p_art,
            "hero": "8" * 64, "pilot": True, "main": pilot_entry["main"], "reserved": 480,
        }},
    ))
    db.commit()

    main_bytes = b"main-mahjong-bytes"
    main_sha = auto.sha256(main_bytes).hexdigest()
    ds.save_cached_story(
        tenant,
        a.listing,
        target_job.artwork_sha256,
        main_sha,
        {
            "design_motif": "humorous mahjong club tile graphic",
            "story_mood": "playful",
            "setting": "a sunlit wooden game table corner with stacked mahjong tiles",
            "prop_detail": "one ceramic mahjong tile resting low on the tabletop",
            "beat1_hook": "shifts weight casually beside the wooden game table scanning the low tiles",
            "beat2_action": "picks up one ceramic mahjong tile low with one hand and sets it neatly back",
            "beat3_payoff": "settles naturally toward the steady handheld phone keeping the torso clear",
            "reaction": "a wry relaxed half-smile",
            "ambient_audio": "crisp ceramic tile click on wood and room tone",
        },
        placement="front",
    )

    # All 5 tiers (0..4) produce strictly distinct openingSha and promptSha, ending in prop-free candid
    plans = [
        batch.plan_for(target_job, automatic=True, tenant=tenant, main_sha=main_sha, story_variant=v_idx)
        for v_idx in range(auto.MAX_STORY_VARIANT + 1)
    ]
    assert len({p["openingSha"] for p in plans}) == auto.MAX_STORY_VARIANT + 1
    assert len({p["promptSha"] for p in plans}) == auto.MAX_STORY_VARIANT + 1
    assert plans[0]["storySource"] == ds.VISION_SOURCE
    assert plans[1]["storySource"] == ds.BACKUP_CUE_SOURCE
    assert plans[-1]["storySource"] == "backup_propfree_candid_v1"

    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"worn-photo"))
    monkeypatch.setattr(
        batch,
        "get_settings",
        lambda: SimpleNamespace(CODEX_IMAGE_GENERATION_ENABLED=False, IMAGE_GENERATION_ENABLED=False),
    )
    base.client.funded_quote.return_value = ({}, 480)

    seen_variants = []

    async def dynamic_opening_gen(db_s, cfg, auth_h, lid, art, *, reviewed_scene=None, automatic=False, main=None, story_variant=None):
        v_now = 0 if story_variant is None else story_variant
        seen_variants.append(v_now)
        p_now = batch.plan_for(target_job, automatic=True, tenant=tenant, main_sha=main_sha, story_variant=v_now)
        return SimpleNamespace(png=base.png, source_sha=a.source, opening_sha=p_now["openingSha"], hero_sha=a.hero)

    monkeypatch.setattr(batch.jenca_opening, "generate", dynamic_opening_gen)

    # Variant 0 and Variant 1 fail content check; Variant 2 succeeds!
    base.client.preflight_content.side_effect = [
        mcp.ContentRejected(source="prompt", category="restricted_content"),
        mcp.ContentRejected(source="prompt", category="restricted_content"),
        {"allowed": True, "source": None, "category": None},
    ]

    t0 = 50_000
    with patch.object(batch.time, "time", return_value=t0):
        asyncio.run(auto.advance(db, tenant, base.auth))
        st0 = batch.previous()
        assert st0["state"] == "content_rejected" and st0["storyVariant"] == 0 and st0["nextStoryVariant"] == 1
        assert st0["backupExhausted"] is False
        assert batch.opening_blocked(a.listing, target_job.artwork_sha256)

    t1 = t0 + batch.CONTENT_BACKUP_RETRY_SECONDS + 1
    with patch.object(batch.time, "time", return_value=t1):
        assert not batch.opening_blocked(a.listing, target_job.artwork_sha256)
        asyncio.run(auto.advance(db, tenant, base.auth))
        st1 = batch.previous()
        assert st1["state"] == "content_rejected" and st1["storyVariant"] == 1 and st1["nextStoryVariant"] == 2
        assert st1["backupExhausted"] is False

    t2 = t1 + batch.CONTENT_BACKUP_RETRY_SECONDS + 1
    with patch.object(batch.time, "time", return_value=t2):
        asyncio.run(auto.advance(db, tenant, base.auth))
        st2 = batch.previous()
        assert st2["state"] == "accepted" and st2["storyVariant"] == 2
        assert seen_variants == [2]
        rec = db.get(op.Job, (tenant, a.listing)).output_receipts[op.v.JOURNAL][op.RATIO]
        assert rec["direction"]["storyVariant"] == 2
        assert rec["direction"]["openingSha"] == plans[2]["openingSha"]

    # Completing Drive delivery clears the transient backup hold file automatically
    monkeypatch.setattr(batch.drive, "stage_cache", AsyncMock())
    monkeypatch.setattr(
        batch.vision,
        "verify_mp4_media",
        lambda mp4_bytes, *, main_sha="": {
            "sha256": auto.sha256(mp4_bytes).hexdigest(),
            "main": main_sha,
            "samples": 90,
            "issues": [],
            "warnings": [],
            "method": "cam_auto_mp4_v1",
        },
    )
    monkeypatch.setattr(
        batch.drive,
        "save",
        AsyncMock(side_effect=lambda t, appr, mp4: _full_drive_receipt(appr.listing, appr.artwork, mp4)),
    )
    with patch.object(batch.time, "time", return_value=t2 + 30):
        asyncio.run(auto.advance(db, tenant, base.auth))
        assert batch.previous()["state"] == "drive_verified"
        assert not batch.hold_name(a.listing).exists()

    # Exhausting final variant (MAX_STORY_VARIANT) seals permanent hold for offending artwork only
    lid_ban = "4588776655"
    art_ban = "7" * 64
    with patch.object(batch.time, "time", return_value=t0):
        batch.hold_content_rejected(
            lid_ban,
            art_ban,
            mcp.ContentRejected(source="image", category="policy_violation"),
            story_variant=auto.MAX_STORY_VARIANT,
        )
    with patch.object(batch.time, "time", return_value=t0 + 86_400):
        assert batch.opening_blocked(lid_ban, art_ban)
        assert not batch.opening_blocked(lid_ban, "8" * 64)


def test_opening_unavailable_and_refunded_grok_retries_advance_to_backup_stories(state, setup, monkeypatch):
    from datetime import timedelta

    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")

    target_job = db.get(op.Job, (tenant, a.listing))
    target_cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    pilot_entry = sealed_pilot()
    p_lid = pilot_entry["listing"]
    p_art = "9" * 64
    pilot_entry.update(artwork=p_art, hero="8" * 64, reserved=480, at="2026-12-23T00:00:00+00:00")
    db.add(op.Job(
        tenant_id=tenant, listing_key=p_lid, picked_at=target_job.picked_at - timedelta(seconds=30),
        status="pending", source_state="ready_for_muse", attempts=0, artwork_sha256=p_art,
        title="Pilot", keyword="k", output_receipts={op.v.JOURNAL: {op.RATIO: pilot_entry}},
    ))
    db.add(op.Command(
        tenant_id=tenant, command_id="cmd-pilot-rfd", listing_key=p_lid,
        action="create_video", request_id="req-pilot-rfd", artwork_sha256=p_art,
        status="pending", phase="create_video", attempts=0,
        details={op.MARK: {
            "campaign": auto.CAMPAIGN, "listing": p_lid, "artwork": p_art,
            "hero": "8" * 64, "pilot": True, "main": pilot_entry["main"], "reserved": 480,
        }},
    ))
    db.commit()

    main_bytes = b"main-refund-bytes"
    main_sha = auto.sha256(main_bytes).hexdigest()
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"worn-photo"))
    monkeypatch.setattr(
        batch,
        "get_settings",
        lambda: SimpleNamespace(CODEX_IMAGE_GENERATION_ENABLED=False, IMAGE_GENERATION_ENABLED=False),
    )
    # Jenca quotes each extended model at its own ceiling; Muse backup retries cost 279.
    base.client.funded_quote.side_effect = lambda model, ratio, cap: ({}, 279 if model == mcp.MUSE_2_8S else 480)
    default_args, _ = base.client.prepare.return_value
    base.client.prepare.side_effect = lambda model, *rest: (default_args, 279 if model == mcp.MUSE_2_8S else 480)
    base.client.preflight_content.return_value = {"allowed": True, "source": None, "category": None}

    # 1. Frame-0 $imagegen TimeoutError rotates storyVariant 0 -> 1 instead of repeating broken prompt
    gen_calls = []

    async def flaky_opening_gen(db_s, cfg, auth_h, lid, art, *, reviewed_scene=None, automatic=False, main=None, story_variant=None):
        v_now = 0 if story_variant is None else story_variant
        gen_calls.append(v_now)
        if v_now == 0:
            raise TimeoutError("imagegen stalled on complex prop")
        p_now = batch.plan_for(target_job, automatic=True, tenant=tenant, main_sha=main_sha, story_variant=v_now)
        return SimpleNamespace(png=base.png, source_sha=a.source, opening_sha=p_now["openingSha"], hero_sha=a.hero)

    monkeypatch.setattr(batch.jenca_opening, "generate", flaky_opening_gen)

    t0 = 100_000
    with patch.object(batch.time, "time", return_value=t0):
        asyncio.run(auto.advance(db, tenant, base.auth))
        st_def = batch.previous()
        assert st_def["state"] == "opening_deferred"
        assert st_def["storyVariant"] == 0 and st_def["nextStoryVariant"] == 1
        assert batch.opening_blocked(a.listing, target_job.artwork_sha256)

    t1 = t0 + batch.OPENING_BACKUP_RETRY_SECONDS + 1
    with patch.object(batch.time, "time", return_value=t1):
        asyncio.run(auto.advance(db, tenant, base.auth))
        assert batch.previous()["state"] == "accepted"
        assert batch.previous()["storyVariant"] == 1
        assert gen_calls == [0, 1]

    # 2. If Grok later fails & refunds that job (id "123"), the refund retry automatically advances to Backup Story 2
    batch.hold_name(a.listing).unlink(missing_ok=True)
    refreshed = db.get(op.Job, (tenant, a.listing))
    cur_item = dict(batch.item(refreshed))
    cur_item.update(
        state="operator_failed",
        failure="provider_failed",
        failureKind="refunded",
        failedAt=t1 + 60,
        quotedCredits=480,
    )
    # Also simulate 1 prior archived refund so this retry is the 2nd refund retry -> storyVariant == 2
    prior_rfd = {**cur_item, "id": "101"}
    refreshed.output_receipts = {
        **(refreshed.output_receipts or {}),
        auto.REFUND: prior_rfd,
        op.v.JOURNAL: {op.RATIO: cur_item},
    }
    target_cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    target_cmd.details = {
        **(target_cmd.details or {}),
        auto.REFUND: {**(target_cmd.details[op.MARK]), "id": "101", "failureKind": "refunded"},
    }
    db.commit()

    base.client.job_status.return_value = {
        "id": 123,
        "model": auto.PRIMARY,
        "status": "failed",
        "outputs": [],
        "cost_credits": 480,
        "error": "Nội dung yêu cầu vi phạm chính sách của Grok nên không thể tạo video. Số dư đã được hoàn lại. Vui lòng chỉnh sửa prompt hoặc ảnh rồi thử lại.",
    }
    base.client.create.return_value = "456"

    t2 = t1 + 60 + auto.CREDIT_SECONDS + 5
    with patch.object(batch.time, "time", return_value=t2):
        asyncio.run(auto.advance(db, tenant, base.auth))
        st_rfd = batch.previous()
        assert st_rfd["state"] == "accepted"
        assert st_rfd["storyVariant"] == 2
        assert st_rfd["reusedOpening"] is False
        assert gen_calls == [0, 1, 2]
        replaced = batch.item(db.get(op.Job, (tenant, a.listing)))
        assert replaced["id"] == "456"
        assert replaced["direction"]["storyVariant"] == 2


def test_artwork_scoped_drive_availability_and_waiting_for_sources_delay(state, monkeypatch):
    lid = "4568955835"
    old_art = "26421fc124f1a54738de1d09c5ab9eda286221ff535e5ab20cea69742a73d0d0"
    new_art = "a0dd01ea1db95806cc03b7fafcded91887bd93ad1e14f0336c05067450b11ca6"

    # 1. waiting_for_sources now polls every 120s instead of 600s, and drive_reconciled polls in 15s
    batch.report("waiting_for_sources", starts=1, candidates=0)
    assert batch.delay() == 120
    batch.report("drive_reconciled", lid)
    assert batch.delay() == 15

    # 2. Artwork-tagged already_on_drive hold blocks same artwork, unblocks superseded artwork, legacy untagged still blocks
    path = batch.hold_name(lid)
    batch.control.write_private(path, {"reason": "already_on_drive", "artwork": old_art})
    assert batch.opening_blocked(lid, old_art) is True
    assert batch.opening_blocked(lid, new_art) is False
    assert batch.opening_blocked(lid) is True

    # 3. drive.available ignores superseded artwork video_ugc folder when artwork=new_art, blocks when artwork=old_art or ""
    fake_provider = SimpleNamespace(get_access_token=AsyncMock(return_value="tok"))
    monkeypatch.setattr(batch.drive.storage, "provider_and_folder", lambda: (fake_provider, batch.drive.storage.ROOT_FOLDER_ID))
    monkeypatch.setattr(batch.drive.storage, "verify_private_drive_destination", AsyncMock())

    async def fake_query(_client, q, fields=""):
        if "name='video_ugc'" in q:
            return [{
                "id": "1UstM0pot75gJ5SR6DAX-k3ai5bKH8x5E",
                "appProperties": {
                    "cam_tenant": "creative-assets-prod",
                    "cam_listing": lid,
                    "cam_imagegen_node": "video-ugc-v1",
                    "cam_design_sha": old_art,
                },
            }]
        return [{
            "id": "1nG3QwfhImge2qpoedTlsaitH2JNsOMZD",
            "mimeType": "video/mp4",
            "videoMediaMetadata": {"width": 704, "height": 1248},
        }]

    monkeypatch.setattr(batch.drive, "_query", fake_query)
    assert asyncio.run(batch.drive.available("creative-assets-prod", lid, artwork=new_art)) is True
    assert asyncio.run(batch.drive.available("creative-assets-prod", lid, artwork=old_art)) is False
    assert asyncio.run(batch.drive.available("creative-assets-prod", lid)) is False


def test_same_artwork_drive_video_auto_reconciles_and_closes_command(state, setup, monkeypatch):
    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    monkeypatch.setenv("CAM_MUSE_STORY_V33_ENABLED", "true")
    monkeypatch.setenv("CAM_MUSE_CONTINUOUS_GENERATION_ENABLED", "true")
    full_art = "83630f3a5d150bd88f741141476b10310715f372b58dce62c0c129314a57c3c3"
    video_sha = "fa3bd1355c9c553c9e8c483b3d13b264c7f6c46bbaf656bee07d99a4f886c1b0"

    job = db.get(op.Job, (tenant, a.listing))
    job.artwork_sha256 = full_art
    target_cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    target_cmd.artwork_sha256 = full_art
    for p in db.scalars(batch.select(op.Photo).where(op.Photo.tenant_id == tenant, op.Photo.listing_key == a.listing)).all():
        p.design_sha256 = full_art
    db.commit()

    saved_receipt = {
        "aspectRatio": "9:16",
        "sha256": video_sha,
        "bytes": 23184854,
        "contentType": "video/mp4",
        "storage_provider": "google_drive_managed",
        "drive_file_id": "1tDA8iS08_41zPjP-TP04okRW_pQYHuGy",
        "drive_folder_id": "1Ytrn5_l80qugIwKkTzxP70RcHfMr9zdB",
        "listingFolderId": "1ListingFolderId12345",
        "relativeFolder": f"listing_{a.listing}/design_{full_art[:16]}_front/video_ugc",
        "storageVerified": True,
        "qaStatus": "pending_review",
        "mediaProcessing": "none",
        "nativeBytesPreserved": True,
        "storageRevision": video_sha[:32],
        "width": 720,
        "height": 1280,
        "durationSeconds": 15.041,
    }

    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "has_auto_source", Mock(return_value=True))
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", "1" * 64)))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=False))
    monkeypatch.setattr(batch.drive, "existing_vertical_receipt", AsyncMock(return_value=saved_receipt))
    base.client.funded_quote.return_value = ({}, 480)

    asyncio.run(batch.start(db, tenant, base.auth, job, automatic=True))

    assert batch.previous()["state"] == "drive_reconciled"
    assert not batch.hold_name(a.listing).exists()
    base.client.create.assert_not_called()

    updated_job = db.get(op.Job, (tenant, a.listing))
    up916 = ((updated_job.output_receipts or {}).get("drive_uploads") or {}).get("9:16")
    assert up916 and up916["storageVerified"] is True and up916["sha256"] == video_sha
    cmd = db.get(op.Command, (tenant, regular.fixture.CID))
    assert cmd.status == "receipt_submitted"
    assert "9:16" in (cmd.details or {}).get("completedVideoAspectRatios", [])



def test_street_walk_mid_thigh_framing_dolly_and_garment_anchoring_all_skus_and_placements():
    from app.operations import jenca_design_story as ds

    assert ds.SCHEMA_VERSION == "cam_jenca_street_walk_schema_v2"
    assert "CAM_JENCA_STREET_WALK_1" in auto.AUTO_MOTIONS and "CAM_JENCA_STREET_WALK_2" in auto.AUTO_MOTIONS
    assert auto.MOTION == "CAM_JENCA_STREET_WALK_3"
    assert "CAM_JENCA_DESIGN_STORY_1" in auto.AUTO_MOTIONS
    assert "CAM_JENCA_NATURAL_1" in auto.AUTO_MOTIONS

    job = SimpleNamespace(
        title="Funny Retro Cat Coffee Shirt",
        keyword="coffee",
        listing_key="4599001122",
        artwork_sha256="a" * 64,
    )

    for sku in ("C1717", "G500", "G180", "G185"):
        for placement in ("front", "back", "left_chest", "right_chest"):
            for sk in ("drive_slot4", "etsy_cdn", "drive_slot1"):
                p = auto.plan(
                    job,
                    "coffee",
                    placement=placement,
                    source_kind=sk,
                    garment_color="pepper",
                    garment_code=sku,
                )
                ref_p = p["referenceImagePrompt"]
                vid_p = p["prompt"]
                assert "head through mid-thigh" in ref_p.lower()
                assert "head through hem" not in ref_p.lower()
                assert any(tok in ref_p.lower() for tok in ("jeans", "denim", "trousers"))
                assert "8s" in vid_p and "15s" not in vid_p
                assert "0-3s HOOK:" in vid_p and "3-6s ACTION:" in vid_p and "6-8s PAYOFF:" in vid_p
                assert "no speech" in vid_p.lower()
                if placement == "back":
                    assert "follow-camera" in vid_p.lower() or "follows smoothly behind" in vid_p.lower()
                    assert "over-the-shoulder" in vid_p.lower()
                else:
                    assert "dolly-back" in vid_p.lower() or "backward-tracking" in vid_p.lower()
                assert "parallax" in vid_p.lower()
                assert "caught mid-stride" in ref_p and "both thighs" in ref_p
                assert "100% flat" not in ref_p and "100% flat" not in vid_p
                assert "arms swing opposite the legs" in vid_p and "bends and folds with the fabric" in vid_p
                assert "No gliding" in vid_p and "no speech" in vid_p.lower()
                if placement in ("left_chest", "right_chest"):
                    assert placement.replace("_", " ") in vid_p and "never mirrored or recentered" in vid_p
                assert "smooth" not in vid_p and "taut" not in vid_p and " flat" not in vid_p
                assert "drapes, creases, sways and stretches" in vid_p and "never a static standing pose" in ref_p
                assert len(vid_p) <= 1650

    for cue in ds.CUE_STORIES:
        setting_text = auto.occasions.CUES[cue][0].lower()
        assert not any(trap in setting_text for trap in ("kitchen counter", "dining table", "study desk", "console table"))
        for pl in ("front", "back", "left_chest", "right_chest"):
            _, _, _, _, st = ds.fallback_story(job, cue, placement=pl)
            assert ds.validate_story_payload(st) is not None
            _, pr = ds.compose_prompts(st, placement=pl, source_kind="drive_slot4")
            assert len(pr) <= 1650

    for _, b_story in ds.UNIVERSAL_BACKUP_STORIES:
        assert ds.validate_story_payload(b_story) is not None

    vis_inst = ds._vision_instruction("front", source_kind="drive_slot4", garment_code="C1717").lower()
    assert "8-second" in vis_inst and "mid-thigh" in vis_inst and "dolly-back" in vis_inst


def test_8s_real_mp4_sanitizes_noisy_ai_audio_dynamically_samples_90_frames_and_saves(state, setup, monkeypatch, tmp_path):
    import re
    import subprocess
    from app.modules.muse_bridge import ugc_media_cache as cache, video_storage as vs

    noisy_path = tmp_path / "noisy_8s.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=olive:s=720x1280:r=24:d=8",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=8",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-b:a", "96k", str(noisy_path),
        ],
        check=True,
    )
    noisy_mp4 = noisy_path.read_bytes()

    # 1. sanitize_mp4_audio deterministically replaces loud 440Hz tone with silent stereo AAC (-c:v copy)
    clean_a = batch.vision.sanitize_mp4_audio(noisy_mp4)
    clean_b = batch.vision.sanitize_mp4_audio(noisy_mp4)
    assert clean_a == clean_b and clean_a != noisy_mp4
    vol_check = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostdin", "-v", "info", "-i", "pipe:0",
            "-map", "0:V:0", "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-",
        ],
        input=clean_a,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=True,
    )
    vol_match = re.search(rb"max_volume: (-?\d+(?:\.\d+)?) dB", vol_check.stderr)
    assert vol_match and float(vol_match[1]) <= -70.0

    # 2. verify_mp4_media dynamically samples 6 sheets (90 tiles) + 3x1 detail strip on an 8s clip
    verdict = batch.vision.verify_mp4_media(clean_a, main_sha="b" * 64)
    assert verdict["samples"] == 90 and verdict["issues"] == [] and "silent" in verdict["warnings"]

    # 3. End-to-end auto.advance() on 8s noisy MP4 delivers clean silent 8s MP4 to Google Drive
    base = setup
    tenant = regular.fixture.TENANT
    db = base.db
    a = base.a
    main_bytes = b"main-8s-street-walk"
    main_sha = auto.sha256(main_bytes).hexdigest()
    job = db.get(op.Job, (tenant, a.listing))
    opening = SimpleNamespace(
        png=base.png,
        source_sha=a.source,
        opening_sha=batch.plan_for(job, automatic=True)["openingSha"],
    )
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack", "m", main_sha)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main_bytes))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack", "r", a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"worn-slot4"))
    monkeypatch.setattr(
        batch,
        "get_settings",
        lambda: SimpleNamespace(CODEX_IMAGE_GENERATION_ENABLED=False, IMAGE_GENERATION_ENABLED=False),
    )
    monkeypatch.setattr(batch.jenca_opening, "generate", AsyncMock(return_value=opening))
    monkeypatch.setattr(batch.drive, "stage_cache", AsyncMock())

    uploaded_payloads = []

    async def fake_store_asset(arg):
        body_bytes = b"".join([chunk async for chunk in arg.body])
        uploaded_payloads.append(body_bytes)
        return SimpleNamespace(remote_file_id="drive_8s_clean_123", remote_folder_id="folder_8s_123")

    fake_provider = SimpleNamespace(store_asset=AsyncMock(side_effect=fake_store_asset))
    folders = {
        "video_folder_id": "folder_8s_123",
        "listing_folder_id": "listing_8s_123",
        "relative_path": f"listing_{a.listing}/design_{job.artwork_sha256[:16]}_front/video_ugc",
    }
    monkeypatch.setattr(vs, "provider_and_folder", lambda: (fake_provider, vs.ROOT_FOLDER_ID))
    monkeypatch.setattr(vs, "verify_private_drive_destination", AsyncMock())
    monkeypatch.setattr(vs, "ensure_listing_video_folder", AsyncMock(return_value=folders))
    monkeypatch.setattr(vs, "verify_listing_file_provenance", AsyncMock(return_value=True))
    monkeypatch.setattr(cache, "config_for_tenant", lambda _t: None)

    base.client.funded_quote.return_value = ({"model": mcp.VEO_LITE_8S}, 540)
    base.client.prepare.return_value = ({"model": mcp.VEO_LITE_8S}, 540)
    base.client.poll.return_value = noisy_mp4

    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "accepted" and batch.previous()["model"] == mcp.VEO_LITE_8S
    asyncio.run(auto.advance(db, tenant, base.auth))
    assert batch.previous()["state"] == "drive_verified"
    assert len(uploaded_payloads) == 1 and uploaded_payloads[0] == clean_a
    saved_rec = db.get(op.Job, (tenant, a.listing)).output_receipts["drive_uploads"]["9:16"]
    assert saved_rec["sha256"] == auto.sha256(clean_a).hexdigest()
    assert 7.5 <= saved_rec["durationSeconds"] <= 8.5

    # 4. Negative check: legacy op.BATCH still rejects 8s clips (requires 14.75..15.25s)
    legacy_approval = op.Approval(op.BATCH, a.listing, a.artwork, a.source, a.hero, True, True)
    with pytest.raises(HTTPException) as legacy_err:
        asyncio.run(batch.drive.save(tenant, legacy_approval, clean_a))
    assert legacy_err.value.status_code == 422


def test_historical_grok_lite_server2_and_design_story_receipts_stay_compatible(state, setup):
    file = batch.folder().joinpath(auto.APPROVAL)
    # 1. Both production legacy grant (op.v.MODEL + CAM_JENCA_DESIGN_STORY_1) and Veo grant pass
    for m_name, mot_name in (
        (op.v.MODEL, "CAM_JENCA_DESIGN_STORY_1"),
        (mcp.VEO_LITE_8S, "CAM_JENCA_STREET_WALK_1"),
    ):
        batch.control.write_private(file, dict(permit(), model=m_name, motion=mot_name))
        assert auto.grant("tenant")["campaign"] == auto.CAMPAIGN

    # 2. Historical op.v.MODEL strikes do not falsely put Veo 3.1 Lite into cooldown, while credit failures still pause
    p = sealed_pilot()
    legacy_strikes = [failure(100, op.v.MODEL), failure(110, op.v.MODEL)]
    assert auto.route(p, legacy_strikes, 150) == (mcp.VEO_LITE_8S, 0, "primary")
    legacy_credit = [failure(100, op.v.MODEL, failureKind="credit")]
    assert auto.route(p, legacy_credit, 150) == (None, 550, "credit")

    # 3. Historical op.v.MODEL and SERVER2 receipts with CAM_JENCA_DESIGN_STORY_1 remain verified & publishable
    base = setup
    tenant = regular.fixture.TENANT
    job = base.db.get(op.Job, (tenant, base.a.listing))
    for hist_model in (op.v.MODEL, mcp.SERVER2, mcp.VEO_LITE_8S, mcp.GROK_15_FULL):
        drive_rec = _full_drive_receipt(job.listing_key, job.artwork_sha256, b"hist-mp4-" + hist_model.encode())
        entry = {
            "campaign": auto.CAMPAIGN,
            "state": "operator_review",
            "id": "9901",
            "listing": job.listing_key,
            "artwork": job.artwork_sha256,
            "model": hist_model,
            "direction": {"motion": "CAM_JENCA_DESIGN_STORY_1"},
            "sha256": drive_rec["sha256"],
            "main": "a" * 64,
            "visual": {"sha256": drive_rec["sha256"], "main": "a" * 64, "issues": [], "samples": 90},
            "reviewDrive": drive_rec,
        }
        assert auto.verified(entry) and auto.publishable(entry, job)



def test_v2_renewed_plan_gates_auto_video_until_complete_ten_pack(state, setup):
    base = setup
    db = base.db
    tenant = regular.fixture.TENANT
    listing = base.a.listing
    art = base.a.artwork

    # Baseline complete 10-photo pack resolves Tier 1 c1717_pack
    s0 = auto.resolve_auto_source(db, tenant, listing, art)
    assert s0 is not None and s0.mode == "c1717_pack"

    # Simulate V2 renewal resetting plan to slot=1, state=available while active images are retired
    plan_row = db.scalar(auto.picked_fleet.rows(tenant).where(auto.picked_fleet.Job.entity_id == listing))
    orig_payload = dict(plan_row.payload_json)
    plan_row.payload_json = {
        **orig_payload,
        "state": "available",
        "slot": 1,
        "saved": {},
        "qa": {},
        "renewal": {"previous": orig_payload["pack"], "priority": -2, "generation": "auto-print-frame-v2-20261229"},
    }
    db.commit()

    # Must NOT fall back to Tier 2 partial or Tier 3 etsy_cdn while V2 10-photo pack is incomplete
    assert auto.resolve_auto_source(db, tenant, listing, art) is None

    # Once V2 10-photo pack reaches state=complete, Tier 1 immediately unlocks
    plan_row.payload_json = {
        **orig_payload,
        "stock_main": {"renderer": "C1717_STOCK_INK_6", "shade": "Pepper"},
        "renewal": {"previous": "sp-" + "0" * 40, "priority": -2, "generation": "auto-print-frame-v2-20261229"},
    }
    db.commit()
    s1 = auto.resolve_auto_source(db, tenant, listing, art)
    assert s1 is not None and s1.mode == "c1717_pack" and s1.stock_renderer == "C1717_STOCK_INK_6"


def test_natural_walk_start_and_gesture_are_repeatable_with_all_five_alternates():
    job = SimpleNamespace(title="Camping", keyword="hiking", listing_key="901", artwork_sha256="f"*64)
    for placement in ("front", "back", "left_chest", "right_chest"):
        plans = [auto.plan(job, "outdoors", placement=placement, story_variant=n) for n in range(5)]
        assert len({p["openingSha"] for p in plans}) == 5
        assert len({p["promptSha"] for p in plans}) == 5
        assert auto.plan(job, "outdoors", placement=placement) == plans[0]
        assert "both empty hands swing freely" in plans[-1]["prompt"]
        for plan in plans:
            assert all(beat in plan["prompt"] for beat in plan["storyBeats"].values())
            assert plan["storyProp"] in plan["referenceImagePrompt"]
            assert ("walking away" in plan["prompt"]) == (placement == "back")
            assert ("walking toward the phone" in plan["prompt"]) == (placement != "back")
            assert len(plan["prompt"]) <= 1650


def test_historical_backup_is_not_an_outage_on_new_muse_route():
    p = sealed_pilot()
    rows = [failure(100), failure(110), failure(120, mcp.GROK_15_FULL)]
    assert auto.route(p, rows, 130) == (mcp.MUSE_2_8S, 0, "primary_cooldown")
    assert auto.route(p, rows, 2000) == (mcp.VEO_LITE_8S, 0, "primary")


def test_walk_v3_never_flattens_the_garment_and_varies_relaxed_beats():
    from app.operations import jenca_design_story as ds

    assert auto.MOTION == "CAM_JENCA_STREET_WALK_3"
    seen = set()
    for n in range(40):
        job = SimpleNamespace(title="Camping", keyword="hiking", listing_key="901", artwork_sha256=f"{n:064x}")
        for placement in ("front", "back", "left_chest"):
            plan = auto.plan(job, "outdoors", placement=placement, story_variant=n % 4)
            action = plan["storyBeats"]["action"]
            seen.add(action)
            text = plan["prompt"]
            assert "Hem ripples" not in text and "Keep every letter" not in text
            for banned in ("smooth", "taut", "hold the hem", "side hem", "locked"):
                assert banned not in action and banned not in text
            if placement == "back":
                assert action in [b.format(side=s) for b in ds._BACK_BEATS for s in ("left", "right")]
            if placement == "left_chest" and "{side}" not in action:
                assert "left hand" not in action
    assert len(seen) >= 6
