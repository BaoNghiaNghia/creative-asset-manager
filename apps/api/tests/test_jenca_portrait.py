"""CAM operator reservation safety. No live credentials, billing or uploads."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import os
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image
from sqlalchemy.orm import Session

from app.operations import jenca_portrait as op
from tests import test_muse_claim_atomic as fixture
from tests.test_jenca_video import vertical_video


class OperatorTests(TestCase):
    def setUp(self):
        case = fixture.AtomicClaimTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.db = self.enterContext(Session(case.engine))
        self.auth = "Bearer " + "x" * 64
        self.enterContext(patch.dict(os.environ, {
            "CAM_MUSE_TENANT_ID": fixture.TENANT, "CAM_MUSE_COMMAND_TOKEN": "x" * 64,
            "CAM_MUSE_BRIDGE_TOKEN": "w" * 64, "CAM_MUSE_ASPECT_PHASE": "vertical_only",
            "CAM_JENCA_MODE": "jenca_first", "CAM_JENCA_MAX_CREDITS": "480"}))
        self.enterContext(patch.object(op.v, "configured", return_value=True))
        self.enterContext(patch.object(op.v, "render_key", return_value="fixture"))
        from tests.test_jenca_pack import seed
        seed(case.engine)
        self.client = self.enterContext(patch.object(op.v.mcp, "Jenca")).return_value
        self.client.prepare.return_value = ({}, 480)
        self.client.create.return_value = "123"
        self.client.poll.return_value = vertical_video()
        output = BytesIO()
        Image.new("RGB", (720, 1280), "olive").save(output, format="PNG")
        self.png = output.getvalue()
        self.a = op.Approval("test-run", fixture.LID, fixture.SHA, "c"*64,
                             sha256(self.png).hexdigest(), True, True,
                             op.v.story.brief("outdoors")[1]["openingSha"], True, collar_clear=True, limbs_natural=True)
        cmd = self.db.get(fixture.C, (fixture.TENANT, fixture.CID))
        cmd.details = {"requiredVideoAspectRatios": ["9:16"]}
        self.db.commit()

    def send(self):
        return op.submit(self.db, self.auth, self.a, self.png, execute=True)

    def test_preview_then_single_submit_and_collection(self):
        self.assertEqual(op.submit(self.db, self.auth, self.a, self.png)["topic"], "outdoors")
        self.client.prepare.assert_not_called()
        self.send()
        self.assertEqual(self.case.command_claim().status_code, 409)
        with self.assertRaises(HTTPException):
            self.send()
        self.db.rollback()
        self.assertEqual(op.collect(self.db, self.auth, self.a), vertical_video())
        row = self.db.get(fixture.J, (fixture.TENANT, fixture.LID))
        self.assertTrue(op.v.pending(row.output_receipts))
        self.assertNotIn("drive_uploads", row.output_receipts)
        self.client.create.assert_called_once()

    def test_no_retry_after_ambiguous_post(self):
        self.client.create.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send()
        with self.assertRaises(HTTPException):
            self.send()
        with self.assertRaises(HTTPException):
            op.collect(self.db, self.auth, self.a)
        self.client.create.assert_called_once()
        self.client.poll.assert_not_called()

    def test_changed_while_preparing(self):
        def before(*args):
            row = self.db.get(fixture.J, (fixture.TENANT, fixture.LID))
            row.output_receipts = {"drive_uploads": {"9:16": {"storageVerified": True}}}
            self.db.commit()
            return {}, 480
        self.client.prepare.side_effect = before
        with self.assertRaises(HTTPException):
            self.send()
        self.client.create.assert_not_called()

    def test_bad_input_or_credentials(self):
        for a in (replace(self.a, collar_clear=False), replace(self.a, limbs_natural=False),
                  replace(self.a, scene_matches=False), replace(self.a, opening_sha=""),
                  replace(self.a, adult=False), replace(self.a, print_matches=False),
                  replace(self.a, hero="d"*64), replace(self.a, artwork="e"*64)):
            with self.assertRaises(HTTPException):
                op.submit(self.db, self.auth, a, self.png, execute=True)
            self.db.rollback()
        with self.assertRaises(HTTPException):
            op.submit(self.db, "Bearer wrong", self.a, self.png, execute=True)
        self.client.prepare.assert_not_called()

    def test_ledger_and_price_guards(self):
        row = dict(listing="other", artwork="other", hero="other", reserved=480)
        op._check_budget([row]*36, self.a, 480)
        for rows, price in (([row]*37, 480), ([dict(row, hero=self.a.hero)], 480),
                            ([dict(row, artwork=self.a.artwork)], 480),
                            ([dict(row, listing=fixture.LID)], 480), ([], 481), ([], 0)):
            with self.assertRaises(HTTPException):
                op._check_budget(rows, self.a, price)
        self.client.prepare.return_value = ({}, 481)
        with self.assertRaises(HTTPException):
            self.send()
        self.client.create.assert_not_called()
