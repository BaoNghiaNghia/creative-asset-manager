# Muse runner integration: CAM Muse Bridge 1.4.15

Status: CAM backend deployed. Runner-side integration is not confirmed until genuine worker events arrive. No new automation or worker account is required.

Apply to the existing Muse-01 and Muse-02 tasks, in place. Keep the existing scheduler, authenticated worker transport, role/standby policy, current story and hero rules, and verified output handling. Never create synthetic renderer proof or regenerate completed ratios.

## Install
Copy muse_observability_outbox.py into each existing runner's persistent runtime directory. Use separate private outbox directories for muse-01 and muse-02, not a temporary folder and not a shared directory. Never put bearer tokens, command/video lease values, images, prompts or raw provider responses in the outbox.

The transport callback must use the existing account-specific authenticated full-response HTTP helper:
POST /api/v1/muse-bridge/automation/events
JSON body: {"events":[...]}
Return (integer HTTP status, decoded JSON object, response headers). Use a bounded request timeout. Do not expose credentials in log or exception messages.

Read GET /api/v1/muse-bridge/workers/config at each normal configuration refresh. Require observability.enabled and version CAM_MUSE_OBSERVABILITY_V2. If disabled, leave the core runner behavior unchanged.

Example:
    from muse_observability_outbox import Outbox
    out = Outbox(existing_private_persistent_worker_dir / "telemetry", send_events)
    out.emit("RUN_STARTED", state="polling")
    out.heartbeat("polling")
    out.flush()

Wrap local telemetry failures in a nonfatal logging boundary so they cannot prevent the existing command claim/complete or media delivery. Keep the existing full-response/lease validations. Outbox replay never grants authorization.

## Original artwork source (CAM Bridge 1.4.18+)
Read artworkSourcePolicy in workers/config and artworkSource in each job/command. After a legitimate claim, GET the authenticated job artwork path as binary PNG. Check X-CAM-Artwork-Variant=original and compute SHA256 of the entire downloaded bytes. It must equal artworkSource.expectedSha256 and X-CAM-Artwork-SHA256. Use the original unmodified bytes for garment print/hero creation. Never use thumbnails, previews, Etsy product photos, browser screenshots or resized/re-encoded artwork as a substitute. Existing approved heroes may be reused only when bound to the same artwork SHA and current workflow. The isolated transparent design is not a video start frame; generate/render the approved wearer/hero. Missing originals or mismatching bytes are ARTWORK_UNAVAILABLE; do not generate or fall back to a thumbnail. No new claim fields, extra renderer call or extra task is required.

## CAM-authoritative dispatch (CAM Bridge 1.4.19+)
For new work, read workflowController from workers/config, then GET /commands?limit=20. Consume executionContract.nextAction and its commandClaimHeaders. Do not join discovery to /reviews or a local review cache. The /reviews collection contains pending review tasks, not the full historical QA ledger. Read /jobs/{listingId}/artwork-qa only if a current QA record needs inspection. A CAM-selected create_video uses the existing SHA-matched QA record and still requires actual command and job claims. Artwork review compares the exact Original PNG to the reference design and placement; the original listing garment need not be C1717. Use a genuine adult C1717 wearer in the generated hero and output video. Preserve all genuine holds, provider refusals, renderer availability and cooldowns. Only follow the exact live videoJobClaim body for this job; fresh Story Lite does not require legacy geometry/two-take proof. Keep prior pinned legacy contracts intact. One renderer operation, then upload and complete the required aspect as soon as CAM verifies it; never wait for a deferred ratio. Preserve existing scheduler and real telemetry.

## Receipt acknowledgment recovery (CAM Bridge 1.4.20+)
A lost HTTP response after a genuine successful video completion is not a renderer failure. Keep the exact success completion request securely until CAM acknowledges it. On timeout, replay that exact request to the same command /complete endpoint with the same original command lease. For up to 24 hours CAM can acknowledge a matching already committed receipt without a new claim, without modifying state, and without generating another video. If CAM rejects the retry, inspect the existing video-status receipt and ordinary lease recovery; never generate an already verified ratio or transfer a lease. A re-review command authorized by a CAM operator follows the same normal artwork review requirements. Never reuse the archived failed review as a new PASS.

## Progress watchdog (CAM Bridge 1.4.21+)
Inspect videoProgress in /automation/diagnostics when eligible work is not advancing. Use its CAM-observed discovery, claim and storage signals to diagnose routing and contract errors. A lease is not proof of renderer success. Do not restart a running renderer, renew another worker's lease, bypass cooldown or turn a genuine QA hold into a pass. Preserve the existing task, one active renderer, the exact claimed workflow and Original artwork verification. This watchdog observes; normal queue recovery and authenticated runner actions still own state transitions.

## Latest Design Original (CAM Bridge 1.4.23+)
CAM selects the latest saved Native Master generation for each synced listing. A changed original SHA is a new artwork revision, not a retry of the old render. Do not cache completed listings, QA, or hero images by listing ID alone. Always use the live SHA-bound execution contract and download the claimed Original. If CAM replies ARTWORK_VERSION_CHANGED, refresh discovery and do not render the old revision; normal lease recovery handles any unstarted command. Active job leases stay pinned until completion. Identical original bytes and thumbnail changes do not cause regeneration. Historical Drive media remains intact. Genuine operator/provider holds still apply.

## Runner checkpoints
- Start the current run: RUN_STARTED, WORKER_HEARTBEAT.
- Normal polling: POLL_SUCCESS or QUEUE_EMPTY when actually observed.
- Actual successful claims: COMMAND_CLAIMED, JOB_CLAIMED with the real command/listing identifiers.
- Actual verified source: HERO_READY.
- Before a real renderer call: RENDER_STARTED.
- Actual renderer failure: RENDER_FAILED with real provider status and applicable error enum, e.g. PROVIDER_UNAVAILABLE for 502/503/504, PROVIDER_RATE_LIMIT or VIDEO_DAILY_BUDGET_EXHAUSTED for a confirmed 429. Record actual Retry-After only when present.
- Cooldown transitions: COOLDOWN_STARTED / COOLDOWN_ENDED.
- Successful upload and actual CAM acknowledgment: VIDEO_UPLOADED / CAM_ACK_RECEIVED.
- Actual end: RUN_FINISHED. Unexpected error: WORKER_ERROR.
- During actual runner activity, idle/cooldown checkpoints and render polling, call heartbeat with the current real state every 60 seconds when possible. For blocking renderer calls, integrate a scoped heartbeat into the existing runner lifetime if supported; do not launch a separate process that can claim the worker is alive while the runner is dead.
- At each checkpoint use flush with bounded timeout; retry on later checkpoints. Existing scheduling remains unchanged. Reopen the same outbox on restart.

Telemetry does not renew command/video leases. Continue existing command heartbeats only while a legitimately claimed lease is held. Preserve quota policy and worker eligibility: Muse-02 cannot take production video work until CAM's independent renderer verification gate passes.

## Acceptance checks
1. Read /automation/diagnostics using existing authenticated access.
2. Run the existing tasks normally, without a forced generation or duplicate claim. Confirm each worker's genuine RUN_STARTED and WORKER_HEARTBEAT events in /automation/events, and heartbeat age <180 seconds.
3. For actual work, confirm event order and matching real commandId/listingId.
4. Simulate a telemetry-only network failure using offline tests, not a renderer outage. Confirm original event IDs survive restart, duplicate retry is safe, rejected IDs are quarantined, and only accepted/duplicate IDs are removed.
5. Do not mark the worker executable solely because telemetry arrived. The CAM upload receipt and independent renderer verification gates remain separate.

Tests on CAM: python3 -m unittest discover -s ops -p test_muse_observability_outbox.py -v

## Native video direct (CAM Bridge 1.4.24+)
CAM_MUSE_NATIVE_VIDEO_DIRECT_V1 supersedes local video-processing requirements.
For native Story Lite jobs, use the actual MP4 returned by the renderer in the
requested ratio and upload its exact bytes directly. No FFmpeg/FFprobe,
remux, conversion, padding, stitching, frame extraction or external probe.
Do not treat a missing optional metadata field as a failure. Retain genuine
provider results, latest Original SHA, owned leases, required CAM headers,
verified Drive provenance and receipt ACK. A storage receipt is not content
QA PASS. Strict historical pinned contracts still require their declared
contract evidence; do not fabricate or downgrade a previous pin.

## Durable provider cooldown (Bridge 1.4.27+)
The API stores cooldowns under its existing systemd STATE_DIRECTORY in a private
muse-worker-state subdirectory, not the read-only registry directory. Legacy
records remain readable; the later recorded deadline wins. Standalone admin
readers must select the same directory via STATE_DIRECTORY or
CAM_MUSE_COOLDOWN_STATE_DIR. Do not make the registry writable.

On an actual provider daily-budget HTTP 429, report /workers/cooldown with
providerStatus=429, reason=video_daily_budget_exhausted, the actual Retry-After,
and cooldownUntilUtc when the observed absolute deadline is known. Replay the
same deadline after reporting failures; do not start a fresh countdown each
cron tick. Older relative daily reports do not slide an active daily cooldown.
An HTTP 503 is not a saved cooldown; retain the local hold until synchronization
succeeds. Use videoClaimAllowed and reviewClaimAllowed separately.

Only for a new command with a matching live command lease and no accepted or
uncertain render during that reservation, after the daily cooldown is persisted,
POST /commands/{commandId}/yield with lease, reason=video_daily_budget_exhausted,
retryAfterSeconds (the actual remaining/backoff value, subject to existing
schema limits). If a paired job has been claimed, also provide jobLease and
providerRejectedBeforeRender=true ONLY when the actual provider response rejected
before any video generation was accepted during that lease. A successful yield
refunds just the current reservation atomically, never past attempts. If work
was accepted, status is uncertain, receipts changed, the lease is stale, or
the baseline is unavailable, use ordinary reconciliation; do not assert false
evidence or release an active renderer. No provider quota is reset or bypassed.

## Muse Gateway Lite V3 candidate (not activated)

- The protected CAM registry binds the physical account to exact Image and Video identities. The per-account activation record is an operator-owned reference to reviewed binding, drain and integration evidence. It is not evidence by itself. Do not add activation records until all legacy renderers/outboxes are reconciled and every admitted receiver is independently reviewed. Never remove an active record as a shortcut to release a resource.
- The existing render-resource row is the capacity-one transaction fence. Image pack and slot-rerun claims and the Video parent command persist the grant; child/replay/heartbeat operations validate or renew the exact pin. Unfenced Image legacy claims are blocked for activated identities. Existing business completion is not provider idle proof. A pinned resource remains reserved pending trusted exact-attempt reconciliation; do not activate this candidate before that release path and rollback are proven.
- The internal muse2api transport targets the pinned upstream revision e316a463756422d078cd30e493306ed86247e3a9 (0.5.0). It uses an isolated server-configured loopback endpoint and a dedicated generation credential, not an admin credential. Before any real use, require provider-authorized access, independent source/security review, strict authentication (remove the permissive CLI authentication fallback), private authenticated media delivery, one verified account per instance, no public exposure, and fail-closed approved egress. No cookie import or instance provisioning is performed by this adapter.
- Before submit, the existing CAM owner must persist the exact durable submission intent and own a verified account lease. Persist the returned provider task ID against that intent. Poll that exact task on the same account. A missing task, ambiguous POST or interrupted upstream task after restart is reconciliation-required; never infer that nothing rendered and resend. Provider status and downloaded bytes are not a CAM QA/storage receipt or verified idle proof. The adapter has no installed scheduler call site or automatic release path yet.
- The compact existing Muse Monitor summarizes registry binding and CAM reservation state, not provider login. Connection controls remain unavailable until the authorized enrollment flow is implemented. No new dashboard or service is required.

### Durable submission and isolated build (candidate)

- `gateway_submission.py` provides internal one-shot submit/poll using the existing business JSON and account resource fence. Commit the exact unit/epoch/request digest BEFORE sending a single POST. Missing task ID, unknown submission, interrupted task or duplicate upstream task ID remains a hold. Poll only the stored task on the same account. Existing verified image receipts can confirm an exact matching fetched SHA; transformed images, story takes and final video need their actual trusted lineage/import integration. No worker-controlled release and no automatic dispatcher call site yet.
- Build the minimal private image only after authorized review, using the upstream named context pinned to commit e316a463756422d078cd30e493306ed86247e3a9 and `infrastructure/docker/muse2api.Dockerfile`. The two-file authentication/media patch is verified against the exact upstream blobs. It disables permissive CLI authentication fallback and requires authenticated, non-public media responses. This is not a complete upstream security audit or a verified running image.
- `infrastructure/docker/docker-compose.muse-gateway.yml` is a candidate with four separate opt-in profiles, isolated volumes, loopback-only published ports, and pre-existing approved egress networks. Require a reviewed immutable image digest, measured memory limit, distinct protected per-account environment files and independently verified proxy-only egress for BOTH Chromium and Python. External networks do not create or prove a firewall policy; provision and verify the actual network restrictions before starting any profile. Do not expose the instance through a public reverse proxy. Keepalive is off until authorized compatibility review. Local healthcheck is process health, not provider login proof.
- Do not activate production or start a real provider request until provider authorization, exclusive account ownership, durable task/receipt lineage for both workflows, independent terminal/idle/outbox reconciliation, rollback and required CI/review have been established. A syntactically valid Compose or locally passing fixtures are not a canary.

### Shared capacity discovery and completed-image reconciliation (candidate)

- Existing Image claim/discovery and Video short/long poll paths now consult the same existing account resource before scanning new work. This is a read-only hint, not a reservation or fairness scheduler; the transactional resource claim remains authoritative. Pinned work, replay and delivery stay on their existing paths. A missing, busy or expired/unreconciled resource does not advertise new work for that activated account. Legacy/unactivated behavior is preserved.
- The internal `reconcile_completed_image` function is limited to a completed Image pack or exact-slot operation whose provider journal entries have verified direct-output SHA lineage. It checks all required CAM receipts, no pending upload/outbox, exact owner/epoch and current verified binding; re-reads recorded provider tasks, checks single-account idle readiness, then rechecks the same ledger snapshot before atomically clearing the resource and preserving the release receipt. No new public endpoint, no worker-provided idle boolean, no timeout-based release. Requires the independently verified exclusive CAM-owned provider transport and an admitted dispatcher; upstream readiness alone cannot establish that ownership. Full provider calls, slot branch, transformed/composited lineage, video two-take lineage and failure/unknown-submission reconciliation still require integration validation. Do not activate production on fixture tests alone.

### Exact-slot and native-video terminal reconciliation (candidate)

- Exact-slot release now has a fixture exercising the existing Picked and gallery tables: staged output is insufficient; the published row must match the exact replacement source job, original media SHA, verified Drive identity and dimensions. Sibling roles and prior image records remain intact. The journal fixture declares its own Picked model/table rather than relying on another test's import order.
- Direct final MP4 submission/import/release is limited to jobs already pinned to the existing Story Lite native contract. It requires the exact parent/child pin, command and attempt scope, required aspect ratios and CAM-verified untransformed Drive receipts with the exact fetched provider SHA. A strict two-take job cannot use the direct-final shortcut. Both parent and child active pins are cleared atomically only after closed business scope, all required direct outputs, task readback and idle readiness, and unchanged ledger evidence; release history and pending visual QA are preserved. Video lock order is command, listing job, resource. The new tests exercise both aspect receipts, incorrect SHA, changed native-byte evidence, incomplete command and provider busy. These are isolated fixtures/mock transport, not real provider or Drive QA. No dispatcher call site or provider exclusivity proof yet; strict two-take/intermediate lineage, failure reconciliation and active four-account enrollment remain open. No production activation.

### Shared cooldown and bounded dispatch step (candidate)

- For explicitly activated accounts, the existing shared resource admission checks the paired worker's provider cooldown before changing the owner/epoch; discovery uses the same read-only rule. An unclassified Image provider cooldown blocks fresh Video work conservatively. A Video-only daily budget does not block Image after the separate general provider rate-limit deadline expires. Missing/corrupt protected cooldown state fails closed. Preserve existing pinned work, legacy scheduling and all receipts. Provision the existing protected cooldown directory before activation; no new storage or schema. This check does not cancel a provider request already in flight.
- The internal `gateway_submission.advance_once` is the bounded runner-facing execution step for an already claimed exact unit. It selects one submit or poll via the existing durable journal and exact account pin. On restart, journaled task IDs take precedence over render arguments; ambiguous submissions and failed/cancelled units remain held, even when another account is available. A fetched result is returned as media_pending_import, not a storage or QA receipt. Only the existing verified import paths can mark imported, and terminal reconciliation still owns account release. The function has no installed scheduler call site; real authorized exclusive runner admission, eligibility/fairness, heartbeat and import integration, transformed/strict story lineage and private CI/canary remain required. Do not invoke it from an unverified provider runner.

### Bounded dual-flow offer matching (candidate)

- `command_queue.plan_gateway_dispatch` consumes at most 160 offers already evaluated by the existing authenticated discovery and claimAllowed paths. It rechecks exact registered account mapping and shared resource/cooldown availability, then uses ordered augmenting paths to fill up to four distinct account slots and avoid duplicate flow/work IDs. No fixed Image/Video partition or additional queue. The caller must negotiate the real business claim and verify the exact pinned account before calling advance_once. A plan is never a claim.
- Aging policy: 30-minute tiers, explicit requested reruns receive one additional tier, then explicit priority and oldest ready time. This avoids permanent starvation by newly arriving reruns; it does not promise a fixed wait time under overload. Actual eligible-discovery and external runner adoption remain separate gates. Do not replace existing source/receipt eligibility or reassign active jobs.

### Independent PostgreSQL gate (candidate)

- The existing PostgreSQL 12.22/16.4 integration matrix now explicitly includes `tests.integration.test_muse_gateway_postgresql`. Four cases exercise the actual resource transaction against migrated PostgreSQL: simultaneous Image and Video claims for one physical account, four independent mixed grants, rollback of the resource and business attempts, and one durable submit intent under concurrent calls. Registry/operation inputs are synthetic; no real provider traffic or proof of rendered media.
- The test requires an explicit disposable integration DSN with the existing CI loopback host, database and test user. No fallback to production DATABASE_URL, no local test database provisioned on VPS. Local import/skip and syntax checks are not concurrency proof. Do not activate until independent review and the authorized CI matrix run pass.

### Exact account restart and receipt recovery (candidate)

- The existing `gateway_submission.resume_account_once` entry point reads the explicitly activated physical account's shared resource owner and reconstructs only the exact durable journaled unit. It does not guess a new prompt/role/aspect, submit a provider POST, acquire a lease or move work to another account. Absent/ambiguous/multiple pending intents, changed scope, mismatched owner and failed/cancelled tasks remain held. A known task remains readback-eligible after a business lease expires, without reviving the lease.
- If the exact direct-output receipt has already been saved, use existing image/native-video import verification to recover the journal without another fetch/upload; an existing conflicting receipt is a hold. For already closed work with imported journals, call the existing strict image or native-video terminal reconciler: exact storage and outbox proof, known-task status, provider idle, current binding and final ledger CAS are still required. No shortcut for transformed outputs, strict two-take video, failure or unknown submission.
- An idle account or a live claim without a journal returns only an advisory state. Fresh work still requires authenticated existing discovery, actual business claim, exact render contract and `advance_once`. Call these bounded operations from the existing independently verified exclusive runner; no new service or scheduler is installed. All provider traffic in the tests is mocked. No real account enrollment, provider readiness or release proof is asserted.
- The existing Muse Monitor now renders four responsive account cards using exact tenant-scoped resource/business pins, recorded receipt progress, cooldown and lease expiry, 24-hour exact account release job counts, and observed heartbeat signals. These are CAM records, not provider connectivity or file/visual-QA totals. The slot-rerun receiver records a heartbeat without renewing an unchanged-progress lease. No new account control or activation endpoint is exposed.

### Exact offers through existing claim receivers (candidate)

- For explicitly activated Image identities, GET /api/v1/muse-bridge/image-jobs?gatewayOffers=true&gatewayAfter= returns up to 20 normalized eligible offers. Scan at most 100 fresh listing candidates per poll, follow gatewayNextAfter and cycle the cursor. Existing source, flow-control, policy ACK, retry exclusion, retired-job, reconciliation and shared-capacity checks still apply. A fresh offer binds the selected Native Master descriptor; retry and rerun offers identify an existing job. Discovery does not create a job or reserve the account.
- POST the existing /image-jobs/claim-next with gatewayOfferId, persisted claimRequestId and claimSecret; negotiate the existing slotRerunProtocol for a rerun. Claim the exact offer or return 409; never silently fall through to another fresh job. Existing replay fingerprints include the offer identity. A stale, blocked or previously owned operation must be reconciled through its original protocol.
- For activated Video identities, GET /commands or /commands/wait with gatewayOffers=true projects fresh pending create_video commands from the existing gated discovery. Reviews and generic tasks are not render offers; continue their existing authorized flows. POST the existing /commands/{commandId}/claim with X-CAM-Gateway-Offer-Id and existing required policy/contract headers. The command/artwork/attempt snapshot must still match and the transaction must reserve a shared account. The existing paired video job claim remains mandatory; no new queue or grant endpoint. Video discovery order limits the offered eligible set, while shared age-tier ranking selects among these offers.
- The internal plan_gateway_dispatch_from_polls accepts at most eight existing authenticated discovery responses, validates their normalized wire shape and invokes the same account-binding/capacity-rechecked matching policy. Use only responses obtained through the existing authenticated paths, not caller-invented offers. A match is advisory, and claim receivers remain authoritative. After an actual grant, the admitted exclusive runner must use the exact persisted business/account pin, existing render contract, advance_once or resume_account_once and real import/QA paths. The external live runner call site, transformed/strict-story lineage, provider enrollment, private CI and canary are still required. These changes do not activate a scheduler.

### Direct provider receipt import (candidate)

- Existing Image pack and exact-slot Rerun upload receivers now validate a present current-unit provider journal against the actual incoming SHA, task ID and unchanged shared pin, before Drive upload and again before saving. A matching verified receipt commits the journal import in the same transaction; exact replay preserves the first import timestamp and does not store a second copy. Rerun stays staged until the existing completion receiver publishes it. Existing unpinned work and nonjournaled local output keep their existing contracts; no provider lineage is inferred for them.
- The existing Story Lite native MP4 receiver similarly validates the pinned command/job/ratio scope and exact journaled media before and after storage. Lock order is parent command -> child job -> shared resource, with the transaction closed before remote storage. Receipt + journal confirmation are atomic; QA remains pending and account release still requires independent terminal reconciliation. Strict/two-take and transformed/composited lineage are not converted into native direct output. Do not use these changes as proof of live provider/Drive delivery or readiness.
- CI note: the old test_muse_story_prompts suite was compared on the prior router and candidate with the same isolated test inputs. Both yielded 6 failures and 16 errors across 32 tests (legacy contract version/duration expectations and obsolete direct-call fixtures). Those failures remain a review/CI obligation; they are not counted as passing or waived. The scoped current HTTP claim/import, adapter and journal suites passed.

### Observed adapter throttling (candidate)

- A 429 response from the account-pinned transport records the general provider rate limit in the existing paired account cooldown store, after checking the current business/resource owner and physical binding. The Retry-After delta or HTTP date is normalized to the existing 60..86400 second policy bounds; absent/invalid header uses a 120-second conservative backoff, not an inferred provider deadline. Do not infer a Video daily budget from the response body. An unresolved submission retains its account fence even beyond the backoff; no automatic retry, lease release or account switch.
- Shared admission checks general provider cooldown for both flows inside the existing resource transaction. Keep the existing Video-specific daily-budget/review behavior and do not renew or revoke active work due to cooldown. Local/mock 429 tests are not proof of actual provider throttling compatibility.

### Bounded existing-runner round (candidate)

- The internal `gateway_submission.dispatch_round_once` connects existing recovery, normalized authenticated offers, exact shared-capacity matching, actual existing claim callbacks, durable submit/poll, direct media import callbacks and CAM receipt readback. It is one bounded invocation, not an installed scheduler or HTTP route. The existing exclusive, independently reviewed runner must supply protected per-account adapters, current real discovery responses, actual authenticated claim/replay, reference preparation and existing QA/upload callbacks. Do not give a worker direct database access to invoke this internal function. Missing receipt, expired lease, malformed poll, callback error or mismatched persisted grant never authorizes another submission. Account errors are returned as separate sanitized states.
- New Video Gateway offers and exact-offer grants are limited to the existing Story Lite native output contract. Original discovery items, legacy and strict story endpoints remain unchanged; no strict/two-take conversion. Direct Image import accepts PNG and direct Video import accepts native final MP4. Transformed/composited output requires reviewed lineage rather than invented receipt proof. General cooldown is checked before every provider network call and before persisting a new intent; local ACK/heartbeat/readback of stored receipts stays available. Video-specific daily budget defers fresh video only.
- SQLite/mock tests exercise a four-account concurrent round with 3 Image + 1 Video, recovery before fresh dispatch, account-specific failure, exact grant mismatch and an importer falsely reporting success. No actual provider identity, external runner adoption, readiness, quota compatibility or Drive storage is established. Runtime review must cover bounded callback duration, memory and media limits, actual provider/API compatibility and verified one-at-a-time account cutover. No production activation until all gates pass.

### Runner deadlines and restored Story regression (candidate)

- Bounded runner callbacks now have internal default deadlines: claim 30s, prepare 90s, direct upload 180s. The adapter bounds total cooperating asynchronous JSON/control requests to 60s and media transfers to 180s, in addition to its socket timeout. Existing runner callbacks must cooperate with cancellation and persist their real claim/upload outbox; a timeout does not prove a remote write was cancelled. No automatic grant release, provider resubmit, or transfer on timeout. Recover the exact durable owner/receipt in the next existing runner invocation. Non-cooperative blocking runtime behavior still needs actual runner review.
- Historical Story tests now use explicit strict/two-take fixture flags and current request/placement acknowledgement, current model tables, exact Native Master fixture, independent hero and actual preflight receiver before mocked Drive upload. Strict 12s output is not redefined as Lite; a separate test checks Lite's six-second target. The V3-0120 baseline failures are resolved in this local suite; independent private CI/PG, calibrated/composited lineage for Gateway and actual renderer/Drive evidence remain release gates. No production policy or account state changes.

### Exact parent-only Video recovery (candidate)

- The exact-offer Video command claim persists its offer ID. The existing job claim receiver rechecks the parent/child attempt baseline, artwork, saved ratios, unstarted child and current direct Story Lite contract under parent-first locks. A changed contract, child, expired grant or foreign pin cannot authorize recovery.
- The bounded round can expose await_video_job_claim and invoke the existing runner's optional claim_video_job(owner) callback. It must use the real authenticated child receiver, retain the actual lease grant in the authorized runner outbox, and must not claim a new parent. No provider call in that step; re-read exact ownership before preparation in the next invocation. Lost child ACK after commit preserves the grant; this does not reconstruct a missing raw lease token. If the existing outbox has no token, reconciliation remains required.
- HTTP fixture regression covers strict/policy drift, changed attempt baseline, missing callback and child commit followed by callback timeout. No live account enrollment or external runner adoption established. V7 compositor uses a separate trusted origin and central admission ledger; do not route it through the direct worker-driven receipt as if its output were native provider bytes.

### Receipt-bound business completion (candidate)

- The existing bounded round now distinguishes all required journaled media imported from business completion acknowledged. Image pack completion requires its existing 13 saved receipts and resolved intents; slot Rerun requires its exact staged receipt and storage. Video checks the required native final ratios, exact journal task/SHA, pinned contract and verified existing Drive receipts; the both-aspect upload may already have closed the child lease while the parent is still claimed.
- Optional trusted existing-runner complete_operation(owner) calls the original authenticated success completion receiver, retaining real grant tokens and genuine outbox/QA/idle evidence. No fabricated rendererIdle report is generated by the gateway. Callback return alone cannot mark completion; re-read the same persisted owner and state. A terminal business ACK still leaves the account reserved until a subsequent existing provider task/idle and receipt CAS reconciliation. Do not clear or transfer an account on a missing ACK.
- Scoped tests include actual existing Video command completion HTTP receiver after journaled upload, a both-aspect child-closed fixture, changed receipt evidence and Image outbox mismatch. Mock provider/Drive and SQLite only; independent runtime and PostgreSQL CI remain mandatory.

### Additional account pre-enrollment (candidate)

- Keep existing Muse-01/02 credentials, sessions, active jobs and existing runner unchanged. For the two new independent authorized accounts, reserve Video identities muse-03/04 and Image identities muse-image-03/04. These are enrollment names, not evidence of physical provider identity.
- Use the existing secure operator enrollment process: distinct private random bearer per flow, fingerprint-only server registries, separate secure handoff into each account's approved credential transport. Do not transfer raw tokens via chat or copy sessions/outbox. Deploy reviewed compatible receiver before modifying the protected registries. The new Video credentials remain pending_activation and config-only; the new Image identities require an explicit account binding before any legacy unpinned claim and remain blocked for additional physical accounts until activation. Existing mapped base-account drain behavior is unchanged.
- Preflight only: GET /api/v1/muse-bridge/workers/config and GET /api/v1/muse-bridge/image-jobs/config with the appropriate individual credential; verify exact worker ID and no new claim permission. Once actual runtime/renderer identity, policy ACK, independent lease integration, CI and authorized canary are verified, activate through the existing protected operator registry. Do not switch globally to the four-account roster or mark readiness from a successful credential check.
- No separate Muse2api deployment is required merely to prepare the existing worker-driven enrollment. Runtime compatibility and shared account exclusivity still need proof before operating new workers; the provider session stays in its authorized account.


## Pending additional account enrollment (config-only backport, Bridge 1.4.29)

This is a narrow backport of the Gateway V3 preflight concept to the exact
existing production baseline. It is not a new dispatcher, admission gate or
replacement worker. No migration, dependency, renderer, provider call,
database/job write, or new public endpoint is required.

After independent CI and security/release review, deploy the compatible
immutable release **before** modifying either protected registry. Confirm the
exact live commit and bridge version. Keep both original active accounts,
activation metadata, policy, job leases, retired-job records, and credentials
unchanged. Operator-owned pending Video additions to the existing registration
file must each contain exactly a distinct token_sha256 and status
pending_activation. Add only the corresponding separately fingerprinted Image
credentials to the existing image registry workers mapping. Never store raw
tokens in Git, logs, receipts, or registry files. The authorized operator must
verify the four new fingerprints against the current registries and existing
operator/legacy credentials before an atomic, ownership/mode-preserving update;
do not add pending entries to an incompatible receiver.

For each new worker, authenticated GET of its existing config endpoint must
return the exact workerId, REGISTERED_PENDING_ACTIVATION, readOnlyPreflight
true, claimAllowed false and resumeAllowed false. Normal worker auth denies
these pending credentials, including policy ACK and all job/command routes.
The active image roster excludes the two pending IDs. The active video roster
remains exactly Muse-01 and Muse-02. A config-only success does not prove
provider login, renderer availability, heartbeat, canary output or readiness.
Keep automation and production admission OFF for Muse-03/04. The existing
Gateway V3 reviewed binding, runtime proof, shared lease and activation gates
remain necessary for actual additional-account dispatch.

Rollback: first revoke only the newly staged pending Image and Video entries
with guarded exact-snapshot operator updates; verify both existing active
rosters and no pending/active new-account work. Do not overwrite concurrent
valid registry changes or alter existing identities. The pre-1.4.29 receiver
rejects an extended active Video registry, so never switch to the older
backend with those pending entries present. Then use the existing reviewed
backend rollback workflow and verify live revision, readiness and existing
worker connectivity. No database rollback or queue reset is required for this
backport. Existing operator utilities restricted to exactly two registered
workers must not be used on an expanded registry.


## Muse-03 video-only enrollment (Bridge 1.4.31)

Muse-03 uses only its Video credential. Disable the Image scheduler and
remove Image polling, ACK, claim and resume from this runner. A registered
muse-image-03 can read a DISABLED stop signal only. The dedicated Video
canary accepts only the pending muse-03 credential. No Image enrollment is
required. If an Image registry exists, CAM still checks for credential
collisions. The other Video and Image workers retain their roles.

1. Keep Video claims and automation on HOLD. Read GET
   `/api/v1/muse-bridge/workers/config` with the Video credential.
   Check workerId muse-03, workerMode VIDEO_ONLY and imageWorkerRequired
   false. While pending, use rendererCanaryUpload at POST
   `/api/v1/muse-bridge/workers/muse-03/renderer-canary` only.
   For optional transfer diagnostics use mode transport with an unchanged
   horizontal 1280x720 10s MP4 up to 4 MiB. Use the same binary headers as
   below with a unique transfer UUID. Require matching bytes and SHA-256
   plus transportVerified true. CAM discards the bytes. This mode gives no
   renderer, contract, Drive, account or activation proof. On provider 403
   keep HOLD and stop generation retries until the provider restores access.
2. Use an existing authorized native vertical self-test MP4. Send binary
   video/mp4 with exact Content-Length, X-CAM-Canary-Run-Id (original
   lowercase run UUID), X-CAM-Canary-Sha256 (64 lowercase hex characters)
   and X-CAM-Canary-Mode verify. No user URLs, JSON body or login data.
   Use the dimensions, duration and limits in the advertised contract.
   A 200 verify result proves byte transfer and declared container metadata
   only. No persistent upload or renderer operation occurs.
3. Review the sample identity and independent run evidence. Only an operator
   may approve one exact storage transfer by adding muse03RendererCanary to
   the existing protected Video registration file, preserving the snapshot,
   owner, permissions and all other records. Keys are tenantId, workerId
   (muse-03), credentialSha256 (the current registered Video fingerprint),
   runId, sha256, bytes (integer), expiresAt (short UTC Unix seconds deadline).
   Never send the credential or its fingerprint to the worker. Delete only
   this grant to revoke it. No automatic grant, new secret or schema migration.
4. Refresh config. Only if storageAllowed is true and approvedSample matches,
   replay identical bytes in mode store. CAM verifies the restricted
   muse_03_renderer_canary folder, provenance and full saved bytes. A lost
   reply can be retried with the same immutable identifiers. Stop on mismatch,
   expiry, permission errors or an uncertain renderer. Never relax sharing.
   storageVerified does not attest provider identity, visual acceptance,
   scheduled origin, account availability or a listing receipt.
5. Keep all existing provider identity, independent runner, drain,
   PostgreSQL resource, integration, review and upload requirements.
   Register the verified account and resource for videoWorkerId muse-03
   with explicit imageWorkerId null. Never derive accountId from a suffix.
   Require the reviewed activation receipts for this exact binding.
   Re-read workers/config from the actual runner after operator activation.
   Require the verified account, accountBindingRegistered true, ACTIVE,
   READY, readOnlyPreflight false, claimAllowed and videoClaimAllowed true.
   Enforce the live Video policy and cooldown. No generic resume grant.

Rollback to the previous backend only after fencing and reconciling the
worker and restoring a compatible operator registry snapshot. The previous
release cannot parse a null Image mapping. Keep both schedulers stopped
during rollback. Preserve credentials, leases, receipts and media.
