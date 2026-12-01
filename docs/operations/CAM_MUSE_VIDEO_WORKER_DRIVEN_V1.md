# CAM Muse Video Worker-Driven V1

Base: production f9b1a02ee (Bridge 1.4.27). Candidate Bridge 1.4.28.
Scope: existing video accounts only; no image worker changes or second queue.

## Behavior
- CAM keeps the authenticated command feed, per-command artwork/claim contract,
  ownership, leases, protected videos, provider cooldown and verified upload.
- Muse handles story/hero/render/visual repair/checkpoint and immediately
  discovers the next eligible command after completion and receipt reconciliation.
- Verified Muse-02 no longer waits for Muse-01 cooldown. Both verified accounts
  may work independently. Keep the legacy failover fields for existing runners;
  new clients read failover.dispatchMode, eligibleWorkers and their own
  claimAllowed/videoClaimAllowed/reviewClaimAllowed.
- Feature rollback: CAM_MUSE_VIDEO_WORKER_DRIVEN_ENABLED=false returns to the
  previous primary/standby behavior. This switch never releases active leases.
- Claim transactions serialize briefly on a tenant-scoped PostgreSQL advisory
  lock. Existing listing locks and owner verification remain. One active
  garment command/job per worker; no concurrent recovery probes while a
  video lease exists. No lock is held during rendering.
- Progress monitor considers both eligible worker identities. Heartbeat alerts
  distinguish configuration-only from operational API activity; they never
  manufacture independent worker heartbeat proof.
- Use the exact pinned story: Story Lite native video is not the legacy two-take
  contract. Do not transcode, combine, or regenerate verified ratios.
- No migration, new dependency, credential change, or new API endpoint.
- Worker adoption is not verified by config delivery alone. Retain the
  independent renderer and genuine worker event acceptance checks.

## Verification
Isolated staging copy with shared interpreter; 121 targeted pytest tests passed
(including atomic HTTP claims, cooldown, observability, progress, monitor,
auto queue refill, workflow and throughput). The two pre-existing workflow
fixture failures were reproduced against Bridge 1.4.27, then isolated by
adding the missing fake Session.info and mocking the legacy roster in the
legacy-token-only test. No production auth is changed for tests.
SQLite tests prove sequential HTTP conflict behavior; the new PostgreSQL
advisory lock still needs live operational observation, not synthetic proof.
No production generation or upload is used for testing.

## Rollout
Use the reviewed immutable backend release workflow on a clean commit. Verify
live revision and health, then ask both existing Muse runners to refresh
config, retain their identity and run budget, and use /commands as the sole
discovery feed. Check genuine WORKER_HEARTBEAT and distinct live command owners
with actual production receipts when eligible work exists. Do not force a
render or change provider limits. Do not report runner adoption until observed.
Rollback using the reviewed backend release workflow or the existing operator
configuration mechanism for the flag. Preserve data, current leases and videos.
