# CAM MCP Server Architecture

## Overview

Creative Asset Manager exposes an opt-in **Stateless Streamable HTTP MCP** endpoint at
`POST /api/v1/mcp` (`app/modules/mcp/`). It enables external AI clients and partner
systems to query tenant-scoped assets, Search V3 projections, Explorer hierarchies,
tags, and metadata profiles without opening raw unauthenticated or stateful endpoints.

- **Fail-closed configuration:** Controlled by `CAM_MCP_ENABLED` (default `False`). When
  disabled, `POST`, `GET`, and `DELETE` on `/api/v1/mcp` return `404 Not Found`.
- **Stateless transport:** Uses pure JSON-RPC 2.0 over HTTP `POST` (`2025-03-26` and
  `2025-06-18` compatible). `GET` and `DELETE` return `405 Method Not Allowed` with
  `Allow: POST` so zero idle SSE streams or PostgreSQL pool slots are held open.
- **Bounded ingress & in-app burst queue (`RequestCapacity`):**
  - Requests must declare `Content-Type: application/json` (`415` otherwise) and are
    streamed with a strict `256 KiB` body ceiling (`413` on overflow).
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
3. **Response and log hygiene:**
   - Nested metadata passes through `bounded()` (`MAX_JSON_NODES=1500`,
     `MAX_JSON_DEPTH=10`), stripping keys matching `token`, `secret`, `credential`,
     `signed_url`, or `raw_response`, and omitting `MetadataProfileModel.prompt_template`.
   - AI cost and token `usage` is omitted unless the intersected principal holds
     `ai_operations.read` or `ai_budget.read`.
   - Operational logs record only `tenant_id`, `credential_id`, `method`, `tool`,
     `is_error`, and `duration_ms`—never Bearer tokens, queries, or response bodies.

## Self-Service Credential Management API & UI

Signed-in interactive workspace members (`viewer`, `editor`, `operator`, `tenant_admin`)
can mint, inspect, and revoke personal MCP Bearer keys from `/settings/mcp` (alias
`/mcp-connect`, linked from the top-right account menu and *Access Management -> My access*):

- `GET /api/v1/mcp/keys?scope=mine|tenant` — Returns live MCP endpoint metadata,
  grantable scopes for the caller's role, tool summaries, and issued credentials
  (`scope=tenant` requires `tenant_members.manage`).
- `POST /api/v1/mcp/keys` — Mints a read-only (`allow_mutations=False`) credential
  whose `allowed_permissions` are a subset of `{"assets.read", "search.read",
  "ai_operations.read", "ai_budget.read"}` intersected with `principal.effective_permissions`.
  Enforces role-aware rate-limit ceilings (`<= 120/min` for standard members, `<= 600/min`
  for `tenant_members.manage`), a per-user cap of `20` active keys per tenant (`409`),
  and `AuthAuditEventModel` (`mcp_credential_created`).
- `POST /api/v1/mcp/keys/{credential_id}/revoke` — Immediately revokes an owned key
  (or any tenant key when holding `tenant_members.manage`) within `active_tenant_id`,
  recording `AuthAuditEventModel` (`mcp_credential_revoked`).
- **Anti-self-minting guard:** `_require_interactive_principal` rejects Principals
  authenticated via `mcp_api_credential`, `mcp:*` sessions, or `sms_sync_service` (`403
  interactive_session_required`). All responses carry `Cache-Control: no-store`.

## Phase 1 Read-Only Tools

All six Phase 1 tools advertise `readOnlyHint: true` and `destructiveHint: false`:

| Tool | Required Permission | Purpose |
| :--- | :--- | :--- |
| `cam_list_sources` | `assets.read` | Discover tenant sources, permitted root folders, and Search V3 capabilities and facets. |
| `cam_search_assets` | `search.read` | Unified Search V3 (`text`, `suggest`, `video`, `visual_similar`). |
| `cam_get_asset` | `assets.read` | Bounded PostgreSQL source-of-truth lookup by `asset_id`, `content_hash`, or `(external_source_id, external_asset_id)`. |
| `cam_browse_explorer` | `assets.read` | Indexed or live-provider folder and file listing with viewer scope, breadcrumbs, and folder notes. |
| `cam_list_tags` | `assets.read` | System tag catalog and active tenant metadata profile schemas and facets. |
| `cam_get_asset_metadata_batch` | `assets.read` | Batch read (up to 50 assets) of tags, rating, lifecycle state, `design_type`, and AI summary. |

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
