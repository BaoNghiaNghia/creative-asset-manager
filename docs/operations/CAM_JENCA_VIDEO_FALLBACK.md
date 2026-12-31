# CAM video via Jenca Studio MCP with Muse fallback

The production default allows only free checks. Keep existing Muse workers, discovery feed, leases and verification. Never submit a production job as a smoke test.

### December 31 · Natural walk V3 (free garment movement)

New starts use `CAM_JENCA_STREET_WALK_3`. Nothing in the prompt asks the
wearer to smooth, pull, hold or flatten the garment any more. The shirt is
asked to drape, crease, sway and stretch on every step and the print bends
and folds with the fabric while keeping its size, position, spelling and
colors; it must never be redrawn or mirrored. The opening asks the image
model to repose the wearer into a walking step instead of copying a static
standing pose. The middle beat is one small relaxed action chosen per
artwork: a shoulder shrug, a glance at the scenery, brushing or tucking hair
(hand on the side away from a chest crest), a slight torso turn, or for the
last alternative only free arm swing. V2 and V1 receipts remain collectable.
Visual QA already allows natural folds; judge real renders for gait, cloth
motion and print legibility.

### December 31 · Natural walk V2 and Jenca Muse backup

The automatic vertical campaign uses `CAM_JENCA_STREET_WALK_2` for new
starts. This section supersedes the older duration and model examples for
that campaign. Do not modify grants or resubmit existing products to upgrade
them. Existing command IDs, reserved costs, V1 directions, older models and
receipts remain valid for collection and reconciliation.

The approved opening is one 720 × 1280 portrait with the adult in mid-step,
thighs visible, arms out of phase with the legs and the printed side toward
the camera. Keep one real-time 8-second take. Move backward for front and
chest prints and follow from behind for back prints. The wearer takes a
few steps, briefly smooths one side hem or brushes the hip of a fleece top,
then continues walking. Only the head may glance back. The final alternative
keeps both hands swinging free. Keep print scale, placement and spelling.
Allow folds at the edges. Inspect actual video for planted steps, parallax,
weight transfer, natural cloth motion and printing defects. MP4 validation
and prompt tests cannot certify gait or print fidelity.

| Jenca Studio route | Model ID | Maximum credits per new start |
| --- | --- | ---: |
| Veo 3.1 Lite economy | `model-4b61eb44-9c99-4e6a-bba2-c2eff81be7e6` | 621 |
| Muse Video 2.0 Server 2 | `model-dd462a63-1dcb-466f-a3a0-a82a214db2ac` | 279 |

Muse here is an extended Jenca image-to-video model. Use its single
`image_url`, native 720p, `duration=8`, `aspect_ratio=9:16`, `mode=i2v`,
`audio=none` and `upscale4k=goc`. Omit the unsupported resolution field.
The cost of the exact request must pass the existing quote, credit and
reservation checks. Pin the quoted inputs and expectedCost when submitting.
Respect a Muse over-cap hold even below the Veo ceiling.

Retain existing routing rules. Two distinct qualifying primary failures open
a 30-minute cooldown. Only the existing verified pilot enables the backup.
Both routes failing pauses admissions for an hour before a primary probe.
An uncertain create is never an invitation to post the same request again.
A content hold or insufficient credit does not trigger a model change.

Release with the reviewed backend workflow, no migration and no unrelated
worker restarts. Let the isolated Jenca service drain its step on restart.
Verify its working revision, single supervisor, queue state and HTTP readiness.
No new dependency, key, external host or database change. If rollback is
needed, pause admissions and reconcile pending jobs first. The previous
collector cannot recognize V2 or Muse receipts. Keep a compatible collector
for recorded work and prefer a forward fix once such receipts exist.

## Vertical video profile

New Jenca submissions use CAM_JENCA_VERTICAL_15_V2. Each request uses one approved
9:16 on-body reference and requests one native 15s 720p video. CAM checks the
current price for that exact combination. The 2026-12-22 catalog listed 480
credits. Never substitute a shorter price or enable billing from this example.

CAM selects the opening and payoff from controlled themes and asks the renderer
to use the motif visible on the actual shirt. The planned edit shows the full
shirt from 0 to 6 seconds, the entire print on fabric from 6 to 8, and the
adult's response in the original framing from 8 to 15. Keep both hard cuts in
the prompt. For acceptance require at least two distinct shots, a real cut
between full shirt and close-up, legible unchanged artwork and continuity.
A zoom alone fails. The server checks native 720 x 1280 and 14.75 to 15.25
seconds for encoder rounding. It never joins, crops or re-encodes the output.

Continuous CAM video now defaults to vertical_only. Stop after the verified
vertical upload. Keep existing stored media, in-flight work and deferred
landscape requests. CAM_MUSE_ASPECT_PHASE can explicitly select the former
vertical_first or both queue behavior. Jenca remains portrait-only in all
modes. Existing Muse fallback timing and approvals remain independent.

### Real-time motion and bounded operator runs

CAM_JENCA_REALTIME_1 changes direction for new starts. The V2 wire protocol,
accepted jobs and matching upload evidence stay unchanged. Local allowlists
select an occasion and a motif from title and keyword. Stable artwork and
listing identifiers choose a pair of gestures and travel direction. Raw
listing copy stays in CAM. A remembrance cue overrides celebratory choices.
Watch the two-second lateral camera move at normal speed. Check for
double exposure, speed changes, stalled or jumping motion, and print drift.
Even presentation timestamps alone cannot certify smooth motion.

For a finite operator-approved run, the service-local jenca_portrait operation
requires CAM operator authorization, individually reviewed adult and print
evidence, and matching current front C1717 Main and on-body photos. Pin the
source, artwork and approved portrait digests. Exclude all prior trials and
in-progress work. Use one immutable campaign ID for the entire approval.
submit defaults to a non-billing preflight. The execute option requires
specific approval. The command ledger reserves 480 credits per start up to
37 starts and 17,760 quoted credits per campaign. Check the live quote and
wallet independently. These bounds apply to that campaign. They cannot lock
a provider price or other independent account activity.

CAM serializes admission with regular command claims, rechecks after upload
and commits an operator intent before the one paid request. Never retry an
uncertain intent. collect only polls the recorded job. operator_review is
a candidate hold. It cannot satisfy a worker upload, visual QA or a verified
Drive delivery. Keep candidates private and reconcile by original ID. Do not
create an alternative job for a missing cut or refused result.

Rollback by stopping new starts, polling outstanding IDs and retaining the
receipts. Keep a compatible collector for any pending operator jobs. Revert
the motion and operator changes together on the previous compatible backend.
No migration, added dependency, token change, public endpoint or new timer.

## Configuration

Use Jenca first with Muse as the fallback. Paid routing stays **off** during free checks.

```ini
CAM_JENCA_MODE=jenca_first
CAM_JENCA_PAID_ENABLED=false
CAM_JENCA_MODEL=xai/grok-imagine-video-1.5-lite
CAM_JENCA_MAX_CREDITS=0
```

Use the private CAM console below to enroll a rotated API key. Never paste it into worker prompts, command lines, Git or logs. A later paid rollout requires explicit spending approval, an approved positive per-video cap, the exact model above and the paid flag. A positive cap is a preflight check. Standard Jenca video prices are not locked. No daily spending guarantee is implemented. The default priority is jenca_first. An explicit muse_first restores the earlier behavior. A blank or unknown mode disables paid routing.

## CAM server enrollment

Revoke any previously exposed key at https://jencastudio.com/mcp#api-keys. Create a new key and use an interactive SSH terminal on CAM. Never paste it into a command. Run the following commands from the native deployment.

```bash
cd /opt/creative-asset-manager/current/apps/api
sudo -u creative-assets .venv/bin/python -I -B scripts/check_jenca_video.py --setup
```

Paste the key at the hidden prompt. Wait for MCP OK and SAVED. The console checks tool availability, wallet and the 9:16 15s 720p i2v price, then writes a private encrypted credential. A rejected key leaves the old credential untouched. Setup does not enable rendering or change the queue. The service account reads the existing protected CAM environment through the native parser. The state directory must belong to the service account. Keep the current CAM tenant and encryption key stable or re-enroll after a rotation.

```bash
sudo -u creative-assets .venv/bin/python -I -B scripts/check_jenca_video.py --status
sudo -u creative-assets .venv/bin/python -I -B scripts/check_jenca_video.py --test
```

The native CAM API lifespan task refreshes its heartbeat every minute. It waits offline without a key and rechecks hourly on success. A new credential is picked up within a minute without a restart. The monitor records timing and status only. A failed check backs off for at least five minutes. A stale heartbeat over three minutes requires service inspection. Set CAM_JENCA_MONITOR=false to disable the monitor on restart. The command without arguments checks public catalog and anonymous MCP rejection when JENCA_API_KEY is unset. An anonymous 401 does not verify the account.

The monitor never submits work. Keep paid routing disabled until the authenticated check passes, an authenticated worker implements the protocol below, and the owner approves spending. Existing Muse jobs operate independently. Both providers use the same private Google Drive video_ugc destination, upload receipt and checksum verification after QA. No separate public destination is configured.

## Optional local Codex verification

For an independent Windows CLI check, add the following table once to the user's .codex/config.toml. The tools in this list only read data or estimate cost. They cannot create jobs.

```toml
[mcp_servers.jenca-studio]
url = "https://studio-worker.jenca.dev/mcp"
bearer_token_env_var = "JENCA_API_KEY"
enabled_tools = ["get_wallet", "list_models", "get_pricing", "quote_standard_media", "get_job"]
```

Launch Codex from the same PowerShell session. Use a dedicated rotated key and clear the temporary environment on exit.

```powershell
$key = Read-Host 'Jenca API key' -AsSecureString
try {
    $env:JENCA_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
    codex mcp list
    codex
} finally {
    Remove-Item Env:JENCA_API_KEY -ErrorAction SilentlyContinue
    $key.Dispose()
}
```

Run /mcp in Codex, then ask it to verify wallet access and list the 9:16 15s 720p i2v price with get_pricing. CAM uses its own protected runtime environment and MCP client. A local Codex setup has no effect on the CAM service.

## Existing runner integration

1. Install app/modules/muse_bridge/jenca_runner.py into the existing authenticated worker runtime. Use the account's single-run lock, durable outbox and CAM-only transport. Refresh /workers/config. Without a videoProvider continue ordinary Muse operation.
2. Use claim_headers(config) for /commands or /commands/wait and both claim requests. A positive fallbackClaimAllowed permits the marked backup requests only. Leave videoClaimAllowed unchanged. A ready worker can take the ordinary claim and still try Jenca first. A Jenca-only claim requires a pending native Story Lite command and no gateway binding. Record backup_claim from the claim headers in the local lease state. Never replay an unmarked claim to bypass a blocked renderer.
3. Verify current Original SHA, the pinned hero request, adult subject and source QA. Pass the exact approved reference in the requested ratio. Use dispatch(post, muse_once, refresh_config, **work) with render_step arguments, including the claimed command and video leases. Do not send artwork originals or Drive URLs to Jenca. post must be CAM-authenticated, bounded, with redirects and automatic retries disabled. muse_once must use the existing Muse submission journal. Return MuseRejectedBeforeRender only for a genuine Muse 429 with confirmed non-acceptance and observed retry timing. Unknown, accepted or refused Muse work must never be presented as a quota rejection.
4. Try Jenca on a normal claim. Only a single-use use_muse_once response can authorize the fallback after a safe preflight failure or confirmed rejection. If all Muse accounts are cooling, use the Jenca-only path with a verified worker. Never invoke Muse on a Jenca-only claim. If Jenca rejects the job during cooldown, honor Retry-After and wait for availability. A timeout during creation, an uncertain task or a content refusal must never trigger a second render.
5. For Step("poll") checkpoint the phase before waiting, honor poll_after, maintain normal lease heartbeats and resume with phase="poll" even if cooldown ends. Handle Step("native_qa") with the existing real video QA, unchanged MP4 upload, private storage verification and completion acknowledgment. Never infer QA from download success. On Reconcile, stop new renders and inspect the saved attempt. A pending submission or accepted job blocks re-claim and yield. Never repost a paid create to investigate a timeout.

6. The updated portable runner sends X-CAM-Jenca-Contract before a new submission.
   Before uploading Jenca bytes, watch the actual edit and compare both shots to the
   approved reference. Use shot_qa_headers with observed full_shirt_ms, hard_cut_ms,
   close_up_ms and verified print_matches and continuity booleans. Merge the returned
   header into the existing authenticated MP4 upload and preserve it for exact retries.
   Missing, out-of-order, unrelated or uncertain evidence must stop delivery.
   This evidence is worker-reported. It leaves independent review pending.
   Hold a single-shot result for reconciliation without a new paid submission.

## Security and rollback

The adapter uses the pinned studio-worker.jenca.dev host via HTTPS, no redirects or proxy, restricted media paths, bounded responses and separate unauthenticated downloads. MCP handles discovery, wallet, generation and polling. The public catalog covers fixed prices. For compatible dynamic pricing use the MCP quote tool. Upload uses the provider's multipart reference endpoint. PostgreSQL job receipts store the intent, job ID and output digest. No new schema, provider SDK or scheduler is required. The encrypted credential lives in the private systemd state directory, outside release trees.

Before activation, test a real authenticated read-only check and runner adoption, then obtain separate spending approval. After activation pause new work and reconcile outstanding submissions before disabling. Disabling prevents polling through the integration as well as new submissions. Preserve receipts and active leases. Do not roll back to a binary without the upload and claim guards while attempts remain unresolved. Existing storage and content QA remain authoritative.

## Handheld UGC for new portrait work, 2026-12-23

CAM_JENCA_HANDHELD_UGC_1 replaces the old fixed timing and gesture brief on
new starts. The MP4 and poll protocol stays V2 for accepted jobs. See
videoJobClaim.videoProvider.jencaOpening and the vertical Story Lite plan.
For new starts merge the per-job videoProvider into current worker config,
preserving live admission, cooldown and order. Use opening_request for the
edit and only pass reviewed_opening_sha after actual visual checks. Use
story_qa_headers with observed action, handheld movement, location sound,
payoff and original shot evidence. Unupdated runners cannot start new paid
work. Existing approved media and non-Jenca prompts are unchanged.

For on-demand generation in the CAM worker runtime use jenca_opening.generate
under operator authority for a separate on-body edit. The source is the
approved current slot 4 in a matching front C1717 pack with slot 1. Never
modify the gallery. Keep the 720 x 1280 result private, compare it to the
original photo, inspect hand and print quality, adult suitability, action
and props, and report opening_sha and scene_matches with the existing
approval. A creative plan or digest alone is insufficient for approval.

The separate jenca_comparison module accepts only the five individually
approved prior IDs. It stores at most one additional intent per case under
jencaUgcComparison20261223. No new route, timer or scheduler. Call submit
with execute=False first, and execute=True only within the approved scope.
Five reservations of at most 480 quoted credits each. The provider controls
actual billing. Refusal or an ambiguous response stays reserved permanently.
Only collect by the recorded ID. No automatic linkage, publishing, recharges
or new starts on other listings. Preserve original operator reviews.

Rollback through the previous immutable release with no migration. Stop new
work first. Keep the matching collector available to reconcile outstanding
IDs. Never discard journals or resubmit. No new credentials or dependencies.

## Handheld UGC v2, bounded vertical backfill

New prompts require a single adult, plain front neckline, hidden back label, continuous paired
limbs and no handoffs to the camera. Check both actual reference bytes and actual clips for
these properties. In addition to the story and shot proofs, a current worker must attest
X-CAM-Jenca-Body-QA bound to each SHA. Previously submitted v1 clips retain their original
requirements. Never manufacture the header from a prompt or an approval ID.

The API lifespan supervises a separate service-account batch process only when the owner
activates the single dated campaign via a private JSON grant in the Jenca state directory.
This is separate from the read-only connection monitor. The grant binds the configured
tenant, exact listings, pilot, profile, model, 27 starts and 12,960 quoted credits. No top-up,
fallback charge, synthetic Muse identity, task reset, queue takeover or second attempt.
Hold past trials, rejections, material changes, missing sources, missing commands and leases.
Check managed Drive before the opening and before the paid request. Both checks include
earlier designs. Unknown portrait dimensions block a new request. Service file lock and
PostgreSQL operator reservations serialize starts. Never clear the reservation for timeouts.

Use only a verified C1717 on-body original. A rejected opening incurs no video charge.
Sample 90 frames over the full 15 seconds, check audio presence and decode, compare
against the original and store the result as a separate pending-review revision on Drive.
No local MP4 or R2 copy. Sampling cannot prove every frame or the spoken words.
Require a clean pilot review plus verified matching Drive digest before other starts.
Only the review receipt enters the existing operator journal. No public route, publication,
automated listing attachment or removal of existing files. The monitor does not claim that
a held review is a delivered listing video.

Roll back by disabling the private campaign grant and waiting for in-flight work before
switching back through the normal backend release. Keep the command ledger and reconcile
every accepted ID with its own collector. No schema, dependency or credential change.

### Single-take amendment for the December 23 backfill

The original Pharmacy Valentine result 9390 was held for visual defects. Only a second
explicit operator grant naming that result and the single-take motion version can unlock
one retake. It is scoped to the original reviewed hero and failed Drive digest. A separate
reservation on the command and the original journal precedes creation. Do not delete it
even after a timeout. The 27-start ceiling includes both pilots. No change to worker or
historical two-cut contracts. For this cohort, use one uninterrupted full-print view and
require visible continuity of hands and props instead of checking two cuts. No ordinary
start before the new pilot passes its own 90-frame check and verified Drive readback.
Disable the grant before rollback. Previous versions cannot reconcile nested retakes.

### Wallet-funded automation, December 23

An independent service-only consent file cam-vertical-auto-v1.json selects the ongoing
front C1717 queue. The finite campaign and both historic pilot receipts remain intact.
Keep its existing grant for the supervisor and historic collection. The new grant binds
tenant, model, natural motion, private Drive review, a mandatory new pilot, all eligible
listings and available wallet only. Enabling this mode permits spending the **whole
available balance**, including future credits, without a daily, campaign or fixed
per-video ceiling. It never tops up. The existing paid switch, exact model, enabled
configuration, operator identity, lease, circuit, current design and listing holds apply.
A live quote is checked again before reference upload. A price rise at that stage stops
the attempt before reservation and triggers a fresh check. The supplier controls billing.

Check the private batch status alongside the read-only MCP monitor. waiting_for_credit
means no paid intent. Its nextCheck is UTC epoch seconds, normally 600 seconds from
the last insufficient balance, including after service restarts. A longer provider
Retry-After wins. The worker stores timing, reason and quote only. Credentials, balance,
response bodies and signed links stay out of the status. A pending receipt always takes
priority. An explicit 402 without job evidence is archived on the command. Any ambiguous POST requires reconciliation and
cannot be retried by a refill. Do not clear either journal. Run the console with
--status as the CAM service account to inspect the last step.

The first new reservation is the only pilot. Use the original slot 4 and independently
verify slot 1 in the same active pack. The natural take keeps both hands empty, the
torso facing the phone and the full ink visible through a head turn and a nod. No
product text enters the prompt. Compare both references at opening review and again
over 90 video samples. Keep native audio, duration, dimensions and verified Drive bytes.
The pilot must pass every check before another start. Other rejected clips remain
private candidates, never published or attached automatically. Sampling can miss
transient defects. Review any visual hold before using a clip.

No schema, new dependencies, secrets, public endpoint or separate systemd timer.
For rollback, stop new admission, keep the matching collector to drain accepted IDs,
archive the auto grant and revert through the immutable release process. Keep historical
grants inactive when reverting if those batches must remain paused. Check service health
and preserve all existing command and job receipts.

### December 23 owner rollout for occasion-based portrait videos

The owner requested all eligible C1717 front listings on the existing wallet.
Release the queue independently of the reviewed, quarantined 9403 result.
Keep that original hold unchanged. Only its matching archived SHA, listing,
complete pilot evidence and private verified Drive copy allow this transition.
No other failed pilot, missing proof or uncertain job can authorize another start.
The existing private grant, paid flag, tenant, operator, model and wallet checks
are still mandatory. Never recharge. When funds are insufficient persist the
next check for 600 seconds later, respecting a longer supplier delay.

For new automatic reservations, occasion_v1 uses controlled background,
ambient sound and reactions. Reference 4 sets garment color and fit, reference
1 assists with the print. Jenca still receives one reviewed portrait.
An old design-only still hold may be evaluated once using the new editing
method. Unavailable opening steps defer that listing for 30 minutes. Never
retry a charged job this way. Other holds, in-flight work and older reviews
stay intact. Keep all output private and in pending_review, including failures.

Inspect 90 ordered samples and three native-size frames for material product
errors. Camera drift, action, expression, an uninterrupted take and exact
background are notes. Preserve adult, anatomy, front collar, legibility,
product identity, real motion, visual continuity, media and storage checks.
Sampling can miss transient defects. Inspect old reviews under their original
policy. No new credential, package, migration or separate scheduler.

To roll back, pause new admission via the private grant after outstanding jobs
are collected, retain all journals, and switch to the previous immutable
backend. Check the historical batch is still held before removing any grant.
Never clear reservations, repost a paid create or relabel historic results.

A matched final provider failure with no output keeps the operator reservation
and marks the affected non-pilot job operator_failed. Unresolved submits, unknown
states, conflicting IDs and ambiguous outputs cannot take that path. Check the
API journal for Jenca queue state and next_seconds. The event excludes listing
copy, provider payloads, keys, wallet balance and media links.

After three consecutive confirmed supplier failures allow the next eligible
product ten minutes after the most recent failure. For older receipts use
the recorded start as the reference time. If an accepted job later explicitly
reports insufficient credit, apply the ten-minute wait immediately. Each
subsequent admission uses a fresh quote and wallet check. Pending work comes
first. A status-only check can classify the most recent historic failure.
Only bounded categories reach the journal. Provider messages stay private.
This is a cooldown on new products, never a retry of the failed render.

### December 23 owner amendment for the Jenca backup model

For the wallet campaign with the exact archived pilot above, the owner authorized
xai/grok-imagine-video as a backup to xai/grok-imagine-video-1.5-lite. The live
catalog listed 1056 credits for 15 seconds in vertical 720p. This is an example
quote. Recheck live price and wallet before each start and before reference upload.
A run of three confirmed primary failures selects the backup for new items for
one hour from the last failure. Leave content, billing, reference and settings
holds out of this decision. A full queue of uncertain jobs cannot activate fallback.
Retain one durable start per product. Never resubmit the original failed listing.
A successful backup does not prevent the scheduled primary probe. Each accepted
job pins its own model for polling, even after the routing window closes.

Keep existing grant checks, existing model for manual and old campaigns and
native MP4 validation. No new secrets, dependencies, public API or migration.
Drain any pending secondary job using the current collector before rollback.
Never run a primary-only collector on a secondary job.

### Refunded server errors only

The only exception to the failed-item hold above is a final Jenca server
failure with an explicit wallet refund and no output. Wait at least ten
minutes and allow one replacement per eligible product. Match the exact
job, model, amount and known refund message twice. Reject ambiguous
submissions, generic errors, policy refusals, changed references, active
leases and any prior output. A changed supplier message defaults to hold.
Repeat current source, image QA, Drive, wallet, price and model checks.
Archive the original command mark and original job receipt together with
the replacement intent under the existing claim lock. Rolling back before
commit leaves the old failure intact. Preserve both histories even after a
timeout. A second failure stays held. After recovery monitor both Jenca
job IDs, the live model, the individual QA result and Drive readback.
Pause new admissions and drain accepted jobs before reverting the backend.
No new dependencies, credentials, schema or direct data updates.

### December 23 · Require ten current listing images before a Jenca render

New Jenca jobs require one complete Picked generation for the same tenant,
listing, Picked timestamp and artwork. Require ten distinct original files
and hashes in slots 1 through 10, matching saved records and QA. Historical
packs and discarded Ideas cannot supply missing slots. The two reference
photos used for the opening remain slots 1 and 4.

Automatic selection, refunded replacements, operator starts and Jenca worker
submissions use this rule. The last check refreshes and locks the source
through the local reservation, before the paid request. Incomplete sets
remain pending for the normal scan. Keep collecting previously accepted IDs
with their original review rules. Preserve wallet checks and existing limits.

Use the immutable backend workflow with --no-migrate. Verify the active
revision, health and queue logs. This change adds no credentials, schema,
libraries or external calls. A rollback restores the two-photo admission
rule, so pause new starts and drain accepted jobs before reverting. Keep
all reservations and receipts.

### December 23 · Jenca recovery for the existing automatic campaign

This replaces the previous three-failure fallback for the approved pilot only.
The standard Grok 1.5 Lite path remains primary. After two distinct provider
failures, suspend the model for 30 minutes. Use Grok 1.5 Lite Server 2 through
the extended job API. Keep the old Grok endpoint for collection and checking
refunds only. During upgrade, recent failures from that endpoint keep an
existing primary outage open for the first Server 2 attempt.

Use the tenant journal and archived refunds to restore timers on restart.
After both active routes have failed, wait 60 minutes from the latest error.
One primary probe may then run. Another provider failure renews the wait.
Complete collection, visual inspection and private Drive verification before
continuing. Preserve any visual hold. No automatic publication or SMS update.
Credit, policy, input and settings issues are separate from provider outages.

Require the existing wallet, current ten-image pack, portrait 720p at 15 seconds,
and the same campaign grant. Check the Server 2 ceiling of 598 credits before
opening preparation. Quote the exact reviewed upload again, verify wallet and
bind expectedCost before making the single paid call. A lost create response
keeps its reservation for reconciliation. A replacement requires a verified
full refund, at least ten minutes and no prior replacement. Keep legacy IDs.

Cache only approved PNGs under the private service state directory. Use up to
32 entries of at most 8 MiB each. Ignore entries older than seven days and
prune on save. Compare tenant, listing, artwork, pack, both source digests and
opening instructions. Require the previous hero digest for retry reuse and
repeat visual QA. A pre-upgrade reference can be read only from pinned Jenca
media after refund verification. Regenerate if missing or stale.

Use the immutable backend deploy with --no-migrate. Verify the release,
readiness, worker status, receipts and queue delay. No grant or schema change.
For rollback pause new starts, reconcile all reservations and collect outstanding
IDs first. Older releases cannot interpret Server 2 receipts. Preserve journals
and use a forward fix if any Server 2 reservation already exists.

Allow up to 60 seconds for a Server 2 quote or create response. Do not retry
an ambiguous create. For a preflight delay, check the private status phase
for the quote, quote format or wallet recheck. Never log the provider body,
image URL or prompt. Keep the five-minute preflight delay and any longer
Retry-After across restarts.
