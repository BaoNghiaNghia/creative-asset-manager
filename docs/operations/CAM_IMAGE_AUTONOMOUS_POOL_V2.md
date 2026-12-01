# CAM Image Autonomous Pool V2

Both Muse Image workers pull independently using the existing authenticated Worker Driven V1 roster, source SHA, lease/epoch and immutable receipts. New grants consider the oldest 20 due shared retries, preferring packs with verified roles within that window.

## Worker contract

- Read image-jobs/config and respect workerHealth, claimAllowed, policy ACK and provider cooldown. Poll while idle using idlePollSeconds (60). Keep at most one live renderer per worker.
- Increase progressSeq only for new real progress, not heartbeat/status reads. Heartbeat reports recoveryRequired after 600 seconds without progress. After 1800 seconds, absent pending uploads, heartbeat no longer extends a non-progressing lease; it never shortens an existing lease.
- Reconcile local renderer, journal and upload outbox before release. If the renderer is confirmed idle and all output is reconciled, POST image-jobs/{jobId}/release-reconciled with exact expectedEpoch, expectedLeaseExpiresAt, expectedCompletedRoles from status, priorWorkReconciled=true, rendererIdle=true, outboxResolved=true, and the current lease if still live. The optional retryAfterSeconds defaults to 60; providerCooldownSeconds must reflect an actual provider cooldown.
- The server refuses unknown/pending/busy uploads, source changes, cancellation, stale epochs and mismatched receipts. If 13 verified roles already exist, it completes without rendering again; otherwise it returns the same pack to the pool when claim budget permits. The next grant fences the old epoch.
- Existing completion API with outcome=deferred, providerCooldown=true, outboxResolved=true and no pending uploads releases the pack immediately while the account remains in cooldown. Unresolved outbox stays owned.
- Two recent distinct zero-output transient failed packs pause new claims for ten minutes, followed by a single owned real pack probe. A successful completion clears that failure sequence; other workers remain independent.

## Supervisor and scope

The watchdog runs every 60 seconds. A bounded tenant-scoped sweep recovers only provably unused first grants after expiry, or closed transient failures with a new worker reconciliation attestation and no pending uploads. It preserves the original pack and verified roles, recovers at most once per pack automatically, and never starts a renderer. Existing daily audit remains. Used/ambiguous expired grants remain owned until explicit worker recovery.

No migration. CAM_MUSE_IMAGE_AUTONOMOUS_POOL_ENABLED=false disables new autonomous recovery; existing recorded account cooldowns remain honored. Restart the API to change its environment.

Extension progress warning is now 10 minutes. This release does not authorize blind release of an Extension claim. Extension/remote Muse runner adoption of local reconciliation, the new API and accurate progress reporting must be verified separately. Existing Telegram incident delivery remains active; clearing an incident alone does not prove a pack was completed.
