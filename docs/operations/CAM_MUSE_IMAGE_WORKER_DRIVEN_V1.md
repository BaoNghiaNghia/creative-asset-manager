# CAM Muse Image Worker-Driven V1

## Responsibility and cutover

One job is a C1717 front-print pack of thirteen listing images for a Picked
listing with a current verified Native Master. Muse owns the rendering
method, local skill and bundle versions, prompts, visual QA, renderer quota,
batching, local retries and durable outbox. CAM owns the assignment, tenant
authentication, immutable source/slot identity, lease fencing and verified
private Drive storage. No CAM-side renderer calls, role grants, bundle pin
verification, per-role attempt counters, or Wave 1/2 barrier in this lane.
A reported worker QA pass is not an independent CAM visual QA pass.

The new lane uses existing processing_jobs and listing-image tables.
No migration. The existing tenant advisory lock serializes new assignment
with old image admissions and gallery writes. Existing central packs, Lite
jobs, prior galleries and deletion tombstones are not imported, overwritten
or regenerated. Initially admit only fresh listings. Enable the new lane
to stop fresh V6.1 automatic admission; its existing maintenance remains.
Existing Image 01 outbox and the video queue stay untouched.

The Extension coverage endpoints expose Muse reservations separately from
real receipts (museReservedListingIds / muse_reserved_listing_ids).
Extension clients should exclude these IDs before rendering. Older clients
may spend work on an already reserved listing, but server-side final
gallery fences reject their conflicting upload. The new lane never marks
a queued role as saved.

## Registration and control

In the protected CAM ops directory, create muse-image-worker-driven-v1.json
(root-owned or API-service-owned; mode 0600, or root-owned 0640 readable
only by the service group). The file is read live for each request.
Use the actual tenant and unique SHA256 fingerprints, never raw bearer
tokens. For Image 01 only, its existing dedicated image fingerprint may
be explicitly reused after its old renderer is drained. Other workers
cannot reuse a video, operator or Image 01 credential. Keep the roster
out of the source repository and logs.

    {
      "protocol": "CAM_MUSE_IMAGE_WORKER_DRIVEN_V1",
      "tenantId": "creative-assets-prod",
      "enabled": false,
      "workers": {
        "muse-image-02": "<actual 64-hex fingerprint>"
      }
    }

The worker can authenticate for config while enabled=false. Change enabled
to true only on an approved live release and after the worker is prepared.
Existing CAM Image STOP remains a second operator stop control.
Disabling new claims does not stop heartbeats or delivery of owned jobs.
Keep worker entries while those workers still hold jobs; removing the
fingerprint revokes their access.

## Worker transport

All paths below are under /api/v1/muse-bridge/image-jobs. All requests use
the individual worker's existing private bearer. No video credential.
Keep a single local renderer and durable state/lock/outbox across invocations
(and across any old/new runner for the same account).

1. GET /config: require protocol CAM_MUSE_IMAGE_WORKER_DRIVEN_V1,
   the expected workerId, and claimAllowed=true before new claims.
   No bundle pin. Read availableColors for the garment. `workerHealth.state=ready`
   with `circuitPhase=probe` means the server permits a bounded trial after
   cooldown; it is not evidence of a healthy local renderer. Honor
   `claimBlockedReason`, the local lock/journal/outbox, and provider holds.
   GET /image-jobs returns owned reservations in `items`, not the global
   queue. An empty `items` array with `claimAllowed=true` is a signal to try
   `claim-next` once local preflight and reconciliation allow it. Do not
   fabricate idle or outbox evidence for isolated `reconciliationItems`.
   `queueDiscovery.directClaimProbeAllowed` is server-side permission only.
2. POST /claim-next with {}. CAM lazily selects and reserves a fresh Picked
   listing, or a safely released due job. A successful response contains
   status=claimed, job and lease. Persist the exact job, epoch and secret
   lease privately before rendering. Empty results may carry nextAfter;
   use that cursor until exhausted, then poll from the start in 120 seconds.
   active_job requires the saved original lease, never a new renderer call
   merely to reconstruct local state. Do not lose or log the lease.
3. GET the claimed job.artworkUrl with X-CAM-Epoch and X-CAM-Image-Lease.
   Require a PNG, X-CAM-Artwork-Variant=original and exact artworkSha256
   of downloaded original bytes. Do not substitute previews.
4. Work on missingRoles only. Muse owns the method and order. Produce one
   square PNG per role, 1600–4000 native pixels, no fake upscale. Keep the
   artwork faithful, natural proportions and physical print target 150 mm
   below collar, nominal hem clearance 50 mm and appropriate garment
   sizing. Roles 01 hero, 02 macro, 03 closeup, 04 folded editorial,
   05–12 distinct colorways, 13 infographic. Roles 01–04 share base color;
   05–12 use different catalog colors distinct from the base. Role 13
   has no color header. Face/background/pose/prompt choice is Muse-owned;
   retain natural product-focused composition.
5. POST /{jobId}/heartbeat every 60s while legitimately working:
   {"epoch":1,"lease":"<lease>","state":"rendering","progressSeq":1}.
   Increase progressSeq only for actual progress; a heartbeat is not proof
   of rendering. Lease is renewable for 30 minutes. Use watchdog at ten
   minutes of no real progress; do not generate or restart a live render.
6. PUT /{jobId}/images/{role} with raw PNG body and headers:
   Content-Type: image/png
   X-CAM-Epoch: <epoch>
   X-CAM-Image-Lease: <lease>
   X-CAM-Artwork-Sha256: <claimed artwork hash>
   X-CAM-Image-Sha256: <exact PNG hash>
   X-CAM-Image-QA: pass
   X-CAM-Color: <catalog name, omit for role 13>
   X-CAM-Runner-Version: <optional bounded version>
   Only submit a worker-reviewed final. Persist PNG and request metadata
   before transmission. Count an output only after storageVerified=true.
   CAM verifies bytes, dimensions, immutable role/color and private Drive
   readback. A same-SHA acknowledged retry returns the saved receipt.
7. GET /{jobId}/status after lost reply or upload failure. Preserve exact
   pendingUploads bytes. If upload uncertain, retry the same SHA after
   the bounded storage fence; honor Retry-After and the status storageRetry
   field when present. X-CAM-Retry-Class: storage and
   X-CAM-Render-Retry-Allowed: false identify a storage-only retry. Keep
   the original PNG and SHA in the outbox and do not consume the local render
   attempt budget or signal provider cooldown. Never render a replacement just
   because HTTP 503 or a response timeout occurred. The worker must not
   claim another renderer while its previous renderer is active/uncertain.
8. POST /{jobId}/complete with {"epoch":1,"lease":"<lease>",
   "outcome":"success","rendererIdle":true,"outboxResolved":true}.
   Success requires all thirteen persisted receipts. Completion replay is
   idempotent. After success, immediately claim next (2–5s transition).
   For actual provider quota use outcome=deferred, providerCooldown=true,
   retryAfterSeconds=actual backoff; retain outbox and original owner.
   Upload-only cooldown may use deferred, providerCooldown=false. For a
   safely stopped job with no uncertain uploads or pending outbox, use
   outcome=retry and outboxResolved=true; retain saved roles. For exhausted
   permanent failure use outcome=failed and rendererIdle=true; quarantine
   that job and continue other listings. Never use these assertions for
   active/unknown renderer work. CAM caps job claims at five, independently
   of the worker's bounded local render attempts.
9. An expired owned reservation returns status=resume_required. Reconcile
   the real local journal and outbox first. Only with prior work reconciled,
   POST /claim-next with resumeJobId and priorWorkReconciled=true. CAM
   rotates epoch/lease and preserves receipts. Old epochs cannot upload.
   Other workers can take different listings while an expired reservation
   remains with its original owner. If reconciliationRequired is true,
   do not regenerate any ambiguous slot; quarantine/review the listing.

## Rollout and verification

Deploy by the approved release workflow; no new DB migration. Check live
release and health. Verify authenticated config for each worker before
enabling the roster, and then one real owned job and its actual storage
receipts. Run two workers concurrently only where actual renderer/provider
capacity allows. Preserve provider cooldowns; never create accounts or
switch identities to bypass a quota. Do not claim production-ready merely
because the isolated API tests pass. No marketplace publication or SMS
Listing Idea creation is part of this flow.

First phase is C1717 front-print fresh packs, not migration of partial
historical packs or other garments. Native 1600px PNGs are stored in the
internal gallery; the existing downstream preview/publication criteria
remain unchanged. Source, worker-reported color metadata and independent
color observation are distinct. A deleted or source-changed image job is
not silently re-created. To stop new claims, disable the roster or use
the existing Image STOP; keep owned receipts and reconcile in-flight work.

## Shared creative policy extension

Worker-Driven now includes CAM_MUSE_IMAGE_SHARED_POLICY_V1. See
CAM_MUSE_IMAGE_SHARED_POLICY_V1.md for the authoritative config, update,
ACK and per-job upload pin extension. Both workers must apply and ACK the
current revision before new claims. The policy snapshot returned with each
job stays immutable even if a later policy is published. Resume eligibility
is separate from fresh claim eligibility. The upload contract now requires
X-CAM-Policy-Revision and X-CAM-Policy-Sha256 for new pinned jobs. These
are creative requirements, not CAM skill or renderer bundle pins.
