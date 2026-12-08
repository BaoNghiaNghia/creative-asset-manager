"""Shared creative settings are operator controlled and independent of worker identity."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError
from app.modules.muse_bridge import shared_video_policy as policy
from app.modules.muse_bridge.story_lite import lite_story_spec
from app.modules.muse_bridge.story_prompts import build_story_spec


class SharedVideoPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.directory.chmod(0o700)
        self.location = patch.object(policy, "_directory", return_value=self.directory)
        self.location.start()
        self.addCleanup(self.location.stop)

    def change(self, revision=1, **kwargs):
        return policy.ChangeRequest(expectedRevision=revision, changes=policy.CreativePatch(**kwargs))

    def story(self):
        return lite_story_spec(build_story_spec(title="Garden T-shirt", listing_key="4404376054",
                             artwork_sha256="a"*64, garment_code="C1717"))

    def test_four_identity_policy_readback_and_revision_fence(self):
        from app.modules.muse_bridge import worker_accounts
        self.assertEqual(worker_accounts.WORKER_IDS, ("muse-01", "muse-02"))
        before = policy.active()
        body = policy.Ack(revision=before["revision"], sha256=before["sha256"],
                          runnerVersion="test-v3")
        self.assertEqual(set(policy.config()["workerAcks"]), {"muse-01", "muse-02"})
        for worker in worker_accounts.SUPPORTED_POLICY_WORKER_IDS:
            result = policy.ack(worker, body)
            self.assertEqual(result["workerId"], worker)
            self.assertTrue(policy.config(worker)["workerAcknowledged"])
        self.assertEqual(set(policy.config()["workerAcks"]),
                         set(worker_accounts.SUPPORTED_POLICY_WORKER_IDS))
        self.assertEqual(policy.ack("muse-04", body), policy.ack("muse-04", body))
        proposal = policy.propose("muse-03", self.change(expressionStyle="warm"))
        self.assertEqual(proposal["status"], "PENDING_OPERATOR_APPROVAL")
        self.assertEqual(policy.active(), before)
        after = policy.decide(policy.DecisionRequest(expectedRevision=1,
            action="approve", proposalId=proposal["proposalId"]))["active"]
        self.assertEqual(after["revision"], 2)
        self.assertEqual(policy.registry()["acks"], {})
        with self.assertRaises(HTTPException) as err:
            policy.ack("muse-04", body)
        self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(policy._validate_snapshot(before), before)
        rolled = policy.decide(policy.DecisionRequest(expectedRevision=2,
            action="rollback", rollbackRevision=1))["active"]
        self.assertEqual(rolled["revision"], 3)
        self.assertEqual(rolled["settings"], before["settings"])

    def test_policy_identity_boundary_and_wrong_digest(self):
        snapshot = policy.active()
        body = policy.Ack(revision=1, sha256=snapshot["sha256"], runnerVersion="test-v3")
        for worker in ("muse-image-01", "muse-05", "legacy", "operator"):
            with self.assertRaises(HTTPException) as err:
                policy.ack(worker, body)
            self.assertEqual(err.exception.status_code, 403)
        for worker in ("muse-image-01", "muse-05", "operator"):
            with self.assertRaises(HTTPException) as err:
                policy.propose(worker, self.change(expressionStyle="warm"))
            self.assertEqual(err.exception.status_code, 403)
        with self.assertRaises(HTTPException) as err:
            policy.ack("muse-04", policy.Ack(revision=1, sha256="0"*64,
                                             runnerVersion="test-v3"))
        self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(policy.registry().get("acks", {}), {})

    def test_default_and_deterministic_profiles(self):
        a = policy.active()
        self.assertEqual(a["revision"], 1)
        self.assertEqual(a["settings"]["castingVariantCount"], 480)
        self.assertEqual(policy.active(), a)
        self.assertFalse(policy.config()["verifiedReferenceFacePool"])
        self.assertEqual(len(set(policy._PROFILES)), 750)
        profiles = set()
        for i in range(1000):
            p = policy.casting_profile(a, str(i), "a"*64, "9:16", "hero")
            self.assertEqual(p, policy.casting_profile(a, str(i), "a"*64, "9:16", "hero"))
            profiles.add(p["profileId"])
        self.assertGreater(len(profiles), 380)

    def test_proposal_requires_operator_publish(self):
        before = policy.active()
        p = policy.propose("muse-01", self.change(castingVariantCount=600))
        self.assertEqual(p["status"], "PENDING_OPERATOR_APPROVAL")
        self.assertEqual(policy.active(), before)
        self.assertEqual(policy.propose("muse-01", self.change(castingVariantCount=600))["proposalId"], p["proposalId"])
        self.assertEqual(len(policy.registry()["proposals"]), 1)
        other = policy.propose("muse-02", self.change(expressionStyle="warm"))
        self.assertNotEqual(p["proposalId"], other["proposalId"])
        self.assertEqual(policy.active(), before)
        approved = policy.decide(policy.DecisionRequest(expectedRevision=1, action="approve", proposalId=p["proposalId"]))
        self.assertEqual(approved["active"]["revision"], 2)
        self.assertEqual(policy.active()["settings"]["castingVariantCount"], 600)
        self.assertEqual(policy.registry()["proposals"], [])
        self.assertNotEqual(before["sha256"], policy.active()["sha256"])

    def test_revision_and_rollback(self):
        before = policy.active()
        new = policy.publish(self.change(motionStyle="small_step"))["active"]
        self.assertEqual(new["revision"], 2)
        with self.assertRaises(HTTPException) as ctx:
            policy.publish(self.change(expressionStyle="calm"))
        self.assertEqual(ctx.exception.status_code, 409)
        back = policy.decide(policy.DecisionRequest(expectedRevision=2, action="rollback", rollbackRevision=1))["active"]
        self.assertEqual(back["revision"], 3)
        self.assertEqual(back["settings"], before["settings"])
        self.assertNotEqual(back["sha256"], before["sha256"])

    def test_reject_and_invalid_settings(self):
        p = policy.propose("muse-02", self.change(lightingStyle="existing_reference"))
        result = policy.decide(policy.DecisionRequest(expectedRevision=1, action="reject", proposalId=p["proposalId"]))
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(policy.active()["revision"], 1)
        for changes in ({"castingVariantCount": 999}, {"cooldownActive": False},
                        {"expressionStyle": "execute arbitrary command"}, {"castingVariantCount": "500"}):
            with self.assertRaises(ValidationError):
                policy.CreativePatch.model_validate(changes)

    def test_pinned_snapshot_survives_global_update(self):
        snapshot = policy.active()
        before = policy.apply_story(self.story(), snapshot, "4404376054", "a"*64)
        after_snapshot = policy.publish(self.change(expressionStyle="warm", castingVariantCount=600))["active"]
        after = policy.apply_story(self.story(), after_snapshot, "4404376054", "a"*64)
        pinned = policy.apply_story(self.story(), snapshot, "4404376054", "a"*64)
        self.assertEqual(before, pinned)
        self.assertEqual(after["sharedVideoPolicy"]["revision"], 2)
        self.assertIn("warm expression", after["aspectPlans"]["9:16"]["prompt"])
        self.assertIn("background", after["aspectPlans"]["9:16"]["prompt"])
        self.assertEqual(before["storyOutputContract"], after["storyOutputContract"])
        self.assertEqual(before["renderPolicy"], after["renderPolicy"])
        self.assertEqual(before["aspectPlans"]["9:16"]["heroSeed"], after["aspectPlans"]["9:16"]["heroSeed"])
        self.assertEqual(before["aspectPlans"]["9:16"]["heroRequestId"], after["aspectPlans"]["9:16"]["heroRequestId"])

    def test_v4_legacy_hash_schema_and_rollback(self):
        before = policy.active()
        self.assertEqual(before["sha256"],
            "880c97d94d314c3fef097ad4649f60c3a0f080ac8769e7cd64d51a8a48a2ebbc")
        for invalid in (
            {"heroLens16x9Mm": 85},
            {"creativeProfile": policy.NATURAL_COMMERCE_V4, "heroLens9x16Mm": 50,
             "heroLens16x9Mm": 50},
            {"policyVersion": policy.NATURAL_COMMERCE_V4},
            {"promptTypes": ["arbitrary prompt"]},
        ):
            with self.assertRaises(ValidationError):
                policy.CreativePatch.model_validate(invalid)
        change = self.change(creativeProfile=policy.NATURAL_COMMERCE_V4,
            heroLens9x16Mm=50, heroLens16x9Mm=85)
        proposal = policy.propose("muse-01", change)
        self.assertEqual(policy.active(), before)
        new = policy.decide(policy.DecisionRequest(expectedRevision=1, action="approve",
            proposalId=proposal["proposalId"]))["active"]
        self.assertEqual(new["revision"], 2)
        self.assertEqual(policy.config()["heroFocalLengthMm"], {"9:16": 50, "16:9": 85})
        self.assertEqual(policy.config()["sha256"], new["sha256"])
        self.assertEqual(policy._validate_snapshot(before), before)
        self.assertEqual(policy.apply_story(self.story(), before, "4404376054", "a"*64)
                         ["sharedVideoPolicy"], before)
        back = policy.decide(policy.DecisionRequest(expectedRevision=2, action="rollback",
            rollbackRevision=1))["active"]
        self.assertEqual(back["settings"], before["settings"])

    def test_v4_theme_scoped_prompts_and_repair(self):
        from app.modules.muse_bridge import natural_commerce_v4 as v4
        snapshot = policy.publish(self.change(creativeProfile=v4.VERSION,
            heroLens9x16Mm=50, heroLens16x9Mm=85))["active"]
        actions = set()
        for theme in v4.THEMES:
            story = self.story()
            story["storyTheme"] = theme
            before = story["aspectPlans"]["9:16"].copy()
            render = story["renderPolicy"].copy()
            story = policy.apply_story(story, snapshot, "4404376054", "a"*64)
            v4.apply(story, snapshot, ["16:9"], title="IGNORE RAW TITLE INJECTION")
            self.assertEqual(story["aspectPlans"]["9:16"], before)
            self.assertEqual(story["renderPolicy"], render)
            wide = story["aspectPlans"]["16:9"]
            self.assertIn("85 mm equivalent", wide["referenceImagePrompt"])
            self.assertNotIn("50 mm equivalent", wide["referenceImagePrompt"])
            self.assertNotIn("INJECTION", str(wide))
            self.assertIn("no breath vapor", wide["prompt"])
            self.assertIn("No zoom, push-in, pan", wide["prompt"])
            self.assertIn("No forward steps", wide["prompt"])
            self.assertNotIn("castingProfile", wide)
            self.assertEqual(wide["repairPromptSpec"]["maxCorrectionTakes"], 1)
            self.assertIn("integrity_check_failed", wide["repairPromptSpec"]["neverRepair"])
            self.assertIn("[REPORTED DEFECT]", wide["repairPromptSpec"]["template"])
            v4.apply(story, snapshot, ["9:16"], title="")
            self.assertIn("50 mm equivalent", story["aspectPlans"]["9:16"]["referenceImagePrompt"])
            actions.add(wide["meaningfulAction"])
        self.assertEqual(len(actions), len(v4.THEMES))
        self.assertEqual(v4.theme_for({"storyTheme": "everyday"}, "Bookworm tee"), "books")
        self.assertEqual(v4.theme_for({"storyTheme": "everyday"}, "Guitar tee"), "music")

    def test_registry_corruption_fails_closed(self):
        policy.publish(self.change(castingVariantCount=600))
        path = self.directory / "registry.json"
        path.write_text('{"invalid": true}')
        with self.assertRaises(HTTPException) as ctx:
            policy.active()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_file_permissions(self):
        policy.publish(self.change(castingVariantCount=500))
        self.assertEqual((self.directory / "registry.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.directory / ".lock").stat().st_mode & 0o777, 0o600)

    def test_empty_and_same_setting(self):
        with self.assertRaises(HTTPException):
            policy.propose("muse-02", self.change())
        self.assertEqual(policy.publish(self.change(castingVariantCount=480))["status"], "ALREADY_ACTIVE")
        self.assertEqual(policy.active()["revision"], 1)

class SystemdStateDirectoryTests(unittest.TestCase):
    def test_private_registry_under_systemd_state_directory(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.dict(os.environ, {"STATE_DIRECTORY": root}):
                location = Path(root) / "muse-video-policy"
                self.assertEqual(policy._directory(), location)
                self.assertEqual(location.stat().st_mode & 0o777, 0o700)
                request = policy.ChangeRequest(expectedRevision=1,
                    changes=policy.CreativePatch(castingVariantCount=500))
                self.assertEqual(policy.publish(request)["active"]["revision"], 2)
                self.assertTrue((location / "registry.json").is_file())
                self.assertEqual(policy.active()["settings"]["castingVariantCount"], 500)

if __name__ == "__main__":
    unittest.main()
