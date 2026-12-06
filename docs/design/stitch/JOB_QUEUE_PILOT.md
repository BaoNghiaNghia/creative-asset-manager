# Stitch pilot: CAM Job Queue — synthetic prompt and acceptance contract

Status: prepared locally, NOT_RUN. No data sent to Stitch. Pilot scope is existing /job-queue (square image generation, jobType image_generate, range 30), not a full worker orchestration dashboard. Do not add RUN/STOP, requeue, provider controls, or cross-module data.

## Export candidate prompt (synthetic only)

Design a compact light, data-table-first operations console screen for square image generation. Use the established CAM design context: white surface, quiet #E8EDF4 borders, blue #265CBD primary accent, #17243A text, #64748B secondary labels, restrained semantic success/warning/error. Use existing neutral type and spacing hierarchy. Show three corresponding viewport variants: desktop 1440x900, tablet 768x1024, phone 390x844. Keep the same features and navigation in each. No marketing visuals, charts, extra controls, or invented provider behavior.

1. Existing page header and navigation. Status rail: All generations, Queued, Running, Completed, Failed.
2. Filters: Search, Provider, Rows (25/50/100), existing refresh action. Search remains a filter of the current loaded page, not an invented global search.
3. Four summary metrics: queued, running, completed, failed. Synthetic counts: 18, 3, 42, 2. These are sample UI labels only.
4. Ten table columns: Job, Source, Generated, Provider, AI model, Status, Attempts, Duration, Updated, Action. Use abstract geometric thumbnail placeholders, never real products/photos or remote image URLs. Example rows below are wholly fictional; do not infer other workflow states.
5. Completed row with both images can open Generation result modal with original and generated panels, dimensions, provider/model, processing time, attempts, completed time, and the existing View original/Open full size/Close actions. Preserve aspect ratios; do not make up action availability.
6. Error and empty states remain distinct; loading skeleton on initial empty data, small updating indicator while existing rows remain visible during refresh. Waiting for quota is distinct from failed. Preserve tab selection and existing modal state on refresh. On phone keep all fields and actions reachable via internal table scroll and a scrollable dialog.

| Job (fictional) | Source/Generated | Provider / model | Status | Attempts | Duration | Action |
| --- | --- | --- | --- | --- | --- | --- |
| sample-square-001 | abstract / abstract | Example provider / Example model A | Completed | 1 / 3 | 12.4 s | View result |
| sample-square-002 | abstract / placeholder | Example provider / Example model A | Running | 1 / 3 | 8.1 s | None |
| sample-square-003 | abstract / placeholder | Example provider / Example model B | Waiting for quota | 1 / 3 | — | None |
| sample-square-004 | abstract / unavailable | Example provider / Example model B | Failed | 3 / 3 | 17.2 s | None |

This prompt is a local draft. Before transmission, review every included text field and image; remove internal provenance, real identifiers, URLs and credentials. No production HTML, screenshot, source repository, or fixtures copied verbatim to the service. Use only an explicitly authorized private project, destination and payload. No automatic upload.

## Internal implementation and QA contract (not part of export)

- Current JobQueuePage.tsx requests image_generate, range 30, provider/status/page/pageSize. Search is client-side on loaded rows; summary updates on unfiltered status/provider. Keep request-version stale response guard and current refresh semantics. Preserve singleton running duration clock, no extra global timer or polling.
- Modal only if completed AND both URLs present; keep existing close button, backdrop and Escape, body overflow restoration, image alt text and existing authorized links. Do not create additional mutation actions or change RBAC, routes, API shape or provider policies.
- Reuse WorkspaceFeedbackState, WorkspaceSkeletonRows, WorkspacePageHeader, WorkspaceNavigation and existing scoped CSS. Existing 10-column table has internal horizontal overflow; ensure narrow layouts keep all data reachable, no body overflow. Do not change visual baseline automatically.
- Existing profile job-queue uses apps/client/scripts/fixtures/job-queue.json and docs/operations/ui-qa-job-queue-plan.json; fixture-backed browser run must be local/approved existing CI with network isolation. No new database or test environment on VPS. Do not send the fixture file to Stitch; use the synthetic prompt above.
- Existing tests JobQueuePage.test.tsx and JobQueuePage.refresh.test.tsx. Required final gates: typecheck, Vite build, relevant tests, existing ui-autofix and visual baseline approval where needed. Browser plan default, row hover, search focus, completed tab, result modal, plus loading/error/empty, stale response, pagination, touch/keyboard, Escape and narrow viewport. Zero unnamed controls and missing alt in existing profile. Report each viewport PASS/FAIL/NOT_RUN. Verify read-only production smoke only after authorized reviewed frontend deployment.
- Performance: no new runtime dependencies, API calls, polling, or media size regression. Record real before/after browser measurements if claiming improvement. Until then design quality and performance are unverified.

## Pilot evidence checklist

- [ ] Source design draft reviewed and intended release font resolved.
- [ ] Selected upstream skill installation and authenticated MCP discovery verified.
- [ ] Exact sanitized prompt/design context and private destination approved.
- [ ] Desktop/tablet/phone variant generated and reviewed.
- [ ] Scoped implementation, tests, build and device QA pass.
- [ ] Existing baseline acceptance/release gate satisfied.
- [ ] Live frontend identity, smoke and rollback verified.
