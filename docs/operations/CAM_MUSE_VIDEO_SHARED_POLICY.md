# CAM Muse video shared policy V1

One video-only registry under the API's persistent systemd StateDirectory:
`$STATE_DIRECTORY/muse-video-policy/registry.json`. The API creates the private (0700) directory; registry and lock are 0600. Standalone installations without StateDirectory use the protected ops directory. No database migration, external service, or direct Drive connection.

## Worker contract

Use existing account-scoped authentication and refresh GET /api/v1/muse-bridge/workers/config. Read sharedVideoPolicy and its revision, SHA and settings. New Story Lite job claims pin the snapshot inside the existing story_contract_v33 receipt. The authoritative prompt is the returned pinned per-aspect storySpecV33. If a response is truncated, fetch the existing per-listing story-contract. Never replace a suitable approved hero solely to match a new casting preference. Old pins, strict legacy jobs, image orchestration, worker permissions, provider quotas, leases and uploads remain unchanged.

Synthetic casting profiles are deterministic descriptive variations (480 by default, 100-750 supported), not stored reference photos or independently verified identities. The profile is derived from listing, artwork, aspect and hero request identity; both accounts receive the same profile for a given source. No claim of hundreds of unique generated faces or globally non-repeating actual identities.

Fixed constraints stay in the existing job contract: exact artwork, C1717, native video, allowed duration, 150 mm target, locked background/camera, natural adult identity consistency, provider budget/cooldown, private storage. The registry allows bounded creative settings only: castingVariantCount, facePresentation, expressionStyle, motionStyle, lightingStyle.

## One-location update

A user may request a global change at any worker. That worker uses its existing credential to submit POST /api/v1/muse-bridge/video-policy/proposals with:

```json
{"expectedRevision":1,"changes":{"castingVariantCount":600,"expressionStyle":"natural"}}
```

Read expectedRevision from the actual config, not this example. The response is PENDING_OPERATOR_APPROVAL or ALREADY_ACTIVE. Report the proposal ID and status; never claim the proposal is active before approval.

An authorized operator (existing distinct CAM command credential, never distributed to workers) reads GET /api/v1/muse-bridge/video-policy/operator. POST /video-policy/operator/decision with expectedRevision, action=approve and proposalId. Direct authorized changes use POST /video-policy/operator with the same body as the proposal. Reject uses action=reject; rollback uses action=rollback and rollbackRevision. Rollback publishes a new monotonically increasing revision with previous settings. Stale revision returns 409; refresh and review. Each worker has at most one pending proposal. No raw executable prompt/code or arbitrary policy key is accepted.

Workers read new revisions at normal config refresh and use pinned story spec on new work. No additional poll loop, scheduler, direct worker credentials or duplicated automation. In-flight and pre-existing pins do not change. Owner should verify each runner consumes the returned reference and motion prompts and submits proposals correctly; a server configuration read alone is not runner acknowledgment.

## Natural Commerce V4 (2026-12-02)

Source: verified nine-file CAM_MUSE_NATURAL_COMMERCE_V4-package.zip,
SHA256 `545af9cee6299d6e1565580f8a79fbf988d850f98688f46db93a692d869d7139`.
All eight manifest-listed files passed byte length and digest verification.
The approved package is adapted into bounded Python templates, not executable
worker-supplied prompt payloads. The V1 registry envelope is retained so old
snapshot hashes remain valid. The new creative profile and fixed lens pair
are optional additive settings, published together:

```json
{"expectedRevision":1,"changes":{"creativeProfile":"CAM_MUSE_NATURAL_COMMERCE_V4","heroLens9x16Mm":50,"heroLens16x9Mm":85}}
```

Use the actual current revision. Never send the draft's unsupported
policyVersion/promptTypes keys. The five managed prompt types are derived
by CAM. Old leases and existing pins retain their original revision; only
newly authorized missing reference-first Story Lite aspects use the V4
templates. Casting is audience-aware, not a fixed synthetic identity. Theme
actions are selected from bounded labels; no raw listing title enters a
render prompt. Focal length is a visual prompt instruction, not a measured
lens claim. Preserve exact artwork colors/distress, authorized garment
color and existing approved hero; no saved video regeneration.

The runner uses the returned referenceImagePrompt and prompt. For an
authorized correction only, repairPromptSpec provides the managed repair
template, allowed failure branches and required real QA slots. Do not send
unfilled slots to a renderer, or treat a repair template as a render grant.
A worker must implement the repair contract and demonstrate actual adoption
separately. No changes to native duration, lease, retry budgets, provider
refusal, source identity, or storage. The existing negative-prompt
prohibitions are embedded in the positive text for transport compatibility.

To roll back creative behavior, publish retained old settings through the
authenticated rollback endpoint while keeping the V4-capable application.
The retained V4 history and V4-pinned jobs require V4-aware validation even
after a creative rollback. Do not roll the binary back to a pre-V4 schema
after publication without a separately reviewed registry/pin migration.
Before publication, ordinary immutable-release rollback remains available.
Do not silently rewrite existing pins or delete policy history.

## Deployment and tests

Use the systemd-managed writable state root outside immutable releases. Keep ProtectSystem=strict. Run Muse test suites. Deploy through reviewed standard backend release procedure with no migration. Verify authenticated config policy, existing health, worker/operator auth separation, and story readback without claiming work. Registry updates thereafter are atomic hot-reloads without API restarts. Use version rollback for creative changes, standard immutable release rollback for code regression. Do not force render as a test.
