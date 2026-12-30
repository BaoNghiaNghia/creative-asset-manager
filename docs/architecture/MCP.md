# CAM MCP Server Architecture

## Overview

Creative Asset Manager exposes an opt-in **Stateless Streamable HTTP MCP** endpoint at
`POST /api/v1/mcp` (`app/modules/mcp/`). It enables external AI clients and partner
systems to query and operate tenant-scoped assets, Search V3 projections, Explorer
hierarchies, tags, metadata profiles, **GatorHats** (`Products` & `Reviews`),
**Tiktok Spy** (unified Etsy & Amazon listings, Multi-Garment Sequential Bundles `C1717`/`G180`/`G185`/`G500`, 10/13-slot Listing Images, TikTok SEO drafts, 9:16 Video UGC, US Commercial Trending Music, and SMS sync), **Review Board & Public Review Shares**, and **AI Operations & Processing
Job Queue** without opening raw unauthenticated or stateful endpoints.

- **Fail-closed configuration:** Controlled by `CAM_MCP_ENABLED` (default `False`). When
  disabled, `POST`, `GET`, and `DELETE` on `/api/v1/mcp` return `404 Not Found`.
- **Stateless transport & protocol completeness (`2025-06-18` & `2025-03-26`):**
  - Pure JSON-RPC 2.0 over HTTP `POST` echoing negotiated `MCP-Protocol-Version`.
  - Advertises and serves **Tools** (`tools/list`, `tools/call`, plus optional
    `only_authorized: true`), **Resources & RFC 6570 URI Templates** (`resources/list`,
    `resources/templates/list`, `resources/read` across `cam://workspace/overview`,
    `cam://explorer/*`, `cam://gatorhats/*`, `cam://etsy-spy/*`, `cam://review-board/*`,
    `cam://ai-operations/summary`), **Prompts** (`prompts/list`, `prompts/get` for 5
    guided workflows), **Completions** (`completion/complete`), and **Logging**
    (`logging/setLevel`).
  - `GET` and `DELETE` return `405 Method Not Allowed` with `Allow: POST` so zero idle
    SSE streams or PostgreSQL pool slots are held open.
- **Bounded ingress & in-app burst queue (`RequestCapacity`):**
  - Requests must declare `Content-Type: application/json` (`415` otherwise) and are
    streamed with a strict `256 KiB` body ceiling for read-only credentials (`allow_mutations=False`)
    and `22 MiB` for action-enabled credentials (`allow_mutations=True`, supporting `15 MiB`
    Base64 uploads alongside `file_url` and `asset_id`).
  - `RequestCapacity` (`app/core/request_capacity.py`) enforces an in-memory semaphore
    for `POST /api/v1/mcp` before reading the request body or checking out a PostgreSQL
    session (`CAM_MCP_MAX_CONCURRENT`, `CAM_MCP_QUEUE_WAIT_SECONDS`, `CAM_MCP_MAX_QUEUE_DEPTH`).
- **Browser & client CORS headers:** `CORSMiddleware` allows `Mcp-Session-Id` and
  `MCP-Protocol-Version` alongside `Authorization` and `Content-Type`.

## Authentication, Tenant Isolation, and RBAC

1. **Scoped Bearer credentials (`mcp_api_credentials`):**
   - Keys follow `cam_mcp_<prefix>_<secret>`. Plaintext is displayed once at creation or
     rotation; PostgreSQL stores only the `SHA-256` digest (`secret_hash`) and `key_prefix`.
   - Every credential is bound to a single `(tenant_id, user_id, membership_id)` via
     foreign keys, with `status` (`active` or `revoked`), optional `expires_at`, and
     per-credential `rate_limit_per_minute` (fixed 1-minute UTC windows in
     `mcp_rate_limit_windows`, returning `429` + `Retry-After` and powering live
     `requests_last_hour` / `requests_current_minute` telemetry).
2. **Canonical `CurrentPrincipal` synthesis (no parallel RBAC):**
   - Live database checks enforce `TenantModel.status == 'active'`,
     `UserModel.status == 'active'`, and `TenantMembershipModel.status == 'active'`.
   - Effective permissions are computed by least-privilege intersection:
     `effective_permissions = tenant_user_rbac_permissions & credential.allowed_permissions`.
   - `platform_admin` is **always `False`** for MCP requests.
   - Pure `viewer` principals inherit `ViewerFolderScopeService` folder boundaries across
     source discovery, Explorer browsing, single-asset inspection, batch metadata reads,
     Review Board asset previews, and inline WebP vision blocks.
   - **Workspace navbar module isolation (`navigation_modules`):**
     - GatorHats tools require `realistic-review-ugc` module access and enforce non-TikTokShop SQL filters.
     - Tiktok Spy tools (`cam_etsy_spy_*`, `cam_tiktok_trending_music`, `cam://etsy-spy/*`) require `etsy-spy` module access; default `viewer` and `operator` roles hold both `etsy_spy.read` and `etsy_spy.manage`.
     - Review Board tools require `review-board` module access.
     - AI Operations & Job Queue tools require `operations` / `queue` module access.
3. **Response, media link, and log hygiene:**
   - Nested metadata passes through `sanitize_mcp_payload()` and `bounded()`.
   - AI cost and budget details are omitted unless `ai_operations.read` / `ai_budget.read` is held.
   - Pre-signed 24h revocable `https://` `mcp_ticket` URLs are attached automatically to all
     authorized CAM media links and re-verified on every hit.

## Self-Service Credential Lifecycle & Diagnostics (`/settings/mcp`)

- `GET /api/v1/mcp/keys?scope=mine|tenant` — Lists endpoint metadata, 20 grantable scopes,
  20 tool summaries, 5 workflow prompts count, and issued credentials with live
  `requests_last_hour`, `requests_current_minute`, and `expires_in_days_remaining`.
- `POST /api/v1/mcp/keys` — Mints a new scoped Bearer key (`mcp_credential_created`).
- `PATCH /api/v1/mcp/keys/{credential_id}` — Updates `name`, `allowed_permissions`,
  `allow_mutations`, `rate_limit_per_minute`, or `expires_at` in place without changing
  the Bearer token (`mcp_credential_updated`).
- `POST /api/v1/mcp/keys/{credential_id}/rotate` — Mints a replacement key with identical
  settings and either revokes the old key immediately (`grace_period_minutes=0`) or sets
  a bounded overlap grace window (`1..1440` minutes) for zero-downtime rollover
  (`mcp_credential_rotated`).
- `POST /api/v1/mcp/keys/{credential_id}/revoke` — Immediately revokes a key and all its
  pre-signed media links (`mcp_credential_revoked`).
- `POST /api/v1/mcp/diagnostics` — Non-quota-consuming self-test probing MCP readiness,
  capacity, latency, and exact authorized tools/resources/prompts for the user or an
  optional pasted Bearer `api_key` (never reflecting secrets).

## CAM MCP Tools (20 Tools: 13 Read-Only + 7 Workflow Action)

| Tool | Required Permission | Read-Only | Purpose |
| :--- | :--- | :--- | :--- |
| `cam_list_sources` | `assets.read` | Yes | Discover tenant sources, permitted root folders, and Search V3 capabilities. |
| `cam_search_assets` | `search.read` | Yes | Unified Search V3 (`text`, `suggest`, `video`, `visual_similar`). |
| `cam_get_asset` | `assets.read` | Yes | PostgreSQL asset details, tags, rating, AI analysis, and inline WebP vision. |
| `cam_browse_explorer` | `assets.read` | Yes | Indexed or live-provider folder/file browsing with viewer scope & folder notes. |
| `cam_list_tags` | `assets.read` | Yes | System tag catalog and active tenant metadata profile schemas. |
| `cam_get_asset_metadata_batch` | `assets.read` | Yes | Batch read (up to 50 assets) of tags, rating, lifecycle state, and AI summary. |
| `cam_explorer_asset_action` | `assets.manage` | No | Assign/remove/set asset tags, set 1–5 star ratings, and update folder notes. |
| `cam_gatorhats_query` | `realistic_review_ugc.read` | Yes | Query all GatorHats Stage 0–5, Products, Reviews, Cap Stack, and Typography V2 datasets. |
| `cam_gatorhats_get_item` | `realistic_review_ugc.read` | Yes | 360-degree GatorHats detail (by keyword text or UUID, product, source_plan, campaign, candidate, job, typography_reference) with inline vision. |
| `cam_gatorhats_keyword_action` | `realistic_review_ugc.run` | No | GatorHats Stage 0 keywords, Research Inbox, Creative Brief & V3, Stage 1 artwork, and Typography V2 Style Lab. |
| `cam_gatorhats_products_action` | `realistic_review_ugc.run` / `configure` / `assets.generate` | No | GatorHats Product Registry, placement blueprints, Hat Stock ZIP, Source Plan sync, Stage 2 Ecommerce/Colorways, and Stage 3 Seedance videos. |
| `cam_gatorhats_reviews_and_ops_action` | `realistic_review_ugc.run` / `configure` / `typography_reference.*` | No | GatorHats Reviews campaigns, candidates, Stage 4–5 jobs, Loox exports, Cap Stack, Typography library, Scout agents, and skills. |
| `cam_etsy_spy_query` | `etsy_spy.read` | Yes | Query all 18 Tiktok Spy (unified Etsy & Amazon) datasets (overview, Eligible/Picked/Later listings, marketplace & garment filters, garment options/colors, image reruns, VN days, keywords, trademarks, SMS ideas, Scout/Muse, logs). |
| `cam_etsy_spy_get_listing` | `etsy_spy.read` | Yes | 360-degree Tiktok Spy listing dossier (by numeric Etsy ID or 10-char Amazon ASIN) with Multi-Garment Sequential Bundles, 10/13-slot packs, reruns, TikTok draft, 9:16 Video UGC, and inline vision. |
| `cam_tiktok_trending_music` | `etsy_spy.read` | Yes | Search US Commercial Music Library trending tracks and attach Tiktok Spy listing context (Etsy ID or Amazon ASIN) for TikTok drafts and 9:16 Video UGC. |
| `cam_etsy_spy_action` | `etsy_spy.manage` | No | Execute all 39 Tiktok Spy UI actions across Etsy & Amazon: Pick/Unpick/Later (single & bulk with multi-garment bundles), update/advance garment bundles, Blacklist/Win/Parent keywords, slot color/delete/rerun & design feedback, extraction/TikTok drafts/backfill, 9:16 Video UGC regen, SMS preflight/readback/share/snapshot, trademark lookup, and Scout agent pairing/rotation/revocation. |
| `cam_review_board_query` | `public_review.read` / `manage` | Yes | Review Board stats, annotation issues, full pinned comment threads (with inline asset vision), and Public Review shares. |
| `cam_review_board_action` | `public_review.resolve` / `manage` | No | Resolve/reopen Review Board issues and create, update, rotate secrets, or revoke Public Review share links. |
| `cam_ai_operations_query` | `ai_operations.read` | Yes | AI Operations summary, Processing Job Queue, failure hotspots, usage ledger, pipeline snapshot, Search V3 coverage, and budget status. |
| `cam_ai_operations_action` | `ai_jobs.retry` / `ai_jobs.cancel` | No | Retry failed Processing Queue jobs (single `job_id` or bulk by `error_code`) and cancel pending/running jobs. |

## Multimodal Vision (`include_inline_image`) & MCP Prompts

- `cam_get_asset`, `cam_gatorhats_get_item`, `cam_etsy_spy_get_listing`, and
  `cam_review_board_query(dataset='issue_detail')` accept `include_inline_image: true`
  and `max_inline_images` (`1..4`, default `1`), appending `<= 512x512` WebP MCP
  `{"type": "image", "mimeType": "image/webp", "data": "<base64>"}` blocks.
- `prompts/list` and `prompts/get` expose 5 workflow templates:
  `gatorhats-keyword-to-stage2`, `etsy-spy-winning-hunt`, `visual-design-qa`,
  `review-board-triage`, and `ai-job-queue-triage`.

## Rollback

- **Immediate runtime disable:** Set `CAM_MCP_ENABLED=false` in the environment file and
  restart `creative-asset-manager-api.service`.
- **Backend release rollback:** Run `bash scripts/cam-rebuild-backend.sh --rollback`.
- **Frontend release rollback:** Repoint `/var/www/creative-asset-manager/current` to
  `/var/www/creative-asset-manager/previous`.
