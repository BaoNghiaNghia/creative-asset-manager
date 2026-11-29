# CAM_VIDEO_QUEUE_ANTI_STARVATION_V1

## Scope and invariants

Correct recovery command budgets by unfinished phase, without resetting
listing-wide claim limit (5), current command limit, original artwork or
saved video receipts. Explicit single-ratio historical commands for an already
saved sibling ratio are not charged to the current missing ratio; unknown
legacy scope remains charged. Recovery commands remain capped at 3 for each
current phase. No changes to renderer, Muse runner, worker credentials,
media storage, schema or dependencies.

Do not automatically retry recorded integrity/provider/safety refusals. Two
same-phase recorded design-lock failures block automatic refill until a
matching operator PARK/UNPARK review; the phase and listing caps still apply.
The existing 120-second sweep keeps its bounded capacity and vertical-first
ordering. Refill exclusion counts are emitted in the recovery log and in
allowlisted diagnostic telemetry; existing ready-queue watchdog remains
unchanged.

## Operator-only PARK

POST /api/v1/muse-bridge/jobs/{listingId}/operator-park
requires the existing operator credential, current artworkSha256, unique
parkId and note. If re-parking after release, include previousParkId.
POST /api/v1/muse-bridge/jobs/{listingId}/operator-unpark requires the same
parkId and current artworkSha256. No command is fabricated, leases are never
transferred, existing worker/provider holds are not removed. A replay of
the same parked generation is idempotent and a stale generation cannot reopen
a released listing.

Park is stored as a separate receipt marker and appears in
automation/diagnostics.skipReconciliation.operatorParkedListings. A parked
listing remains out of discovery/recovery and authoritative artwork rotation
until explicitly released. Existing attempt counters and media stay intact.

## Release gate

Deploy on the current reviewed production baseline only via the standard
backend release workflow. Confirm competing release activity and in-flight
processing first. No migration needed. After deploy, confirm exact revision,
readiness, existing Muse policy/cooldown and diagnostics, then use the
operator PARK API for 4481967175 and 4604025050. Verify both markers and
no claimed command; do not issue commands to fake a park. Do not retry
4594295830 after its explicit integrity refusal without separate validated
provider/operator review. 1522410644 and 4487783857 already have both videos.

Rollback is the standard immutable backend release rollback; keep park
receipts and existing attempts intact. An older release will not understand
the new operator-park marker, so check the two parked listings before any
rollback. Do not downgrade DB or delete media.
