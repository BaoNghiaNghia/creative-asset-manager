"""Exercise the isolated comparison ledger with the real command/job fixtures."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from app.operations import jenca_comparison as pilot
from app.modules.muse_bridge import jenca_runner, jenca_story
from tests import test_muse_claim_atomic as fx, test_jenca_portrait as regular


class ComparisonTests(TestCase):
    def setUp(self):
        base = regular.OperatorTests()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.db, self.auth, self.png, self.client = base.db, base.auth, base.png, base.client
        self.enterContext(patch.object(pilot, "_photo"))
        self.enterContext(patch.dict(pilot.CASES, {fx.LID: ("111", "books")}, clear=True))
        self.a = pilot.Review(**{**vars(base.a), "campaign": pilot.CAMPAIGN,
            "opening_sha": jenca_story.brief("books", title="Books are my love language")[1]["openingSha"]})
        job = self.db.get(fx.J, (fx.TENANT, fx.LID))
        job.title = "Books are my love language"
        cmd = self.db.get(fx.C, (fx.TENANT, fx.CID))
        self.old = dict(id="111", state="operator_review", hero="f"*64, source=base.a.source,
                        model=pilot.v.MODEL, artwork=fx.SHA, command=fx.CID, sha256="1"*64)
        job.output_receipts = {**(job.output_receipts or {}), pilot.v.JOURNAL: {"9:16": self.old}}
        cmd.details = {**cmd.details, pilot.MARK: {"hero": self.old["hero"]}}
        self.db.commit()

    def submit(self, a=None, execute=True):
        return pilot.submit(self.db, self.auth, a or self.a, self.png, execute=execute)

    def test_compare_once_and_preserve_previous(self):
        self.assertEqual(self.submit(execute=False)["scene"], "books")
        self.client.prepare.assert_not_called()
        self.assertEqual(self.submit(), "123")
        with self.assertRaises(HTTPException):
            self.submit()
        self.db.rollback()
        for _ in range(2):
            self.assertIsNotNone(pilot.collect(self.db, self.auth, self.a))
        self.client.create.assert_called_once()
        r = self.db.get(fx.J, (fx.TENANT, fx.LID)).output_receipts
        self.assertEqual(r[pilot.v.JOURNAL]["9:16"], self.old)
        self.assertEqual(r[pilot.JOURNAL]["state"], "operator_review")
        self.assertNotIn("drive_uploads", r)

    def test_unknown_outcome_never_replayed(self):
        self.client.create.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.submit()
        self.db.rollback()
        with self.assertRaises(HTTPException):
            self.submit()
        self.client.create.assert_called_once()

    def test_unauthorized_or_unsafe(self):
        for change in (dict(listing="99999999"), dict(artwork="2"*64), dict(scene_matches=False),
                       dict(opening_sha="0"*64), dict(campaign="something-else"), dict(adult=False)):
            with self.assertRaises(HTTPException):
                self.submit(replace(self.a, **change))
            self.db.rollback()
        self.client.prepare.assert_not_called()
        self.client.prepare.return_value = ({}, 481)
        with self.assertRaises(HTTPException):
            self.submit()
        self.client.create.assert_not_called()

    def test_campaign_cap(self):
        mark = dict(reserved=480, listing="other", hero="other", artwork="other")
        for rows, quote in (([mark]*5, 480), ([], 481), ([dict(mark, hero=self.a.hero)], 480)):
            with self.assertRaises(HTTPException):
                pilot._check_budget(rows, self.a, quote)

    def test_no_review_by_metadata(self):
        with self.assertRaises(jenca_runner.Reconcile):
            jenca_runner.story_qa_headers(b"mp4", action=True, handheld=False, audio=True, payoff=True)
        with self.assertRaises(ValueError):
            jenca_story.brief("faith", title="Fiona memorial", reviewed_scene="game")
        for title, scene in [("Book Lover Books Are My Love Language", "books"),
                             ("Hippo tribute", "memorial"), ("Dog memorial", "tribute"),
                             ("Love like Jesus", "faith"), ("Faith tic tac toe", "game")]:
            plan, meta = jenca_story.brief("romance", title=title)
            self.assertEqual(meta["scene"], scene)
            self.assertIn(jenca_story.SCENES[scene].event, plan)
            self.assertIn(jenca_story.SCENES[scene].frame, jenca_story.opening(scene))


    def test_imagegen_isolated_native_single_output(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from app.operations import jenca_opening as still

        def fake(argv, *, env, **kwargs):
            self.assertNotIn("JENCA_API_KEY", env)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertIn("read-only", argv)
            directory = Path(env["CODEX_HOME"]).joinpath("generated_images")
            directory.joinpath("native.png").write_bytes(self.png)
            return SimpleNamespace(returncode=0)

        with TemporaryDirectory(dir=".") as folder, patch.object(still.subprocess, "run", side_effect=fake), patch.object(still.subprocess, "check_output", return_value=self.png):
            cfg = SimpleNamespace(IMAGE_GENERATION_STAGING_ROOT=folder, CODEX_IMAGE_BINARY="codex")
            self.assertEqual(still._edit(cfg, folder, self.png, "Still"), self.png)
            self.assertEqual(list(Path(folder).iterdir()), [])
