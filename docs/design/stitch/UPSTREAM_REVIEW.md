# Stitch upstream capability review and pin

Date: 2026-12-06. Source-only preparation; not an installation or execution approval. Upstream google-labs-code/stitch-skills at 7a82e1be1659aa5c1f3d99fdb5b4b34f4664e71a, Apache-2.0 LICENSE blob b31ddffd7a087dcdf4d780019f9b6b8c6db7f7b1. Repository tree inspected; no automatic update from main. No skills vendored or scripts executed by this step.

| Capability | Pinned files inspected | Decision |
| --- | --- | --- |
| extract-design-md, source mode | SKILL.md bce30aee446e314a43dbd8393dbfe2120fd57076; references/react-tailwind.md ff64661d4f022886293c4d9478ff7809ef2c2143; references/plain-css.md 6bea95b0e2b89d2696eff497b77d74c3c8838441 | Use source-analysis guidance only; existing CSS authority; no live URL extraction |
| enhance-prompt | SKILL.md 04aec68becde63e5c1ea14a36c2a9ed51cedc056; references/KEYWORDS.md 7bb06ed97c76b847e66658419759fbddb7137184 | Use text guidance only on synthetic prompt |
| extract-live-url.mjs | 7425a3e9845ea7fe8640967459c0f487f15dd9a5 | Excluded from first pilot. Browser/network access and temporary dependency installation require separate review; do not use against authenticated production |
| manage-design-system / generate-design | SKILL.md 70036d056935298a2f8741467f0eb8cbaef86d00 / 44717099a5618132eccff5acfd5e678b9329ab54 | Pending full dependency review and authenticated MCP discovery; outbound writes require exact export approval |
| code-to-design / extract-static-html / upload-to-stitch / react-components / stitch-loop | Deferred | Do not run automated chain or install all skills blindly. Review scripts, required dependency skills and generated artifacts before any use |

The upstream instructions advertise broad tools (Bash/Read/Write/web fetch/MCP) and optional browser extraction. They are reference material, not authorization to execute anything. First pilot uses only source-mode analysis and prompt formatting; no executable files or global installation. Existing CAM local agent permissions, security policies and scope take precedence. If subsequently copying upstream files, retain license, attribution and required notices; record exact hashes and review any modification. Do not override production worker configuration or add runtime dependencies.

## MCP setup gate (pending)

The current connected tool inventory has no Stitch MCP action. This does not establish whether the user's independent coding agent has credentials. Configure the authorized project coding agent using the upstream documented endpoint https://stitch.googleapis.com/mcp and user-managed API key or OAuth. Verify the actual tool namespace/version and authenticated read-only project listing without logging credentials. Set an explicit request/cost cap, scope to an approved private project, and require exact payload/destination approval for external writes. A timeout requires reconciliation before retry. Do not use production credentials, add broad scopes, or bypass a blocked access path.

## Local deliverables

- DESIGN.md: source-derived design context, not rendered or certified.
- JOB_QUEUE_PILOT.md: synthetic prompt, route contract and QA plan.
- This review does not claim complete supply-chain/security approval or successful installation. STITCH-01 remains pending; STITCH-02 draft is prepared, review and font reconciliation remain pending; STITCH-03..06 not run.
