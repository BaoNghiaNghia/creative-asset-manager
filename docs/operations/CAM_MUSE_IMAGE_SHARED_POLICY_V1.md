# CAM Muse Image Shared Policy V1

## Scope and authority

One shared, tenant-scoped registry for every registered Worker-Driven Image
worker. Muse implements the creative settings in its own skill and runner.
CAM stores bounded declarative requirements and revision/acknowledgment data.
No CAM bundle pin, renderer call, per-role grant, migration, or code
distribution. Existing Muse Video shared policy, old Image V6.1/Lite packs,
credentials, quota, storage fences and market publication are unchanged.

The registry is separate from the video registry. It lives in the API's
persistent writable StateDirectory, muse-image-policy/<tenant-sha>/registry.json
with private 0700 directories and 0600 files. The initial state is revision 1
with baseline settings; first ACK/update persists it. All writes are atomic,
serialized, compare-and-swap updates. History retains 24 previous snapshots.
Malformed state fails closed rather than falling back to defaults.

A registered Image worker may publish a bounded creative update when the user
explicitly requests a shared change. This is delegated worker authority
(userRequested=true is a worker assertion, not independent human identity
verification). The operator credential alone can rollback. Video/Extension
and operator credentials cannot act as Image workers. No arbitrary prompt,
executable code, secrets, URLs, security limits, lease/cooldown overrides, or
changes to the fixed 13-role storage contract are accepted.

## API and worker behavior

Use the same individual Image bearer as the Worker-Driven transport.

GET /api/v1/muse-bridge/image-policy
or GET /api/v1/muse-bridge/image-jobs/config (sharedImagePolicy field).

Read active revision, sha256, settings and workerAcks. On normal 120-second
polls, and before any new claim, load the current policy and actually apply
its settings to the local runner/skill for future jobs. Only then:

POST /api/v1/muse-bridge/image-policy/ack

    {"revision":1,"sha256":"<exact active sha256>","runnerVersion":"your-runner-v1"}

An ACK is independent for each worker and attributed to the actual bearer.
A GET alone is not an ACK. A new revision clears all ACKs. claimAllowed
remains false for fresh jobs until that worker acknowledges the current
revision and the queue's existing control is ON. resumeAllowed is separate:
an already owned pack can be resumed under its original snapshot while
the queue is enabled even if the global policy has changed. Local runners
must honor this distinction; ACK is worker-reported, not CAM visual proof.

For each user-directed creative requirement change intended for all Image
workers, read the current revision, then:

POST /api/v1/muse-bridge/image-policy/update

    {
      "expectedRevision":1,
      "scope":"all_image_workers",
      "userRequested":true,
      "changes":{"designSizeMultiplier":1.7,"backgroundStyle":"occasion_aware"}
    }

Use the actual current revision; example numbers are illustrative. PUBLISHED
returns the new active snapshot. ALREADY_ACTIVE is a no-op, not another
revision. On 409, fetch the new active snapshot and merge only the explicitly
requested field changes. If another update changed the same field
incompatibly, report the conflict rather than silently overwrite it.
Do not publish autonomously or convert a local experiment into global policy.
No operator approval round trip for supported, explicitly requested creative
patches. Unsupported fields return 422 and require an explicit contract
extension, not a local-only workaround that claims to synchronize.

## Settings and fixed boundaries

Baseline creative settings:
- collarGapMm=150 (75-200), minimumHemGapMm=50 (50-100),
  designSizeMultiplier=1.5 (0.5-2.0; relative to SMS reference)
- facePresentation=natural_visible, closeupFraming=chin_allowed
- backgroundStyle=occasion_aware, foldedPropsStyle=occasion_aware
- lightingStyle=natural_neutral, poseStyle=natural_varied
- heroColorStrategy=audience_and_contrast
- visualQaProfile=balanced, localRoleRetryLimit=3 (1-5)
- heroStyle=on_body_editorial, macroStyle=ink_texture,
  foldedStyle=folded_editorial, colorwayStyle=worn_varied,
  infographicStyle=clean_product_grid.

The FastAPI request model declares the exact allowed enum values and bounds.
These are creative targets, not certification of actual physical geometry.
Muse must continue artwork fidelity, readable print, natural anatomy,
garment fit and correct placement, contrast and role-specific QA. The
quality profile cannot waive these requirements. Preserve CC folded tag,
base and distinct colorway rules, Native Master SHA, PNG square 1600-4000,
job ownership and exact storage receipts. Neither policy updates nor ACKs
authorize new renderer capacity, credential or quota sharing.

## Pack consistency and receipts

The first claim stores the full immutable sharedImagePolicy snapshot in
the existing job payload, returns its settings in requirements, and
preserves the snapshot on retry, transfer or resume. New policies do not
alter prior packs or their receipts. A job that predates this feature
and has no pin is shown the baseline rather than silently receiving a
new policy; its historical receipts retain their original provenance.

For every new pinned job, the worker applies the job's own policy, not the
latest global config. Include on every role upload:

    X-CAM-Policy-Revision: <job.sharedImagePolicy.revision>
    X-CAM-Policy-Sha256: <job.sharedImagePolicy.sha256>

CAM rejects a mismatched pin before storage. Each new receipt records
policyRevision, policySha256 and policyApplicationAuthority=worker_reported.
These establish what policy the worker reported using, not that CAM visually
verified compliance. A job may finish under an old revision even after a
global change; do not re-render previously verified slots.

GET /api/v1/muse-bridge/image-policy/history returns retained snapshots.
POST /api/v1/muse-bridge/image-policy/rollback (operator only):

    {"expectedRevision":3,"rollbackRevision":1}

Rollback republishes previous settings under a new monotonically increasing
revision, then workers apply and acknowledge it as above. No pack mutation.

## Rollout

Implement the GET/update/ack/pack-pin contract in both worker runners.
Deployment is separate from source tests. Use the reviewed immutable CAM
release path; verify service readiness, authenticated GET/ACK and worker
config while the roster is disabled. Never report a live policy or ACK
merely because isolated API tests passed. Enable fresh claims only when
the new live API, real worker implementation, independent renderer capacity
and appropriate production readiness have been confirmed. No new cron
required for policy sync. Do not copy the registry or credentials to worker
machines. No video policy changes.
