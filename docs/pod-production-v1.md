# POD Production V1

Base: Shopify Assets frontend release c956a9f88. Isolated branch feat/pod-production-20261203.
No production deployment, database migration execution, external AI API or worker connection is implied.

## Implemented
- Permission-gated POD Production sidebar group immediately after Etsy Spy; nine nested routes; shared responsive navigation.
- Independent read/run RBAC, explicit navbar module grants, existing active tenant-admin migration backfill only.
- Browser-only local raster batch: 4096 px long edge or centered 4500 x 5400 PNG, valid 300 DPI pHYs chunk, source alpha detection and explicit opaque-source rejection for production.
- Orders: one session-only order draft, individual print positions, instructions, independent retry, explicit visual review before downloads, reviewed JSON manifest.
- RealESRGAN, print extraction, AI restoration, durable order/library storage and automatic personalization remain unconnected. The corresponding pages clearly describe their status.
- Inputs stay on device; no customer records persisted in browser localStorage or sent to external APIs.

## Verification
- Frontend typecheck and targeted 38 Vitest tests passed.
- Backend authorization and migration regression: 7 tests passed on synthetic in-memory SQLite.
- Chromium synthetic image test: 4096 x 2731 and 4500 x 5400, alpha and 300 DPI metadata verified, opaque rejected, review gate and manifest checked, mobile navbar, zero page errors.
- Browser evidence: apps/client/.ui-qa/pod-production/result.json (ignored local QA output).
- Run browser test: cd apps/client && node scripts/pod-production-browser-smoke.mjs

## Remaining gates
- Verify live backend ancestry and migration head before any deployment; do not replace newer API modules with this frontend-base branch.
- Full staging gate, actual tenant migration, authenticated Windows worker handshake, GPU model benchmark, real order validation, and separate production deployment.
- Keep the zero-paid-API default. Raster resampling is not AI detail reconstruction.
