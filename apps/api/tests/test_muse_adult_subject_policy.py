"""Adult-only casting: immutable historical SHA, explicit new revision and QA.
No database, renderer, production configuration or credential access.
"""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from fastapi import HTTPException
from pydantic import ValidationError
from app.modules.muse_bridge import adult_subject as age
from app.modules.muse_bridge import shared_video_policy as video
from app.modules.image_orchestrator import shared_image_policy as image

TENANT="test-adult-policy"
def image_state():
    return {"active":image.baseline(TENANT),"history":[],"acks":{}}
def video_state():
    return video._default()

def adult_image():
    state=image_state()
    image.publish(TENANT,state,{**state["active"]["settings"],"subjectAgeRule":age.RULE},"operator_adult_subject")
    return state["active"]

def adult_video():
    state=video_state()
    video._publish(state,{**state["active"]["settings"],"subjectAgeRule":age.RULE},"operator_adult_subject")
    return state["active"]

class AdultSubjectPolicyTests(TestCase):
    def test_legacy_image_snapshot_shape_and_digest(self):
        old=image.baseline(TENANT)
        self.assertNotIn("subjectAgeRule",old["settings"])
        core={k:old[k] for k in ("policyVersion","tenantId","revision","settings")}
        self.assertEqual(image.digest(core),old["sha256"])
        self.assertEqual(image.validate_snapshot(TENANT,old),old)

    def test_legacy_video_snapshot_shape_and_digest(self):
        old=video._default()["active"]
        self.assertNotIn("subjectAgeRule",old["settings"])
        core={k:old[k] for k in ("policyVersion","revision","settings")}
        self.assertEqual(video._digest(core),old["sha256"])
        self.assertEqual(video._validate_snapshot(old),old)

    def test_image_activation_preserves_history_and_clears_ack(self):
        state=image_state(); old=deepcopy(state["active"]); state["acks"]={"muse-image-01":{"old":True}}
        with patch.object(image,"mutate",side_effect=lambda tenant,expected,action:action(state)):
            result=image.activate_adult_subject(TENANT,age.Activate(expectedRevision=1))
        self.assertEqual(result["status"],"PUBLISHED")
        self.assertEqual(state["active"]["revision"],2)
        self.assertNotEqual(state["active"]["sha256"],old["sha256"])
        self.assertEqual(state["history"],[old])
        self.assertEqual(state["acks"],{})
        self.assertEqual(image.validate_snapshot(TENANT,state["active"]),state["active"])

    def test_video_activation_preserves_history_and_clears_ack(self):
        state=video_state(); old=deepcopy(state["active"])
        with patch.object(video,"_mutate",side_effect=lambda expected,action:action(state)):
            result=video.activate_adult_subject(age.Activate(expectedRevision=1))
        self.assertEqual(result["status"],"PUBLISHED")
        self.assertEqual(state["active"]["revision"],2)
        self.assertNotEqual(state["active"]["sha256"],old["sha256"])
        self.assertEqual(state["history"],[old])
        self.assertEqual(state["acks"],{})

    def test_image_rollback_does_not_remove_floor(self):
        state=image_state(); old=deepcopy(state["active"])
        image.publish(TENANT,state,{**old["settings"],"subjectAgeRule":age.RULE},"operator_adult_subject")
        image.publish(TENANT,state,{**old["settings"],"collarGapMm":155},"operator_rollback")
        self.assertEqual(state["active"]["settings"]["subjectAgeRule"],age.RULE)
        self.assertEqual(state["active"]["settings"]["collarGapMm"],155)

    def test_video_rollback_does_not_remove_floor(self):
        state=video_state(); old=deepcopy(state["active"])
        video._publish(state,{**old["settings"],"subjectAgeRule":age.RULE},"operator_adult_subject")
        video._publish(state,{**old["settings"],"castingVariantCount":500},"operator_rollback")
        self.assertEqual(state["active"]["settings"]["subjectAgeRule"],age.RULE)

    def test_delegated_patch_cannot_weaken_floor(self):
        for model in (image.Patch,video.CreativePatch):
            with self.assertRaises(ValidationError):
                model.model_validate({"subjectAgeRule":None})

    def test_new_video_ack_exact_sha_and_worker_isolation(self):
        state=video_state(); video._publish(state,{**state["active"]["settings"],"subjectAgeRule":age.RULE},"operator_adult_subject")
        active=state["active"]
        body=video.Ack(revision=active["revision"],sha256=active["sha256"],runnerVersion="runner-v2")
        with patch.object(video,"_mutate",side_effect=lambda expected,action:action(state)):
            a=video.ack("muse-01",body)
            self.assertEqual(a["status"],"ACKNOWLEDGED")
            self.assertEqual(video.ack("muse-01",body),a)
            self.assertNotIn("muse-02",state["acks"])
            with self.assertRaises(HTTPException):
                video.ack("legacy",body)
            with self.assertRaises(HTTPException):
                video.ack("muse-02",body.model_copy(update={"sha256":"0"*64}))
        with patch.object(video,"registry",return_value=state):
            self.assertTrue(video.config("muse-01")["workerAcknowledged"])
            self.assertFalse(video.config("muse-02")["workerAcknowledged"])
            self.assertFalse(video.config("muse-01")["ackRequiredForClaim"])

    def test_story_all_served_prompts_and_casting(self):
        story={"narrativePrompt":"Narrative.", "aspectPlans":{r:{
            "prompt":"Motion.", "referenceImagePrompt":"Reference.",
            "repairPromptSpec":{"template":"Repair.","instructions":"Inspect.","neverRepair":[]}
        } for r in ("9:16","16:9")}}
        unchanged=deepcopy(story)
        self.assertEqual(age.apply_story(story,video._default()["active"]),unchanged)
        active=adult_video()
        age.apply_story(story,active)
        age.apply_story(story,active)
        self.assertEqual(story["narrativePrompt"].count(age.RULE),1)
        for plan in story["aspectPlans"].values():
            for key in ("prompt","referenceImagePrompt"):
                self.assertEqual(plan[key].count(age.RULE),1)
            self.assertEqual(plan["castingProfile"]["minimumSubjectAgeYears"],18)
            self.assertIn(age.HOLD,plan["repairPromptSpec"]["neverRepair"])
            self.assertIn(age.RULE,plan["repairPromptSpec"]["template"])

    def test_qa_accept_and_hold(self):
        pin=adult_image()
        self.assertEqual(age.check_upload(pin,"adult_confirmed",person_required=True)["authority"],"worker_reported")
        self.assertFalse(age.check_upload(pin,"adult_confirmed")["independentVisualAgeVerified"])
        self.assertEqual(age.check_upload(pin,"no_generated_person")["verdict"],"no_generated_person")
        for value,reason in (("minor_appearing",age.HOLD),("uncertain",age.UNCERTAIN),(None,"subject_age_qa_required"),("no_generated_person","adult_subject_required")):
            with self.assertRaises(HTTPException) as ctx:
                age.check_upload(pin,value,person_required=True)
            self.assertEqual(ctx.exception.detail,reason)

    def test_old_pin_no_new_required_attestation(self):
        self.assertIsNone(age.check_upload(image.baseline(TENANT),None,person_required=True))
        with self.assertRaises(HTTPException):
            age.check_upload(image.baseline(TENANT),"minor_appearing")

    def test_roles(self):
        pin=adult_image()
        for role in (1,3,5,6,7,8,9,10,11,12):
            self.assertTrue(age.image_person_required(pin,role))
        for role in (2,4,13):
            self.assertFalse(age.image_person_required(pin,role))
