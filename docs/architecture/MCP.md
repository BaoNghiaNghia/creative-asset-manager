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
- **Bounded ingress:** Requests must declare `Content-Type: application/json` (`415`
  otherwise) and are streamed with a strict `256 KiB` body ceiling (`413` on overflow).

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
  restart `creative-asset-manager-api.service` (`/api/v1/mcp` immediately returns `404`).
- **Full release rollback:** Downgrade additive revision `0230_cam_mcp_api_credentials` to
  `0229_etsy_occasion_rank_v4` via Alembic before activating the previous `0229` release
  with `cam-rebuild-backend.sh --rollback`.
