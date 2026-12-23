"""Small offline regression suite for collar/anatomy and finite batch admission."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
import hashlib

from fastapi import HTTPException

from app.modules.muse_bridge import jenca_runner as run, jenca_story as story, jenca_video as v
from app.operations import jenca_batch as batch, jenca_inspection as visual, jenca_delivery as delivery
from tests import test_jenca_portrait as regular


class BodyTests(TestCase):
    def test_all_scenes(self):
        for scene in story.SCENES:
            for prompt in (story.opening(scene), story.prompt(scene)):
                self.assertIn("Exactly two arms", prompt)
                self.assertIn("Never show a front tag", prompt)
                self.assertIn("Back-neck label stays hidden", prompt)
                self.assertNotIn("hug ", prompt)
        self.assertNotIn("partner", story.opening("romance"))
        self.assertIn("stem", story.opening("romance"))
        self.assertIn("below neckline", story.prompt("books"))

    def test_negative_or_missing_pixels(self):
        for fields in (visual.STILL, visual.MOVIE, visual.CONTINUOUS):
            ok = dict.fromkeys(fields, True)
            self.assertEqual(visual.check(ok, fields), [])
            for key in fields:
                self.assertEqual(visual.check({**ok, key: False}, fields), [key])
                with self.assertRaises(ValueError):
                    visual.check({**ok, key: 1}, fields)
            with self.assertRaises(ValueError):
                visual.check({}, fields)

    def test_old_and_new_qa_not_interchangeable(self):
        data = b"data"
        digest = hashlib.sha256(data).hexdigest()
        args = dict(action=True, handheld=True, audio=True, payoff=True, full_shirt_ms=500,
                    hard_cut_ms=5000, close_up_ms=6100, print_matches=True, continuity=True)
        for other in ({}, dict(clear_collar=True), dict(natural_limbs=True)):
            with self.assertRaises(run.Reconcile):
                run.story_qa_headers(data, **args, **other)
        headers = run.story_qa_headers(data, **args, clear_collar=True, natural_limbs=True)
        record = dict(direction={"motion": story.MOTION}, profile=story.VERSION,
                      durationSeconds=15, state="downloaded", sha256=digest)
        receipts = {v.JOURNAL: {"9:16": record}}
        self.assertTrue(v.guard_upload(receipts, "9:16", digest, headers)["collarAndLimbs"])
        headers[story.BODY_HEADER] = "0"*64 + ":collar:limbs"
        with self.assertRaises(HTTPException):
            v.guard_upload(receipts, "9:16", digest, headers)
        record["direction"]["motion"] = story.LEGACY_MOTION
        self.assertTrue(v.guard_upload(receipts, "9:16", digest, headers)["storytelling"])

    def test_drive_unknown_or_portrait_blocks(self):
        for meta in ({}, {"height": 1280, "width": 720}, {"height": 1248, "width": 704},
                     {"height": 100, "width": "150"}):
            self.assertTrue(delivery.blocks_start(meta))
        self.assertFalse(delivery.blocks_start(dict(height=720, width=1280)))


class BatchTests(TestCase):
    def test_ceiling_and_first_result(self):
        ok = dict(campaign=batch.op.BATCH, direction={"motion":batch.single.MOTION}, state="operator_review",
            sha256="d", visual=dict(issues=[],samples=90,sha256="d"),
            reviewDrive=dict(storageVerified=True,drive_file_id="x",sha256="d"))
        row = dict(reserved=480, listing=batch.PILOT)
        self.assertFalse(batch.within_limit([],batch.PILOT,480,{}))
        self.assertFalse(batch.within_limit([],"other",480,ok))
        self.assertFalse(batch.within_limit([row],batch.PILOT,480,ok))
        for result in ({}, {**ok,"visual":{"issues":["limbs"]}}, {**ok,"sha256":"changed"},
                       {**ok,"reviewDrive":{}}, {**ok,"state":"operator_accepted"}):
            self.assertFalse(batch.within_limit([row],"second",480,{batch.single.KEY: result}))
        self.assertFalse(batch.within_limit([row],"next",480,ok))
        pilot = {batch.single.KEY: ok}
        self.assertTrue(batch.within_limit([row]*25,"next",480,pilot))
        self.assertFalse(batch.within_limit([row]*26,"next",480,pilot))
        self.assertFalse(batch.within_limit([row]*27,"next",480,ok))
        self.assertFalse(batch.within_limit([row],"second",481,pilot))

    def test_authorization_required_at_commit(self):
        base = regular.OperatorTests()
        self.addCleanup(base.doCleanups)
        base.setUp()
        a = replace(base.a, campaign=batch.op.BATCH)
        with patch.object(batch, "grant", side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                batch.op.submit(base.db, base.auth, a, base.png, execute=True)
        base.client.create.assert_not_called()
        with self.assertRaises(HTTPException):
            batch.op._check_budget([dict(reserved=480, listing="other", hero="alt", artwork="other")]*27, a, 480)

    def test_one_retake_only(self):
        s = batch.single
        old = dict(id=s.FIRST_ID,campaign=batch.op.BATCH,listing=s.PILOT,state="operator_review",
                   hero=s.HERO,sha256=s.FIRST_SHA,reviewDrive=dict(sha256=s.FIRST_SHA,storageVerified=True),
                   visual={"issues":["limbs"]})
        self.assertTrue(s.allowed(old))
        for change in ({"id":"123"}, {"hero":"wrong"}, {"visual":{"issues":[]}}, {s.KEY:{}},
                       {s.KEY:{"state":"operator_submitting"}}, {s.KEY:{"id":"new"}}):
            self.assertFalse(s.allowed({**old,**change}))

    def test_continuous_shot(self):
        from types import SimpleNamespace
        job = SimpleNamespace(title="Pharmacy Valentine", keyword="", listing_key=batch.PILOT,artwork_sha256="a"*64)
        prompt, plan = batch.single.brief(job,"romance")
        self.assertIn("ONE UNBROKEN TAKE",prompt)
        self.assertIn("RIGHT hand",prompt)
        self.assertNotIn("HARD CUT",prompt)
        self.assertEqual(plan["plannedCutsSeconds"],[])
        self.assertEqual(plan["openingSha"],hashlib.sha256(story.opening("romance").encode()).hexdigest())
        self.assertEqual(plan["motion"],batch.single.MOTION)
        self.assertNotIn("cutIn",visual.CONTINUOUS)
        self.assertIn("sameHand",visual.CONTINUOUS)
        self.assertIn("completePrint",visual.CONTINUOUS)
