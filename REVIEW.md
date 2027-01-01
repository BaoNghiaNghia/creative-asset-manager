## 2027-01-01 — TikTok Spy daily Picked totals

The daily Etsy count requires a tenant-scoped listing and excludes automatic Later matches. Amazon counts distinct selected listing keys with a matching source in the same tenant. Both tabs use these counts. This excludes orphan selections from Eligible as well as Picked. No changes to writes, permissions, secrets, dependencies or schema. The mixed-market test failed on the old code. All 37 targeted tests passed after the change, including the 06:00 cutoff, unpick and tenant checks. Compare the 28 daily buckets per marketplace after rollout. Restore the previous backend with scripts/cam-rebuild-backend.sh --rollback if counts diverge or service health fails.

## 2026-12-30 — Picked Etsy titles

Picked skips the Etsy listing number and the empty metadata container when no link exists. Tests check the Etsy link and retained numbers for Eligible and Later. Keys still identify rows and actions. This frontend-only change needs no migration, credentials, permission changes or new dependencies. Roll back through the previous frontend release.

## 2026-12-30 — Full Tiktok Spy MCP access for all users

Granted `etsy_spy.read` and `etsy_spy.manage` to default `viewer` and `operator` roles, expanded Tiktok Spy MCP tools (`cam_etsy_spy_query`, `cam_etsy_spy_get_listing`, `cam_etsy_spy_action`, `cam_tiktok_trending_music`, `cam://etsy-spy/*`) across unified Etsy & Amazon ASINs, Multi-Garment Sequential Bundles (`C1717`, `G180`, `G185`, `G500`), and all 39 UI workflow actions, pre-selected full Read & Write scopes on `/settings/mcp`, and added direct MCP navigation in Tiktok Spy and the workspace sidebar. All backend authorization/MCP suites and frontend Vitest/TypeScript checks passed.

## 2026-12-30 — TikTok Spy title

Scoped the decorative SVG to the TikTok Spy heading. Chrome fixture checks passed at 320, 390, 440, 768, 1024, 1280, 1440, 1600, 1920 and 2160 CSS pixels. The icon follows the 16–20 px title, with no toolbar overflow or new browser errors. Picked still selects and the heading retains its accessible name. Physical devices were not tested. No API, data, dependency or permission changes. Rollback uses the previous frontend release.

## 2026-12-28 — Single-row TikTok Spy toolbar

Chrome and Firefox fixture PASS for desktop, tablet and phone viewports from 320 to 2240 px.

## 2026-12-23 — Continue Picked dispatch while a result awaits reconciliation

A Codex CLI had a fresh ready signal and 19% weekly capacity, but its previous gallery had an unconfirmed Send without any CAM receipt for more than 18 hours. A normal automatic claim now considers other galleries after the existing 30-minute review delay. Only the matched Codex owner with fresh ready capacity can yield. A current preview, receipt mismatch, revision, quota observation, active lease, manual QA hold, or targeted claim prevents this fallback. The held Send and its ticket remain on the original worker for late delivery. No retry or fabricated approval occurs. The newly reserved gallery still runs to ten. An unresolved gallery can still require operator review.

The Windows sampler can report a fresh 1% reserve veto to CAM for at most 90 seconds per sample. This short recheck is not a provider reset. Stop controls, active work, cooldowns, account binding and actual dispatch admission take precedence. The installer verifies the known file digest and retains a rollback copy.

Reproduced the stall before the change. All 137 focused backend checks passed, including late receipt, target isolation, missing Send, QA hold, stale capacity and gallery continuity. The Windows candidate passed 37 capacity checks and 33 routing and quota tests. No database migration, dependency, new flag, permission, credential, provider, or asset changes. Use the reviewed backend release with --no-migrate. In CAM-Codex-CLI run node align-listing-reserve-1223.mjs check then install. Verify the fresh roster and real Send and gallery receipts. To undo the sampler change use the same installer with rollback. After outstanding work settles use scripts/cam-rebuild-backend.sh --rollback --no-migrate if this is still the active release and the previous revision is verified. Preserve all journals.

## 2026-12-23 — Fit native artwork at extraction

Store visible bounds with the source SHA at ingestion. Use a fitted preview and derived ink for the C1717 gallery and direct video overlays. Keep the untouched original, the 80% print rule, existing approvals and legacy receipts. Windows native intake uses a strict long edge above 600 px. See docs/operations/CAM_VISIBLE_INK_FIT.md.

## 2026-12-22 — Complete each Picked gallery before taking another

The production skill-only queue now persists each assignment in its existing worker roster. It also recognizes an in-flight dispatch from the previous version. A review, retry delay or ambiguous result keeps the assignment even after five minutes. No new dispatch is permitted for an unresolved Send. When a worker is unavailable, another eligible worker may continue a safely released slot. A busy worker retains its turn. Removing a listing from scope or retiring its pack releases the assignment.

Priority is limited to the 42 measured tenant, listing, pack and Picked timestamp combinations. It survives progress past two images. Re-picks and renewals do not inherit it. Shared workers may prefer this batch or their assigned gallery while existing extraction work, credentials, daily caps, approval and receipt checks remain in force. A worker can wait indefinitely if review never resolves. Investigate its original receipt without replaying the dispatch.

162 focused API tests passed in isolation. They include two competing galleries through 20 approved slots, a two-hour wait, restart, explicit targeting, exact membership, changed receipts, backoff and quota handoff. There is no migration, new flag, new dependency, secret change, image replacement or manual database update. Deploy the standard backend with --no-migrate. Verify live version, health, roster assignments and membership. After reconciling outstanding work, scripts/cam-rebuild-backend.sh --rollback --no-migrate restores the previous scheduler, which ignores the additive roster field.

## 2026-12-22 — Picked gallery continuation

Workers used to request another listing during private preview approval. After approval, another worker could claim the next role first. The roster now remembers the listing, pack, child and a five-minute deadline. The original worker waits for automatic review, then prefers the same gallery. A fresh, available peer keeps its own turn. A stale, paused or quota-limited peer releases the preference. Targeted requests keep their existing scope.

Expiry never closes a dispatch or certifies an image. A held role still requires its original receipt or the existing verified recovery flow. Busy workers may lose their preference. Waiting for a missing receipt can cost up to five minutes of worker time. Multiple workers can still complete separate galleries in parallel.

The new integration tests reproduce a premature switch and a peer taking the next role. They verify all ten distinct slots and the final transition, quota handoff, timeout with no replay, disabled approval, a competing partial set and stale identities. The focused API suite passed 146 tests using isolated data and simulated storage receipts.

No migration, dependency, new flag, credential, access rule or Windows update is needed. Use the standard backend release with --no-migrate. The previous release ignores the optional roster field. Roll back via scripts/cam-rebuild-backend.sh --rollback and verify API and worker health.

## 2026-12-22 — CAM vertical product video

Jenca rejects landscape, mismatched pricing, stale runner submissions and missing shot evidence. The portable runner reports observed frames and a hard cut against the exact native digest. Independent review stays pending. Continuous refill defers landscape after verified portrait delivery. Existing leases, accepted legacy attempts, Muse rendering, tenant checks and spending controls are preserved. Tests use an isolated database, simulated provider and MP4 headers. Real edit quality and runner adoption still need verification before rollout with spending enabled.

No schema, dependency, secret, service permission or billing flag change. Deploy through the backend release script. Before paid use, roll back through the previous backend release. If any Jenca jobs are accepted later, drain and reconcile before rollback.

## 2026-12-21 — SMS mapping for ten-image Picked sets

The current Picked set supplies ordered slots 1 to 10. The main and colorways (1 and 5 to 10) are the only variant candidates. Exclude retired sets, duplicate images, stale or partial receipts, discarded Ideas and mismatched video masters. Only a validated assignment or matching saved plan can supply a name. Hold conflicting or unsupported tags. The original 2000 px full-export check and the incremental explicit native-size opt-in still apply.

Tests cover mixed history, 6+4 delivery, retry and remote file changes, missing video, mismatched designs, missing QA, operator overrides and unsupported colors. The authenticated operator still owns live confirmation and readback. No changes to DB schema, dependencies, worker admission, credentials or sharing. Roll back with the preceding backend release. Resolve any pending external operation before continuing. Rollback does not undo remote changes.

## 2026-12-21 — Muse-03 Video only

The disabled Image credential can read its stop status. No claim, policy ACK or resume is granted. Video requires an explicit null Image mapping in the reviewed binding and retains account fencing. The historical MP4 transport check verifies length and digest under pending Video auth and cannot store media or change admission. Negative tests cover collision, wrong role, revoked credentials, mismatched digest and attempts to store horizontal footage. No registry, database or secret edits. For rollback before enrollment, return to the preceding release. After enrollment first drain and restore a compatible registry snapshot.

## 2026-12-21 — Muse-03 enrollment boundary

Pending Video 03 gains a bounded native container check and an exact operator-pinned canary transfer. Tests cover tenant and credential isolation, revocation, immutable replay, readback and blocked Image admission. No new dependency, migration, job grant or credential rotation. The previous backend can be restored without changing the worker roster. Real independent renderer evidence is still required.

## 2026-12-18 — Strict Listing Image source isolation and media admission

Production Picked Listing Image claims and new starts require C1717_SKILL_ONLY_V1 plus the existing worker skill-only assertion. Strict grants omit source photos, source view geometry and listing titles; the original source digest and named artwork placement remain storage identity. A legacy gallery cannot be promoted to the new policy. Existing started work and historical receipts remain eligible for reconciliation under their original policy; new starts require the strict marker. Unverified legacy galleries are held, not deleted. The upgraded worker must verify exact reference hashes and use only same-policy approved generated role photos. The version marker alone is not proof of actual native provider inputs.

RequestCapacity now includes Etsy UGC video/poster GET/HEAD in the media gate, with a separate limit of three video requests when the pool has twelve connections. Auth, tenant ACL, cache expiration, rollback and idempotency are unchanged. Admission failures remain 503 before dispatch. This reserves API capacity for receipt writes and artwork reads but does not eliminate poster traffic; edge delivery, client lazy loading and polling remain separate work.

65 focused tests passed including source/title traps, mixed-gallery isolation, denial of an unversioned start and concurrent poster burst isolation. No database migration, dependency, secret, public media access or storage changes. Deploy with the standard no-migration immutable backend release; coordinate strict worker upgrade and verify live health and new grants. Roll back via the retained previous release if needed, but do not permit new legacy Listing Image sends without an explicit operator decision.

## 2026-12-18 — API capacity during concurrent Etsy sync

An async agent request may authenticate with a synchronous SQLAlchemy session and then await its body. A concurrent blocking checkout can prevent earlier requests from finishing and returning connections. PostgreSQL deployments now queue API calls before dispatch using an ASGI semaphore. With the current pool of 12, up to nine API requests run at once, including at most six simultaneous Etsy media reads. Readiness stays outside that queue and still checks its dependencies. No request bodies are read by the limiter.

Waiting beyond four seconds returns a retryable 503 with Retry-After before dispatch. No timeout, cancellation or replay is introduced for an admitted operation. The gate releases permits on cancellation and exceptions. Trusted hosts, CORS, authentication and tenant checks are preserved. Slow downloads can delay other traffic. Monitor 503s, pool timeouts and agent acknowledgements.

68 focused tests passed. With a local synchronous pool of 12 and 48 concurrent requests, the unguarded model timed out on 36 checkouts. All 48 succeeded under admission control with a peak of nine checkouts. No migration, permissions, secrets, dependency or worker code changes. Use the standard guarded backend release with schema compatibility verification. Roll back to the previous backend release if needed.

## 2026-12-18 — Picked missing roles

The original authenticated worker can report settled empty invocations. Verify the prior dispatch, plan, ticket, gallery, SMS eligibility and receipt conflicts under lock. Allow at most two fresh attempts per missing role including operator retries. Never retry on elapsed time alone. Roll back with the preceding release and keep dispatch history. No migrations, secrets or dependencies change.

## 2026-12-18 — Automatic approval for native Picked photos

The operator approved three pilot sets and automatic acceptance of subsequent Picked listing photos, including open and unlinked products. Exclude all known SMS discards. This uses CAM's existing lifecycle projection. It does not remotely sync or publish SMS ideas. Native dimensions and content stay intact. No change to artwork rights, print approval, 2000px Drive manifest eligibility, generation prompts, slots or reference order.

The existing fleet keeps authority over each send. Recheck tenant, membership, source, deletion, lease, hold and original dispatch before storage and again under the normal locks. Only verified image pairs can enter the gallery. The approval evidence is saved with the same plan as the exact gallery receipts. Keep the old internal receipts. Private storage uses existing authorized Drive folders only. No schema, dependency, credential, firewall or IAM changes. A failed save leaves the role on hold. Orphaned uploads after a scope change must be reconciled by digest and never blindly removed.

Focused isolated tests cover the operator batch, missing images, incorrect source, discarded or removed listings, changed bytes, native size, storage and duplicate delivery. This needs only the normal backend release with --no-migrate. Set CAM_PICKED_NATIVE_AUTO=0 and restart the API to stop new automatic approvals. For release rollback, drain active work first and use the preceding backend. Keep all receipts. The old UI projection can show sub-2000 photos as pending again.

## 2026-12-17 — Empty Design recovery after new work

The existing tenant lock now covers both passes, including discovery of fresh Eligible work. Retain the same extraction access checks, provider restrictions, storage and daily limits. Count historical reviewed and automatic retry dispatches together. Include delayed first passes in the admission check. A live lease replay is free. A replacement lease must pass the output and budget checks again. Reject late private artwork and previous output before dispatch. A continuously busy queue may defer recovery indefinitely. A result arriving after dispatch cannot retract an external request already sent.

All 78 retry tests passed on isolated SQLite. They cover both providers and scopes, delayed and running jobs, lease expiry, historical receipts, late images, two-turn exhaustion, private previews and read-only UI state. A broader test for topic badges expects "other" for a botanical shirt and receives "nature". The same failure reproduced with the deployed 4e91ccfaf modules. No topic classification or baseline changed. No dependencies, schema, secret or permission changes. Deploy with --no-migrate. For rollback, stop new admissions, drain pending recovery, restore the previous API release and verify health. Previous versions do not enforce the joint reviewed and automatic cap.

## 2026-12-17 — Retry closed Design jobs with no image

The isolated SQLite suite passed 131 tests including 37 new checks. Production read-only planning matched 255 distinct listing, parent and source triples with no stored output. This change uses the normal backend release and the existing extraction queue. See docs/operations/CAM_ETSY_IMAGE_ORCHESTRATOR_V1.md for limits, tenant scope, late result risk and rollback.

## 2026-12-16 — Verified Lanczos references for Picked listing roles

The fleet prefers a native master. When only one projected asset and one raw entry exist, the same source-bound imagegen PNG can serve as a listing reference if the validated local upscale record shows no outstanding source review and a verified position. Reuse the existing projection for validation. Leave delivery, ticket ownership, visual review, archive and print status unchanged.

The isolated API run passed 57 tests for Picked, image priority, local upscale and listing images. A read-only comparison across 313 eligible Picked records added two previously empty listings without prior plans, reservations, gallery entries or deletion markers. No migrations, new dependencies, credential changes or direct writes to production data. Use the normal backend release with --no-migrate. To roll back, let active roles finish, restore the preceding backend and preserve all receipts and outstanding sends. Prior code cannot continue a derivative-only role.

## 2026-12-14 — Historical Picked review

An explicit internal-review approval covers 24 existing previews across five SMS-discarded listings. The release includes only SHA-256 commitments computed over canonical compact JSON arrays in `internal_review_approvals.fingerprint`. No file contents, agent credentials or raw production keys are stored in the approval list. Review admission and original reads require the exact owner, tenant, listing, pack, slot, garment, placement and all three digests. The ordinary Picked, deletion and reservation rules still apply. No permission to render, publish or print follows from this approval.

The standard authorized backend release uses `--no-migrate`. No new dependencies, secrets or schema changes. A future change in the approved evidence fails closed while held. To revoke, remove the matching commitments and redeploy. Rolling the backend back to d7b6267a7 also hides held originals and leaves the immutable receipts and all galleries intact.

## 2026-11-30 — Worker-Driven Image lease replay/recovery

- Implemented CAM_IMAGE_LEASE_RECOVERY_V1: optional persisted claim UUID and 32-byte random request secret, scoped HMAC lease derivation, bounded fingerprint journal, exact same-grant replay, consumed-ID rejection. No raw lease/claim secret persisted at CAM; no epoch/attempt increment or lease extension on replay. Existing request bodies remain compatible.
- Explicit early rotation is limited to a first unexpired, unused grant with a durable no-use marker, exact owner/epoch and worker reconciliation attestations. Authorized artwork attempt, heartbeat, or upload intent blocks early recovery; unknown historical grants require existing expiry/resume. Existing receipt and policy pins unchanged. No migration or Muse Video change.
- Regression: 408 passed, 2 skipped, one pre-existing library warning. Tests cover lost reply, altered/reused request, expired resume, stale lease rejection, early rotation, artwork/provider failure, heartbeat, upload, old marker, STOP and policy pin. Isolated API/storage fixtures; real worker replay and PostgreSQL contention not yet verified.
- Production 2026-11-30 13:12:55 ICT: existing release 92a4b0e52, Muse Image 02 listing 1375618755 recovered using existing expiry-resume protocol, epoch 2, 8/13 verified storage receipts, role 09 intent in flight, heartbeat current. Preserve running pack and video lease; recovery code is not deployed.
- Worker runbook: docs/operations/CAM_MUSE_IMAGE_LEASE_RECOVERY_V1.md.

## 2026-11-30 — Muse Image shared creative policy

- Implemented CAM_MUSE_IMAGE_SHARED_POLICY_V1 for Worker-Driven Image workers. Tenant-scoped private persistent JSON registry, atomic compare-and-swap publish, 24 retained history revisions, operator rollback and independent exact revision/SHA ACK per registered worker. No migration, bundle pin or change to Muse Video. Direct worker updates are delegated authority for explicitly requested bounded creative changes, not independent human approval proof. Arbitrary code, prompt, credentials, quotas and fixed slot/storage changes are rejected.
- Active policy ACK is required for new claims; config exposes policySyncRequired and resumeAllowed. First claim pins the full shared snapshot in the job, retry/resume retains it, and role uploads and receipts carry that pin. ACK and receipt policy application are worker-reported. Existing old pipeline and already verified images are unchanged.
- Verified 398 passed, 2 skipped, one existing library warning across full Image Orchestrator and Shared Video Policy suites. Tests include both directions of update, stale CAS conflict, two concurrent writers, bounded history, rollback, private state, stale ACK, pack/receipt pin and resume across a policy update, operator/worker separation, and video isolation. Tests use synthetic workers/storage and do not demonstrate live Muse runner integration.
- Live read-only at 12:04 ICT: Worker-Driven code not deployed, roster disabled, valid persistent StateDirectory owned by API service, one active video command and one active video job lease. Do not interrupt them with the standard all-service restart. No live policy or ACK was published.
- Runbook: docs/operations/CAM_MUSE_IMAGE_SHARED_POLICY_V1.md.

## 2026-11-30 — Muse Image Worker-Driven V1

- Fresh Picked C1717 front-print packs only, existing processing job journal and gallery; no new migration, no bundle pin or per-role renderer grant. Dedicated fingerprint roster, 30-minute renewable lease, atomic listing reservation, original SHA, worker-owned visual QA, exact PNG and private Drive readback, immutable role receipts, bounded same-SHA retry and owner-scoped resume. No marketplace publishing.
- Preserve old V6.1/Lite packs and video data; new roster defaults absent/disabled. The old V6.1 scheduler keeps maintenance but stops new admissions when the new lane is enabled. Extension coverage exposes reserved listing IDs; final server upload fence prevents competing storage. Older clients need to consume reservations to avoid wasted renders.
- Tested: 45 targeted passes and full image-orchestrator suite 383 passed, 2 skipped (one library warning). All 13 roles and next product tested with synthetic PNG and mocked storage; sequential two-worker isolation, no production renderer/Drive or concurrent PostgreSQL claim evidence. Includes reviewed 0223 compatibility fix for existing Image 01.
- Rollout requires approved immutable release, live config with the registered worker credential, existing Image STOP running, and a real delivery check. Initial C1717 packs keep downstream publication criteria unchanged. At 11:50 ICT production still had one active video command and paired job lease. Source worktree diff is clean; CodeLocal repository-level diagnostics still report unrelated root checkout CRLF warnings. No production config/credential/queue mutations in this source change.
- Runbook: docs/operations/CAM_MUSE_IMAGE_WORKER_DRIVEN_V1.md.

## 2026-11-29 — Muse V6.1 role-aware repair

- Actual original bundle SHA da10307e9e6b3e04a9e19daa68d888033c9678ca30bdae8a8f40deed4a2038ea and evidence report SHA c818fe13ee7979d4ca575db87b387c47f7f3453e71569baf9712e6c9d0c754e3 verified. Role 02 machine color false rejects, missing folded print box, and worn geometry prompt deficiencies corrected in the external V6.1 bundle. Macro and infographic measurements that do not apply are null; vision and independent exact-PNG QA remain mandatory. No claimed physical calibration or provider success.
- Corrected 254991-byte bundle SHA 60a36e0ddd979928511bb49ba0f4db079ce7170cdf9f0cdcd2f48f1ef55494b5, deterministic ZIP and 59/59 manifest entries verified. Existing renderer, client, transport, skill, preflight and cron unchanged. 226 existing tests passed (one video-file-dependent test excluded), plus seven new targeted regressions including a mock CAM 1/13-to-13/13 continuation. No real native render was performed.
- Server: existing explicit CAM_MUSE_V61_AUTO_BUNDLE_SHA256 opt-in selects exact corrected registry only. Old pin remains active by default. Allow bounded subset of existing worn-role repair, ordinary remaining roles and preserve the verified preview receipt. Atomic authenticated operator reconcile-unrendered plus repair; capability/resource/flow lock order; rollback if repair denied. Independent reviewer checks role-specific geometry. No migration, new queue or Muse Video change.
- Backend image-orchestrator suite: 359 passed, 2 skipped, one pre-existing Starlette deprecation warning. The current pack still needs the actual Role 04 batch/call/manifest identity, original terminal no-dispatch/outbox journal evidence and fresh idle observation. Do not equate the evidence report SHA with these digests or activate a new pin without reviewed installation proof. No live attempt closure or grant issued.
- Rollback: before any new grant, use previous pin/release if needed; after a single-role grant, retain the compatible subset-aware reader, stop admission/claims through existing controls before reviewing recovery. Do not downgrade to a reader that cannot decode a subset grant.

## 2026-11-29 — Muse V6.1 unrendered dispatch recovery

- Added `POST /api/v1/muse-bridge/image-runtime/operator/reconcile-unrendered` for the existing authenticated CAM operator only. The worker cannot invoke this route with its image credential. No auto invocation or schema migration.
- Requires original no-dispatch/outbox/idle evidence reviewed by the operator, canonical evidence digest, separate operator review digest, exact listing/pack/plan/command/epoch/batch/manifest/call/attempt/worker identity, terminal abandonment of the old execution, fresh idle evidence (600 seconds), dedicated verified resource, exact ownership fence, and absence of conflicting QA/upload/other uncertain roles. A digest or worker report alone is not proof of no dispatch. The operator must independently verify the original evidence before invoking the endpoint.
- Preserves attempt counters, used IDs, verified role receipts, and prior barrier decisions. Records an immutable operator dispatch-reconciliation entry (not a visual QA approval) in the existing evidence ledger; explicitly excludes reconciliation and negative-rejection records from independent QA approval. Closes only the exact command, revokes its prior grant and releases its image resource after the verified operator decision. No storage write, claim, rendering, publication, or video operation. The ordinary scheduler can then resume eligible work; a terminal hold still requires a separately approved repair.
- Regression: 350 passed, 2 skipped, 1 pre-existing Starlette deprecation warning. The initial focused test caught a fixture using the general canonical hash instead of the wire manifest hash; corrected to the actual wire contract. Negative cases cover missing stop/idle/terminal proof, stale evidence, mismatched fence/manifest/plan, prior QA, shared resource and operator-authentication denial.
- No production recovery has been submitted for Role 04 of listing 4370536281; the actual evidence report is not attached and the archived V6.1 bundle raw bytes are unavailable through the authorized file interface. Do not invent journal hashes or change runner pins. Role 02 machine QA and Role 01 prompt/repair remain pending exact bundle source. Before invoking recovery, consider the corrected runner requirement: a terminal blocked pack may be skipped by the existing scheduler.
- Rollback: disable use of the operator endpoint and redeploy the prior reviewed release; retain any immutable dispatch-reconciliation evidence. No schema or environment changes. No state transition on deploy alone.

## 2026-11-29 — Muse V6.1 late negative evidence recovery

- Private exception in reject-local only: valid dedicated worker authentication, explicit scheduler opt-in, exact original retained expired lease hash as dispatch binding (not active execution authorization), unchanged epoch/resource/manifest, approved plan, immutable negative QA record and candidate digest, no prior review/upload. The ordinary lease expiry checks for claim/heartbeat/start/review/upload/complete are unchanged. No raw lease is logged, renewed or exported.
- Routine recovery safely releases the resolved expired command on its next sweep. Tests exercise wrong lease/epoch/batch, opt-out, invalid or changed QA, no late upload, same attempt count, fresh epoch claim. Targeted regression 21 passed; full image-orchestrator and verified-backup regression 326 passed, 2 skipped. Actual Muse evidence is still required; no production record was fabricated.

## 2026-11-29 — Muse V6.1 continuous queue maintenance

- Routine maintenance uses existing exact resource and command fences. Expired unresolved dispatch/upload states are preserved, not re-rendered or released on timeout. Fully resolved adaptive attempts can resume missing roles; idle isolated single packs with verified Wave 1 can re-enter Wave 2 using the existing immutable barrier recovery.
- Exhausted wave-claim holds no longer block admission, and newest batches take priority over historical pending commands. Scheduler logs changes and periodic status. No migration, new renderer, worker authentication change, or receipt reset. Full regression: 325 passed, 2 skipped. Live unresolved attempts still need actual recovery evidence; fixture tests are not proof of live 13/13 completion.

## 2026-11-29 — Muse V6.1 continuous admission and gallery policy

- Server-only opt-in admission, existing tenant/worker/bundle capability, STOP and resource locks. One preflight per sweep, cursor wraps, no automatic lease reset or privilege from a worker assertion.
- Backup receipt window 108h; fresh 1600px gallery plans require an immutable operator policy and independent QA before exact-byte Drive verification and transactional projection. Historical 2000px and private preview policies are preserved. No new migration, dependency or secret; no changes to Muse Video or Chrome Extension behavior.
- Initial targeted regression 65 passed; full image-orchestrator and verified-backup receipt regression 321 passed, 2 skipped. No live provider/Drive validation; existing active pack must be reconciled separately. Opt-in requires operator service configuration. Rollback and scope in `docs/operations/CAM_MUSE_V61_AUTO_ADMISSION.md`.

## 2026-11-19 — Agent Harness V2 executor session fence (backend-only)

- Only newly claimed opt-in `orchestrator_v1` jobs bind a device-generated UUIDv4 digest to the existing PostgreSQL processing row and attempt. No new schema, queue, backup or provider call.
- Existing per-attempt HMAC lease token, tenant-bound device authorization and transaction lock remain authoritative. Wrong/missing session cannot replay a live claim, renew, heartbeat or deliver a result; historical unbound jobs keep working.
- The header is a client identity hint, **not** independent Chrome attestation. Default OFF and dispatch remains denied until a separate device canary and slot proof; rollback requires draining active bound claims before reverting code.
- Security review: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE4C2B_EXECUTOR_SESSION_FENCE.md`.

## 2026-11-14 — Etsy Spy preview garment swatches

- Read-only UI palette: 22 requested names mapped to screen-reference HEX, plus checkerboard default and four unique legacy options. One selected CSS variable colors main preview stage and thumbnail; source PNG, data, output rights/QA and worker paths remain untouched.
- Accessibility: named swatches, single pressed state, screen-visible selected name, existing focus trap. Tests: 54/54 Etsy React PASS, TypeScript PASS, 4/4 Firefox viewports PASS; mobile inspector scrolls inside viewport.
- Release: frontend-only build provenance + CI before merge; retain current + rollback. Fabric color varies by dye, display and lighting.

## 2026-11-14 — Picked Design image height and intrinsic width

- Source fix: remove forced 60x60 HTML image attributes and fixed square thumbnail box. Use Product/Etsy-aligned height and intrinsic width; landscape and sleeve detail are preserved. The desktop rail is width bounded so table auto layout is not inflated by design intrinsic width; mobile rail fills the card.
- QA: 53/53 React tests, full TypeScript, Firefox four viewport checks (320/390/768/1440) with mixed-ratio artwork and internal overflow/no page overflow PASS. Existing hover/gallery behavior stays intact; no PNG/API/database changes.
- Release gate: built and committed frontend bundle with provenance, GitHub CI, HTTP health, frontend rollback retained. Authenticated Picked data still needs separate production verification.

## 2026-11-14 — Etsy Spy Design viewer UX verification

- Replaced flat side thumbnails with source-defined print position grouping and variant navigation; modal remains an on-demand, read-only PNG viewer. No new image processing, API, model or security grant.
- Browser fixture verified 320/390/768/844-landscape/1440 CSS px with no viewport overflow; background palettes do not mutate artwork. Mobile inspector scroll, accessible focus containment and position/variant navigation remain available.
- 52 scoped component/integration tests PASS; scoped TypeScript PASS. Full app typecheck blocked by unrelated dependencies/missing Stage 2 asset in sparse checkout; require locked CI before production.
- Roll back by reverting only `DesignCell.tsx`, `EtsySpyPage.css`, adjacent tests and documentation. Do not touch other pending Etsy UX worktrees.

## 2026-11-13 — CAM Etsy Spy agent review intents (candidate)

- Server-side agent Bearer and exact tenant + same-agent current Eligible evidence gates; no browser credential/cookie. Two user actions (Pick/Later) and passive Win Keyword are atomic with one PostgreSQL idempotency receipt.
- New `0208_etsy_spy_agent_review_receipts` stores durable receipts and nullable Shop 20+ carts/item-review source evidence. Additive migration; populated downgrade blocked.
- Windows sync remains opt-in and independent of Chrome: pending requests cannot become CAM-confirmed without exact receipt. Only the standard reviewed `main` release may activate API/migration.
- Static Python compilation and Windows review-sync tests passed; hosted API pytest and production migration/canary still required before activation. No new paid API or secrets in source.

## 2026-11-11 — Etsy TikTok Listing Pilot V2 (candidate)

- The production draft worker is explicitly manual-only: `ETSY_TIKTOK_LISTING_ENABLED=true` permits a manager to queue, while `ETSY_TIKTOK_AUTO_ON_PICK_ENABLED=false` creates zero automatic Pick jobs and prevents unbounded customer-cost exposure. Backfill max 5 by default.
- Place TikTok image-analysis jobs inside the existing Gemini RRUGC model/reservation lane; fail closed for an unreserved claim. Honor credential/model selection, cancellation and shared rate limits, deferring pool exhaustion instead of burning retry attempts.
- Add explicit, bounded retry of terminal failures with retained codes; never revive cancelled generations or an active concurrency-reserved job.
- UI now refreshes statuses while pending/processing, shows failure reasons and offers manual Retry; no auto-publish/rights clearance/YTrends metric claims.
- New source/schema migrations: none. Manual production canary still required to verify Gemini output/merchant claims and corresponding table projection.

## 2026-11-11 — Etsy Picked TikTok listing draft skill (candidate)

- Bundled skill is ChatGPT instruction+validation content, not a CAM-executable agent; this code adapts its requested output fields into a strict model prompt, source-verified photo input and immutable job result.
- New code: `etsy_spy/tiktok_skill.py`, tenant/flag-protected Pick/bulk/backfill/detail/overview endpoints, existing Gemini worker registration, Picked table copy modal. Does not call ChatGPT Skills or claim YTrends research.
- Skill output is always `draft_only` with `qa_status=needs_fact_check` and `ytrends_status=unavailable`; final merch claims, SEO evidence and usage rights remain for human verification. No storefront publishing.
- `ETSY_TIKTOK_LISTING_ENABLED` is OFF by default; no migration, new API secret, Image Extension change, production job dispatch, trademark approval or output history deletion.
- Local narrow tests: validator + worker 3/3, Picked API integration 2/2, combined 5/5 PASS; full CI, frontend typecheck and actual Gemini result still pending. Existing larger Etsy Spy regression run started but was interrupted without a completed result.
- Rollback: leave flag OFF or disable it, return to previous immutable backend, keep existing ProcessingJobs / PostgreSQL 0207; no destructive database downgrade.

## 2026-11-11 — CAM Agent Harness V2 Phase 4C.2A signed idle self-report protocol (candidate)

- Current Phase 4C.1 `capacity-preview` honestly has `verified_free_slots=0` when idle because a job-bound heartbeat cannot prove browser capacity. This milestone adds only signed *paired-device reports* without introducing executor reservation or assuming browser readiness.
- New separate server opt-in `CAM_AGENT_HARNESS_IDLE_ATTESTATION_ENABLED` (default OFF; requires existing external heartbeat and 256-bit server-only signing key) gates `harness-idle-attestation` and `harness-idle-verify`. Role-scoped bearer, exact ≤4 KiB JSON, orchestrator-only, active device, emergency stop, existing transport and zero unresolved processing claim required. Non-durable 30s server HMAC receipt uses a separate domain, tenant/agent/session/sequence/time/nonce binding; cannot authorize a slot or provider.
- New read/RBAC/tenant-protected admin receipt verification endpoint only audits a **client-held** receipt, re-checking signature, expiry, active device and processing claim. The existing capacity preview labels the idle proof as client-held and still returns zero free slots.
- Windows `D:\CAM Image Extension` adds default-OFF `harness_idle_attestation_enabled`, 15s single-flight idle loop only when journal absent, strict no-dispatch ACK, bounded network timeout/backoff, redacted status and opt-in/rollback commands, plus `node agent/harness-idle-canary.mjs` for one full paired signed report -> server verify round trip without a job claim, browser automation or paid model call.
- Security tests cover disabled flag/key, wrong role/tenant, malformed and tampered signed receipt, expiry, processing conflicts, revocation, RBAC/emergency-stop, idle vs active journal, client double-ack rejection and preserved credentials. No migration, new model worker, browser restart, global quota change, slot reservation, automatic QA or promotion.
- Architecture: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE4C2A_IDLE_ATTESTATION.md`; Windows guide `docs/CAM_AGENT_HARNESS_V2_PHASE4C2A_IDLE_CANARY.md` in the separate Windows Image Extension workspace.

## 2026-11-11 — CAM Agent Harness V2 Phase 4C.1 historical attestation and external executor capacity preview (deployed f4f097f59)

- Phase 4B.2C production canary turned on an independent root-only HMAC signing key and a 15-second Windows Image Agent heartbeat but had zero authentic processing claims/receipts (daily 10/10 cap). Existing live admin audit returned unauthenticated after the legitimate `/result` clears `lease_expires_at` even if a proof had been signed, preventing operator verification of fast completed jobs.
- Add `inspect_completed_heartbeat` to retrospectively validate the existing signed record against server HMAC, same tenant, registered paired device/worker owner, original claim timestamp and attempt, original 5–45-second receipt duration, accepted result receipt, and completion boundary; label it **historical**, never `worker_heartbeat_authenticated=true` or an available slot. A presently revoked device does not erase signed history but cannot prove current availability.
- Add read-only `/{tenant}/external-executors/etsy-image/capacity-preview` requiring READ flag, both read/configure RBAC permissions and tenant scope. Bounded 20 devices / 160 active processing jobs / 32 recent completed jobs. Group queue counts and summarize signed live claims, stale leases, conflicting multiple claims, unrecognized owners, revoked devices and retrospectively verified completed jobs. No direct client credential, full payload, signing key or worker identity in response; cap sample and never present its counts as all-time.
- Every possible response maintains `verified_free_slots=0`, `dispatch_allowed=false`, `reservation_created=false`, `automatic_promotion_enabled=false`. In particular, a job-bound heartbeat cannot establish that an idle browser/device has a free executor slot. Real dispatch remains absent and disabled.
- Regression tests added for valid completed proof, historical expiry, tamper, changed attempt, bad receipt, revoked device, active busy/idle preview, conflicting claims, device cap, tenant/RBAC/flag and emergency-stop gates. No migration, additional queue, claim/renew, provider call or Windows daemon restart. Architecture: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE4C1_HISTORIC_CAPACITY.md`. CI and `--no-migrate` production release required.

## 2026-11-11 — CAM Agent Harness V2 Phase 4B.2B Windows relay compatibility (deployed)

- Add `attempt_count` to existing `etsy_design_extract` claim task and successful processing `check-job` status. This lets a paired Windows client attest to exactly the current job attempt, including resumed legacy journals after an authenticated check, with no change to owner/lease writes or retry semantics.
- Add paired read-only `probe` fields `harness_heartbeat_supported=true` and `harness_heartbeat_ready` only when both the default-OFF server flag and independently provisioned 256-bit HMAC key are present. Neither key nor secret material is returned.
- Windows Image Extension `D:\CAM Image Extension`: add a strictly opt-in 15-second heartbeat that reads its existing single-job journal, validates no-dispatch acknowledgments, suppresses overlapping network attempts, uses bounded backoff, persists only redacted local status, and never claims/renews/releases a job. No Fast CPU change; ChatGPT-only execution remains the default. Old journal `attempt_count` is hydrated only after a successful `check-job` response; a conflicting attempt fails closed.
- Tests: backend claim and re-claim fencing assertions; Windows Node heartbeat, replay, ACK, offline, retry/backoff and old journal compatibility tests. Run full GitHub CI and Windows local Node suite before merge/deploy, with feature flag OFF and no live restart or signing-key activation.
- No migration or new queue/worker; existing source paths and credentials stay on D:. Do not assert browser/provider job completion, executor slot reservation, actual multi-agent dispatch, or backup restore proof from the heartbeat alone.

## 2026-11-11 — CAM Agent Harness V2 Phase 4B.2A signed Image Agent heartbeat (deployed at d1925e2f5)

- Adds a default-off dedicated paired Image Agent `harness-heartbeat` endpoint on existing Etsy Spy transport; credential role, tenant, picked listing, attempt-bound HMAC token, locked authoritative ProcessingJob lease owner, cancellation and expiry must all match. Explicit legacy `check-job` recovery and `result` validation remain unchanged.
- Signs a short-lived (maximum 45s) server acknowledgment with a **separate 256-bit server-only key** configured outside source control. Replaces exactly one bounded evidence field in the job payload; updates agent.last_seen_at and job.updated_at only on successful attestation, never extends/claims/releases the job lease or reserves slots. Default flag OFF and missing key fail closed.
- Adds tenant/RBAC-scoped read-only admin `external-heartbeat` projection; verifies signature, attempt, active device, claim boundary and expiry. No raw payload, worker ID, secret, nonce, or provider result exposed. Even verified evidence always returns dispatch/execution disabled.
- Security regression tests cover missing flag/key, bad token/role, cross-tenant job, cancelled/unpicked/expired/near-expired lease, old attempt, future/skewed clock, revocation, signature tampering, stale acknowledgment, admin RBAC and emergency stop.
- No DB migration, actual Windows extension change, paid AI call or automatic policy promotion. Need full CI before merge and backend-only release. Do not enable externally until the Windows Image Extension has been upgraded and verified. Architecture: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE4B2A_EXTERNAL_HEARTBEAT.md`.

## 2026-11-11 — Phase 4B.1 and visual encoder production completion

- PR #104 merged as `395d60ee1`, CI 16/16 PASS; first backend script exited 1 after visual encoder model warmup overran original 30s readiness. PR #105 merged as `ad462831c`, CI 16/16 PASS; encoder-only warmup window increased to 75 attempts without bypassing readiness.
- Final backend release `ad462831c` exit 0, 100%, all 9 services active, worker/encoder endpoints 8/8 HTTP 200, current/rollback `ad462831c`/`395d60ee1`, Alembic 0207, snapshot count 0. Independent production backup restore still unverified.

## 2026-11-11 — Production release timeout hardening after Phase 4B.1 activation

- Phase 4B.1 PR #104 CI PASS 16/16 and merged as `395d60ee1`. Production script with `--no-migrate` activated the immutable backend and restarted services, but exited 1 after the visual encoder had not become ready within 30 seconds. The isolated OpenVINO/SigLIP2 encoder finished startup after roughly 36 seconds (journal confirms 8091 /ready subsequently reachable); eight worker/encoder /ready endpoints reported 200 and nine services were active on read-only follow-up. Script did NOT reach completion or cleanup, and this is not a claimed clean release.
- Fix: retain fail-closed /ready health checks while allowing up to 75 one-second attempts for `visual encoder ready` *only*. Other API and worker endpoints retain 30 attempts. The existing cleanup preserves distinct current/previous releases and does not delete recent unknown staging.
- Deployment contract tests now assert both limits and the specific encoder-only condition. No database migration, credentials, AI provider calls, feature enablement, worker job routing or 0207 rollback. CI/merge/retry release still required.

## 2026-11-11 — CAM Agent Harness V2 Phase 4B.1 lease-bound advisory admission (candidate)

- Introduced `job_lease_preview.py` and a tenant/RBAC-restricted `/agents/{agent_id}/{version}/jobs/{job_id}/lease-preview` POST requiring pinned `job.read` in both agent immutable tool grants and strict request. The API examines an existing `ProcessingJob` lease; no queue claim/renew/release or second scheduling system is created.
- Stage 1/2 exact job-type verification, active owned processing lease, expiry, cancellation, attempts, timestamp coherence and recent DB-row activity are mandatory before even a CLI capacity probe. Stage 4 remains unsupported until reviewed. Returned worker heartbeat authentication and slot reservation are explicitly false.
- Prevent cross-tenant job lookup leakage (foreign and nonexistent jobs both 404), refuse revoked tool scopes and global emergency stop, and return a nested *advisory* route only after all lease prerequisites. No job payload, worker identifier, provider tokens, prompt or account data are returned; actual dispatch/promotion remain hard-off.
- Added tests covering happy-path immutability, 10 denied lease states, expiration/stale lease, Stage 4 denial, tenant/RBAC/UUID gates, tool permissions, emergency stop and timestamp/attempt anomalies. Local Python compile and Git diff checks performed; CI/merge/release separately required.
- No migration, new flag/secret/dependency, model calls, extra workers, real agent execution or production data mutation. Documentation in `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE4B1_JOB_LEASE_ADMISSION.md`. Rollback: previous backend commit only, never downgrade 0207.

## 2026-11-11 — CAM Agent Harness V2 Phase 4A route-preflight hardening (deployed)

- Tightened read-only routing: an executor is advisory-eligible only with exact `observed_capacity` status, coherent nonnegative integer configured/busy/free counts, free capacity, required capabilities and explicit pinned preferred/fallback membership. A forged/unverified Browser Extension heartbeat or stale/malformed positive slot count cannot create an executor recommendation. Actual dispatch remains hard-off.
- Moved stage/capability validation and pinned-executor eligibility ahead of the potentially slow Codex CLI account probes. Unsupported Stage 2/4 tool combinations and browser-only agents now skip Codex probes; emergency stop, tenant and RBAC boundaries remain in place.
- Response adds `candidate_priority` (preferred/fallback/null) for diagnostics without exposing accounts, tokens or lock holders. Existing route-preview contract remains backward compatible, no code path launches jobs/models.
- Added negative regression tests for spoofed positive status, contradictory counts, unauthorized stage, browser-only definitions and synthetic fallback. Python compile and Git diff checks were performed; full CI and production release are separate pending steps.
- Files: `executor_readiness.py`, `router.py`, `test_agent_executor_readiness.py`, route-preflight architecture doc, ROADMAP, REVIEW. No database migration, dependency, secret, new flag or production job change. Revert the route-preflight commit or use the reviewed previous backend release if any issue occurs; leave 0207 database intact.

## 2026-11-11 — CAM Agent Harness V2 Phase 3C 0207 production completion

- Following explicit owner waiver of independent off-host restore rehearsal, PR #100 CI 16/16 PASS was merged as `1aa09620e` and released by the reviewed backend script (exit 0, 100%). Production PostgreSQL confirmed Alembic head 0207 and 0 artwork snapshots; 9/9 services active, API and worker readiness PASS. Previous immutable rollback release is 0206 bridge `81a8d582b`.
- The backup was **not** independently restored; production backup recoverability is unverified, and the waiver did not establish QA/reviewer/cost/learning evidence or authorize automatic promotion. Migration is additive and rollback is code-only, never a destructive 0207 database downgrade.

## 2026-11-11 — Phase 3C 0207 snapshot-time restore count parity (candidate)

- Extended the **existing** off-host restore rehearsal with repeated `--expect-table-count table_name=N` paired exactly with each `--require-table`. Positive counts, zero counts, duplicate/invalid identities and unsupported types are checked before any PostgreSQL operation. A mismatched count aborts without writing the PASS evidence file.
- Only isolated-restore count equality is established; source-count provenance remains explicitly `OPERATOR_SUPPLIED_UNVERIFIED`, not an attested same-snapshot source record. The 0207 gate still requires independent Drive re-download/checksum, proven same-snapshot source counts, complete off-host PostgreSQL restore, separate rollback check and capacity. No production backup, database, agent, feature flag, or migration is changed.
- Focused off-host restore unit tests: **20/20 PASS** (16 existing + 4 new). CLI parser rejects invalid/unsafe table counts. Python syntax and Git diff validation run as release checks.
- Added CI-only **synthetic** real PostgreSQL integration test to the existing 12.22/16.4 migration matrix: a separate disposable source database, an independent localhost-only PostgreSQL target at port 55432, a non-superuser restore role, real `pg_dump -Fc`/`pg_restore`, checksum, exact-count PASS and deliberately mismatched-count FAIL without success evidence. Script refuses non-GitHub-runner execution; no backups or databases on the production VPS are accessed. CI verification pending for this integration; it cannot satisfy the off-host *real production backup* G1 gate.

## 2026-11-11 — Phase 3C 0207 off-host restore evidence hardening

- Extended the existing `scripts/cam_db_restore_rehearsal.py` with opt-in repeated `--require-table` checks on the isolated restore. Exact lowercase table identifiers only; maximum 20, no duplicates or SQL punctuation. A missing required table blocks PASS and no evidence file is emitted. Only count-level evidence, not row contents, is returned.
- The 0207 release gate now requires actual critical-table checks plus separately compared source/restore counts, independent backup re-download/checksums and a full off-host restore. Empty optional table checks are explicitly insufficient for 0207 recovery readiness.
- Verification: existing plus new restore guard tests **16/16 PASS**, including injection-like identifiers, missing table failure and no evidence on failure. No production database operation, restore, migration, secret, new environment or agent flag change. 0207 remains BLOCKED pending independent off-host restore proof.

## 2026-11-11 — Agent Harness Phase 3C production 0206 bridge release (no migration)

- Deployed the isolated, reviewed PR #101 bridge from a clean detached worktree at commit `81a8d582bc82747e5a3a1f7914cac93052dd4100`, via the standard `cam-rebuild-backend.sh --commit ... --no-migrate --keep-releases 2` workflow. The script reported `Database migrations skipped (--no-migrate); schema compatibility verified` and activated/restarted the backend.
- Independently read live `GET /version` returning the exact bridge commit; `GET /live` and `GET /ready` PASS with PostgreSQL/Elasticsearch available. Nine managed systemd services are active; all eight independent worker/encoder `/ready` endpoints PASS, seven workers explicitly report `draining:false`. No production 0207 migration or automatic learning/QA has been enabled.
- Database backup service most recently reported `Result=success`, exit code 0, 2026-11-10 22:00–22:06 ICT; timer remains active. This is **not** independent proof of a completed off-host restore. Free root-volume capacity after release ~4.5 GiB (91% used); swap used ~1.8/2.0 GiB. Do not treat these values as a restore-capacity guarantee.
- The reviewed release script atomically records the prior current release as `previous` and retains two releases; **the physical symlinks/rollback target have not been independently inspected** because the connected workspace host policy forbids direct reads outside the authorized checkout. Do not bypass that policy.
- Bridge-only production rollout is complete. Keep PR #100 at Draft, snapshot flags OFF, and migration 0207 blocked until a scoped operator verifies distinct/current and previous release targets, a recent independently restorable backup, safe capacity and a rollback rehearsal/plan. Rollback remains code-only, never destructive database downgrade.
- Cleaned the temporary deploy-only Git worktree after live verification. Source/test worktrees remain clean.
- A subsequent same-commit validation run finished with **exit code 0 and 100% completed**; standard release output verified `Current=81a8d582...` and `Previous=06656da...` as separate protected release targets. The visual encoder became ready at attempt 25/30 and the visual worker at attempt 7/30; all API and eight worker/encoder probes were healthy. The separate release worktree was removed only after the script exited.
- Independent production G1 read-only preflight: local backup receipt PASS, production DB ~4.11 GiB, root free ~5.42 GiB; off-host remote checksum and isolated restore NOT_VERIFIED, no isolated PostgreSQL cluster present, and same-volume restore capacity BLOCKED under the 8 GiB reserve policy. `g1_recovery=BLOCKED`; zero production mutations by this preflight. **Do not start 0207**. Full gate/proof instructions: `docs/operations/CAM_AGENT_HARNESS_V2_0207_RELEASE_GATE_20261111.md`.
- Final PR #100 CI on documented snapshot code and updated release review completed **16/16 PASS** at https://github.com/BaoNghiaNghia/creative-asset-manager/actions/runs/42955672526; these tests do not substitute for the blocked restore gate.

## 2026-11-10 — Agent Harness Phase 3C.3B2C2A immutable QA image copy

- Added a separate 0207 trial-artwork snapshot registry bound to tenant/study/exposure, not to deletable Output History. Reserved records quarantine uncertain uploads; sealed snapshots retain immutable source lineage, SHA-256, copy identity and creation audit.
- Explicit authorized `GET/POST .../snapshot`: read-only and dry-run default, with opt-in real capture only when snapshot/read/registration/verify gates permit it and emergency stop is OFF. Bounded original Drive PNG is verified, copied under a stable distinct asset ID and independently verified again before sealing.
- Existing trial QA review table remains entirely unwritten; reviewer independence, blind tokens, trusted cost and policy promotion remain blocked. No new secrets, model requests, background jobs, Stage 1/2 worker or UI changes.
- Migration safety: 0207 additive; no output-version FK; downgrade refuses deleting evidence. A reviewed schema compatibility bridge at 0206 must become rollback release before production migration. Validator now rejects weakened snapshot constraints and verifies nullable columns, exposure FK delete policy and strict CHECK expressions; PostgreSQL 12/16 scratch-schema canaries are included in CI.
- Verification on the isolated Phase 3C worktree: immutable-snapshot + 0207 migration 9/9 PASS; pre-existing lineage/control 40/40 PASS; challenger/shadow-admission 25/25 PASS; 0205 evidence migration 4/4 PASS; 0205 rollback-bridge regression 15/15 PASS (93/93 targeted tests total). Python compileall and `git diff --check` PASS. PostgreSQL 12/16 migration canaries later passed; the 0206 bridge is now deployed separately (see 2026-11-11 entry), but 0207 remains unmerged and not deployed. See `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B2C2A_IMMUTABLE_SNAPSHOT.md`.

## 2026-11-11 — Phase 3C.3B2C2A 0206 bridge hardening (PR #101)

- Scope: `apps/api/app/core/database.py` startup schema validator; dedicated negative tests; CI PostgreSQL job; no migration, new dependency, paid API, secret or runtime feature flag.
- Security: retain tenant/exposure FK and RESTRICT deletion; require exact sealed/reserved constraints and NOT NULL columns. Former token-only checks could accept semantically weak `OR` expressions; now reject them. Only the reviewed 0207 revision may be accepted by the 0206 binary.
- Local evidence: 14/14 dedicated bridge tests PASS (2 PostgreSQL-only canaries skipped outside CI); 15/15 prior rollback-bridge and 4/4 evidence migration regressions PASS; Python compileall and `git diff --check` PASS. CI run 42938619309 verified both real PostgreSQL 12/16 canaries (2/2 PASS per version); its SQLite test template initially failed because the CI DATABASE_URL overrode Alembic's local URL, now fixed by an explicit disposable config attribute and retested with a deliberately invalid ambient URL. Original bridge CI failed because of older baseline API/frontend/browser QA tests; after PR #102 fixed that baseline, PR #101 and post-merge `main` each passed all 16 CI jobs.
- Production 0206 bridge was subsequently deployed on 2026-11-11 with no migration, as independently evidenced in the release entry above. Physical rollback marker and off-host restore remain unverified; 0207 migration is NOT DEPLOYED. Rollback is code-only, never destructive schema downgrade.

## 2026-11-11 — CI baseline repairs for Agent Harness V2 Phase 3C release gates

- PR #102 is test-only and separate from PR #101/100: enforce exact canonical navbar module coverage; exclude test fixtures (not shipped runtime) from localhost API URL hygiene while retaining the runtime scan.
- General worker unknown-job test now requires no claim/no attempt/no status change, matching the strict job-type allowlist security boundary. UI tests cover both new navbar routes, Stage 0 Opportunity heading, and 23 Gallery positions (1 Embroidery Reference + 22 photos).
- Local verification: 10/10 targeted API tests, 23/23 worker runtime tests, 7/7 header/keyword modal frontend tests, 8/8 gallery tests, 6/6 Browser QA plan tests, TypeScript typecheck PASS, diff check PASS. No application runtime change, schema migration, new secrets, new model calls, or production deployment.
- Follow-up Stage 2 / AI Operations frontend contract regression: 27/27 targeted tests PASS after preserving pipeline-only loads, Render Scene for installed UGC/Multi-hat, ThreadTransfer V2 / official 3/4 stock labels, and Scout lazy-start only when UGC Details opens (confirmed positive two-agent start after opening). These change only tests, not application behavior.
- Creative Browser QA fix: add the actual Stage 1 Creative Brief V3 nine-output capability fixture instead of returning HTTP 599; update Stage 1 skill label and Stage 2 Products KPI count (2, not obsolete 3). Node plan validation 5/5 PASS. Headless Chrome fixture matrix (2026-11-11, realistic-review-ugc + Research Inbox) PASS on desktop (1440×900), tablet portrait (768×1024), mobile (390×844), 0 recorded issues, functional only; visual baselines remain unapproved and real mobile hardware was not tested. No production changes.
- PR #102 completed **16/16 GitHub CI jobs PASS** and merged as `165259cc8`, with tests/fixtures/docs only. PR #101 also passed **16/16** CI, merged to `main` as `81a8d582b`; its separate no-migration production release still requires the runtime/backup gate.

## 2026-11-09 — Agent Harness Phase 3C.3B2C1 Stage 1 artwork provenance

- Added no-migration read-only provenance chain from actual 0205 control/challenger exposure to exact completed Creative Brief, completed generation jobs and current Stage 1 output version, checking tenant/study/keyword, pinned `creative_v3` source SHA/fingerprint, metadata SHA, PNG type and bounded dimensions. Never infer a real treatment from prospective shadow admission.
- Added tenant-authorized read-only lineage GET and separate, explicitly flagged, managed Google Drive byte verification POST. Actual remote bytes are streamed with 16 MiB cap and checked for SHA-256, length, PNG validity and dimensions. Revalidate DB claim after I/O, fail closed on source changes. No raw prompt, keyword or reviewer arm returned.
- `AGENT_HARNESS_TRIAL_ARTWORK_VERIFY_ENABLED` defaults OFF, so no Drive I/O without explicit approved invocation. No new dependency, API credentials, AI request, image generation, output overwrite, migration or implicit runtime flag update.
- No QA verdict is inserted, no independent review claimed, no automatic promotion. Existing `0205` QA FK to output history would otherwise risk interfering with Stage 1 Regenerate; reviewed-artifact retention and blinded reviewer auth must precede writes.
- Validation: the initial broad regression passed 191 cases and surfaced one PNG CRC exception mapping; fixed to fail closed for Pillow `SyntaxError`, then re-ran **173/173 affected tests successfully**, including all new lineage tests, worker/holdout/registration and Stage 1 outputs. Migration/rollback tests remain unchanged and passed in the initial broad regression. Python compileall and Git diff check passed.
- Architecture: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B2C1_ARTWORK_LINEAGE.md`.

## 2026-11-09 — Agent Harness Phase 3C.3B2B controlled challenger prompt

- Added an independent **OFF-by-default** `AGENT_HARNESS_TRIAL_CHALLENGER_ENABLED` flag. The real Creative Brief worker now optionally applies a **different** versioned `trial-144-ch1` directive to preregistered challenger-arm keywords only, derived from a fixed server-owned mapping of safe Pick/Reject rule enums. No candidate-generated prompt, change to 1/4/4 structure, additional provider call or UI.
- Before Codex invocation, re-checks tenant/lease/payload, assignment and study, deterministic frozen arm, keyword/cohort, source digest and live feedback candidate. Before committing completed brief, independently re-checks source/policy plan and writes append-only exposure receipt with exact prompt SHA-256 and audit. Failures, changed leases or unregistered jobs never become evidence.
- All existing baseline jobs, control arm semantics and 3C.3A shadow manifests remain unchanged while feature is OFF. No schema migration, external secrets, blind QA submission or policy promotion. Even real challenger exposure does not establish an independently reviewed Stage 1 artwork.
- Verification: 184/184 Agent Harness, control/challenger worker, registration, evidence and Creative Brief regression tests passed; Python compile and Git diff check passed. Tests exercise control unchanged, stage1 challenger prompt actually applied, exact digest, pre/post Codex rollback, stale source, other tenant, bad claim and closed flags.
- Architecture and rollback: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B2B_CHALLENGER.md`. Next reviewed phase is 3C.3B2C output/version lineage plus independent QA and provider cost.

## 2026-11-09 — Agent Harness Phase 3C.3B2A baseline receipt and evidence status

- Implements opt-in **CONTROL-ONLY** worker capture after successful Creative Brief Codex execution. Validates tenant, job lease, frozen arm, keyword/source/prompt version and immutable digest before writing `cam_agent_trial_exposures` in the same transaction as completed brief. Raw prompts are not saved; no retroactive exposure, QA or candidate promotion.
- New gate `AGENT_HARNESS_TRIAL_CONTROL_CAPTURE_ENABLED` defaults OFF; requires all pre-existing shadow admission gates. Challenger assignments continue using unmodified baseline until distinct policy routing is separately implemented and therefore stay `reserved`; no false comparison.
- Adds read-only authorized tenant-scoped evidence count endpoint; always reports A/B evaluation blocked, independent QA unverified and autopromotion disabled.
- Architecture and operations contract: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B2A_CONTROL_RECEIPT.md`. No migration, dependencies, secrets, UI, external AI or settings writes.

## 2026-11-09 — Agent Harness 0205 production startup recovery and rollback hardening

- 0205 schema was applied but API startup rejected PostgreSQL-normalized CHECK SQL, despite the same schema passing SQLite migration tests; first migration deploy failed its API health gate.
- Hotfix `6db036aa6` handles PostgreSQL `= ANY(ARRAY[...])` expressions and normalized critical-defect checks without trusting a named but permissive constraint. Targeted dialect-compatibility tests and actual production schema gate passed, and API/worker health recovered.
- Incident and rollback instructions: `docs/operations/CAM_AGENT_TRIAL_0205_INCIDENT_20261109.md`. A second documentation-only release is needed so both current and previous backends are 0205-compatible, before pruning broken pre-hotfix releases.

## 2026-11-09 — Agent Harness Phase 3C.3B1 inert evidence ledger (0205)

- Added **additive** migration `0205_cam_agent_trial_evidence`: `cam_agent_trial_exposures` and `cam_agent_trial_qa_reviews`, composite tenant-study-keyword lineage FKs, processing job/output references, per-job and per-output uniqueness, fixed arm/verdict checks, database timestamps and guarded downgrade refusing nonempty evidence.
- Added matching ORM models, isolated scratch migration/rollback tests and updated earlier migration tests to pin 0204 explicitly. No existing Stage 0/1/2 record, background job or AI prompt changes. Both ledgers start empty and are NOT populated from 3C.3A shadow admission.
- No write API, worker recorder, QA role UI, provider cost calculation, claims of verified improvement, policy promotion or new feature flag. No new dependency/secret. Next reviewed phase must implement worker-applied treatment receipt with independent provenance and blinded QA; do not count shadow manifests as exposure.
- Targeted verification: 26/26 isolated migration + rollback bridge tests passed; earlier focused 0205 migration tests 4/4 passed. Python compileall and Git diff check passed. Only dependency deprecations were reported.
- Production must have 0204 rollback bridge `610b3ddda` live **before** 0205 migration. Rollback code-only to that bridge; do not destructively downgrade PostgreSQL. Runbook: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B1_EVIDENCE_LEDGER.md`.

## 2026-11-09 — Agent Harness Phase 3C.3B0 future evidence rollback bridge

- Extends database startup to accept exactly successor 0205 when new trial exposure and independent QA tables have the required composite tenant FKs, PKs, uniqueness and constrained fields. A 0204 binary cannot accept arbitrary future revisions or weakened schema.
- No migration yet; 0204 remains authoritative. No exposure/QA is ever inserted or inferred from 3C.3A shadow admission. Stage 1 worker, agent execution, candidate/prompt routing, independent QA and promotion stay unchanged/OFF.
- Safe sequence: release this backend-only 0204 bridge from main, then separately deploy migration 0205 and recorders after compatibility is proven. No new dependencies, keys, or client UI. Rollback to prior 0204 while schema remains 0204; once upgraded to 0205, rollback only to this bridge.
- Tests: new `test_agent_trial_evidence_rollback_bridge.py` validates exact future schema and rejects missing FKs/uniques/checks, absent tables, unknown versions and skip-over-two-revisions. Architecture: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3B0_ROLLBACK_BRIDGE.md`.

## 2026-11-08 — Agent Harness Phase 3C.3A shadow-only pre-generation admission

- Adds a separately gated Stage 0 Pick/Stage 1 Creative Brief server-side admission for previously reserved, ungenerated tenant-owned keywords. Pins deterministic arm, source/keyword digest and immutable study identity in the existing ProcessingJob JSON, with same-transaction audit.
- Explicitly **not** an applied treatment or real trial exposure: assignment remains reserved, prompts/worker behavior remain unchanged, blind QA unimplemented and automatic candidate promotion disabled.
- No migration, dependency, paid provider, secret, frontend or new ProcessingJob type. Feature flag OFF until separately reviewed canary; existing jobs unchanged; rollback is code-only to previous release.
- Tests: 49/49 focused reservation/Creative Brief/shadow-admission tests; 201/201 expanded Agent Harness/holdout/migration/Creative Brief tests; 1/1 Stage 0 Pick API regression. All passed in isolated checkout using existing API venv. Existing deprecation warnings remain. Implementation/runbook: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C3A_SHADOW_ADMISSION.md`.

## 2026-11-08 — Agent Harness Phase 3C.2 registration ledger

- Added migration `0204_cam_agent_holdout_studies`, ORM models `cam_agent_trials`/`cam_agent_trial_assignments`, source-verified registry/reservation service, strict payload validation, and read-only count summary.
- Registered study is NOT activated; assigned keyword is `reserved` (NOT exposed). The unique tenant+keyword constraint prevents overlapping study contamination.
- All mutations require `AGENT_HARNESS_TRIAL_REGISTRATION_ENABLED=false` to be explicitly enabled with read/management flags, exact tenant scope, operator configure permission, plus system emergency-stop guard.
- `dry_run=true` by default; explicit persist uses server-verified current feedback candidate and ungenerated Stage0 keyword, deterministic control/challenger mapping, same-transaction audit and idempotency.
- The 0204 schema is additive; both tables start empty. Manual downgrade aborts if any study/assignment records exist. Existing 0203 rollback bridge is required as previous production backend.
- No new AI calls, worker dispatch, user-facing UI, creative policy change, or automatic promotion. Runbook: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C2_STUDIES.md`.

## 2026-11-08 — Agent Harness Phase 3C.2 rollback bridge

- Added a narrowly scoped Alembic 0203→0204 compatibility check, gated by full trial/assignment columns, tenant-scoped FKs and unique keyword assignment across studies. Unknown versions/missing constraints fail closed.
- Tests simulate the exact future schema and reject weakened or incomplete structures. No migration file, no new table, API endpoint, setting, dependency, queued job, model call or production data changes in this release.
- Safe rollout: backend-only via main with --no-migrate; next 0204 schema rollout will retain this release as previous rollback target.

## 2026-11-08 — Agent Harness V2 Phase 3C.1 (read-only evaluation readiness)

- New pure `holdout.py` provides deterministic keyword-level control/challenger design, strictly validated QA aggregates, blinded provenance gates, conservative 95% Wilson confidence bounds, cost/critical-defect checks. All favorable results still require independent owner review; policy promotion is ALWAYS false.
- New `GET /api/v1/admin/agent-harness/{tenant_id}/feedback/stage1/evaluation-readiness`: compares existing evidence audit with future prospective/QA requirements; requires both read/configure privileges, tenant scope and existing READ feature flag default false.
- Returns limited status/counts and blocking reasons, never source keywords, vote identifiers, artwork hashes or prompts. Does not register a trial, apply policy, start agent, change Stage 1 outputs, run API models, write database or change migration/feature flags.
- Source/runbook: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3C1_HOLDOUT.md`. Rollback: retained previous backend release, same DB schema.

## 2026-11-08 — Agent Harness V2 Phase 3B.2: candidate provenance audit (backend-only)

- `GET /api/v1/admin/agent-harness/{tenant_id}/feedback/stage1/evidence-audit?cohort=<enum>&limit=20` is protected by the existing READ feature flag, both `ai_operations.read` and `ai_provider.configure` permissions, and tenant scope.
- Pure read-only verification re-derives Stage 1 human-vote source snapshots, compares immutable candidate identities and flags stale/unsupported/rejected/already-promoted anomalies without any DB write, model call or worker dispatch.
- Response is bounded and redacted: no source keywords, raw event IDs, SHA256s, reviewer identity, source prompts, images or credentials. Always reports holdout/independent QA and automatic promotion OFF.
- No new migration, dependency, secret, frontend change, feature switch, processing task or source asset mutation. Existing feedback capture/process defaults remain unchanged.
- Scoped regression includes Stage1 source audit, strict auth/tenant, invalid params, undo/stale data, anomalous verification and snapshot parity. Runbook: `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3B2_AUDIT.md`.
- Rollback: previous immutable backend release; database schema remains 0203 and no data needs to be reverted.

## 2026-11-07 — Agent Harness V2 Phase 3B.1: outbox-backed automatic feedback evidence

- Captures only changed Stage 1 Pick/Reject/Undo votes from existing two API paths. Tenant-cohort event metadata lives in existing outbox_events in same DB transaction, with deterministic hash idempotency and no raw keywords, tokens or prompts.
- Opt-in 120s operational scheduler drains up to 24 events (3 cohort groups) using PostgreSQL SKIP LOCKED and only its named event type; existing generic processing queue and other outbox events untouched.
- Re-derives Phase 3A source evidence; stale or undone candidate/promoted snapshots are downgraded to rejected with promotion_allowed false. Replacement candidates remain confidence 0.25, no holdout/QA verification. Rejected snapshots never resurrect.
- No new table, Alembic migration, AI provider, Codex dispatch, new frontend or tenant secret. Auto-capture and auto-process flags both default false and independent; existing emergency stop blocks both.
- Runbook: docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3B_OUTBOX.md.

## 2026-11-07 — Agent Harness V2 Phase 3A: verified-source candidate-only feedback

- Reads current persisted Stage 1 picked/rejected outputs joined to tenant-owned keyword image jobs; validates stored asset hash, QA, reviewer and time. Recognizes safe 1/4/4 concept enums and fixed rejection reasons only, never passes free-text comments, source image bytes or prompts to the agent store.
- Bounded cohort sampling requires 10 distinct hashed artworks across 3 keywords, max 4 votes per keyword and 40 per rule. Candidate-only confidence 0.25 and no verification_refs, so nothing is auto-promoted or applied to Creative Brief.
- New dry-run default and explicit sync under a dedicated default-off feature flag; requires registered inert feedback agent and existing tenant RBAC. Candidate and audit persist atomically; retries idempotent, undo does not generate a candidate.
- Stage 1 vote endpoint and current Scout/image queues remain unchanged; no schema migration, agent execution, CLI or paid providers.
- Runbook: docs/architecture/CAM_AGENT_HARNESS_V2_PHASE3_STAGE1_FEEDBACK.md.

## 2026-11-07 — Agent Harness V2 Phase 2C.2: read-only executor readiness

- Reused Codex Account Pool's tenant-scoped configured profiles, bounded local CLI login status probe and FLOCK active slot count for advisory capacity. No new model calls, account provisioning, credential copying, job reservation or scheduler.
- New strict POST route preview for registered pinned agent version and RRUGC stage, requiring BOTH ai_operations.read and ai_provider.configure plus tenant scope and existing READ feature flag. Rejects unknown tools, stages, capabilities and cross-tenant requests before probing local CLI.
- Hard-off dispatch_allowed and execution_enabled fields independent of all flags. Even if a candidate executor is observed, no ProcessingJob changes are possible. Global emergency stop fails closed.
- Browser extension is explicitly unverified and never a fallback for production. See docs/architecture/CAM_AGENT_HARNESS_V2_PHASE2C2_READINESS.md.

## 2026-11-07 — Agent Harness V2 Phase 2C.1: metadata-only admin API

- Added Agent Catalog POST with existing ai_provider.configure permission, tenant scope, strict Pydantic payload, reviewed executor/capability/tool IDs and a dedicated AGENT_HARNESS_MANAGEMENT_API_ENABLED flag default false. Existing READ flag must also be on.
- New definitions always stay disabled; duplicate identical definitions return 200 without duplicate audit, changed same-version settings 409. Actor audit uses existing auth_audit_events in the SAME transaction as catalog write; audit failure forces rollback.
- No agent start/CodeLocal CLI command, no provider traffic, no code edits, no models/queue changes, no Experience promotion, no schema migration. Existing Stage 0–5 remain unchanged.
- Runbook: docs/architecture/CAM_AGENT_HARNESS_V2_PHASE2C_MANAGEMENT.md; management flag activation is separate from code deploy, and execution flag stays off.

## 2026-11-07 — Agent Harness V2 migration 0203 after safe bridge rollout

- The rollback bridge `0ca25dd83` deployed through the approved backend release script with `--no-migrate`; public `/version` and `/ready` match and production workers were healthy, current/previous retention is enforced.
- Added migration `0203_cam_agent_harness_store` after `0202_etsy_spy_later`; creates tenant-scoped Agent Registry and Experience tables, candidate-only status and exact FK. No data backfill, executor activation, AI API calls, new secret or change to existing Etsy/UGC records.
- Added model import for Alembic metadata and isolated schema migration regression, with new code requiring exact `0203` AND verified table/foreign-key shape. Bridge release accepts `0203` only through strict one-step successor verification.
- Deployment gate: PostgreSQL migration CI and backend smoke must pass before production schema is upgraded; no direct DB edits. Roll back to bridge without downgrading the schema. No authorization/feature flags changed.

## 2026-11-07 — Agent Harness V2 rollback bridge and latest-schema audit

- Latest source contains `0202_etsy_spy_later` (Etsy Spy) whereas prior held Agent Harness migration used the same prefix `0202`; do not merge the old migration. Roll forward on a new `0203_cam_agent_harness_store` revision after a separate rollback bridge release.
- Added minimal explicit Alembic successor verification in `app/core/database.py`: bridge expected `0202` may tolerate *only* `0203_cam_agent_harness_store` with both exact agent tables/columns and a tenant-bound FK. Unknown revisions, unversioned DB, missing tables/FK still fail closed.
- Added negative rollback-bridge tests and repaired stale Etsy Spy migration test to validate current head and Later table creation/downgrade on disposable SQLite. No worker changes, external API costs, DB writes or security control disablement.
- Migration activation requires a second separate release with the new `0203` code; bridge must be production current before `0203` migration, so the bridge can serve as rollback without destructive schema downgrade.

## 2026-11-07 — CAM Agent Harness V2 Phase 2A (code-only release candidate)

- Adds `agent_harness/model.py`, `repository.py`, `router.py`: tenant-filtered agent catalog/evidence ledger, immutable agent versions, idempotent candidate records, and a read-only overview guarded by existing `ai_operations.read` and tenant scope.
- Adds typed flags `AGENT_HARNESS_READ_API_ENABLED=false` and `AGENT_HARNESS_EXECUTION_ENABLED=false`. No new agent processes or worker hooks.
- Regression: 14/14 original core tests, 4/4 new repository and API tests, 1/1 new migration smoke, existing Etsy migration test also passed on isolated environment.
- Rollback Phase 2A: previous immutable backend release; database Alembic version stays at 0201. Phase 2B additive migration is kept separate pending exact-head rollback compatibility verification.
- Security: no write API, no anonymous access, no cross-tenant read, no secrets/new provider costs. See `docs/architecture/CAM_AGENT_HARNESS_V2_PHASE2_RELEASE.md`.

## 2026-11-07 — CAM Agent Harness V2 foundation (no runtime cutover)

- Added pure `apps/api/app/modules/agent_harness/registry.py` for immutable versioned agent policies, capability pre-dispatch routing, exact tool allowlists, registered executor fallback, and strict input bounds.
- Added pure `experience.py` promotion gate requiring verified improvement, security/regression checks, independent holdout samples, event IDs, evidence references and confidence; promotion is advisory until DB evidence is authenticated and validated.
- Added standalone stdlib tests for negative/invalid routing, tenant/version/scope isolation and bad learning evidence; 14/14 passed on VPS Python 3.12 with no extra dependencies. API pytest integration not run because this checkout has no pytest environment.
- No API route, worker dispatch, database migration, external network/model call, secrets, new dependency, UI or live production data changed. Production release/metrics and runtime activation unverified; no deploy asserted.
- Rollback: remove these new files/docs or revert the scoped commit; legacy jobs and storage are untouched.

## 2026-11-02 — Slot 1 Embroidery Reference + Front Cap V2.3

- GatorHats Products Stage 2 Slot 1: expose two first-class outputs — saved ImageGen Embroidery Reference and After Inpaint original-front cap — in the card, Details, output gallery and per-version history. The existing "THIS IS MY COWBOY HAT" V2.2 job already has both saved so no extra generation is needed to display the pair.
- Checkpoint Pass A to managed storage and the Ecommerce job before executing Pass B. Inpaint Retry reuses the exact saved macro without another Pass A call; Full Regenerate always calls both passes and retains prior versions. Already-queued V2.2 jobs stay pinned to their old byte-provenance contract.
- Add tenant-scoped reference media route, retry-inpaint endpoint and labels; no new database columns, migrations, API-key use, changes outside Slot 1, or automatic reruns. Low-profile thread QA and original-factory stock mask protection remain mandatory.
- Tests and deployment: `docs/operations/CAM_SLOT1_EMBROIDERY_REFERENCE_INPAINT_V23.md`. Visual model realism must be verified separately against actual photographic refs; two-pass provenance alone does not guarantee photographic quality.

## 2026-11-02 — TikTokShop full placement-aware Scout replay

- 66 TikTokShop source images in the production audit; 11 already V5 and 55 queued/retrying V4. Leave existing V5 contexts intact; use the 12-job source Gemini budget to upgrade the remaining V4 sources.
- Replay previously analyzed V11 TikTokShop Pinterest candidates only after both source and campaign reach V5, using at most 8 new jobs/tick and a 24-job TikTokShop reference-analysis outstanding cap. Preserve already imported Drive files, manual Good/Bad/AI votes, failed outcomes and completed generation history; no massive reset or duplicate uploads.
- Give V5 source-placement chest/collar/sleeve queries guaranteed priority above stale V11 performance, using the existing Windows v58 runner API contract. Re-arm only unleased TikTokShop campaigns, without changing GatorHats or overriding login/backoff restrictions.
- Runbook and verification: `docs/operations/CAM_TIKTOKSHOP_APPAREL_PLACEMENT_SCOUT.md`. Production Gemini source/candidate and Windows Scout progression must be independently observed after deploy; queueing is not the same as finishing generation.

## 2026-11-02 — TikTokShop apparel placement-aware Pinterest Scout

- Only TikTokShop Source Stage 3 and Stage 4: existing Gemini vision source and candidate analyses capture the exact visible collar, left/right chest, center chest, sleeve and upper-arm zones, priority, framing, visibility and occlusion; existing runner queries gain garment-specific compositions without extra provider calls. GatorHats scout and all past images/job IDs are unchanged.
- Server gate rejects back-view/tiny-garment/blocked main-design references; uncertain secondary/missing/low-confidence evidence requires review, instead of auto-approval. Stage 4 requires an approved placement gate or explicit manual suitable approval. Expose zones/fit reasons to Stage 3 UI.
- Schema is JSON-only, no migration, new dependency or Windows client update. TikTokShop source plan v5 incremental upgrade is bounded by existing 12 in-flight Gemini analyses, no bulk replay and no deleted generated outputs. Embroidery campaign signatures include garment design zones only for TikTokShop.
- Tests and deployment runbook: `docs/operations/CAM_TIKTOKSHOP_APPAREL_PLACEMENT_SCOUT.md`. Real-photo confidence should be sampled after rollout; unit tests do not prove perfect pose recognition.

## 2026-11-02 — Stage 2 all-slot native material reuse

- Scope: GatorHats **Products** Stage 2. Slot 1's byte-verified photographic Pass A macro becomes the single saved material source. New Slots 2/3 edit real angled factory photos, Slot 4 returns the original blank rear stock, Slots 5/6 edit only stitch material on completed scene photos, and Slot 7 edits each of the 12 natural-color factory photos. Reviews pipeline remains unchanged.
- New built-in engines for Ecommerce 1–4 and colorway 7 eliminate obsolete Skill assignment/ZIP checks; scene-composition Skills 5/6 remain. Fail closed without the V2 native macro and exact matching tenant/source revision. No bulk replay, migration, secrets or destructive data operation.
- Image QA: original stock protection, native output hash evidence, no-op rejection, thread-contact masks and scene change-area guard. Two native passes per new scene are intentionally required; original macro is generated only once per Slot 1. Historical pinned jobs and completed output versions are preserved.
- Runtime and rollout: standard backend/frontend deployment and explicit health checks; final image quality must still be reviewed against the supplied photographic reference. `docs/operations/CAM_STAGE2_THREAD_REFERENCE_REUSE.md`.

## 2026-11-02 — Stage 2 Slot 1 reference-first simplification

- Scope: built-in fine-thread macro (Pass A), original-stock inpaint (Pass B), backend output protection and a narrowly scoped Slot 1 UI readiness correction. No database migration, source/stock deletion, secrets or new provider/API dependency.
- Remove redundant flat-painted full-hat preview storage for new internal V2 jobs and duplicate source-image role for Pass A; reject an unchanged native macro before spending the second generation call.
- Slot 1 is now runnable without an assigned ZIP Skill, and its details describe the actual two-step pipeline. Other slots and historic pinned jobs retain their existing Skill contracts.
- QA: hash-verified native images, source glyph/color checks, fiber detail, bounded stitch contact and pixel-identical protected stock. Unit/fixture tests do **not** demonstrate that live ImageGen photos match the user's quality reference.
- Runbook: `docs/operations/CAM_STAGE2_SLOT1_REFERENCE_INPAINT.md`. Rollback through standard previous immutable API and frontend releases; retain source data and output history.

## Creative Brief V1 modal UX — 2026-10-30

- Scope: frontend modal TSX/CSS and new focused component tests only. No backend/API, migration, dependency, credentials, worker policy, or Stage 1 output changes.
- Before: a purposeful keyword briefing state with three route previews and one clear text-only analysis action. During: queued/analyzing status without fake progress percentages. Failed: retry. Completed: strategy summary plus selectable Typography-First / Creative Twist / Explore concepts and execution risks.
- Keyboard/focus: dialog focus trap, Escape/close, focus restored; accessible state labels, reduced motion, 44px primary touch controls and bounded scrolling on phones.
- Evidence: TypeScript typecheck PASS; targeted Vitest modal 5/5 and Stage 1 6/6 PASS. Focused fixture Browser QA captured 5 steps each on desktop 1440px, tablet 768px, mobile 390px; modal assertions, no page errors, no console errors, no horizontal overflow, no small targets PASS. Strict fixture report remains FAIL because navigation/unmount cancels nine GET requests per viewport; no HTTP error or failed UI assertion. Standard targeted Auto-Fix encountered a pre-existing RRUGC sidebar-only visual baseline difference (0.600% desktop/default), outside the modal; tracked baselines were not modified.
- Rollback: frontend release rollback to the previous verified immutable bundle. Database migration is not needed for this UI change. Auth/tenant checks and generated image history are untouched.

## GatorHats photo ZIP sync — 2026-10-24

- ZIP image validation and color/angle grouping, with safe previews and fail-closed duplicate/missing image handling.
- Scoped configure permission for import, protected read endpoints, persistent versioned stock, atomic manifest swap and shared-lock Ecommerce input selection.
- No database migration, no new credentials/packages and no automatic replay of existing jobs or output versions.
- Tests: backend targeted 26 PASS; frontend full suite 856/856 PASS; production frontend build PASS. Focused Chrome fixture Browser QA for Stage 2 Sync Hat Images: desktop 1440px, tablet 768px, mobile 390px, narrow phone 320px **all PASS / 0 recorded issues**. A real responsive regression was fixed: global `header{height:72px}` previously overlapped Stage 2 buttons/KPIs below 900px; a scoped auto-height override now keeps controls clickable.
- Historical Stage 3 baseline snapshots (commit `68b86dd1`, 2026-10-02) show a different pre-redesign workflow and cannot correctly compare against current Stage 3; the 3 old full-page dimension mismatches were not accepted or overwritten. This feature uses a separate scoped Browser QA plan and fixture with functional assertions and no baseline overwrite. CI and release gates must still pass independently.
- Reversal: use normal frontend/backend release rollback and restore an earlier verified hat-stock manifest; never delete previous stock blobs.

## Source Sync excessive scheduled job prevention — 2026-10-23

- Evidence: last seven days had 28,452 source_sync jobs for three sources, including 28,186 scheduler-origin jobs; production job producer polls every 60 seconds. Visual indexing created only 503 jobs in the same period.
- Candidate uses an existing per-source latest-job index and 180-second cooldown after a successful incremental sync, without adding persistent state, database indexes, migrations, or cleaning active jobs.
- Daily full, manual/full, initial cursor bootstrap, failed/active and continuation processing remain exempt. Set `SOURCE_SYNC_COMPLETED_BACKOFF_SECONDS=0` to roll back scheduling cadence without changing the source data or database.
- Source Sync freshness may increase from ~1 minute to ~3 minutes for background incremental scans of previously healthy sources. Monitor for user-impacting latency before raising the interval.
- Existing UI, auth, source credentials and ingestion contracts unchanged.

## Disk pressure follow-up — 2026-10-23 (phase 2)

- Source starts at deployed backend `de8de794`; no schema/data migration.
- The backup CLI writes a private, atomic non-secret remote-verification receipt only after its existing backup workflow succeeds; no change to Drive retention or dump commands.
- Retention scheduler and executor independently enforce a production >=8GiB available-space threshold and a receipt not older than 108h. Missing data fails closed and only sanitized reason codes are logged. The receipt proves a remote copy, **not a successful restore**.
- The official backend deployer installs and enables the fixed read-only disk watchdog timer as a normal reviewed release change; its user matches the private release owner `creative-assets`, with no network or write paths.
- Production retention remains disabled pending a fresh backup + isolated restore verification and sufficient disk. No job data has been deleted/redacted by this patch.
- Migration/secret changes: none. Rollback: use previously retained immutable release, disable retention flag and timer if necessary; preserve all assets, backup data and job IDs.
- Regressions: receipt freshness/symlink/privacy, low-disk/missing backup guard, backup CLI, retention idempotency, deployment script timer contract.

## Disk pressure P0/P1/P2 hardening — 2026-10-22 (candidate, not deployed)

- Source base: latest inspected Git object `e5eeb96d`; production release was `ef99c463` at audit time. Changes live in isolated `fix/cam-disk-pressure-guard-20261022` worktree, not the active working branch.
- P0: live PostgreSQL observed ~638k processing jobs with ~321,764 completed >30 days retaining payload. Production retention flag was OFF, with zero scheduled cleanup runs. Candidate adds an explicit allowlisted scope option to canary only completed-job payloads and marks orphaned queue-bootstrap runs failed. No job deletion or database schema changes.
- P1: Codex cleanup now rejects traversal and links, reports failures using error classes only; video proxy stale deletion counts confirmed results only. Historical unverified shared PNG files remain protected.
- P2: Stage 1 Drive cleanup retries idempotent read operations only, preserving deletion ownership checks and no write retries. A lightweight read-only disk usage monitor and optional 15-minute systemd timer were added, not enabled.
- Deployment: no production deployment, no production config change, no migration, no secrets or user media touched by this code patch. Backup verification, disk headroom, canary metrics and latest-release reconciliation remain gates. Rollback uses immutable release pointer and disables retention flag; previously redacted fields are not reconstructible.
- Test and known-risk details: see `docs/operations/DISK_PRESSURE_RETENTION_20261022.md`. Full job-history archival/tombstone migration and verified orphan video-final retention are deferred explicitly.

## Inventory business audit (2026-10-21)

- Scope: repaired stale-evidence retry/recovery, added the exact-Q47 legacy carry-forward guard, implemented explicit manager-authorized atomic material bulk review, and corrected UI permission/request lifecycle behavior. Physical close, stock posting, and Catinat Sheets carry-forward remain gated.
- Concurrency and audit: consistent candidate/catalog locking; stale approve/reject/ignore requests fail; queued candidate and provider-evidence refreshes revalidate current state before replacing context. Competing approvals retain their actor and idempotent replay evidence.
- Verification: Inventory API **820 passed** (CodeLocal finished record `1792592299336593568`, exit 0, 138843 ms; pytest cache 820 node IDs/`lastfailed={}`); frontend **814 passed / 146 files**; analyzer **86 passed**; typecheck/build PASS.
- Browser QA: **30 compiled strict/full states passed** across staff/manager phone, tablet, and desktop; all steps passed, with zero recorded errors, viewport overflow, unnamed controls, missing alt text, and small targets. Fixture actions did not mutate production. Default Auto-Fix used both repair attempts. The subsequent baseline acceptance followed explicit user authorization; its separate 15-state result is recorded below. The earlier compiled reports have zero failed or ignored requests.
- Security boundary: actor/tenant remain server-derived; no stock/Sheets action is implied by registry approval. No new dependencies or migration, and no secrets/credential changes.
- Limits: SQLite interleaving regressions do not prove real PostgreSQL lock scheduling. Healthy public liveness/readiness does not prove the live Alembic revision; the advertised backend SHA may come from configured metadata. Live schema/provenance remain unverified.
- Visual baseline: the user explicitly authorized automatic Browser QA acceptance of `20261021T150736Z-b1a9bc23-inventory`. Normal acceptance exited 0, recorded at 2026-10-21 15:23:18 UTC / 22:23:18 Vietnam. The strict/baseline-accept gate reported **15/15 matches under unchanged comparator tolerances**, with zero runtime/step/HTTP/unclassified request errors and **3 classified identity GET aborts**, one per viewport. All 15 accepted PNGs retain reviewed hashes; all 12 legacy PNGs are preserved. Acceptance commit A is `3a2dc90091bca52e313c319c20bdbd3e5b406081`. Original proposal metadata is retained as a historical snapshot; no extra legacy coverage is claimed.
- Final visual repair: corrected the Overview plan to open the disclosure by click, close it with Enter, and wait for the closed state before capture. The new proposal supersedes the earlier mislabeled capture; all three corrected images were inspected. Targeted planner tests passed 14/14; runtime source and dist remain unchanged.
- Publishing: normal Git push failed with exit 128 because the CodeLocal host lacks a usable noninteractive GitHub HTTPS credential. No remote/access-policy change or credential-store inspection was attempted; no PR/CI result is claimed.
- Release: not deployed. Historical source S `955af39383ba80ce0680f428c786cb1191aef8b9` was rebuilt with matching metadata and packaged in artifact R `d06995e9f435904e2cdec9ed1189c3b34164dad9`. Use the actual delivery build-info.json and Git source/artifact lineage for release provenance; S and R remain historical verification references. Live schema/provenance and actual CI evidence remain required before official clean-checkout release; preserve concurrent main work and backend rollback capacity.

Full evidence and remaining gates: [Inventory business audit — 21 October 2026](docs/operations/INVENTORY_BUSINESS_AUDIT_20261021.md).

## Browser Agent recovery candidate 0.2.12 / Manager 0.1.43 (2026-10-21)

- Scope: continue the unfinished Amazon/Etsy Windows DOM pilot and the copied Manager standby-supervisor work. All edits live in a task worktree based on `9996d1ce`; the concurrent Inventory checkout and original source worktrees are untouched.
- Worker: count successful observations only; halt parser/navigation failures with fixed redacted codes; preserve the successful prefix for explicit resume; require fresh main-document status for visible products; latch 403/429 through parsing/display/cleanup. Stopped reports remain local and cannot be prepared as CAM evidence.
- Cleanup: `browser_cleanup_review_required` saves successful records while retaining the exclusive profile lock. Operator verification is required before removing the lock.
- Desktop: Start/Stop/retry decisions share the child-process mutex; update/shutdown gates are checked under it. Limit starts to four rapid attempts, resetting only after 60 seconds of stable running or explicit Start. Existing source updates still require stopped child processes.
- Release: worker/package/heartbeat/report provenance is 0.2.12 from one runtime version source. Portable ZIP includes recovery/provenance tests. Manager manifests are 0.1.43; no dependency versions or schemas changed.
- Packaging uses a fresh Manager 0.1.43 version to preserve the different 0.1.42 binaries already installed on DESKTOP-3FR0LF0. Native build, immutable publication and target-machine verification are release gates.
- Review: independent specification review found cleanup-report loss and late-refusal gaps; both were reproduced and corrected, and bounded re-review found no remaining blocker in worker source. The desktop patch received independent source review.
- Verification: all 93 worker tests pass (including 20 recovery regressions and the release-provenance test); all three Python release-builder tests pass. Final ZIP smoke passes npm ci, all 93 extracted-package tests and syntax checks. Scout Manager frontend tests and TypeScript/Vite build pass; manifest/lockfile preflight passes at 0.1.42; scoped staging gate passes.
- Rust policy: six std-only supervisor tests pass with official rustc 1.85.1 on Linux; the module read from the task workspace matches SHA-256 `4714fcb6bb694da66cecdd564e696a36186eddffd11a209998c9fa582ce0f79d`. This does not test Windows process control or Tauri integration.
- Candidate archive: `BrandingDNA-BrowserAgent-v0.2.12-win-x64.zip`, SHA-256 `bd235eaca4605c4e686c43483445279b40f717db523afb8da3c84fcc09372497`. Generated ZIP/checksum remain local build artifacts and are not staged as source.
- Remaining verification: native Windows/Tauri and live approved browser QA. CodeLocal cannot prepare the connected Windows Safe Workspace because a live untracked Pinterest cache file is locked; no profile/process was altered. The feature branch needs a PR or explicit Windows workflow dispatch; this session has no connected GitHub trigger client.
- Deployment/rollback: no production migration, API deployment, scanner enablement or live marketplace request. Revert the candidate source commit or retain the prior installed Manager; keep existing pairing, reports and progress. Do not roll back by deleting local state.

## Branding DNA paired Windows CAM launcher (2026-10-20)

- Change: new `start_cam_paired_agent.mjs` and root `START_CAM_PAIRED_AGENT.cmd` for real authenticated CAM presence from the existing Scout pairing. No local shop list, no copied secrets.
- Permission boundary: the process remains `connected_waiting`; it cannot start an Amazon/Etsy browser, claim jobs, import third-party images or bypass independent marketplace authorization.
- Migration/dependencies: none. No production API or database change.
- Credential handling: existing `scout.local.env` is read locally and the bearer token is sent to CAM in the Authorization header only; console output reports redacted counts.
- Verification: four paired launcher tests and five existing CAM agent contract tests passed (nine total) on the VPS; Windows 33-shop preflight reached CAM, with 33 inactive/unapproved shops. Windows process launch remains pending CodeLocal reconnect.
- Rollback: stop the standalone runner and revert the launcher commit; the older Scout Manager remains unchanged.

## Gemini multi-model failover

- Files changed: Gemini provider adapter, provider factory/configuration,
  analysis failure persistence, environment examples, and focused unit tests.
- Migrations added: none.
- Behavior introduced: image metadata analysis selects the configured Gemini
  model pool in priority order, enforces per-model local RPM/RPD and one
  in-flight request, retries a non-daily 429 once using Retry-After, then
  fails over on repeated 429/503. Daily quota exhaustion holds a model until
  the next America/Los_Angeles midnight. Permanent provider errors do not
  fail over. Success and terminal pool failure metadata records requested,
  actual and attempted models plus the failover reason.
- Tests: focused provider, service, handler, registry and config suite passed
  (54 tests); changed Python modules compile successfully.
- Feature flags: none changed or enabled.
- Known risk: rate/concurrency state is process-local; existing worker
  concurrency controls remain the cross-process guard.
- Rollback: revert this commit. No database rollback is required.

# Architecture Review

## Current completed step

Step 20 — Resumable projection rebuild and Elasticsearch reindex operations.

## Review summary

- Repository-local architecture rules and ADR-001 through ADR-006 now exist.
- All 15 rollout flags are centralized in the API settings service.
- Every flag defaults to false; completed capabilities consume only their dedicated flag.
- Strict boolean validation runs at FastAPI startup.
- Configuration defaults, valid values, invalid values, and central cached access are covered by tests.
- Step 01 introduced no route, migration, worker, provider, database, or UI behavior.

## Feature flags

All flags remain disabled by default. Implemented capabilities stay inactive until their dedicated flag is explicitly enabled.

## Validation results

- API/configuration tests: 5 passed, including FastAPI startup and health smoke coverage.
- Python compile check for `app` and `tests`: passed.
- Client production build: passed (TypeScript and Vite).
- Step 01 diff check passed with no migration or worker changes.

## Step 02 review

- Source, storage, and AI provider-neutral contracts are defined without external SDK imports.
- Google Drive and SharePoint adapters wrap the existing clients.
- `ExplorerService` receives a source-provider factory and has no concrete cloud-provider import.
- Existing route declarations and response models are unchanged.
- Incremental changes, storage, and AI remain disabled skeletons.
- Fourteen API/contract/adapter tests pass with RuntimeWarning treated as an error.
- No migration or worker files changed.

## Phase 3 review — Steps 03 and 04

- Added the five tenant-scoped asset registry tables and Alembic revision `0001_asset_registry`.
- Database constraints enforce source identity, tenant content identity, tenant-safe links, and cursor identity.
- Repository operations cover source/asset upsert, content lookup/create, idempotent linking, soft deletion, and cursors.
- SHA-256 is calculated incrementally from original byte streams without whole-file buffering.
- Provider checksum/version optimization uses separately stored hash-confirmed markers.
- Concurrent transactions recover from the unique content conflict and converge on one asset.
- Same bytes deduplicate across filenames/providers within a tenant; different tenants remain isolated.
- `CONTENT_DEDUP_ENABLED` remains false and no explorer/search/worker route invokes the new service.
- Migration upgrade/downgrade, repository, hashing, behavior, and concurrency tests pass.
- No route or worker was added.

## Phase 4 review — Step 05

- Added `processing_jobs` and `outbox_events` with Alembic revision `0002_processing_jobs_outbox`.
- Job creation is tenant-idempotent and retries reuse the same stable job row.
- PostgreSQL claims with `FOR UPDATE SKIP LOCKED`; SQLite/test uses atomic conditional `UPDATE ... RETURNING`.
- Claims use renewable leases; expired leases recover while exhausted leases become terminal failures.
- Failures use bounded exponential backoff and respect `max_attempts`.
- Outbox writes share the caller transaction with domain mutations and publishing is idempotent.
- The worker loop is opt-in, sleeps on an empty queue, and no process is started by the application.
- `PROCESSING_JOBS_ENABLED` remains false; no API, ingestion, search, or UI behavior changed.
- Migration, concurrency, lease, retry, idempotency, transaction rollback, and idle polling tests pass.
- Full API suite: 42 passed with `RuntimeWarning` treated as an error; Python compile and client production build passed.

## Phase 5 review — Step 06

- Google Drive Changes and SharePoint drive Delta adapters now return provider-neutral change pages.
- Cursors are tenant/source scoped and committed only with the source assets and idempotent download jobs from the same page.
- Rename/folder move updates mutable metadata without scheduling content work; checksum/content-version overwrite schedules a new download version.
- Delete and unchanged restore are idempotent; reconciliation soft-deletes observations missing from a complete provider scan.
- `source_sync` is a supported durable job type, but no handler or scheduler is registered.
- `INCREMENTAL_SOURCE_SYNC_ENABLED` remains false; current explorer behavior is unchanged and no migration was added.

## Phase 6 review — Step 07

- Added an HTTPS-only, allowlisted, DNS-validating streamed image downloader.
- Every redirect repeats hostname and address validation and respects a bounded redirect count.
- Connect/read timeouts, byte, width, height and pixel limits are configurable.
- Requests are pinned to the validated public IP while retaining original Host/TLS SNI.
- SHA-256 is calculated while streaming; magic bytes and a full Pillow decode validate image content independently of Content-Type.
- Signed URL credentials/query/fragment are redacted and temporary files are removed on all exits.
- `EXTERNAL_ASSET_DOWNLOADER_ENABLED` remains false; no ingestion route or worker registration was added.
- Full API suite: 63 passed with `RuntimeWarning` treated as an error; Python compile passed.

## Phase 6 review — Step 08

- Added GoogleDriveAssetStorage with credentials and root folder independent from Source Drive.
- Deterministic content-hash filenames and Drive appProperties bind remote files to internal assets.
- Remote lookup plus the database uniqueness constraint makes retries idempotent.
- asset_storage_objects persists status, retries, errors, remote file/folder IDs and web URL.
- Metadata sidecars remain unimplemented and are owned by Step 19.
- MANAGED_ASSET_STORAGE_ENABLED remains false; no route or worker was registered.
- Added Alembic revision 0003_managed_asset_storage.

## Phase 7 review — Step 09

- Added tenant-versioned metadata_profiles with dynamic optional JSON Schema and search configuration.
- Added asset_ai_analyses as immutable history linked tenant-safely to canonical assets and profiles.
- metadata_json, optional raw_response_json, and versioned search_projection use PostgreSQL JSONB.
- Normal analysis is database-idempotent; forced analysis creates new history without overwriting completed results.
- No fixed asset-category schema, AI provider call, route, or worker was added.
- DYNAMIC_AI_METADATA_ENABLED remains false.
- Added Alembic revision 0004_dynamic_ai_metadata.

## Phase 7 review — Step 09B

- The metadata boundary requires an object root and valid finite JSON.
- Configurable byte, depth, node, array and string limits reject oversized or adversarial documents.
- Optional profile JSON Schema errors include stable codes and document paths.
- Validation deep-copies accepted data and never mutates or aliases caller input.
- jsonschema 4.26.0 is pinned.
- Targeted Step 09/09B suite: 17 passed with RuntimeWarning treated as an error.
- Full API suite: 89 passed; Python compile, Alembic single-head check, and client production build passed.
- The Step 05 outbox test fixture now uses a fixed available timestamp and no longer depends on wall-clock time.

## Phase 8 review — Step 10

- Added deterministic nested object/array traversal with index-free logical paths.
- Strings and finite numbers are extracted; booleans are opt-in and nulls are ignored.
- Work is bounded by depth, node, array item, and extracted-value limits.
- Global and profile path exclusions remove URLs, credentials, tokens, base64, vectors, embeddings, coordinates, bounding boxes, provider IDs, and debug payloads.

## Phase 8 review — Step 11

- Added NFKC Unicode normalization, case folding, punctuation normalization, and whitespace collapse.
- Meaningful short words are preserved; integer-like numbers, years, and useful phrases are retained.
- Terms are deduplicated deterministically and bounded without modifying source metadata.

## Phase 8 review — Step 12

- Added the stable seven-field SearchProjectionBuilder and flat/deep equivalence fixtures.
- Profile config controls text paths, facets, include-all behavior, booleans, exclusions, and query-only boosts.
- SearchProjectionService rebuilds only from stored metadata and persists projection/version separately.
- SEARCH_PROJECTION_ENABLED remains false; no route, worker, Elasticsearch mapping, or AI call was added.
- Targeted Steps 10–12 suite: 30 passed.
- Full API suite: 119 passed; Python compile, Alembic single-head, client build, and shared TypeScript contract check passed.

## Risks and follow-up

- Existing configuration outside the new flags still uses direct `os.getenv`; it should migrate incrementally when touched, not through a broad rewrite.
- The working tree contained pre-existing uncommitted metadata/tag changes during Steps 00 and 01; reviewers must separate those from foundation changes.
- PostgreSQL-specific `FOR UPDATE SKIP LOCKED` is implemented but still needs validation against the production PostgreSQL version and connection pool.
- SharePoint incremental sources require a concrete document-library `drive_id` in external source metadata.
- Reconciliation currently keeps the seen external IDs in memory; very large libraries should move this marker into PostgreSQL.
- Managed Drive storage requires a separately provisioned write-capable credential and root folder.
- PostgreSQL JSONB, partial-index and concurrent upload behavior still need live PostgreSQL/Google Drive staging validation.
- Concurrent storage execution relies on Step 05 job claiming; callers must not bypass the durable job ownership boundary.
- Sensitive-value heuristics intentionally favor exclusion and may omit unusually long base64-like human labels.
- Profile search configuration changes require a projection rebuild, but never another AI analysis.

## Rollback

Keep `PROCESSING_JOBS_ENABLED=false`, stop any manually started consumer, export pending/failed records if needed, then downgrade `0002_processing_jobs_outbox` to `0001_asset_registry`. This drops only the two Step 05 tables.

Steps 06 and 07 add no migration. Roll them back by keeping both flags false, removing direct callers, and removing the sync/downloader modules; remove Pillow if no other feature uses it.

For Step 08, keep MANAGED_ASSET_STORAGE_ENABLED false, stop storage consumers,
export remote IDs, then downgrade 0003 to 0002; remote Drive files remain. For
Step 09, disable metadata flags, export history, then downgrade 0004 to 0003.

Steps 10–12 add no migration. Roll back by keeping SEARCH_PROJECTION_ENABLED
false, removing callers and the traverser/normalizer/projection modules. Existing
metadata_json and stored analysis history remain authoritative and unchanged.

## Phase 9 review — Steps 13 and 14

- Added an HTTP-based Elasticsearch v2 infrastructure adapter with versioned
  physical indices and independent read/write aliases.
- The strict stable mapping uses flattened facets, nested path_values, and a
  lowercase/Unicode/punctuation analyzer; metadata_json is absent.
- Bounded bulk indexing uses asset_id as the document ID and idempotent
  doc-as-upsert semantics.
- Read/write aliases switch in one atomic API request and return their prior
  targets for explicit rollback.
- Added a provider-neutral parser for single terms, soft AND, comma strict AND,
  phrases, explicit OR, qualified terms, and qualified phrases.
- Query normalization reuses MetadataNormalizer. Malformed input falls back to
  safe plain-text fields; every query is tenant-filtered.
- ELASTICSEARCH_V2_ENABLED and SEARCH_QUERY_PARSER_V2_ENABLED remain false. No
  route, worker, API response, or current v1 search behavior changed.
- Added parser, builder, feature-gate, mapping, mocked HTTP integration, alias,
  bulk-upsert, and required result fixture coverage.
- Full API suite: 145 passed; Python compile, Alembic single-head, and client
  production build passed.

## Phase 9 risks and rollback

- The adapter still needs staging validation against the production
  Elasticsearch version, permissions, analyzer behavior, shard sizing, and
  realistic bulk payload sizes.
- No migration was added. Roll back by leaving both v2 flags false, switching
  both aliases to the previous physical index if a staging switch occurred,
  then removing the v2 adapter/parser. PostgreSQL projections and v1 search
  remain unchanged.

## Phase 11 review — Step 18

- Added authenticated `POST`, status, and paginated item endpoints under
  `/api/v1/asset-ingestions`, gated by `EXTERNAL_INGESTION_API_ENABLED`.
- High-entropy bearer API keys are stored only as SHA-256 fingerprints and are
  bound by database constraints to one tenant and one `external_api` source.
- Request bodies are bounded to 1 MiB and 1,000 unique items; external IDs,
  HTTPS URLs, filenames, checksums, and timezone-aware modified timestamps are
  validated before persistence.
- Canonical JSON hashing and the unique tenant/source/idempotency-key constraint
  make retries and concurrent duplicate requests converge on one ingestion.
- Same key plus a different canonical request returns HTTP 409.
- Accepted requests persist ingestion/item state and enqueue only durable
  `source_asset_download` jobs in the same transaction. No request-time
  download, storage, AI analysis, or Elasticsearch indexing occurs.
- Database fixed-window counters enforce per-credential rate limits atomically.
- Added Alembic revision `0005_external_ingestions`; upgrade and step-scoped
  downgrade are covered by migration tests.
- `EXTERNAL_INGESTION_API_ENABLED` remains false by default.
- Targeted Step 18 suite: 13 passed. Full API suite: 158 passed with
  `RuntimeWarning` treated as an error; Python compile, Alembic single-head,
  migration rollback, and client production build passed.

## Phase 11 risks and rollback

- Credential provisioning/rotation is currently an admin/repository operation;
  a dedicated admin UI or secret-manager integration is still required.
- Signed download URLs must remain in PostgreSQL/job payloads until workers use
  them; logs and validation errors do not echo those values, but production
  database encryption, retention, and access policies remain operational duties.
- Fixed-window rate-limit rows require periodic retention cleanup at scale.
- PostgreSQL `ON CONFLICT ... RETURNING` rate limiting and high-concurrency
  ingestion still need staging validation against the production database and
  connection pool.
- The Step 18 API enqueues existing job types only; with processing workers
  disabled, accepted items intentionally remain queued.
- Roll back by keeping `EXTERNAL_INGESTION_API_ENABLED=false`, stopping external
  callers, exporting audit/status records if needed, and downgrading
  `0005_external_ingestions` to `0004_dynamic_ai_metadata`. Existing processing
  jobs may retain inert JSON references to removed ingestion item IDs.
## Phase 12 review — Step 19

- Added deterministic `cam-metadata-sidecar-v1` documents built only from
  PostgreSQL assets, source links, completed analysis identity, sanitized
  `metadata_json`, and search projection version.
- Raw AI responses, source metadata, credentials, auth values, secret-like keys,
  and signed URLs are excluded or redacted.
- Google Drive lookup uses tenant, asset, and analysis appProperties. A retry
  updates the same remote JSON file instead of creating another sidecar.
- Durable `metadata_sidecar_exports` state tracks document hash, remote identity,
  attempts, retry backoff, and terminal failure independently of analysis state.
- Provider I/O starts only after completed analysis and export-attempt state are
  committed; a sidecar failure cannot roll back completed metadata.
- `DRIVE_METADATA_SIDECAR_ENABLED` remains false by default and no worker starts
  automatically.
- Added Alembic revision `0006_metadata_sidecars` with step-scoped downgrade.
- Targeted Step 19 suite: 9 passed; full API suite: 163 passed with
  `RuntimeWarning` treated as an error. Python compile and Alembic single-head
  checks passed.

### Step 19 risks and rollback

- Google Drive appProperties lookup provides retry idempotency, while concurrent
  remote creation still relies on the database/job lease preventing two owners.
- Existing duplicate remote sidecars are treated as a non-retryable integrity
  failure and require operator cleanup.
- Disable `DRIVE_METADATA_SIDECAR_ENABLED`, stop sidecar consumers, export audit
  records if needed, then downgrade `0006_metadata_sidecars` to
  `0005_external_ingestions`. Remote JSON exports are intentionally retained.

## Phase 12 review — Step 20

- Added tenant-scoped `search_operation_runs` and `search_operation_items` for
  durable filters, keyset cursor, bounded page size, current progress metrics,
  cancellation requests, per-analysis failures, and only-failed resume.
- Added `search:rebuild-projections`, `search:reindex-assets`,
  `search:rebuild-and-reindex`, and cooperative `search:cancel` CLI operations.
- Filters support metadata profile, current projection version, up to 1,000
  explicit asset IDs, only missing projections, only failed items, and dry-run.
- Projection rebuild uses stored metadata_json/profile configuration only and
  contains no AI provider call.
- Elasticsearch reindex creates a versioned physical index, writes bounded
  batches directly to it, and atomically switches read/write aliases only after
  every selected item succeeds. Failed/cancelled runs retain the physical index
  without switching aliases.
- Completed runs are idempotent no-ops; failed runs reuse their target index and
  item identities when resumed.
- `SEARCH_PROJECTION_ENABLED` and `ELASTICSEARCH_V2_ENABLED` remain false by
  default. Dry-run performs no projection, index, or alias mutation.
- Added Alembic revision `0007_search_operations` with step-scoped downgrade and
  an operator runbook at `docs/operations/SEARCH_REBUILD.md`.
- New Step 20 tests: 9; full API suite: 172 passed with `RuntimeWarning`
  treated as an error. Python compile, database startup smoke, Alembic
  single-head/migration rollback, and client production build passed.

### Step 20 risks and rollback

- Reindex selection can contain multiple completed analysis histories for one
  asset when operators omit a metadata-profile filter; production runbooks
  should select the intended profile/version explicitly.
- PostgreSQL keyset pagination, cancellation latency, large-tenant throughput,
  Elasticsearch permissions, shard sizing, and physical-index cleanup require
  staging validation.
- Stop operational commands, request cancellation, preserve run audit data if
  needed, then downgrade `0007_search_operations` to
  `0006_metadata_sidecars`. Downgrade does not revert stored projections, delete
  physical Elasticsearch indices, or change aliases.

## Phase 13 review — Step 21A

- Added tenant/provider-scoped processing status projections for `discovered`,
  `stored`, `analyzing`, `metadata_ready`, `indexed`, `duplicate`, and
  `failed`.
- Statuses are derived read-only from PostgreSQL registry/source links, managed
  storage, latest analysis, latest relevant processing jobs, and completed
  reindex operations. No parallel status source or migration was added.
- Existing metadata query, rating, and tag responses now preserve the current
  processing status without adding a route or changing their request shape.
- Added a compact accessible `AssetStatusBadge` to the existing asset grid;
  unrelated explorer views and interactions were not redesigned.
- Added Vitest as the client component-test convention and a reusable
  `npm test` command.
- New API/service tests: 3 passed. New component cases: 7 passed. Full API
  suite: 175 passed with `RuntimeWarning` treated as an error. Client
  production build passed.
- No feature flags were enabled or added.

### Step 21A risks and rollback

- Status derivation currently resolves UI items by tenant, provider source type,
  and external asset ID. Tenants with multiple sources of the same provider and
  colliding external IDs need source-key context in a future API revision.
- One primary badge intentionally uses lifecycle precedence; an indexed
  duplicate displays `indexed`, while full provenance remains a Step 21B
  asset-details concern.
- The batched query is bounded by the existing 500-item metadata request but
  requires production query-plan and latency validation on large tenants.
- Roll back by reverting the Step 21A commit. No database downgrade, worker
  action, remote cleanup, or feature-flag change is required.

## Phase 13 review — Step 22

- Added a controlled rollout runbook covering the deployment checklist,
  migration order, flag enablement order, isolated pilot procedure, general
  rollback, Elasticsearch alias rollback, worker drain, AI budget emergency
  stop, provider outage response, and backfill throttling.
- The runbook preserves PostgreSQL authority, Elasticsearch rebuildability, and
  non-authoritative sidecars. It contains no automatic flag mutation.
- Documented the current hard control gap: feature flags and worker claims are
  not tenant-gated. Shared multi-tenant pilot rollout is blocked; use an
  isolated deployment containing only the pilot tenant until tenant allowlists
  and tenant-filtered job claiming are implemented.
- No application behavior, dependency, API route, worker, or database migration
  was added in Step 22.
- Configuration regression suite: 4 passed and confirms every feature flag
  still defaults to false. Step 21A's full API suite (175), component suite (7),
  and client build were already green before the documentation-only step.

### Step 22 risks and rollback

- Tenant gates, tenant-filtered worker claims, a durable drain endpoint,
  automated AI budget circuit breaker, search comparison dashboards, and
  provider-specific pause controls remain required before shared production
  rollout.
- Operational thresholds and owners must be filled with environment-specific
  values before use; the runbook deliberately does not invent production SLOs
  or credentials.
- Roll back Step 22 by reverting its documentation commit. No database,
  provider, search alias, worker, or feature-flag rollback is required.

## Phase 14 review — Step 23

- Added a real `apps/worker/main.py` composition root that validates central
  settings, probes the database, initializes provider boundaries, builds the
  handler registry, exposes health HTTP, installs SIGTERM/SIGINT handlers, and
  exits non-zero on startup failure.
- Added a provider-neutral typed handler contract with immutable job/tenant
  identity, payload, shared dependencies, shutdown/cancellation signals,
  contextual logger, and explicit completed/retryable/non-retryable/cancelled
  outcomes.
- Explicitly registered `source_sync`, `source_asset_download`,
  `asset_store`, `asset_analyze`, `search_projection_build`,
  `asset_index`, `metadata_sidecar_export`, and `outbox_dispatch`.
  Pipeline stages not wired in Step 23 terminate with structured
  `unsupported_handler` rather than false success.
- Added independent-session lease heartbeat, ownership-loss cancellation, and a
  finalization guard that never completes work after lease loss or uncertain
  heartbeat.
- Added graceful draining: readiness becomes false and claims stop immediately;
  heartbeat continues through the grace period; cooperative cancellation
  releases work, while unresponsive work remains recoverable by lease expiry.
- Added `/live`, `/ready`, and `/health` with safe state only, plus JSON
  worker logs carrying worker/job/tenant/entity/attempt/lease/duration/outcome
  context without job payloads or startup credentials.
- Extended processing transitions with direct non-retryable failure and explicit
  release; no schema or migration was required.
- `PROCESSING_JOBS_ENABLED` remains false by default. No API route, API response,
  Gemini integration, or end-to-end ingestion pipeline changed.
- Step 23/config/processing targeted suite: 28 passed. Full API suite: 189 passed
  with `RuntimeWarning` treated as an error. Python compile, Alembic single-head,
  and diff whitespace checks passed.

### Step 23 risks and rollback

- The runtime is deliberately single-concurrency per process; scale-out uses
  additional worker processes and the existing atomic database claim.
- Current production composition has no complete pipeline handlers, so enabling
  the worker before later handler wiring will terminally fail queued known jobs
  as unsupported. Keep the flag false until the selected handlers are supplied.
- Heartbeat database uncertainty is treated conservatively as lost ownership.
  A handler that ignores cancellation may continue in its daemon thread until
  process exit, but the runtime cannot finalize it and another worker cannot
  recover it until lease expiry.
- PostgreSQL lease renewal, shutdown timing under orchestration, health-port
  binding, and database pool sizing still require staging validation.
- Roll back by setting `PROCESSING_JOBS_ENABLED=false`, sending SIGTERM, waiting
  through the drain/lease window, and reverting Step 23. No database downgrade,
  provider cleanup, Elasticsearch change, or API rollback is required.
- Next recommended step: wire one idempotent handler at a time behind its own
  existing feature flag, beginning with source synchronization or download,
  with live PostgreSQL lease tests before shared rollout.

## Phase 14 review — Step 24

- Added the provider-neutral pipeline: asset_analyze claim, managed image
  preparation, Gemini structured JSON, safety/profile validation, search
  projection, atomic analysis persistence and asset_index enqueue.
- Added the Gemini REST adapter at apps/api/app/providers/ai/gemini.py using the
  official generateContent API with inline image data and JSON response mode.
  It captures response ID, model version, finish reason and usage metadata while
  keeping credentials and image bytes out of logs.
- Added bounded image preparation at
  apps/api/app/modules/ai_metadata/analysis_image.py: streamed byte limit,
  Pillow decode, pixel/dimension checks, EXIF orientation, metadata-free JPEG,
  analysis-image SHA-256 and reliable temporary-file cleanup. Original
  content_hash remains unchanged.
- Migration 0008_ai_single_analysis adds stage, claimant/lease, projection
  checksum, provider request ID, usage/provider metadata, structured validation
  errors and retryability to asset_ai_analyses.
- Added authenticated tenant-scoped POST /api/v1/admin/asset-analyses. It
  returns 202, never calls Gemini synchronously, reuses normal analysis/job
  identities and creates history for explicit forced analyses.
- Registered the real asset_analyze handler in the Step 23 worker. Database
  uniqueness and an atomic analysis claim prevent duplicate normal Gemini calls.
- Central configuration now includes Gemini model/key/timeout, bounded image
  limits, validation attempts, raw-response retention, analysis lease and
  separate managed-storage credentials. Gemini credentials are required only
  when DYNAMIC_AI_METADATA_ENABLED and AI_SINGLE_ANALYSIS_ENABLED are both
  true; both flags remain false by default.
- Raw responses default to not persisted. Captured cost/audit data includes
  provider response ID, resolved model, usageMetadata token counters, finish
  reason and provider model version.
- Files changed: provider contracts and config; AI analysis
  model/repository/service/handler/router/schema/image preparer; Gemini and
  unconfigured AI adapters; Google Drive and unconfigured storage adapters;
  worker bootstrap; API composition; migration 0008; provider, image, service,
  API and config tests.
- Step 24 targeted suite: 19 passed. Full API suite: 203 passed with
  RuntimeWarning treated as an error. Python compile, Alembic head
  upgrade/downgrade, and diff whitespace checks passed.

### Step 24 risks and rollback

- The admin route currently treats an authenticated Google or Microsoft cloud
  account as its tenant owner because the project has no durable RBAC/admin role
  model. Explicit roles are required before shared production administration.
- Production analysis currently reads the separately configured Google managed
  storage object. SharePoint-managed storage and video-frame preparation are
  outside Step 24.
- Local safety and JSON Schema validation remain authoritative. Validation
  retries can consume provider tokens; pilot budgets and batch controls remain
  deferred.
- PostgreSQL claim/lease behavior and real managed-storage/Gemini timeouts
  require staging validation.
- Roll back by disabling AI_SINGLE_ANALYSIS_ENABLED and
  DYNAMIC_AI_METADATA_ENABLED, draining workers, reverting Step 24, then
  downgrading 0008_ai_single_analysis to 0007_search_operations. Existing
  completed metadata/projections and remote managed assets are retained.
- Next recommended step: run a cost-limited staging pilot before enabling batch
  or automatic analysis.

## Phase 15 review — Step 25

- Added a durable, tenant-scoped asset pipeline state machine with explicit
  stage failures, recovery transitions and stable correlation IDs.
- Added migration `0009_durable_asset_pipeline`, repository transition
  validation, and atomic state-plus-next-job chaining.
- Registered download, storage, analysis, projection, v2 index and independent
  sidecar handlers behind the existing feature flags.
- Integrated Step 24 completion with the same pipeline. Projection and indexing
  never call AI; persisted projection identity avoids unchanged index writes.
- Correlation IDs now appear in worker logs and chained payloads contain
  database references rather than signed URLs or credentials.
- All new and existing pipeline flags remain false by default.
- Targeted pipeline suite: 7 passed. Full API suite: 210 passed. Python compilation passed.

### Step 25 risks and rollback

- Google/SharePoint OAuth currently lives in browser sessions. A durable,
  encrypted worker credential resolver is required before source downloads can
  be enabled in a shared deployment. Pipeline provider stages fail closed when
  that production composition is absent.
- Real PostgreSQL concurrency and provider/Elasticsearch fault injection still
  require staging validation before rollout.
- Roll back by disabling unified ingestion and processing, draining workers,
  reverting Step 25 and downgrading `0009` to `0008`. Remote storage and all
  authoritative asset/analysis/search data are retained.
- Next recommended step: add encrypted refresh-token credential storage and a
  Google/SharePoint worker resolver before any tenant rollout.


## Phase 16 review — Step 26

- Files changed: processing policy models/repository/service/claim/auth/router/
  schemas; processing job model/repository/service/runtime/bootstrap; pipeline
  provider classification; central config and API composition; migration 0010;
  policy/auth/migration tests; data model and rollout documentation.
- Migration added: `0010_tenant_processing_policies` with a tested downgrade to
  `0009_durable_asset_pipeline`.
- Behavior: explicit tenant/stage rollout, generic provider pause, pre-lease SQL
  eligibility, database-backed tenant/category/provider concurrency, graceful
  pause/resume, tenant job counts and audited admin operations.
- Feature flags: no new pipeline feature is enabled. Existing global flags remain
  false and are strict emergency upper bounds. Cache TTL and admin allowlist are
  operational configuration, not enablement flags.
- Tests: 21 focused config/policy/auth/migration tests passed; the full API
  regression suite passed with 225 tests and RuntimeWarning treated as error.

### Step 26 risks and rollback

- Active counters depend on all job finalization paths using the processing
  repository. Manual database edits can create drift; operators should pause and
  reconcile before editing jobs directly.
- Worker global job-type bounds are composed at startup, so an emergency global
  disable requires worker restart; the admin effective-policy response reflects
  the disable immediately even while its configured policy is cached.
- Existing OAuth sessions are not a durable enterprise identity/RBAC store. The
  explicit administrator allowlist is the production-safe platform path until a
  durable account/role model is introduced.
- PostgreSQL `SKIP LOCKED` and concurrent counter reservations require staging
  load validation even though SQLite concurrency and migration tests pass.
- Roll back by globally disabling processing, pausing pilots, draining workers,
  reverting Step 26, and downgrading 0010 to 0009. Queued jobs are preserved.
- Next recommended step: staging-test one tenant with PostgreSQL and provider
  outages before implementing later roadmap steps. AI budgets/pilot evaluation
  remain deliberately out of scope.

## Phase 17 review — Step 27

- Files changed: central config/database/API composition; AI metadata
  model/repository/service/handler; AI governance models, repository, budget
  service, pilot evaluator, metrics, schemas and admin router; pilot CLI;
  migration 0011; governance/service/config tests; data model, step and operator
  documentation.
- Migration added: `0011_ai_governance_pilot`, including tested downgrade to
  `0010_tenant_processing_policies`.
- Behavior: idempotent provider-operation usage accounting, effective-dated
  provider/model rates, UTC daily/monthly/pilot budgets, atomic reservations,
  reconciliation of actual/billable failures, budget-blocked analysis state,
  deterministic asynchronous pilots, cancellation/resume, JSON/CSV reports and
  authenticated budget/cost/metrics operations.
- Feature flags: `AI_EMERGENCY_STOP_ENABLED` is new and defaults to false.
  Existing AI and worker rollout flags remain false; Step 27 enables no AI
  execution by itself.
- Security: usage/audit/report records omit prompts, images, credentials, signed
  URLs and raw provider payloads. Admin operations reuse Step 26 tenant/platform
  authorization.
- Tests: focused governance, concurrency, tenant isolation, pilot and analysis
  breaker tests pass without Gemini calls. Full API regression suite: 234 passed with RuntimeWarning treated as an error.
  Migration upgrade/downgrade, Python compile, Alembic single-head and diff checks passed.

### Step 27 risks and rollback

- Cost rates must be entered and reviewed by operators; a missing rate estimates
  zero, so production rollout must treat cost-rate configuration as a
  prerequisite.
- UTC is the only supported budget boundary in this step. Tenant-local billing
  periods require a later migration and DST-aware tests.
- Atomic account updates prevent trivial multi-worker overspend, but real
  PostgreSQL load and provider-reported cost variance still require staging
  validation. Conservative reservations should include adequate output/media
  headroom.
- The emergency flag follows existing settings lifecycle; restart/drain workers
  after changing it. Tenant policies cannot override it.
- Roll back by enabling the emergency stop, pausing tenant AI, draining workers,
  exporting reports, reverting Step 27 and downgrading 0011 to 0010. Assets,
  completed metadata and projections remain intact.
- Next recommended step: load-test one tenant on PostgreSQL with real rate
  configuration and simulated Gemini billing/timeouts before expanding pilot
  size. Steps 28–33 and AI batch processing remain out of scope.


## Phase 18 review  Step 28

- Files changed: provider contracts and TypeScript transport types; Gemini and
  unconfigured AI adapters; durable AI batch model/repository/service/handlers;
  shared single/batch result importer; governance reconciliation; processing
  job types, policy classification and bootstrap; central configuration;
  migration 0012; provider, service, configuration and migration tests; provider,
  data model, step and operator documentation.
- Migration added: `0012_ai_batch_processing`, including upgrade and tested
  downgrade to `0011_ai_governance_pilot`.
- Behavior: compatible-only tenant batch grouping, bounded disk-backed request
  preparation, budget reservation before provider submission, stable ambiguous
  submission recovery, provider-guided polling, streamed resumable out-of-order
  import, shared metadata validation/projection/index handoff, batch/item usage
  accounting, cancellation and selective retry.
- Feature flags: `AI_BATCH_ANALYSIS_ENABLED` remains false and gates all new
  worker types. `AI_BATCH_FALLBACK_TO_SINGLE_ENABLED` is new, defaults false,
  and independently gates explicit single-item fallback. Existing global,
  tenant, pause, provider and concurrency gates remain upper bounds.
- Security: temporary input is mode 0600 and always removed; queued payloads
  contain database IDs only; usage/errors omit credentials, signed URLs and
  raw provider requests.
- Tests: 246 full API tests passed with RuntimeWarning treated as an error after
  final safety refinements. Batch service covers grouping, budgets, duplicate
  submit, ambiguity, polling, out-of-order/duplicate/unknown/invalid/missing
  results, resume, cancellation and usage idempotency without real Gemini calls.
  Migration upgrade/downgrade and Gemini adapter contract tests passed.

### Step 28 risks and rollback

- Gemini inline Batch API requests/results are bounded to 20 MB, but still have
  a bounded in-memory representation inside the HTTP adapter. Staging must
  validate worker memory and provider limits before increasing configured caps.
- Provider batch creation has no native idempotency key. Stable display-name
  lookup reduces duplicate risk, but an unresolved network partition remains an
  ambiguous operator-visible state and must not be bypassed with a new key.
- Cost rates, tenant budgets and provider billing semantics must be configured
  and reviewed. Terminal billable failures use conservative reservation
  reconciliation until provider totals are available.
- Real PostgreSQL multi-worker claims, Gemini throttling/expiry, long-running
  cancellation and large result import require staging fault injection.
- Roll back by disabling batch analysis, pausing tenant AI, draining workers,
  reverting Step 28 and downgrading 0012 to 0011. Completed analyses, usage,
  budgets, metadata and projections are retained.
- Next recommended step: run a small budget-capped Gemini batch for one tenant,
  validate recovery and billing, then implement Step 29 separately.


## Phase 19 review  Step 29

- Files changed: tenant-scoped asset details schemas/router, Search v2 schemas/router,
  Elasticsearch configuration, explorer integration, bounded JSON viewer, details
  panel, search syntax/facet/debug controls, tests and architecture documentation.
- Migrations added: none. PostgreSQL remains authoritative and existing records are
  projected read-only.
- Behavior: operators can inspect identity/source/storage/analysis/projection/job and
  pipeline history, then enqueue authorized reanalysis, projection, indexing or retry
  work. Search v2 is selected only through effective global and tenant rollout gates.
- Tests: backend tenant isolation, authentication, URL redaction and smoke/config;
  frontend bounded metadata, search controls, status badges, TypeScript and production
  build.
- Feature flags: no new flag. Existing ELASTICSEARCH_V2_ENABLED,
  SEARCH_QUERY_PARSER_V2_ENABLED and tenant search_v2_enabled remain upper bounds.
- Known risks: real Elasticsearch facet aggregation and high-cardinality tenant data
  require staging validation; v2 results whose source registry link was deleted are
  intentionally omitted; queued-job cancellation is terminal and audit event support
  remains a later operational enhancement.
- Rollback: disable global or tenant Search v2 to restore v1, then revert Step 29. No
  migration downgrade is required.
- Next recommended step: staging UX/accessibility validation with one enabled tenant
  and production-like metadata before implementing Step 30.


## Phase 20 review - Step 30

- Files changed: central auth persistence models/repository/encryption/service;
  Google and Microsoft OAuth/session/refresh integration; secure cookie policy;
  auth operator CLI; migration 0013; configuration, tests and security/runbook docs.
- Migration added: 0013_persistent_oauth_sessions, with tested upgrade and
  step-scoped downgrade to 0012.
- Behavior: PostgreSQL-shared sessions and one-time OAuth state survive process
  restart and work across replicas; AES-256-GCM encrypts tokens; DB leases
  serialize refresh; invalid grants require reconnect; key rotation and expired
  session/state cleanup are paginated operator operations.
- Tests: encryption/nonces/tamper/wrong-key, key rotation/dry-run/resume, shared
  session/restart/logout/expiry, state binding/expiry/replay, refresh rotation/
  lock/permanent revocation, cookie validation, secret-free persistence, tenant
  isolation and migration rollback. Full regression results are recorded in the
  completion report: 260 backend unit/integration/migration tests passed; 9
  frontend component tests passed; TypeScript and Vite production build passed.
- Feature flags: PERSISTENT_AUTH_ENABLED is new and defaults false. When false,
  persistent OAuth login fails closed; static developer provider tokens remain
  an explicit local fallback. Production enablement requires versioned keys and
  Secure cookies.
- Known risks: existing process-memory sessions cannot be migrated after a
  restart; users must reconnect. SQLite remains local/test-only for refresh
  contention; production rollout must validate PostgreSQL locking under load.
  Python strings cannot be reliably zeroized, so plaintext lifetime is minimized
  but not cryptographically erased from process memory.
- Rollback: disable login, restore the prior key set if needed, export secret-free
  audits, revert Step 30 and downgrade to 0012. Every user must reconnect.
- Next recommended step: enable for two staging replicas with one Google and one
  Microsoft account, test forced refresh/key rotation, then proceed to Step 31.


## Phase 21 review - Step 31

- Files changed: GitHub Actions CI, deterministic frontend lockfile, PostgreSQL
  and Elasticsearch integration tests, durable pipeline E2E fixtures, local
  Docker Compose runner, Elasticsearch alias compatibility, AI/pipeline index
  handoff, Make target, ignore rules, and CI operator documentation.
- Migrations added: none. CI upgrades an empty PostgreSQL 16.4 database through
  revision 0013, verifies a single head, downgrades to 0012, and upgrades to
  head again.
- Behavior introduced: pull requests now run frontend checks, API/worker/mock
  provider tests, real PostgreSQL tests, real Elasticsearch v2 tests, and a
  real-worker pipeline E2E job. All external source, storage, and Gemini
  providers are fakes. The durable pipeline suppresses the legacy standalone
  asset-index enqueue, preventing duplicate index jobs while preserving the
  standalone analysis default.
- Tests run: 271 backend tests passed (11 real-service modules skipped in the
  unit-only invocation); 11/11 PostgreSQL, Elasticsearch, migration, worker,
  and pipeline integration tests passed locally; 9 frontend component tests,
  TypeScript validation, and the Vite production build passed. Workflow YAML,
  Compose configuration, shell syntax, Python compilation, and git whitespace
  checks passed.
- Feature flags: none added or enabled. E2E settings and tenant policy are
  isolated to ephemeral test tenants; production defaults remain unchanged.
- Failure coverage: transient download retry, temporary Elasticsearch retry,
  duplicate bytes, invalid AI metadata, expired worker lease/restart, and
  tenant-disabled claiming. Persisted assets, links, storage, analyses,
  pipeline/job states, projections, index documents, and search results are
  asserted.
- Caching and security: npm and pip download caches only. PostgreSQL and
  Elasticsearch data, OAuth tokens, secrets, and provider responses are never
  cached or uploaded. Failure artifacts are bounded to test/migration logs and
  safe Elasticsearch diagnostics with seven-day retention.
- Known risks: GitHub-hosted runner capacity and Docker image download time can
  vary. The current locked frontend dependency graph reports three npm audit
  findings (one moderate, one high, one critical); dependency remediation is
  intentionally separate from Step 31. Long-duration and high-volume staging
  workloads remain outside this bounded CI suite.
- Rollback: revert the Step 31 commit to restore the previous two-job workflow.
  No database downgrade or feature-flag change is required. The Elasticsearch
  alias fix can be reverted independently only if the deployed Elasticsearch
  version supports the former request parameter.
- Next recommended step: observe several pull-request runs, tune timeouts only
  from measured data, and address the locked frontend audit findings before
  implementing Step 32 separately.


## Phase 22 review - Step 32

- Files changed: source reconciliation run/generation models, source sync
  repository/service, encrypted external-ingestion URL persistence, stable job
  payloads, shared URL redaction, retention cleanup model/service/handler/
  scheduler, worker registration/configuration, migration, tests and runbook.
- Migration added: `0014_reconciliation_retention`; upgrade adds sync run and
  cleanup state plus generation and encrypted URL columns. Step-scoped rollback
  to 0013 is tested and uses a non-sensitive URL tombstone where plaintext
  cannot be restored.
- Behavior introduced: full reconciliation is page-bounded and resumable;
  missing records are marked only after successful enumeration. Signed URLs are
  encrypted and resolved by tenant/item ID. Cleanup uses the existing durable
  queue, tenant claim gate, leases, cancellation, bounded pages, checkpoints,
  dry-run and count-only logging.
- Tests run/results: 287 backend unit/migration tests passed with 11
  real-service tests skipped in the unit invocation; all 11 PostgreSQL 16,
  Elasticsearch, migration and durable-pipeline integration tests passed.
  Python compilation and git whitespace validation passed.
- Feature flags: `RETENTION_CLEANUP_ENABLED` defaults false. Global processing
  and tenant pipeline policy remain upper bounds. External ingestion now
  requires a dedicated sensitive-URL encryption key ring.
- Known risks: migration 0014 tombstones legacy plaintext URLs, so queued
  legacy external ingestions need a fresh idempotency key. PostgreSQL
  production-scale reconciliation still needs staging soak validation.
  Temporary search/export operation items are deleted after retention;
  authoritative sidecar/storage references are preserved.
- Rollback: disable cleanup, pause/drain source jobs, revert Step 32 and
  downgrade to 0013. Run/checkpoint history is removed; assets and source
  identity remain.
- Next recommended step: deploy all flags false, migrate staging, run one
  multi-page Drive and SharePoint reconciliation with injected timeout/resume,
  then enable cleanup for one tenant. Do not begin Step 33 until retention
  counts and worker recovery are observed.
## Phase 23 review - Step 33

- Files changed: deterministic active-analysis model/service/admin endpoints,
  tenant shadow policy/comparator/reporting, Elasticsearch lifecycle verifier/
  cleanup controls, worker/rebuild selection, migration, tests and runbooks.
- Migration added: 0015_search_governance with tested step-scoped downgrade to
  0014. AI analysis history and physical Elasticsearch data are preserved.
- Behavior introduced: explicit tenant/profile/context analysis activation and
  rollback; jobs carry and validate the intended analysis; active-only rebuilds
  behind a flag; non-blocking sampled shadow calls with strict timeouts and
  bounded observations; verify-before-activate indices and alias-safe cleanup.
- Tests run/results: targeted config, migration, search operation and governance
  suites passed (20 tests); Python compilation passed. Full regression result is
  recorded below after final validation.
- Feature flags: DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED,
  SEARCH_SHADOW_COMPARISON_ENABLED and ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED
  all default false. Tenant shadow policy cannot override global disable.
- Known risks: shadow executors still require staged wiring for every legacy
  provider-specific search surface; the shared Elasticsearch alias remains a
  global resource and should only be promoted after full tenant coverage
  verification.
- Rollback: disable the three flags, stop admin lifecycle operations, switch
  aliases to a verified previous index if needed, revert Step 33, then downgrade
  to 0014. Export audits before downgrade if long-term retention is required.
- Next recommended step: migrate staging with flags false, select active
  analyses for one tenant, shadow v1/v2 at 5%, and promote only after report and
  fixture thresholds pass.

## CI repair - API, worker and provider unit tests

- First failing test: `MetadataDocumentValidatorTest.test_malicious_deep_json_is_rejected_without_recursion_escape`
  on Linux Python 3.12.13. The validator recursively deep-copied a decoded
  1,500-level document before its iterative depth check and raised
  `RecursionError`.
- Correction: validate structural limits before copying; valid documents are
  still deep-copied before being returned. A regression test verifies that an
  over-depth document is rejected without invoking `copy.deepcopy`.
- Failing test alone:
  `python -m unittest tests.modules.ai_metadata.test_validator.MetadataDocumentValidatorTest.test_malicious_deep_json_is_rejected_without_recursion_escape -v`
  - 1 test passed.
- Containing module:
  `python -m unittest tests.modules.ai_metadata.test_validator -v`
  - 9 tests passed.
- Exact CI command, run once after the correction in a clean Linux Python
  3.12.13 container:
  `python -m pip install -r requirements.txt && timeout 10m python -m unittest discover -s tests -v`
  - 293 tests passed, 11 integration tests skipped, exit code 0.


## Step 33R1 review - active-analysis remediation

- Files changed: active-analysis integrity constraints, activation/rollback
  service and admin request, active-only operation selection, projection/index
  worker ordering, focused tests, and architecture records.
- Migration added: `0016_active_analysis_integrity`; migration 0015 was not
  recreated or edited. Upgrade replaces the analysis-ID-only reference with a
  tenant/asset/profile/analysis composite foreign key. Downgrade restores the
  0015 reference and preserves pointers and audit rows.
- Behavior introduced: activation accepts only completed, projected analyses
  without validation errors; asset-row locking serializes activation; rollback
  follows the exact latest transition for the active pointer; audit history is
  append-only; rebuild/reindex selection uses the explicit pointer; an index
  job is created only after the projection transaction succeeds.
- Tests run/results:
  - `.venv/bin/python -m unittest tests.modules.search.test_active_analysis_repository -v`: 1 passed.
  - `.venv/bin/python -m unittest tests.modules.search.test_active_analysis_service -v`: 3 passed.
  - `.venv/bin/python -m unittest tests.modules.search.test_active_analysis_admin -v`: 2 passed.
  - `.venv/bin/python -m unittest tests.migrations.test_active_analysis_integrity_migration tests.migrations.test_search_governance_migration -v`: 2 passed.
  - The initial pytest invocation did not run because pytest is not installed
    in the local virtualenv; the repository's unittest runner was used.
- Feature flags: no new flags; `DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED`
  remains the default-disabled runtime gate.
- Known risks: PostgreSQL row-lock concurrency is enforced by design and the
  database unique constraint is the final guard; the focused local tests use
  SQLite and do not replace PostgreSQL integration coverage.
- Rollback: disable deterministic active analysis, drain projection/index jobs,
  deploy the prior code, and downgrade Alembic to
  `0015_search_governance`. Pointer and audit records remain.
- Next recommended step: run the existing PostgreSQL active-analysis
  concurrency scenario in CI before enabling the flag for a pilot tenant.


## Step 33R2 review - shadow-search remediation

- Files changed: shared shadow coordinator, comparator/repository/reporting,
  explorer regular and streaming search wiring, v2 search wiring, application
  shutdown, configuration, focused fake-provider tests, and search docs.
- Migrations added: none.
- Behavior introduced: explicit v1-to-v2 and v2-to-v1 surface directions;
  primary-independent shadow scheduling; deterministic sampling; strict bounded
  provider timeout; app-lifetime drain/cancel; stable error categories; standard
  documented overlap-at-K, top-1, zero-result, count-difference and latency
  observations; filtered percentile reports; bounded metrics without tenant or
  query labels.
- Tests run/results:
  `.venv/bin/python -m unittest tests.modules.search.test_shadow_search_r2 tests.modules.search.test_governance.SearchGovernanceTest.test_shadow_timeout_never_delays_primary_and_persists_bounded_data tests.modules.search.test_governance.SearchGovernanceTest.test_global_shadow_disable_is_an_upper_bound -v`
  passed 5 tests. Fake providers only; Elasticsearch was not started.
- Feature flags: no new flag. `SEARCH_SHADOW_COMPARISON_ENABLED` remains false
  by default and tenant policy cannot override it.
- Known risks: observation persistence is synchronous inside a detached task;
  a slow database cannot delay the primary response but may extend graceful
  shutdown until the configured bound.
- Rollback: disable shadow comparison, deploy the prior code, and remove the
  new shutdown setting. No database rollback is required.
- Next recommended step: enable one direction at 5% for a pilot tenant and
  validate report counts and p95 latency before expanding sampling.

## Step 33R3 review - Elasticsearch lifecycle remediation

- Files changed: lifecycle service and admin operations, stable Elasticsearch
  settings reader, lifecycle-state model/migration, focused lifecycle and real
  Elasticsearch tests, search/data-model docs, and the operator runbook.
- Migration added: `0017_search_lifecycle_states`; migrations 0015 and
  0016 were not recreated or edited. Upgrade adds durable `verified` and
  `activating` states. Downgrade restores the 0016 state constraint after those
  records have been reconciled.
- Behavior introduced: explicit allowed transitions and verified state;
  complete mapping/analyzer/projection/count/failure/golden/tenant validation;
  checkpointed atomic alias activation and exact previous rollback; database to
  cluster reconciliation; bounded, cancellable, resumable, age-gated cleanup
  with dry-run, explicit confirmation and a final alias recheck.
- Tests run/results:
  - `cd apps/api && .venv/bin/python -m unittest tests.modules.search.test_index_lifecycle_r3 tests.modules.search.test_governance.SearchGovernanceTest.test_verify_before_activate_and_alias_safe_cleanup tests.migrations.test_search_index_lifecycle_state_migration -v`: 7 passed.
  - `cd apps/api && INTEGRATION_ELASTICSEARCH_URL=http://127.0.0.1:9200 .venv/bin/python -m unittest tests.integration.test_elasticsearch -v` against pinned Elasticsearch 8.15.3: 1 passed.
  - The integration module first reported one expected skip with no configured
    endpoint; it was then run against the real temporary service above.
- Feature flags: no new flag and no global enablement. Existing
  `ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED` and `ELASTICSEARCH_V2_ENABLED` remain
  default-disabled gates.
- Known risks: aliases are global to an index prefix, so operators must include
  all expected tenants in verification. Cancellation is cooperative between
  bounded cleanup candidates; an in-flight Elasticsearch delete is not
  interruptible. Migration downgrade requires state reconciliation first.
- Rollback: disable lifecycle operations, reconcile read/write aliases to one
  verified index, ensure no record remains `verified` or `activating`, deploy
  the prior code, and downgrade Alembic to `0016_active_analysis_integrity`.
  The migration does not delete physical indices or change aliases.
- Next recommended step: deploy migration 0017 with flags false, verify one
  staging index using ranked golden fixtures and all pilot tenants, exercise an
  interrupted activation/reconcile drill, then keep the previous index through
  the documented retention window.

## Step 33 full regression validation

The first PostgreSQL attempt exposed two validation defects rather than product
features: Alembic revision `0017_search_index_lifecycle_states` exceeded the
standard 32-character version column, and the PostgreSQL integration test
hard-coded the prior 0014 head. The revision is now
`0017_search_lifecycle_states` and all revisions have a <=32-character
regression assertion. The PostgreSQL test resolves the single expected head
from Alembic. A repeated run on a previously used database demonstrated that
claim/lease integration tests require the clean service lifecycle used by CI;
the final recorded run used a fresh PostgreSQL container.

| Group | Exact test command | Result | Count | Duration | Skips |
|---|---|---:|---:|---:|---|
| Active-analysis repository | `.venv/bin/python -m unittest tests.modules.search.test_active_analysis_repository -v` | passed | 1 | 0.34s | none |
| Active-analysis service/routes | `.venv/bin/python -m unittest tests.modules.search.test_active_analysis_service tests.modules.search.test_active_analysis_admin -v` | passed | 5 | 0.89s | none |
| Shadow execution | `.venv/bin/python -m unittest tests.modules.search.test_shadow_search_r2.ShadowSearchRemediationTest.test_primary_never_depends_on_shadow_or_policy_success tests.modules.search.test_shadow_search_r2.ShadowSearchRemediationTest.test_timeout_sampling_direction_and_shutdown_are_bounded -v` | passed | 2 | 0.29s | none |
| Shadow observations/reporting | `.venv/bin/python -m unittest tests.modules.search.test_shadow_search_r2.ShadowSearchRemediationTest.test_standard_overlap_counts_latencies_reports_and_tenant_isolation tests.modules.search.test_governance.SearchGovernanceTest.test_shadow_timeout_never_delays_primary_and_persists_bounded_data tests.modules.search.test_governance.SearchGovernanceTest.test_global_shadow_disable_is_an_upper_bound -v` | passed | 3 | 0.51s | none |
| Index lifecycle unit | `.venv/bin/python -m unittest tests.modules.search.test_index_lifecycle_r3 tests.modules.search.test_governance.SearchGovernanceTest.test_verify_before_activate_and_alias_safe_cleanup -v` | passed | 6 | 0.44s | none |
| Migration 0015 | `.venv/bin/python -m unittest tests.migrations.test_search_governance_migration -v` | passed | 1 | 2.13s | none |
| Migration fix regression | `.venv/bin/python -m unittest tests.migrations.test_search_governance_migration tests.migrations.test_search_index_lifecycle_state_migration -v` | passed | 2 | 3.75s | none |
| PostgreSQL 16.4 integration | `DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:5432/cam_integration INTEGRATION_DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:5432/cam_integration .venv/bin/python -m unittest tests.integration.test_postgresql -v` | passed | 4 | 0.40s | none |
| Elasticsearch 8.15.3 integration | `INTEGRATION_ELASTICSEARCH_URL=http://127.0.0.1:9200 ELASTICSEARCH_URL=http://127.0.0.1:9200 .venv/bin/python -m unittest tests.integration.test_elasticsearch -v` | passed | 1 | 2.37s | none |
| Exact Python 3.12 CI unit discovery | `python -m pip install -r apps/api/requirements.txt && cd apps/api && timeout 10m python -m unittest discover -s tests -v` | passed | 309 | 89.518s tests; 139.05s including clean image/dependencies | 11 expected: 1 Elasticsearch, 4 PostgreSQL, 6 pipeline because the unit job has no real-service URLs |
| Durable pipeline E2E | `DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:5432/cam_pipeline INTEGRATION_DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:5432/cam_pipeline ELASTICSEARCH_URL=http://127.0.0.1:9200 INTEGRATION_ELASTICSEARCH_URL=http://127.0.0.1:9200 .venv/bin/python -m unittest tests.integration.test_pipeline_e2e -v` | passed | 6 | 5.23s | none |

Final controls:

- `python -m alembic heads` reports exactly
  `0017_search_lifecycle_states (head)`.
- `DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED`,
  `SEARCH_SHADOW_COMPARISON_ENABLED`,
  `ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED`, `SEARCH_PROJECTION_ENABLED`,
  `ELASTICSEARCH_V2_ENABLED`, and `SEARCH_QUERY_PARSER_V2_ENABLED` all resolve
  to false from default settings.
- Search v2 was enabled only inside isolated E2E `Settings`; it was not enabled
  globally or in repository defaults.
- No real Google Drive, SharePoint or Gemini credential was required. The E2E
  suite uses fake download/source resolution, fake managed storage and
  `FakeGemini` with a non-network fake key. PostgreSQL and Elasticsearch were
  disposable local services.
- Staging rollout and rollback commands are documented in
  `docs/operations/CONTROLLED_ROLLOUT.md`. Step 33 is validation-green locally;
  merge/deployment remains gated on the corresponding GitHub Actions run.


## Production HTTP and environment configuration review

- Files changed: `.env.example`, API settings/environment bootstrap, FastAPI
  middleware/app factory, Google and Microsoft OAuth return redirects, and
  focused configuration/HTTP tests. Frontend runtime code required no changes.
- Migrations added: none.
- Behavior introduced: configurable public app URL, exact CORS origins, trusted
  hosts, production-disabled API docs, fixed development-only dotenv loading,
  and OAuth redirects based on validated settings. Vite continues to proxy
  relative `/api` requests to localhost only in development.
- Tests run/results:
  - `.venv/bin/python -m unittest tests.test_config tests.test_environment tests.test_http_config tests.test_app_smoke -v`: 22 passed.
  - `.venv/bin/python -m unittest tests.modules.auth_persistence.test_config.AuthConfigurationTest.test_keys_required_and_production_cookie_is_secure -v`: 1 passed.
  - `.venv/bin/python -m unittest tests.modules.auth_persistence.test_config -v`: 2 passed.
  - `.venv/bin/python -m unittest discover -s tests -q`: 320 passed, 11 expected integration skips, 93.576s.
  - `npm run typecheck`: passed.
  - `npm test`: 9 passed in 2 files.
  - `npm run build`: passed (46 modules transformed).
- Feature flags: none added or enabled. `API_DOCS_ENABLED` is an HTTP setting,
  defaults true for development, and is required to be false in production.
- Known risks: reverse-proxy forwarded-host behavior must match the explicit
  `TRUSTED_HOSTS` deployment value; deployment configuration is intentionally
  outside this change.
- Rollback: revert this change and restore `CLIENT_URL` plus the previous
  localhost-only middleware configuration. No database rollback is required.
- Next recommended step: provide production environment values through the
  deployment secret/configuration system and exercise host/CORS behavior behind
  the actual reverse proxy before rollout.


## Production-safe database startup review

- Files changed: database settings/runtime lifecycle, FastAPI shutdown, Alembic
  environment, explicit tag operation, legacy metadata schema adoption migration,
  focused unit/migration/PostgreSQL tests, environment example, README and
  current-state documentation.
- Migration added: `0018_legacy_metadata_schema`. It adopts the pre-existing
  `tags`, `asset_metadata` and `asset_tag_assignments` tables into the
  Alembic chain, creates them on clean databases, and preserves existing tables
  and data on downgrade.
- Behavior introduced: production requires a non-SQLite `DATABASE_URL`, checks
  `SELECT 1`, requires exactly one current Alembic head, never mutates schema
  at API startup, and disposes the engine on shutdown. Development keeps the
  default SQLite database and upgrades it through Alembic. SQLAlchemy pool size,
  overflow, timeout, recycle and PostgreSQL connect timeout are configurable.
  Built-in tags are seeded only by
  `python -m app.operations.tag_cli seed-system-tags`.
- Tests run/results:
  - `.venv/bin/python -m unittest tests.test_database_startup tests.migrations.test_legacy_metadata_schema_migration -v`: 10 passed.
  - Production HTTP/configuration regression group: 22 passed.
  - PostgreSQL 16.4 empty-schema migration plus
    `tests.integration.test_postgresql -v`: 5 passed.
  - `.venv/bin/python -m unittest discover -s tests -q`: 330 passed,
    12 expected integration skips, 97.455s.
  - `.venv/bin/python -m unittest tests.test_app_smoke -v`: 2 passed after
    the final guaranteed-disposal refinement.
- Feature flags: none added or enabled.
- Known risks: production deployment must run Alembic before starting new API
  instances. Development auto-upgrade is intended for a single local process;
  shared environments must use an explicit migration release step. The 0018
  downgrade intentionally retains legacy metadata tables to avoid data loss.
- Rollback: stop new API instances, deploy the previous code, and downgrade the
  revision marker to `0017_search_lifecycle_states` if required; 0018 retains
  tag/metadata tables and their data. No automatic production DDL is performed.
- Next recommended step: run `python -m alembic upgrade head`, then
  `python -m app.operations.tag_cli seed-system-tags`, before starting the
  production API with validated pool settings.

## Production health and reverse-proxy support review

- Files changed: API health service and routes, HTTP/build settings, focused
  health and proxy tests, PostgreSQL readiness integration coverage,
  `.env.example`, README, current-state and security documentation.
- Migrations added: none.
- Behavior introduced: `/live` reports process liveness, `/ready` checks
  PostgreSQL and conditionally checks Elasticsearch when Search v2, search
  shadow comparison or index lifecycle is enabled, and `/version` exposes only
  validated build version/commit identifiers. Forwarded headers are disabled by
  default and can trust only explicitly configured IP addresses or CIDR ranges;
  wildcard and all-address networks are rejected.
- Tests run/results:
  - `.venv/bin/python -m unittest tests.test_production_health tests.test_http_config tests.test_app_smoke tests.test_config -v`: 28 passed.
  - `.venv/bin/python -m unittest discover -s tests -q`: 341 passed, 13 expected integration skips, 168.129s.
  - PostgreSQL 16.4 empty-schema Alembic upgrade plus
    `DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:55435/cam_integration INTEGRATION_DATABASE_URL=postgresql+psycopg://cam_test:cam_test@127.0.0.1:55435/cam_integration .venv/bin/python -m unittest tests.integration.test_postgresql -v`: 6 passed in 0.134s.
- Feature flags: none added or enabled. Elasticsearch readiness is required only
  when an existing relevant search feature flag is enabled.
- Known risks: the upstream ASGI server/load balancer must forward headers from
  an address included in `PROXY_TRUSTED_IPS`; `TRUSTED_HOSTS` remains an
  independent host-header boundary. Readiness performs live dependency calls,
  so orchestrator probe cadence should respect the configured timeout.
- Rollback: revert this change and remove the three probe routes/settings. No
  database rollback is required.
- Next recommended step: set `APP_VERSION` and `BUILD_COMMIT` in the release
  environment, configure the exact proxy subnet, and validate probes through
  the production ingress before rollout.

## VPS deployment artifacts review

- Files changed: native Nginx site, Elasticsearch-only production Compose file,
  native API/worker systemd units, production environment template and VPS
  validation/runbook documentation.
- Migrations added: none.
- Behavior introduced: none in application runtime. The artifacts bind API,
  worker health, native PostgreSQL and Dockerized Elasticsearch to loopback;
  Nginx alone serves the frontend and public HTTPS traffic.
- Feature flags: the environment template keeps the processing and search
  pipeline disabled. The global AI emergency stop is enabled defensively.
- Credentials: no real credentials are included; all credential fields are
  blank or explicit replacement placeholders.
- Rollback: restore prior systemd/Nginx/environment files and reload their
  managers. Stop Elasticsearch with Compose without deleting its named volume.
  No database rollback is required.
- Validation commands and host-level checks are documented in
  `docs/operations/VPS_DEPLOYMENT.md`.
- Validation results:
  - `docker compose --file infrastructure/docker/docker-compose.prod.yml config --quiet`: passed.
  - Compose service inventory: passed; only `elasticsearch` is present.
  - Production environment loaded through `Settings`: passed.
  - `systemd-analyze verify` with temporary dependency/path stubs: passed.
  - `nginx -t` using Nginx 1.27.5 and a temporary certificate: passed.

## Production deployment tooling review

- Files changed: secret-safe production environment helper, fail-fast deployment
  CLI, focused tooling tests, atomic-release Nginx/systemd paths and the VPS
  deployment runbook.
- Migrations added: none.
- Behavior introduced: explicit commands for configuration validation, Python
  installation, `npm ci` frontend builds, one-head verification, forward-only
  migration, idempotent seeding, immutable application/frontend installation,
  atomic switching, API/worker restarts, health verification, rollback and
  bounded diagnostics. No command runs a PostgreSQL downgrade.
- Release safety: application and frontend `current`/`previous` links are managed
  separately under root-owned directories; completed application releases become
  root-owned before activation. Worker restart uses systemd SIGTERM handling.
- Secret safety: the environment helper never evaluates shell syntax, validates
  owner/mode and placeholders, strips environment inheritance, suppresses child
  process output and reports only bounded setting/error identifiers. Diagnostics
  emit release IDs, service states, HTTP codes and dependency availability only.
- Tests and validation:
  - `apps/api/.venv/bin/python -m unittest deploy.tests.test_production_env -v`:
    5 passed in 0.226s.
  - `deploy/bin/cam-deploy verify-alembic-head /home/baonghia/creative-asset-manager`:
    passed; exactly one head.
  - `deploy/bin/cam-deploy diagnostics`: passed with bounded status-only output.
  - Bash syntax and Python compile checks: passed.
  - Production Compose validation: passed.
  - `systemd-analyze verify` with temporary dependency/path stubs: passed.
  - `nginx -t` with Nginx 1.27.5 and a temporary certificate: passed.
- Feature flags: none changed or enabled.
- Known risks: application migrations must remain backward compatible with the
  retained release because rollback intentionally leaves PostgreSQL at its
  current revision. Release switching is atomic per symlink, but application and
  frontend links are two ordered filesystem operations.
- Rollback: `cam-deploy rollback-release` switches to the recorded application
  and frontend release, restarts services and verifies health. It never invokes
  `alembic downgrade`.

## VPS production deployment validation review

- Files changed: focused deployment contract tests plus the VPS validation
  matrix/runbook. Application, database and deployment runtime code was not
  changed.
- Migrations added: none.
- Behavior introduced: none. This step validates the existing production
  artifacts and records the reproducible checks.
- Tests and actual results:
  - `PYTHONPATH=apps/api apps/api/.venv/bin/python -m unittest deploy.tests.test_vps_deployment tests.test_config tests.test_http_config tests.test_production_health tests.modules.auth_persistence.test_config tests.modules.processing.test_runtime -v`: 46 passed in 11.234s.
  - `npm ci --no-audit --no-fund && npm run build`: passed; Vite 5.4.14 transformed 46 modules and produced the static release.
  - Empty PostgreSQL 16.4 database `alembic upgrade head`: passed at `0018_legacy_metadata_schema`; exactly one head confirmed.
  - `tests.integration.test_postgresql -v`: 6 passed in 0.152s.
  - Native API: `/live` passed; `/ready` reported PostgreSQL available and Elasticsearch disabled because search flags were false.
  - Native worker: startup/health passed and `SIGTERM` produced a bounded graceful exit.
  - Production Elasticsearch Compose: Docker health passed, cluster reached yellow/green, and port 9200 was bound only to `127.0.0.1`.
  - `nginx -t`: passed with Nginx 1.27.5. Runtime checks passed for SPA fallback, `/api` and `/live` proxying, and immutable hashed-asset caching.
  - OAuth through Nginx: passed with a production callback URL and `HttpOnly`, `Secure`, `SameSite=Lax` state cookie; only fake credentials were used.
- Feature flags: no flag was changed or enabled. Unified ingestion, AI
  processing and Search v2 remain false by default and in the production
  template. `AI_EMERGENCY_STOP_ENABLED=true` remains the defensive global stop.
- Known risks: Nginx 1.27.5 emits a deprecation warning for the compatible
  `listen ... http2` syntax, although configuration validation succeeds. The
  PostgreSQL integration suite emits an existing unclosed-connection resource
  warning that did not fail the tests.
- Rollback: revert the documentation and focused deployment test commit. No
  service, data or schema rollback is required.
- Next recommended step: run the same matrix on the target VPS with its real
  hostname/certificate and production secrets supplied out of band, then use
  tenant-scoped rollout controls rather than enabling pipeline flags globally.

## AI-MULTI-01 review - provider registry

- Files changed: AI provider contracts/exports, provider registry, adapter identities, worker composition, single/batch handlers and services, focused tests, provider docs, roadmap and review.
- Migrations added: none.
- Behavior introduced: workers can register multiple provider-neutral AI adapters; single analysis resolves persisted `analysis.ai_provider`, batch operations resolve persisted `batch.provider`, missing adapters fail non-retryably with `ai_provider_unavailable`, and no cross-provider fallback occurs. Gemini remains the only production adapter and is registered only when configured.
- Tests and actual results:
  - `.venv/bin/python -m unittest tests.providers.test_ai_registry tests.domain.providers.test_contracts tests.providers.test_gemini_ai -v`: 12 passed in 0.018s.
  - `.venv/bin/python -m unittest tests.modules.ai_metadata.test_handler -v`: 2 passed in 0.054s.
  - `.venv/bin/python -m unittest tests.modules.ai_batch.test_handlers -v`: 2 passed in 0.054s.
  - `.venv/bin/python -m unittest tests.modules.processing.test_runtime.WorkerBootstrapTest -v`: 4 passed in 0.009s.
- Feature flags: none added, changed or enabled.
- Known risks: provider registration is process-local and static for one worker lifetime. OpenAI and request/API provider selection remain outside this step. Legacy null batch providers retain the existing Gemini compatibility normalization.
- Rollback: revert this change to restore the singleton worker AI dependency; no database or data rollback is required.
- Next recommended step: AI-MULTI-02 OpenAI single-analysis adapter against this registry.


## AI-MULTI-02 review - OpenAI single-image Responses API

- Files changed: OpenAI provider adapter, centralized OpenAI configuration,
  worker registry bootstrap, lease ownership guard, focused provider/config/
  bootstrap/service tests, dependency and environment templates, and provider
  architecture documentation.
- Migrations added: none.
- Behavior introduced: when explicitly enabled and configured, workers register
  an `openai` provider that uses the official asynchronous Responses API for
  bounded prepared images. Requests contain only the profile prompt and a Base64
  image data URL, use strict JSON Schema Structured Outputs when the profile is
  compatible, otherwise request one JSON object, and keep provider-side response
  storage disabled by default. Existing internal metadata safety/schema
  validation, projection building, PostgreSQL persistence, governance accounting,
  and persisted-provider routing remain authoritative. OpenAI batch operations
  fail non-retryably with `openai_batch_not_implemented`.
- Tests and actual results:
  - `.venv/bin/python -m unittest tests.providers.test_openai_ai -v`:
    11 passed in 0.039s.
  - `.venv/bin/python -m unittest tests.test_config -v`:
    18 passed in 0.074s.
  - `.venv/bin/python -m unittest tests.modules.processing.test_runtime.WorkerBootstrapTest -v`:
    6 passed in 0.060s.
  - `.venv/bin/python -m unittest tests.modules.ai_metadata.test_service tests.modules.ai_metadata.test_handler -v`:
    9 passed in 0.292s.
  - `.venv/bin/python -m unittest tests.providers.test_gemini_ai tests.providers.test_ai_registry tests.domain.providers.test_contracts -v`:
    12 passed in 0.012s.
  - Python compile and `git diff --check`: passed.
- Feature flags: `OPENAI_AI_ENABLED=false` by default.
  `OPENAI_STORE_RESPONSES=false` by default. Gemini configuration and behavior
  are unchanged.
- Known risks: OpenAI Batch API is deliberately unavailable until AI-MULTI-03.
  Provider-model choice remains configuration-driven because enqueue/request API
  selection is outside this step. Only profile schemas compatible with Responses
  strict Structured Outputs use schema mode; other profiles use JSON-object mode
  and still pass through the internal validator. Cost remains locally estimated
  unless a provider supplies an explicit reported cost.
- Rollback: revert this change and remove the OpenAI dependency/settings from
  deployment configuration. Leave `OPENAI_AI_ENABLED=false` for immediate
  runtime rollback. No database rollback is required.
- Next recommended step: AI-MULTI-03 OpenAI Batch API using the existing provider
  registry without changing single-analysis behavior.

## AI-MULTI-03 review - OpenAI Batch API

- Files changed: OpenAI adapter, provider batch submission contract, centralized
  OpenAI batch configuration, worker bootstrap, neutral batch JSONL preparation,
  environment templates, provider documentation, and focused provider/service/
  configuration/bootstrap regressions.
- Migrations added: none. Existing ai_batch_jobs, ai_batch_items, usage,
  reservations, analysis history, result importer, projection, and indexing
  records are reused.
- Behavior introduced: OpenAI advertises Batch API capability and executes only
  when OPENAI_BATCH_ENABLED=true. Provider-neutral rows are transformed
  incrementally into bounded /v1/responses JSONL, uploaded with purpose=batch,
  submitted for 24h completion, and reconciled by stable submission metadata
  after ambiguous transport outcomes. Temporary files use mode 0600 and are
  removed after upload. Polling maps every documented OpenAI batch state.
  Output and error JSONL files stream by custom_id through the existing
  validator/importer/governance/indexing pipeline; partial expired output is
  imported and only unresolved items remain retryable. Cancellation is
  idempotent. Provider usage is recorded without inventing provider cost.
- Tests and actual results:
  - cd apps/api && .venv/bin/python -m unittest
    tests.providers.test_openai_batch -v: 8 passed in 0.023s.
  - cd apps/api && .venv/bin/python -m unittest
    tests.modules.ai_batch.test_service -v: 7 passed in 0.520s.
  - cd apps/api && .venv/bin/python -m unittest
    tests.providers.test_openai_batch tests.providers.test_openai_ai
    tests.modules.ai_batch.test_service tests.modules.ai_batch.test_handlers
    tests.modules.processing.test_runtime.WorkerBootstrapTest tests.test_config
    tests.providers.test_gemini_ai -v: 60 passed in 0.708s.
  - Python compile and git diff --check: passed.
- Feature flags: OPENAI_BATCH_ENABLED=false by default in application,
  development template, and production template. Existing global
  AI_BATCH_ANALYSIS_ENABLED remains an additional upper bound. No AI feature was
  enabled automatically.
- Known risks: provider batch listing is bounded to the most recent 100 batches
  during automatic ambiguity reconciliation; an older unresolved submission may
  require the existing operator path. OpenAI output/error files are streamed,
  but one JSONL line is held in memory under the configured file-byte upper
  bound. Provider API limits can change and remain constrained by local limits.
- Rollback: set OPENAI_BATCH_ENABLED=false for immediate runtime rollback, then
  revert this change. Existing queued jobs remain preserved and no database
  downgrade is required.
- Next recommended step: AI-MULTI-04 provider capabilities and request API.

## AI-MULTI-04 review - request selection and capabilities

- Files changed: centralized AI provider registry factory, request/response
  schemas, tenant-aware provider selection service, analysis and capabilities
  routes, normal-analysis identity, configuration/environment templates,
  focused tests, and architecture documentation.
- Migration added: `0019_ai_provider_selection`. It adds provider and model to
  the partial unique identity for non-forced analyses. Downgrade restores the
  legacy index and may require provider/model variants to be removed or
  force-marked first.
- Behavior introduced: authenticated clients may select Gemini or OpenAI,
  single or batch processing, and an allowlisted model. Omitted provider and
  mode retain the documented temporary Gemini/single compatibility defaults.
  Selection is gated by global flags, configured registry adapters, credentials,
  capabilities, tenant policy, provider policy, and OpenAI batch enablement.
  The capabilities endpoint exposes only public, tenant-eligible choices.
- Tests and actual results:
  - `cd apps/api && .venv/bin/python -m unittest tests.test_config
    tests.modules.ai_metadata.test_api
    tests.modules.processing.test_runtime.WorkerBootstrapTest
    tests.modules.ai_metadata.test_service tests.modules.ai_metadata.test_handler
    tests.modules.ai_batch.test_service tests.modules.ai_batch.test_handlers
    tests.providers.test_ai_registry tests.providers.test_gemini_ai
    tests.providers.test_openai_ai tests.providers.test_openai_batch
    tests.migrations.test_ai_provider_selection_migration -v`:
    85 passed in 3.794s (4.93s wall time).
  - Python compile, `git diff --check`, and `alembic heads`: passed; exactly
    one head, `0019_ai_provider_selection`.
- Feature flags: none enabled. Existing AI and provider flags remain false by
  default, including `OPENAI_AI_ENABLED` and `OPENAI_BATCH_ENABLED`.
- Known risks: migration downgrade can conflict after multiple provider/model
  variants exist for one legacy identity. Compatibility defaults must be
  removed only through a future versioned API transition.
- Rollback: disable the existing AI flags for immediate runtime rollback, revert
  the application change, then downgrade to 0018 only after resolving any
  provider/model variants that collide under the legacy uniqueness key.

## AI-MULTI-05 review - single and batch enqueue orchestration

- Files changed: durable analysis-request models and migration, bulk analysis
  router/schemas/orchestration, processing cancellation support, explicit batch
  candidate handling, provider registry async cleanup, configuration templates,
  focused API/migration/config tests, API/data-model documentation, roadmap and
  review.
- Migration added: `0020_ai_analysis_requests`. It adds tenant-scoped durable
  request and item ledgers for canonical-body idempotency, partial acceptance,
  status aggregation and cancellation audit fields. Downgrade removes only
  these ledgers; analyses, provider batches and processing jobs remain intact.
- Behavior introduced: single mode enqueues only `asset_analyze`; batch mode
  enqueues one immediate `ai_batch_prepare` job with explicit analysis IDs and
  never enqueues `asset_analyze`. Provider/model/profile/version remain
  persisted per analysis, and existing batch compatibility grouping prevents
  provider/model mixing. The authenticated bulk API applies bounded payload and
  item limits, tenant isolation, model/provider policy, advisory budget
  preflight, canonical Idempotency-Key semantics, partial item acceptance,
  aggregate status and actor/reason cancellation.
- Tests and actual results:
  - `cd apps/api && .venv/bin/python -m unittest
    tests.modules.ai_metadata.test_bulk_api tests.modules.ai_metadata.test_api
    tests.modules.ai_metadata.test_service tests.modules.ai_metadata.test_handler
    tests.modules.ai_batch.test_service tests.modules.ai_batch.test_handlers
    tests.providers.test_ai_registry tests.providers.test_gemini_ai
    tests.providers.test_openai_batch tests.test_config
    tests.migrations.test_ai_provider_selection_migration
    tests.migrations.test_ai_analysis_requests_migration -v`: 77 passed in
    7.816s (9.93s wall time).
  - Python compile passed; `alembic heads` reports exactly one head,
    `0020_ai_analysis_requests`.
- Feature flags: none enabled or changed. All existing AI, OpenAI batch and
  processing flags remain false by default.
- Known risks: bulk budget preflight is intentionally advisory; the worker-side
  atomic reservation/circuit breaker remains authoritative. Submitted provider
  batch cancellation depends on the configured adapter; the durable request is
  still marked cancelled and provider cancellation remains retryable by an
  operator.
- Rollback: disable existing AI/processing flags, stop affected workers, revert
  the application change, and downgrade to `0019_ai_provider_selection` if the
  request ledger is no longer needed. No provider analysis or batch data is
  deleted.
- Next recommended step: AI-MULTI-06 frontend provider/mode/model selection UI.

## AI-MULTI-06 review - frontend provider and processing selection

- Files changed: typed metadata API client/contracts, provider-aware Analyze
  Metadata dialog, explorer bulk action, asset-detail analysis action/history,
  scoped responsive styles, focused Vitest coverage, and this review.
- Migrations added: none.
- Behavior introduced:
  - the UI loads tenant-filtered capabilities from
    `GET /api/v1/admin/ai/capabilities` and never hard-codes provider/model
    availability;
  - one asset defaults to Single and multiple assets default to Batch, while a
    valid explicit provider/model/mode selection is retained;
  - single selection uses the single analysis endpoint and multiple selection
    uses the idempotent bulk endpoint, always sending provider, model, mode,
    profile and force explicitly;
  - only indexed non-folder selections with internal asset IDs can be
    submitted, and disabled/empty/failure states explain why;
  - asynchronous progress exposes provider, model, mode, accepted, queued,
    running, completed, failed and budget-blocked counts; authorized detail
    operators may also retrieve provider batch state;
  - force analysis requires confirmation stating that history is preserved and
    names the selected provider/model;
  - analysis history presents provider/model, inferred persisted mode,
    profile/version, status, attempts, retry errors and authorized usage/cost.
- Tests and actual results:
  - `cd apps/client && npm test`: 4 files and 22 tests passed in 542ms.
  - `cd apps/client && npm run typecheck`: passed.
  - `cd apps/client && npm run build`: passed; Vite 5.4.14 transformed 51
    modules and produced the production bundle in 590ms.
  - frontend source scan found no `OPENAI_API_KEY` or `GEMINI_API_KEY`
    references.
- Feature flags: none added, changed or enabled. Provider visibility remains
  entirely controlled by server capabilities and existing tenant/global
  policies.
- Known risks: no dedicated public cost-estimate endpoint currently exists, so
  the frontend does not calculate provider pricing. It displays authoritative
  budget-preflight failures returned by the bulk API and persisted estimated or
  provider-reported costs in authorized analysis history.
- Rollback: revert this frontend-only change. No schema, worker, provider or
  queued-job rollback is required.
- Next recommended step: AI-MULTI-07 governance and production controls.


## AI-MULTI-07 review - multi-provider production governance

- Migration added: 0021_ai_multi_governance, with step-scoped downgrade.
- Behavior introduced: independent Gemini/OpenAI and single/batch tenant
  controls; database-backed pre-claim concurrency and runtime emergency stops;
  effective-dated mode-specific rates; provider budgets; fail-closed
  missing_cost_rate; audited privileged overrides; bounded metrics; forced
  analysis and cancellation audit events.
- Tests: focused governance, tenant claim, single analysis, analysis API, bulk
  orchestration, batch service/handler and migration groups: 57 tests passed
  in 25.080s. Compile check and git diff hygiene passed; Alembic reports
  exactly one head at 0021_ai_multi_governance.
- Global feature flags remain upper bounds and no AI feature was enabled.
- Rollback: set the global/runtime AI stop, drain workers, deploy the previous
  application, then downgrade to 0020_ai_analysis_requests only after workers
  no longer reference the new columns.

- Clean-environment backend regression: `cd apps/api && .venv/bin/python -m unittest discover -s tests -q`: 406 tests passed in 219.308s with 13 environment-dependent skips. The local `.env` was excluded for this run and restored afterward; no provider credentials were required.

## Step 21D review - file details and activity inspector

- Files changed: explorer details state, AssetGrid focus behavior, friendly AssetDetailsPanel, asset API types, responsive inspector styles and focused component tests.
- Migrations added: none.
- Behavior introduced: an accessible toolbar toggle opens or closes a Google Drive-style right inspector. It follows the focused file/folder while open, previews images and videos, shows type, size, location, provider, timestamps, tags, rating, processing status and provider link, and exposes an activity timeline. Existing metadata/history/jobs and operator actions remain available for registered internal assets.
- Tests and actual results: `cd apps/client && npm test` passed 5 files and 25 tests; `npm run typecheck` passed; `npm run build` passed with Vite 5.4.14 and 51 transformed modules.
- Feature flags: none added or changed. The inspector is a user-controlled UI toggle and does not alter provider, AI or Search v2 rollout.
- Known risks: automated in-app browser visual QA was unavailable because the desktop browser runtime could not initialize in the current sandbox. Responsive behavior is covered by CSS breakpoints and the production build, but should be smoke-tested once in the running signed-in explorer.
- Rollback: revert the frontend-only change. No database, API, worker or queued-job rollback is required.

## AI-OPS-01 review - tenant-scoped operations APIs

- Files changed: AI Operations filters, SQL aggregation repository, authenticated
  admin router, API registration, focused tests, reporting indexes and this
  completion record.
- Migration added: 0022_ai_operations_indexes. It adds tenant/date reporting
  indexes for analyses, AI batches and processing jobs. Downgrade removes only
  those indexes and does not alter authoritative data.
- Behavior introduced: six tenant-isolated read-only endpoints expose summary,
  UTC daily metrics, provider/model/mode breakdowns, stable failure codes,
  paginated AI jobs and paginated usage. Interactive ranges default to seven
  days and are capped at 90 days. Estimated, provider-reported and reconciled
  costs remain separately labelled. Job payloads, raw errors, signed URLs,
  provider request IDs and credentials are not returned.
- Success-rate denominator: completed plus terminal failed analyses; queued,
  running, cancelled and budget-blocked analyses do not affect the rate.
- Tests and actual results:
  - cd apps/api && .venv/bin/python -m unittest tests.modules.ai_operations.test_api
    tests.migrations.test_ai_operations_indexes_migration
    tests.integration.test_ai_operations_postgresql
    tests.modules.processing_policy.test_auth
    tests.modules.ai_governance.test_budget_pilot
    tests.modules.ai_metadata.test_repository
    tests.modules.ai_batch.test_service
    tests.modules.processing.test_repository -v: 38 tests passed in 22.416s;
    one PostgreSQL-only percentile test skipped because
    INTEGRATION_DATABASE_URL was not configured.
  - cd apps/api && .venv/bin/alembic heads: exactly one head,
    0022_ai_operations_indexes.
- Feature flags: none added or enabled. These are authenticated reporting APIs
  over existing PostgreSQL state and do not enable AI processing.
- Known risks: current analysis rows infer single/batch mode from the persisted
  pipeline version; durable usage and batch records retain explicit mode. The
  PostgreSQL percentile path is covered by an environment-gated integration
  test and should run in CI with the standard PostgreSQL service.
- Rollback: remove the API router/application code and downgrade Alembic to
  0021_ai_multi_governance. No AI analysis, usage, job or batch records are
  deleted.
## AI-OPS-02 review - safe AI Operations controls

- Files changed: authenticated AI Operations control router/schemas/service, existing tenant/provider policy and processing job models/repositories/runtime, focused API/claim tests, migration, data-model notes and roadmap.
- Migration added: 0023_ai_operations_controls. It adds default AI provider/model to the existing tenant policy and durable cancellation-request metadata to existing processing jobs; downgrade removes only these fields and the cancellation eligibility index.
- Behavior introduced: tenant AI pause/resume, provider pause/resume, validated defaults and model allowlists, single/batch and durable concurrency controls, tenant daily/monthly budgets, idempotent failed-job retry, queued cancellation, running cancellation requests and provider-batch cancellation requests. Every effective mutation uses the existing append-only policy audit with tenant, actor, reason, before/after values and timestamp. No API accepts or returns provider API keys.
- Tests and actual results:
  - focused AI Operations, processing policy, governance and runtime group: 46 passed in 34.24s.
  - all migration unit tests: 21 passed in 55.75s.
  - processing repository, AI batch regression and control eligibility: 20 passed in 15.21s.
  - exact new control, claim, running-cancel and migration regression: 8 passed in 0.562s.
  - Python compile passed; Alembic reports exactly one head, 0023_ai_operations_controls.
- Feature flags: none added, enabled or changed. Global flags and runtime emergency stops remain upper bounds; tenant resume cannot override them.
- Known risks: provider-batch cancellation is durable and handled through the existing batch cancellation checkpoint; completion latency is bounded by the worker heartbeat/poll interval. PostgreSQL migration execution remains covered by the standard CI integration job rather than this local SQLite-focused run.
- Rollback: apply the global AI emergency stop, drain workers, deploy the prior application, then downgrade to 0022_ai_operations_indexes. Queued jobs and policy/audit history remain; outstanding cancellation-request metadata and stored dashboard defaults are removed.
- Next recommended step: add the AI Operations frontend controls against these authenticated endpoints.

## AI-OPS-04 review - Providers and Configuration tabs

- Files changed: AI Operations configuration read/write API and schemas,
  existing tenant/provider policy model and repository, provider p95 reporting,
  frontend API/types, provider cards, configuration forms, responsive styles,
  focused backend/frontend tests, data-model and roadmap documentation.
- Migration added: `0024_ai_operations_configuration`. It extends the existing
  tenant processing policy with default mode/profile, auto-analyze preference,
  daily item limit, retry count and timeout. It creates no duplicate policy
  table. Downgrade removes only these six fields and two checks.
- Behavior introduced: authenticated tenant admins can view public provider
  capabilities/connection state, today's requests/success/p95/cost, stable last
  error, pause/resume providers, manage tenant defaults, server-allowlisted
  models, single/batch controls, concurrency and budgets. Destructive actions
  require confirmation and an audit reason. Platform-global values are visibly
  read-only to tenant admins; only platform admins see the runtime emergency
  control. API keys, provider headers and credential values are never returned.
- Tests and actual results:
  - `cd apps/api && .venv/bin/python -m unittest -v tests.modules.ai_operations.test_controls tests.modules.ai_operations.test_api tests.migrations.test_ai_operations_configuration_migration`: 12 tests passed in 0.787s.
  - `cd apps/client && npm test -- app/ai-operations/ProvidersConfiguration.test.tsx`: 6 tests passed in 0.740s.
  - `cd apps/client && npm test`: 31 tests across 6 files passed in 0.671s.
  - `cd apps/client && npm run typecheck`: passed.
  - `cd apps/client && npm run build`: passed; Vite 5.4.14 transformed 60 modules.
- Feature flags: none added or enabled. Global AI/provider flags and runtime
  emergency controls remain upper bounds; OpenAI remains disabled by default.
- Known risks: provider p95 uses PostgreSQL percentile aggregation in
  production and a maximum-latency fallback for SQLite-only unit tests. The
  migration should still run through the standard PostgreSQL CI migration job.
- Rollback: activate the global or tenant AI pause, drain workers, deploy the
  previous frontend/API, then downgrade Alembic to
  `0023_ai_operations_controls`. Analyses, jobs, usage, budgets, provider policy
  and append-only audit history are preserved.
- Next recommended step: finish and independently validate AI-OPS-03 dashboard
  interaction tests before AI-OPS-05 performance/export validation.
## AI-OPS-05 review - performance, bounded exports and validation

- Files changed: AI Operations daily/query repositories, authenticated export router/helper, frontend export links and chart mapping, benchmark command, PostgreSQL/local CI coverage, focused tests, operations runbook, roadmap and this review. Existing migration `0024_ai_operations_configuration` was corrected to Alembic batch mode so the documented SQLite development path can upgrade and downgrade; the production PostgreSQL schema and constraints are unchanged.
- Migrations added: none. No `ai_daily_metrics` table, rollup worker, scheduler or backfill was added because direct aggregation met the documented threshold. Rollback requires no schema downgrade.
- Performance result: migrated PostgreSQL 16.4 with 100,000 analyses plus 100,000 usage records over 90 days, three warm repetitions, 750 ms threshold. Maximums were summary 48.52 ms, daily 147.50 ms, providers 90.97 ms and failures 9.84 ms. All passed. The repeatable command is `python -m app.operations.ai_operations_benchmark`; supplied database writes require `--allow-write` and use an isolated benchmark tenant that is cleaned afterward.
- Behavior introduced: tenant-authorized streaming CSV exports for daily metrics, usage, failures and jobs; 5,000 default/10,000 maximum rows; standard 90-day/filter validation; append-only export audit; no-store response headers; CSV formula neutralization; no payloads, raw errors, request IDs, signed URLs or credentials. Daily provider costs now come from the full server aggregate rather than the first usage page. Requested counts use `created_at`; terminal completion/failure counts use UTC `completed_at`; retry jobs and budget-blocked analyses remain non-terminal/separate; batch summary costs are never added to item usage costs.
- Tests and actual results:
  - backend dashboard/control: 14 passed across the final focused modules; the dashboard module includes 7 passing tests covering cross-endpoint filter agreement.
  - frontend: 7 files / 33 tests passed; typecheck passed; Vite production build passed with 60 modules.
  - worker/job/policy/governance regression: 43 passed in 45.370s.
  - migration 0024 focused unit: 1 passed; SQLite empty upgrade, downgrade to 0023 and re-upgrade passed.
  - clean CI discovery command: 425 tests passed in 128.083s, 14 service-dependent tests skipped in the clean unit environment.
  - Docker integration command `PYTHON_BIN=.venv/bin/python scripts/test-integration.sh`: PostgreSQL 16.4 migration upgrade/downgrade/re-upgrade, PostgreSQL repositories and dashboard percentile, Elasticsearch 8.15.3 and durable pipeline all passed, 14 tests in 4.936s.
  - shell syntax, Python compile, one Alembic head and application import were covered; the single head is `0024_ai_operations_configuration`.
- CI corrections discovered during validation: the committed 0024 constraint operations now use portable batch operations; the fake Gemini pipeline fixture explicitly allowlists its fake model and seeds a zero-cost fake rate, preserving production fail-closed model/cost validation. CI and the local integration script now include the PostgreSQL AI Operations percentile test.
- Feature flags: none added, enabled or changed. Dashboard reads/exports do not enable AI. Existing dashboard mutations remain protected by tenant/platform admin authorization; OpenAI, ingestion, AI automation and Search v2 remain default-disabled according to existing configuration.
- Known risks: the current measured sizing target is 100,000 attempts/usage rows per tenant per rolling 90 days. Re-benchmark on target VPS hardware and realistic tenant selectivity before rollout; add rollups only after repeated PostgreSQL measurements breach 750 ms. CSV exports are intentionally bounded and are not a bulk warehouse export. A pre-existing psycopg resource warning appeared after the passing durable pipeline suite and should be investigated separately; it did not leave the Docker test stack running.
- Rollback: deploy the previous API/frontend and remove the export links/routes. No PostgreSQL downgrade is needed. If reverting the 0024 portability correction, production PostgreSQL behavior remains equivalent, but local SQLite startup regression returns. Audit records already written remain append-only.
- Next recommended step: deploy reads/exports to one tenant, observe PostgreSQL query latency and export volume, then revisit rollups only if the 750 ms threshold is repeatedly exceeded.

## AI-OPS-03 review - AI Operations navigation and dashboard UI

- Files changed: AI Operations dashboard rendering, processing asset links, cost presentation, responsive styles, focused dashboard/presentation tests, roadmap and this review.
- Migrations added: none.
- Behavior introduced: the existing normal `/ai-operations` application route and sidebar navigation were verified; Overview, Processing and Cost & Usage expose tenant-scoped KPIs, accessible chart/table equivalents, URL-backed filters, pagination, bounded server CSV exports, loading/partial-error/empty/unauthorized states and responsive layouts. Providers and Configuration continue to use the completed AI-OPS-04 implementation. Processing rows now resolve the real asset ID from usage instead of linking an analysis ID. Estimated, provider-reported and reconciled period totals are labelled separately.
- Tests and actual results:
  - `cd apps/client && npm test -- app/ai-operations/AiOperationsPage.test.tsx app/ai-operations/presentation.test.ts`: 2 files / 11 tests passed in 1.08s.
  - `cd apps/client && npm test`: 8 files / 42 tests passed in 1.05s.
  - `cd apps/client && npm run typecheck`: passed.
  - `cd apps/client && npm run build`: passed; Vite 5.4.14 transformed 60 modules.
- Feature flags: none added, enabled or changed. The page consumes authenticated read APIs and does not enable AI, ingestion or Search v2.
- Known risks: the processing table can only link an asset when the bounded usage response contains the job-to-asset association or when the job entity is explicitly an asset; otherwise it deliberately shows `Unavailable` rather than navigating to the wrong record. Provider/model filter options remain bounded to known dashboard data and existing server capabilities/configuration views.
- Rollback: revert the frontend and documentation changes. No migration, API, worker or queued-job rollback is required.
- Next recommended step: smoke-test the responsive dashboard with a production-like tenant data set and operator session during staged rollout.

## AI-OPS-CI-FIX review - migration and durable pipeline regressions

- Initial reproduction, before modifications:
  - Clean Python 3.12.13 snapshot at `422a351`, exact CI discovery command `timeout 10m python -m unittest discover -s tests -v`: first failure was `migrations.test_active_analysis_integrity_migration.ActiveAnalysisIntegrityMigrationTest.test_upgrade_and_step_scoped_downgrade`; migration `0024_ai_operations_configuration.upgrade()` raised `NotImplementedError: No support for ALTER of constraints in SQLite dialect` from `op.create_check_constraint`. Snapshot result: 423 tests, 1 failure, 21 errors, 14 skips in 114.703s.
  - Clean `422a351` pipeline with PostgreSQL 16.4, Elasticsearch 8.15.3 and Python 3.12.13, exact module command `timeout 15m python -m unittest tests.integration.test_pipeline_e2e -v`: first failure was `test_disabled_tenant_is_not_claimed_then_can_resume`; `Settings(...)` raised `ValidationError: GEMINI_MODEL must be in GEMINI_ALLOWED_MODELS`. Result: 6 tests, 6 errors in 0.010s.
- Root cause: two independent regressions. Migration 0024 used direct constraint alteration unsupported by the SQLite development/unit-test path; its nullable/server defaults were valid and PostgreSQL migration succeeded. The durable pipeline fake Gemini fixture was stale after model allowlist and fail-closed cost-rate validation. New processing-policy ORM fields, configuration API policy creation and constructor signatures were not the cause.
- Existing targeted runtime fixes retained: migration 0024 uses Alembic batch operations for portable constraints; the fake pipeline allowlists `fake-gemini-v1` and persists an explicit zero-cost fake rate. No production default or feature flag changed.
- Regression coverage added:
  - migration 0024 now performs an actual SQLite 0023-to-0024-to-0023 round trip, proving existing policy preservation, server defaults, constraints and rollback.
  - durable pipeline fake provider settings/rate are built by tested helpers, proving allowlist and explicit cost configuration without real credentials.
- Validation in required order:
  - migration regression alone: 1 passed in 2.530s.
  - pipeline fixture regression alone: 1 passed in 0.017s.
  - migration containing module: 2 passed in 2.285s.
  - pipeline containing module without services: 1 passed, 6 service-dependent skips in 0.018s.
  - exact clean Python 3.12 CI discovery command: 428 passed, 14 service-dependent skips in 122.431s.
  - pipeline E2E with PostgreSQL 16.4 and Elasticsearch 8.15.3: 7 passed in 3.941s.
  - PostgreSQL empty upgrade, downgrade to `0012_ai_batch_processing`, re-upgrade and repository modules: one Alembic head (`0024_ai_operations_configuration`), 7 passed in 0.359s. A pre-existing psycopg resource warning was emitted after the passing suite.
  - frontend tests: skipped because no frontend file changed.
- Migrations added: none. Migration 0024 behavior is unchanged from the already-corrected HEAD; this step adds explicit regression coverage only.
- Feature flags: none added or enabled. AI, ingestion and Search v2 defaults remain unchanged.
- Rollback: revert the two test refactors and documentation entry. No database or runtime rollback is required.

## AI-OPS-03-COMPLETE review - dashboard interactions and operational controls

- Files changed: existing AI Operations page, request coordinator, AI Operations API client, Providers display, responsive dashboard styles, focused page/provider/refresh tests, roadmap and this review.
- Migrations added: none.
- Behavior introduced: the existing `/ai-operations` page now offers bounded auto-refresh choices Off/15s/30s/60s (default Off), persists that choice with the existing filter/tab URL state, pauses refresh while the document is hidden, aborts superseded/unmounted requests and rejects stale responses. Processing rows expose only backend-eligible retry/cancel actions, require an audited reason and confirmation, distinguish queued cancellation from running cancellation requests, and refresh after acceptance. Budget-blocked remains a distinct KPI; cost labels keep estimated, provider-reported and reconciled values separate. Provider cards now label the maximum grouped percentile as `Highest grouped p95 latency` instead of incorrectly presenting it as a provider-wide p95.
- Accessibility: the tabs use tablist/tab/tabpanel semantics with arrow, Home and End keyboard navigation; refresh/error feedback uses live regions; chart SVGs retain text/table alternatives; statuses include text and accessible labels; job action buttons identify the target job.
- Tests and actual results:
  - `cd apps/client && npm test -- app/ai-operations/AiOperationsPage.test.tsx app/ai-operations/requestCoordinator.test.ts`: 2 files / 20 tests passed in 605ms.
  - `cd apps/client && npm test -- app/ai-operations/ProvidersConfiguration.test.tsx`: 1 file / 6 tests passed in 407ms.
  - `cd apps/client && npm test`: 9 files / 54 tests passed in 671ms.
  - `cd apps/client && npm run typecheck`: first run found four test-only mock typing errors; after the targeted cast matching the existing test convention, the unchanged command passed.
  - `cd apps/client && npm run build`: passed; Vite 5.4.14 transformed 61 modules.
- Feature flags: none added, enabled or changed. Auto-refresh is off by default. The dashboard does not enable AI, ingestion or Search v2.
- Security: no provider keys, OAuth tokens, signed URLs, raw job payloads or stack traces were added to the UI or action request bodies. Job errors remain stable codes and all mutations go through authenticated existing admin endpoints.
- Known risks: provider-level p95 cannot be mathematically reconstructed from provider/model/mode percentiles. The UI deliberately presents the available value as the highest grouped p95 until a true provider-wide backend aggregate is added. Action eligibility is mirrored for affordance only; the backend remains authoritative and returns conflicts for races.
- Rollback: revert the frontend, tests and documentation changes. No migration, worker, queue or data rollback is required.
- Next recommended step: staged operator smoke testing of retry/cancel races and hidden-tab refresh behavior with production-like latency; do not add rollups unless measured aggregation thresholds justify AI-OPS-05 work.

## AUTH-02 review - durable tenant membership

- Files changed: canonical tenant/membership ORM models and service, persistent
  session active-tenant pointer and validation, Google/Microsoft development
  bootstrap integration, processing-policy compatibility resolver, explicit
  tenant bootstrap CLI, configuration examples, focused tests and architecture/
  operations documentation. AUTH-01 user/identity changes remain the required
  additive prerequisite in the same worktree.
- Migration added: `0026_tenant_memberships`, chained from
  `0025_application_users`. It creates `tenants`, `tenant_memberships`, required
  foreign keys/uniqueness/indexes and nullable `auth_sessions.active_tenant_id`.
  Downgrade removes only AUTH-02 data/pointer and preserves users, identities,
  encrypted OAuth connections and legacy provider session fields.
- Behavior introduced: effective tenant access requires an active user, active
  tenant and active membership; membership removal is status-preserving;
  explicit tenant selection validates ownership and records a secret-free audit
  event; single-membership sessions may resolve deterministically; actor ID is
  no longer used as tenant ID by the processing-policy compatibility helper.
  Legacy sessions without `user_id` retain a documented compatibility path.
- Bootstrap: automatic personal development tenancy remains default-disabled
  and is rejected in production. `python -m app.operations.auth_cli
  bootstrap-tenant` is confirmation-gated, supports dry-run, is idempotent and
  assigns no administrator role.
- Tests and actual results:
  - focused API/auth/membership/bootstrap/processing modules using the API
    virtual environment: 28 tests passed in 0.449s.
  - migration `0026` SQLite upgrade and step-scoped downgrade: 1 test passed in
    3.20s.
  - Python compilation and `git diff --check`: passed.
  - Alembic heads: exactly one, `0026_tenant_memberships`.
  - PostgreSQL concurrent-membership integration test: present but skipped
    locally because `INTEGRATION_DATABASE_URL` was not configured; CI with
    PostgreSQL must execute it.
- Feature flags: `DEVELOPMENT_PERSONAL_TENANT_ENABLED=false` is the only AUTH-02
  rollout setting; no existing runtime feature was enabled. Production rejects
  this development-only setting when true.
- Known risks: durable roles and permissions are intentionally absent until
  AUTH-03. Routes not yet migrated continue using compatibility authorization,
  while the processing-policy helper now resolves membership tenancy. Real
  PostgreSQL concurrent creation remains pending service-backed CI execution.
- Rollback: stop tenant-aware application traffic, deploy the prior code, then
  downgrade Alembic to `0025_application_users`. Active-tenant selections and
  memberships are removed; legacy provider-scoped sessions/connections remain.
- Next recommended step: run the PostgreSQL integration job, then implement
  AUTH-03 tenant-scoped roles and permissions without changing ordinary routes.

## AUTH-03 review - tenant-scoped roles and permissions

- Files changed: durable permission/role/assignment models, tenant authorization
  service, canonical role seed definitions, explicit seed CLI, Alembic metadata,
  PostgreSQL concurrency coverage, focused unit/migration tests, security/data
  model/operations documentation, roadmap and this review.
- Migration added: `0027_tenant_rbac`, chained from
  `0026_tenant_memberships`. It creates `permissions`, per-tenant `roles`,
  `role_permissions` and `membership_roles`, plus the composite membership key
  required for tenant-compatible assignment foreign keys. Downgrade removes
  only AUTH-03 catalog/assignment data and preserves users, tenants,
  memberships, sessions and OAuth connections.
- Behavior introduced: stable machine-readable permissions; protected viewer,
  operator, tenant_admin and billing_admin roles instantiated per tenant;
  unioned effective permissions across roles; active user/tenant/membership
  enforcement; tenant-safe idempotent assign/remove operations; custom roles;
  protected-role deletion guard; secret-free assignment/role audit events.
  Platform administration is not a role or permission in this tenant RBAC.
- Seed operation: `python -m app.operations.auth_cli seed-rbac --tenant <id>
  --reason <reason> --dry-run|--confirm` is explicit, idempotent and reconciles
  canonical system permissions without assigning any membership.
- Tests and actual results:
  - focused AUTH-03 plus AUTH-01/02 compatibility modules: 39 tests passed in
    0.822s.
  - AUTH-02/03 migration upgrade and step-scoped downgrade: 2 tests passed in
    4.64s.
  - Python compilation and `git diff --check`: passed.
  - Alembic heads: exactly one, `0027_tenant_rbac`.
  - PostgreSQL concurrent membership and role assignment tests: both present
    but skipped locally because `INTEGRATION_DATABASE_URL` was not configured;
    PostgreSQL CI must execute them.
- Feature flags: none added or enabled. Existing routes were intentionally not
  migrated and continue using compatibility authorization until AUTH-04.
- Known risks: real PostgreSQL composite-FK/concurrent assignment execution is
  pending service-backed CI. Role management APIs and final-admin protections
  are intentionally deferred; direct database writes must not bypass the
  service and composite constraints.
- Rollback: stop RBAC-dependent code, deploy the previous release and downgrade
  Alembic to `0026_tenant_memberships`. Role assignments/catalog data are
  removed; application identities and membership history remain.
- Next recommended step: execute PostgreSQL integration CI, then implement
  AUTH-04 central principal and FastAPI permission dependencies without yet
  migrating every protected route.

## AUTH-04 review - central application authorization

- Files changed: central `CurrentPrincipal`/FastAPI permission dependencies,
  safe identity router, durable platform-administrator model/service,
  processing-admin compatibility guard, configuration examples, focused tests,
  migration and security/roadmap documentation.
- Migration added: `0028_central_authorization`, chained from
  `0027_tenant_rbac`. It creates `platform_admin_assignments` with one durable
  assignment per user and explicit active/revoked state. Downgrade removes only
  platform assignments and preserves users, identities, tenants, memberships,
  tenant roles, sessions and OAuth connections.
- Behavior introduced: new protected routes can require an authenticated
  application principal plus one, any or all tenant permissions; platform
  privilege is separate from tenant roles; tenant-scope mismatches have a stable
  error; `/api/v1/auth/identity` exposes only safe identity, tenant, role and
  permission data. Existing admin routes were deliberately not migrated.
- Tests and actual results:
  - `.venv/bin/python -m pytest -q tests/modules/authorization/test_principal.py -x`: 12 passed in 1.16s.
  - `.venv/bin/python -m pytest -q tests/modules/authorization tests/modules/auth_persistence/test_tenant_membership.py tests/modules/processing_policy -x`: 44 passed in 17.09s.
  - `.venv/bin/python -m pytest -q tests/migrations/test_central_authorization_migration.py -x`: 1 passed in 2.60s; upgrade and step-scoped downgrade passed.
- Feature flag: `AUTH_PROCESSING_ADMIN_ALLOWLIST_COMPAT_ENABLED=false` gates
  the deprecated `PROCESSING_POLICY_ADMIN_IDS` bridge. No application feature,
  pipeline, AI or Search v2 flag was enabled.
- Known risks: existing AI Operations, processing-policy and search admin routes
  still use the compatibility dependency until the dedicated route migration.
  Durable platform-admin bootstrap tooling is intentionally deferred.
- Rollback: stop code paths using `CurrentPrincipal`, deploy the previous
  release, then downgrade Alembic to `0027_tenant_rbac`. The identity endpoint
  and central dependencies disappear; tenant RBAC and persistent sessions stay
  intact. Keep the deprecated allowlist flag false unless a bounded migration
  rollback explicitly requires it.
- Next recommended step: integrate OAuth/session creation with the central
  application principal, then migrate protected routes permission-by-permission.

## AUTH-05 review - OAuth application login and tenant sessions

- Files changed: fail-closed admission configuration, shared OAuth application
  login service, Google/Microsoft callback integration, persistent-session
  rotation and legacy cutoff, authenticated active-tenant endpoint,
  configuration examples, focused tests, security/runbook and roadmap docs.
- Migrations added: none. AUTH-05 reuses `users`, `user_identities`, `tenants`,
  `tenant_memberships`, `oauth_connections`, `auth_sessions` and
  `auth_audit_events` from AUTH-01 through AUTH-04. Alembic has exactly one
  head: `0028_central_authorization`.
- Behavior introduced: OAuth identities resolve only by provider plus subject;
  first login follows explicit self-signup/domain/default-tenant policy;
  application sessions persist durable user and active tenant IDs while cloud
  credentials remain separately encrypted; tenant switching validates active
  membership, rotates the session, revokes the old cookie and audits the
  change. Legacy actor-only sessions are rejected outside an explicit bounded
  compatibility deadline. No role is assigned by login.
- Tests and actual results:
  - `apps/api/.venv/bin/python -m pytest -q apps/api/tests/modules/auth_persistence apps/api/tests/modules/authorization -x`:
    64 passed in 2.80s.
  - `apps/api/.venv/bin/python -m compileall -q apps/api/app`: passed.
  - `cd apps/api && .venv/bin/python -m alembic heads`: one head,
    `0028_central_authorization`.
  - `git diff --check`: passed; only repository line-ending conversion notices
    were emitted by Git on this Windows/WSL checkout.
- Feature/configuration controls: `AUTH_SELF_SIGNUP_ENABLED=false` by default;
  optional `AUTH_DEFAULT_TENANT_ID`, `AUTH_ALLOWED_EMAIL_DOMAINS` and
  `AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL`. Production self-signup requires an
  explicit default tenant. Admission domains never imply administration.
- Known risks: the rolling-deployment compatibility deadline must be applied
  consistently across replicas. Existing actor-only sessions are revoked when
  no active compatibility window is configured. Tenant/role administration UI
  remains outside AUTH-05.
- Rollback: disable self-signup, deploy AUTH-04 code and revoke any sessions
  admitted under an incorrect policy. No database downgrade is required;
  durable identities, memberships, sessions and audit history remain intact.
- Next recommended step: implement AUTH-06 tenant membership/role APIs using
  the central permission dependencies; do not restore email-only linking or
  automatic administrator grants.

## AUTH-06 review - tenant membership and role administration APIs

- Files changed: tenant access administration domain service and FastAPI
  router, route registration, optional bounded audit reasons in the existing
  RBAC service, focused service/API tests, API/security documentation, roadmap
  and this review.
- Migrations added: none. AUTH-06 reuses `users`, `tenant_memberships`,
  `permissions`, `roles`, `role_permissions`, `membership_roles` and
  `auth_audit_events`. Alembic remains at one head,
  `0028_central_authorization`.
- Behavior introduced: tenant-scoped paginated member/role listing; safe
  invitation of an existing unambiguous application user without pretending
  email was delivered; activate/suspend/restore/remove transitions; role
  assignment/removal; permission listing; custom-role create/update/delete;
  stable domain error codes and bounded secret-free responses.
- Authorization and safety: reads require `tenant_members.read`, membership
  mutations require `tenant_members.manage`, and role mutations require
  `tenant_roles.manage`. Tenant scope remains explicit in every query. Tenant
  locking serializes final-admin checks; only a durable platform admin using an
  explicit override may remove the final active tenant administrator. Actors
  cannot grant permissions they do not hold, protected system roles cannot be
  changed/deleted, and platform administration cannot be tenant-granted.
- Tests and actual results:
  - `apps/api/.venv/bin/python -m pytest -q apps/api/tests/modules/authorization/test_admin_service.py apps/api/tests/modules/authorization/test_admin_router.py -x`:
    11 passed in 0.97s.
  - `apps/api/.venv/bin/python -m pytest -q apps/api/tests/modules/authorization apps/api/tests/modules/auth_persistence -x`:
    75 passed in 2.46s.
  - `apps/api/.venv/bin/python -m compileall -q apps/api/app`: passed.
  - `git diff --check`: passed; Git emitted line-ending conversion notices
    only for this Windows/WSL checkout.
  - `cd apps/api && .venv/bin/python -m alembic heads`: one head,
    `0028_central_authorization`.
- Feature flags: none added or enabled. Durable RBAC remains authoritative.
- Known risks: invitation delivery is intentionally absent; invite-by-email
  only resolves an existing unique application user and otherwise requires an
  operator to use a user ID. PostgreSQL enforces the production tenant lock;
  SQLite tests cannot model every concurrent transaction interleaving.
- Rollback: remove the AUTH-06 router registration and deploy the previous
  code. No schema downgrade is needed; membership/role/audit history remains.
- Next recommended step: implement AUTH-07 Access Management frontend against
  these APIs without treating hidden UI actions as authorization.

## AUTH-07 review - Access Management frontend

- Files changed: manual application route/navigation, tenant access API client
  and safe response types, responsive Access Management page, focused frontend
  tests, styles, roadmap and this review.
- Migrations added: none. AUTH-07 consumes the AUTH-05 identity/tenant-switch
  endpoints and AUTH-06 membership/role administration APIs.
- Behavior introduced: `/settings/access` with keyboard-accessible Members,
  Roles and My access tabs; tenant-scoped member filtering/pagination;
  invitation recording, membership transitions and role assignment/removal;
  protected/custom role presentation and custom-role editing; effective-role
  and permission summaries; active-tenant switching through session rotation.
- Authorization and safety: mutation controls are hidden without their exact
  durable permissions, while the backend remains authoritative. Dangerous
  suspend/remove/role-removal actions require confirmation and a bounded
  reason. Stable unauthenticated, permission-denied, no-tenant,
  stale-membership, final-admin and network states are surfaced. Platform
  administration is excluded from tenant role choices and no credentials,
  OAuth tokens, API keys or session IDs are represented by the client types.
- Tests and actual results:
  - `cd apps/client && npm test -- app/access-management/AccessManagementPage.test.tsx`:
    12 passed in 0.66s.
  - `cd apps/client && npm test`: 66 passed across 10 files in 0.76s.
  - `cd apps/client && npm run typecheck`: passed in 2.4s.
  - `cd apps/client && npm run build`: passed; Vite transformed 66 modules and
    produced the production bundle in 0.57s.
  - production bundle secret-identifier scan: passed; no API-key, OAuth-token,
    client-secret or session-ID identifier was found.
  - `git diff --check`: passed.
- Feature flags: none added or enabled. Access is determined by the persistent
  application session, active tenant membership and durable RBAC permissions.
- Known risks: invitation email delivery remains intentionally absent; the UI
  states that invitations are only recorded. The current frontend test
  convention uses SSR/static interaction and mocked fetch contracts rather
  than a browser DOM runner, so backend authorization remains the security
  boundary.
- Rollback: remove the `/settings/access` route/navigation and deploy the
  previous frontend bundle. No database or API rollback is required.
- Next recommended step: AUTH-08 can migrate AI Operations/admin surfaces to
  the same durable permissions without reusing UI visibility as authorization.

## AUTH-08 review - durable RBAC for AI Operations

- Files changed: central permission helpers; AI Operations, AI metadata/batch, processing policy, AI governance, search governance/search and asset-details routes; permission-aware AI Operations/navigation UI; focused tests; security/operations documentation; roadmap and this review.
- Migrations added: none. AUTH-08 reuses users, memberships, roles, permissions, platform-admin assignments and existing append-only audit tables. Alembic has one head: 0028_central_authorization.
- Behavior introduced: AI Operations reads require ai_operations.read; run/force, retry/cancel, provider configuration, budget read/update and emergency stop use their dedicated permissions. Explicit tenant targets are validated against CurrentPrincipal.active_tenant_id, audit actors use the durable user_id, and platform-global runtime, index lifecycle, cost-rate and metrics controls require durable platform administration. Provider pause/resume is intentionally separate from ordinary provider configuration.
- Frontend behavior: AI Operations navigation is shown with ai_operations.read rather than tenant-admin role; signed-in permission failures show a safe 403 state; read-only users keep dashboards while mutation controls are hidden by their exact permissions. Backend authorization remains authoritative.
- Audit behavior: forced single analysis and shadow-policy mutation now append bounded actor/tenant audit records; existing policy, provider, budget, retry/cancel and search activation services retain their append-only audit paths.
- Tests and actual results:
  - cd apps/api && .venv/bin/python -m pytest -q tests/modules/ai_metadata/test_api.py::AssetAnalysisAdminApiTest::test_capabilities_response_is_public_and_tenant_scoped: 1 passed in 1.16s.
  - cd apps/api && .venv/bin/python -m pytest -q tests/modules/search/test_governance.py::SearchGovernanceTest::test_shadow_policy_route_uses_rbac_actor_and_appends_audit: 1 passed in 0.54s.
  - cd apps/api && .venv/bin/python -m pytest -q tests/modules/authorization tests/modules/ai_operations tests/modules/ai_metadata tests/modules/ai_governance tests/modules/processing_policy tests/modules/search tests/modules/asset_details --maxfail=1: 202 passed in 34.39s.
  - cd apps/client && npm test: 68 passed across 10 files in 1.09s.
  - cd apps/client && npm run typecheck: passed.
  - cd apps/client && npm run build: passed; Vite transformed 66 modules and produced the bundle in 0.79s.
  - frontend production bundle credential-name scan: passed.
  - apps/api/.venv/bin/python -m alembic heads: one head, 0028_central_authorization.
- Feature flags: no flag enabled. AUTH_PROCESSING_ADMIN_ALLOWLIST_COMPAT_ENABLED remains false in settings and both environment examples. PROCESSING_POLICY_ADMIN_IDS is no longer used by normal migrated route authorization.
- Known risks: frontend permission visibility depends on the safe identity endpoint and may briefly hide navigation while loading; direct API enforcement is unaffected. Routes outside the explicitly migrated AUTH-08 scope may still use compatibility authorization until their own migration.
- Rollback: deploy the previous application/UI revision. No database downgrade is required. Keep the compatibility flag disabled unless an explicitly approved emergency migration requires the deprecated adapter.
- Next recommended step: AUTH-09 bootstrap/backfill and final validation; do not infer administration from provider identity or Drive ownership.

## AUTH-09 review - migration tooling and final validation

- Files changed: identity-based migration operations, auth CLI commands,
  production compatibility validation, focused regression tests, local and VPS
  operator documentation, roadmap and this review.
- Migrations added: none. AUTH-09 reuses the AUTH-01 through AUTH-08 schema.
  Alembic has one head: `0028_central_authorization`.
- Behavior introduced:
  - `bootstrap-access` resolves an existing Google/Microsoft identity by
    provider subject, creates/selects one tenant, restores/creates active
    membership, seeds protected RBAC definitions and idempotently assigns
    `tenant_admin`.
  - `grant-platform-admin` is a separate explicit confirmed action.
  - `backfill-legacy-auth` scans OAuth connections in bounded resumable pages,
    creates subject-keyed users/identities without email linking, creates no
    admin privilege, fills nullable session user/tenant references and reports
    bounded non-secret unresolved records.
  - production configuration rejects both the legacy allowlist flag and
    non-empty `PROCESSING_POLICY_ADMIN_IDS`.
- Security: commands never accept or print OAuth credentials. Same-email
  Google and Microsoft identities remain distinct. Drive ownership, domains,
  scopes and provider account types never imply administration. Privilege
  mutations and backfill pages append bounded audit events.

Validation was run in the requested order:

1. `cd apps/api && .venv/bin/python -m unittest tests.modules.auth_persistence.test_identity -v`:
   7 passed in 0.063s.
2. `cd apps/api && .venv/bin/python -m unittest tests.modules.auth_persistence.test_tenant_membership tests.modules.auth_persistence.test_tenant_bootstrap -v`:
   8 passed in 0.075s.
3. `cd apps/api && .venv/bin/python -m unittest tests.modules.authorization.test_service tests.modules.authorization.test_seed_cli tests.operations.test_auth_migration -v`:
   13 passed in 0.479s.
4. `cd apps/api && .venv/bin/python -m unittest tests.modules.authorization.test_principal -v`:
   12 passed in 0.288s.
5. `cd apps/api && .venv/bin/python -m pytest -q tests/modules/auth_persistence/test_login.py tests/modules/auth_persistence/test_api.py -k google`:
   3 passed, 9 deselected in 0.45s.
6. The same OAuth modules with `-k microsoft`: 3 passed, 9 deselected in
   0.42s.
7. `cd apps/api && .venv/bin/python -m unittest tests.modules.authorization.test_admin_service tests.modules.authorization.test_admin_router -v`:
   11 passed in 0.469s.
8. `cd apps/api && .venv/bin/python -m pytest -q tests/modules/ai_operations tests/modules/processing_policy/test_auth.py --maxfail=1`:
   21 passed in 2.26s.
9. `cd apps/client && npm test -- app/access-management/AccessManagementPage.test.tsx`:
   12 passed in 0.612s.
10. AI Operations page/provider frontend authorization tests: 23 passed in
    0.639s.
11. AUTH migration upgrade/downgrade modules: 4 passed in 9.954s.
12. PostgreSQL 16.4 integration with an empty database upgraded to head:
    9 passed in 0.207s. A psycopg ResourceWarning about one test connection
    being garbage-collected open was emitted after success.
13. The first local API discovery run loaded developer `.env` values and
    failed with 1 failure/5 errors because encryption keys and insecure-cookie
    values contaminated isolated configuration fixtures. No code was changed
    to mask it. The clean-CI equivalent temporarily excluded that local file:
    `timeout 10m .venv/bin/python -m unittest discover -s tests -v`:
    final post-fix run passed 506 tests with 16 integration skips in 151.400s.
    A focused regression first exposed SQLite savepoint behavior that could
    escape a dry-run rollback; after the targeted dialect-safe transaction fix,
    the failing backfill test passed alone (1 in 0.041s) and its module passed
    (2 in 0.099s).
14. Durable pipeline against PostgreSQL 16.4 and Elasticsearch 8.15.3:
    7 passed in 2.606s; all providers were fakes.
15. `cd apps/client && npm run typecheck && npm run build`: passed; Vite
    transformed 66 modules and built in 0.622s.
16. `cd apps/client && npm test`: 68 passed across 10 files in 0.675s.
17. Elasticsearch 8.15.3 integration mapping/alias/query/cleanup fixture:
    1 passed in 0.362s.
18. Shell syntax, Python compileall, one-head assertion, fail-closed default
    settings, frontend credential-name scan and `git diff --check`: passed.

- CI parity: the local API environment provides Python 3.10.12; GitHub Actions
  remains pinned to Python 3.12 and Node 22. The exact CI discovery command,
  PostgreSQL, Elasticsearch, pipeline and frontend job components all passed
  locally without production provider credentials.
- Feature/configuration controls: self-signup and the deprecated compatibility
  adapter remain false by default. Production rejects the adapter and any
  legacy admin ID list. No ingestion, AI or Search v2 flag was enabled.
- Deprecation: production disablement is immediate; compatibility migration
  deadline is 2026-08-31. Remove the legacy ID setting after an empty unresolved
  report and two releases without compatibility authorization events.
- Rollback: deploy the previous application release without downgrading
  PostgreSQL; disable self-signup/compatibility, revoke incorrect durable
  assignments, preserve identity/membership/audit history, then rerun the
  idempotent command against the corrected identity and tenant.
- Known risk: local Python differs from CI Python; remote Actions status must be
  confirmed after pushing this commit. AUTH-09 must not be considered remotely
  green until that workflow completes.

## ADMIN-SETUP-SCRIPT review - safe first-administrator bootstrap

- Files changed: `scripts/setup-admin.sh`, its operator example, focused shell
  and AUTH-09 CLI tests, safe identity-listing/preflight/final-verification CLI
  helpers, roadmap and this review.
- Migrations added: none. Authentication models, RBAC rules and application
  authorization behavior are unchanged; Alembic remains at
  `0028_central_authorization`.
- Behavior introduced:
  - user `baonghia` defaults to local setup and user `desify` defaults to
    production; unknown users must select the environment explicitly;
  - local and VPS project/environment/virtualenv paths follow the documented
    defaults and support explicit overrides;
  - fail-closed preflight validates database reachability, exact Alembic head,
    persistent RBAC authentication and disabled production compatibility
    bypasses;
  - identity selection lists only provider, masked email, shortened subject and
    user status, while the authoritative provider subject remains internal;
  - tenant administration always runs a mandatory dry-run and explicit
    confirmation; durable platform administration is a separate optional grant
    with a second confirmation;
  - final verification requires active tenant membership, `tenant_admin`,
    `ai_operations.read` and `tenant_members.manage`, and reports the actual
    durable platform-admin state.
- Security: the script uses `set -Eeuo pipefail`, quotes shell variables,
  installs cleanup/error traps, never accepts or prints tokens/API keys, never
  infers privilege from email/domain, and never changes
  `PROCESSING_POLICY_ADMIN_IDS` or enables compatibility authorization.
- Tests and actual results:
  - first shell test run exposed one fake-runner pattern that confused
    `bootstrap-access` with `verify-bootstrap-access`; the pattern was
    narrowed without changing runtime code;
  - `cd apps/api && .venv/bin/python -m unittest tests.operations.test_auth_cli tests.operations.test_auth_migration tests.operations.test_setup_admin_script -v`:
    12 passed in 1.604s;
  - `bash -n scripts/setup-admin.sh`: passed;
  - Python `py_compile` for the changed CLI and tests: passed.
- Feature flags: none added or enabled. Production continues to reject the
  legacy processing-admin allowlist.
- Known risks: the operator-controlled environment file is sourced by the
  script, matching existing deployment conventions; its ownership and write
  permissions remain an operational security boundary. Identity listing is
  bounded to 500 records.
- Rollback: revert this isolated commit. No database downgrade or authorization
  data mutation is required; any administrator assignment already applied is
  durable and must be explicitly revoked through existing audited services if
  it was not intended.
## DEPLOY-COMMITTED-FRONTEND review

- Files changed: committed Vite build configuration and artifact, safe build
  marker and local release builder, non-root API/worker Dockerfiles, production
  Compose, native Nginx configuration, deploy/rollback/validation scripts,
  production env template, focused deployment tests and operator documentation.
- Migrations added: none. Production schema changes remain explicit one-shot
  Alembic commands and API startup does not auto-migrate.
- Behavior introduced:
  - local user `baonghia` can deterministically test, typecheck, build, scan,
    commit and optionally push `apps/client/dist`;
  - production user `desify` deploys the committed bundle without Node.js;
  - native PostgreSQL is reached from containers through
    `host.docker.internal`, while Compose contains only API, worker and
    Elasticsearch plus an opt-in migration service;
  - backend readiness is required before the frontend symlink is switched;
    frontend releases are atomic and bounded, and rollback never downgrades the
    database or removes PostgreSQL/Elasticsearch data.
- Tests and actual results:
  - `npm ci --no-audit --no-fund && npm test && npm run typecheck && npm run build`:
    68 frontend tests passed; typecheck passed; Vite transformed 66 modules and
    wrote the production bundle and safe marker;
  - `python -m unittest deploy.tests.test_committed_frontend_deployment deploy.tests.test_vps_deployment -v`:
    19 focused deployment/environment tests passed in 0.365s;
  - Docker Compose v2.33.1 production config validation: passed;
  - API and worker Docker image builds using pinned Python 3.12.8 slim:
    passed. The local Docker installation emitted only a legacy-builder/buildx
    availability warning;
  - Bash syntax for all new scripts and `git diff --check`: passed;
  - ShellCheck and native Nginx were unavailable locally; equivalent shell
    syntax and focused static Nginx proxy/SPA/cache tests passed.
- Feature flags: no application feature flag was added or enabled. All existing
  ingestion, AI and Search v2 defaults remain unchanged.
- Security: no frontend source map or secret-like value is committed; API and
  Elasticsearch publish only to loopback; worker is unexposed; production env
  contains placeholders only and legacy/local authorization bypasses remain
  disabled.
- Known risks: native PostgreSQL connectivity, real TLS certificates and
  `nginx -t` require the VPS environment and were intentionally not accessed.
  The fixed Docker bridge subnet must not conflict with an existing VPS network.
- Rollback: run `scripts/rollback-vps.sh --commit PREVIOUS_COMMIT`. It restores
  matching backend/frontend code after health checks, preserves data, and warns
  that schema compatibility must be reviewed because Alembic is not downgraded.

## ADMIN-SETUP local environment fallback fix

- Root cause: local configuration already lives at `apps/api/.env`, while the
  setup wrapper only searched for root `.env.local` and root `.env`.
- Behavior introduced: local automatic resolution now checks root
  `.env.local`, root `.env`, then `apps/api/.env`; explicit `--env-file`
  and all production behavior remain unchanged.
- Security: no environment value is printed or copied, and a missing file still
  fails before database access with the searched locations listed.
- Tests: `cd apps/api && .venv/bin/python -m unittest
  tests.operations.test_setup_admin_script -v`: 9 passed in 1.461s.
  `bash -n scripts/setup-admin.sh`: passed.
- Migration/rollback: no migration or authorization change. Revert this commit
  to restore the previous root-only local lookup.

## Local Google OAuth first-login fix

- Root cause: OAuth token exchange succeeded, but local application admission
  remained fail-closed because both local signup flags were false.
- Local-only action: the ignored apps/api/.env now enables the two development
  settings. Production defaults remain false and production still rejects this bootstrap.
- Behavior: callback admission failures now display specific safe messages;
  .env.example documents the explicit local first-login sequence.
- Tests: 12 backend auth tests and 2 focused frontend tests passed; frontend
  typecheck and production build passed.
- Migrations: none. No committed feature-flag default was enabled.
- Operational step: restart make api, then sign in again.
- Rollback: set both local flags false and revert this UI/message change.

## PROD-DOCKER-01 review

- Files changed: one consolidated backend Dockerfile, production Compose,
  production resource-limit template, deployment migration invocation and
  focused deployment tests. The duplicate API/worker Dockerfiles were removed.
- Migrations added: none. The one-shot `migrate` service runs the existing
  Alembic head and exits; API startup does not run migrations.
- Behavior introduced:
  - API, worker and migrate use the same commit-tagged immutable image;
  - Python is pinned to 3.12.8 slim Bookworm and runtime processes use UID/GID
    10001 with a read-only filesystem, dropped capabilities and SIGTERM/init
    forwarding;
  - native PostgreSQL remains reachable only through
    `host.docker.internal`, while backend Elasticsearch uses
    `http://elasticsearch:9200`;
  - API and Elasticsearch publish only to loopback; PostgreSQL, Nginx and the
    committed frontend remain native/outside Compose;
  - CPU and memory bounds are explicit environment-backed values so operators
    can tune measured VPS limits without editing Compose.
- Tests and actual results:
  - focused deployment tests: 14 passed in 0.056s;
  - Docker Compose configuration rendered successfully with exactly
    `api`, `worker`, `migrate` and `elasticsearch`;
  - the backend image built successfully from the pinned base;
  - container UID/GID verification, API import, worker import and Alembic
    `0028_central_authorization (head)` checks passed;
  - image runtime-context and history scans found no frontend, local database,
    test tree, environment file or secret-bearing build instruction;
  - deployment shell syntax and `git diff --check` passed.
- Feature flags: none added or enabled. AI, ingestion and Search v2 production
  defaults remain unchanged.
- Known risks: the resource defaults are starting bounds and must be measured
  against the real VPS workload. The image build downloads pinned Python
  dependencies unless the Docker cache is warm.
- Rollback: revert this isolated commit and rebuild the prior backend images.
  Do not downgrade PostgreSQL; data and the Elasticsearch volume are unchanged.
- Next recommended step: validate the image against the protected VPS
  environment and native PostgreSQL during the normal deployment preflight;
  this step intentionally performs no deployment.


## PROD-FE-02 committed frontend release

- Files changed: committed frontend release metadata and artifacts, deterministic
  build-info generation, release scanning and focused deployment tests, CI
  parity validation, Nginx build-info cache handling and operator documentation.
- Migrations added: none. Backend runtime and domain behavior are unchanged.
- Behavior introduced:
  - `apps/client/dist` remains the only tracked distribution directory and is
    normalized to LF for byte-for-byte CI comparison; source maps remain ignored;
  - production API calls remain relative `/api` URLs;
  - the existing non-root release script runs lockfile-based `npm ci`, frontend
    tests, typecheck, production build, artifact verification, safe
    `build-info.json` generation, secret/local-URL scanning and size reporting;
  - commit and push remain explicit options, and no push occurs without
    `--push`;
  - CI rebuilds with the committed build commit/timestamp and fails if the
    regenerated distribution differs or contains untracked files.
- Tests and actual results:
  - `./scripts/build-frontend-release.sh --allow-dirty`: 70 frontend tests
    passed across 11 files; typecheck passed; Vite transformed 66 modules;
    artifact verification and security scan passed;
  - `apps/api/.venv/bin/python -m unittest deploy.tests.test_committed_frontend_deployment deploy.tests.test_vps_deployment -v`:
    20 focused tests passed;
  - deterministic rebuild SHA-256 comparison: passed;
  - Bash syntax, CI YAML parsing and `git diff --check`: passed.
- Feature flags: none added or enabled.
- Security: the committed release is rejected if it contains localhost,
  loopback, database URLs, Gemini/OpenAI keys, Google/Microsoft secrets, private
  keys, OAuth/access/refresh tokens or source maps. `build-info.json` contains
  only commit, UTC timestamp and frontend version.
- Known risks: byte-for-byte output depends on the pinned lockfile and CI Node
  runtime; CI is the authoritative parity check.
- Rollback: revert this isolated commit and restore the previous committed
  distribution/build marker. No database rollback is involved.
- Next recommended step: let the frontend CI job rebuild and verify the committed
  artifacts before deployment.


## PROD-VPS-03 hybrid VPS deployment

- Files changed: hardened native Nginx site, shared production validation
  helpers, Docker-backed deploy/rollback/validation scripts, focused deployment
  tests and the VPS production runbook.
- Migrations added: none. The deployment runs only the existing forward
  `alembic upgrade head` migration service.
- Behavior introduced:
  - Nginx serves the committed `apps/client/dist` release through the atomic
    `/var/www/creative-asset-manager/current` symlink, supports SPA deep links,
    proxies API/health endpoints only to loopback and applies URI-specific cache
    policy without dropping inherited security headers;
  - deployment refuses root and unauthorized users, accepts only an explicit
    user override, updates Git by fast-forward or an explicit commit, validates
    the production environment without printing values, builds the commit-tagged
    backend image, validates native PostgreSQL, migrates, starts services and
    requires live/ready/version-matched API and worker liveness before switching
    the frontend;
  - public smoke tests cover the home route, AI Operations, Access Management
    and health/version endpoints; five frontend releases are retained;
  - rollback starts the backend image matching the retained frontend commit,
    verifies health/version before an atomic switch, restores the prior symlink
    on smoke-test failure and never downgrades PostgreSQL.
- Tests and actual results:
  - `python -m unittest deploy.tests.test_prod_vps_03 deploy.tests.test_committed_frontend_deployment deploy.tests.test_vps_deployment -v`:
    25 focused tests passed;
  - Bash syntax for all deployment scripts: passed;
  - `validate-production.sh --config-only` with an explicit local user override and a mode-0600 non-secret environment: passed;
  - Docker Compose production configuration: passed with the production env
    path explicitly overridden to the non-secret template;
  - Nginx 1.27.5 syntax validation with a temporary certificate and committed
    frontend mount: passed;
  - `git diff --check`: passed.
- Feature flags: none added or enabled. Existing ingestion, AI and Search v2
  defaults remain unchanged.
- Security: client-supplied forwarded address/protocol values are replaced by
  Nginx-derived values; dotfiles and environment/key artifacts are denied;
  security headers, bounded proxy timeouts and no-cache entry documents are
  configured. Scripts never echo the production environment.
- Known risks: real TLS paths, sudo policy, native PostgreSQL `pg_hba.conf`,
  firewall rules and public DNS can only be verified on the VPS. Older backend
  releases must remain compatible with the current forward-only schema.
- Rollback: run `sudo -u desify ./scripts/rollback-vps.sh --commit COMMIT`.
  This changes application/frontend versions while preserving PostgreSQL and
  Elasticsearch data; it never invokes Alembic downgrade.
- Next recommended step: run `validate-production.sh --preflight` on the VPS
  during a reviewed maintenance window before the first deployment.


## PROD-GATE-04 production release gate

- CI regression investigated first: GitHub Actions workflow run #150, job
  `API, worker and provider unit tests`, failed in
  `WorkerRuntimeTest.test_heartbeat_extends_the_lease`. The assertion compared
  a lease timestamp observed inside the handler with wall-clock time captured
  only after `run_once()` returned; the 41 ms teardown delay made the timing
  assertion flaky. Migration 0024 and provider configuration defaults were not
  involved. The regression test now compares the lease with the timestamp
  captured at the same observation point.
- Files changed: production release-gate workflow, fail-closed gate runner,
  release checklist, focused gate/regression tests, compatible Nginx HTTP/2
  syntax, and roadmap/review documentation.
- Migrations added: none. Domain and application runtime behavior are unchanged.
- Behavior introduced:
  - the release gate is downstream of every existing frontend, API/worker,
    PostgreSQL, Elasticsearch and durable-pipeline CI group and fails when any
    prerequisite is not successful;
  - one immutable non-root backend image is built and validated; production
    Compose topology, native-PostgreSQL connectivity, migration service,
    Alembic head, persistent auth/RBAC schema, fail-closed configuration,
    API health/version, worker SIGTERM/restart and Nginx syntax are checked;
  - committed frontend artifacts are verified and scanned without echoing a
    rejected secret-like match; image-history scanning is quiet;
  - the gate uses generated test-only values and never requires production
    credentials or live Google, Microsoft, Gemini or OpenAI calls.
- Tests and actual results:
  - failing test alone: `cd apps/api && .venv/bin/python -m unittest tests.modules.processing.test_runtime.WorkerRuntimeTest.test_heartbeat_extends_the_lease -v`: 1 passed in 1.482 s;
  - containing module: `cd apps/api && .venv/bin/python -m unittest tests.modules.processing.test_runtime -v`: 16 passed in 13.400 s;
  - exact clean Python 3.12 CI discovery command: `python -m unittest discover -s tests -v`: 516 tests passed, 16 skipped, in 166.621 s;
  - focused gate plus regression: `cd apps/api && .venv/bin/python -m unittest tests.test_production_release_gate tests.modules.processing.test_runtime.WorkerRuntimeTest.test_heartbeat_extends_the_lease -v`: 4 passed in 1.483 s;
  - Actionlint 1.7.7 workflow syntax: passed;
  - ShellCheck 0.10.0 (with the known dynamic-source SC1091 excluded) and Bash syntax: passed;
  - Nginx 1.24-alpine syntax with a temporary certificate and committed dist: passed;
  - positive production configuration validation: passed; loopback PostgreSQL negative case was rejected as required;
  - `git diff --check`: passed.
- Feature flags: none enabled. Pipeline, ingestion, AI and Search v2 remain
  false in the gate environment; the global AI emergency stop remains active.
- Security: production SQLite, loopback container database URLs, development
  personal tenants and legacy processing-admin compatibility are rejected.
  API keys, OAuth credentials and signed URLs are not included in artifacts.
- Known risk/status: the local host has legacy Docker Compose 2.0.1, which
  cannot parse the current production Compose schema/default resource values.
  The complete container gate therefore remains pending on the current GitHub
  runner. PROD-GATE-04 and production readiness stay unchecked until the new
  commit's remote `Production release gate` is green.
- Rollback: revert this isolated commit. No database downgrade is required or
  performed. Application rollback remains forward-schema compatible and never
  downgrades PostgreSQL automatically.
- Release procedure: follow
  `docs/operations/PRODUCTION_RELEASE_CHECKLIST.md`; deploy only the exact SHA
  with a green, non-skipped gate.

## Secure OAuth JIT provisioning

- Files changed: shared application-login/identity services, auth settings,
  focused auth and PostgreSQL concurrency tests, environment examples, security
  and operator documentation.
- Migrations added: none. Existing provider-subject, tenant membership and
  membership-role uniqueness constraints remain the final concurrency guards.
- Behavior introduced:
  - approved Google and Microsoft first logins atomically create one
    application user/identity, active default-tenant membership, configured
    least-privilege role and bounded audit records;
  - `AUTH_SELF_SIGNUP_DEFAULT_ROLE` defaults to `viewer`; missing/inactive
    roles fail closed, and `tenant_admin`/`platform_admin` are rejected;
  - repeated and concurrent provider-subject logins reuse the existing user,
    membership and role assignment without duplicate provisioning audits;
  - admission-domain policy is shared by Google and Microsoft.
- Tests and actual results:
  - `python -m unittest discover -s tests/modules/auth_persistence -v`:
    46 passed in 0.758 s;
  - `python -m unittest discover -s tests/modules/authorization -v`:
    34 passed in 1.313 s;
  - PostgreSQL concurrent-login test: discovered locally but skipped because
    `INTEGRATION_DATABASE_URL` is not configured; CI executes it with PostgreSQL;
  - full `python -m unittest discover -s tests -v`: 522 tests ran in
    161.654 s, with 17 integration skips and 7 pre-existing environment-leak
    failures in auth/HTTP configuration tests. JIT/auth tests passed.
- Feature flags: self-signup remains false by default; no administrator or
  platform privilege is enabled.
- Known risk: the target tenant must exist, be active and have the configured
  role seeded before production self-signup is enabled.
- Rollback: revert this isolated change and remove
  `AUTH_SELF_SIGNUP_DEFAULT_ROLE` from deployment configuration. No database
  downgrade is required; existing users, memberships, roles and audit history
  remain authoritative.


## Search V3 lifecycle and retrieval (2026-07-26)

- Added a default-disabled `SEARCH_V3_ENABLED` flag and versioned Elasticsearch v3 aliases/mapping for visible text and type-ahead fields.
- Completed AI analysis now enqueues the durable projection job before indexing; direct reindex/rebuild actions retain direct analysis identity.
- Worker bootstrap configures the Elasticsearch index provider when Elasticsearch is configured.
- Search query clauses add visible-text phrase priority, prefix/type-ahead and fuzzy matching while retaining mandatory tenant filtering.
- Verified: focused backend search/projection/bootstrap tests (28), frontend typecheck, frontend tests (77), and production frontend build.

## Search V3 coverage in AI Operations

- Added a tenant-scoped, database-only coverage summary to AI Operations. It reports completed, current-projection, database-indexed, missing/stale, backlog, failed and latest Elasticsearch-verification discrepancy counts without scanning Elasticsearch on dashboard refresh.
- `POST /api/v1/admin/ai-operations/coverage/audit` requires `search.rebuild`, records a bounded audit event and only verifies Elasticsearch when explicitly requested.
- `POST /api/v1/admin/ai-operations/coverage/repair` requires `search.rebuild` plus explicit confirmation; it reuses the existing idempotent repair service, creates only projection/index jobs, and never calls AI.
- The Overview now includes an accessible Search Coverage card with audited timestamp, discrepancy warning, queued/running repair progress and a minimum 10-second repair-refresh interval.
- Tests: backend coverage/API focused suite 23 passed; frontend AI Operations page tests 18 passed; TypeScript typecheck and production build passed.
- No migration, feature-flag, AI/provider, or repair-rule change was made.


## Search V3 completed metadata retrieval (2026-07-27)

- Fixed the Search V3 document schema mismatch that prevented worker indexing: source ID, visible text and type-ahead text are now persisted in the Elasticsearch document.
- The shared document builder now safely traverses dynamic metadata, preserves short visible-text tokens such as `BSN` and `RN`, and creates normalized `search_text`/type-ahead values without mutating the original AI metadata.
- Both worker indexing and maintenance reindexing use the shared builder. A one-asset bulk upsert requests Elasticsearch `refresh=wait_for`, so a completed single-asset index is searchable before the job returns.
- Existing durable handoff and retry behavior remains: completed analysis queues projection build, projection queues index, and failed index jobs can be retried without rerunning AI. Existing `search:repair-coverage` remains the tenant-scoped backfill command.
- Tests: `python -m unittest tests.modules.search.test_index_types tests.infrastructure.search.test_elasticsearch_v2 tests.modules.ai_metadata.test_projection tests.modules.search.test_operations_service tests.modules.search.test_active_analysis_service tests.modules.pipeline.test_state_and_repository` — 33 passed. `python -m unittest tests.integration.test_elasticsearch` — 2 skipped because Elasticsearch is not configured locally. `python -m unittest tests.integration.test_pipeline_e2e` — 1 passed, 6 skipped because integration services are not configured locally.
- No migration or feature-flag change. Rollback: revert this isolated commit; Elasticsearch documents can be rebuilt with `python -m app.operations.search_cli search:repair-coverage --tenant-id <tenant-id> --apply --repair-projections --repair-indexes --verify-elasticsearch`.

- Additional validation: frontend `npm test` — 79 passed; `npm run typecheck` and `npm run build` passed. Full backend discovery ran 612 tests in 179.252 s but remains red on 5 failures and 4 errors outside this change (ambient development/production config and pre-existing AI batch/status expectations); all Search V3-focused tests passed.

## Backend unittest environment isolation (2026-07-27)

- Added a test-only bootstrap that is activated only while `unittest` is the
  executing command. It clears application configuration inherited from the
  shell, repository dotenv files and deployment environments, then forces
  `APP_ENV=test`, `ENVIRONMENT=test` and `TESTING=true` before application
  settings or `app.main` are imported.
- `load_development_environment()` now refuses dotenv loading when `TESTING`
  is true. Normal development and production loading behavior is unchanged.
  The bootstrap resets cached settings and the application-specific environment
  before and after each `unittest.TestCase`.
- Focused verification: `python -m unittest discover -s tests -p
  test_environment.py -v` — 5 passed; `python -m unittest discover -s tests
  -p test_http_config.py -v` — 4 passed. The previous production HTTP errors
  caused by leaked `DEVELOPMENT_PERSONAL_TENANT_ENABLED` are fixed.
- Full verification: `python -m unittest discover -s tests -v` — 614 tests
  ran in 183.974 s; 18 integration tests skipped cleanly because
  `INTEGRATION_DATABASE_URL` and/or `ELASTICSEARCH_URL` were not explicitly
  configured. No real provider credentials or endpoints were used.
- Remaining legitimate regressions, unrelated to environment leakage:
  - `modules.ai_batch.test_service.AiBatchServiceTest.test_submit_poll_out_of_order_partial_import_and_usage_idempotency`: expected two index jobs, received zero.
  - `modules.assets.test_processing_status.AssetProcessingStatusTest.test_status_projection_covers_lifecycle_and_precedence`: expected `metadata_ready`, received `search_pending`.
  These preserve the current full-suite red state and require separate
  pipeline/status behavior fixes; this change does not hide or skip them.
- No migration or feature flag changes. Rollback: revert the isolated test
  bootstrap commit.

## File activity and dashboard control UX (2026-07-27)

- The file inspector now renders a readable processing timeline: source import,
  managed storage, AI analysis, search-projection and search-index events each
  have a plain-language outcome, category and state indicator. Failed jobs show
  a safe human-readable error and point operators to the retry action.
- AI Operations now groups Auto-refresh, update status and the back-to-assets
  action into one consistent, responsive header control area.
- Tests: `npm test` — 80 passed; `npm run typecheck` passed; `npm run build`
  passed. No API, authorization or background-processing behavior changed.

## AI Operations dashboard response mapping regression (2026-07-27)

- Fixed the frontend dashboard response mapping: summary, today, month, daily, provider, failure, job and usage responses now remain aligned with their request order. The old one-offset mapping assigned the daily response to month, causing a runtime error when the Overview read estimated_cost_micros.
- Overview cost cards now also safely tolerate an incomplete cost object while a partial dashboard response is loading.
- Regression coverage verifies all nine dashboard responses map to the correct fields.
- Tests: focused AI Operations test (20 passed); full frontend suite (81 passed); npm run typecheck and production build passed.
- No backend API, migration, feature flag or authorization behavior changed. Rollback: revert this isolated frontend commit.

## CI API suite regression alignment (2026-07-27)

- Investigated GitHub Actions run 30233350349. Only API, worker and provider unit tests failed; the Production release gate correctly stopped because it depends on that job.
- Updated stale assertions to match the durable Search V3 handoff: batch metadata completion queues search_projection_build jobs, and assets remain search_pending until the index stage completes. This preserves the ordered projection-before-index contract and does not alter runtime behavior.
- Regression tests: each former failure passed independently; the two affected modules passed (10 tests); exact CI command python -m unittest discover -s tests -v passed: 614 tests, 18 expected integration skips, 173.830 seconds.
- No migration, feature flag, provider behavior, or deployment file changed. Rollback: revert this isolated test-alignment commit.


## Worker Elasticsearch event-loop lifecycle (2026-07-27)

- Fixed sequential asset_index failures caused by asyncio.run() creating and closing a new loop for each job while reusing one Elasticsearch HTTP client.
- WorkerRuntime now owns one persistent async executor for its lifetime; AssetIndexJobHandler dispatches bulk upserts through it. ElasticsearchV2Index constructs its HTTP client lazily in that loop and closes it during worker shutdown before the loop ends.
- Retry behavior is unchanged: failed index jobs still retry only indexing and do not re-run AI analysis or mutate historical job failures.
- Tests: python -m unittest tests.modules.processing.test_runtime tests.infrastructure.search.test_elasticsearch_v2 -v: 29 passed. python -m unittest discover -s tests/modules/pipeline -p test_*.py -v: 14 passed.
- No migration or feature-flag change. Rollback: revert this isolated commit, then restart workers; existing failed index jobs remain historical and can be repaired by enqueuing new index jobs through the existing coverage repair command.


## AI Operations filter toolbar UX (2026-07-27)

- Refined the filter toolbar so Date range, Provider, Model, Mode, Metadata profile and Status stay on one balanced row on wide screens.
- The layout now moves deterministically to three, two and one column breakpoints as space narrows; the export menu stays visually associated with the filters.
- Tests: focused AI Operations page test: 20 passed. Frontend typecheck and production build passed.
- No backend, API, migration, feature-flag or authorization behavior changed. Rollback: revert this isolated UI commit.


## Search V3 failed index-job repair retry (2026-07-27)

- Coverage classification now uses the latest relevant asset_index job for the tenant, analysis and current projection version; older failed jobs no longer override newer completed work.
- A terminal failed index job remains immutable for audit. Repair queues one new asset_index job using coverage:asset_index:retry:<failed_job_id>:<analysis_id>:<projection_version>:<projection_hash>.
- Pending, processing and retrying equivalent work remains deduplicated. A completed coverage retry is not re-enqueued unless a later retry itself reaches terminal failure. Repair continues to index only: it neither re-runs AI nor rebuilds a healthy projection.
- Tests: python -m unittest tests.modules.search.test_coverage_audit -v: 19 passed; python -m unittest tests.modules.processing.test_repository tests.modules.processing.test_runtime tests.modules.processing.test_worker tests.modules.pipeline.test_state_and_repository tests.modules.pipeline.test_stages tests.infrastructure.search.test_elasticsearch_v2 -v: 51 passed; python -m unittest tests.integration.test_elasticsearch -v: 2 skipped because Elasticsearch is not configured locally.
- No migration or feature-flag change. Rollback: revert this isolated commit; historical failed jobs remain intact and no existing job is mutated.


## Automatic pipeline recovery and download repair (2026-07-27)

- Google login source-sync jobs now retain the intended full-reconciliation decision in their payload. The source-sync handler no longer treats a manual/queued sync as disabled merely because login auto-scan is off.
- Source sync, source download and managed-storage async stages use the worker lifetime async executor when available. Source-sync opens its database session inside that executor, preventing cross-thread SQLAlchemy session reuse and per-job event-loop shutdown.
- A missing download or storage stage now records a retryable pipeline failure instead of terminally exhausting every source download. Normal worker bootstrap still registers the real download stage and logs pipeline_download_stage_configured.
- Auto-analysis after download/storage now depends on the AI feature flags rather than managed storage being enabled, so direct source downloads can continue into analysis and search indexing. Index job payloads retain the projection version for deterministic coverage/repair selection.
- Added python -m app.operations.processing_cli pipeline:repair-downloads --tenant-id <tenant> --apply --yes. It walks latest terminal source_asset_download failures deterministically, preserves historical rows and creates one fresh job keyed by the failed job ID. Oversized and unsupported content remain skipped by default.
- Focused tests: download repair/source sync/pipeline/worker suite: 46 passed, 6 expected PostgreSQL/Elasticsearch integration skips. A complete backend discovery run was started but did not produce output within the bounded validation window, so it is intentionally not recorded as a passing gate.
- No migration or feature-flag default changed. Rollback: revert this isolated commit; fresh repair jobs can be allowed to finish or cancelled without changing their historical failed predecessors.

## AI Operations header action layout (2026-07-27)

- Reworked the header action group: Auto-refresh, Last updated and Back to assets now have dedicated non-shrinking areas.
- The timestamp remains readable on desktop, reflows at tablet widths and stacks cleanly on narrow screens.
- Tests: npm test -- --run app/ai-operations/AiOperationsPage.test.tsx (20 passed); npm run typecheck; npm run build.

## AI Operations processing pagination (2026-07-27)

- Moved processing pagination to the table heading, alongside the job title. It now supports 25, 50 or 100 items per page and compact numeric page navigation with ellipses.
- The selected page size is persisted in the AI Operations URL as page_size; changing a filter or page size resets safely to page one.
- Tests: npm test (81 passed); npm run typecheck; npm run build.

## AI Operations cost and usage pagination (2026-07-27)

- Added independent numeric pagination and 25/50/100 page-size selection to the AI cost and usage table.
- Its URL state uses usage_page and usage_page_size so it does not conflict with processing-job pagination. Filter changes reset both tables to page one.
- Tests: npm test (81 passed); npm run typecheck; npm run build.

## AI Operations overview clarity (2026-07-27)

- Added a dedicated quota notice with the number of waiting analyses, a clear automatic-retry explanation, and the next retry timestamp.
- KPI cards now have concise operational context and state-specific hierarchy; chart labels use readable dates and provider/mode names. Empty charts explain the next action.
- Tests: npm test (82 passed); npm run typecheck; npm run build.
## AI Operations chart layout (2026-07-27)

- Reworked the five Overview charts into a compact responsive 3+2 grid. The latency chart no longer expands across the entire viewport.
- Added period/peak context, subtle gridlines, clearer legends, fixed-height chart canvases, and model-aware provider volume labels.
- Tests: focused chart/dashboard tests (24 passed); npm run typecheck; npm run build.
## AI Operations canonical job-status aggregation (2026-07-27)

- Summary cards now aggregate the latest relevant processing job per tenant, job type and entity. Processing is counted as Running; legacy claimed and running values remain readable.
- Immediately runnable pending jobs are Queued. Future Gemini quota deferrals are kept separate as Waiting for quota, and an older failed repair job no longer inflates current failure counts after a replacement job completes.
- Tests: API aggregation and cancellation tests (11 passed); focused dashboard test (21 passed); npm run typecheck; npm run build.


## Search duration indicator (2026-07-27)

- The explorer now measures the completed modern search request in the browser and shows a compact Vietnamese duration line directly below the search bar.
- The indicator clears while a new query is pending, and remains hidden without a query or result.
- Tests: App search-duration unit test (6 passed); npm run typecheck; npm run build.


## Pipeline Operations overview (2026-07-27)

- Added one tenant-scoped pipeline snapshot endpoint at GET /api/v1/admin/ai-operations/pipeline. It uses current durable processing job rows per stage and logical entity, so a superseded failed job is not counted as an unresolved failure.
- The Processing Operations page now has a Pipeline overview tab with the Google Drive scan summary, six-stage flow, stage cards, active job panel, queue-by-stage table, unresolved failure groups, and recent asset progress. Existing AI analysis metrics remain in the separate AI analysis tab.
- No migration: all displayed data is derived from existing processing_jobs, source_sync_runs, source_assets, and asset_pipelines tables.
- Tests: focused backend AI Operations API suite (11 passed); frontend suite (84 passed); npm run typecheck; npm run build. Full backend unittest discovery was attempted with a 120-second bound and timed out; it was not treated as a pass. PostgreSQL and Elasticsearch integration tests also skip unless their explicit services are configured.

## Pipeline endpoint rolling-deployment compatibility (2026-07-27)

- A 404 from the optional Pipeline Overview endpoint no longer marks the existing AI Operations dashboard as failed during a rolling deployment. The Pipeline tab explains that the API must be updated and restarted.
- Tests: focused AI Operations frontend tests (23 passed); npm run typecheck; npm run build.

## Pipeline Operations pagination (2026-07-27)

- Recent asset progress now uses tenant-scoped server pagination with page-number navigation and 25/50/100 item selection. The current page remains in the URL query state.
- Tests: focused backend AI Operations API suite (11 passed); focused frontend dashboard suite (23 passed); npm run typecheck; npm run build.

## Pipeline response compatibility (2026-07-27)

- The frontend now normalizes the legacy array-shaped recent_assets response and the paginated response, preventing runtime errors during rolling API/frontend deployments.
- Tests: focused AI Operations frontend suite (24 passed); npm run typecheck; npm run build.

## AI Operations live queue counts (2026-07-27)

- Running and Queued now represent the tenant's current AI job state, independent of the selected historical date range.
- Completed, failed, costs, and daily metrics remain bounded by the selected date range.
- Tests: apps/api/.venv/bin/python -m unittest tests.modules.ai_operations.test_api -v (11 passed).

## AI Operations job asset links (2026-07-27)

- The jobs API now resolves an internal asset ID for asset-analysis jobs in the tenant scope, so completed jobs retain a View action even when the usage page does not contain the matching record.
- Tests: API job tests (11 passed); focused AI Operations UI tests (24 passed); frontend typecheck and production build passed.

- Pipeline Overview logical-state reporting: replaced raw processing-job aggregation with canonical active source-asset state; added skipped/actionable classification, source decommission exclusion, attempt diagnostics, and pipeline:validate-overview. Focused API and frontend tests passed.

## Search loading feedback (2026-07-28)

- Enlarged the Search guide trigger and replaced the ambiguous magnifier pulse with a clear animated search-input border, visible “Đang tìm kiếm…” status, and an accessible busy state.
- Tests: focused frontend tests (11 passed); npm run typecheck; npm run build.

## Gemini RPD quota reset alignment (2026-07-28)

- Gemini 429 quota identifiers such as `GenerateRequestsPerDayPerProjectPerModel-FreeTier` are now classified as RPD exhaustion rather than a short RPM cooldown. The affected model is durably blocked until the next America/Los_Angeles quota-day reset (or a later provider `Retry-After` value), so a restarted worker cannot keep issuing 429 requests for it.
- Added the safe `gemini_model_daily_quota_deferred` log event with model, reason, retry timestamp and `provider_call_started=false`.
- Regression coverage verifies Google quota-ID recognition, a durable database block across a provider/runtime restart, no second provider call, and the persisted Pacific-reset retry time.
- Tests: `apps/api/.venv/bin/python -m unittest tests.providers.test_gemini_ai tests.modules.ai_governance.test_gemini_quota tests.providers.test_ai_factory tests.test_config -v` — 64 passed.

## Search cleared-query loading reset (2026-07-28)

- Clearing the search query now immediately resets the modern search loading state and prevents a stale aborted request from rendering “Đang tìm kiếm…”, indexing progress, or the animated input border.
- Tests: `npm test -- --run app/App.test.ts app/hooks/useDriveExplorer.test.ts` — 12 passed; `npm run typecheck`; `npm run build`.


## Search-result thumbnail lazy loading (2026-07-28)

- Explorer search results now attach thumbnail URLs only after their cards reach the viewport (with a 480px prefetch margin), reducing concurrent Google Drive media requests for large result sets.
- Cards retain their layout and show an accessible shimmer placeholder until each image has decoded; failed thumbnails retain the existing safe file-type fallback.
- Tests: npm test -- --run app/components/AssetGrid.test.ts — 2 passed; npm test — 93 passed; npm run typecheck; npm run build.


## Search-result grid skeleton (2026-07-28)

- While the modern search request is pending, the explorer now renders a bounded 18-card skeleton grid instead of stale or empty cards. Individual visible thumbnails continue to use viewport lazy loading and their own shimmer until decoded.
- Tests: npm test -- --run app/components/AssetGrid.test.ts app/App.test.ts — 13 passed; npm run typecheck; npm run build.

## Pipeline Overview compact layout (2026-07-28)

- Grouped the five actionable overview metrics into one responsive row on desktop and moved scan/current-worker context into a single paired row.
- Removed the duplicated skipped/excluded summary card; permanent exclusions remain in the detailed diagnostic section. Scan items/jobs are summarized once, while empty worker item names no longer display the placeholder “Pipeline item”.
- Tests: focused PipelineOverview test (25 passed); full frontend suite (94 passed); npm run typecheck; npm run build.


## Viewer folder scope implementation

Added tenant-scoped viewer_folder_scopes with migration 0032, server-side
enforcement across Explorer and Search V3, and Access Management folder
selection for viewer memberships. Focused tests:
.venv/bin/python -m unittest tests.modules.authorization.test_folder_scope -v
(4 passed). Frontend typecheck:
npm run typecheck -- --pretty false (passed).


## Public Review Phase 2 review

- Extracted the tenant-local folder hierarchy resolver from Viewer scope code and retained the existing Viewer-facing service/API as a delegating compatibility layer.
- Added SharePrincipal and PublicShareScopeService; every session and share is revalidated server-side for active, revoked, and expired state.
- Share access is tenant-scoped and limited to explicitly selected provider-folder roots and their synchronized descendants. Unknown hierarchy, sibling folders, unselected sources, provider-ID masquerading, cross-tenant pairs, and alternate source pairs are denied without disclosing why.
- No browser-facing public route, frontend, migration, provider call, feature flag, deployment, or production migration was added.
- Focused Phase 1/2 authorization, legacy Viewer scope, and API smoke suite: 41 passed; Alembic remains one head (0080_public_review_phase_1).
- Rollback: revert the Phase 2 commit. It has no schema or deployed-state change.


## Public Review Phase 3 review

- Added authenticated `/api/v1/public-review/shares` management routes guarded by `CurrentPrincipal` and `public_review.manage`; no public/session-exchange route or frontend was introduced.
- Create and rotate return a configured-base fragment URL once. PostgreSQL stores only SHA-256 secret digests; ordinary list/get payloads and bounded audit events exclude both raw secrets and digests.
- Scope changes require active-tenant sources and a source-local registered folder identity; duplicate scopes and foreign tenant sources are denied. Rotate/revoke invalidate active share sessions; revoke retains durable records and is idempotent.
- No migration or dependency was added. Focused Phase 1–3, authorization, folder-scope and app-smoke suite: 46 passed; Alembic remains one head (`0080_public_review_phase_1`).
- Rollback: revert the Phase 3 commit; no schema or production state migration is involved.

## Public Review Phase 4 review

- Public routes resolve and revalidate the dedicated share principal for every request; no CAM login, guest creation, or annotation write route was added.
- Folder and asset access reuse the Phase 2 shared folder-scope resolver. Direct assets retain an exact asset/source-pair check.
- Public responses and media use no-store, strict referrer policy, and do not return provider credentials, signed URLs, paths, or raw bearer values.
- Application rate limiting is PostgreSQL-backed through public_review_rate_limits and stores only a SHA-256 client identity digest. It is shared across API replicas. Edge IP rate limiting remains a production reverse-proxy deployment requirement.
- Phase 4 public search is deliberately filename-only. It is authorization-filtered after tenant-scoped candidate retrieval and is not represented as full CAM or Elasticsearch query-parser semantics.

## Public Review Phase 5 review

- First annotation write automatically creates a bounded anonymous guest attached to the share session; no display name, CAM account, password, or email is required.
- Annotation reads remain scoped by the current share and exact asset/source pair. Mutations require current-session guest ownership, allow_comments, valid Origin, and PostgreSQL durable annotation_write limits.
- ProseMirror-style JSON is validated server-side; server derives plain text and rejects unsupported node/mark types and unsafe link schemes.
- Public routes do not expose resolve/reopen behavior, provider credentials, share secrets, or session digests. No frontend or Phase 6+ code was added.

## Public Review Phase 7 review

- Added a focused Tiptap editor configuration for the server-approved ProseMirror schema: paragraph, H1-H3, bullet/ordered/task lists with listItem, quote, divider, hard break, and approved inline marks. Code blocks and all unapproved nodes remain disabled; links are constrained to HTTP(S).
- Annotation JSON remains the source of truth. The public renderer recursively maps only approved JSON nodes and marks to React elements; it never uses raw HTML injection and degrades unknown nodes or unsafe links safely.
- Image pins are derived from annotation anchors only. Clicks are normalized against the actual contained image rectangle, reject letterbox clicks, and pins recompute with ResizeObserver on layout changes. Pins are unavailable for non-images and when comments are disabled.
- No Yjs, collaboration transport, CAM login, mandatory guest name, public resolve/reopen, migration, deployment, or production migration was added. Rollback is a revert of the Phase 7 commit plus its tracked client build artifacts.

## Public Review Phase 8 review

- Added the authenticated, permission-gated Asset Explorer folder action and an internal-only management boundary for create/list/edit/rotate/revoke of review shares. It calls only the existing authenticated management API; public bearer endpoints remain separate.
- The one-time share URL is kept only in component memory, shown after create/rotate, and never reconstructed from public_id or written to browser storage. Rotation and revocation require explicit confirmation.
- Explorer folder scope submission uses external source ID plus the actual folder ID, never canonical asset or source-asset identity. The server continues to enforce the management permission, tenant source ownership, scope validation, and secret-free audits.
- ROADMAP now records the previously omitted Phase 6 and completed Phase 8 entries. No Review Board/Phase 9 functionality, migration, deployment, or production migration was added.
- Dependency review: production audit reports 28 moderate runtime findings in the Tiptap 2.x dependency graph; the available remediation is a breaking major upgrade. Full audit reports 36 findings total, including dev/build-tool findings. No forced or unrelated upgrade was performed.

## Public Review Phase 9A review

- Added the authenticated Review Board read slice only: tenant-scoped issue list, issue detail/thread, and statistics endpoints, all requiring the exact public_review.read permission.
- Board hydration preserves the exact (asset_id, source_asset_id) relation through tenant-qualified asset_source_links; replies are isolated by tenant/share/asset/source/thread and counted with one batched aggregate query.
- Filters, deterministic sorting, and pagination are server-side and bounded. Folder filtering reuses Asset Explorer's synchronized fail-closed FolderScopeResolver; it does not infer paths from filenames, URLs, or display names and performs no provider calls.
- List DTOs exclude rich content and all board DTOs exclude tenant, guest/session, secret/digest, credential, source metadata, provider URL, and filesystem-path fields. Detail returns rich content only for one authorized top-level issue.
- Statistics count top-level issues only. assets_with_open_issues counts distinct exact asset/source pairs, preserving source-specific public review identity.
- Phase 9A intentionally adds no resolve/reopen mutation, resolution audit, Review Board frontend, client route/sidebar, migration, production deployment, or production migration.


## Public Review Phase 9B review

- Added authenticated resolve and reopen endpoints guarded only by public_review.resolve. Tenant and actor authority come exclusively from CurrentPrincipal.active_tenant_id and CurrentPrincipal.user_id; public bearer sessions cannot access these routes.
- Mutation lookup locks and validates a top-level annotation through tenant-qualified share, canonical asset, exact asset/source link, and source-asset joins. Unknown, foreign-tenant, reply, and malformed-pair targets share one generic unavailable response.
- Resolve and reopen are idempotent. A repeated resolve preserves the first resolved_at and resolved_by values, while no-op resolve/reopen requests do not create audit events or update the annotation.
- Status transition and the bounded AuthAuditEventModel record share one database transaction. Audit failure rolls back both durable effects. Audit details contain only annotation/share/asset/source identifiers and old/new status.
- Phase 9B intentionally adds no frontend, public mutation API, new status, resolution note, migration, production deployment, or production migration. Full Phase 9 remains incomplete until the authenticated Review Board frontend slice is implemented.


## Public Review Phase 9C review

- Added the authenticated `/review-board` lazy route and permission-aware workspace navigation. Visibility requires `public_review.read`; API authority remains entirely server-side.
- The board uses only the authenticated Phase 9A/9B APIs, separates read and resolve capabilities, uses server-side pagination/filters, and keeps replies in the selected issue detail only.
- It reuses the existing safe `RichAnnotation` renderer. No public bearer endpoint, browser-supplied actor/tenant, raw HTML renderer, provider URL, or provider credential was added.
- Authenticated media preview has no existing exact-source-safe Board contract, so this phase shows a bounded preview-unavailable state rather than reusing public media or guessing provider paths. No Explorer authorization is broadened.
- Phase 9C adds no backend changes, migration, public resolve/reopen, new workflow status, deployment, or production migration. Phase 9D remains the production-readiness gate.

## R2 original-video cache Phase 1 review

- Added disabled-by-default, validated R2 settings. Both SDK credential fields use redacted SecretStr; no real credential or production setting was changed.
- R2 SDK calls are isolated behind a private adapter and dispatched from async code with asyncio.to_thread. Not-found and retryable/permanent failures are normalized without echoing SDK messages or URLs. No bucket listing or public URL path exists.
- The video-only service generates tenant/hash keys, streams in 16 MiB parts, verifies SHA-256 and authoritative size before multipart completion, HEAD-checks the completed object size, and attempts abort/delete on failures or cancellation. Source assets remain authoritative and untouched by cache deletion.
- Tenant-qualified repository admission checks canonical asset hash, exact asset/source link, and both video MIME types. The separate table stores no credentials; READY size and PREPARING reservations are counted independently.
- Migration 0082 creates only metadata, with no backfill or R2 calls. Local PostgreSQL 12 and 16 upgrade → downgrade → upgrade passed. No production migration/deployment occurred.
- Phase 2 fill scheduling, retry orchestration, concurrent quota enforcement, remote-orphan reconciliation and LRU cleanup are deliberately pending. An existing deep SQLite downgrade test fails on a historical 0079 constraint operation; the new 0082 step round-trip passes.
- Rollback: keep R2_VIDEO_CACHE_ENABLED=false, downgrade 0082 to 0081 only after deciding whether to retain cache metadata. DB downgrade does not delete remote R2 objects; remove only known CAM-owned cache keys through an authorized cleanup procedure.

## R2 original-video cache Phase 3A review

- Phase 3A adds optional delivery config separate from cache-fill capability. Absent delivery values do not block Phase 2; present base URL/TTL/secret values are validated and the signing secret is redacted.
- The internal signer accepts only READY video rows with an exact Phase 1 server-generated tenant/hash key. It does not implement CAM authorization or expose a route; a future Phase 4 caller must authorize before signing.
- The standalone Worker validates exact path, v1/read HMAC-SHA256, expiry and method before private R2 access. Unauthorized requests have generic 403; signed missing keys return 404. GET streams the original and HEAD returns metadata. Both languages use one fixed test vector.
- Phase 3A intentionally has no Range/206, edge Cache API, custom domain, Public Review integration, runtime toggle, migration, production secret change or deployment. Its 200 full-body Range behavior is only a temporary secure-delivery foundation; Phase 3B is required before playback rollout.
- Rollback: do not attach a public route or configure delivery until approved. If later activated, disable ticket issuance/remove the Worker route and rotate the shared signing secret if compromise is suspected; Phase 2 cache data and authoritative Drive/OneDrive sources remain unchanged.


## R2 original-video cache Phase 4A review

- Added a persisted singleton global `VIDEO_CDN_DELIVERY_ENABLED` setting. Migration 0084 seeds it OFF; no deployment or R2 operation is performed by the migration.
- Added platform-administrator-only status/update APIs and an Admin Configuration card. Mutations require a bounded reason and write an audit event; tenant administrators and ordinary users do not receive this control.
- Effective readiness is fail-closed: runtime intent must be enabled, `R2_VIDEO_CACHE_ENABLED` must be active, and the signed media delivery configuration must validate. Enabling is rejected when a prerequisite is missing; disabling remains available for rollback.
- The API/UI expose only safe readiness booleans, blocker codes, and update time. No R2 credential, signing secret, media origin, object key, actor identifier, or stored reason is returned.
- Phase 4A deliberately does not alter Review/Public Review playback, issue signed tickets from a public route, change Worker behavior, modify cache-fill jobs, delete cache data, or touch source assets. Phase 4B remains pending.
- Rollback: keep/restore the runtime toggle to OFF. If the schema change itself must be reverted, downgrade 0084 to 0083 after confirming the global runtime-setting/audit history can be discarded. R2 cache objects and Drive/OneDrive source assets are independent of this table.


## R2 original-video cache Phase 4B review

- Public Review keeps the existing preview URL. No new unauthenticated ticket endpoint or ticket-bearing JSON response was added.
- The preview route resolves and revalidates the public session/share and authorizes the exact asset/source pair before any CDN lookup or signing attempt.
- Only video assets can enter the CDN resolver. The READY cache lookup is tenant/hash scoped and must match both the already-authorized canonical asset ID and exact source-asset ID; foreign-tenant, wrong-asset, wrong-source and non-video inputs fail closed to the existing source path.
- The Phase 4A persisted runtime gate remains authoritative. OFF, missing runtime state, missing READY cache metadata, or safe signing failures all fall back to SourceAssetContentResolver instead of breaking playback.
- Signed ticket expiry is capped by the current public-review session expiry and optional share expiry in addition to the configured media TTL. Revocation blocks new ticket issuance immediately; already-issued tickets expire within the bounded ticket lifetime.
- CDN handoff uses a temporary 307 with no-store/private, no-referrer and nosniff response policy so browser byte-range GET semantics can continue against the Phase 3B Worker.
- Cache LRU access is touched only after a ticket is successfully minted. R2 remains disposable cache; provider sources remain authoritative and untouched.
- Phase 4B adds no migration, no new frontend API contract, no production flag change, no Worker change and no production deployment.
- Rollback: disable VIDEO_CDN_DELIVERY_ENABLED. Provider streaming remains the fallback and no R2 object deletion/database downgrade is required.


## R2 original-video cache Phase 4C review

- Added a read-only rollout preflight that checks the current Alembic head, R2 cache enablement, signed-delivery configuration, approved private media origin, persisted runtime gate presence, runtime still OFF, quota headroom, no in-progress DELETING rows, and a READY canary video.
- Added an optional signed HEAD Worker probe against a random absent preflight key. The expected 404 proves ticket verification and the private R2 lookup path agree without PUT/DELETE/list operations or user-media access. 403/network/unexpected-success responses fail closed.
- The preflight output contains only bounded check codes and safe status text; it does not print credentials, signing secrets, signed URLs, R2 keys, tenant IDs or asset IDs.
- Main CI now installs the locked R2 video Worker dependencies and runs its unit tests plus TypeScript typecheck independently from the API suite.
- Updated the stale R2 operations/Worker documentation to reflect Phase 4A/4B behavior and the staged enablement sequence.
- Phase 4C adds no migration, frontend change, R2 mutation, Cloudflare deployment, DNS change, production secret change or runtime-toggle mutation. Production delivery remains OFF until an explicitly approved operator rollout.
- Rollback for this phase is code-only; no data rollback is required. During a later rollout, the immediate application rollback remains setting `VIDEO_CDN_DELIVERY_ENABLED=false`.


## R2 original-video cache Phase 4D review

- Added deployment-scoped tenant canary control. `VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS` defaults empty and `VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED` defaults false, so CDN delivery is deny-all even if the persisted runtime master toggle is accidentally enabled.
- The Public Review resolver checks the authorized tenant against the rollout scope before READY-cache lookup or ticket signing. Non-canary tenants continue through the existing provider-backed fallback.
- Global rollout is a separate explicit deployment state and cannot be configured at the same time as a non-empty canary tenant list.
- Platform-admin runtime status exposes only rollout mode and canary-tenant count; tenant IDs are never returned by the runtime API.
- Extended the rollout preflight with an optional HEAD-only probe of one existing READY cache row. The probe validates Worker/R2 metadata against durable size, video content type and byte-range support without downloading media or printing tenant/asset/object identity.
- Added a secret-free production Wrangler config renderer and non-executing rollout planner. Generated config disables workers.dev, uses a Custom Domain, binds one private VIDEO_CACHE_BUCKET and declares only the required signing-secret name. The tool never accepts or writes a secret value.
- CI now covers the rollout planner/template validation in addition to the R2 Worker unit/typecheck job added in Phase 4C.
- Phase 4D adds no migration, frontend bundle change, Cloudflare deployment, DNS change, production secret update, R2 mutation or source-provider mutation. The persisted runtime toggle remains OFF unless an operator separately enables it after preflight.
- Rollback order for a future canary is application-first: disable VIDEO_CDN_DELIVERY_ENABLED, confirm provider fallback, then roll back the Worker version if required.


## R2 original-video cache Phase 4E review

- Added process-local, identity-free CDN decision counters and a bounded 512-sample latency window using the existing structured video-cache metric convention.
- Added a process-local circuit breaker that never mutates the persisted Phase 4A runtime gate. A guard failure withholds the CDN redirect and preserves the existing provider stream fallback.
- Guard health samples use HEAD against the exact signed Worker ticket, do not download the media body, do not follow redirects, ignore proxy environment variables, and require status 200 plus durable byte size, video content type and byte-range support.
- Consecutive failures are confirmed immediately. At the configured threshold the local circuit opens for a bounded cooldown; the next eligible request after cooldown is the recovery probe.
- Added an admin-only observability endpoint exposing aggregate counters, bounded latency percentiles and safe circuit state/thresholds. It returns no tenant IDs, asset/source IDs, R2 keys, media origins, signed URLs or secrets.
- Production canary preflight now requires the Phase 4E guard to be explicitly enabled. The guard itself defaults OFF so merging code does not create unexpected outbound probes before the Worker/custom domain is staged.
- The breaker is process-local by design. Multi-process deployments may have independent breaker states; the persisted runtime toggle remains the global operator rollback control.
- Phase 4E adds no migration, frontend bundle change, Cloudflare mutation, DNS change, R2 write/delete/list action or source-provider mutation.


## R2 original-video cache Phase 5A review

- Phase 4A–4E are complete; Phase 5A is the read-only boundary before any production traffic activation.
- Added `delivery_guard_enabled` to the master runtime prerequisites. Enabling the persisted runtime row now fails closed if the Phase 4E guard is disabled.
- If prerequisite configuration disappears while the persisted row remains ON, effective delivery becomes inactive and Public Review continues through provider fallback; disabling the row is always allowed.
- Fixed the READY-object preflight probe to use the same no-redirect opener as the missing-key signed probe.
- Added `python -m app.operations.video_delivery_activation`, which requires production by default and combines Alembic/config/runtime/quota/canary checks with missing-key and READY-object Worker HEAD probes.
- The activation command is read-only. It does not update the runtime row, database data, Cloudflare, DNS, secrets, R2 objects or source-provider assets.
- Output is intentionally identity-free: no signing secret, media origin, signed URL, tenant ID, asset/source ID or R2 key is emitted.
- Global rollout and non-production dry runs both require explicit command-line overrides; tenant canary + production is the default activation contract.
- No migration or frontend bundle change is part of Phase 5A.


## R2 original-video cache Phase 5B review

- Aligned the frontend Video CDN runtime schema with the Phase 4D/4E backend fields already returned by the platform-admin API: rollout mode, canary tenant count, rollout-scope prerequisite and delivery-guard prerequisite.
- Converted the stale Phase 4A settings card into a Platform Admin activation console showing runtime/effective state, rollout mode, safe prerequisite state, aggregate redirects/provider fallbacks/probe failures, decision p95 and process-local circuit state.
- Added client support for the existing admin-only `/api/v1/admin/video-delivery/observability` endpoint. The console never displays canary tenant IDs, media origin, signed tickets, R2 keys or secret material.
- Runtime status and observability are deliberately loaded independently. If process-local observability is unavailable, the persisted runtime state remains visible and the global Disable action remains available for rollback.
- Phase 5B does not deploy the Worker, change DNS, write production secrets, enable the persisted runtime gate, mutate R2, or change source-provider data.
- No migration or external dependency is added.


## RRUGC Pinterest Auto Scout v2 review

- Replaced the production discovery UX from one Scout command per campaign with a one-time tenant-scoped local Scout Agent pairing.
- Added Alembic revision `0103_rrugc_pinterest_autoscout` for Scout Agents, durable Scout runs and per-campaign scan schedule/lease telemetry.
- Agent bearer secrets are returned once and only SHA-256 digests are stored server-side.
- Campaign claiming is tenant-scoped, bounded, due-time aware and protected by a renewable campaign lease; stale leases can be recovered by another Agent. Existing campaigns migrate with Auto Scout disabled, while newly created campaigns default to enabled.
- Pinterest Pin URLs are canonicalized and deduplicated by stable Pin identity; the existing import content hash still protects byte-level duplicates.
- The companion keeps one persistent Chrome profile alive, claims due campaigns automatically, extracts only visible Pinterest Pins/images, submits bounded batches and reuses the existing analysis/import workers.
- Pinterest login/CAPTCHA/challenge solving is never automated. A challenge changes Agent/campaign state to `needs_login`, leaves the local browser open for manual resolution and resumes only after normal access returns.
- Legacy per-campaign Scout endpoints remain available for compatibility, but the UI now promotes Auto Scout v2 and one-time pairing.
- Rollback: stop paired Scout companions, disable Auto Scout on campaigns, then downgrade `0103_rrugc_pinterest_autoscout` to `0102_rrugc_delivery_automation`. Existing candidate and Managed Drive assets are unaffected.

## RRUGC Scout v40 — October 7, 2026

- Root cause: Review Scout v38 could enqueue a Pinterest Pin link without an image after detail navigation timed out. In a mixed batch, an empty `image_url` made FastAPI return HTTP 422, discarding valid candidate submissions in the same request. Overlong Pinterest alt text or source queries could independently cause 422.
- Client fix: resolve only valid Pin/image pairs, fall back to thumbnails only when valid, cap text to server schema limits, filter partial batches, and log validation field names and types without echoing untrusted payload.
- Server hot-compatibility: the token-authenticated auto-agent submission route alone strips Pin-link-only rows and trims overlong metadata from older active v38 clients. The manual ingest route retains strict `CandidateBatchRequest` validation. Non-empty untrusted image hosts still fail closed through the existing service allowlist.
- No migration, dependency, credential rotation, DNS, firewall, IAM, or destructive data operation is required. Stage 0 quote extraction and its saved keywords are unchanged by this patch.
- Release/rollback: use the immutable backend release rollback script if server compatibility regresses; Windows launchers can return to a prior reviewed Git commit if required. Rolling back the server does not modify existing source assets.
- Operational validation outstanding until the Windows desktop runtime reports v41: restart both `START_SCOUT_REVIEW.cmd` and `START_SCOUT_KEYWORD.cmd`; monitor remote logs for zero HTTP 422 batch failures and normal candidate creation.

## RRUGC Stage 0 — keyword Favorites and tail filters (October 7, 2026)

- Added a separate `Favorite` toggle next to `Pick` / `Used`. Favorite state is persisted at tenant keyword-row level and remains independent of whether that keyword has been used.
- Added `Favorites`-only and length filters: `Short-tail = 2 space-separated words`, `Mid-tail = 3–4`, `Long-tail = 5+`. The Quote Scout ingest path already accepts keywords with at least two words. These filters run in the tenant-scoped API query **before** pagination, and can be combined with search and Used/Unused; unchanged Google Ads volume data is not rewritten.
- Added nullable provenance timestamps/user IDs and a boolean `favorite` (defaults to false) through forward-only additive migration `0137_rrugc_keyword_favorites`. The migration builds a scoped `(tenant_id, favorite)` index. Existing Pick state, Scout pipelines, local profiles, tokens, source media, and historical search-volume rows are preserved.
- Authorization: both mutations require the existing `RUN` permission; reads require `READ`; cross-tenant IDs return 404. No new secret, external dependency, or provider call is introduced. Negative-path tests cover inaccessible keyword IDs, malformed tail filters, and combined favorites/tail/usage queries.
- Rollback: redeploy the prior frontend/backend release only after confirming schema compatibility; leaving additive Favorite columns unused is safer than an immediate production database downgrade. If formally required, apply reviewed Alembic downgrade from 0137 to 0136 after taking a database backup; this discards only saved favorite metadata, not the keywords or Pick state.

## RRUGC Stage 0 — keyword search recommendations and history (October 7, 2026)

- Removed the Any volume / High competition / Zero volume segmented filter (a misleading client-only filter that applied after server pagination); the competition and volume metrics remain visible in the keyword table and KPI tiles.
- Added `GET /api/v1/realistic-review-ugc/keyword-analysis/suggestions` with bounded `q` (1–100) and `limit` (1–10), existing `READ` permission, tenant-scoped SQL query, escaped LIKE wildcards, prefix-first ranking, then favorites, monthly search volume and stable keyword/id tie-breakers. It never queries AEBrowse or sends client history to the backend. No database migration or new dependency is required.
- Added accessible combobox typeahead with 180ms debounce, request cancellation, arrow/enter/escape keyboard handling, focus/click reopen, highlighted matching text and favorite/volume metadata. Suggestions come only from existing tenant keywords; no AI-generated invented keywords.
- Added browser-local history (up to 10 queries, case-insensitive dedupe) per `tenant_id + user_id` returned by the authenticated identity API. History is recorded upon selecting a suggestion, pressing Enter or leaving the field; every keystroke is NOT recorded. Entries can be removed individually or all cleared. Failure to fetch identity or access localStorage disables history without blocking keyword search; no other tenant/account history is displayed.
- Negative-path tests cover tenant isolation, SQL wildcard escaping, bounded query/limit parameters, history corruption/dedupe, per-scope storage keys, and search interactions. Existing Pick/Favorite/Stage 0 ingest paths are unchanged.
- Rollback: redeploy the preceding backend/frontend release; because this change is schema-free, it requires no database downgrade, secret changes or Scout Windows updater restart. Browser-local history can be cleared independently; no source keywords/volumes are modified by search suggestions.

## RRUGC Scout v42 — backpressure efficiency and retry safety (October 7, 2026)

- Runtime evidence on DESKTOP-91TD9B5 showed Review Scout made 832 empty claim requests in about 78 minutes while every sampled diagnostic (140/140) reported `analysis_backpressure`. The same window still had successful HTTP 200 health/claim traffic and later resumed a real campaign, so this was wasteful polling rather than a dead Scout.
- Keyword Scout opened 713 Pin details in the inspected window: 609 resolved images, 74 confirmed videos and 30 detail-navigation timeouts. Fifteen cycles reached the existing Gemini backpressure pause; recent traces showed a cycle resolving dozens of related Pins before the first quote-extraction request discovered pressure.
- v42 keeps the existing server capacity guard but makes clients pressure-aware earlier. Review changes its empty-claim interval to 30 seconds while diagnostics report pressure (roughly an 80% reduction versus the observed ~5 second polling) and restores the configured fast interval when a campaign is claimed.
- Keyword performs an authenticated diagnostics preflight before each Pinterest search cycle. Active pressure pauses for 180 seconds before search/detail navigation. Transient diagnostics failures fail open to the existing quote-extraction 503 guard; 401/403 still fail closed.
- Root and deep expansion markers are now persisted only after discovered child Pins finish processing. If Gemini pauses the cycle or the process exits mid-branch, already processed Pins remain deduplicated but unfinished branches are eligible for retry instead of being marked complete prematurely.
- This release does not change Gemini quotas, content-selection thresholds, Pinterest login policy, AEBrowse behavior, database schema, secrets, or tenant authorization. Rollback is source-only: run the preceding Scout version; no migration downgrade is required.

## Asset Explorer — Create folder for all authenticated users (October 7, 2026)

- The `POST /api/explorer/folders` route now requires an authenticated tenant principal rather than `assets.manage`. This change is intentionally limited to folder creation; rename, move, delete, text editing and other asset-management mutations keep their existing permissions.
- Security boundaries remain enforced after authentication: tenant source resolution is scoped to `active_tenant_id`, Google Drive must have write scope, provider type must match, and pure Viewers may create folders only inside an assigned folder or a descendant. Viewer ancestry uses the same provider-backed scope resolution as uploads, so newly created or not-yet-synced nested folders remain correctly authorized without widening scope.
- The frontend shows the blank-pane Create folder action to every authenticated Google Drive user. Pure Viewers do not get the action at an unscoped source root; once inside an assigned folder, they do. No other provider is presented as supporting folder creation.
- The context-menu Folder+ glyph was redrawn with a clearer folder silhouette and heavier plus, increased to 22 px for this action, with stronger hover/focus contrast while preserving the existing menu spacing and keyboard focus behavior.
- No database migration, new secret, external dependency, or source-data rewrite is required. Rollback is code-only; reverting the frontend/backend commit restores the prior `assets.manage` gate.

## RRUGC Stage 0 — tail KPI cards and unified filter icons (October 7, 2026)

- Replaced the visible `Monthly volume`, `High competition`, and `Zero volume` KPI cards with `Short-tail`, `Mid-tail`, and `Long-tail`. Counts are computed in the tenant-scoped backend before pagination using the same word-count rules as the existing filters: Short = 2 words, Mid = 3–4, Long = 5+.
- Added a consistent word-token icon language: two tokens for Short-tail, four for Mid-tail, and six for Long-tail. The same SVGs are reused on KPI cards and filter buttons; All, Used/Unused, Favorite and Pick use matching stroke icons rather than text glyphs.
- The master `All` button now means no Stage 0 filter: it clears keyword search, usage state, favorite-only state, tail state and returns to page 1. Sort order is intentionally preserved because sorting is not filtering.
- Existing search volume/competition data and table columns remain unchanged; only the summary cards change. No database migration or Scout restart is needed for this UI/API overview extension. Rollback is code-only.

## AI Operations Providers — compact dynamic Gemini key pools (October 7, 2026)

- The Providers page is denser end-to-end: provider header/health tiles and tenant switches use reduced spacing, the three Gemini workload columns align at the top, primary credential metadata is compact, and each backup-key list has a bounded scroll area with a sticky header/add action so large pools no longer stretch the page vertically.
- Image and Video backup pools no longer expose or enforce a fixed 10-slot ceiling. The server accepts any positive integer slot, stores only encrypted secrets, returns configured slots in numeric order plus the next free slot for UI growth, and keeps masked metadata/audit behavior unchanged.
- Inventory now has the same independent backup-pool workflow. Its routes remain protected by `inventory.read` / `inventory.credentials.manage`; repository queries stay tenant-scoped; configured primary + backup keys are resolved round-robin per tenant. Environment fallback is used only when no active Inventory credential is configured, preserving fail-closed behavior for broken encrypted overrides.
- Alembic 0138 widens only provider-name check constraints for Creative and Inventory credential tables. It does not copy, decrypt, rewrite, expose, or delete credential ciphertext. Downgrade refuses to proceed when dynamic state would not fit the previous schema (Creative slots above 10 or any Inventory backup rows), preventing silent credential loss.
- No new dependency or secret is introduced. Rollback: stop writes to dynamic pools, remove/migrate incompatible rows, downgrade 0138, then deploy the preceding application release. Existing primary credentials and slots 1–10 remain compatible.

## RRUGC Stage 1 — embroidery design to 13 colorways UI (October 7, 2026)

- Inserted a new user-facing Stage 1 between Stage 0 keyword analysis and Pinterest references. Existing user-facing stages are now Stage 2 Pinterest References, Stage 3 Image Generation and Stage 4 UGC Review; internal API/model names remain unchanged for backward compatibility.
- Stage 1 queries the existing tenant-scoped source-plan endpoint with `source_prefix=embroidery_`, so filtering happens before grouping and pagination. The backend matches the filename prefix case-insensitively and does not widen source/tenant scope.
- The Stage 1 workspace uses the existing image-generation skill catalog and presents each embroidery design as one 13-slot colorway batch: source thumbnail/path, skill readiness, selection controls, 13 numbered hat slots, progress and planned-output counts. Desktop/tablet/mobile keep the 13-color strip horizontally inspectable without stretching the page.
- The 13 slots are intentionally numbered rather than assigned invented color names. The repository currently has no authoritative 13-color base-hat mapping. The Run action remains disabled until that canonical base set and durable runner contract exist; the UI explicitly says `Runner wiring pending` rather than pretending work can be queued.
- Stage 1 does not change the existing Pinterest/generation/review job schemas or overwrite any outputs. A follow-up runner should use idempotent per-design/per-color jobs, preserve skill/version provenance, support per-color retry, and bind outputs to configured base-hat asset IDs.

## RRUGC Stage 2 — durable 13-color runner implementation (October 8, 2026)

Follow-up hardening: added specialized `gatorhats-8869-scale-image` Skill for the one-design/one-color Stage 2 operation; kept the full-set Image Studio Skill separately available. Stage 2 defaults to Scale Image when installed, users may still pick another Skill. Added 18/18 focused backend tests (colorway job, new bundled Skill, and bounded Pinterest source download retry); full prior RRUGC suite 187/187 and frontend Stage 2 targeted typecheck/41 Vitest checks passed. Reference download now marks candidates `analysis_failed` after 3 unavailable attempts (immediately for HTTP 401/403/404/410), retains manual `good` approvals, and lets Scout backfill instead of repeatedly blocking on one dead URL. Retain the pre-release real provider QA and rollback gates.


- Kept Stage 0–5 names/roles and the Stage 2 `embroidery_` inputs unchanged; no Stage 1 → Stage 2 data handoff.
- Implemented `rrugc_colorway_generate` as a Codex image-worker job; 13 exact official 8869 stock colors are drawn from bundled stock, not invented from model knowledge.
- Migration `0143_rrugc_colorway_jobs` adds tenant/source revision/color uniqueness, pinned skill and stock hashes, retry status and managed output metadata.
- Backend checks tenant scope on queue/list/retry/download, reuses authorization RUN/READ and server-managed stock files, retries failed colors without replacing completed ones, and keeps old revision outputs on source changes.
- Stage 2 retains the existing table and 13 slots but now shows job statuses, progress, output links and failed-color retry.
- Verification update: 41/41 targeted backend pytest tests passed (including six-stage-adjacent Skill/source coverage and mocked worker execution), 542/542 full frontend Vitest tests passed, TypeScript typecheck passed, migration head is `0143_rrugc_colorway_jobs`, and Stage 2 feature-state Browser QA passed across desktop/tablet/mobile (0 issues). Earlier generic UI Auto-Fix still has three existing visual dimension baseline mismatches that were **not** accepted. Actual authenticated production provider execution remains unverified.
- No migration applied, no production deployment/push, no dependency or secret changes. Pre-release and rollback checklist: `docs/operations/RRUGC_COLORWAY_RUNNER.md`. The remaining risk is unverified real worker/stock storage behavior and prompt fidelity, so do not claim production readiness yet.

## Asset Explorer — move files/folders for all authenticated users (October 7, 2026)

- Move is now a baseline authenticated Google Drive Explorer action rather than an `assets.manage`-only action. It still requires the selected tenant source to have Google Drive write scope. No anonymous, cross-provider, or cross-source move is introduced.
- Pure Viewers remain constrained by assigned folder scope on **both** sides of the operation: the item's current parent and the destination folder are authorized before any provider mutation, with source-root moves denied for scoped Viewers. Operators/admins retain their broader tenant-source access.
- Google Drive rejects moving an item into itself and rejects moving a folder into one of its descendants. Repeating a move into the same parent is idempotent, which makes retry after a partially completed multi-item cut/paste safe.
- After a successful provider move, the matching tenant/source `source_assets` parent edge is updated immediately, source/listing/viewer caches are invalidated, and breadcrumb cache invalidation is source-wide so descendants of a moved folder do not keep stale locations.
- UI supports multi-select drag/drop onto folder cards and loaded sidebar tree folders. A dedicated internal MIME payload is separate from the existing original-file drag-out MIME; file previews keep the existing external/native drag behavior while the card itself is the internal move gesture. Context menus expose Cut and Paste discovery alongside the existing keyboard shortcuts.
- Multi-item Ctrl+X/Ctrl+V uses a sequential retry-safe batch with one folder refresh after completion. If a partial batch fails, the folder refreshes to show completed moves and the cut clipboard is retained so retry can finish the remaining items.
- Security boundary/invariants: tenant/source selection is server-controlled; Viewer folder scope is server-enforced; provider write scope is mandatory; no permission is inferred from client drag payloads. There is no database migration, new dependency, secret, credential format change, or destructive bulk operation. Rollback is code-only by deploying the preceding frontend/backend release.

## 2026-10-08 — RRUGC six-stage follow-up hardening (source only)

Stage 1 keyword-only no-input Skill, Stage 2 Codex preflight, Stage 4 job-ID scoped cancellation and sequential batching, Stage 5 queue drain, conservative QA and AI-generated labels. Tenant/user authorization, durable job idempotency, old storage intact. No migration or new dependency. Still requires real image/canary, Gemini tuning and Stage 5 gallery pagination. Rollback via code revert, preserve durable output and jobs. See docs/operations/RRUGC_STAGE_HARDENING.md.

## 2026-10-11 — Agent-Reach Auto Discover VPS + Windows Scout Manager v0.1.18

- New `integrations/agent-reach/auto_discover.py` fixed-host Exa Streamable HTTP search worker: 1 concurrent process, max 2 searches/hour, 20/day hard cap (six query rotation), strict marketplace listing canonicalization, SQLite WAL outbox, full-receipt idempotent sync via separately paired Scout Agent, 429/Exa MCP rate-limit detection and six-hour cooldown. No arbitrary browser, marketplace cookies, image downloads or AEBrowse requests.
- New `scripts/cam-install-research-auto-discover.sh` isolated non-root systemd timer. Production installation is an explicit operator step; source commit alone cannot start service or provision secrets.
- CAM API Research Inbox status, pause/resume and paired-worker configuration endpoints with tenant RBAC and scoped bearer credentials. Existing Windows operations-summary now includes server discovery status. Windows manager v0.1.18 displays read-only VPS status, preserves local-only Run/Pause, and on normal stop/quit best-effort requeues only its own unfinished Pinterest query and priority leases. Sudden crashes still rely on TTL expiry.
- Anonymous Exa MCP was **live-probed**: the HTTPS MCP endpoint returned real indexed Etsy search results, but the free shared quota also returned `ai.exa/rateLimited=true`; the worker must surface that as a provider outage, not a successful scan. Larger reliable quotas may require an optional single Exa API key. Worker search results alone are unverified evidence, not reviewed quote text or auto-generated Stage 0 volume work.
- Release/rollback and one-time server Scout pairing runbook: `docs/operations/RRUGC_AUTO_DISCOVER_DEPLOYMENT.md`. No credentials should be logged or committed.

## 2026-10-11 — Compact Stage tabs and Stage 0 Platform alignment

- Scoped GatorHats Products Stage 0–2 and Reviews Stage 3–5 navigation to intrinsic-width horizontal tabs instead of flex-grow equal columns; active tab is a compact standard blue-underline tab, not a screen-wide yellow gradient. Mobile retains horizontal tab scrolling and keyboard navigation.
- Stage 0 Platform moved directly before Created date (column 11), sized to Pinterest icon + label via auto table layout/nowrap. Missing Pinterest source remains an em dash. All 13 table headers and row cells still match, with horizontal table scroll on small viewports.
- UI-only change, no migration/secrets/API/worker modifications. Targeted 45 Vitest tests and desktop/tablet/mobile fixture-backed Browser QA passed with 0 functional issues; visual baseline comparisons remain unapproved and were not overwritten. Rollback by reverting this UI-only commit / frontend release.

## 2026-10-11 — Scout Manager optional / VPS Agent-Reach always-on design

- Inspected actual Windows Tauri supervisor: pressing Run automation starts Review/Keyword processes, quitting kills owned Windows process trees and leaves the independent server untouched. Pinterest query pool currently holds 45-minute leases, so abrupt quit can temporarily leave leased queries. Existing server research adapter only supports bounded manual cycles; marketplace web discovery remains unscheduled.
- Added future implementation + failure test design in `docs/operations/RRUGC_ALWAYS_ON_DISCOVERY_RUNBOOK.md`: independent server worker, scoped health states, no auto-start on Windows launch, heartbeat/fenced lease recovery, tenant/provider dedup and one technical-rate-limited AEBrowse job per unique keyword. Distinguishes intentionally stopped Windows Scouts from server outages without falsely inferring intent from missing heartbeat.
- Documentation only. No API/database migration, new credentials, new scheduled processes, desktop app update, frontend build or production activation. Rollback docs by reverting the commit; runtime unaffected.

## 2026-10-11 — Marketplace research Stage 0 foundation

- Added canonical source URLs for manually provided Etsy listing IDs, Amazon US ASINs and Pinterest Pin IDs, rejecting mismatched/spoofed domains and non-listing paths in both local isolated adapter and authenticated CAM API. Source and title are **not** evidence of official API verification; human approval remains mandatory.
- Research Inbox accepts corresponding source labels, shows the platform from server-side classification, and continues to prohibit automatic paid AEBrowse calls; legacy RSS/Web/YouTube/GitHub imports remain unchanged. No provider credentials, cookies, migration, background scout, external network fetch, or licensing assumptions were introduced.
- Required next steps, access prerequisites, schema design, stage gates, failure handling and rollback: `docs/architecture/RRUGC_MULTI_PLATFORM_MARKET_INTELLIGENCE.md`. Rollback this phase by reverting source/adapter/API/UI; historical pending rows remain inert suggestions. No new persistent API token required.
- Verification: backend security and service tests **18 passed**; isolated Agent-Reach adapter **13 passed**; focused frontend **2 passed**; TypeScript typecheck passed; fixture-backed desktop/tablet/mobile Browser QA **passed with 0 functional issues**, visual baseline deliberately skipped (7 baseline states still await separate approval). Existing Impeccable scanner retained 13 advisory findings. No real marketplace API credentials/queries were exercised.

## 2026-10-11 — Agent-Reach Research Intelligence sync hardening

- Scoped public RSS adapter now resolves all allowed feed IPs as public before connecting to a pinned IP using hostname-preserving TLS SNI and certificate verification. Disables redirects/proxies and bounds body size; unexpected DNS/network/complete feed failure never reports a successful collection.
- Public feed and JSON imports are processed in 50-item chunks without silently dropping item 51+; `make research-cycle` is an explicit, bounded collect-then-sync command and is not a production timer or auto-approved billable operation.
- Scout delivery accepts only full integer receipts whose added+duplicates count equals the transmitted batch. Incomplete, malformed and failed responses leave local pending signals intact for a safe retry.
- CAM API import uses PostgreSQL/SQLite ON CONFLICT on `(tenant_id, fingerprint)` instead of a race-prone read-before-write, preserving existing approved/rejected signals and protecting tenant isolation.
- Verification: 12 adapter unit tests and 6 API/security/migration tests passed; two real allowlisted public feeds succeeded, 51 received, 1 new, 50 duplicate. No new migrations, production credential changes, auto-AEBrowse calls or source-data deletions.
- Remaining: dedicated Scout token provisioning and authenticated production browser QA are unavailable without an authorized operator session; scheduled background syncing stays off. Code rollback via previous release; additive research table and approved keywords remain unchanged. See `docs/operations/CAM_AI_QA_RESEARCH_INTEGRATION.md`.

## 2026-10-16 — Consolidated Branding DNA & Product Creative development contract

- Scope: User-approved direction for six-layer Brand DNA + Product/Image Brand Pick + provenance-based Best Seller; Brand DNA Core separate from Creative Playbook, Output Pick and supervised learning.
- Two explicit image-generation routes: SMS embroidered/product multi-angle mockups for Studio/Detail/Information/Variations; source-permitted Scout reference + inpaint for Lifestyle/UGC only. Three Team Inputs, 10-shot configurable gallery, per-shot QA, candidate history and human learning approvals.
- Artifacts: `docs/features/branding-dna/PRODUCT_CREATIVE_SYSTEM_SPEC.md`, `PRODUCT_CREATIVE_IMPLEMENTATION_PLAN.md`, README and UI spec cross-links, ROADMAP status.
- Documentation-only change: no migration, dependencies, secrets, worker/scanner activation, new queue, image generation, runtime deployment or live model training. Existing tenant/SSRF/rights gates remain mandatory; rollback by reverting this documentation commit.
- Validation: links, content invariants and `git diff --check` are planned for the commit; no production Browser QA is asserted for this docs-only change.

## 2026-10-22 — Scout Manager explicit startup request (0.1.44 source)

- Added strict, opt-in `--start-automation` for the native Manager and its CMD launcher. It invokes the same three-mode Run automation before background controllers/UI exist; ordinary launch stays Idle, and a second instance cannot control the current owner.
- Missing pairing fails closed. Synchronous initial launch failure pauses all owned modes through the existing Stop/Windows Job Object path and bounded own-agent lease release, with a visible fixed-scope error. No external runner adoption, new IPC, environment-wide preference, browser-profile deletion or credential change.
- No backend/frontend API change, migration, dependency or Browser Agent marketplace authorization/dispatch change. Five Manager version manifests advance to 0.1.44 so published 0.1.43 assets remain immutable.
- Added native argument/lifecycle/process-cleanup fixtures and a 12-case resolve-only Windows launcher regression. CI runs the launcher gate before packaging/publication, alongside the existing native, install, tamper and legacy-preservation gates.
- Verification: Manager manifest/lockfile preflight passed for 0.1.44; `git diff --check` and the staging gate passed against ef1e85b9 (Python compileall passed, API pytest skipped because the isolated checkout has no API virtualenv; unchanged web frontend skipped). Independent source review found no blocker. Native Rust and Windows PowerShell execution are unavailable on the editing VPS, so those runtime/parser tests remain Windows CI gates. No installation or deployment success is asserted here.
- Rollback: Quit and stop, restore the retained verified prior Portable release and launch normally; preserve all pairing, profiles and completed results. Startup failure may leave unfinished work to retry through normal lease rules.

## 2026-10-22 — Browser Agent CAM public shops: shared marketplace policy (worker 0.2.13)

- User-directed change removes the separate local per-shop owner/operator permission document for a public CAM storefront; draft/competitor labels never authorize or deny observations, while paused shops remain blocked.
- A private `marketplace-access/{amazon,etsy}.json` review may govern multiple storefronts. Prior exact-shop approvals remain a backwards-compatible fallback only when no shared document exists; a malformed shared document fails closed. Marketplace policy reviews do not assert seller artwork/media rights or a verified sales rank.
- Amazon Agent Policy and terms/robots review remain mandatory. Etsy still requires genuine written permission issued by Etsy, matching explicitly enumerated canonical shop URLs. Access refusal, CAPTCHA, profile locks, SSRF URL restrictions, bounded rate, resumability and local-only partial reports remain intact. No new marketplace API, production dispatch/lease, batch automation, CAM ingest, training or auto evidence upload.
- New default-deny marketplace policy templates ship in the deterministic worker ZIP. Worker 0.2.13 and Manager 0.1.45 version changes keep release tags immutable; no database migration, new dependency, token rotation or permission grant.
- Verification on Windows Node v24.22.0: targeted CAM batch 10/10 and Browser pilot 17/17; full worker suite 96 passed, 0 failed, 1 symlink test skipped because Windows account lacks symlink capability. Both changed modules passed `node --check`; `git diff --check` passed. Local Python unavailable, so deterministic ZIP/package tests, Manager version check and native Windows CI remain release gates. Real marketplace pilot is NOT asserted.
- Rollback: restore the previous worker release and use old exact-shop approvals, leaving profiles/reports/checkpoints/pairing unchanged. Restore prior verified Manager Portable if required; never delete prior records.

## 2026-11-22 — CAM Muse Story-Driven UGC V3.3 (14 seconds)

- **Scope:** versioned creative prompt system and opt-in Muse Bridge contract, no new renderer, model, database or production deployment. Source commits `9824ef7e4` (implementation) and `25b24d861` (test assertion correction). User asked for real-life narratives instead of 12s head-turn/sway footage; six prior samples showed weak human motion and four sweatshirt-vs-C1717 mismatches.
- **Changes:** 13 theme categories, 26 source-grounded life stories, three camera perspectives; 0–3s context, 3–10s purposeful movement, 10–14s payoff. No raw listing text in generated prompts; SKU from CAM authority not inferred from title. C1717 is short-sleeve; G500/G180/G185 future profiles require authoritative metadata. Never fabricate props/actors/settings absent source frame; flat ink fixed 150mm below collar, exact approved artwork SHA.
- **Safety:** `CAM_MUSE_STORY_V33_ENABLED` defaults off. Worker must explicitly request `storyVersion=CAM_STORY_REAL_LIFE_V3_3` when enabled; claim pins V3.3 in existing JSON receipts and refuses incompatible legacy worker on a fresh job. Direct MP4 upload requires matching version and native 13.5–14.5s duration, fails before Drive write. Existing saved/partially saved V3.1 jobs and failed V3.2 pilot not regenerated or upgraded; V4 tracking/compositing independent. Storage receipt is not independent garment/print/motion QA.
- **Tests:** source Python syntax, targeted git diff, lightweight staging gate and pure prompt checks passed. GitHub CI on `9824ef7e4` discovered a brittle new test expecting the literal word `existing`; corrected its assertion to the actually enforced approved-scene wording in `25b24d861`. All additional V3.3 unit/claim tests checked so far passed; previous CI baseline continues failing historical SQLite ALTER COLUMN startup test and unrelated Listing Image thumbnail geometry browser QA. Full release health/acceptance pending. No additional dependencies, migrations, secret rotation, source-file deletion or production mutation.
- **Rollback:** leave or reset feature flag to OFF for new job claims; previously pinned V3.3 jobs must finish with capable worker or follow existing lease/failure flow. Never downgrade an existing pin into V3.1, delete verified Drive artifacts, or regenerate finished video variants.

### 2026-11-22 — V3.3 wardrobe/casting refinement

- **User request:** real-life story models wear jeans or khaki/chino trousers and have a natural, proportionate average/medium-to-moderately-athletic appearance. Do not interpret this as permission to alter a real person's body.
- **Implementation:** `CAM_STORY_WARDROBE_CASTING_V1` in `story_prompts.py`; all 13 themes include lower-body garment rules and QA rejects for wrong trousers, missing visible waistband/upper thigh, excessive bulk/proportion distortion, wardrobe/body retouch, and mismatches between 9:16 and 16:9. Only approved reference start frames that already support the look may be used; otherwise choose another or block. Legacy V3.1 and completed media untouched.
- **Verification:** dependency-free story construction smoke and source compilation PASS; full API tests via CI required. Feature flag `CAM_MUSE_STORY_V33_ENABLED` remains OFF in production until native 14-second Muse capability and independent garment/motion/print QA are verified.

## 2026-11-22 — User superseded V3.3 14s with final 12-second stories

- **Explicit decision:** keep every completed output at **12 seconds**; upgrade the
  narrative/wardrobe/QA to V3.3 without requiring an unavailable native 14s
  renderer. The V3.3 prompt version name is preserved for the existing Muse
  workflow, but the output contract is now 12s.
- **Renderer constraint:** Muse reports up to 10s native per take. The worker
  assembly proposal uses two genuinely moving source takes <=10s each,
  retains six real-time moving seconds per take, and joins 6+6 with one motivated
  cut. Single native 12s is permissible only when verified. No repeated,
  reversed, held, frozen or slowed frames.
- **Bridge:** Story V3.3 spec and claim pin target 12s, track max 10s source take,
  keep CAM_MUSE_STORY_V33_ENABLED default OFF, check final MP4 length 11.5-12.5s
  before Drive, and fail closed for any older 14s pinned contract. V3.1 saved
  variants and ongoing jobs, V3.2 failed pilot, and V4 PoC are unchanged.
- **Creative:** 0-3s setup, 3-9s motivated action, 9-12s payoff; C1717,
  denim or khakis, approved Native Master SHA, flat-ink 150mm collar clearance.
- **QA:** duration/codec verification does not equal real human movement,
  matching source, or Print QA: review content independently before approval.
- **Rollout:** source-only until CI, external Muse worker 12s capability and
  proper production backend release gates. No bypass of CodeLocal permissions
  or unrelated CI failures. See docs/operations/CAM_MUSE_STORY_V33_12S.md.
## 2026-11-22 — CAM Muse 12s FACE-ON + independent native hero images

- **Problem verified from user-provided Nativity videos:** both final MP4s show neck-down framing, very small human motions, and similar house/product setup. The files alone cannot prove a single source image was resized into two ratios. V3.3 previously shared a global story camera/prompt and did not request actual source JPEG/PNG proof before MP4 upload.
- **Source fix:** new `CAM_STORY_DUAL_HERO_FACE_V1` contract in `story_prompts.py`, with distinct `aspectPlans` (9:16 portrait and 16:9 landscape) and deterministic independent request IDs/seeds/action/camera. Full adult face must remain visible >=8s of each 12s video, with readable approved C1717 front artwork and jeans/khakis, real human action and a genuine 6s cut. No neck-down fallback or ratio-to-ratio crop/reframe.
- **Bridge:** new authenticated `POST /jobs/{listing}/hero/{vertical|horizontal}` accepts actual original JPEG/PNG bytes, validates native orientation, decoded-pixel hash, dHash, independent request ID/seed and private Google Drive receipt, and stores `hero_sources` in existing job JSON. V3.3 video upload requires matching source contract, recorded original hero hash and per-ratio request ID. Older workers cannot claim new V3.3 without source contract. V3.1 untouched, old saved assets immutable, no DB migration.
- **QA boundary:** image difference checks cannot independently prove face visibility or truly independent AI generations. Keep `faceVisibilityQa` and `videoContentQa` pending independent review, reject unverified imagery and camera-only motion; do not overclaim automation.
- **Deployment:** source changes only pending CI and reviewed privileged production release. Existing external `cam-auto-video` is NOT directly writable from this CodeLocal connection; provide exact task-update prompt, preserve 2-minute cadence and 2-listing canary.

## CAM_VIDEO_QUEUE_ANTI_STARVATION_V1 (2026-11-29)

Isolated production-baseline implementation. No migrations, dependencies, media writes or runner changes. Release must pass the targeted regression and live preflight; see docs/operations/CAM_VIDEO_QUEUE_ANTI_STARVATION_V1.md.

## CAM Muse Video Worker-Driven V1 (2026-12-01)

Bridge 1.4.28 candidate: independent verified account pool, tenant-scoped claim serialization, safe single recovery probe, real per-worker liveness diagnostics. No migration or credentials changed; 121 isolated regression tests passed. External runner adoption and production activation require readback. See `docs/operations/CAM_MUSE_VIDEO_WORKER_DRIVEN_V1.md`.

## CAM Telegram Control Bot V1 (2026-12-01)

Independent read-only Telegram polling service with fixed tenant-scoped reports and private chat/group operator authorization. Existing alert sender preserved. No migrations, dependencies, token changes or job mutations. 34 isolated unit tests and nine read-only live SQL smoke checks passed. Startup must verify bot identity, no webhook conflict and report readback; actual authorized user reply remains a separate acceptance check. See `docs/operations/CAM_TELEGRAM_CONTROL.md`.

## CAM SMS Color Match V3 (2026-12-01)

197 configured SMS colors, 195 reference photos, default 36-color C1717 print pool. Additive opt-in claim contract for new jobs; preserve old leases/receipts and existing generation provenance. Operator writes require tenant manage, exact SHA, expected revision, audit. No migration, new dependencies, credential changes or SMS writes. 93 backend tests and frontend typecheck passed. No independent new photographic classifier or bulk color certification. See `docs/operations/CAM_SMS_COLOR_MATCH_V3.md`.

## CAM Saved Listing Image Gallery (2026-12-02)

Additive read-only gallery mode with stable server pagination; season routing and the existing Picked/tenant ACL remain intact. Native Muse classification requires a matching worker-driven job, pack, artwork/source hashes, role, verified output SHA and 1600px dimensions. Legacy manifest/SMS readiness remains unchanged. 102 backend regression tests passed; the live-frontend-lineage UI tests cover source counters, newest pack selection, polling, delete reconciliation and view navigation (83 tests across the final targeted files). No migration, new dependencies, credential changes or image writes. Production verification pending.

## CAM final infographic recovery and V13 storage (2026-12-02)

Root cause of the Extension slot 11 error: noncentral output filename selection
used a ten-role dictionary even for a validated 13-role request. The fallback
uses the validated role map only for the newly added slots, preserving asset
IDs, legacy paths and central names. Final infographic recovery is a narrow
explicit opt-in using the existing authenticated claim route and durable replay.
Requires original owner, a provably unused isolated final grant, exactly twelve
verified unchanged roles, no deletion/hold/cooldown/pending write and actual
worker reconciliation. Only the additional scoped grant may reach attempt six;
its upload path rejects every role except 13. No migration, credentials,
provider restrictions, saved outputs or global claim cap change. Existing
strict fabric-composite pilot is not compatible with Native Flex pins and is
not verified on real moving fabric; keep it disabled for the two exhausted V4
cases until a genuinely different worker-side renderer path has evidence.

### Muse recovery continuity (2026-12-02)
- Scoped image recovery: autonomous_pool.py, worker_driven.py and test_worker_driven.py. Existing tenant/worker identity, exact receipt SHA and source checks, immutable media, attempt budget and single-renderer contract retained. Never infer local idle or outbox resolution from heartbeat/lease expiry. CAM receipt completion is a durable ledger decision; original worker ACK is independently recorded. Rollback uses prior immutable backend release; completed receipts and fenced lease history remain valid. No migration, new dependency or credential change.

### 2026-12-12 | Drive OAuth recovery

Reviewed the Google callback and managed storage lookup. New grants use a destination and Google subject digest as their identity. The existing encrypted records remain readable. Only grants for the same destination are superseded. Admin authorization, state binding, sharing restrictions and the job queue are preserved. Status responses mask accounts and allowlist codes. A service failure must never be presented as a successful connection. Tests cover separate roots, leased refresh rotation, denied admin, revoked grant, transient failure and cancelled consent. No schema migration, feature flag, new package or secret rotation. Use the approved backend release with --no-migrate and separate frontend deployment. Both can roll back independently with --rollback. Previous backend reads root metadata but cannot guarantee separation of future grants to the same Google subject. After rollback avoid reconnecting both destinations with a shared subject until updated.

## 2026-12-13 • Paired extraction status
Only the authenticated tenant and claiming image device can annotate a completed ChatGPT handoff matching the original job, listing and source hash. Gemini status derives from its server receipts. No activation claims, lease renewals, approval, provider calls, migration or secrets. Optional device reporting starts with the local monitor. Stop by disabling that task. Roll back the API with the prior immutable release. Existing observations are additive and ignored by older code.
Tested the patched API import and twenty observation cases including wrong device and tenant, stale samples, untrusted fields, partial Gemini timeouts, final receipt precedence and cancellation. Field checks use the actual agent inventory timestamp independently of the job clock.

Live Gemini review • 2026-12-13
Expose fresh monitor health for the processing listing in its tenant, using one agent lookup per page. A single pending Gemini task can report a hold. Expired leases retain precedence. Old observations cannot label the next task. Reads never mutate an active job. Thirty-one focused tests passed including wrong agent, wrong tenant, previous task, missing samples, stale worker, multiple tasks expired lease and partial ChatGPT recovery.


## 2026-12-15 · C1717 visual references

Picked fleet V4 binds the original source, precise region and immutable artwork to each photo. Main and Benefit inputs require matching visual receipts. Production release defaults to internal rehearsal with new listing claims closed, preserving extraction and existing results. See scripts/image_orchestrator/windows/README.md for scope, checks and rollback.

### 2026-12-15 / C1717 4.2 empty legacy packs

Recheck identity, prior worker, epoch, empty receipts, closed release, cooldown and queue state while holding the tenant lock. Tie the old retry to the exact picked plan and exclude it from recovery capacity. Staged SQLite tests for picked fleet and auto-missing recovery passed (28). Read-only preview matched three confirmed empty transfers. No receipt or approval was synthesized.

### C1717 reservation persistence

The first production reservation stopped before dispatch because a JSON field added after flush was missing on reload. The regression test reloads the row, checks the original reservation, rejects live, inconsistent or dispatched recovery, and starts only under a renewed ticket.

### C1717 source preparation

This exception is limited to an independent check after two minutes, before any Send, and once per confirmed transfer. All design, receipt, visual review and reservation checks remain in force.

### 2026-12-15 / C1717 source format

Receiver 0.11.266 accepted garment source names but rejected non-PNG bytes at upload. Patch 267 checks exact SHA, extension, MIME and signature for PNG, JPEG and WebP. Only the garment source may be non-PNG. Keep the existing lease, role, filename order and one-shot checks. Stage passed on all four installed profiles. Activation still requires an idle owner and an empty composer.

## 2026-12-16 · CAM ImageGen Simple V3

- V301 staged four SQLite WAL snapshots on the Windows host. Keep JSON authoritative until the CLI-aware writer, readers and exactly one graceful owner pass the host checks. Preserve the archived 01 worker and do not start a second consumer.
- V302–V304 separate receipt coverage from job status. Validate original tenant, child, slot, grant and saved gallery evidence. No automatic resubmission or silent promotion. Reconciliation found 23 missing remote receipts. One unverified local PNG remains under review.
- V305–V307 use bounded storage errors, serialize the shared review quota, share the source validator for discovery and claims, and precompute scan metadata before taking the tenant lock. Mutating dispatch decisions remain serialized.
- V308–V310 add short-lived negative capacity signals, idle backoff in Windows and a read-only responsive view at /api/v1/etsy-spy/image-agents/simple-v3. The status subroute uses the same tenant and etsy_spy.read permission. No schema, new dependency or secret changes.
- Verified 76 focused cases in isolated SQLite. One unrelated season bucket expectation failed in the broad suite and on unmodified 2ccb3f051. Preserve that separate regression.
- Roll back via the prior immutable backend release, disable Windows capacity reporting first and restore source files from the verified machine-local copies during idle. Do not rewind a ledger, reassign work or replay an uncertain receipt.

## 2026-12-17 — Picked pilot receipt gates

An optional listing target intersects live Picked membership at claim. The server filters existing dispatches under the tenant lock and checks again at start. A preview, failed final card or missing earlier approval sends the individual pack to review. The upload route uses actual PNG dimensions. Existing Send and storage receipts remain immutable. There are no schema or secret changes. Release through the normal backend path without migrations. Roll back the dispatcher first while idle, then the backend if necessary. Never retry a committed role to make a pilot pass.

### 2026-12-18 Picked color binding

The paired worker now reports the cached seven-shade plan with its existing start request. New production Picked claims require it. Existing in-flight grants may finish. Completion still requires all ten distinct QA receipts. The gallery displays planned, mismatch, candidate and operator-confirmed states separately. The card has no single-color assignment. The independent historical media reader and SMS publishing authorization are preserved.

Recovery uses bounded batches under the fleet lock. It verifies the same tenant, active device, dispatch, Picked epoch, pack, design, source, placement and complete set of saved content hashes. Preview is the default. Apply fills missing gallery evidence only. No worker queue, images, Drive files, SMS product or confirmed labels are replaced. Run a second preview to check idempotence. The receipt records the worker, original child, plan hash and per-output identity. A plan is not pixel-level confirmation.

No DDL, additional credential, dependency or permission changes. Tests cover stale receipts, wrong worker and tenant, overlapping updates, replay, palette changes, old upload size rejection, operator edits, completion and native gallery promotion. Rollback through the previous backend release, then restore the verified worker dispatch backup. Nested plan evidence remains inert on older versions.

## 2026-12-20 • Design retry assignment

The tenant-scoped candidate filter uses the closed receipt or the prior attempt owner. It preserves live leases and checks new work, pending images and eligibility before spending another attempt. Regression coverage includes re-pairing, provider restrictions, second-round rotation, queue ordering, expiry, late PNGs and the dispatch limit. No migration or credentials required. Revert through the previous backend release if routing regresses.

### 2026-12-21 Picked skill-only renewal

Use app.operations.picked_skill_renew with phase partial or retired and an explicit ID list. Check the selection and counts, then test the returned proof with rollback before applying the same scope. Any hold or changed proof stops the transaction. The operation runs behind the existing operator boundary with no HTTP route. It retains the old pack, plan, approval evidence and worker Send IDs. The queue still checks tenant, membership, deletion, SMS Discard, locks, live owner, master, references, color, QA and quota. Only the recorded children of the prior generation leave the per-slot check. Old child IDs remain globally fenced within the tenant. The new pack rejects old output hashes. No schema, dependency, provider, credential or role changes.

Tests exercise ten distinct fresh roles, held and retired states, rollback, stale grants, tenant isolation, replays, archive retention and manifest readiness. With no cutover yet, use the standard backend rollback. After activation drain active deliveries first and retain the generation-aware backend for reconciliation. Never revert a committed Send or delete Drive files to roll back. The prior backend safely holds mixed galleries but does not understand the active generation. A restoration requires checking for new sends, preserving their receipts and reviewing the archived plan separately.

- 2026-12-22 · C1717 review retains all nine unaffected roles and the card inputs when renewing only slot 2. Digest, lease, prior dispatch and archive checks gate the operation. Waiting priority changes only the order of eligible Main renewals. Test coverage lives in test_picked_detail_refresh.py.

### 2026-12-22 • C1717 quota handoff
The authenticated owner must reconcile the exact ticket and child at the original host. Only two additional fingerprints are in scope. The allowed fields include the approved Main digest. A changed receipt, a late file, a missing Main, a prior retry or another tenant prevents repair. Each new grant is serialized under the existing tenant lock. The original worker waits 30 minutes from the accepted report and remains subject to every availability check.

The Picked and Simple V3 suites passed 96 tests in a staging copy with the release Python runtime. No schema change, additional package, secret or permission change. For rollback drain active repairs or keep them in review, then use the backend release rollback and restore the Windows dispatcher and review tick from before-routing-1222. Preserve all archive files and Send entries. No gallery rollback or automatic retry of an ambiguous submission.

The same day, one more denial arrived while a short quota window was nearly exhausted. Two independent reads on its original executor after the settlement window returned the same proof. Both the local output and the Bridge delivery were empty. Only the matching fifth image can be reclaimed. A stale ticket or changed output remains blocked. The amended Picked and Simple V3 staging run passed 97 tests with one warning. This data-only extension to the allowlist uses the same controls and rollback steps as the handoff release.

## 2026-12-22 · Real-time Jenca portrait direction

Shorten the print detail to two seconds with constant camera travel. Choose
controlled occasion, gesture and response from approved context. Preserve V2.
A private operator run checks current photos and eligibility before reserving
a single start. Keep uncertain or downloaded candidates out of redispatch.
Tests cover motion, untrusted labels, operator authorization, late video,
budget, claim exclusion and timeout. See CAM_JENCA_VIDEO_FALLBACK.md for
review requirements and rollback. No migration or credentials change.

### 2026-12-22 • Codex workers 07 and 08 on machine 2

Picked scheduling and Simple V3 use an exact tenant and device lookup. The existing pairing, tenant lock, verified role and receipt checks remain authoritative. The Windows upgrade checks each installed file before changing the CLI binding, the dispatcher, review handling and the quota checks. It preserves existing work and rejects a mismatched worker, port, stale offer or unqualified profile. Authentication and enrollment remain separate local operations. The repository contains no user identity, browser data or login material for these accounts.

Staging passed 108 Picked, Simple V3 and fleet priority tests with one warning. Windows passed 47 routing, quota, delivery and review tests with the six existing registrations. Recheck the new workers after pairing. No migration, new dependency or change to existing credentials. Only the two dedicated Windows receivers need new credentials. No activation on missing identity, unknown quota or a busy receiver. To roll back, stop new offers for the new workers, drain any outstanding work, detach 07 and 08 from the local registry and supervisor, then run the Windows upgrade in rollback mode and restore the preceding immutable backend release. Retain journals, pending outputs and quota holds.

### 2026-12-22 • Automatic quota handoff on machine 2

The Windows dispatcher checks the archived CLI outcome, original thread, local files, delivery state, Bridge record and current authenticated CAM ticket. Only explicit terminal limit or credit denials qualify. Each inspection repeats the local checks after reading CAM. A timeout, ambiguous invocation, missing evidence, manual stop, late image or changed owner cannot generate a new grant. The original executor must attest twice, at least 60 seconds apart within 15 minutes. The API checks the same plan and Send history under the tenant lock at report, claim and start. The prior executor waits 30 minutes. Allow at most two replacements per role, with a prior quota receipt required for the second. Keep every previous Send and receipt.

Install the quota module beside the CLI binding and run the matching Windows installer after the backend update. The existing five-minute scheduled tasks check quota holds. Both windows must be fresh and above the one-percent reserve before requalification. Keep provider cooldowns separate from base usage and never clear manual pauses. No schema, credential, permission or dependency changes. The paired executor is trusted to report its local files accurately. An unavailable original host can delay reconciliation. Stop new automatic repairs with CAM_PICKED_QUOTA_HANDOFF=0, drain any in-flight work, run the quota installer in rollback mode, and restore the preceding backend release if needed. Preserve all evidence.

The updated suite passed 120 tests in staging with one warning, including a second authenticated worker claiming the original missing role and repeating the same start without duplicating the Send. The Windows check ran 51 tests successfully. Existing image jobs stay on their current owner until completion or a verified empty denial.

### 2026-12-23 | Handheld Jenca comparison
Checked product identity, private CAM source, preservation of prior attempts, duration, price limits, missing evidence and unknown outcomes. See docs/operations/CAM_JENCA_VIDEO_FALLBACK.md for deployment and rollback. No schema or credential change. Visual review is independent of provider completion.

### 2026-12-23 • Handheld v2 review
The isolated batch honors prior media, per-tenant current artwork, verified Drive folders,
existing control and operator locks and the fixed reservation cap. Negative paths cover
unsafe anatomy, stale evidence, missing pilot verification and an exhausted budget.
See CAM_JENCA_VIDEO_FALLBACK.md for sampling limitations and rollback.

### Single-take amendment
Preserve the first pilot and its charge, fence the explicit retake separately and count it
against the same 27 starts. No database schema, new dependencies or credential changes.

### 2026-12-23 | Per-product Jenca review
Retain the reviewed 9403 defect and its receipt. Check archived identity before
advancing any other listing. Keep camera style advisory and product integrity strict.
Review checkpoints and rollback are in CAM_JENCA_VIDEO_FALLBACK.md.

### 2026-12-23 | Jenca final failures
Three confirmed failures before visual review justify slowing subsequent
starts. Preserve reservations, restrict diagnostics to known categories
and keep the existing wallet and authorization checks on each new request.

### 2026-12-23 | Grok Imagine Video fallback
The owner allowed the standard Grok Imagine Video model for new automatic
portraits after repeated Lite failures. Recheck route and quote at reservation,
preserve failed jobs and match the original model at collection.

### 2026-12-23 | Reconcile refunded server failures
Jenca confirmed six server errors and 3456 credits released. Check exact
refund evidence twice and strictly limit each product to one replacement.
Tests cover mismatched model, cost, ID, output, unconfirmed errors, stale
receipts, dry runs and duplicate rejection.

## 2026-12-31 CAM performance and availability

The HTTP-only entrypoint starts no periodic job coordinators. Selected GETs use
the new loopback listener. All mutations prefer the primary. The fallback is for
connection errors only, with no opt-in to non-idempotent replay. Both listeners
use the same authorization dependencies. The worker processes, stored leases,
attempt counters, filters and idempotency keys stay intact. The watchdog now
requires failed local liveness checks in consecutive rounds on the same PID.
Dependency readiness remains a deployment check.

Deploy the two optional PostgreSQL indexes concurrently as the table owner
outside any transaction. Verify indisvalid and indisready. If validation was
interrupted, reindex only that new index concurrently. No application rows or
Alembic revision change. Keep the old release available and deploy with
--no-migrate --no-restart --no-cleanup. Check and activate routing using
deploy/tools/cam_web_performance.py after the immutable release switch.
Verify the reader revision and health before a primary-only restart.
Deploy frontend with the normal provenance guard. Observe 5xx and active leases.
Use the normal frontend rollback if needed. To revert the backend, first run
the routing tool with rollback once the primary is healthy, then use the
backend rollback with --no-restart and restart only the API. Restore the old
watchdog with its installer. New indexes are backwards compatible. Optional
DB rollback is DROP INDEX CONCURRENTLY on each new index separately.
No new package, billing path, external host or credential is required.

## G18000 front Main · 2026-12-31

The new front renderer uses a 12 inch M zone, quarter-inch side clearances and a one-inch inset below the 3.25 inch zone start. Taller artwork keeps its aspect ratio within the remaining 13 inches. The 11.5 × 2 example centers 5.25 inches below the seam. Preserve the master, small logos, source-resolution limits and non-front placements.

Validation passed for 92 backend tests, 4 worker tests across 18 real blanks and a matching 10,032-case geometry digest. Deployment uses the normal backend release workflow with no migrations, new dependencies, network, credential or permission changes. For rollback retain the prior deployment and restore each changed Main from the private version snapshot after checking for subsequent revisions. Old workers can still produce historical renderers, so cross-check the live worker on release.
