# CAM Image Autonomous Pool V2

Both Muse Image workers pull independently using the existing authenticated Worker Driven V1 roster, source SHA, lease/epoch and immutable receipts. New grants consider the oldest 20 due shared retries, preferring packs with verified roles within that window.

## Worker contract

- Read image-jobs/config and respect workerHealth, claimAllowed, policy ACK and provider cooldown. Poll while idle using idlePollSeconds (60). Keep at most one live renderer per worker.
- Increase progressSeq only for new real progress, not heartbeat/status reads. Heartbeat reports recoveryRequired after 600 seconds without progress. After 1800 seconds without progress, heartbeat alone no longer extends a non-progressing lease unless an upload intent is still within its busy fence. It never shortens an existing lease or discards pending bytes.
- Reconcile local renderer, journal and upload outbox before release. If the renderer is confirmed idle and all output is reconciled, POST image-jobs/{jobId}/release-reconciled with exact expectedEpoch, expectedLeaseExpiresAt, expectedCompletedRoles from status, priorWorkReconciled=true, rendererIdle=true, outboxResolved=true, and the current lease if still live. The optional retryAfterSeconds defaults to 60; providerCooldownSeconds must reflect an actual provider cooldown.
- The server refuses unknown/pending/busy uploads, source changes, cancellation, stale epochs and mismatched receipts. If 13 verified roles already exist, it completes without rendering again; otherwise it returns the same pack to the pool when claim budget permits. The next grant fences the old epoch.
- Existing completion API with outcome=deferred, providerCooldown=true, outboxResolved=true and no pending uploads releases a genuinely recoverable pack while the account remains in cooldown. Unresolved outbox stays owned. Never use cooldown or the shared retry pool to reroute a provider refusal.
- Provider refusal or unresolved integrity failure: report the exact error code `provider_policy_refusal`, `integrity_check_failed`, or `renderer_integrity_unclassified`. With actual rendererIdle, outboxResolved and exact reconciled receipts, non-success completion stores a terminal provider_hold (status failed, not completed), preserves existing media/attempts, and excludes it from both shared retries and automatic transient recovery. Any genuine account cooldown is separately preserved.
- For an old owned deferred retry whose lease is already released, the same owner can use release-reconciled with expectedLeaseExpiresAt=null, exact epoch and completed roles, true reconciliation/idle/outbox flags, and an explicit holdReason from that list. For ordinary deferred recovery with a released lease, null expiry is also accepted when the exact owner, epoch, receipts and reconciliation evidence match. No holdReason is needed. No new lease or render is issued. An active live lease still requires its exact token; another worker, mismatched source/epoch/receipts, cancellation or pending/busy uploads cannot use this closure. Config advertises reconciledDeferredHoldSupported. Old clients are unchanged. Legacy generic worker_retry does not by itself establish a refusal; the runner must report the classification accurately. The HOLD is not an instruction to retry with altered prompts or another provider.
- Two recent distinct zero-output transient failed packs pause new claims for ten minutes, followed by a single owned real pack probe. A successful completion clears that failure sequence; other workers remain independent.

## Supervisor and scope

The watchdog runs every 60 seconds. A bounded tenant-scoped sweep recovers unused first grants and the verified unused-grant recovery chain, or closed transient failures with a worker reconciliation attestation and no pending uploads. At the attempt ceiling a provably unused grant is closed rather than left processing. No attempt counter is reset. Existing daily audit remains.

A used grant expired for at least 60 seconds with consistent saved receipts and no unresolved/busy intents may be isolated as failed/image_reconciliation_required. The original worker remains owner of that pack and the previous lease is fenced; the pack is NOT transferred, automatically retried, or reported as recovered production. The worker's fresh-job lane is available, but its local single-renderer lock remains mandatory. GET image-jobs exposes reconciliationItems; the original owner can resume an isolated pack directly using resumeJobId and priorWorkReconciled=true, or use release-reconciled with exact epoch, roles, and real rendererIdle/outboxResolved. Never assert these flags based on expiry alone. Pending uploads, genuine holds, and inconsistent receipts remain excluded.

## Interrupted upload self-healing

CAM checks every 60 seconds for an expired used grant or a live grant
without real progress for at least 600 seconds. A readback is eligible only
for a partial pack with previously verified gallery receipts, exactly one
pending upload intent whose busy fence has elapsed, a current pinned source
and consistent saved roles, no provider HOLD/cooldown/cancellation/deletion,
and one known original/thumbnail folder pair. At most two Drive probes per
sweep, each bounded by 45 seconds; a failed/ambiguous probe backs off five
minutes. The exact original and thumbnail must be unique and match tenant,
asset and folder provenance, full byte SHA and deterministic thumbnail
derivation. No Drive file or folder is created or overwritten. A tenant-lock
CAS rechecks the job/epoch/expiry/intent/source/receipts before atomically
projecting the missing gallery row and receipt. The original owner, lease,
attempt counters, and all prior receipts remain unchanged. New intents
retain the actual validated upload QA header and runner metadata; legacy
recovery records unknown QA as null, never PASS. The ordinary pool
isolation/reconciliation protocol still governs transfer and resume. If
proof is absent or conflicting (including a first-role upload without a
verified folder pair), leave the intent intact; the original worker must
resolve its actual outbox or retry identical bytes with an authorized lease.

The capability is advertised in image-jobs/config under autonomousPool:
interruptedUploadReadbackEnabled, interruptedUploadReadbackSeconds.
Set CAM_MUSE_INTERRUPTED_UPLOAD_READBACK_ENABLED=false and restart the API
to disable this readback; existing images and receipts remain valid.
No schema migration, new credential, provider retry or independent visual
QA claim. The worker must still implement 60-second polling, genuine
progressSeq, local renderer/outbox reconciliation, and bounded same-SHA
retry instead of an indefinite status/409 loop.

Discovery scans up to 500 candidate listings per request and preserves the nextAfter cursor. For both image and video, a completed needs_ai/imagegen_extension_queued retry with no replacement output may retain the previous saved Original ONLY when its exact prior job/asset/variant/output SHA and actual source bytes and URL match. Pending retries, changed sources, malformed records, and newly saved Originals remain authoritative. This does not certify visual QA or print readiness.

No migration. CAM_MUSE_IMAGE_AUTONOMOUS_POOL_ENABLED=false disables new autonomous recovery; existing recorded account cooldowns remain honored. Restart the API to change its environment.

Extension progress warning is now 10 minutes. This release does not authorize blind release of an Extension claim. Extension/remote Muse runner adoption of local reconciliation, the new API and accurate progress reporting must be verified separately. Existing Telegram incident delivery remains active; clearing an incident alone does not prove a pack was completed.

## One-time final infographic repair

The existing five-claim budget stays unchanged for ordinary work. An isolated
pack with all twelve immutable photo roles and no Role 13 can opt in to one
additional, explicitly scoped grant if CAM proves the final old grant was
unused, has no live lease, pending/busy intent, cancellation, provider HOLD,
cooldown or deletion, and all source and receipt identities still agree.

Read autonomousPool.finalInfographicRepair in config and
finalInfographicRepairEligible in the owned reconciliation item's status.
The original worker only, after independently reconciling its local renderer,
journal and outbox and ensuring it has no other reserved job, may persist a
new replayable claim-next request with repairFinalInfographic=true,
resumeJobId, exact expectedEpoch, priorWorkReconciled=true,
rendererIdle=true, outboxResolved=true, and the normal new replay ID/secret.
Do not use recoverUnstarted on this request. A real cooldown, policy sync
requirement, or any mismatch still denies the grant. This records the actual
worker attestation, not a CAM-certified renderer state.

The grant increments epoch and attempts (six for this scope only), preserves
the old claim fingerprints, pinned policy, palette and twelve receipts,
and restricts upload to Role 13. Replaying the same request returns the same
grant; no seventh claim or broad retry is allowed. Old clients and all
other packs keep their existing behavior. Failed scoped repairs are isolated;
never regenerate Roles 1-12 or override a provider refusal. Rollback to a
previous binary leaves the old receipts intact and must not issue another
grant; allow in-flight repair to finish or reconcile before rollback.

Extension V13 storage also preserves the historical slot 1-10 filenames,
uses the validated V13 role names for 11-13, and leaves asset identity,
revision suffix, central pack paths and byte verification unchanged.
