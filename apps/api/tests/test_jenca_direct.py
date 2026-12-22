"""No provider, user data, production credentials or network required."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
import os
import subprocess
import pytest
from sqlalchemy.orm import Session
from pydantic import ValidationError
from PIL import Image
import numpy as np

from app.modules.muse_bridge import jenca_direct as d, jenca_direct_qa as qa
from tests import test_jenca_portrait as portrait
from tests import test_muse_claim_atomic as fx

PAIR = (("pack", 1, "one", "a"*64), ("pack", 4, "four", "c"*64))


def test_budget_no_daily_reset_or_daily_cap():
    row = {"reserved": 480, "owner": d.POLICY, "day": "2026-12-22"}
    d.campaign_budget([row]*36)
    for rows in ([row]*37, [{"reserved":481}], [{"reserved":True}]):
        with pytest.raises(qa.Hold):
            d.campaign_budget(rows)


def test_states_survive_lost_response():
    def status(state, campaign=d.CAMPAIGN):
        return d.state_for(SimpleNamespace(output_receipts={d.v.JOURNAL: {
            d.RATIO: dict(id="123", state=state, campaign=campaign, owner=d.POLICY,
                          main="a"*64, source="c"*64)}}), PAIR)
    assert status("direct_accepted") == "collect"
    assert status("operator_review") == "blocked"
    for s in ("operator_refused","direct_submitting","direct_storing","operator_accepted","downloaded"):
        assert status(s) == "blocked"
    assert status("direct_accepted","other") == "blocked"
    assert d.state_for(SimpleNamespace(output_receipts={}),PAIR) == "new"


def test_visual_contract_rejects_uncertainty():
    good = dict.fromkeys(qa.Shots.model_fields, True)
    assert qa.verdict(qa.Shots, good) == good
    for check in good:
        with pytest.raises(qa.Hold):
            qa.verdict(qa.Shots, {**good, check:False})
        with pytest.raises(ValidationError):
            qa.verdict(qa.Shots, {**good, check:1})
    img = Image.new("RGB", (1200,1200))
    assert qa.portrait(img).size == (720,1280)
    assert qa.image(qa.png(img)).size == (1200,1200)


def test_dispatcher_requires_its_own_opt_in(monkeypatch):
    monkeypatch.setenv("CAM_MUSE_TENANT_ID", d.TENANT)
    monkeypatch.delenv("CAM_JENCA_DIRECT", raising=False)
    monkeypatch.setattr(d.jenca_control, "monitor_enabled", lambda: True)
    monkeypatch.setattr(d.v, "configured", lambda: True)
    monkeypatch.setattr(d.v, "mode", lambda: d.v.FIRST)
    monkeypatch.setattr(d, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    for name in ("_continuous_gen_enabled", "_story_lite_enabled", "_story_v33_bulk_enabled"):
        monkeypatch.setattr(d.bridge, name, lambda: True)
    monkeypatch.setattr(d.bridge, "_video_aspect_phase", lambda: "vertical_only")
    assert not d.enabled()
    monkeypatch.setenv("CAM_JENCA_DIRECT", "true")
    assert d.enabled()
    monkeypatch.setattr(d.v, "configured", lambda: False)
    assert not d.enabled()


def test_motion_and_detail():
    a = np.ones(360)
    a[143] = a[191] = 32
    assert qa.transitions(a,24) == (144,192)
    for bad in (np.ones(360),np.zeros(360),np.r_[a[:60]*0,a[60:]],np.r_[a[:170],a[182:]]):
        with pytest.raises(qa.Hold):
            qa.transitions(bad,24)


def test_motion_checks_the_complete_timeline_and_sliding_windows():
    changes = np.ones(359)
    changes[[143, 191]] = 32
    assert qa.transitions(changes, 24) == (144, 192)
    with pytest.raises(qa.Hold, match="decoded_duration"):
        qa.transitions(changes[:-12], 24)
    # A half-second stall straddling two fixed half-second buckets.
    changes[90:102] = 0
    with pytest.raises(qa.Hold, match="frozen_or_stalled"):
        qa.transitions(changes, 24)


def test_decode_synthetic_chart():
    # Write a seekable, non-fragmented MP4 so the real CAM validator reads mvhd.
    with os.fdopen(os.memfd_create("jenca-fixture"), "w+b") as stream:
        subprocess.run(["ffmpeg","-v","error","-filter_threads","1","-f","lavfi",
            "-i","testsrc2=size=720x1280:rate=24:duration=15",
            "-vf","negate=enable='between(t,6,7.999)'","-an","-threads","1",
            "-c:v","libx264","-preset","ultrafast","-f","mp4","fd:"],
            check=True,stdout=stream,timeout=35)
        stream.seek(0)
        raw = stream.read()
    pics, proof = qa.inspect_video(raw)
    assert len(pics) == 6 and proof["cutMs"] == [6000,8000]
    assert proof["sha256"] == qa.digest(raw)


class TestDirect:
    def setup_method(self):
        case = portrait.OperatorTests()
        case.setUp()
        self.case = case
        for key, value in dict(SessionLocal=lambda: Session(case.case.engine),
                               TENANT=fx.TENANT, COHORT={fx.LID},
                               enabled=lambda:True, photo_pair=lambda db,j:PAIR).items():
            case.enterContext(patch.object(d, key, value))
        self.approval = replace(case.a, campaign=d.CAMPAIGN)
        self.api = case.client
        self.pics = [Image.new("RGB",(720,1280),"olive")]*3
        case.enterContext(patch.object(qa,"review",new=AsyncMock(return_value={
            "checks":dict.fromkeys(qa.Shots.model_fields,True)})))

    def teardown_method(self):
        self.case.doCleanups()

    def run_start(self):
        asyncio.run(d.start(fx.LID,PAIR,self.pics,fx.SHA,self.api))

    def row(self):
        self.case.db.expire_all()
        return self.case.db.get(fx.J,(fx.TENANT,fx.LID))

    def test_exact_once_and_reconciliation(self):
        self.run_start()
        item = d.entry(self.row())
        assert item["state"] == "direct_accepted"
        assert self.case.case.command_claim().status_code == 409
        with pytest.raises(Exception):
            self.run_start()
        self.api.create.assert_called_once()
        self.api.poll.return_value = None
        assert asyncio.run(d.collect(fx.LID,PAIR,self.pics,item,self.api)) == 60
        self.api.poll.assert_called_once_with("123",d.v.MODEL)
        self.api.poll.return_value = b"test"
        evidence = {"sha256":qa.digest(b"test")}
        stored = dict(storageVerified=True,storage_provider="google_drive_managed",
            nativeBytesPreserved=True,aspectRatio=d.RATIO,sha256=evidence["sha256"],
            relativeFolder=f"listing_{fx.LID}/design_{fx.SHA[:16]}_front/video_ugc",
            drive_file_id="A"*18,drive_folder_id="B"*18)
        with patch.object(qa,"inspect_video",return_value=(self.pics*2,evidence)), patch.object(
                d.video_storage,"store_muse_video",new=AsyncMock(return_value=stored)):
            asyncio.run(d.collect(fx.LID,PAIR,self.pics,item,self.api))
        job = self.row()
        assert job.output_receipts[d.CONTROL]["state"] == "awaiting_sms_confirmation"
        assert d.bridge._verified_video_ratios(job) == {d.RATIO}
        assert not d.v.pending(job.output_receipts)
        assert self.case.db.get(fx.C,(fx.TENANT,fx.CID)).status == "receipt_submitted"

    def test_ambiguous_submission_is_never_repeated(self):
        self.api.create.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.run_start()
        assert d.state_for(self.row(),PAIR) == "blocked"
        with pytest.raises(Exception):
            self.run_start()
        self.api.create.assert_called_once()

    def test_new_price_or_rejected_review_prevents_creation(self):
        self.api.prepare.return_value = ({},481)
        with pytest.raises(qa.Hold):
            self.run_start()
        qa.review.side_effect = qa.Hold("visual_adultConfirmed")
        with pytest.raises(qa.Hold):
            self.run_start()
        self.api.create.assert_not_called()

    def test_wrong_tenant_never_contacts_provider(self):
        with patch.object(d,"TENANT","unrelated"),pytest.raises(qa.Hold):
            asyncio.run(d.handle(fx.LID,PAIR))
        self.api.create.assert_not_called()
        self.api.poll.assert_not_called()

    def test_accepted_id_survives_changed_photos_without_delivery(self):
        def accepted(*args):
            self.case.enterContext(patch.object(d, "photo_pair", return_value=(
                PAIR[0], ("pack", 4, "new", "e"*64))))
            return "321"

        self.api.create.side_effect = accepted
        self.run_start()
        item = d.entry(self.row())
        assert item["id"] == "321"
        assert d.state_for(self.row(), d.photo_pair(None, None)) == "blocked"
        with pytest.raises(qa.Hold):
            asyncio.run(d.collect(fx.LID, PAIR, self.pics, item, self.api))
        self.api.poll.assert_not_called()
        self.api.create.assert_called_once()

    def test_review_hold_prevents_poll_loop_or_new_charge(self):
        self.run_start()
        self.api.poll.return_value = b"bad-video" * 400
        with patch.object(d, "pictures", new=AsyncMock(return_value=self.pics)):
            asyncio.run(d.handle(fx.LID, PAIR))
            assert d.state_for(self.row(), PAIR) == "review"
            asyncio.run(d.handle(fx.LID, PAIR))
        self.api.create.assert_called_once()
        self.api.poll.assert_called_once()

    def test_existing_intent_stops_before_external_review(self):
        self.run_start()
        with pytest.raises(d.v.HTTPException):
            self.run_start()
        qa.review.assert_awaited_once()
        self.api.create.assert_called_once()

    def test_confirmed_rejection_releases_only_normal_claim(self):
        self.api.create.side_effect = d.v.mcp.Rejected(120, 429)
        self.run_start()
        item = d.entry(self.row())
        assert item["state"] == "direct_rejected"
        assert d.state_for(self.row(), PAIR) == "blocked"
        assert not d.v.pending(self.row().output_receipts)
        assert self.case.case.command_claim().status_code == 200
        self.api.create.assert_called_once()
