# CAM_MUSE_IMAGE_SLOT_RERUN_V1 — release candidate

Purpose: the Listing Image modal can request exactly the selected image, never the entire 13-role pack.

## Operator and source identity
- POST /api/v1/etsy-spy/listings/{listing_key}/listing-images/{pack_id}/{slot}/rerun
- Body: {"confirm":true,"output_sha256":"<current SHA>"}. Requires etsy_spy.manage.
- The listing must be Picked, the image must still exist with that SHA, and the current verified Native Master must match the image. C1717 front/front_center only under the current role contract; unsupported placements and ambiguous legacy roles remain blocked. Use the exact existing CAM color metadata, not an approximate color guess.
- Persist priority 2147483647, deduplicate by tenant/listing/pack/slot/SHA. No current job preemption. Pending request is not a worker acceptance or a rendered image.

## Muse runner adoption
Do not set the protocol field until the runner actually supports this contract. Keep existing worker auth, renderer exclusion, retry and lease rules. A legacy worker must continue claiming ordinary pack jobs and never receive a single-slot job.

- GET /api/v1/muse-bridge/image-jobs/config exposes slotRerun.
- Include slotRerunProtocol: "CAM_MUSE_IMAGE_SLOT_RERUN_V1" on claim-next only after implementation; use the existing persisted claimRequestId and claimSecret replay contract.
- Inspect jobType. If regenerate_listing_image, render ONLY missingRoles (one role), use the existing latest acknowledged sharedImagePolicy and exact garmentColor; use the supplied artworkUrl and role/placement. Never fabricate missing pack outputs.
- Use the exact supplied heartbeatPath, uploadPath, statusPath and completePath instead of constructing legacy pack endpoints.
- Upload PNG with Content-Type image/png and the current X-CAM-Epoch, X-CAM-Image-Lease, X-CAM-Image-Sha256, X-CAM-Artwork-Sha256, X-CAM-Image-Role, X-CAM-Image-QA, X-CAM-Policy-Revision, X-CAM-Policy-Sha256, and exact X-CAM-Color (omit for infographic). Honor 1600–4000 native resolution.
- Upload success is staged, not publication. Finish only once the renderer is idle and outbox resolved; POST completion with epoch, lease, outcome success, rendererIdle true and outboxResolved true.
- On ambiguous upload outcome, reconcile the same SHA and never render a different output under the same grant. A retry retains the existing image until verified publication. Honor cooldown/hold and do not interrupt an in-flight render.

## Publication
The server uses revision-specific Drive identities, checks stored SHA, checks source/color/selected-image identity again and replaces only the exact gallery row transactionally. Old output provenance and files are preserved; pack manifest pointer is invalidated for rebuilding. No SMS connector write and no new schema migration.

## Release gate
The source candidate is not a live rollout. Confirm both the current Muse worker's protocol support and production compatibility, including source/placement for the actual listing, before enabling the modal in production. Test worker acceptance, upload/complete replay, rollback, deletion/history behavior, and live worker health. Do not simulate a real render or claim a production canary succeeded from fixture tests.
