import copy
import hashlib
import json
import unittest
from app.modules.muse_bridge.multi_placement import plan, VERSION, IDENTITY_CHECKS, contract
from app.modules.muse_bridge import multi_placement as mp
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

def row(position="unknown", observed="back", *, reviewed=True):
    j="12345678-1234-4234-8234-123456789abc"
    a="a"*24
    sha="b"*64
    src="c"*64
    url="https://i.etsystatic.com/source.jpg"
    receipt={}
    if reviewed:
        rid=hashlib.sha256(json.dumps(["CAM_NATIVE_PLACEMENT_REVIEW_V1",j,a,sha,url],
            separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
        receipt["visual_qa"]={"artwork_sha256":sha,"reviewer":"muse","verdict":"fail",
            "confidence":.98,"checks":{**{k:True for k in IDENTITY_CHECKS},"placementChecked":False},
            "placement_review":{"policy":"CAM_NATIVE_PLACEMENT_REVIEW_V1",
            "jobId":j,"assetId":a,"placementReviewId":rid,"observedPlacement":observed}}
    return {"listing":"1234567890","status":"qa_hold","source_state":"qa_hold","attempts":0,
        "leased":False,"active_command":False,"blocked":False,"artwork_sha":sha,
        "extract_id":j,"extract_status":"completed","source_sha":src,
        "source_url":url,"review_source_url":url,"receipts":receipt,
        "assets":[{"id":a,"output_sha256":sha,"source_sha256":src,
        "artwork_kind":"native_master_v2","method":"imagegen","position":position}]}

class PlacementPlanTest(unittest.TestCase):
    def test_back_requires_new_review_not_auto_pass(self):
        r=row(); before=copy.deepcopy(r); p=plan(r)
        self.assertEqual(p["state"],"fresh_comparative_review_required")
        self.assertEqual(p["binding"]["placement"],"back")
        self.assertFalse(p["renderAuthorized"])
        self.assertTrue(p["review"]["preservePriorVerdict"])
        self.assertEqual(r,before)
        self.assertEqual(p["renderPlan"]["relativeFolder"],"listing_1234567890/design_"+"b"*16+"_back/video_ugc")
        self.assertIn("back-facing",p["renderPlan"]["heroPromptByAspect"]["9:16"])
        self.assertEqual(p["renderPlan"]["requiredWorkerContract"],VERSION)
    def test_left_chest_does_not_use_center_placement(self):
        p=plan(row(observed="left_chest"))
        self.assertEqual(p["binding"]["placement"],"left_chest")
        self.assertIn("wearer's LEFT chest",p["renderPlan"]["heroPromptByAspect"]["16:9"])
        self.assertIn("Do not enlarge",p["renderPlan"]["heroPromptByAspect"]["16:9"])
    def test_known_back_without_review_still_needs_review(self):
        p=plan(row(position="back",reviewed=False))
        self.assertEqual(p["state"],"fresh_comparative_review_required")
        self.assertIsNone(p["binding"]["priorReviewFingerprint"])
    def test_other_adapts_to_front_after_sleeve_check(self):
        r=row(observed="other");before=copy.deepcopy(r);p=plan(r)
        self.assertEqual(p["state"],"fresh_comparative_review_required")
        self.assertEqual(p["binding"]["sourcePlacement"],"other")
        self.assertEqual(p["binding"]["placement"],"front_center")
        self.assertTrue(p["review"]["confirmSourceIsNotSleeve"])
        self.assertFalse(p["renderAuthorized"])
        self.assertIn("150 mm",p["renderPlan"]["heroPromptByAspect"]["9:16"])
        self.assertEqual(p["renderPlan"]["relativeFolder"],"listing_1234567890/design_"+"b"*16+"_front/video_ugc")
        self.assertEqual(r,before)
    def test_known_custom_without_review(self):
        p=plan(row(position="other",reviewed=False))
        self.assertEqual(p["binding"]["placement"],"front_center")
        self.assertTrue(p["review"]["confirmSourceIsNotSleeve"])
    def test_sleeves_never_transferred(self):
        for pos in ("left_sleeve","right_sleeve","sleeve","sleeve_unspecified","long_sleeve"):
            p=plan(row(position=pos,reviewed=False))
            self.assertEqual(p["state"],"sleeve_omitted_c1717")
            self.assertFalse(p["renderAuthorized"])
            self.assertIsNone(p["outputPlacement"])
            self.assertNotIn("renderPlan",p)
        self.assertEqual(plan(row(observed="sleeve"))["state"],"sleeve_omitted_c1717")
    def test_inventory_sleeve_overrides_ambiguous_other(self):
        r=row(position="other",reviewed=False)
        r["assets"][0]["inventory_v3"]={"region":"sleeve_unspecified"}
        self.assertEqual(plan(r)["state"],"sleeve_omitted_c1717")
    def test_unknown_is_not_custom(self):
        self.assertEqual(plan(row(position="unknown",reviewed=False))["state"],"placement_not_confirmed")
    def test_hem_and_neck_adaptation(self):
        for pos in ("hem","neck","right_chest"):
            p=plan(row(position=pos,reviewed=False))
            self.assertEqual(p["binding"]["placement"],"front_center")
            self.assertEqual(p["binding"]["sourcePlacement"],pos)
    def test_custom_cannot_override_known_back(self):
        self.assertEqual(plan(row(position="back",observed="other"))["state"],"placement_unsupported_or_conflicting")
    def test_source_sha_mismatch(self):
        r=row();r["assets"][0]["source_sha256"]="d"*64
        self.assertEqual(plan(r)["state"],"current_master_missing_or_ambiguous")
    def test_artwork_sha_mismatch(self):
        r=row();r["assets"][0]["output_sha256"]="d"*64
        self.assertEqual(plan(r)["state"],"current_master_missing_or_ambiguous")
    def test_url_mismatch(self):
        r=row();r["review_source_url"]="https://i.etsystatic.com/other.jpg"
        self.assertEqual(plan(r)["state"],"current_source_unverified")
    def test_binding_mismatch(self):
        r=row();r["receipts"]["visual_qa"]["placement_review"]["placementReviewId"]="d"*64
        self.assertEqual(plan(r)["state"],"prior_review_binding_unverified")
    def test_actual_text_defect_not_admitted(self):
        r=row();r["receipts"]["visual_qa"]["checks"]["originalTextPreserved"]=False
        self.assertEqual(plan(r)["state"],"genuine_or_unverified_qa_hold")
    def test_metadata_conflict(self):
        self.assertEqual(plan(row(position="left_chest",observed="back"))["state"],"placement_unsupported_or_conflicting")
    def test_provider_hold(self):
        r=row();r["blocked"]=True
        self.assertEqual(plan(r)["state"],"explicit_hold")
    def test_active_and_previous_media(self):
        for key in ("active_command","leased","attempts"):
            r=row();r[key]=True
            self.assertEqual(plan(r)["state"],"active_or_prior_media")
        r=row();r["receipts"]["drive_uploads"]={"9:16":{"storageVerified":True}}
        self.assertEqual(plan(r)["state"],"active_or_prior_media")
    def test_duplicate_exact_master_ambiguous(self):
        r=row();r["assets"].append(copy.deepcopy(r["assets"][0]))
        self.assertEqual(plan(r)["state"],"current_master_missing_or_ambiguous")
    def test_non_review_hold_unchanged(self):
        r=row();r["status"]="submitted"
        self.assertEqual(plan(r)["state"],"not_review_hold")
    def test_deterministic_contract(self):
        r=row()
        self.assertEqual(plan(r)["contractSha256"],plan(copy.deepcopy(r))["contractSha256"])
        self.assertNotEqual(plan(r)["contractSha256"],plan(row(observed="left_chest"))["contractSha256"])

    def test_config_is_additive_not_permission(self):
        cfg=contract()
        self.assertEqual(cfg["version"],VERSION)
        self.assertFalse(cfg["renderDispatchEnabled"])
        self.assertFalse(cfg["workerAdoptionVerified"])
        self.assertTrue(cfg["planIsNotClaimOrQaApproval"])
        self.assertEqual(cfg["sourceToOutput"]["other"],"front_center")
        self.assertIsNone(cfg["sourceToOutput"]["left_sleeve"])

    def test_exact_custom_admission_retains_failed_review(self):
        r=row(observed="other")
        r["receipts"]["visual_qa"]["checks"]["placementChecked"]=True
        v=plan(r)
        job=SimpleNamespace(tenant_id=mp.PILOT_TENANT,listing_key=r["listing"],
            status="qa_hold",source_state="qa_hold",attempts=0,
            lease_hash=None,lease_expires_at=None,artwork_asset_path=None,
            artwork_sha256=r["artwork_sha"],product_image_url=r["source_url"],
            output_receipts=copy.deepcopy(r["receipts"]))
        original=copy.deepcopy(job.output_receipts["visual_qa"])
        with patch.object(mp,"CUSTOM_FRONT_PILOTS",{job.listing_key:v["contractSha256"]}):
            self.assertTrue(mp.admit_custom_front(job,v,datetime.now(timezone.utc)))
            self.assertEqual(job.status,"pending")
            self.assertEqual(job.source_state,"ready_for_muse")
            self.assertEqual(job.output_receipts["visual_qa"],original)
            self.assertEqual(mp.custom_binding(job),v["binding"])
            self.assertEqual(job.attempts,0)
            self.assertFalse(mp.admit_custom_front(job,v,datetime.now(timezone.utc)))
            job.product_image_url="https://i.etsystatic.com/changed.jpg"
            self.assertIsNone(mp.custom_binding(job))
            job.product_image_url=r["source_url"]
            job.output_receipts["visual_qa"]["checks"]["originalTextPreserved"]=False
            self.assertIsNone(mp.custom_binding(job))

    def test_no_admission_for_unapproved_or_sleeve(self):
        r=row(observed="other")
        v=plan(r)
        job=SimpleNamespace(tenant_id="other-tenant",listing_key=r["listing"],
            status="qa_hold",source_state="qa_hold",attempts=0,
            lease_hash=None,lease_expires_at=None,artwork_asset_path=None,
            artwork_sha256=r["artwork_sha"],product_image_url=r["source_url"],
            output_receipts=copy.deepcopy(r["receipts"]))
        with patch.object(mp,"CUSTOM_FRONT_PILOTS",{job.listing_key:v["contractSha256"]}):
            self.assertFalse(mp.admit_custom_front(job,v,datetime.now(timezone.utc)))
            job.tenant_id=mp.PILOT_TENANT
            self.assertFalse(mp.admit_custom_front(job,v,datetime.now(timezone.utc)))
            self.assertFalse(mp.admit_custom_front(job,plan(row(observed="sleeve")),datetime.now(timezone.utc)))
            self.assertEqual(job.status,"qa_hold")

if __name__=="__main__":
    unittest.main()