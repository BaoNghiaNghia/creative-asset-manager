# Muse Image V6.1 continuous admission and 1600px CAM gallery

2026-11-29. User-requested scoped automation; no V7 renderer work.

## Runtime
The existing API lifespan runs a single 120-second opt-in sweep. It scans
50 Picked listings per tick, rotates through pages, and attempts at most
one fresh source preflight. Existing packs, galleries, deletion tombstones,
unverified latest masters, active leases, incomplete or uncertain packs,
cooldown, legacy active workers, and STOP remain fenced. An exhausted
quiescent pack may be skipped by the existing queue guard. The scheduler
cannot claim or render. The ordinary dedicated Muse V6.1 cron remains the
only renderer. The commit transaction repeats fresh source, tenant, legacy,
capability, resource and flow checks after provider I/O; no automatic
reactivation of a stopped flow.

## Operator opt-in (default OFF)
The trusted API service environment must explicitly set all of:
- CAM_MUSE_V61_AUTO_ADMISSION_ENABLED=true
- CAM_MUSE_V61_AUTO_BUNDLE_SHA256=da10307e9e6b3e04a9e19daa68d888033c9678ca30bdae8a8f40deed4a2038ea
- CAM_MUSE_V61_AUTO_CAPABILITY_PACK=16d27ecb4d9b755d2fabc39b3f6af947c513b34ce925343c2ef00b24261c063b

The anchor is the existing real operator-approved V6.1 pack for the
configured CAM_MUSE_TENANT_ID; its evidence establishes the previously
verified installed native capability, not independent proof of a new
render or authority to schedule other products by itself. The explicit
operator opt-in supplies the latter. An absent, revoked, mismatched or
unverified anchor fails closed. Never include a bearer/lease/DB secret
in the configuration or logs. Only the operator may install it, via the
existing API service environment. No schema migration or new dependencies.

## Backup and placement
Accept an actual private verified remote-backup receipt no older than
108 hours (Tue/Fri 22:00 Asia/Ho_Chi_Minh, 96-hour maximum gap + 12-hour
grace, same as the existing general receipt check). Missing, invalid,
future or stale receipts still block admission. This is not off-host
restore verification; automated admissions record backup-only scope.
Never generate a receipt or start a backup merely to clear the gate.
Fresh plans use existing SMS 150% editorial sizing with M targets,
factory width and conservative nominal body-length limits, 150 mm collar
gap, 50 mm nominal hem margin, 9 preflight-eligible contrast colors.
No claim of physical calibration or factory fit. C1717 front only.

## Gallery
The new immutable V61 gallery policy is scoped to fresh explicitly
authorized plans. Legacy registry/bundle pins remain unchanged; the
individual command/status declares its 1600px minimum. Historical preview
plans/receipts are not upgraded or moved. Exact uploaded PNG dimensions,
SHA-bound independent CAM visual QA, role/epoch/attempt identity,
verified Drive readback, and the existing transactional gallery
projection remain mandatory. No upscaling. This legacy policy does not
claim independent provider-origin attestation, physical calibration,
commercial rights, or automatic publishing to Etsy/TikTok/SMS.

## Verification and rollback
Isolated SQLite and mocked provider/storage tests cover opt-in, tenant
scope, source validity, color/placement, backup freshness and invalid
permissions, STOP/busy behavior, sequential candidate selection,
independent QA before gallery, immutable historical preview and receipt
policy binding. These do not prove a live 13/13 pack, worker compatibility
with fresh 1600px gallery descriptors, or automatic next product.
Keep the existing unresolved pack/lease untouched; reconcile from real
worker evidence, never timeout-reset it. No provider/Drive production
test in the regression suite. Review the first fresh pack and automatic
next selection before declaring end-to-end automation verified.
Disable the opt-in and restart only the API to stop new automatic
admissions; the existing flow STOP remains authoritative for claims.
Do not roll back to a reader that cannot interpret the new gallery
receipt scope after a new-policy pack is admitted; drain and use a
forward-compatible rollback retaining that receipt decoder. No data
deletion or receipt rewrites.
