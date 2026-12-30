from __future__ import annotations

from typing import Any


class McpPromptError(ValueError):
    pass


PROMPT_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "gatorhats-keyword-to-stage2",
        "description": (
            "End-to-end GatorHats workflow: resolve keyword volume & USPTO trademark, "
            "generate Creative Brief, visually inspect Stage 1 artwork inline, and "
            "select/run Products Stage 2 Ecommerce & 13-Colorway outputs."
        ),
        "arguments": [
            {
                "name": "keyword",
                "description": "Target GatorHats keyword phrase (e.g. 'dog mom hat').",
                "required": True,
            },
            {
                "name": "color_key",
                "description": "Primary hat colorway for Stage 2 Ecommerce shots (default: 'natural-black').",
                "required": False,
            },
        ],
    },
    {
        "name": "etsy-spy-winning-hunt",
        "description": (
            "Find high-demand, trademark-clear Eligible Tiktok Spy (Etsy & Amazon) listings, visually "
            "inspect top candidates inline, verify cached USPTO trademarks, and pick "
            "winners across multi-garment bundles (C1717, G180, G185, G500) with TikTok Shop SEO draft generation."
        ),
        "arguments": [
            {
                "name": "marketplace",
                "description": "Optional marketplace filter: 'all' (default), 'etsy', or 'amazon'.",
                "required": False,
            },
            {
                "name": "observed_day",
                "description": "Optional VN observed day bucket YYYY-MM-DD (06:00 Asia/Ho_Chi_Minh) or 'all'.",
                "required": False,
            },
            {
                "name": "group",
                "description": "Optional occasion group filter (e.g. 'christmas', 'halloween', 'other').",
                "required": False,
            },
            {
                "name": "max_picks",
                "description": "Maximum number of winning listings to shortlist or pick (default: '5').",
                "required": False,
            },
        ],
    },
    {
        "name": "visual-design-qa",
        "description": (
            "Multimodal visual QA inspection of a GatorHats item, Etsy Spy listing, "
            "Review Board issue, or Asset Explorer asset using inline WebP vision blocks."
        ),
        "arguments": [
            {
                "name": "workspace",
                "description": "Target CAM workspace: 'gatorhats', 'etsy-spy', 'explorer', or 'review-board'.",
                "required": True,
            },
            {
                "name": "target_id",
                "description": "Entity identifier (keyword text/UUID or job ID, Etsy listing_key, Review Board issue_id, or Explorer asset_id).",
                "required": True,
            },
        ],
    },
    {
        "name": "review-board-triage",
        "description": (
            "Triage open Review Board annotation issues: inspect pinned feedback alongside "
            "inline asset WebP vision, summarize required creative fixes, and resolve completed issues."
        ),
        "arguments": [
            {
                "name": "status",
                "description": "Issue status filter: 'open' (default), 'resolved', or 'all'.",
                "required": False,
            },
            {
                "name": "share_id",
                "description": "Optional public review share_id to scope triage to one client/team board.",
                "required": False,
            },
        ],
    },
    {
        "name": "ai-job-queue-triage",
        "description": (
            "Inspect CAM AI Operations & Processing Job Queue health: diagnose failed or "
            "budget-blocked jobs, group error codes, and safely retry recoverable transient failures."
        ),
        "arguments": [
            {
                "name": "days",
                "description": "Lookback window in days (default: '7').",
                "required": False,
            },
            {
                "name": "job_type",
                "description": "Optional job_type filter (e.g. 'asset_analyze', 'image_generate', 'ai_batch_submit').",
                "required": False,
            },
        ],
    },
)


def list_prompt_definitions() -> list[dict[str, Any]]:
    return [dict(item) for item in PROMPT_DEFINITIONS]


def get_prompt_payload(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    clean_name = (name or "").strip()
    args = dict(arguments or {})

    if clean_name == "gatorhats-keyword-to-stage2":
        keyword = str(args.get("keyword") or "").strip()
        if not keyword:
            raise McpPromptError("Missing required prompt argument 'keyword'.")
        color_key = str(args.get("color_key") or "natural-black").strip() or "natural-black"
        text = (
            f"Run the GatorHats Keyword-to-Stage-2 workflow for keyword '{keyword}' "
            f"(primary hat color: '{color_key}'):\n"
            f"1. Call `cam_gatorhats_get_item(item_type='keyword', item_id={keyword!r}, include_inline_image=True)` "
            f"or `cam_gatorhats_keyword_action(action='resolve_keywords', keywords=[{keyword!r}])` if it does not exist yet.\n"
            "2. Check search volume, CPC, competition, and USPTO trademark risk. Stop and report if a LIVE blocking trademark exists.\n"
            "3. Ensure the keyword is picked (`pick_keyword`) and has a completed Creative Brief (`generate_creative_brief`).\n"
            "4. Inspect existing Stage 1 artwork visually with `include_inline_image=True` (or trigger `create_keyword_image` / `generate_creative_v3_images`).\n"
            "5. Once a clean embroidery-ready Stage 1 version is verified, call `select_stage1_design_for_products_stage2`, "
            f"sync source plans if needed, and summarize readiness for `run_all_ecommerce_jobs` (`color_key={color_key!r}`)."
        )
        return {
            "description": f"GatorHats Stage 0 -> Stage 2 workflow for '{keyword}'",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    if clean_name == "etsy-spy-winning-hunt":
        marketplace = str(args.get("marketplace") or "all").strip().lower() or "all"
        observed_day = str(args.get("observed_day") or "all").strip() or "all"
        group = str(args.get("group") or "").strip()
        max_picks = str(args.get("max_picks") or "5").strip() or "5"
        group_clause = f", group={group!r}" if group else ""
        text = (
            f"Hunt for up to {max_picks} winning Eligible listings in CAM Tiktok Spy "
            f"(marketplace={marketplace!r}, observed_day={observed_day!r}{group_clause}):\n"
            f"1. Call `cam_etsy_spy_query(dataset='listings', marketplace=marketplace, pick_state='eligible', observed_day={observed_day!r}{group_clause}, "
            "sort='demandScore', dir='desc', page_size=25)`.\n"
            "2. Filter out phrases with LIVE trademark conflicts and run `cam_etsy_spy_action(action='lookup_trademark', ...)` "
            "on core slogan phrases when needed.\n"
            "3. For the top candidates, call `cam_etsy_spy_get_listing(listing_key=..., include_inline_image=True)` "
            "to visually verify graphic clarity, garment appeal, and conversion signals (24h bought, views, in-carts).\n"
            f"4. Present a ranked table of the top {max_picks} recommendations with pre-signed preview image links, "
            "and if mutations are enabled and approved, pick the winners via `cam_etsy_spy_action(action='pick_listing', ...)`."
        )
        return {
            "description": "Etsy Spy high-demand winning listing discovery & visual triage",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    if clean_name == "visual-design-qa":
        workspace = str(args.get("workspace") or "").strip().lower()
        target_id = str(args.get("target_id") or "").strip()
        if workspace not in {"gatorhats", "etsy-spy", "explorer", "review-board"}:
            raise McpPromptError(
                "Argument 'workspace' must be 'gatorhats', 'etsy-spy', 'explorer', or 'review-board'."
            )
        if not target_id:
            raise McpPromptError("Missing required prompt argument 'target_id'.")
        if workspace == "gatorhats":
            fetch_step = (
                f"Call `cam_gatorhats_get_item` for `{target_id}` with `include_inline_image=True, max_inline_images=4` "
                "(try `item_type='keyword'` or `item_type='job'` / `item_type='source_plan'` as appropriate)."
            )
        elif workspace == "etsy-spy":
            fetch_step = (
                f"Call `cam_etsy_spy_get_listing(listing_key={target_id!r}, include_inline_image=True, max_inline_images=4)`."
            )
        elif workspace == "review-board":
            fetch_step = (
                f"Call `cam_review_board_query(dataset='issue_detail', issue_id={target_id!r}, include_inline_image=True)`."
            )
        else:
            fetch_step = (
                f"Call `cam_get_asset(asset_id={target_id!r}, include_inline_image=True, max_inline_images=2)`."
            )
        text = (
            f"Perform a thorough Multimodal Visual Design QA in workspace '{workspace}' on `{target_id}`:\n"
            f"1. {fetch_step}\n"
            "2. Inspect the inline WebP image block(s) directly alongside the structured metadata.\n"
            "3. Evaluate: (a) typography legibility & kerning, (b) embroidery/print stitch & stroke thickness viability, "
            "(c) contrast against garment/hat color, (d) visual artifacts or cropping issues, and (e) trademark/brand-safety cues.\n"
            "4. Return a concise Pass / Needs-Revision verdict with actionable fixes and direct pre-signed media links."
        )
        return {
            "description": f"Multimodal visual QA for {workspace} target '{target_id}'",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    if clean_name == "review-board-triage":
        status = str(args.get("status") or "open").strip() or "open"
        share_id = str(args.get("share_id") or "").strip()
        share_clause = f", share_id={share_id!r}" if share_id else ""
        text = (
            f"Triage Review Board issues (`status={status!r}{share_clause}`):\n"
            "1. Call `cam_review_board_query(dataset='stats')` and "
            f"`cam_review_board_query(dataset='issues', status={status!r}{share_clause}, page_size=25)`.\n"
            "2. For priority issues, call `cam_review_board_query(dataset='issue_detail', issue_id=..., include_inline_image=True)` "
            "to inspect the exact pinned `(anchor_x, anchor_y)` comment thread alongside the asset image.\n"
            "3. Group feedback by asset and action owner, and if mutations are enabled and an issue is confirmed fixed, "
            "mark it resolved with `cam_review_board_action(action='resolve_issue', issue_id=...)`."
        )
        return {
            "description": f"Review Board issue triage (status='{status}')",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    if clean_name == "ai-job-queue-triage":
        days = str(args.get("days") or "7").strip() or "7"
        try:
            days_int = max(1, min(365, int(days)))
        except ValueError:
            days_int = 7
        job_type = str(args.get("job_type") or "").strip()
        jt_clause = f", job_type={job_type!r}" if job_type else ""
        text = (
            f"Perform an AI Operations & Processing Job Queue health check ({days_int}-day window{jt_clause}):\n"
            f"1. Call `cam_ai_operations_query(dataset='summary', days={days_int}{jt_clause})` and "
            f"`cam_ai_operations_query(dataset='failures', days={days_int})`.\n"
            "2. Check `cam_ai_operations_query(dataset='configuration')` for paused providers or budget blocks.\n"
            f"3. Inspect recent failed or stuck jobs via `cam_ai_operations_query(dataset='jobs', status='failed', days={days_int}{jt_clause}, page_size=25)`.\n"
            "4. Summarize root causes by error_code, separate transient provider timeouts from permanent input errors, "
            "and preview or execute recovery via `cam_ai_operations_action(action='retry_jobs_by_error', dry_run=True, ...)`."
        )
        return {
            "description": f"AI Operations & Job Queue triage ({days_int}d)",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    raise McpPromptError(f"Unknown MCP prompt '{clean_name}'.")
