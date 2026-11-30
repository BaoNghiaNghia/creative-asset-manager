# CAM_IMAGE_LEASE_RECOVERY_V1

Backward-compatible Worker-Driven extension. No migration or changes to video,
policy, credential, provider quota or storage controls.

## Claim replay

Check the image-jobs config response for leaseRecovery.protocol. Before each
new claim-next request (including explicit resume), create a fresh UUID and
32 random bytes encoded as lowercase hex. Atomically persist the entire
request in the private worker journal (0600, directory 0700, fsync/replace):

    {"claimRequestId":"<uuid>","claimSecret":"<64 lowercase hex characters>"}

For expired-job resume, also include resumeJobId and priorWorkReconciled=true
only after actual journal, renderer and outbox reconciliation. Preserve every
field exactly on retry, including pagination. Never log the secret, bearer
or lease. On status=claimed, persist job, epoch and top-level lease before
any renderer action. Do not start overlapping pending requests.

If the response is lost, resend the identical request. A still-current active
grant returns status=claimed, replayed=true, same job, epoch and lease,
without an additional attempt or lease extension. CAM stores bounded request
fingerprints and lease hash; HMAC-SHA256 derives the lease from the request
secret, tenant, worker, job and epoch. The shared policy remains pinned.
If a request has been consumed by a later grant, expiry, retry or completion,
the server returns 409. Never let a consumed ID create a new pack. Inspect
status and use a new request only for a valid new claim or reconciled resume.
A changed body returns 409. An ordinary claim without replay fields retains
the original one-time lease behavior. Never overwrite a durable journal with
an active_job response that does not contain a lease.

## Immediate recovery only for unstarted first grant

If both lease and pending replay request were lost, check status for
unstartedRecoveryEligible=true, then reconcile actual local renderer and
outbox. Persist a NEW replay request:

    {
      "claimRequestId":"<new uuid>",
      "claimSecret":"<new 64-character random hex>",
      "resumeJobId":"<exact current job>",
      "expectedEpoch":1,
      "recoverUnstarted":true,
      "priorWorkReconciled":true,
      "rendererIdle":true,
      "outboxResolved":true
    }

CAM requires exact owner/epoch, a live first grant issued with a durable
unused marker, no authorized artwork fetch, heartbeat, upload intent or
receipt. It records lease use BEFORE artwork provider I/O even if that
fetch fails. Older unknown grants are not eligible. Worker reconciliation
flags are attestations, not independent proof of renderer state.

Success rotates epoch/lease and increments attempts once, fencing the old
lease. Identical replay returns that same new grant. No second early
rotation. Any used/unknown/expired/canceled grant uses the ordinary safe
expiry-resume path; preserve all receipts. Do not force expiry via SQL,
fabricate reconciliation, or regenerate uncertain work. STOP blocks new
claim/replay; valid existing leases can still deliver in-flight work.

## Rollout

Implement in both Muse runners using existing private journals, no new
cron. Until config advertises the feature, use the existing contract.
Deploy only via immutable release, verify authenticated real-worker replay
and storage receipts. Existing jobs and workers remain backward compatible.
