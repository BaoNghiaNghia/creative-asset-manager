# CAM Stitch Design & UI Engineering — integration plan

Date: 2026-12-06. Status: upstream feasibility reviewed; integration, authentication, pilot and rollout not yet performed. Priority: P1 pilot, P2 expansion. Existing P0 production safety and recovery work remains first.

## Verified upstream and fit

- Upstream: https://github.com/google-labs-code/stitch-skills, reviewed main commit `7a82e1be1659aa5c1f3d99fdb5b4b34f4664e71a`, Apache-2.0 LICENSE. README describes 16 skills in three bundles: stitch-design, stitch-build, stitch-utilities. This repository describes itself as not an officially supported Google product. The license on the skill source does not establish rights to any uploaded content or service terms.
- Stitch MCP endpoint documented by upstream: `https://stitch.googleapis.com/mcp`. Agent discovery must determine available V1/V2 tools; do not assume an API version or working credentials. See https://stitch.withgoogle.com/docs/mcp/setup/.
- CAM already uses React 18, TypeScript, Vite, existing CSS components, `apps/client/DESIGN.md`, `apps/client/styles/ui-foundation.css`, and CAM/evo tokens. Existing design guidance, security governance and multi-device/UI Auto-Fix contracts stay authoritative. Stitch is design-time assistance, not a runtime service dependency.

## Work packages and acceptance

| ID | Priority | Scope | Evidence required |
| --- | --- | --- | --- |
| CAM-STITCH-00 | P1 | Upstream and CAM compatibility review | Reviewed commit, license, capability mapping, roadmap (done) |
| CAM-STITCH-01 | P1 | Review selected upstream skill files, dependencies, scripts, tools and license; pin versions and set up a project-only coding agent | Audited manifest, documented pin, no secrets in git, real MCP discovery and authenticated read-only project listing, bounded request budget |
| CAM-STITCH-02 | P1 | Extract design context from source and existing token files | Reviewed sanitized DESIGN.md derivative, token/component inventory, no change to existing design authority |
| CAM-STITCH-03 | P1 | Job Queue pilot: compact filters/KPIs, existing status tabs/table, narrow-layout cards or internal table scroll, result dialog | Synthetic fixture only, explicit outbound export approval, private authorized project, approved variant(s) at 390x844, 768x1024, 1440x900 |
| CAM-STITCH-04 | P1 | Map approved variant into existing React TSX/CSS components | Scoped diff, unchanged handlers/API/RBAC/refresh/modal semantics, typecheck/Vite build/targeted tests and Playwright checks, security review and baseline proposal approval where needed |
| CAM-STITCH-05 | P1 | Frontend-only rollout under existing release workflow | Live build identity, retained rollback, read-only production smoke; no backend or worker restart unless separately required and authorized |
| CAM-STITCH-06 | P2 | Expand per route | Separate reviewed diffs and QA evidence for Etsy Spy Picked, Asset Explorer, GatorHats, TikTokShop and AI Operations; public review separate security phase |

## Selected upstream capabilities

Begin with extract-design-md and enhance-prompt for source-based design context; use manage-design-system and generate-design after authentication and export approval. The code-to-design chain depends on extract-static-html, extract-design-md and upload-to-stitch, and may include design-system management. Do not run the upstream extraction/upload chain unmodified on authenticated production. Review required dependencies and checkpoints first. Prefer existing CAM fixture-backed Playwright capture rather than adding Puppeteer to the CAM runtime. React-components can guide integration, not replace the CAM application. Use react-vite-dashboard guidance only where it fits; do not add TanStack Query, Tailwind/shadcn, Web3, React Native or Remotion simply because the upstream examples use them. Defer stitch-loop auto-generation and all broad rewrites until a bounded pilot passes.

## Data and security boundaries

- Use approved, synthetic, non-identifying fixture content. Never send real tenant/customer records, artwork, reviews, private asset URLs, signed URLs, sessions/cookies, auth headers, environment dumps, provider credentials or production HTML/snapshots to Stitch. Review both DOM and embedded media/URLs before export. Explicitly approve destination and payload before external transmission. Do not upload entire repositories.
- Review upstream scripts as untrusted code and generated HTML/JS as untrusted input; do not run installation or generated scripts blindly on the production VPS. Allowlist selected skill scripts/tools and outbound endpoints, limit permissions and requests, pin the upstream commit and record license/attribution obligations. Prefer manual review and bounded per-route diffs.
- Store Stitch credentials in authorized user/agent configuration or environment, not Git, frontend bundle, logs, CAM job payloads or production worker HOME. Do not reuse production Gemini/Codex worker secrets. API key or OAuth setup and service permissions are an explicit prerequisite. No automatic creation of external projects or uploads from a scheduled CAM roadmap run without approval for the specific export. Use a private authorized project; confirm actual sharing controls. Handle timeouts by checking existing results before retrying; record actual costs/quotas, never bypass them.
- For a Codex client, the upstream README documents the following user-level connection example. This is a setup reference only; the roadmap does not install it or modify any global configuration. Limit installation/use to the authorized CAM coding workspace and keep the key outside source control.

```toml
[mcp_servers.stitch]
url = "https://stitch.googleapis.com/mcp"

[mcp_servers.stitch.env_http_headers]
X-Goog-Api-Key = "STITCH_API_KEY"
```

## Pilot and acceptance gates

Use existing UI fixtures and the current repository workflow; no new test database or persistent test environment on the production VPS. Review `AGENTS.md`, security governance, UI_AUTOMATION_WORKFLOW and CAM_MULTI_DEVICE_STANDARD/QA before implementation. Preserve existing data semantics, keyboard and touch behavior, focus/scroll state, error/loading/empty states, authorization and confirmation controls. Compare approved design with current and proposed screens; use `CAM_UI_TASK="CAM Stitch Job Queue pilot" make ui-autofix` after edits. Follow the existing bounded targeted repair then final full UI gate, no automatic baseline rewrite. Additional small phone/landscape viewports when relevant. Report measured build/test, browser, console/network, accessibility and performance evidence; do not claim unsupported device coverage. Explicit baseline proposal/acceptance is unchanged. Use existing production deployment and rollback procedures after passing gates. If Stitch is unavailable or blocked, retain the existing CAM UI workflow and record the blocker; no fallback that bypasses access controls.

## Rollback and status

Revert only the reviewed frontend change and restore the prior verified frontend release if necessary. Disable the design-time integration without affecting CAM runtime, retain approved design artifacts under normal repository governance. No schema migration, new runtime dependency, database mutation, provider-policy change or worker-state change is planned for the pilot. No Stitch API call, install, external export or UI change was performed during this planning step.
