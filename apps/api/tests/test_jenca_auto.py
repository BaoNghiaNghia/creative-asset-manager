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


def test_never_advance_on_defects_or_unverified_drive(state):
    p = proof()
    assert auto.verified(p)
    for change in ({"main":"wrong"}, {"sha256":"wrong"}, {"visual":{}}, {"reviewDrive":{}},
                   {"state":"operator_accepted"}, {"direction":{"motion":batch.single.MOTION}},
                   {"visual":dict(p["visual"],issues=["design"])}, {"visual":dict(p["visual"],samples=89)}):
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
                opening_sha=auto.sha256(auto.OPENING.encode()).hexdigest())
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
            patch.object(auto, "snapshot",return_value=(many, set(), proof(), None)):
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
                opening_sha=auto.sha256(auto.OPENING.encode()).hexdigest())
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
                              opening_sha=auto.sha256(auto.OPENING.encode()).hexdigest())
    monkeypatch.setattr(auto, "grant", Mock())
    monkeypatch.setattr(auto, "main_photo", Mock(return_value=("pack","m",digest)))
    monkeypatch.setattr(auto, "main_bytes", AsyncMock(return_value=main))
    monkeypatch.setattr(batch, "source", Mock(return_value=("pack","r",a.source)))
    monkeypatch.setattr(batch.drive, "available", AsyncMock(return_value=True))
    monkeypatch.setattr(batch.drive, "original", AsyncMock(return_value=b"original"))
    monkeypatch.setattr(batch.jenca_opening, "generate", AsyncMock(return_value=opening))
    def visual(*args, video=False, main=None):
        assert auto.sha256(main).hexdigest() == digest
        return dict(sha256=auto.sha256(args[4]).hexdigest(), main=digest,
                    samples=90 if video else 1, issues=[])
    monkeypatch.setattr(batch.vision, "inspect", visual)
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
