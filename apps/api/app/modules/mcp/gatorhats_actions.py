from __future__ import annotations

import base64
import binascii
import io
from typing import Any
import uuid

from fastapi import BackgroundTasks, HTTPException, UploadFile
from pydantic import ValidationError
from sqlalchemy import desc, select
from starlette.datastructures import Headers

from app.modules.asset_details.router import bounded
from app.modules.auth_persistence.model import AuthAuditEventModel
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.etsy_spy_tools import sanitize_mcp_payload
from app.modules.mcp.gatorhats_tools import (
    _as_dict,
    _is_gatorhats_campaign,
    _translate_http_exc,
    require_gatorhats_access,
    resolve_gatorhats_keyword,
)
from app.modules.mcp.mutation_gate import (
    McpMutationGateError,
    execute_mutation_gate_async,
)
from app.modules.realistic_review_ugc import (
    cap_stack_router,
    creative_brief_router,
    hat_stock_router,
    products_video_stage,
    research_router,
    router as rrugc_router,
    schema as rrugc_schema,
    typography_dna_review,
    typography_router,
)
from app.modules.realistic_review_ugc.colorways import PRODUCTS_STAGE1_SELECTED_ROOT
from app.modules.realistic_review_ugc.model import (
    RrugcCandidateModel,
    RrugcColorwayJobModel,
    RrugcEcommerceJobModel,
    RrugcFrontPlacementSettingModel,
    RrugcKeywordCreativeBriefModel,
    RrugcKeywordImageJobModel,
    RrugcReferenceSetModel,
    RrugcReviewTaskModel,
    RrugcScoutAgentModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
    RrugcSupervisorResultModel,
    RrugcThreeQuarterPlacementSettingModel,
)
from app.modules.realistic_review_ugc.repository import RrugcRepository
from app.modules.realistic_review_ugc.stage2 import TIKTOKSHOP_APPAREL_SKILL
from app.modules.realistic_review_ugc.workspace import source_root_sql_clause
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.video_generation import router as vgen_router
from app.modules.video_generation.model import (
    VideoGenerationReferenceModel,
    VideoGenerationRunModel,
)

MAX_MCP_UPLOAD_BYTES = 15 * 1024 * 1024

GATORHATS_ACTION_ANNOTATIONS: dict[str, Any] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

KEYWORD_ACTIONS = (
    "resolve_keywords",
    "pick_keyword",
    "set_keyword_scout_feedback",
    "set_keyword_source_image",
    "import_research_signals",
    "review_research_signal",
    "apply_research_to_stage0",
    "auto_approve_research",
    "set_research_auto_discover_paused",
    "generate_creative_brief",
    "backfill_creative_briefs",
    "generate_creative_v3_images",
    "regenerate_creative_v3_images",
    "retry_creative_v3_images",
    "create_keyword_image",
    "create_manual_keyword_image",
    "queue_keyword_images_batch",
    "regenerate_keyword_image",
    "retry_keyword_image",
    "resume_keyword_image_upload",
    "publish_available_keyword_images",
    "select_stage1_design_for_products_stage2",
    "save_stage1_design_feedback",
    "set_stage1_front_design_size",
    "preview_typography_style",
    "preview_typography_batch_selection",
    "save_reviewed_typography_batch",
    "handoff_typography_v2_to_stage2",
)

PRODUCTS_ACTIONS = (
    "create_product",
    "update_product",
    "import_product_urls",
    "update_product_variant",
    "archive_product",
    "upload_product_reference",
    "archive_product_reference",
    "save_front_placement",
    "save_three_quarter_placement",
    "preview_hat_stock_zip",
    "apply_hat_stock_zip",
    "sync_source_plans",
    "run_ecommerce_job",
    "run_scene_job",
    "run_all_ecommerce_jobs",
    "retry_ecommerce_job",
    "retry_ecommerce_inpaint",
    "regenerate_ecommerce_job",
    "start_ugc_scout",
    "queue_colorway_batch",
    "regenerate_colorway_job",
    "retry_colorway_job",
    "create_products_stage3_video",
    "cancel_products_stage3_video",
)

REVIEWS_AND_OPS_ACTIONS = (
    "create_campaign",
    "update_campaign",
    "archive_campaign",
    "configure_campaign_scout_automation",
    "bind_campaign_product",
    "analyze_campaign_product_visual_context",
    "update_campaign_lifecycle_policy",
    "analyze_candidate",
    "import_candidate",
    "mark_candidate_ai_feedback",
    "mark_candidate_reference_feedback",
    "mark_candidate_context_feedback",
    "promote_candidate_reference_asset",
    "create_stage4_job",
    "cancel_stage4_jobs",
    "regenerate_stage4_job",
    "retry_stage4_job",
    "set_stage4_queue_paused",
    "analyze_stage5_review_groups",
    "hide_stage5_review",
    "prepare_generation_attempt",
    "execute_generation_attempt",
    "prepare_supervisor_correction",
    "approve_review_task",
    "reject_review_task",
    "reconcile_review_tasks",
    "export_generation_attempt",
    "export_campaign_outputs",
    "create_delivery_destination",
    "archive_delivery_destination",
    "deliver_campaign",
    "reconcile_delivery_lifecycle",
    "run_delivery_maintenance",
    "set_cap_stack_enabled",
    "set_cap_stack_feedback",
    "retry_cap_stack_vision",
    "upload_reference_asset",
    "create_reference_set",
    "create_reference_set_from_skill",
    "add_reference_set_item",
    "remove_reference_set_item",
    "set_campaign_reference_seed",
    "clear_campaign_reference_seed",
    "upload_typography_reference",
    "patch_typography_reference",
    "archive_typography_reference",
    "vote_typography_reference",
    "reconcile_typography_feedback",
    "analyze_typography_reference",
    "analyze_and_run_typography_reference",
    "review_typography_dna",
    "add_typography_pilot_shortlist",
    "remove_typography_pilot_shortlist",
    "create_scout_agent",
    "reset_scout_agent_pairing",
    "archive_scout_agent",
    "sync_stage2_skill",
    "sync_stage2_skill_registry",
    "update_stage2_skill_note",
    "set_stage2_skill_enabled",
    "set_stage2_skill_default_version",
    "update_stage_skill_default",
    "restore_stage1_skill",
    "remove_stage2_skill_version",
    "remove_stage2_skill",
    "upload_stage2_skill",
    "upload_stage1_local_skill",
    "create_stage2_skill_version",
    "update_codex_account",
)

GATORHATS_ACTION_TOOL_NAMES = frozenset(
    {
        "cam_gatorhats_keyword_action",
        "cam_gatorhats_products_action",
        "cam_gatorhats_reviews_and_ops_action",
    }
)


def gatorhats_action_tool_definitions() -> list[dict[str, Any]]:
    common_gate_props: dict[str, Any] = {
        "idempotency_key": {
            "type": "string",
            "maxLength": 255,
            "description": (
                "Optional idempotency key (<= 255 chars). Reusing the same key with the same "
                "arguments replays the prior result without duplicating side effects."
            ),
        },
        "dry_run": {
            "type": "boolean",
            "default": False,
            "description": "When true, validates ownership/permissions and returns a non-mutating preview.",
        },
        "confirmed": {
            "type": "boolean",
            "default": True,
            "description": "Set false to request a confirmation preview before mutating.",
        },
    }
    return [
        {
            "name": "cam_gatorhats_keyword_action",
            "description": (
                "Execute any GatorHats Stage 0 Keyword, Research Inbox, Creative Brief / Creative V3, "
                "Stage 1 Keyword Artwork, or Typography V2 Style Lab & Stage 2 handoff UI operation. "
                "Every keyword action accepts either 'keyword_id' (UUID) OR exact 'keyword' text "
                "(e.g. 'dog mom hat'). Requires an MCP key with allow_mutations=true and "
                "realistic_review_ugc.run (plus typography_generate.run for Typography V2 batch/handoff)."
            ),
            "annotations": GATORHATS_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(KEYWORD_ACTIONS),
                        "description": "Which GatorHats keyword/research/brief/Stage 1/Typography V2 operation to run.",
                    },
                    "keyword_id": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Stage 0 keyword UUID or exact keyword text.",
                    },
                    "keyword": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Keyword text (for resolve_keywords, create_manual_keyword_image, review_research_signal, or resolving an existing Stage 0 keyword).",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 200},
                        "maxItems": 50,
                        "description": "1–50 keywords to resolve Google Ads search volume/CPC/competition + USPTO trademark.",
                    },
                    "force": {"type": "boolean", "default": False},
                    "picked": {"type": "boolean", "default": True},
                    "feedback_action": {
                        "type": "string",
                        "enum": ["suggested", "blocked", "neutral"],
                        "description": "Scout directive for set_keyword_scout_feedback.",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["keyword", "pin", "both"],
                        "default": "both",
                    },
                    "listing_url": {"type": "string", "maxLength": 1000},
                    "image_url": {"type": "string", "maxLength": 1000},
                    "source_image_url": {"type": "string", "maxLength": 1000},
                    "source_pin_url": {"type": "string", "maxLength": 1000},
                    "replace": {"type": "boolean", "default": False},
                    "signals": {
                        "type": "array",
                        "maxItems": 100,
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {
                                    "type": "string",
                                    "enum": [
                                        "rss",
                                        "github",
                                        "youtube",
                                        "web",
                                        "pinterest",
                                        "etsy",
                                        "amazon",
                                    ],
                                },
                                "channel": {"type": "string"},
                                "title": {"type": "string"},
                                "url": {"type": "string"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["source", "channel", "title", "url"],
                            "additionalProperties": False,
                        },
                    },
                    "signal_id": {"type": "string", "maxLength": 64},
                    "decision": {
                        "type": "string",
                        "maxLength": 32,
                        "description": "Decision value ('approved'|'rejected' for research signal, or 'picked'|'rejected'|'neutral' for Stage 1 design feedback).",
                    },
                    "reason": {"type": "string", "maxLength": 200},
                    "paused": {"type": "boolean"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    "offset": {"type": "integer", "minimum": 0, "maximum": 10000},
                    "retry_failed": {"type": "boolean", "default": False},
                    "expected_brief_updated_at": {"type": "string", "maxLength": 80},
                    "expected_processing_job_id": {"type": "string", "maxLength": 80},
                    "design_style": {"type": "string", "maxLength": 40, "default": "auto"},
                    "image_engine": {"type": "string", "maxLength": 40, "default": "codex_cli"},
                    "skill_source": {"type": "string", "enum": ["local", "openai"]},
                    "skill_id": {"type": "string", "maxLength": 120},
                    "skill_name": {"type": "string", "maxLength": 120},
                    "skill_version": {"type": "string", "maxLength": 40},
                    "prompt": {"type": "string", "maxLength": 4000},
                    "confirm_replace_outputs": {"type": "boolean", "default": False},
                    "job_id": {"type": "string", "maxLength": 64},
                    "version": {"type": "integer", "minimum": 1, "maximum": 999},
                    "selected": {"type": "boolean", "default": True},
                    "front_design_size": {"type": "integer", "minimum": 20, "maximum": 250},
                    "reference_id": {"type": "string", "maxLength": 64},
                    "batch_id": {"type": "string", "maxLength": 64},
                    "count": {"type": "integer", "minimum": 1, "maximum": 9},
                    "selected_slots": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 0, "maximum": 20},
                        "maxItems": 12,
                    },
                    **common_gate_props,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_gatorhats_products_action",
            "description": (
                "Execute any GatorHats Products UI operation: Product Registry CRUD & URL import, "
                "product variants & reference photos, front / three-quarter embroidery placement "
                "blueprints, Hat Stock ZIP preview/apply, GatorHats Source Plan sync, Stage 2 "
                "Ecommerce 4-shot / Scene / Run-All / UGC Scout jobs, 13-Colorway batch/retry/"
                "regenerate jobs, and Products Stage 3 Seedance videos. Strictly isolated to "
                "GatorHats (never TikTokShop)."
            ),
            "annotations": GATORHATS_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(PRODUCTS_ACTIONS),
                        "description": "Which GatorHats Products / Stage 2 / Colorways / Stage 3 Video operation to run.",
                    },
                    "product_id": {"type": "string", "maxLength": 64},
                    "variant_id": {"type": "string", "maxLength": 64},
                    "reference_id": {"type": "string", "maxLength": 64},
                    "sku": {"type": "string", "maxLength": 120},
                    "name": {"type": "string", "maxLength": 240},
                    "product_type": {"type": "string", "maxLength": 60, "default": "hat"},
                    "color": {"type": "string", "maxLength": 80},
                    "material": {"type": "string", "maxLength": 120},
                    "crown_profile": {"type": "string", "maxLength": 80},
                    "crown_height_mm": {"type": "number"},
                    "brim_style": {"type": "string", "maxLength": 80},
                    "brim_length_mm": {"type": "number"},
                    "circumference_mm": {"type": "number"},
                    "logo_position": {"type": "string", "maxLength": 80},
                    "fit_notes": {"type": "string", "maxLength": 1000},
                    "urls": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 1000},
                        "maxItems": 25,
                    },
                    "import_primary_image": {"type": "boolean", "default": True},
                    "enabled": {"type": "boolean"},
                    "view_type": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Product reference view_type (e.g. 'front', 'back', 'left', 'right', 'three_quarter', 'detail').",
                    },
                    "file_base64": {
                        "type": "string",
                        "description": "Base64-encoded image or ZIP payload for upload_product_reference / hat stock ZIP.",
                    },
                    "file_url": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "Public HTTPS URL or CAM /api/... media URL to upload (alternative to file_base64 or asset_id).",
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Existing tenant CAM asset_id to upload (alternative to file_base64 or file_url).",
                    },
                    "filename": {"type": "string", "maxLength": 200},
                    "content_type": {"type": "string", "maxLength": 100},
                    "preview_sha256": {"type": "string", "maxLength": 80},
                    "left": {"type": "number"},
                    "top": {"type": "number"},
                    "width": {"type": "number"},
                    "height": {"type": "number"},
                    "upper_line": {"type": "number"},
                    "lower_line": {"type": "number"},
                    "corners": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 2,
                            "maxItems": 2,
                        },
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "expected_revision": {"type": "integer", "minimum": 0},
                    "colorway_sources": {"type": "boolean", "default": False},
                    "metadata_only": {"type": "boolean", "default": False},
                    "source_plan_id": {"type": "string", "maxLength": 64},
                    "source_plan_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 100,
                    },
                    "workflow": {
                        "type": "string",
                        "enum": ["products", "reviews"],
                        "default": "products",
                    },
                    "stage": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Ecommerce stage key (e.g. 'prod_s2_ec1'..'prod_s2_ec4').",
                    },
                    "slot": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Scene slot key (e.g. 'prod_s2_mh' or 'prod_s2_ugc').",
                    },
                    "color_key": {
                        "type": "string",
                        "maxLength": 80,
                        "default": "natural-black",
                    },
                    "skill_source": {"type": "string", "enum": ["local", "openai"]},
                    "skill_id": {"type": "string", "maxLength": 120},
                    "skill_name": {"type": "string", "maxLength": 120},
                    "skill_version": {"type": "string", "maxLength": 40},
                    "job_id": {"type": "string", "maxLength": 64},
                    "colorway_job_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 16,
                    },
                    "prompt": {"type": "string", "maxLength": 4000},
                    "aspect_ratio": {
                        "type": "string",
                        "enum": ["16:9", "9:16", "1:1", "4:3", "3:4"],
                        "default": "9:16",
                    },
                    "duration_seconds": {
                        "type": "integer",
                        "enum": [10, 15, 30],
                        "default": 10,
                    },
                    "client_request_id": {"type": "string", "maxLength": 120},
                    "generation_id": {"type": "string", "maxLength": 64},
                    **common_gate_props,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_gatorhats_reviews_and_ops_action",
            "description": (
                "Execute any GatorHats Reviews & Workspace Operations UI action: Scout & UGC "
                "campaigns, Pinterest candidates & feedback/import, Stage 4 UGC jobs & queue pause, "
                "Stage 5 photo analysis & hide Loox review, generation attempts, supervisor "
                "corrections, review task approve/reject, exports & Google Drive deliveries, "
                "Cap Stack settings/feedback/vision retry, Reference Assets/Sets/Seeds, Typography V2 "
                "reference library & DNA review & pilot shortlist, GatorHats Scout Agent pairing, "
                " and workflow Skill registry management. Strictly isolated to GatorHats."
            ),
            "annotations": GATORHATS_ACTION_ANNOTATIONS,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(REVIEWS_AND_OPS_ACTIONS),
                        "description": "Which GatorHats Reviews, Libraries, Typography, Scout Agent, or Skill operation to run.",
                    },
                    "campaign_id": {"type": "string", "maxLength": 64},
                    "candidate_id": {"type": "string", "maxLength": 64},
                    "selected_candidate_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 50,
                    },
                    "source_plan_id": {"type": "string", "maxLength": 64},
                    "job_id": {"type": "string", "maxLength": 64},
                    "job_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 250,
                    },
                    "stage2_job_id": {"type": "string", "maxLength": 64},
                    "attempt_id": {"type": "string", "maxLength": 64},
                    "result_id": {"type": "string", "maxLength": 64},
                    "task_id": {"type": "string", "maxLength": 64},
                    "destination_id": {"type": "string", "maxLength": 64},
                    "image_id": {"type": "string", "maxLength": 64},
                    "reference_asset_id": {"type": "string", "maxLength": 64},
                    "reference_set_id": {"type": "string", "maxLength": 64},
                    "item_id": {"type": "string", "maxLength": 64},
                    "reference_id": {"type": "string", "maxLength": 64},
                    "dna_id": {"type": "string", "maxLength": 64},
                    "agent_id": {"type": "string", "maxLength": 64},
                    "registry_id": {"type": "string", "maxLength": 80},
                    "skill_id": {"type": "string", "maxLength": 120},
                    "skill_name": {"type": "string", "maxLength": 120},
                    "skill_source": {"type": "string", "enum": ["local", "openai"]},
                    "skill_version": {"type": "string", "maxLength": 40},
                    "version": {"type": "string", "maxLength": 40},
                    "stage": {"type": "string", "maxLength": 60},
                    "account_id": {"type": "string", "maxLength": 80},
                    "product_id": {"type": "string", "maxLength": 64},
                    "variant_ids": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 50,
                    },
                    "keyword_id": {"type": "string", "maxLength": 200},
                    "name": {"type": "string", "maxLength": 240},
                    "display_name": {"type": "string", "maxLength": 120},
                    "description": {"type": "string", "maxLength": 1000},
                    "query": {"type": "string", "maxLength": 300},
                    "search_queries": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 300},
                        "maxItems": 25,
                    },
                    "discovery_mode": {
                        "type": "string",
                        "enum": ["keyword", "product_context"],
                    },
                    "product_context": {"type": "object"},
                    "target_count": {"type": "integer", "minimum": 1, "maximum": 5000},
                    "max_scroll_batches": {"type": "integer", "minimum": 1, "maximum": 100},
                    "auto_import": {"type": "boolean"},
                    "auto_scout": {"type": "boolean"},
                    "scan_interval_seconds": {"type": "integer", "minimum": 30, "maximum": 86400},
                    "min_head_ratio": {"type": "number"},
                    "max_head_ratio": {"type": "number"},
                    "min_smile_score": {"type": "number"},
                    "max_head_occlusion": {"type": "number"},
                    "max_ai_risk_score": {"type": "number"},
                    "min_quality_score": {"type": "number"},
                    "min_ugc_score": {"type": "number"},
                    "min_product_fit_score": {"type": "number"},
                    "require_head_visible": {"type": "boolean"},
                    "reject_headwear": {"type": "boolean"},
                    "auto_complete_on_delivery": {"type": "boolean"},
                    "completion_destination_id": {"type": "string", "maxLength": 64},
                    "label": {"type": "string", "maxLength": 40},
                    "decision": {"type": "string", "maxLength": 40},
                    "reason_code": {"type": "string", "maxLength": 60},
                    "override": {"type": "object"},
                    "note": {"type": "string", "maxLength": 2000},
                    "notes": {"type": "string", "maxLength": 2000},
                    "review_note": {"type": "string", "maxLength": 2000},
                    "profile_key": {"type": "string", "maxLength": 80},
                    "role": {"type": "string", "maxLength": 60},
                    "position": {"type": "integer", "minimum": 0, "maximum": 100},
                    "items": {
                        "type": "array",
                        "items": {"type": "object"},
                        "maxItems": 25,
                    },
                    "prompt": {"type": "string", "maxLength": 4000},
                    "paused": {"type": "boolean"},
                    "enabled": {"type": "boolean"},
                    "folder_id": {"type": "string", "maxLength": 120},
                    "force": {"type": "boolean", "default": False},
                    "generation_variant": {"type": "integer", "minimum": 1, "maximum": 10},
                    "worker_skill_version": {"type": "string", "maxLength": 40},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                    "target_ref": {"type": "string", "maxLength": 255},
                    "retention_days": {"type": "integer", "minimum": 1, "maximum": 3650},
                    "caps_count": {"type": "integer", "minimum": 0, "maximum": 50},
                    "reference_type": {"type": "string", "maxLength": 40},
                    "rights": {
                        "type": "string",
                        "enum": [
                            "owned",
                            "licensed",
                            "permitted_reference",
                            "unknown",
                            "blocked",
                        ],
                    },
                    "privacy": {"type": "string", "enum": ["private", "workspace"]},
                    "scope": {
                        "type": "string",
                        "enum": ["workspace", "campaign", "keyword", "skill"],
                    },
                    "editorial_status": {
                        "type": "string",
                        "enum": ["candidate", "approved", "rejected", "archived"],
                    },
                    "preference": {
                        "type": "string",
                        "enum": ["positive", "negative", "neutral"],
                    },
                    "priority": {"type": "integer", "minimum": 0, "maximum": 100},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 64},
                        "maxItems": 30,
                    },
                    "reference_roles": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["layout", "font_mood", "overlap"],
                        },
                        "maxItems": 3,
                    },
                    "source_attribution": {"type": "string", "maxLength": 400},
                    "rights_review_confirmed": {"type": "boolean", "default": False},
                    "replace_existing": {"type": "boolean", "default": False},
                    "make_default": {"type": "boolean", "default": False},
                    "max_concurrent": {"type": "integer", "minimum": 1, "maximum": 32},
                    "stages": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 60},
                        "maxItems": 20,
                    },
                    "file_base64": {"type": "string"},
                    "file_url": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "Public HTTPS URL or CAM /api/... media URL to upload (alternative to file_base64 or asset_id).",
                    },
                    "asset_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Existing tenant CAM asset_id to upload (alternative to file_base64 or file_url).",
                    },
                    "filename": {"type": "string", "maxLength": 200},
                    "content_type": {"type": "string", "maxLength": 100},
                    **common_gate_props,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    ]


def _req_str(arguments: dict[str, Any], key: str) -> str:
    from app.modules.mcp.tools import McpToolExecutionError

    val = str(arguments.get(key) or "").strip()
    if not val:
        raise McpToolExecutionError("invalid_arguments", f"'{key}' is required for this action.")
    return val


def _opt_str(arguments: dict[str, Any], key: str) -> str | None:
    raw = arguments.get(key)
    if raw is None:
        return None
    s = str(raw).strip()
    return s if s else None


def _decode_upload_file(
    arguments: dict[str, Any],
    *,
    default_filename: str,
    default_content_type: str,
) -> UploadFile:
    from app.modules.mcp.tools import McpToolExecutionError

    raw_b64 = str(arguments.get("file_base64") or "").strip()
    if not raw_b64:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'file_base64' is required for file upload actions.",
        )
    content_type = _opt_str(arguments, "content_type") or default_content_type
    if raw_b64.startswith("data:") and "," in raw_b64:
        header, raw_b64 = raw_b64.split(",", 1)
        mime_part = header[5:].split(";", 1)[0].strip()
        if mime_part:
            content_type = mime_part
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Invalid base64 encoding in 'file_base64'.",
        ) from exc
    if not decoded:
        raise McpToolExecutionError("invalid_arguments", "Decoded upload payload is empty.")
    if len(decoded) > MAX_MCP_UPLOAD_BYTES:
        raise McpToolExecutionError(
            "payload_too_large",
            f"Decoded upload exceeds {MAX_MCP_UPLOAD_BYTES} bytes.",
        )
    filename = _opt_str(arguments, "filename") or default_filename
    return UploadFile(
        filename=filename,
        file=io.BytesIO(decoded),
        headers=Headers({"content-type": content_type}),
    )


async def _resolve_upload_file(
    arguments: dict[str, Any],
    *,
    session,
    context: McpAuthContext,
    request: Any = None,
    default_filename: str,
    default_content_type: str,
) -> UploadFile:
    from app.modules.mcp.inline_images import resolve_mcp_upload_file

    return await resolve_mcp_upload_file(
        arguments,
        session=session,
        context=context,
        request=request,
        default_filename=default_filename,
        default_content_type=default_content_type,
        max_bytes=MAX_MCP_UPLOAD_BYTES,
    )


async def _drain_background_tasks(bg: BackgroundTasks) -> None:
    for task in bg.tasks:
        await task()


def _require_gatorhats_source_plan(session, tenant: str, source_plan_id: str) -> RrugcSourcePlanModel:
    from app.modules.mcp.tools import McpToolExecutionError

    plan = session.scalar(
        select(RrugcSourcePlanModel).where(
            RrugcSourcePlanModel.tenant_id == tenant,
            RrugcSourcePlanModel.id == source_plan_id,
            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
        )
    )
    if plan is None:
        raise McpToolExecutionError(
            "item_not_found",
            f"GatorHats source plan '{source_plan_id}' not found.",
        )
    return plan


def _require_gatorhats_campaign(session, tenant: str, campaign_id: str):
    from app.modules.mcp.tools import McpToolExecutionError

    repo = RrugcRepository(session)
    camp = repo.get_campaign(tenant, campaign_id)
    if camp is None or not _is_gatorhats_campaign(session, tenant, campaign_id):
        raise McpToolExecutionError(
            "item_not_found",
            f"GatorHats campaign '{campaign_id}' not found.",
        )
    return camp


def _resolve_action_permissions(tool_name: str, action: str) -> tuple[str, tuple[str, ...]]:
    if tool_name == "cam_gatorhats_keyword_action":
        if action == "preview_typography_style":
            return "typography_reference.read", ("realistic_review_ugc.read",)
        if action == "preview_typography_batch_selection":
            return "typography_generate.run", ("typography_reference.read",)
        if action in {"save_reviewed_typography_batch", "handoff_typography_v2_to_stage2"}:
            return "typography_generate.run", ("realistic_review_ugc.run", "typography_reference.read")
        return "realistic_review_ugc.run", ()

    if tool_name == "cam_gatorhats_products_action":
        if action in {"preview_hat_stock_zip", "apply_hat_stock_zip"}:
            return "realistic_review_ugc.configure", ()
        if action in {"create_products_stage3_video", "cancel_products_stage3_video"}:
            return "assets.generate", ()
        return "realistic_review_ugc.run", ()

    # cam_gatorhats_reviews_and_ops_action
    if action == "upload_typography_reference":
        return "typography_reference.upload", ("typography_reference.read",)
    if action in {
        "patch_typography_reference",
        "archive_typography_reference",
        "vote_typography_reference",
        "reconcile_typography_feedback",
        "analyze_typography_reference",
        "analyze_and_run_typography_reference",
        "review_typography_dna",
        "add_typography_pilot_shortlist",
        "remove_typography_pilot_shortlist",
    }:
        return "typography_reference.manage", ("typography_reference.read",)
    if action in {
        "sync_stage2_skill",
        "sync_stage2_skill_registry",
        "update_stage2_skill_note",
        "set_stage2_skill_enabled",
        "set_stage2_skill_default_version",
        "update_stage_skill_default",
        "restore_stage1_skill",
        "remove_stage2_skill_version",
        "remove_stage2_skill",
        "upload_stage2_skill",
        "upload_stage1_local_skill",
        "create_stage2_skill_version",
        "update_codex_account",
    }:
        return "realistic_review_ugc.configure", ()
    return "realistic_review_ugc.run", ()


def _serialize_action_result(
    action: str,
    raw: Any,
    *,
    one_time_pairing_key: str | None = None,
) -> dict[str, Any]:
    sanitized = sanitize_mcp_payload(raw)
    body: dict[str, Any]
    if isinstance(sanitized, dict):
        body = {"action": action, "workspace": "gatorhats", **sanitized}
    else:
        body = {"action": action, "workspace": "gatorhats", "data": sanitized}
    if one_time_pairing_key:
        body["one_time_pairing_key"] = one_time_pairing_key
    return bounded(body)


async def execute_gatorhats_action(
    *,
    name: str,
    arguments: dict[str, Any],
    context: McpAuthContext,
    request: Any = None,
) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    require_gatorhats_access(context.principal)
    action = str(arguments.get("action") or "").strip()
    valid_actions = (
        KEYWORD_ACTIONS
        if name == "cam_gatorhats_keyword_action"
        else PRODUCTS_ACTIONS
        if name == "cam_gatorhats_products_action"
        else REVIEWS_AND_OPS_ACTIONS
    )
    if action not in valid_actions:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported action '{action}' for tool '{name}'.",
        )

    primary_perm, extra_perms = _resolve_action_permissions(name, action)
    raw_idem = str(arguments.get("idempotency_key") or "").strip()
    idem_key = raw_idem if raw_idem else f"auto:{uuid.uuid4()}"
    dry_run = bool(arguments.get("dry_run", False))
    confirmed = False if dry_run else bool(arguments.get("confirmed", True))
    canonical_payload = {
        k: v
        for k, v in arguments.items()
        if k not in {"idempotency_key", "dry_run", "confirmed"}
    }
    principal = context.principal
    tenant = principal.active_tenant_id

    try:
        with mcp_tools.SessionLocal() as session:

            def _preview() -> dict[str, Any]:
                return {
                    "tool": name,
                    "action": action,
                    "workspace": "gatorhats",
                    "tenant_id": tenant,
                    "required_permission": primary_perm,
                    "extra_permissions": list(extra_perms),
                    "arguments_summary": sanitize_mcp_payload(
                        {
                            k: (f"<base64:{len(str(v))}_chars>" if k == "file_base64" else v)
                            for k, v in canonical_payload.items()
                        }
                    ),
                }

            async def _commit() -> dict[str, Any]:
                if name == "cam_gatorhats_keyword_action":
                    return await _run_keyword_action(session, tenant, principal, action, arguments)
                if name == "cam_gatorhats_products_action":
                    return await _run_products_action(
                        session,
                        tenant,
                        principal,
                        action,
                        arguments,
                        idem_key=idem_key,
                        context=context,
                        request=request,
                    )
                return await _run_reviews_and_ops_action(
                    session,
                    tenant,
                    principal,
                    action,
                    arguments,
                    context=context,
                    request=request,
                )

            gated = await execute_mutation_gate_async(
                session,
                context=context,
                tool_name=name,
                required_permission=primary_perm,
                extra_permissions=extra_perms,
                idempotency_key=idem_key,
                confirmed=confirmed,
                payload=canonical_payload,
                preview_fn=_preview,
                commit_fn=_commit,
            )
            if gated.get("status") == "committed" and not gated.get("idempotent_replay"):
                session.add(
                    AuthAuditEventModel(
                        tenant_id=tenant,
                        actor_id=context.user_id,
                        action="mcp_gatorhats_mutation",
                        detail_json={
                            "credential_id": context.credential_id,
                            "tool": name,
                            "gatorhats_action": action,
                            "idempotency_key": idem_key[:120],
                        },
                    )
                )
            session.commit()
            return bounded(gated)
    except McpToolExecutionError:
        raise
    except McpMutationGateError as exc:
        raise McpToolExecutionError(exc.code, exc.message) from exc
    except ValidationError as exc:
        safe_locs = [".".join(str(part) for part in err.get("loc", ())) for err in exc.errors()[:5]]
        raise McpToolExecutionError(
            "invalid_arguments",
            "Invalid GatorHats action arguments: " + (", ".join(safe_locs) or "validation_failed"),
        ) from exc
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc


def _resolve_kw_arg(session, tenant: str, arguments: dict[str, Any]):
    kw_ref = _opt_str(arguments, "keyword_id") or _opt_str(arguments, "keyword")
    return resolve_gatorhats_keyword(session, tenant, kw_ref or "")


def _resolve_brief_updated_at(
    session,
    tenant: str,
    keyword_id: str,
    explicit: str | None,
) -> str:
    from app.modules.mcp.tools import McpToolExecutionError

    if explicit:
        return explicit
    brief = session.scalar(
        select(RrugcKeywordCreativeBriefModel).where(
            RrugcKeywordCreativeBriefModel.tenant_id == tenant,
            RrugcKeywordCreativeBriefModel.keyword_id == keyword_id,
        )
    )
    if brief is None or brief.updated_at is None:
        raise McpToolExecutionError(
            "creative_brief_required",
            "Generate a Creative Brief for this keyword first (or supply 'expected_brief_updated_at').",
        )
    return brief.updated_at.isoformat()


async def _run_keyword_action(
    session,
    tenant: str,
    principal,
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    if action == "resolve_keywords":
        kws = [str(x).strip() for x in (arguments.get("keywords") or []) if str(x).strip()]
        if not kws and _opt_str(arguments, "keyword"):
            kws = [_req_str(arguments, "keyword")]
        if not kws:
            raise McpToolExecutionError(
                "invalid_arguments",
                "Provide 'keywords' (list of 1–50 keywords) or 'keyword'.",
            )
        req = rrugc_schema.KeywordVolumeResolveRequest(
            keywords=kws,
            force=bool(arguments.get("force", False)),
            source_image_url=_opt_str(arguments, "source_image_url"),
            source_pin_url=_opt_str(arguments, "source_pin_url"),
        )
        res = await rrugc_router.resolve_keyword_analysis(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "pick_keyword":
        kw = _resolve_kw_arg(session, tenant, arguments)
        req = rrugc_schema.KeywordVolumePickRequest(picked=bool(arguments.get("picked", True)))
        res = rrugc_router.set_keyword_analysis_pick(
            keyword_id=kw.id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "set_keyword_scout_feedback":
        kw = _resolve_kw_arg(session, tenant, arguments)
        fb_act = _opt_str(arguments, "feedback_action") or _req_str(arguments, "decision")
        scope = _opt_str(arguments, "scope") or "both"
        req = rrugc_schema.ScoutFeedbackRequest(action=fb_act, scope=scope)  # type: ignore[arg-type]
        res = rrugc_router.set_keyword_scout_feedback(
            keyword_id=kw.id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "set_keyword_source_image":
        kw = _resolve_kw_arg(session, tenant, arguments)
        body = rrugc_router.Stage0SourceImageInput(
            listing_url=_req_str(arguments, "listing_url"),
            image_url=_req_str(arguments, "image_url"),
            replace=bool(arguments.get("replace", False)),
        )
        res = await rrugc_router.set_keyword_source_image(
            keyword_id=kw.id, body=body, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "import_research_signals":
        raw_signals = list(arguments.get("signals") or [])
        if not raw_signals:
            raise McpToolExecutionError("invalid_arguments", "Provide non-empty 'signals'.")
        req = research_router.ResearchImportRequest(
            signals=[research_router.ResearchSignalInput(**item) for item in raw_signals]
        )
        res = research_router.import_research_signals(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "review_research_signal":
        sig_id = _req_str(arguments, "signal_id")
        decision = _req_str(arguments, "decision")
        req = research_router.ResearchReviewRequest(
            decision=decision,  # type: ignore[arg-type]
            keyword=_opt_str(arguments, "keyword"),
        )
        res = research_router.review_research_signal(
            signal_id=sig_id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "apply_research_to_stage0":
        res = research_router.apply_research_keywords_to_stage0(
            session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "auto_approve_research":
        res = research_router.approve_clear_research_keywords(
            session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "set_research_auto_discover_paused":
        if "paused" not in arguments or arguments["paused"] is None:
            raise McpToolExecutionError("invalid_arguments", "'paused' boolean is required.")
        req = research_router.DiscoveryControlRequest(paused=bool(arguments["paused"]))
        res = research_router.control_auto_discover(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "generate_creative_brief":
        kw = _resolve_kw_arg(session, tenant, arguments)
        res = creative_brief_router.creative_brief_generate(
            keyword_id=kw.id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "backfill_creative_briefs":
        limit = int(arguments.get("limit") or 50)
        offset = int(arguments.get("offset") or 0)
        retry_failed = bool(arguments.get("retry_failed", False))
        res = creative_brief_router.creative_brief_backfill(
            limit=limit,
            offset=offset,
            retry_failed=retry_failed,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {
        "generate_creative_v3_images",
        "regenerate_creative_v3_images",
        "retry_creative_v3_images",
    }:
        kw = _resolve_kw_arg(session, tenant, arguments)
        exp_updated = _resolve_brief_updated_at(
            session, tenant, kw.id, _opt_str(arguments, "expected_brief_updated_at")
        )
        design_style = _opt_str(arguments, "design_style") or "auto"
        image_engine = _opt_str(arguments, "image_engine") or "codex_cli"
        if action == "generate_creative_v3_images":
            res = creative_brief_router.creative_v3_generate(
                keyword_id=kw.id,
                body=creative_brief_router.CreativeV3GenerateRequest(
                    expected_brief_updated_at=exp_updated,
                    design_style=design_style,
                    image_engine=image_engine,
                ),
                session=session,
                principal=principal,
            )
        elif action == "regenerate_creative_v3_images":
            res = creative_brief_router.creative_v3_regenerate(
                keyword_id=kw.id,
                body=creative_brief_router.CreativeV3RegenerateRequest(
                    expected_brief_updated_at=exp_updated,
                    design_style=design_style,
                    image_engine=image_engine,
                    confirm_regenerate=True,
                ),
                session=session,
                principal=principal,
            )
        else:
            exp_proc = _opt_str(arguments, "expected_processing_job_id")
            if not exp_proc:
                latest_ki = session.scalar(
                    select(RrugcKeywordImageJobModel)
                    .where(
                        RrugcKeywordImageJobModel.tenant_id == tenant,
                        RrugcKeywordImageJobModel.keyword_id == kw.id,
                        RrugcKeywordImageJobModel.processing_job_id.is_not(None),
                    )
                    .order_by(desc(RrugcKeywordImageJobModel.updated_at))
                    .limit(1)
                )
                exp_proc = latest_ki.processing_job_id if latest_ki else None
            if not exp_proc:
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "No failed V3 processing_job_id found for this keyword; provide 'expected_processing_job_id'.",
                )
            res = creative_brief_router.creative_v3_retry(
                keyword_id=kw.id,
                body=creative_brief_router.CreativeV3RetryRequest(
                    expected_brief_updated_at=exp_updated,
                    design_style=design_style,
                    image_engine=image_engine,
                    expected_processing_job_id=exp_proc,
                    confirm_retry=True,
                ),
                session=session,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    if action == "create_manual_keyword_image":
        kw_text = _opt_str(arguments, "keyword") or _req_str(arguments, "keyword_id")
        req = rrugc_schema.KeywordImageManualCreateRequest(
            keyword=kw_text,
            skill_source=_opt_str(arguments, "skill_source"),  # type: ignore[arg-type]
            skill_id=_opt_str(arguments, "skill_id"),
            skill_name=_opt_str(arguments, "skill_name"),
            skill_version=_opt_str(arguments, "skill_version"),
        )
        res = rrugc_router.create_manual_keyword_image(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "queue_keyword_images_batch":
        req = rrugc_schema.KeywordImageCreateRequest(
            skill_source=_opt_str(arguments, "skill_source"),  # type: ignore[arg-type]
            skill_id=_opt_str(arguments, "skill_id"),
            skill_name=_opt_str(arguments, "skill_name"),
            skill_version=_opt_str(arguments, "skill_version"),
            prompt=_opt_str(arguments, "prompt"),
            confirm_replace_outputs=bool(arguments.get("confirm_replace_outputs", False)),
        )
        limit = int(arguments.get("limit") or 20)
        res = rrugc_router.queue_keyword_images_batch(
            request=req, limit=limit, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action in {
        "create_keyword_image",
        "regenerate_keyword_image",
        "retry_keyword_image",
        "resume_keyword_image_upload",
        "publish_available_keyword_images",
    }:
        kw = _resolve_kw_arg(session, tenant, arguments)
        if action == "resume_keyword_image_upload":
            res = rrugc_router.resume_keyword_image_upload(
                keyword_id=kw.id, session=session, principal=principal
            )
            return _serialize_action_result(action, res)
        if action == "publish_available_keyword_images":
            res = rrugc_router.publish_available_keyword_images(
                keyword_id=kw.id, session=session, principal=principal
            )
            return _serialize_action_result(action, res)
        req = rrugc_schema.KeywordImageCreateRequest(
            skill_source=_opt_str(arguments, "skill_source"),  # type: ignore[arg-type]
            skill_id=_opt_str(arguments, "skill_id"),
            skill_name=_opt_str(arguments, "skill_name"),
            skill_version=_opt_str(arguments, "skill_version"),
            prompt=_opt_str(arguments, "prompt"),
            confirm_replace_outputs=bool(arguments.get("confirm_replace_outputs", False)),
        )
        fn = (
            rrugc_router.create_keyword_image
            if action == "create_keyword_image"
            else rrugc_router.regenerate_keyword_image
            if action == "regenerate_keyword_image"
            else rrugc_router.retry_keyword_image
        )
        res = fn(keyword_id=kw.id, request=req, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "select_stage1_design_for_products_stage2":
        job_id = _req_str(arguments, "job_id")
        version = int(arguments.get("version") or 1)
        selected = bool(arguments.get("selected", True))
        res = rrugc_router.select_stage1_design_for_products_stage2(
            job_id=job_id,
            version=version,
            selected=selected,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "save_stage1_design_feedback":
        job_id = _req_str(arguments, "job_id")
        version = int(arguments.get("version") or 1)
        decision = _req_str(arguments, "decision")
        reason = _opt_str(arguments, "reason") or "unspecified"
        res = rrugc_router.save_stage1_design_feedback(
            job_id=job_id,
            version=version,
            body=rrugc_router.Stage1DesignFeedbackRequest(decision=decision, reason=reason),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "set_stage1_front_design_size":
        job_id = _req_str(arguments, "job_id")
        version = int(arguments.get("version") or 1)
        if arguments.get("front_design_size") is None:
            raise McpToolExecutionError("invalid_arguments", "'front_design_size' is required.")
        res = rrugc_router.put_stage1_front_design_size(
            job_id=job_id,
            version=version,
            body=rrugc_router.FrontDesignSizeRequest(
                front_design_size=int(arguments["front_design_size"])
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "preview_typography_style":
        kw = _resolve_kw_arg(session, tenant, arguments)
        ref_id = _req_str(arguments, "reference_id")
        count = int(arguments.get("count") or 3)
        res = typography_router.preview_typography_style(
            request=typography_router.TypographyPreviewRequest(
                reference_id=ref_id,
                keyword_id=kw.id,
                count=count,
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {"preview_typography_batch_selection", "save_reviewed_typography_batch"}:
        kw = _resolve_kw_arg(session, tenant, arguments)
        batch_id = _req_str(arguments, "batch_id")
        ref_id = _req_str(arguments, "reference_id")
        raw_slots = arguments.get("selected_slots")
        if not isinstance(raw_slots, list) or not raw_slots:
            raise McpToolExecutionError(
                "invalid_arguments",
                "'selected_slots' must be a non-empty integer list.",
            )
        slots = [int(s) for s in raw_slots if not isinstance(s, bool)]
        req = typography_router.TypographyPrivateSelectionPreviewRequest(
            keyword_id=kw.id,
            reference_id=ref_id,
            selected_slots=slots,
        )
        if action == "preview_typography_batch_selection":
            res = typography_router.preview_private_typography_selection(
                batch_id=batch_id,
                request=req,
                session=session,
                principal=principal,
            )
        else:
            res = await typography_router.typography_v2_save_approved_batch(
                batch_id=batch_id,
                request=req,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    # handoff_typography_v2_to_stage2
    kw = _resolve_kw_arg(session, tenant, arguments)
    if arguments.get("version") is None:
        raise McpToolExecutionError("invalid_arguments", "'version' is required.")
    res = typography_router.select_saved_typography_v2_source(
        request=typography_router.TypographyV2HandoffRequest(
            keyword_id=kw.id,
            version=int(arguments["version"]),
            selected=bool(arguments.get("selected", True)),
        ),
        session=session,
        principal=principal,
    )
    return _serialize_action_result(action, res)


async def _run_products_action(
    session,
    tenant: str,
    principal,
    action: str,
    arguments: dict[str, Any],
    *,
    idem_key: str,
    context: McpAuthContext,
    request: Any = None,
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    if action == "create_product":
        req = rrugc_schema.ProductCreateRequest(
            sku=_req_str(arguments, "sku"),
            name=_req_str(arguments, "name"),
            product_type=_opt_str(arguments, "product_type") or "hat",
            color=_opt_str(arguments, "color"),
            material=_opt_str(arguments, "material"),
            crown_profile=_opt_str(arguments, "crown_profile"),
            crown_height_mm=arguments.get("crown_height_mm"),
            brim_style=_opt_str(arguments, "brim_style"),
            brim_length_mm=arguments.get("brim_length_mm"),
            circumference_mm=arguments.get("circumference_mm"),
            logo_position=_opt_str(arguments, "logo_position"),
            fit_notes=_opt_str(arguments, "fit_notes"),
        )
        res = rrugc_router.create_product(request=req, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "update_product":
        product_id = _req_str(arguments, "product_id")
        patch_fields = {
            k: arguments[k]
            for k in (
                "name",
                "product_type",
                "color",
                "material",
                "crown_profile",
                "crown_height_mm",
                "brim_style",
                "brim_length_mm",
                "circumference_mm",
                "logo_position",
                "fit_notes",
            )
            if k in arguments
        }
        req = rrugc_schema.ProductUpdateRequest(**patch_fields)
        res = rrugc_router.update_product(
            product_id=product_id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "import_product_urls":
        urls = [str(u).strip() for u in (arguments.get("urls") or []) if str(u).strip()]
        if not urls:
            raise McpToolExecutionError("invalid_arguments", "Provide non-empty 'urls'.")
        req = rrugc_schema.ProductUrlImportRequest(
            urls=urls,
            import_primary_image=bool(arguments.get("import_primary_image", True)),
        )
        res = await rrugc_router.import_product_urls(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "update_product_variant":
        product_id = _req_str(arguments, "product_id")
        variant_id = _req_str(arguments, "variant_id")
        if arguments.get("enabled") is None:
            raise McpToolExecutionError("invalid_arguments", "'enabled' boolean is required.")
        req = rrugc_schema.ProductVariantUpdateRequest(enabled=bool(arguments["enabled"]))
        res = rrugc_router.update_product_variant(
            product_id=product_id,
            variant_id=variant_id,
            request=req,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "archive_product":
        product_id = _req_str(arguments, "product_id")
        res = rrugc_router.archive_product(
            product_id=product_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "upload_product_reference":
        product_id = _req_str(arguments, "product_id")
        view_type = _opt_str(arguments, "view_type") or "front"
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename=f"product-{view_type}.png",
            default_content_type="image/png",
        )
        res = await rrugc_router.upload_product_reference(
            product_id=product_id,
            view_type=view_type,  # type: ignore[arg-type]
            file=upload,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "archive_product_reference":
        product_id = _req_str(arguments, "product_id")
        reference_id = _req_str(arguments, "reference_id")
        res = rrugc_router.archive_product_reference(
            product_id=product_id,
            reference_id=reference_id,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "save_front_placement":
        for req_f in ("left", "top", "width", "height", "upper_line", "lower_line"):
            if arguments.get(req_f) is None:
                raise McpToolExecutionError("invalid_arguments", f"'{req_f}' is required.")
        exp_rev = arguments.get("expected_revision")
        if exp_rev is None:
            cur = session.get(RrugcFrontPlacementSettingModel, tenant)
            exp_rev = int(cur.revision) if cur is not None else 0
        body = rrugc_router.FrontPlacementRequest(
            left=float(arguments["left"]),
            top=float(arguments["top"]),
            width=float(arguments["width"]),
            height=float(arguments["height"]),
            upper_line=float(arguments["upper_line"]),
            lower_line=float(arguments["lower_line"]),
            expected_revision=int(exp_rev),
        )
        res = rrugc_router.put_products_front_placement(
            body=body, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "save_three_quarter_placement":
        color_key = _req_str(arguments, "color_key")
        corners = arguments.get("corners")
        if not isinstance(corners, list):
            raise McpToolExecutionError("invalid_arguments", "'corners' (4 [x,y] pairs) is required.")
        exp_rev = arguments.get("expected_revision")
        if exp_rev is None:
            cur = session.scalar(
                select(RrugcThreeQuarterPlacementSettingModel).where(
                    RrugcThreeQuarterPlacementSettingModel.tenant_id == tenant,
                    RrugcThreeQuarterPlacementSettingModel.color_key == color_key,
                )
            )
            exp_rev = int(cur.revision) if cur is not None else 0
        body = rrugc_router.ThreeQuarterPlacementRequest(
            corners=[[float(pt[0]), float(pt[1])] for pt in corners],
            expected_revision=int(exp_rev),
        )
        res = rrugc_router.put_products_three_quarter_placement(
            color_key=color_key,
            body=body,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "preview_hat_stock_zip":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="hat-stock.zip",
            default_content_type="application/zip",
        )
        res = await hat_stock_router.stock_preview(file=upload, principal=principal)
        return _serialize_action_result(action, res)

    if action == "apply_hat_stock_zip":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="hat-stock.zip",
            default_content_type="application/zip",
        )
        preview_sha = _req_str(arguments, "preview_sha256")
        res = await hat_stock_router.stock_apply(
            file=upload, preview_sha256=preview_sha, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "sync_source_plans":
        res = await rrugc_router.sync_source_folder_plans(
            colorway_sources=bool(arguments.get("colorway_sources", False)),
            metadata_only=bool(arguments.get("metadata_only", False)),
            workspace="gatorhats",
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {
        "run_ecommerce_job",
        "run_scene_job",
        "run_all_ecommerce_jobs",
        "start_ugc_scout",
    }:
        sp_id = _req_str(arguments, "source_plan_id")
        _require_gatorhats_source_plan(session, tenant, sp_id)
        color_key = _opt_str(arguments, "color_key") or "natural-black"
        if action == "run_ecommerce_job":
            res = rrugc_router.run_ecommerce_skill(
                body=rrugc_router.EcommerceRunRequest(
                    source_plan_id=sp_id,
                    stage=_req_str(arguments, "stage"),
                    color_key=color_key,
                ),
                session=session,
                principal=principal,
            )
        elif action == "run_scene_job":
            res = rrugc_router.run_three_photo_skill(
                body=rrugc_router.SceneRunRequest(
                    source_plan_id=sp_id,
                    slot=_req_str(arguments, "slot"),
                    color_key=color_key,
                ),
                session=session,
                principal=principal,
            )
        elif action == "run_all_ecommerce_jobs":
            cw_skill = None
            if _opt_str(arguments, "skill_name"):
                cw_skill = rrugc_router.EcommerceRunAllSkill(
                    source=_opt_str(arguments, "skill_source") or "local",
                    skill_id=_opt_str(arguments, "skill_id"),
                    skill_name=_req_str(arguments, "skill_name"),
                    skill_version=_opt_str(arguments, "skill_version"),
                )
            res = rrugc_router.run_all_ecommerce_skills(
                body=rrugc_router.EcommerceRunAllRequest(
                    source_plan_id=sp_id,
                    color_key=color_key,
                    colorway_skill=cw_skill,
                ),
                session=session,
                principal=principal,
            )
        else:
            res = rrugc_router.ugc_scout_start(
                body=rrugc_router.UgcScoutRequest(source_plan_id=sp_id),
                session=session,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    if action in {
        "retry_ecommerce_job",
        "retry_ecommerce_inpaint",
        "regenerate_ecommerce_job",
    }:
        job_id = _req_str(arguments, "job_id")
        ec_ok = session.scalar(
            select(RrugcEcommerceJobModel.id)
            .join(
                RrugcSourcePlanModel,
                (RrugcSourcePlanModel.id == RrugcEcommerceJobModel.source_plan_id)
                & (RrugcSourcePlanModel.tenant_id == tenant),
            )
            .where(
                RrugcEcommerceJobModel.tenant_id == tenant,
                RrugcEcommerceJobModel.id == job_id,
                source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
            )
        )
        if ec_ok is None:
            raise McpToolExecutionError("item_not_found", f"GatorHats ecommerce job '{job_id}' not found.")
        fn = (
            rrugc_router.retry_ecommerce_job
            if action == "retry_ecommerce_job"
            else rrugc_router.retry_ecommerce_inpaint
            if action == "retry_ecommerce_inpaint"
            else rrugc_router.regenerate_ecommerce_job
        )
        res = fn(job_id=job_id, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "queue_colorway_batch":
        sp_ids = [str(x).strip() for x in (arguments.get("source_plan_ids") or []) if str(x).strip()]
        if not sp_ids and _opt_str(arguments, "source_plan_id"):
            sp_ids = [_req_str(arguments, "source_plan_id")]
        if not sp_ids:
            raise McpToolExecutionError("invalid_arguments", "Provide 'source_plan_ids' or 'source_plan_id'.")
        for sp_id in sp_ids:
            _require_gatorhats_source_plan(session, tenant, sp_id)
        wf = _opt_str(arguments, "workflow") or "products"
        req = rrugc_schema.ColorwayBatchRequest(
            source_plan_ids=sp_ids,
            workflow="products" if wf == "products" else "reviews",
            skill_source=_opt_str(arguments, "skill_source"),  # type: ignore[arg-type]
            skill_id=_opt_str(arguments, "skill_id"),
            skill_name=_opt_str(arguments, "skill_name"),
            skill_version=_opt_str(arguments, "skill_version"),
        )
        res = rrugc_router.queue_colorways(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action in {"regenerate_colorway_job", "retry_colorway_job"}:
        job_id = _req_str(arguments, "job_id")
        cw_ok = session.scalar(
            select(RrugcColorwayJobModel.id)
            .join(
                RrugcSourcePlanModel,
                (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                & (RrugcSourcePlanModel.tenant_id == tenant),
            )
            .where(
                RrugcColorwayJobModel.tenant_id == tenant,
                RrugcColorwayJobModel.id == job_id,
                source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
            )
        )
        if cw_ok is None:
            raise McpToolExecutionError("item_not_found", f"GatorHats colorway job '{job_id}' not found.")
        fn = (
            rrugc_router.regenerate_colorway
            if action == "regenerate_colorway_job"
            else rrugc_router.retry_colorway
        )
        res = fn(job_id=job_id, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "create_products_stage3_video":
        cw_ids = [
            str(x).strip()
            for x in (arguments.get("colorway_job_ids") or [])
            if str(x).strip()
        ]
        if not cw_ids:
            raise McpToolExecutionError("invalid_arguments", "Provide non-empty 'colorway_job_ids'.")
        valid_cws = list(
            session.scalars(
                select(RrugcColorwayJobModel.id)
                .join(
                    RrugcSourcePlanModel,
                    (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                    & (RrugcSourcePlanModel.tenant_id == tenant),
                )
                .where(
                    RrugcColorwayJobModel.tenant_id == tenant,
                    RrugcColorwayJobModel.id.in_(cw_ids),
                    RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT,
                )
            )
        )
        if len(set(valid_cws)) != len(set(cw_ids)):
            raise McpToolExecutionError(
                "item_not_found",
                "One or more 'colorway_job_ids' were not found in GatorHats Products.",
            )
        payload = products_video_stage.ProductsVideoCreate(
            client_request_id=_opt_str(arguments, "client_request_id") or idem_key[:80],
            colorway_job_ids=cw_ids,
            prompt=_req_str(arguments, "prompt"),
            aspect_ratio=_opt_str(arguments, "aspect_ratio") or "9:16",
            duration_seconds=int(arguments.get("duration_seconds") or 10),
        )
        res = await products_video_stage.create_products_stage3_video(
            payload=payload, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    # cancel_products_stage3_video
    gen_id = _req_str(arguments, "generation_id")
    gh_run = session.scalar(
        select(VideoGenerationRunModel.id)
        .join(
            VideoGenerationReferenceModel,
            (VideoGenerationReferenceModel.run_id == VideoGenerationRunModel.id)
            & (VideoGenerationReferenceModel.tenant_id == tenant),
        )
        .join(
            AssetStorageObjectModel,
            (AssetStorageObjectModel.asset_id == VideoGenerationReferenceModel.asset_id)
            & (AssetStorageObjectModel.tenant_id == tenant),
        )
        .join(
            RrugcColorwayJobModel,
            (RrugcColorwayJobModel.output_remote_file_id == AssetStorageObjectModel.remote_file_id)
            & (RrugcColorwayJobModel.tenant_id == tenant),
        )
        .join(
            RrugcSourcePlanModel,
            (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
            & (RrugcSourcePlanModel.tenant_id == tenant),
        )
        .where(
            VideoGenerationRunModel.tenant_id == tenant,
            VideoGenerationRunModel.id == gen_id,
            RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT,
        )
        .limit(1)
    )
    if gh_run is None:
        raise McpToolExecutionError(
            "item_not_found",
            f"GatorHats Products Stage 3 video generation '{gen_id}' not found.",
        )
    res = vgen_router.cancel(generation_id=gen_id, s=session, p=principal)
    return _serialize_action_result(action, res)


async def _run_reviews_and_ops_action(
    session,
    tenant: str,
    principal,
    action: str,
    arguments: dict[str, Any],
    *,
    context: McpAuthContext,
    request: Any = None,
) -> dict[str, Any]:
    from app.modules.mcp.tools import McpToolExecutionError

    repo = RrugcRepository(session)

    # -------------------- CAMPAIGNS --------------------
    if action == "create_campaign":
        camp_kwargs: dict[str, Any] = {
            "name": _req_str(arguments, "name"),
            "query": _req_str(arguments, "query"),
        }
        for opt_k in (
            "search_queries",
            "discovery_mode",
            "target_count",
            "max_scroll_batches",
            "auto_import",
            "auto_scout",
            "scan_interval_seconds",
            "min_head_ratio",
            "max_head_ratio",
            "min_smile_score",
            "max_head_occlusion",
            "max_ai_risk_score",
            "min_quality_score",
            "min_ugc_score",
            "min_product_fit_score",
            "require_head_visible",
            "reject_headwear",
        ):
            if arguments.get(opt_k) is not None:
                camp_kwargs[opt_k] = arguments[opt_k]
        if isinstance(arguments.get("product_context"), dict):
            camp_kwargs["product_context"] = rrugc_schema.ProductContextInput(
                **arguments["product_context"]
            )
        res = rrugc_router.create_campaign(
            request=rrugc_schema.CampaignCreateRequest(**camp_kwargs),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "update_campaign":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        patch_kwargs: dict[str, Any] = {}
        for opt_k in (
            "name",
            "search_queries",
            "discovery_mode",
            "target_count",
            "max_scroll_batches",
            "auto_import",
            "auto_scout",
            "scan_interval_seconds",
            "min_head_ratio",
            "max_head_ratio",
            "min_smile_score",
            "max_head_occlusion",
            "max_ai_risk_score",
            "min_quality_score",
            "min_ugc_score",
            "min_product_fit_score",
            "require_head_visible",
            "reject_headwear",
        ):
            if opt_k in arguments:
                patch_kwargs[opt_k] = arguments[opt_k]
        if isinstance(arguments.get("product_context"), dict):
            patch_kwargs["product_context"] = rrugc_schema.ProductContextInput(
                **arguments["product_context"]
            )
        res = rrugc_router.update_campaign(
            campaign_id=camp_id,
            request=rrugc_schema.CampaignUpdateRequest(**patch_kwargs),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "archive_campaign":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        res = rrugc_router.archive_campaign(
            campaign_id=camp_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "configure_campaign_scout_automation":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        req = rrugc_schema.CampaignScoutAutomationRequest(
            auto_scout=bool(arguments.get("auto_scout", True)),
            scan_interval_seconds=int(arguments.get("scan_interval_seconds") or 300),
        )
        res = rrugc_router.configure_campaign_scout_automation(
            campaign_id=camp_id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "bind_campaign_product":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        req = rrugc_schema.CampaignProductBindRequest(
            product_id=_opt_str(arguments, "product_id"),
            variant_ids=list(arguments["variant_ids"])
            if isinstance(arguments.get("variant_ids"), list)
            else None,
        )
        res = rrugc_router.bind_campaign_product(
            campaign_id=camp_id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "analyze_campaign_product_visual_context":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        res = await rrugc_router.analyze_campaign_product_visual_context(
            campaign_id=camp_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "update_campaign_lifecycle_policy":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        req = rrugc_schema.CampaignLifecyclePolicyRequest(
            auto_complete_on_delivery=bool(arguments.get("auto_complete_on_delivery", False)),
            completion_destination_id=_opt_str(arguments, "completion_destination_id"),
        )
        res = rrugc_router.update_campaign_lifecycle_policy(
            campaign_id=camp_id, request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    # -------------------- CANDIDATES --------------------
    if action in {
        "analyze_candidate",
        "import_candidate",
        "mark_candidate_ai_feedback",
        "mark_candidate_reference_feedback",
        "mark_candidate_context_feedback",
        "promote_candidate_reference_asset",
    }:
        cand_id = _req_str(arguments, "candidate_id")
        cand = session.scalar(
            select(RrugcCandidateModel).where(
                RrugcCandidateModel.tenant_id == tenant,
                RrugcCandidateModel.id == cand_id,
            )
        )
        camp_id = _opt_str(arguments, "campaign_id") or (cand.campaign_id if cand else "")
        if cand is None or cand.campaign_id != camp_id or not _is_gatorhats_campaign(session, tenant, camp_id):
            raise McpToolExecutionError("item_not_found", f"GatorHats candidate '{cand_id}' not found.")
        if action == "analyze_candidate":
            res = rrugc_router.analyze_candidate(
                campaign_id=camp_id, candidate_id=cand_id, session=session, principal=principal
            )
        elif action == "import_candidate":
            res = rrugc_router.import_candidate(
                campaign_id=camp_id, candidate_id=cand_id, session=session, principal=principal
            )
        elif action == "promote_candidate_reference_asset":
            res = rrugc_router.promote_candidate_reference_asset(
                campaign_id=camp_id, candidate_id=cand_id, session=session, principal=principal
            )
        elif action == "mark_candidate_ai_feedback":
            res = rrugc_router.mark_candidate_ai_feedback(
                campaign_id=camp_id,
                candidate_id=cand_id,
                body=rrugc_schema.CandidateAiFeedbackRequest(
                    label=_req_str(arguments, "label"),  # type: ignore[arg-type]
                    note=_opt_str(arguments, "note"),
                ),
                session=session,
                principal=principal,
            )
        elif action == "mark_candidate_reference_feedback":
            res = rrugc_router.mark_candidate_reference_feedback(
                campaign_id=camp_id,
                candidate_id=cand_id,
                body=rrugc_schema.CandidateReferenceFeedbackRequest(
                    label=_req_str(arguments, "label"),  # type: ignore[arg-type]
                    profile_key=_opt_str(arguments, "profile_key") or "realistic-person-ugc",
                    note=_opt_str(arguments, "note"),
                ),
                workspace="gatorhats",
                session=session,
                principal=principal,
            )
        else:
            res = rrugc_router.mark_candidate_context_feedback(
                campaign_id=camp_id,
                candidate_id=cand_id,
                body=rrugc_schema.CandidateContextFeedbackRequest(
                    label=_req_str(arguments, "label"),  # type: ignore[arg-type]
                    note=_opt_str(arguments, "note"),
                ),
                session=session,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    # -------------------- STAGE 4 UGC JOBS & QUEUE --------------------
    if action == "create_stage4_job":
        sp_id = _req_str(arguments, "source_plan_id")
        _require_gatorhats_source_plan(session, tenant, sp_id)
        skill_name = _opt_str(arguments, "skill_name")
        if skill_name == TIKTOKSHOP_APPAREL_SKILL:
            raise McpToolExecutionError(
                "invalid_arguments",
                f"Skill '{TIKTOKSHOP_APPAREL_SKILL}' is not valid in GatorHats.",
            )
        cand_ids = [
            str(x).strip()
            for x in (arguments.get("selected_candidate_ids") or [])
            if str(x).strip()
        ]
        if not cand_ids and _opt_str(arguments, "candidate_id"):
            cand_ids = [_req_str(arguments, "candidate_id")]
        req = rrugc_schema.Stage2JobCreateRequest(
            selected_candidate_ids=cand_ids,
            skill_source=_opt_str(arguments, "skill_source"),  # type: ignore[arg-type]
            skill_id=_opt_str(arguments, "skill_id"),
            skill_name=skill_name,
            skill_version=_opt_str(arguments, "skill_version"),
            prompt=_opt_str(arguments, "prompt"),
        )
        res = rrugc_router.create_stage2_job(
            source_plan_id=sp_id,
            request=req,
            workspace="gatorhats",
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "cancel_stage4_jobs":
        sp_id = _req_str(arguments, "source_plan_id")
        _require_gatorhats_source_plan(session, tenant, sp_id)
        raw_jids = [str(x).strip() for x in (arguments.get("job_ids") or []) if str(x).strip()]
        cancel_req = rrugc_schema.Stage2JobsCancelRequest(job_ids=raw_jids) if raw_jids else None
        res = rrugc_router.cancel_stage2_jobs(
            source_plan_id=sp_id,
            request=cancel_req,
            workspace="gatorhats",
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {"regenerate_stage4_job", "retry_stage4_job"}:
        job_id = _req_str(arguments, "job_id")
        s4_ok = session.scalar(
            select(RrugcStage2JobModel.id)
            .join(
                RrugcSourcePlanModel,
                (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                & (RrugcSourcePlanModel.tenant_id == tenant),
            )
            .where(
                RrugcStage2JobModel.tenant_id == tenant,
                RrugcStage2JobModel.id == job_id,
                source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                RrugcStage2JobModel.skill_name != TIKTOKSHOP_APPAREL_SKILL,
            )
        )
        if s4_ok is None:
            raise McpToolExecutionError("item_not_found", f"GatorHats Stage 4 job '{job_id}' not found.")
        fn = (
            rrugc_router.regenerate_stage4_output
            if action == "regenerate_stage4_job"
            else rrugc_router.retry_stage4_generation
        )
        res = fn(job_id=job_id, workspace="gatorhats", session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "set_stage4_queue_paused":
        if arguments.get("paused") is None:
            raise McpToolExecutionError("invalid_arguments", "'paused' boolean is required.")
        res = rrugc_router.update_stage4_queue_control(
            request=rrugc_router.Stage4QueueControlRequest(paused=bool(arguments["paused"])),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    # -------------------- STAGE 5 REVIEWS --------------------
    if action == "analyze_stage5_review_groups":
        req = rrugc_schema.Stage3AnalyzeRequest(
            folder_id=_opt_str(arguments, "folder_id"),
            force=bool(arguments.get("force", False)),
        )
        res = rrugc_router.analyze_stage3_review_groups(
            request=req, workspace="gatorhats", session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "hide_stage5_review":
        s2_id = _opt_str(arguments, "stage2_job_id") or _req_str(arguments, "job_id")
        res = rrugc_router.hide_stage5_review(
            stage2_job_id=s2_id,
            workspace="gatorhats",
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    # -------------------- GENERATION, SUPERVISOR, REVIEW TASKS, EXPORTS & DELIVERIES --------------------
    if action == "prepare_generation_attempt":
        camp_id = _req_str(arguments, "campaign_id")
        cand_id = _req_str(arguments, "candidate_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        req = rrugc_schema.GenerationAttemptCreateRequest(
            generation_variant=int(arguments.get("generation_variant") or 1),
            worker_skill_version=_opt_str(arguments, "worker_skill_version"),
            reference_set_id=_opt_str(arguments, "reference_set_id"),
        )
        res = rrugc_router.prepare_generation_attempt(
            campaign_id=camp_id,
            candidate_id=cand_id,
            request=req,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {"execute_generation_attempt", "export_generation_attempt"}:
        att_id = _req_str(arguments, "attempt_id")
        att = repo.get_generation_attempt(tenant, att_id)
        if att is None or not _is_gatorhats_campaign(session, tenant, att.campaign_id):
            raise McpToolExecutionError(
                "item_not_found",
                f"GatorHats generation attempt '{att_id}' not found.",
            )
        fn = (
            rrugc_router.execute_generation_attempt
            if action == "execute_generation_attempt"
            else rrugc_router.export_generation_attempt
        )
        res = fn(attempt_id=att_id, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "prepare_supervisor_correction":
        res_id = _req_str(arguments, "result_id")
        sup = session.scalar(
            select(RrugcSupervisorResultModel).where(
                RrugcSupervisorResultModel.tenant_id == tenant,
                RrugcSupervisorResultModel.id == res_id,
            )
        )
        if sup is None or not _is_gatorhats_campaign(session, tenant, sup.campaign_id):
            raise McpToolExecutionError(
                "item_not_found",
                f"GatorHats supervisor result '{res_id}' not found.",
            )
        res = rrugc_router.prepare_supervisor_correction(
            result_id=res_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action in {"approve_review_task", "reject_review_task"}:
        task_id = _req_str(arguments, "task_id")
        rt = session.scalar(
            select(RrugcReviewTaskModel).where(
                RrugcReviewTaskModel.tenant_id == tenant,
                RrugcReviewTaskModel.id == task_id,
            )
        )
        if rt is None or not _is_gatorhats_campaign(session, tenant, rt.campaign_id):
            raise McpToolExecutionError("item_not_found", f"GatorHats review task '{task_id}' not found.")
        req = rrugc_schema.ReviewTaskDecisionRequest(
            review_note=_opt_str(arguments, "review_note") or _opt_str(arguments, "note")
        )
        fn = (
            rrugc_router.approve_review_task
            if action == "approve_review_task"
            else rrugc_router.reject_review_task
        )
        res = fn(task_id=task_id, request=req, session=session, principal=principal)
        return _serialize_action_result(action, res)

    if action == "reconcile_review_tasks":
        res = rrugc_router.reconcile_review_tasks(
            limit=int(arguments.get("limit") or 50),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "export_campaign_outputs":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        res = rrugc_router.export_campaign_outputs(
            campaign_id=camp_id,
            limit=int(arguments.get("limit") or 50),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "create_delivery_destination":
        req = rrugc_schema.DeliveryDestinationCreateRequest(
            name=_req_str(arguments, "name"),
            target_ref=_req_str(arguments, "target_ref"),
            retention_days=int(arguments.get("retention_days") or 90),
        )
        res = rrugc_router.create_delivery_destination(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "archive_delivery_destination":
        dest_id = _req_str(arguments, "destination_id")
        res = rrugc_router.archive_delivery_destination(
            destination_id=dest_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "deliver_campaign":
        camp_id = _req_str(arguments, "campaign_id")
        dest_id = _req_str(arguments, "destination_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        res = await rrugc_router.deliver_campaign(
            campaign_id=camp_id,
            destination_id=dest_id,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "reconcile_delivery_lifecycle":
        res = rrugc_router.reconcile_delivery_lifecycle(
            limit=int(arguments.get("limit") or 50),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "run_delivery_maintenance":
        res = rrugc_router.enqueue_delivery_maintenance(principal=principal)
        return _serialize_action_result(action, res)

    # -------------------- CAP STACK --------------------
    if action == "set_cap_stack_enabled":
        if arguments.get("enabled") is None:
            raise McpToolExecutionError("invalid_arguments", "'enabled' boolean is required.")
        res = cap_stack_router.set_cap_stack_settings(
            body=cap_stack_router.SettingsRequest(enabled=bool(arguments["enabled"])),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "set_cap_stack_feedback":
        img_id = _req_str(arguments, "image_id")
        res = cap_stack_router.set_cap_stack_feedback(
            image_id=img_id,
            body=cap_stack_router.FeedbackRequest(
                label=_opt_str(arguments, "label"),
                caps_count=int(arguments["caps_count"])
                if arguments.get("caps_count") is not None
                else None,
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "retry_cap_stack_vision":
        img_id = _req_str(arguments, "image_id")
        res = cap_stack_router.retry_cap_stack_vision(
            image_id=img_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    # -------------------- REFERENCE ASSETS, SETS & SEEDS --------------------
    if action == "upload_reference_asset":
        camp_id = _opt_str(arguments, "campaign_id")
        if camp_id:
            _require_gatorhats_campaign(session, tenant, camp_id)
        ref_type = _opt_str(arguments, "reference_type") or "person"
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename=f"reference-{ref_type}.png",
            default_content_type="image/png",
        )
        res = await rrugc_router.upload_reference_asset(
            reference_type=ref_type,
            campaign_id=camp_id,
            file=upload,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "create_reference_set":
        camp_id = _opt_str(arguments, "campaign_id")
        if camp_id:
            _require_gatorhats_campaign(session, tenant, camp_id)
        req = rrugc_schema.ReferenceSetCreateRequest(
            name=_req_str(arguments, "name"),
            campaign_id=camp_id,
            profile_key=_opt_str(arguments, "profile_key"),
            description=_opt_str(arguments, "description"),
        )
        res = rrugc_router.create_reference_set(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "create_reference_set_from_skill":
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        skill_name = _req_str(arguments, "skill_name")
        if skill_name == TIKTOKSHOP_APPAREL_SKILL:
            raise McpToolExecutionError(
                "invalid_arguments",
                f"Skill '{TIKTOKSHOP_APPAREL_SKILL}' is not valid in GatorHats.",
            )
        raw_items = list(arguments.get("items") or [])
        req = rrugc_schema.ReferenceSetSkillPresetCreateRequest(
            skill_name=skill_name,
            name=_req_str(arguments, "name"),
            campaign_id=camp_id,
            profile_key=_opt_str(arguments, "profile_key"),
            items=[
                rrugc_schema.ReferenceSetSkillPresetItemRequest(**it) for it in raw_items
            ],
        )
        res = rrugc_router.create_reference_set_from_skill(
            request=req, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action in {"add_reference_set_item", "remove_reference_set_item"}:
        rset_id = _req_str(arguments, "reference_set_id")
        rset = session.scalar(
            select(RrugcReferenceSetModel).where(
                RrugcReferenceSetModel.tenant_id == tenant,
                RrugcReferenceSetModel.id == rset_id,
            )
        )
        if rset is None or (
            rset.campaign_id and not _is_gatorhats_campaign(session, tenant, rset.campaign_id)
        ):
            raise McpToolExecutionError(
                "item_not_found",
                f"GatorHats reference set '{rset_id}' not found.",
            )
        if action == "add_reference_set_item":
            req = rrugc_schema.ReferenceSetItemCreateRequest(
                reference_asset_id=_req_str(arguments, "reference_asset_id"),
                role=_req_str(arguments, "role"),
                position=int(arguments.get("position") or 0),
                note=_opt_str(arguments, "note"),
            )
            res = rrugc_router.add_reference_set_item(
                reference_set_id=rset_id,
                request=req,
                session=session,
                principal=principal,
            )
        else:
            res = rrugc_router.remove_reference_set_item(
                reference_set_id=rset_id,
                item_id=_req_str(arguments, "item_id"),
                session=session,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    if action in {"set_campaign_reference_seed", "clear_campaign_reference_seed"}:
        camp_id = _req_str(arguments, "campaign_id")
        _require_gatorhats_campaign(session, tenant, camp_id)
        ref_asset_id = _req_str(arguments, "reference_asset_id")
        profile_key = _opt_str(arguments, "profile_key") or "realistic-person-ugc"
        if action == "set_campaign_reference_seed":
            res = rrugc_router.set_reference_seed(
                campaign_id=camp_id,
                reference_asset_id=ref_asset_id,
                request=rrugc_schema.ReferenceSeedRequest(
                    label=_req_str(arguments, "label"),  # type: ignore[arg-type]
                    profile_key=profile_key,
                    note=_opt_str(arguments, "note"),
                ),
                session=session,
                principal=principal,
            )
        else:
            res = rrugc_router.clear_reference_seed(
                campaign_id=camp_id,
                reference_asset_id=ref_asset_id,
                profile_key=profile_key,
                session=session,
                principal=principal,
            )
        return _serialize_action_result(action, res)

    # -------------------- TYPOGRAPHY V2 REFERENCE LIBRARY --------------------
    if action == "upload_typography_reference":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="typography-reference.png",
            default_content_type="image/png",
        )
        rights = _opt_str(arguments, "rights") or "unknown"
        privacy = _opt_str(arguments, "privacy") or "private"
        res = await typography_router.upload_typography_references(
            files=[upload],
            rights=rights,  # type: ignore[arg-type]
            privacy=privacy,  # type: ignore[arg-type]
            source_attribution=_opt_str(arguments, "source_attribution"),
            rights_review_confirmed=bool(arguments.get("rights_review_confirmed", False)),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "patch_typography_reference":
        ref_id = _req_str(arguments, "reference_id")
        camp_id = _opt_str(arguments, "campaign_id")
        if camp_id:
            _require_gatorhats_campaign(session, tenant, camp_id)
        kw_id = _opt_str(arguments, "keyword_id")
        if kw_id:
            kw_id = resolve_gatorhats_keyword(session, tenant, kw_id).id
        patch_fields: dict[str, Any] = {}
        for k in (
            "editorial_status",
            "privacy",
            "scope",
            "skill_name",
            "preference",
            "priority",
            "tags",
            "reference_roles",
            "source_attribution",
            "notes",
            "rights_review_confirmed",
        ):
            if k in arguments:
                patch_fields[k] = arguments[k]
        if "rights" in arguments:
            patch_fields["source_rights_status"] = arguments["rights"]
        if camp_id is not None or "campaign_id" in arguments:
            patch_fields["campaign_id"] = camp_id
        if kw_id is not None or "keyword_id" in arguments:
            patch_fields["keyword_id"] = kw_id
        res = typography_router.patch_typography_reference(
            reference_id=ref_id,
            update=typography_router.TypographyReferencePatch(**patch_fields),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "archive_typography_reference":
        ref_id = _req_str(arguments, "reference_id")
        res = typography_router.archive_typography_reference(
            reference_id=ref_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "vote_typography_reference":
        ref_id = _req_str(arguments, "reference_id")
        bg = BackgroundTasks()
        res = typography_router.vote_typography_reference(
            reference_id=ref_id,
            vote=typography_router.TypographyVoteRequest(
                decision=_req_str(arguments, "decision"),  # type: ignore[arg-type]
            ),
            background_tasks=bg,
            session=session,
            principal=principal,
        )
        await _drain_background_tasks(bg)
        return _serialize_action_result(action, res)

    if action == "reconcile_typography_feedback":
        bg = BackgroundTasks()
        res = typography_router.reconcile_typography_feedback(
            background_tasks=bg, session=session, principal=principal
        )
        await _drain_background_tasks(bg)
        return _serialize_action_result(action, res)

    if action == "analyze_typography_reference":
        ref_id = _req_str(arguments, "reference_id")
        res = typography_router.enqueue_typography_analysis(
            reference_id=ref_id, session=session, principal=principal
        )
        return _serialize_action_result(action, res)

    if action == "analyze_and_run_typography_reference":
        ref_id = _req_str(arguments, "reference_id")
        bg = BackgroundTasks()
        res = await typography_router.request_and_run_typography_analysis(
            reference_id=ref_id,
            background_tasks=bg,
            session=session,
            principal=principal,
        )
        await _drain_background_tasks(bg)
        return _serialize_action_result(action, res)

    if action == "review_typography_dna":
        ref_id = _req_str(arguments, "reference_id")
        dna_id = _req_str(arguments, "dna_id")
        override = (
            typography_dna_review.StructuralOverride(**arguments["override"])
            if isinstance(arguments.get("override"), dict)
            else None
        )
        req = typography_dna_review.TypographyDnaReviewRequest(
            decision=_req_str(arguments, "decision"),  # type: ignore[arg-type]
            reason_code=_req_str(arguments, "reason_code"),  # type: ignore[arg-type]
            override=override,
        )
        res = typography_router.review_typography_style_dna(
            reference_id=ref_id,
            dna_id=dna_id,
            request=req,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action in {"add_typography_pilot_shortlist", "remove_typography_pilot_shortlist"}:
        ref_id = _req_str(arguments, "reference_id")
        fn = (
            typography_router.add_g3_pilot_shortlist
            if action == "add_typography_pilot_shortlist"
            else typography_router.remove_g3_pilot_shortlist
        )
        res = fn(reference_id=ref_id, session=session, principal=principal)
        return _serialize_action_result(action, res)

    # -------------------- GATORHATS SCOUT AGENTS --------------------
    if action == "create_scout_agent":
        req = rrugc_schema.ScoutAgentCreateRequest(
            name=_opt_str(arguments, "name") or "Pinterest Auto Scout",
            workspace="gatorhats",
        )
        res = rrugc_router.create_scout_agent(
            request=req,
            workspace_scope="gatorhats",
            session=session,
            principal=principal,
        )
        res_dict = _as_dict(res)
        one_time_key = str(res_dict.get("agent_token") or "") or None
        return _serialize_action_result(
            action,
            res_dict,
            one_time_pairing_key=one_time_key,
        )

    if action in {"reset_scout_agent_pairing", "archive_scout_agent"}:
        agent_id = _req_str(arguments, "agent_id")
        gh_agent = session.scalar(
            select(RrugcScoutAgentModel.id).where(
                RrugcScoutAgentModel.tenant_id == tenant,
                RrugcScoutAgentModel.id == agent_id,
                RrugcScoutAgentModel.workspace == "gatorhats",
            )
        )
        if gh_agent is None:
            raise McpToolExecutionError("item_not_found", f"GatorHats Scout agent '{agent_id}' not found.")
        if action == "reset_scout_agent_pairing":
            res = rrugc_router.reset_scout_agent_pairing(
                agent_id=agent_id,
                workspace="gatorhats",
                session=session,
                principal=principal,
            )
            res_dict = _as_dict(res)
            one_time_key = str(res_dict.get("agent_token") or "") or None
            return _serialize_action_result(
                action,
                res_dict,
                one_time_pairing_key=one_time_key,
            )
        res = rrugc_router.archive_scout_agent(
            agent_id=agent_id,
            workspace="gatorhats",
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    # -------------------- WORKFLOW SKILLS & CODEX POOL --------------------
    if action == "sync_stage2_skill":
        res = rrugc_router.sync_stage2_skill(
            skill_id=_req_str(arguments, "skill_id"),
            request=rrugc_schema.Stage2SkillSyncRequest(version=_opt_str(arguments, "version")),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "sync_stage2_skill_registry":
        res = rrugc_router.sync_stage2_skill_registry(
            registry_id=_req_str(arguments, "registry_id"),
            request=rrugc_schema.Stage2SkillSyncRequest(version=_opt_str(arguments, "version")),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "update_stage2_skill_note":
        res = rrugc_router.update_stage2_skill_note(
            registry_id=_req_str(arguments, "registry_id"),
            request=rrugc_schema.Stage2SkillNoteRequest(
                note=str(arguments.get("note") or "")
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "set_stage2_skill_enabled":
        if arguments.get("enabled") is None:
            raise McpToolExecutionError("invalid_arguments", "'enabled' boolean is required.")
        res = rrugc_router.update_stage2_skill_enabled(
            registry_id=_req_str(arguments, "registry_id"),
            request=rrugc_schema.Stage2SkillEnabledRequest(enabled=bool(arguments["enabled"])),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "set_stage2_skill_default_version":
        res = rrugc_router.update_stage2_skill_default(
            registry_id=_req_str(arguments, "registry_id"),
            request=rrugc_schema.Stage2SkillDefaultVersionRequest(
                version=_req_str(arguments, "version")
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "update_stage_skill_default":
        res = rrugc_router.update_stage_skill_default(
            stage=_req_str(arguments, "stage"),
            request=rrugc_schema.StageSkillDefaultRequest(
                registry_id=_opt_str(arguments, "registry_id")
            ),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "restore_stage1_skill":
        res = rrugc_router.restore_stage1_keyword_skill(
            registry_id=_req_str(arguments, "registry_id"),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "remove_stage2_skill_version":
        res = rrugc_router.remove_stage2_skill_version(
            registry_id=_req_str(arguments, "registry_id"),
            version=_req_str(arguments, "version"),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "remove_stage2_skill":
        res = rrugc_router.remove_stage2_skill(
            registry_id=_req_str(arguments, "registry_id"),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "upload_stage2_skill":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="skill.zip",
            default_content_type="application/zip",
        )
        res = await rrugc_router.create_stage2_skill(
            file=upload,
            replace_existing=bool(arguments.get("replace_existing", False)),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "upload_stage1_local_skill":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="stage1-skill.zip",
            default_content_type="application/zip",
        )
        res = await rrugc_router.upload_local_skill_for_stage1(
            registry_id=_req_str(arguments, "registry_id"),
            file=upload,
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    if action == "create_stage2_skill_version":
        upload = await _resolve_upload_file(
            arguments,
            session=session,
            context=context,
            request=request,
            default_filename="skill-version.zip",
            default_content_type="application/zip",
        )
        res = await rrugc_router.create_stage2_skill_registry_version(
            registry_id=_req_str(arguments, "registry_id"),
            file=upload,
            make_default=bool(arguments.get("make_default", False)),
            session=session,
            principal=principal,
        )
        return _serialize_action_result(action, res)

    # update_codex_account
    if arguments.get("enabled") is None or arguments.get("max_concurrent") is None:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'display_name', 'enabled', and 'max_concurrent' are required for update_codex_account.",
        )
    req = rrugc_router.CodexAccountSettingsRequest(
        display_name=_req_str(arguments, "display_name"),
        enabled=bool(arguments["enabled"]),
        max_concurrent=int(arguments["max_concurrent"]),
        stages=list(arguments.get("stages") or []),
    )
    res = rrugc_router.save_codex_account_settings(
        account_id=_req_str(arguments, "account_id"),
        request=req,
        session=session,
        principal=principal,
    )
    return _serialize_action_result(action, res)
