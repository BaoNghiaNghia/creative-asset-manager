# CAM SMS Color Match V3 — 2026-12-01

SMS Product Information snapshot: 197 configured colors across C1717/G500/G180/G185, 195 with HEX and trusted public product photo references. Excludes supplier-only colors. Corrects G185 Red, Gold and Graphite Heather. Keeps old V2 observations readable for unchanged SKUs. The default C1717 print pool is the 36-color SMS C1717-Print-No Custom variant template, version 3, not proof of actual target template membership.

## Worker-driven adoption

On NEW jobs only, a compatible runner sends `colorPlanProtocol: "CAM_SMS_COLOR_PLAN_V1"` in claim-next, preserving existing claim replay fields. CAM pins the exact SMS snapshot and role assignments to the job. With >=9 exact-SHA V10 eligible print colors, mode cam_locked supplies roleColors ("1".."13"); roles 1–4 share the base, 5–12 unique, 13 null. Otherwise needs_worker_selection: use exact Native Master and SMS allowedColors photo references, choose nine genuinely legible colors and POST /api/v1/muse-bridge/image-jobs/{jobId}/color-plan with epoch, lease, colors (base first), contrastReviewed:true BEFORE rendering. Selection is a worker attestation, not independent visual QA. Preserve returned plan across retries; cannot change after lock. Upload X-CAM-Color must match role. Old jobs and clients without opt-in retain previous contract; no force claim, migration, rerender or quota change. Central/Lite V7 remain pinned to existing contract. Extension legacy receipts can be manually assigned; current extension runtime adoption is separate.

## Gallery

Server projects colorDisplay. Show confirmed name, planned name, approximate candidate, discrepancy or Choose color; infographic has no single color. Keep raw generation claim and add independent operator_assignment bound to SKU, design SHA, image SHA and slot; authenticated manage endpoint verifies same-site JSON, Picked tenant, row lock, expected color revision and SHA and writes audit. Existing V13 SMS evidence route can now correct or confirm a previously reported color. Legacy assignments are not falsely promoted to V13 role metadata. SMS sync still requires live target choices, original SHA, confirmation and readback. No automatic SMS write.

## Scope / limitations

This is a catalog/selection/display upgrade; V2 photographic observation thresholds are not loosened. The reference URLs support runner visual matching and operator comparison; independent semantic garment segmentation or pixel calibration against reference photos is not implemented. Reprocess uncertain legacy photos from originals only after a measured canary; no automatic mass assignment. SMS snapshot refresh is explicit; no daily connector access presumed. Rollback via reviewed backend/frontend release workflow. Nested assignment metadata persists without image mutation; previous releases may not show the correction. No new secrets or dependencies.
