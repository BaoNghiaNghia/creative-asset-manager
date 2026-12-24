# CAM MCP Server Architecture

## Overview

Creative Asset Manager exposes an opt-in **Stateless Streamable HTTP MCP** endpoint at
`POST /api/v1/mcp` (`app/modules/mcp/`). It enables external AI clients and partner
systems to query tenant-scoped assets, Search V3 projections, Explorer hierarchies,
tags, metadata profiles, **GatorHats** (`Products` & `Reviews`), and **Etsy Spy**
without opening raw unauthenticated or stateful endpoints.

- **Fail-closed configuration:** Controlled by `CAM_MCP_ENABLED` (default `False`). When
  disabled, `POST`, `GET`, and `DELETE` on `/api/v1/mcp` return `404 Not Found`.
- **Stateless transport:** Uses pure JSON-RPC 2.0 over HTTP `POST` (`2025-03-26` and
  `2025-06-18` compatible). `GET` and `DELETE` return `405 Method Not Allowed` with
  `Allow: POST` so zero idle SSE streams or PostgreSQL pool slots are held open.
- **Bounded ingress & in-app burst queue (`RequestCapacity`):**
  - Requests must declare `Content-Type: application/json` (`415` otherwise) and are
    streamed with a strict `256 KiB` body ceiling for read-only credentials (`allow_mutations=False`)
    and `22 MiB` for action-enabled credentials (`allow_mutations=True`, supporting `15 MiB`
    Base64 uploads alongside `file_url` and `asset_id`).
  - `RequestCapacity` (`app/core/request_capacity.py`) enforces an in-memory semaphore
    for `POST /api/v1/mcp` before reading the request body or checking out a PostgreSQL
    session:
    - `CAM_MCP_MAX_CONCURRENT` (`0` = automatic `min(4, max(2, pool_total // 3))`, giving
      `4` concurrent MCP calls on an `8+4=12` DB pool while reserving `8` DB connections
      for interactive CAM Web UI and worker traffic).
    - `CAM_MCP_QUEUE_WAIT_SECONDS` (`15.0`s default): bursts wait smoothly in memory
      instead of immediately failing with `429`, returning `503 mcp_queue_timeout` with
      `Retry-After: 2` only if the wait deadline expires.
    - `CAM_MCP_MAX_QUEUE_DEPTH` (`32` default): excess bursts beyond the bounded queue
      fail closed immediately with `503 mcp_queue_full` and `Retry-After: 2`.
- **Browser & client CORS headers:** `CORSMiddleware` allows `Mcp-Session-Id` and
  `MCP-Protocol-Version` alongside `Authorization` and `Content-Type`.

## Authentication, Tenant Isolation, and RBAC

1. **Scoped Bearer credentials (`mcp_api_credentials`):**
   - Keys follow `cam_mcp_<prefix>_<secret>`. Plaintext is displayed once at creation;
     PostgreSQL stores only the `SHA-256` digest (`secret_hash`) and `key_prefix`.
   - Every credential is bound to a single `(tenant_id, user_id, membership_id)` via
     foreign keys, with `status` (`active` or `revoked`), optional `expires_at`, and
     per-credential `rate_limit_per_minute` (fixed 1-minute UTC windows in
     `mcp_rate_limit_windows`, returning `429` + `Retry-After`).
2. **Canonical `CurrentPrincipal` synthesis (no parallel RBAC):**
   - Live database checks enforce `TenantModel.status == 'active'`,
     `UserModel.status == 'active'`, and `TenantMembershipModel.status == 'active'`.
   - Effective permissions are computed by least-privilege intersection:
     `effective_permissions = tenant_user_rbac_permissions & credential.allowed_permissions`.
   - `platform_admin` is **always `False`** for MCP requests.
   - Pure `viewer` principals inherit `ViewerFolderScopeService` folder boundaries across
     source discovery, Explorer browsing, single-asset inspection, and batch metadata reads.
   - **Workspace navbar module isolation (`navigation_modules`):**
     - `cam_gatorhats_query` and `cam_gatorhats_get_item` require both
       `realistic_review_ugc.read` **and** `(navigation_modules is None or 'realistic-review-ugc' in navigation_modules)`.
       All SQL queries enforce GatorHats-only workspace clauses
       (`root_folder_id != TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID`, non-TikTokShop campaigns,
       and `workspace == 'gatorhats'` Scout agents) so TikTokShop data never leaks.
     - `cam_etsy_spy_query` and `cam_etsy_spy_get_listing` require both
       `etsy_spy.read` **and** `(navigation_modules is None or 'etsy-spy' in navigation_modules)`.
3. **Response and log hygiene:**
   - Nested metadata passes through `sanitize_mcp_payload()` and `bounded()`
     (`MAX_JSON_NODES=1500`, `MAX_JSON_DEPTH=10`), stripping keys matching `token_hash`,
     `secret_hash`, `scout_token_hash`, `lease_token`, `lease_hash`, `drive_file_id`,
     `drive_folder_id`, `token`, `secret`, `credential`, `signed_url`, or `raw_response`,
     and omitting `MetadataProfileModel.prompt_template`.
   - AI cost and token `usage` is omitted unless the intersected principal holds
     `ai_operations.read` or `ai_budget.read`.
   - **Pre-signed revocable HTTPS media links (`mcp_ticket`):** Every internal CAM image
     or video URL returned across Asset Explorer, GatorHats, and Etsy Spy tools is
     automatically signed as a complete `https://` URL with an `HMAC-SHA256`
     `mcp_ticket` (`24h` TTL, bound to `credential_id`, `tenant_id`, canonical path,
     and canonical query parameters) so browsers, Markdown viewers, spreadsheets, and
     agents can open images directly without browser session cookies. Every media hit
     re-verifies live credential `status == 'active'`, RBAC/navbar module grants,
     Viewer folder scope, and GatorHats non-TikTokShop entity isolation; revoking an
     MCP key invalidates all its previously issued media links immediately. Allowlisted
     read-only media `GET`/`HEAD` routes also accept `Authorization: Bearer cam_mcp_...`.
   - Operational logs record only `tenant_id`, `credential_id`, `method`, `tool`,
     `is_error`, and `duration_ms`—never Bearer tokens, queries, or response bodies.

## Self-Service Credential Management API & UI

Signed-in interactive workspace members (`viewer`, `editor`, `operator`, `tenant_admin`)
can mint, inspect, and revoke personal MCP Bearer keys from `/settings/mcp` (alias
`/mcp-connect`, linked from the top-right account menu and *Access Management -> My access*):

- `GET /api/v1/mcp/keys?scope=mine|tenant` — Returns live MCP endpoint metadata,
  grantable scopes for the caller's role and navbar modules, tool summaries, and issued
  credentials (`scope=tenant` requires `tenant_members.manage`).
- `POST /api/v1/mcp/keys` — Mints a tenant-scoped credential whose
  `allowed_permissions` are a subset of `{"assets.read", "search.read",
  "realistic_review_ugc.read", "realistic_review_ugc.run",
  "realistic_review_ugc.configure", "assets.generate", "etsy_spy.read",
  "typography_reference.read", "typography_generate.run",
  "typography_reference.upload", "typography_reference.manage",
  "ai_operations.read", "ai_budget.read"}` intersected with the caller's effective
  permissions and navbar module grants. Keys default to read-only
  (`allow_mutations=False`); selecting GatorHats action scopes (or toggling
  **Enable GatorHats UI Actions (Read & Write)**) sets `allow_mutations=True` for
  GatorHats workflows while keeping Asset Explorer and Etsy Spy read-only. Enforces
  role-aware rate-limit ceilings (`<= 120/min` for standard members, `<= 600/min` for
  `tenant_members.manage`), a per-user cap of `20` active keys per tenant (`409`), and
  `AuthAuditEventModel` (`mcp_credential_created`).
- `POST /api/v1/mcp/keys/{credential_id}/revoke` — Immediately revokes an owned key
  (or any tenant key when holding `tenant_members.manage`) within `active_tenant_id`,
  recording `AuthAuditEventModel` (`mcp_credential_revoked`).
- **Anti-self-minting guard:** `_require_interactive_principal` rejects Principals
  authenticated via `mcp_api_credential`, `mcp:*` sessions, or `sms_sync_service` (`403
  interactive_session_required`). All responses carry `Cache-Control: no-store`.

## Phase 1 Read-Only Tools

All ten read-only tools advertise `readOnlyHint: true` and `destructiveHint: false`:

| Tool | Required Permission | Purpose |
| :--- | :--- | :--- |
| `cam_list_sources` | `assets.read` | Discover tenant sources, permitted root folders, and Search V3 capabilities and facets. |
| `cam_search_assets` | `search.read` | Unified Search V3 (`text`, `suggest`, `video`, `visual_similar`). |
| `cam_get_asset` | `assets.read` | Bounded PostgreSQL source-of-truth lookup by `asset_id`, `content_hash`, or `(external_source_id, external_asset_id)`. |
| `cam_browse_explorer` | `assets.read` | Indexed or live-provider folder and file listing with viewer scope, breadcrumbs, and folder notes. |
| `cam_list_tags` | `assets.read` | System tag catalog and active tenant metadata profile schemas and facets. |
| `cam_get_asset_metadata_batch` | `assets.read` | Batch read (up to 50 assets) of tags, rating, lifecycle state, `design_type`, and AI summary. |
| `cam_gatorhats_query` | `realistic_review_ugc.read` | Query all GatorHats (`Products` & `Reviews`) datasets: overview, Stage 0 keywords, research signals, Creative Briefs, Stage 1 keyword images, products & hat stock/placement, source plans & folders, Stage 2 Ecommerce jobs, colorways, Stage 3 videos, campaigns, candidates, Stage 4 jobs, Stage 5 Loox reviews, generation/exports/deliveries, Cap Stack, skills/Scout, and Typography V2 (`typography_reference.read`). |
| `cam_gatorhats_get_item` | `realistic_review_ugc.read` | 360-degree GatorHats entity detail for `keyword` (by UUID or exact keyword text), `product`, `source_plan`, `campaign`, `candidate`, `job`, or `typography_reference`. |
| `cam_gatorhats_keyword_action` | `realistic_review_ugc.run` (`allow_mutations=true`) | GatorHats Stage 0 keyword resolve/pick/feedback/source-image, Research Inbox, Creative Brief & Creative V3, Stage 1 artwork, and Typography V2 Style Lab & Stage 2 handoff (`readOnlyHint: false`). |
| `cam_gatorhats_products_action` | `realistic_review_ugc.run` / `configure` / `assets.generate` (`allow_mutations=true`) | GatorHats Product Registry, placement blueprints, Hat Stock ZIP, Source Plan sync, Stage 2 Ecommerce/Scene/Run-All/UGC Scout, 13-Colorway jobs, and Stage 3 Seedance videos (`readOnlyHint: false`). |
| `cam_gatorhats_reviews_and_ops_action` | `realistic_review_ugc.run` / `configure` / `typography_reference.*` (`allow_mutations=true`) | GatorHats Reviews campaigns, candidates, Stage 4 UGC queue/jobs, Stage 5 Loox reviews, review tasks/exports/deliveries, Cap Stack, references, Typography library, Scout agents, and skills (`readOnlyHint: false`). |
| `cam_etsy_spy_query` | `etsy_spy.read` | Query all Etsy Spy datasets: overview & Scout progress, Eligible/Picked/Later listings, observed VN days & occasion groups, keywords, parent/win keywords, blacklist, later seeds, sessions, trademarks & cached lookup, SMS ideas, media audit & color palettes, Scout/Image agents & Muse queue, and redacted logs. |
| `cam_etsy_spy_get_listing` | `etsy_spy.read` | 360-degree Etsy Spy dossier for one `listing_key` (observations, trademarks, Picked/Later receipts, extracted designs & Design Inventory V3, internal reviews, color feedback, 10-slot image packs & garment color analysis, TikTok draft & YTrends evidence, Muse Video UGC, and SMS Listing Idea preflight). |
| `cam_etsy_spy_action` | `etsy_spy.manage` (`allow_mutations=true`) | Etsy Spy Pick/Unpick/Later (single & bulk up to 200), Blacklist/Win/Parent keywords, thumbnail re-extract, Design extraction retry/backfill, TikTok Shop draft queue/retry/regenerate/YTrends refresh, and cached USPTO trademark batch lookup (`readOnlyHint: false`). |
| `cam_explorer_asset_action` | `assets.manage` (`allow_mutations=true`) | Asset Explorer tag curation (`assign_tags`, `remove_tags`, `set_tags`), `set_rating` (`1..5` or `null`), and Markdown `update_folder_note` with `ViewerFolderScopeService` enforcement (`readOnlyHint: false`). |

## Multimodal Vision (`include_inline_image`) & MCP Prompts

- `cam_get_asset`, `cam_gatorhats_get_item`, and `cam_etsy_spy_get_listing` accept optional
  `include_inline_image: true` and `max_inline_images` (`1..4`, default `1`), appending
  `<= 512x512` WebP MCP `{"type": "image", "mimeType": "image/webp", "data": "<base64>"}`
  content blocks after `content[0]` (`text`) for direct multimodal inspection.
- `prompts/list` and `prompts/get` expose workflow templates (`gatorhats-keyword-to-stage2`,
  `etsy-spy-winning-hunt`, `visual-design-qa`).
- `prune_stale_mcp_records()` runs on a 300-second in-process monotonic throttle during
  rate-limit consumption, pruning `mcp_idempotency_records` older than 7 days and orphaned
  `mcp_rate_limit_windows` older than 2 hours.

## Phase 2 Mutation Safety Gate

`app/modules/mcp/mutation_gate.py` (`execute_mutation_gate`) enforces a three-layer gate
for any future write tools:
1. `credential.allow_mutations == True` **and** the required domain permission.
2. Mandatory `idempotency_key` persisted in `mcp_idempotency_records` with canonical
   payload `SHA-256` conflict detection (`409` on mismatch, cached replay on match).
3. Two-step confirmation (`confirmed=False` returns a dry-run preview without mutating).

## Operator Credential CLI

Provision, list, and revoke credentials using `scripts/cam-mcp-key.sh` (wrapping
`python -m app.operations.mcp_cli`):

```bash
sudo scripts/cam-mcp-key.sh create --name "ExternalAgent"
sudo scripts/cam-mcp-key.sh list
sudo scripts/cam-mcp-key.sh revoke <CREDENTIAL_ID> --reason "Key rotation"
```

## Rollback

- **Immediate runtime disable:** Set `CAM_MCP_ENABLED=false` in the environment file and
  restart `creative-asset-manager-api.service` (`/api/v1/mcp` immediately returns `404`,
  and `POST /api/v1/mcp/keys` returns `503 mcp_disabled`).
- **Backend release rollback:** Run `bash scripts/cam-rebuild-backend.sh --rollback` to
  restore the previous backend release symlink (or downgrade `0230_cam_mcp_api_credentials`
  to `0229_etsy_occasion_rank_v4` first if rolling back to a pre-0230 release).
- **Frontend release rollback:** Repoint `/var/www/creative-asset-manager/current` to
  `/var/www/creative-asset-manager/previous` (`scripts/deploy-cam-frontend.sh` preserves
  the previous release symlink automatically).
