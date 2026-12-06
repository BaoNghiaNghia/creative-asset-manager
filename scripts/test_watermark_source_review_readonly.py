"""Database-free tests of watermark source receipt policy.

Run: PYTHONPATH=apps/api python3 -B scripts/test_watermark_source_review_readonly.py
The policy module has no storage, database or network dependencies.
"""
import copy
import unittest

from app.modules.etsy_spy.source_review import (
    REASON, parse_source_review, prepare_source_review_payload, watermark_source_hold,
)


def request_body():
    return {
        "job_id": "00000000-0000-4000-8000-000000000001",
        "listing_key": "123456789",
        "browser_job_id": "or-" + "a" * 40,
        "source_sha256": "b" * 64,
        "target_source_sha256": "c" * 64,
        "prompt_sha256": "d" * 64,
        "reason": REASON,
        "original_send_preserved": True,
        "no_retry": True,
        "requires_authorized_source": True,
    }


def original_payload():
    return {
        "result": {"status": "needs_ai", "engine": "ai_review",
                   "source_sha256": "b" * 64, "receipt_id": "original-receipt"},
        "design_assets": [{"id": "prior-immutable-artifact"}],
    }


class SourceReviewPolicyTests(unittest.TestCase):
    def setUp(self):
        self.data = request_body()
        self.evidence = parse_source_review(self.data)[2]
        self.payload = original_payload()

    def test_valid_receipt_has_server_controlled_status(self):
        body = {**self.data, "status": "approved", "rights_verified": True,
                "print_ready": True, "reported_by": "untrusted"}
        job, listing, receipt = parse_source_review(body)
        self.assertEqual((job, listing), (self.data["job_id"], self.data["listing_key"]))
        self.assertEqual(receipt["status"], "hold")
        self.assertEqual(receipt["reported_by"], "chatgpt_assisted")
        self.assertNotIn("rights_verified", receipt)
        self.assertNotIn("print_ready", receipt)

    def test_rejects_invalid_ids(self):
        for key, bad in [("job_id", "-" * 36), ("job_id", "00000000-0000-0000-0000-00000000000g"),
                         ("listing_key", 123456789), ("listing_key", "1234"),
                         ("browser_job_id", "or-" + "x" * 40), ("browser_job_id", "or-" + "a" * 39)]:
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                parse_source_review({**self.data, key: bad})

    def test_rejects_invalid_hashes(self):
        for key in ("source_sha256", "target_source_sha256", "prompt_sha256"):
            for bad in ("", "a" * 63, "G" * 64, 123, None):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    parse_source_review({**self.data, key: bad})

    def test_rejects_false_and_non_boolean_attestation(self):
        for key in ("original_send_preserved", "no_retry", "requires_authorized_source"):
            for bad in (False, 1, "true", None):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    parse_source_review({**self.data, key: bad})

    def test_rejects_unrecognized_reason(self):
        with self.assertRaises(ValueError):
            parse_source_review({**self.data, "reason": "provider_timeout"})

    def test_append_preserves_original_receipt_and_artifacts(self):
        before = copy.deepcopy(self.payload)
        updated = prepare_source_review_payload(self.payload, self.evidence, "time-1")
        self.assertEqual(self.payload, before)
        self.assertEqual(updated["result"], before["result"])
        self.assertEqual(updated["design_assets"], before["design_assets"])
        self.assertEqual(updated["source_review"]["reported_at"], "time-1")
        self.assertTrue(watermark_source_hold(updated))

    def test_exact_replay_does_not_replace_timestamp(self):
        updated = prepare_source_review_payload(self.payload, self.evidence, "time-1")
        before = copy.deepcopy(updated)
        self.assertIsNone(prepare_source_review_payload(updated, self.evidence, "time-2"))
        self.assertEqual(updated, before)

    def test_conflicting_replay_cannot_replace_hold(self):
        updated = prepare_source_review_payload(self.payload, self.evidence, "time-1")
        before = copy.deepcopy(updated)
        for key, bad in [("prompt_sha256", "e" * 64), ("browser_job_id", "or-" + "f" * 40),
                         ("target_source_sha256", "e" * 64)]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "immutable"):
                prepare_source_review_payload(updated, {**self.evidence, key: bad}, "time-2")
        self.assertEqual(updated, before)

    def test_requires_original_needs_ai_receipt(self):
        for changes in ({"status": "needs_review"}, {"engine": "fast_cpu"},
                        {"source_sha256": "e" * 64}, {"source_sha256": None}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "does not match"):
                prepare_source_review_payload({"result": {**self.payload["result"], **changes}},
                                              self.evidence, "time")
        with self.assertRaises(ValueError):
            prepare_source_review_payload({}, self.evidence, "time")

    def test_hold_is_exact_source_bound(self):
        updated = prepare_source_review_payload(self.payload, self.evidence, "time-1")
        replaced = {**updated, "result": {**updated["result"], "source_sha256": "e" * 64}}
        self.assertFalse(watermark_source_hold(replaced))
        self.assertFalse(watermark_source_hold(self.payload))
        self.assertFalse(watermark_source_hold(None))
        self.assertFalse(watermark_source_hold({"result": {}, "source_review": {"reason": REASON}}))
        self.assertFalse(watermark_source_hold({"result": {"source_sha256": "x"},
            "source_review": {"reason": REASON, "source_sha256": "x"}}))

    def test_malformed_previous_receipt_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "immutable"):
            prepare_source_review_payload({**self.payload, "source_review": "bad"},
                                          self.evidence, "time")


if __name__ == "__main__":
    unittest.main(verbosity=2)
