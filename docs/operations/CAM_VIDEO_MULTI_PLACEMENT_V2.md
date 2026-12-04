# CAM_VIDEO_MULTI_PLACEMENT_V2 — staged compatibility release

## Scope and production behavior

- Worker configuration advertises `multiPlacementPolicy`. General V2 render dispatch is NOT enabled. Existing V1.3.0 runner claims, leases, story and upload contract are unchanged.
- Two exact source-bound, operator-authorized Custom front-body relocation pilots (4499441227, 4518343741) use the existing front-center rendering contract. Admission occurs in the existing queue recovery transaction only if the immutable plan SHA, prior Muse comparative review, current generation, source and all identity checks match. The previous FAIL stays intact; the separate `customPlacementAdaptationV2` marker records the decision. The worker may receive `artworkQa.status=advisory`, `dispatchAuthorized=true`, `sourceAdvisoryPolicy=CAM_VIDEO_MULTI_PLACEMENT_V2` and `placementAdaptation`. This is approval to relocate the *output*, not a source QA PASS. Use ordinary exact claim body, existing front-center garment and upload policy. Never transfer sleeve art. Do not change existing runner defaults, leases, provider budget or holds.
- Back and left chest are review-preparation only. The current render prompt, source selection, claim and storage verification have not been upgraded for these output placements. Do not render from a preparation plan. A proposed Drive folder is not a live upload destination.
- Other/neck/hem/right chest -> front center only for a verified non-sleeve source. Sleeve/left sleeve/right sleeve/sleeve unspecified -> omitted, original preserved. Unknown -> actual source review. A sleeve-only listing should be skipped for C1717 after genuine identification; other valid torso artwork in a multi-placement source should remain eligible under the future approved selector. This release does not mutate the full source inventory or automatically skip whole listings.

## Runner compatibility preparation

Use the existing authenticated full-response transport with each worker's own identity.
1. GET /api/v1/muse-bridge/workers/config. Read `multiPlacementPolicy`. `renderDispatchEnabled=false` and `nonFrontDispatchEnabled=false` are authoritative for general V2.
2. GET /api/v1/muse-bridge/multi-placement/plans?limit=30, or filter with listing_id. Only tenant-scoped, current exact-SHA QA HOLD candidates are returned. A plan is neither a command nor a lease nor new QA.
3. For a plan with a binding, GET its artworkUrl (includes contract_sha256). CAM recomputes the plan and verifies the original bytes. Independently verify SHA256 against binding.artworkSha256; use sourceImageUrl for comparative review only.
4. Inspect source placement, specifically exclude sleeve before accepting a Custom adaptation. Record genuine observations with source/asset/plan identity. Never fabricate an acknowledgment or change QA; no V2 verdict upload exists yet. Do not generate media or claim an unsupported job from this route.
5. Back candidate 4345257487, left-chest candidate 4398161633, Custom candidate 4499441227. Preserve exact Native Master, C1717 short sleeves and trousers. Back requires rear-facing hero and fixed visible back panel; left chest is wearer's left, small logo. Use exact live contract and authorized placement-specific storage only when supported.
6. Keep existing automation enabled. Standard eligible front-center jobs, including exact Custom adaptation pilots after CAM admission, continue through /commands with the existing authoritative claim and upload contract. Never retry provider refusal, overwrite verified ratios or take another worker's active lease.

## Acceptance before general V2 dispatch

Actual installed runner source/version/hash verified for both accounts; implement and test placement handling, output prompts, source-versus-output comparative review, per-placement claim/upload identity and storage verification. Verify actual 9:16 pilot MP4 for back and left chest, plus a front adaptation, and preserve existing ratios/receipts. Only then admit remaining eligible candidates using the current Native Master and actual comparative QA. A passing code test or config read is not evidence of real renderer capability.

No provider calls or production renders are made by this planning API. No source artwork, receipt, old verdict, retry count or active lease is replaced. No database migration or new scheduler.
