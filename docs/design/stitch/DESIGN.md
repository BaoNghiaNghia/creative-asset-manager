# CAM design context for Stitch

Status: local source-derived draft, not exported or visually certified. Design-time input only. No real customer, tenant, artwork, source links, session, production snapshot or credentials. Existing CAM DESIGN.md and CSS are authoritative.

## 1. Visual theme and atmosphere

A compact, data-first operations console. White canvas and quiet neutral surfaces, disciplined borders, blue interaction accents, readable density, and status text that does not rely on color alone. Preserve the familiar application shell, navigation, and controls rather than introducing a dashboard template, marketing hero, decorative gradients, glass, or a new component runtime. Use the smallest scoped visual change.

## 2. Color palette and roles

These are source tokens, not a request to replace them. Prefer the established component role and computed style; where foundation and evo scopes differ, keep that distinction.

| Role | Existing token | Hex |
| --- | --- | --- |
| Main canvas/surface | --cam-evo-page / --cam-evo-surface | #FFFFFF |
| Subtle foundation surface | --cam-color-surface-subtle | #F7F9FC |
| Console text | --cam-evo-ink | #17243A |
| Secondary text | --cam-evo-muted | #64748B |
| Hairline | --cam-evo-hairline | #E8EDF4 |
| Input border | --cam-evo-input-border | #CDD7E4 |
| Primary console action | --cam-evo-brand | #265CBD |
| Action hover | --cam-evo-brand-hover | #1B4A9A |
| Selected/quiet action background | --cam-evo-brand-soft | #EDF3FD |
| Keyboard focus | --cam-evo-focus | #3674D4 |
| Success | --cam-evo-success | #277452 |
| Warning / wait | --cam-evo-warning | #966923 |
| Error | --cam-evo-danger | #AA4444 |
| Foundation text / focus | --cam-color-text / --cam-color-focus | #1F2933 / #315FE9 |

Use semantic colors sparingly and with an explicit label. Waiting for quota is not failed, retrying is not completed, and empty data is not a load error.

## 3. Typography and rhythm

- Existing CAM font family must be retained: candidate source declares Inter Variable then Be Vietnam Pro; main design tokens declare Be Vietnam Pro first. Resolve against the actual intended release and computed component styles before implementation; do not change global fonts as part of this pilot.
- Foundation type scale 10/11/12/13/14/16/20/24px. Use 12–14px readable table/body where feasible, 11–12px labels, 16–24px hierarchy, tabular numerals for counts and durations. Preserve current page header sizing and accessibility. Do not introduce an unreviewed typeface.
- Foundation spacing 4/8/12/16/20/24/32px. Console scope controls 7px radius, cards 10px, dialogs 14px; prefer existing foundation control sizes 32/36/40px and 44px touch. Quiet borders, no regular card shadows, reserve elevation for popovers/modal.
- Follow existing breakpoint ladder: wide desktop >=1600, standard desktop 1280–1599, compact desktop 1025–1279, tablet 681–1024, phone <=680, small phone <=420. Keep local queue rules when necessary. No page-wide overflow.

## 4. Component and interaction contract

Reuse the existing page header and workspace navigation, native buttons and inputs, semantic table, status rail, KPI strip, feedback/skeleton components, and result comparison modal. Status uses text and optional dot. Thumbnails preserve aspect ratio and lazy loading; source/output are distinct. Focus must be visible and touch targets reachable. The responsive design must not hide actions or lose data.

## 5. Layout principles

Desktop: one existing navigation shell, compact header/status rail/filter controls/KPIs, table with sticky header where supported, footer pagination. Table internal scrolling is permitted. Tablet: wrap filters, keep columns reachable within internal scroll; preserve modal and controls. Phone: swipeable KPI/status rail, stacked controls, internal table scroll, scrollable comparison dialog within viewport and safe areas. Keep long labels, loading/empty/error and selection states robust. Respect reduced motion.

## 6. Stitch generation guidance

Use this local draft as a visual reference only after approval of the exact export. Use synthetic examples, no screenshots of authenticated production. Ask for incremental variants of the same screen, not a rewritten product. Output layout and component suggestions with explicit states; no invented data, actions, routes, or external assets. Do not add worker controls or reinterpret business state. Review results as untrusted design input; implement only reviewed TSX/CSS diffs, preserving existing tokens and handlers.

## Internal provenance (do not include in outbound prompt unless explicitly approved)

Source inspection: CAM candidate 4ac82e339fae30789be851d5207980afec1d4e43 and main 4f2259c407a6bb77e27ae0883a448391ebfbef3d. DESIGN.md (178468c0), ui-foundation.css (d413dd10), JobQueuePage.tsx (27ca572f), ui-qa-profiles.mjs (fc9a8ad5), and UI plan (75dc80cd) match between inspected trees. cam-evo-tokens.css differs (candidate c09a768a, main 35c5e092) in font ordering; use the correct release. Browser evidence NOT_RUN. This derivative does not overwrite apps/client/DESIGN.md.
