# CAM Garment Color Observation V2

Independent, SHA-bound visual evidence. Existing CAM_LISTING_IMAGE_COLOR_V1 (planned or operator-verified manufacturer color) remains authoritative and unchanged. V2 stores a measured fabric-like region, approximate catalog candidates, evidence-quality score (not a probability), and input provenance. No exact dye identity can be certified from a photograph.

## Ingestion and backfill

- Extension, central Muse and Lite Muse classify the verified original PNG before the final gallery write. Optional enrichment failure does not invalidate a saved image.
- Migration 0223 adds a nullable JSON column. Backfill reads the exact saved thumbnail SHA using the existing tenant-scoped managed Drive service and writes only the observation column with a row lock and identity check. No file uploads, ACL changes, or image mutations. Original PNG observations take precedence; repeated runs skip valid observations.
- Slot 13 is not a garment photo. Slot 02 macro and ambiguous regions/shades require review. The classifier uses bilateral low-dispersion patch consensus, not a learned garment segmentation model. Results can be approximate or abstain; use a human review for close shades and nonstandard compositions.
- UI shows an approximate label and measured-color dot under each thumbnail, or a review/missing state. Tooltips show the planned color separately where available.
- Palette C1717 snapshot has 56 named colors, of which 54 have HEX. Grass and Topaz Blue cannot be directly measured until authoritative swatches are supplied. Do not invent their HEX values.

## SMS preparation

- The live SMS catalog inspection found C1717 Comfort Colors T-Shirt (56 colors) and C1717-Print-No Custom (36 colors). These are catalog templates, NOT proof of a target's chosen colors. Read the actual Target Listing colorChoices.
- An observation alone never creates verified V1 color metadata. A mismatch or uncertain observation vetoes planned representative-color mapping until operator verification. The existing V4/V4.1 planner still requires exact target choices, verified original links, receipt identity, and operator confirmation.
- No automatic SMS write, template selection, price, listing creation, or publish. Missing CAM SMS receipts require authenticated reconciliation.
- Backfill command (configured CAM service environment): python scripts/cam-garment-color-backfill.py --tenant creative-assets-prod --report ops/color-observations-v2/preview.jsonl --limit 18. Use --apply only for authorized metadata persistence. Default limit 0 covers all current Picked images.
