"""C1717 sales projection must preserve the original Etsy evidence."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from app.modules.etsy_spy import commercial_garment as c


class CommercialGarmentTest(unittest.TestCase):
    def test_examples_from_operator_table(self):
        for source, expected in (
            ("bee sweatshirt", "bee T-shirt"),
            ("pixel bee crewneck", "pixel bee T-shirt"),
            ("mama frog sweatshirt", "mama frog T-shirt"),
            ("you are enough hoodie", "you are enough T-shirt"),
            ("Dear person behind me hoodie", "Dear person behind me T-shirt"),
            ("sewing cat t shirt", "sewing cat T-shirt"),
            ("frog lover gift", "frog lover gift T-shirt"),
        ):
            with self.subTest(source=source):
                self.assertEqual(c.adapt_keyword(source, require_target=True), expected)

    def test_keep_artwork_quotes_and_avoid_source_construct(self):
        original = "The pictured cream-colored sweatshirt has a crew neckline, long sleeves and a large graphic across the front. It reads “SWEATER WEATHER” and features a frog."
        changed = c.adapt_body(original)
        self.assertIn("The T-shirt has a large graphic", changed)
        self.assertIn("“SWEATER WEATHER” and features a frog", changed)
        self.assertNotIn("cream-colored", changed)
        self.assertIsNone(c.INCOMPATIBLE.search(c._unquoted(changed)))
        self.assertIsNone(c.SOURCE_FEATURE.search(c._unquoted(changed)))

    def test_deduplicate_title_keep_niche_and_recipient(self):
        self.assertEqual(c.adapt_title("Dog and Horse Lover Sweatshirt, Heather Dark Gray Crewneck, Funny Equestrian Gift for Animal Lovers"),
            "Dog and Horse Lover T-shirt, Funny Equestrian Gift for Animal Lovers")

    def test_projection_is_idempotent_and_preserves_raw_evidence(self):
        raw = {
            "title": "Funny Frog Sweatshirt, Gift for Gardeners",
            "description": "This hoodie reads “FROG LOVE” and features green artwork.",
            "highlights": ["The sweatshirt has long sleeves and a frog graphic."]*4 + ["Printed and shipped in the USA – no import customs fees"],
            "search_terms": ["frog hoodie", "funny frog sweatshirt", "frog lover gift", "garden frog", "frog cartoon", "amphibian crewneck"],
            "published": False,
            "ytrends_evidence": {"query": "frog sweatshirt", "status": "connected"},
            "warnings": ["source_warning"],
        }
        original = deepcopy(raw)
        out = c.adapt_draft(raw)
        self.assertEqual(raw, original)
        self.assertEqual(out["ytrends_evidence"], raw["ytrends_evidence"])
        self.assertIn("source_warning", out["warnings"])
        self.assertEqual(out["target_garment"], c.GARMENT)
        self.assertEqual(out["qa_status"], "needs_fact_check")
        self.assertEqual(out["highlights"][-1], raw["highlights"][-1])
        self.assertEqual(out["metrics"]["search_terms_count"], len(out["search_terms"]))
        self.assertEqual(out, c.adapt_draft(out))
        c.validate_target(out)

    def test_scope_and_non_draft(self):
        self.assertTrue(c.enabled("creative-assets-prod"))
        self.assertFalse(c.enabled("other"))
        raw = {"published": True, "title": "hoodie"}
        self.assertEqual(c.adapt_draft(raw), raw)

    def test_reject_new_source_garment(self):
        with self.assertRaisesRegex(ValueError, "c1717_target_title_required"):
            c.validate_target({"title": "Frog Sweatshirt"})
        with self.assertRaisesRegex(ValueError, "c1717_source_garment_leak"):
            c.validate_target({"title": "Frog T-shirt", "description": "A hoodie."})
        c.validate_target({"title": "Frog T-shirt", "description": "Artwork reads “SWEATER WEATHER”."})

    def test_multi_garment_adapt_then_validate_no_crewneck_or_keyword_leak(self):
        self.assertNotIn("crew-neck", c._profile("G500")["prompt"].lower())
        raw_g500 = {
            "title": "Vintage Cat Crew-neck Sweatshirt, Oversized Comfort Colors Gift",
            "description": "This garment-dyed crewneck sweatshirt has long sleeves, a crew neckline, and reads “MEOW”.",
            "highlights": ["Heavyweight sweatshirt with crew-neck collar and cat graphic."] * 4
            + ["Printed and shipped in the USA – no import customs fees"],
            "search_terms": [
                "cat crew-neck shirt",
                "comfort colors cat tee",
                "oversized cat sweatshirt",
                "cat lover hoodie",
                "funny cat gift",
                "retro cat tee",
            ],
            "published": False,
        }
        out_g500 = c.adapt_draft(raw_g500, garment_code="G500")
        c.validate_target(out_g500, garment_code="G500")
        self.assertEqual(out_g500["target_garment"], c._profile("G500")["garment"])
        for term in out_g500["search_terms"]:
            self.assertIsNone(c._profile("G500")["incompatible_re"].search(term))
            self.assertIsNone(c._profile("G500")["source_feature_re"].search(term))
        for sku, raw_sku in (
            ("G180", {
                "title": "Funny Frog Comfort Colors Short-Sleeve T-shirt, Gift for Frog Lovers",
                "description": "Garment-dyed short sleeve tee that reads “HOP” with frog art.",
                "highlights": ["Relaxed short-sleeve hoodie graphic tee."] * 4
                + ["Printed and shipped in the USA – no import customs fees"],
                "search_terms": ["comfort colors frog tee", "short sleeve frog t-shirt", "frog lover gift", "cute frog"],
                "published": False,
            }),
            ("G185", {
                "title": "Funny Frog Crewneck Sweatshirt, Comfort Colors Gift",
                "description": "Garment-dyed crewneck sweatshirt that reads “HOP” with frog art.",
                "highlights": ["Soft crewneck t-shirt with frog graphic."] * 4
                + ["Printed and shipped in the USA – no import customs fees"],
                "search_terms": ["frog crewneck sweatshirt", "comfort colors frog shirt", "frog lover gift", "cute frog"],
                "published": False,
            }),
        ):
            out_sku = c.adapt_draft(raw_sku, garment_code=sku)
            c.validate_target(out_sku, garment_code=sku)


if __name__ == "__main__":
    unittest.main()
