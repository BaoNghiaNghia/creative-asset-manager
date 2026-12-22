# CAM_SMS_MOCKUP_SYNC_V41 — incremental target pictures

This release adds an operator-driven review path; CAM never calls SMS itself.

- Each current-master pack can be reviewed as soon as one original is saved. The old full-pack V4 readiness remains separately available.
- Verify only the next 1–6 original PNGs using the already-approved shared Drive root and exact SHA-256. Never use thumbnails. Originals below 2000 px are explicit opt-in via allow_low_resolution; they are not certified final-quality.
- Missing color metadata and missing target colorChoices are warnings, not image blockers. Only use the exact configured garment/target name; never infer a shade. The infographic is not color-tagged. Once the operator verifies metadata for an existing slot, plan a position-based color-only update if supported. Never overwrite an existing conflicting color.
- Gallery follows append order, min(9, actual photo count). No reordering, removing, replacing, template selection, price, SEO, video, reference-image edits, or new Idea creation.
- Existing receipt for the exact Idea and target is required. The V3 SMS Sync control records the Idea receipt with MANAGE permission.
- Read current SMS listing_ideas and every page of listing_idea_pictures (links_only). Normalize snapshot to files [{position,file}], gallery (integer or null), colors (position-to-name object or null), color_choices (actual live mockupPlan.colorChoices or []). Null is unobserved, never assumed verified. Do not copy the catalog template choices as if they were target choices.

## Operator API (authenticated MANAGE, same-site JSON)

GET listing-idea-preflight: sms_mockups_v41 includes available slots, below-2000 slots, missing color metadata and pending operation id/count. Use the actual pack review SHA.

POST /listings/{listing_key}/sms-mockups-incremental-prepare:
confirm=true, pack_id, garment_code, expected_pack_sha256, target_id, shop, snapshot, allow_low_resolution.
This reserves one exact local operation before any SMS write, using the existing Picked draft JSON, not a new table. It returns an operation_id and the exact update-only payload. Show all changes and obtain explicit SMS confirmation. No automatic SMS write.

After sending via authorized SMS MCP, read all photos and mockupPlan again. POST /listings/{listing_key}/sms-mockups-incremental-readback:
confirm=true, operation_id, snapshot, outcome=applied | partially_applied | not_applied.
Only report applied after confirming ordered correspondence to the reserved images. Partially_applied requires confirming the exact appended prefix and that no external write is still outstanding. Not_applied requires confirming no pending external write and an unchanged snapshot. A mismatched count, file identity, pack/master or untracked existing picture list blocks automatic continuation. Never clear a pending operation just to retry. SMS picture bytes are not independently certified by CAM.

If the SMS plan does not expose gallery or colors, readback reports the limitation. Resume only after fresh operator readback. The original V4 planner cannot be used on a target with V4.1 progress. No quota bypass.

## C1717 Picked ten-image handoff (2026-12-21)

Use only the active pack with verified_ten=true in SMS preflight. It requires ten distinct original receipts and matching QA, one palette bound to the active generation, the current artwork and one storage-verified 9:16 video. Check the live Etsy ID, shop, target, video and picture pages first. Require the exact current Idea receipt. Reconcile a stale report from live SMS before preparing more pictures. Do not create a second Idea, restore a discarded one or duplicate an existing video.

Use the incremental route with the actual color_choices and observed position map, including an empty object for a verified empty map. Request native originals below 2000 px only with explicit allow_low_resolution. Sequence 1 through 10 in two calls (6 then 4), with readback after each. Map only 1 and 5 through 10. The operator correction takes precedence over the exact saved shade. A review-only observation cannot supply a color. A contradictory candidate or a name unavailable in the live target holds that tag for review. Never substitute a similar name. The other views and the infographic do not receive tags. Report unresolved tags independently of media counts.

The prior V13 evidence endpoint cannot convert a Picked set. Correct colors via the existing per-image SHA and revision protected assignment API. A changed pack requires a fresh preflight. The original legacy preview and observation rules continue to apply to non-Picked sets.

## 2026-12-21 · C1717 Main anchor and template cutover

This section supersedes the historical 13-role and partial-upload instructions.
The old color-evidence route is retired. Only a complete active C1717 ten-image
set with role-specific receipts is eligible. Compare the live target choices
to all seven planned colors before the first batch. Reject unsupported dyes,
misplaced labels and conflicts. Use slots 1 and 5 through 10 only. Keep the
SMS confirmation and readback workflow, including the 6+4 upload limit.
The shop template and available verified supplier fronts currently intersect
on seven colors. Refresh their intersection when the template changes.
Never rename unsupported fabric using a similar color.

Deploy API together with the version 1 Main anchor dispatcher. Stale workers
can drain existing deliveries but cannot claim new production listing roles.
CAM binds each dependent role to the approved Main digest. The infographic
also binds to the four approved photos. Reject a changed reference at export.
Retain existing pending, unconfirmed and discarded jobs. No schema migration,
credential rotation, new external service, or new runtime dependency.

Run app.operations.picked_main_refresh with --mode check first. Review the
individual scope, then run --keys with the same selection and proof in test
mode before apply. The transaction archives the previous plan and keeps all
previous images. New generations reference unchanged originals, including
the approved Main. Recreate worn views that predate the latest Main, a
changed dye, and the dependent infographic. No worker Send happens in this
command. Existing dispatches and unresolved evidence must be accounted for.
A gallery with a primary color change needs separate review.

Rollback uses the previous deployment and the paired dispatcher backup.
Before reverting, preserve in-flight receipts and stop new claims. A release
rollback does not roll back job data or SMS. Check the immutable pack history
and reconcile all new sends before reverting any individual generation.

### 2026-12-22 · Picked detail review and waiting Main priority

For a single inherited C1717 detail with visually incorrect artwork, run `app.operations.picked_main_refresh --keys LISTING --stale-detail-sha SHA256`. The digest must identify the original slot 2. This is for a detail older than the approved Main, without an existing slot 2 Main binding. The other nine roles must already match the validated Main, panel and palette. Verify the listing has no delivered mockups in SMS. The operator archives the existing set on Drive, carries the verified photos by identity, and queues slot 2 only. Inspect the replacement artwork before any SMS delivery.

For idle full Main renewals only, use `--keys LISTING ... --expedite-waiting` separately. It applies the existing preferred queue order. It cannot claim, dispatch or cancel a task. Check the archived batch, run the default read-only check, then repeat the same selection with `--proof DIGEST --mode test` and finally `--proof DIGEST --mode apply`. Stop on a changed selection, a claim, or a conflict. Verify the returned state and the archived receipts. No automatic SMS upload.

This operator update requires normal CAM deployment and existing operator permissions. It has no API, schema, dependency, credential or sharing changes. Use the normal backend rollout with `--no-migrate`. The preceding Drive-aware release can read the plans. Rolling back code leaves accepted jobs intact. Preserve their history and reconcile new receipts before another repair.
