from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, desc, exists, func, or_, select

from app.modules.asset_details.router import bounded
from app.modules.authorization.principal import CurrentPrincipal
from app.modules.mcp.etsy_spy_tools import sanitize_mcp_payload
from app.modules.processing.model import ProcessingJobModel
from app.modules.realistic_review_ugc import (
    cap_stack_router,
    creative_brief_router,
    products_video_stage,
    research_router,
    router as rrugc_router,
    typography_router,
)
from app.modules.realistic_review_ugc.cap_stack_model import (
    RrugcCapStackControlModel,
    RrugcCapStackImageModel,
)
from app.modules.realistic_review_ugc.colorways import (
    ColorwayService,
    PRODUCTS_STAGE1_SELECTED_ROOT,
)
from app.modules.realistic_review_ugc.hat_stock_sync import list_stock
from app.modules.realistic_review_ugc.keyword_images import KeywordImageService
from app.modules.realistic_review_ugc.model import (
    RrugcAiFeedbackModel,
    RrugcCampaignModel,
    RrugcCandidateModel,
    RrugcCodexAccountConfigModel,
    RrugcColorwayJobModel,
    RrugcDeliveryDestinationModel,
    RrugcDeliveryEventModel,
    RrugcDeliveryItemModel,
    RrugcDeliveryPackageModel,
    RrugcEcommerceJobModel,
    RrugcExportModel,
    RrugcFrontPlacementSettingModel,
    RrugcGenerationAttemptModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordAgentOriginModel,
    RrugcKeywordCreativeBriefModel,
    RrugcKeywordImageJobModel,
    RrugcKeywordVolumeModel,
    RrugcProductModel,
    RrugcProductReferenceModel,
    RrugcProductVariantModel,
    RrugcProductsRunAllModel,
    RrugcReferenceAssetModel,
    RrugcReferenceSeedModel,
    RrugcReferenceSetItemModel,
    RrugcReferenceSetModel,
    RrugcResearchSignalModel,
    RrugcReviewTaskModel,
    RrugcScoutAgentModel,
    RrugcScoutFeedbackModel,
    RrugcScoutQueryModel,
    RrugcScoutRunModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
    RrugcStage2SkillRegistryModel,
    RrugcStage2SkillVersionModel,
    RrugcStage3AnalysisModel,
    RrugcStage4QueueControlModel,
    RrugcStageSkillDefaultModel,
    RrugcSupervisorResultModel,
    RrugcThreeQuarterPlacementSettingModel,
    RrugcVisorAccentSelectionModel,
)
from app.modules.realistic_review_ugc.repository import RrugcRepository
from app.modules.realistic_review_ugc.stage2 import TIKTOKSHOP_APPAREL_SKILL
from app.modules.realistic_review_ugc.typography_model import (
    RrugcTypographyAnalysisJobModel,
    RrugcTypographyPilotShortlistModel,
    RrugcTypographyReferenceModel,
    RrugcTypographyStyleDnaModel,
)
from app.modules.realistic_review_ugc.workspace import (
    RRUGC_SOURCE_ROOT_FOLDER_ID,
    TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
    source_root_sql_clause,
)
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.video_generation.model import (
    VideoGenerationReferenceModel,
    VideoGenerationRunModel,
)

GATORHATS_DATASETS = (
    "overview",
    "keywords",
    "research_signals",
    "creative_briefs",
    "keyword_images",
    "products",
    "source_plans",
    "ecommerce_jobs",
    "colorways",
    "products_videos",
    "campaigns",
    "candidates",
    "stage4_jobs",
    "stage5_reviews",
    "generation_and_delivery",
    "cap_stack",
    "references_and_skills",
    "typography",
)

GATORHATS_ITEM_TYPES = (
    "keyword",
    "product",
    "source_plan",
    "campaign",
    "candidate",
    "job",
    "typography_reference",
)


def require_gatorhats_access(principal: CurrentPrincipal) -> None:
    from app.modules.mcp.tools import McpToolExecutionError, _require_tool_permission

    _require_tool_permission(principal, "realistic_review_ugc.read")
    if (
        not principal.platform_admin
        and principal.navigation_modules is not None
        and "realistic-review-ugc" not in principal.navigation_modules
    ):
        raise McpToolExecutionError(
            "navigation_access_required",
            "MCP credential owner is not assigned the 'realistic-review-ugc' (GatorHats) workspace module.",
            required_permission="realistic_review_ugc.read",
        )


def _tiktokshop_campaign_exists(tenant_id: str, campaign_id_col):
    return exists(
        select(RrugcSourcePlanModel.id).where(
            RrugcSourcePlanModel.tenant_id == tenant_id,
            RrugcSourcePlanModel.campaign_id == campaign_id_col,
            RrugcSourcePlanModel.root_folder_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
        )
    )


def _is_gatorhats_campaign(session, tenant_id: str, campaign_id: str) -> bool:
    tik_plan = session.scalar(
        select(RrugcSourcePlanModel.id)
        .where(
            RrugcSourcePlanModel.tenant_id == tenant_id,
            RrugcSourcePlanModel.campaign_id == campaign_id,
            RrugcSourcePlanModel.root_folder_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
        )
        .limit(1)
    )
    return tik_plan is None


def resolve_gatorhats_keyword(
    session,
    tenant_id: str,
    keyword_id_or_text: str,
) -> RrugcKeywordVolumeModel:
    from app.modules.mcp.tools import McpToolExecutionError

    raw = (keyword_id_or_text or "").strip()
    if not raw:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide 'keyword_id' or exact 'keyword' text.",
        )
    row = session.scalar(
        select(RrugcKeywordVolumeModel).where(
            RrugcKeywordVolumeModel.tenant_id == tenant_id,
            RrugcKeywordVolumeModel.id == raw,
        )
    )
    if row is not None:
        return row
    normalized = " ".join(raw.lower().split())
    row = session.scalar(
        select(RrugcKeywordVolumeModel)
        .where(
            RrugcKeywordVolumeModel.tenant_id == tenant_id,
            or_(
                RrugcKeywordVolumeModel.keyword_normalized == normalized,
                func.lower(RrugcKeywordVolumeModel.keyword) == raw.lower(),
            ),
        )
        .order_by(desc(RrugcKeywordVolumeModel.picked), desc(RrugcKeywordVolumeModel.updated_at))
        .limit(1)
    )
    if row is None:
        raise McpToolExecutionError("item_not_found", f"Keyword '{raw}' not found.")
    return row


def _translate_http_exc(exc: HTTPException):
    from app.modules.mcp.tools import McpToolExecutionError

    if isinstance(exc.detail, dict):
        code = str(exc.detail.get("code") or f"http_{exc.status_code}")
        msg = str(exc.detail.get("message") or "GatorHats query failed.")
    else:
        code = f"http_{exc.status_code}"
        msg = str(exc.detail or "GatorHats query failed.")
    return McpToolExecutionError(code, msg)


def _as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, (list, tuple)):
        items = [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item
            for item in value
        ]
        return {"items": items, "total": len(items)}
    return dict(value)


def gatorhats_tool_definitions(read_only_annotations: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "cam_gatorhats_query",
            "description": (
                "Read-only query across all GatorHats (Products & Reviews) datasets for the "
                "active CAM tenant (strictly isolated to GatorHats, never TikTokShop): "
                "overview counts, Stage 0 keyword volume & opportunity ranking, research "
                "intelligence inbox, Creative Briefs, Stage 1 keyword image jobs, product "
                "registry & hat stock/placement blueprints, Reviews & Products source plans "
                "and folders, Stage 2 Ecommerce 4-shot jobs, 13-colorway jobs, Products Stage 3 "
                "Seedance videos, Scout & UGC campaigns, Pinterest candidates, Stage 4 UGC jobs, "
                "Stage 5 photo analyses & Loox reviews, generation attempts/review tasks/exports/"
                "deliveries, Cap Stack library, reference assets/sets/skills/Scout metrics, "
                "and Typography V2 references."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dataset": {
                        "type": "string",
                        "enum": list(GATORHATS_DATASETS),
                        "default": "overview",
                        "description": "Which GatorHats dataset to query.",
                    },
                    "sub_type": {
                        "type": "string",
                        "maxLength": 40,
                        "description": (
                            "Sub-collection selector: for 'keywords' use 'list'|'suggestions'|'search_intelligence'; "
                            "for 'ecommerce_jobs' use 'list'|'readiness'|'ugc_scout_gallery'; "
                            "for 'colorways' use 'list'|'readiness'; "
                            "for 'stage4_jobs' use 'list'|'active'|'completions'; "
                            "for 'stage5_reviews' use 'list'|'loox_export'; "
                            "for 'generation_and_delivery' use "
                            "'attempts'|'supervisor_results'|'review_tasks'|'exports'|'deliveries'; "
                            "for 'references_and_skills' use 'reference_assets'|'reference_sets'|"
                            "'skills'|'scout_agents'|'scout_runs'|'scout_queries'|'scout_metrics'|'codex_configs'; "
                            "for 'typography' use 'references'|'pilot_shortlist'|'style_lab_options'|'style_preview'."
                        ),
                    },
                    "workflow": {
                        "type": "string",
                        "enum": ["all", "products", "reviews"],
                        "default": "reviews",
                        "description": "Workflow selector ('products' or 'reviews') for source_plans and colorways.",
                    },
                    "colorway_sources": {
                        "type": "boolean",
                        "default": False,
                        "description": "For dataset='source_plans': list Stage 1->2 colorway/product design sources instead of review photo groups.",
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Search text filter (keyword, SKU, product name, source filename, campaign, alt text).",
                    },
                    "status": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Status filter applicable to the chosen dataset.",
                    },
                    "campaign_id": {
                        "type": "string",
                        "maxLength": 36,
                        "description": "Filter by GatorHats campaign_id.",
                    },
                    "product_id": {
                        "type": "string",
                        "maxLength": 36,
                        "description": "Filter by product_id.",
                    },
                    "source_plan_id": {
                        "type": "string",
                        "maxLength": 36,
                        "description": "Filter by GatorHats source_plan_id.",
                    },
                    "keyword_id": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Keyword UUID or exact keyword text (used for typography style_lab_options or style_preview).",
                    },
                    "reference_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "Typography reference UUID (used for typography sub_type='style_preview').",
                    },
                    "color_key": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "Hat color key filter (e.g. 'natural-black') for ecommerce_jobs or colorways.",
                    },
                    "folder_path": {
                        "type": "string",
                        "maxLength": 512,
                        "description": "Relative Drive folder filter for source_plans or stage5_reviews.",
                    },
                    "usage": {
                        "type": "string",
                        "enum": ["all", "unused", "used"],
                        "default": "all",
                        "description": "Picked filter for dataset='keywords'.",
                    },
                    "tail": {
                        "type": "string",
                        "enum": ["all", "short", "mid", "long"],
                        "default": "all",
                        "description": "Word-count tail filter for dataset='keywords'.",
                    },
                    "volume": {
                        "type": "string",
                        "enum": ["all", "nonzero", "zero"],
                        "default": "all",
                        "description": "Search volume bucket for dataset='keywords'.",
                    },
                    "opportunity": {
                        "type": "string",
                        "enum": ["all", "prioritize", "explore", "hold", "needs_analysis"],
                        "default": "all",
                        "description": "Opportunity recommendation filter for dataset='keywords'.",
                    },
                    "suggested_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Only Scout-suggested keywords for dataset='keywords'.",
                    },
                    "label": {
                        "type": "string",
                        "enum": ["all", "pending", "good", "bad", "ai"],
                        "default": "all",
                        "description": "Manual review label filter for dataset='cap_stack' or 'candidates'.",
                    },
                    "caps_count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "Exact cap count filter for dataset='cap_stack'.",
                    },
                    "include_unverified": {
                        "type": "boolean",
                        "default": False,
                        "description": "For dataset='cap_stack': include uncounted/out-of-range images when caps_count is omitted.",
                    },
                    "include_extra": {
                        "type": "boolean",
                        "default": True,
                        "description": "Include companion metadata (e.g. hat stock & placement on products, folders on source_plans, stage0 export on research_signals).",
                    },
                    "sort_by": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "Sort column for keywords, keyword_images, or source_plans.",
                    },
                    "sort_dir": {
                        "type": "string",
                        "enum": ["asc", "desc"],
                        "default": "desc",
                    },
                    "cursor": {
                        "type": "string",
                        "maxLength": 110,
                        "description": "Keyset cursor for dataset='stage5_reviews'.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10000,
                        "default": 1,
                    },
                    "page_size": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 25,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "cam_gatorhats_get_item",
            "description": (
                "Fetch the complete 360-degree GatorHats detail record for a single entity "
                "(keyword, product, source_plan, campaign, candidate, job, or typography_reference) "
                "including all linked variants, references, Creative Brief & intelligence, "
                "output versions, Ecommerce/Colorway/Stage 4 jobs, Stage 5 Loox reviews, and "
                "Typography Style DNA."
            ),
            "annotations": read_only_annotations,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "item_type": {
                        "type": "string",
                        "enum": list(GATORHATS_ITEM_TYPES),
                        "description": "GatorHats entity type to inspect.",
                    },
                    "item_id": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "UUID / primary identifier of the entity (for item_type='keyword', either UUID or exact keyword text such as 'dog mom hat' is accepted).",
                    },
                    "job_kind": {
                        "type": "string",
                        "enum": ["auto", "keyword_image", "ecommerce", "colorway", "stage4", "generation_attempt"],
                        "default": "auto",
                        "description": "Optional job family hint when item_type='job'.",
                    },
                    "include_inline_image": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, appends <=512px WebP MCP image content block(s) for direct multimodal AI vision inspection.",
                    },
                    "max_inline_images": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                        "description": "Maximum inline WebP image blocks to attach when include_inline_image=true (1..4).",
                    },
                },
                "required": ["item_type", "item_id"],
                "additionalProperties": False,
            },
        },
    ]


def _serialize_source_plan_row(row: RrugcSourcePlanModel) -> dict[str, Any]:
    rev_tag = (row.source_revision or "")[:16]
    return {
        "id": row.id,
        "root_folder_id": row.root_folder_id,
        "workflow": "products" if row.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT else "reviews",
        "source_file_id": row.source_file_id,
        "source_parent_folder_id": row.source_parent_folder_id,
        "source_relative_path": row.source_relative_path,
        "source_name": row.source_name,
        "source_mime_type": row.source_mime_type,
        "source_size_bytes": row.source_size_bytes,
        "source_width": row.source_width,
        "source_height": row.source_height,
        "source_modified_at": row.source_modified_at,
        "source_web_url": row.source_web_url,
        "source_image_url": f"/api/v1/realistic-review-ugc/source-plans/{row.id}/image",
        "source_preview_url": (
            f"/api/v1/realistic-review-ugc/source-plans/{row.id}/image"
            f"?thumbnail=true&size=512&v={rev_tag}"
        ),
        "source_revision": row.source_revision,
        "analysis_revision": row.analysis_revision,
        "embroidery_signature": row.embroidery_signature,
        "target_count": row.target_count,
        "status": row.status,
        "visual_context": row.visual_context_json,
        "campaign_id": row.campaign_id,
        "last_error_code": row.last_error_code,
        "analyzed_at": row.analyzed_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _serialize_ecommerce_job(row: RrugcEcommerceJobModel) -> dict[str, Any]:
    base_out = f"/api/v1/realistic-review-ugc/products-stage2/ecommerce/jobs/{row.id}/output"
    has_emb_ref = bool(
        row.stage == "prod_s2_ec1"
        and getattr(row, "front_preview_remote_file_id", None)
        and row.front_preview_design_sha256
    )
    return {
        "id": row.id,
        "source_plan_id": row.source_plan_id,
        "source_revision": row.source_revision,
        "stage": row.stage,
        "color_key": row.color_key,
        "stock_sha256": row.stock_sha256,
        "front_preview_design_sha256": row.front_preview_design_sha256,
        "skill_source": row.skill_source,
        "skill_id": row.skill_id,
        "skill_name": row.skill_name,
        "skill_version": row.skill_version,
        "status": row.status,
        "processing_job_id": row.processing_job_id,
        "retry_count": row.retry_count,
        "output_content_type": row.output_content_type,
        "output_size_bytes": row.output_size_bytes,
        "output_width": row.output_width,
        "output_height": row.output_height,
        "output_url": base_out if row.output_remote_file_id else None,
        "thumbnail_url": f"{base_out}?thumbnail=true&size=512" if row.output_remote_file_id else None,
        "embroidery_reference_url": f"{base_out}?kind=embroidery_reference" if has_emb_ref else None,
        "last_error_code": row.last_error_code,
        "last_error_message": row.last_error_message,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "updated_at": row.updated_at,
    }


def _serialize_colorway_job(row: RrugcColorwayJobModel) -> dict[str, Any]:
    base_out = f"/api/v1/realistic-review-ugc/colorways/{row.id}/output"
    return {
        "id": row.id,
        "source_plan_id": row.source_plan_id,
        "source_revision": row.source_revision,
        "color_key": row.color_key,
        "stock_sha256": row.stock_sha256,
        "skill_source": row.skill_source,
        "skill_id": row.skill_id,
        "skill_name": row.skill_name,
        "skill_version": row.skill_version,
        "status": row.status,
        "processing_job_id": row.processing_job_id,
        "retry_count": row.retry_count,
        "output_content_type": row.output_content_type,
        "output_size_bytes": row.output_size_bytes,
        "output_width": row.output_width,
        "output_height": row.output_height,
        "output_url": base_out if row.output_remote_file_id else None,
        "thumbnail_url": f"{base_out}?thumbnail=true&size=512" if row.output_remote_file_id else None,
        "last_error_code": row.last_error_code,
        "last_error_message": row.last_error_message,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "updated_at": row.updated_at,
    }


def _serialize_keyword_image_job(row: RrugcKeywordImageJobModel) -> dict[str, Any]:
    base_out = f"/api/v1/realistic-review-ugc/keyword-images/jobs/{row.id}/output"
    return {
        "id": row.id,
        "keyword_id": row.keyword_id,
        "keyword_text": row.keyword_text,
        "skill_source": row.skill_source,
        "skill_id": row.skill_id,
        "skill_name": row.skill_name,
        "skill_version": row.skill_version,
        "font_plan": row.font_plan_json,
        "prompt_text": row.prompt_text,
        "status": row.status,
        "processing_job_id": row.processing_job_id,
        "retry_count": row.retry_count,
        "output_content_type": row.output_content_type,
        "output_size_bytes": row.output_size_bytes,
        "output_width": row.output_width,
        "output_height": row.output_height,
        "output_web_url": row.output_web_url,
        "output_url": base_out if row.output_remote_file_id else None,
        "thumbnail_url": f"{base_out}?thumbnail=true&size=512" if row.output_remote_file_id else None,
        "last_error_code": row.last_error_code,
        "last_error_message": row.last_error_message,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "updated_at": row.updated_at,
    }


def _enrich_stage4_job_dict(job_obj: Any, row: RrugcStage2JobModel | None = None) -> dict[str, Any]:
    d = _as_dict(job_obj)
    jid = str(d.get("id") or getattr(row, "id", "") or "")
    has_out = bool(
        (getattr(row, "output_remote_file_id", None) if row is not None else None)
        or d.get("output_remote_file_id")
        or d.get("output_url")
    )
    if jid and has_out:
        d.setdefault("output_url", f"/api/v1/realistic-review-ugc/stage2-jobs/{jid}/output")
        d.setdefault(
            "preview_url",
            f"/api/v1/realistic-review-ugc/stage2-jobs/{jid}/output?thumbnail=true&size=512",
        )
    else:
        d.setdefault("output_url", None)
        d.setdefault("preview_url", None)
    ref_cnt = int(d.get("reference_count") or len(d.get("selected_candidate_ids") or []) or 0)
    if jid and ref_cnt > 0:
        d.setdefault("before_url", f"/api/v1/realistic-review-ugc/stage2-jobs/{jid}/reference-image")
        d.setdefault(
            "before_urls",
            [
                f"/api/v1/realistic-review-ugc/stage2-jobs/{jid}/reference-image?reference_index={idx}"
                for idx in range(min(ref_cnt, 8))
            ],
        )
    return d


def _enrich_generation_attempt_dict(
    att_obj: Any,
    row: RrugcGenerationAttemptModel | None = None,
) -> dict[str, Any]:
    d = _as_dict(att_obj)
    aid = str(d.get("id") or getattr(row, "id", "") or "")
    has_out = bool(
        (getattr(row, "output_remote_file_id", None) if row is not None else None)
        or d.get("output_remote_file_id")
    )
    d["output_url"] = (
        f"/api/v1/realistic-review-ugc/generation-attempts/{aid}/output"
        if (aid and has_out)
        else None
    )
    return d


def _enrich_product_video_dict(video_obj: Any) -> dict[str, Any]:
    d = dict(video_obj) if isinstance(video_obj, dict) else _as_dict(video_obj)
    vid = str(d.get("id") or "")
    ready = d.get("status") == "completed" and bool(d.get("output_asset_id"))
    d["video_url"] = (
        f"/api/v1/realistic-review-ugc/products-stage3/videos/{vid}/file"
        if (vid and ready)
        else None
    )
    return d


def execute_gatorhats_query(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _clamp_int, _require_tool_permission

    require_gatorhats_access(principal)
    dataset = str(arguments.get("dataset") or "overview").strip()
    if dataset not in GATORHATS_DATASETS:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported GatorHats dataset '{dataset}'.",
        )

    page = _clamp_int(arguments.get("page"), default=1, minimum=1, maximum=10000, field_name="page")
    page_size = _clamp_int(
        arguments.get("page_size"), default=25, minimum=1, maximum=100, field_name="page_size"
    )
    offset = (page - 1) * page_size
    query = str(arguments.get("query") or "").strip()
    status = str(arguments.get("status") or "").strip()
    sort_dir = str(arguments.get("sort_dir") or "desc").strip().lower()
    if sort_dir not in {"asc", "desc"}:
        raise McpToolExecutionError("invalid_arguments", "'sort_dir' must be 'asc' or 'desc'.")
    sort_by = str(arguments.get("sort_by") or "").strip()
    include_extra = bool(arguments.get("include_extra", True))
    tenant = principal.active_tenant_id
    settings = mcp_tools.get_settings()

    try:
        with mcp_tools.SessionLocal() as session:
            repo = RrugcRepository(session)
            non_tik_campaign = ~_tiktokshop_campaign_exists(tenant, RrugcCampaignModel.id)

            if dataset == "overview":
                kw_total = int(
                    session.scalar(
                        select(func.count(RrugcKeywordVolumeModel.id)).where(
                            RrugcKeywordVolumeModel.tenant_id == tenant
                        )
                    )
                    or 0
                )
                kw_picked = int(
                    session.scalar(
                        select(func.count(RrugcKeywordVolumeModel.id)).where(
                            RrugcKeywordVolumeModel.tenant_id == tenant,
                            RrugcKeywordVolumeModel.picked.is_(True),
                        )
                    )
                    or 0
                )
                signals_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcResearchSignalModel.status, func.count())
                        .where(RrugcResearchSignalModel.tenant_id == tenant)
                        .group_by(RrugcResearchSignalModel.status)
                    )
                }
                briefs_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcKeywordCreativeBriefModel.status, func.count())
                        .where(RrugcKeywordCreativeBriefModel.tenant_id == tenant)
                        .group_by(RrugcKeywordCreativeBriefModel.status)
                    )
                }
                kw_img_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcKeywordImageJobModel.status, func.count())
                        .where(RrugcKeywordImageJobModel.tenant_id == tenant)
                        .group_by(RrugcKeywordImageJobModel.status)
                    )
                }
                products_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcProductModel.status, func.count())
                        .where(RrugcProductModel.tenant_id == tenant)
                        .group_by(RrugcProductModel.status)
                    )
                }
                products_plans = int(
                    session.scalar(
                        select(func.count(RrugcSourcePlanModel.id)).where(
                            RrugcSourcePlanModel.tenant_id == tenant,
                            RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT,
                        )
                    )
                    or 0
                )
                reviews_plans = int(
                    session.scalar(
                        select(func.count(RrugcSourcePlanModel.id)).where(
                            RrugcSourcePlanModel.tenant_id == tenant,
                            RrugcSourcePlanModel.root_folder_id == RRUGC_SOURCE_ROOT_FOLDER_ID,
                        )
                    )
                    or 0
                )
                ecom_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcEcommerceJobModel.status, func.count())
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcEcommerceJobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcEcommerceJobModel.tenant_id == tenant,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                        )
                        .group_by(RrugcEcommerceJobModel.status)
                    )
                }
                colorways_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcColorwayJobModel.status, func.count())
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcColorwayJobModel.tenant_id == tenant,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                        )
                        .group_by(RrugcColorwayJobModel.status)
                    )
                }
                campaigns_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcCampaignModel.status, func.count())
                        .where(RrugcCampaignModel.tenant_id == tenant, non_tik_campaign)
                        .group_by(RrugcCampaignModel.status)
                    )
                }
                candidates_total = int(
                    session.scalar(
                        select(func.count(RrugcCandidateModel.id))
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcCandidateModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(RrugcCandidateModel.tenant_id == tenant, non_tik_campaign)
                    )
                    or 0
                )
                stage4_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcStage2JobModel.status, func.count())
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcStage2JobModel.tenant_id == tenant,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                            RrugcStage2JobModel.skill_name != TIKTOKSHOP_APPAREL_SKILL,
                        )
                        .group_by(RrugcStage2JobModel.status)
                    )
                }
                stage5_by_status = {
                    st: int(cnt)
                    for st, cnt in session.execute(
                        select(RrugcStage3AnalysisModel.status, func.count())
                        .join(
                            RrugcStage2JobModel,
                            (RrugcStage2JobModel.id == RrugcStage3AnalysisModel.stage2_job_id)
                            & (RrugcStage2JobModel.tenant_id == tenant),
                        )
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcStage3AnalysisModel.tenant_id == tenant,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                        )
                        .group_by(RrugcStage3AnalysisModel.status)
                    )
                }
                cap_stack_total = int(
                    session.scalar(
                        select(func.count(RrugcCapStackImageModel.id)).where(
                            RrugcCapStackImageModel.tenant_id == tenant
                        )
                    )
                    or 0
                )
                scout_agents_count = int(
                    session.scalar(
                        select(func.count(RrugcScoutAgentModel.id)).where(
                            RrugcScoutAgentModel.tenant_id == tenant,
                            RrugcScoutAgentModel.workspace == "gatorhats",
                            RrugcScoutAgentModel.archived_at.is_(None),
                        )
                    )
                    or 0
                )
                stage4_ctrl = session.get(RrugcStage4QueueControlModel, tenant)
                health_info = None
                media_storage_info = None
                if include_extra:
                    try:
                        health_info = rrugc_router.rrugc_health(principal=principal)
                    except Exception:
                        health_info = None
                    try:
                        media_storage_info = rrugc_router.rrugc_media_storage_status(
                            principal=principal
                        )
                    except Exception:
                        media_storage_info = None
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "overview",
                            "workspace": "gatorhats",
                            "tenant_id": tenant,
                            "stage0_keywords_and_research": {
                                "total_keywords": kw_total,
                                "picked_keywords": kw_picked,
                                "research_signals_by_status": signals_by_status,
                                "creative_briefs_by_status": briefs_by_status,
                            },
                            "products_workflow": {
                                "products_by_status": products_by_status,
                                "stage1_keyword_image_jobs_by_status": kw_img_by_status,
                                "stage2_selected_designs": products_plans,
                                "stage2_ecommerce_jobs_by_status": ecom_by_status,
                                "colorway_jobs_by_status": colorways_by_status,
                            },
                            "reviews_workflow": {
                                "reviews_source_plans": reviews_plans,
                                "campaigns_by_status": campaigns_by_status,
                                "total_candidates": candidates_total,
                                "stage4_jobs_by_status": stage4_by_status,
                                "stage4_queue_paused": bool(stage4_ctrl.paused) if stage4_ctrl else False,
                                "stage5_analyses_by_status": stage5_by_status,
                            },
                            "libraries_and_agents": {
                                "cap_stack_images": cap_stack_total,
                                "gatorhats_scout_agents": scout_agents_count,
                                "typography_v2_enabled": typography_router._tenant_can_use_v2(tenant),
                                "has_typography_read_permission": (
                                    "typography_reference.read" in principal.effective_permissions
                                ),
                            },
                            "health": health_info,
                            "media_storage_status": media_storage_info,
                        }
                    )
                )

            if dataset == "keywords":
                kw_sub = str(arguments.get("sub_type") or "list").strip().lower()
                if kw_sub in {"suggestions", "suggest"}:
                    res = rrugc_router.suggest_keyword_analysis(
                        q=query,
                        limit=min(page_size, 25),
                        session=session,
                        principal=principal,
                    )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "keywords",
                                "sub_type": "suggestions",
                                **_as_dict(res),
                            }
                        )
                    )
                if kw_sub == "search_intelligence":
                    res = rrugc_router.get_keyword_search_intelligence(
                        session=session,
                        principal=principal,
                    )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "keywords",
                                "sub_type": "search_intelligence",
                                **_as_dict(res),
                            }
                        )
                    )
                if kw_sub != "list":
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'keywords' must be list, suggestions, or search_intelligence.",
                    )
                usage = str(arguments.get("usage") or "all").strip()
                tail = str(arguments.get("tail") or "all").strip()
                volume = str(arguments.get("volume") or "all").strip()
                opportunity = str(arguments.get("opportunity") or "all").strip()
                suggested_only = bool(arguments.get("suggested_only", False))
                allowed_sorts = {
                    "keyword",
                    "trend",
                    "platform",
                    "agent",
                    "search_volume",
                    "three_month_change",
                    "yoy_change",
                    "competition",
                    "cpc",
                    "high_cpc",
                    "trademark",
                    "created_at",
                    "fetched_at",
                    "opportunity",
                }
                kw_sort = sort_by if sort_by in allowed_sorts else "search_volume"
                res = rrugc_router.list_keyword_analysis(
                    page=page,
                    page_size=page_size,
                    query=query,
                    usage=usage,
                    tail=tail,
                    volume=volume,
                    suggested_only=suggested_only,
                    opportunity=opportunity,
                    sort_by=kw_sort,
                    sort_dir=sort_dir,
                    session=session,
                    principal=principal,
                )
                kw_payload = _as_dict(res)
                kw_items = kw_payload.get("items") if isinstance(kw_payload.get("items"), list) else []
                kw_ids = [str(it["id"]) for it in kw_items if isinstance(it, dict) and it.get("id")]
                if kw_ids:
                    best_job_by_kw: dict[str, RrugcKeywordImageJobModel] = {}
                    for jrow in session.scalars(
                        select(RrugcKeywordImageJobModel)
                        .where(
                            RrugcKeywordImageJobModel.tenant_id == tenant,
                            RrugcKeywordImageJobModel.keyword_id.in_(kw_ids),
                        )
                        .order_by(
                            RrugcKeywordImageJobModel.output_remote_file_id.is_(None).asc(),
                            desc(RrugcKeywordImageJobModel.created_at),
                        )
                    ):
                        best_job_by_kw.setdefault(jrow.keyword_id, jrow)
                    s1_job_ids = [j.id for j in best_job_by_kw.values()]
                    vers_by_job: dict[str, list[str]] = {}
                    if s1_job_ids:
                        for vrow in session.scalars(
                            select(RrugcImageOutputVersionModel)
                            .where(
                                RrugcImageOutputVersionModel.tenant_id == tenant,
                                RrugcImageOutputVersionModel.stage == "stage1",
                                RrugcImageOutputVersionModel.job_id.in_(s1_job_ids),
                            )
                            .order_by(RrugcImageOutputVersionModel.version.asc())
                        ):
                            vers_by_job.setdefault(vrow.job_id, []).append(
                                f"/api/v1/realistic-review-ugc/generation-jobs/stage1/{vrow.job_id}/outputs/{vrow.version}"
                            )
                    for it in kw_items:
                        if not isinstance(it, dict):
                            continue
                        j = best_job_by_kw.get(str(it.get("id") or ""))
                        primary_out = (
                            f"/api/v1/realistic-review-ugc/keyword-images/jobs/{j.id}/output"
                            if j is not None and j.output_remote_file_id
                            else None
                        )
                        ver_urls = vers_by_job.get(j.id, []) if j is not None else []
                        if not ver_urls and primary_out:
                            ver_urls = [primary_out]
                        it["stage1_job_id"] = j.id if j is not None else None
                        it["stage1_status"] = j.status if j is not None else None
                        it["stage1_output_url"] = primary_out
                        it["stage1_image_urls"] = ver_urls
                return bounded(sanitize_mcp_payload({"dataset": "keywords", **kw_payload}))

            if dataset == "research_signals":
                sig_status = status if status in {"pending", "approved", "rejected", "all"} else "all"
                conds = [RrugcResearchSignalModel.tenant_id == tenant]
                if sig_status != "all":
                    conds.append(RrugcResearchSignalModel.status == sig_status)
                if query:
                    conds.append(
                        or_(
                            RrugcResearchSignalModel.title.ilike(f"%{query[:160]}%"),
                            RrugcResearchSignalModel.keyword.ilike(f"%{query[:160]}%"),
                            RrugcResearchSignalModel.channel.ilike(f"%{query[:80]}%"),
                        )
                    )
                total = int(
                    session.scalar(
                        select(func.count(RrugcResearchSignalModel.id)).where(*conds)
                    )
                    or 0
                )
                rows = list(
                    session.scalars(
                        select(RrugcResearchSignalModel)
                        .where(*conds)
                        .order_by(desc(RrugcResearchSignalModel.created_at), RrugcResearchSignalModel.id)
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                auto_status = None
                export_data = None
                try:
                    auto_status = research_router.get_auto_discover_status(
                        session=session, principal=principal
                    )
                    if include_extra:
                        export_data = research_router.export_research_keywords(
                            session=session, principal=principal
                        )
                except HTTPException:
                    pass
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "research_signals",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "auto_discover_status": auto_status,
                            "items": [
                                {
                                    "id": r.id,
                                    "source": r.source,
                                    "channel": r.channel,
                                    "url": r.url,
                                    "title": r.title,
                                    "excerpt": r.excerpt,
                                    "status": r.status,
                                    "keyword": r.keyword,
                                    "created_at": r.created_at,
                                    "reviewed_at": r.reviewed_at,
                                }
                                for r in rows
                            ],
                            "stage0_approved_export": export_data,
                        }
                    )
                )

            if dataset == "creative_briefs":
                conds = [RrugcKeywordCreativeBriefModel.tenant_id == tenant]
                if status and status != "all":
                    conds.append(RrugcKeywordCreativeBriefModel.status == status[:20])
                if query:
                    conds.append(RrugcKeywordVolumeModel.keyword.ilike(f"%{query[:160]}%"))
                stmt = (
                    select(RrugcKeywordCreativeBriefModel, RrugcKeywordVolumeModel)
                    .join(
                        RrugcKeywordVolumeModel,
                        (RrugcKeywordVolumeModel.id == RrugcKeywordCreativeBriefModel.keyword_id)
                        & (RrugcKeywordVolumeModel.tenant_id == tenant),
                    )
                    .where(*conds)
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                pairs = session.execute(
                    stmt.order_by(
                        desc(RrugcKeywordCreativeBriefModel.updated_at),
                        RrugcKeywordCreativeBriefModel.id,
                    )
                    .offset(offset)
                    .limit(page_size)
                ).all()
                v3_status = creative_brief_router.creative_v3_generation_status(principal=principal)
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "creative_briefs",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "creative_engine_v3": v3_status,
                            "items": [
                                {
                                    "id": b.id,
                                    "keyword_id": b.keyword_id,
                                    "keyword": kw.keyword,
                                    "search_volume": kw.search_volume,
                                    "picked": kw.picked,
                                    "prompt_version": b.prompt_version,
                                    "status": b.status,
                                    "brief": b.brief_json,
                                    "last_error_code": b.last_error_code,
                                    "created_at": b.created_at,
                                    "completed_at": b.completed_at,
                                    "updated_at": b.updated_at,
                                }
                                for b, kw in pairs
                            ],
                        }
                    )
                )

            if dataset == "keyword_images":
                ki_status = (
                    status
                    if status in {"all", "not_run", "queued", "running", "completed", "failed"}
                    else "all"
                )
                ki_sort = (
                    sort_by
                    if sort_by in {"keyword", "search_volume", "picked_at", "duration", "finished_at"}
                    else "finished_at"
                )
                res = KeywordImageService(session).list_used(
                    tenant_id=tenant,
                    page=page,
                    page_size=page_size,
                    q=query,
                    status=ki_status,
                    sort_by=ki_sort,
                    sort_dir=sort_dir,
                )
                ki_payload = _as_dict(res)
                ki_items = ki_payload.get("items") if isinstance(ki_payload.get("items"), list) else []
                ki_job_ids = [
                    str(it["job_id"])
                    for it in ki_items
                    if isinstance(it, dict) and it.get("job_id")
                ]
                all_vers_by_job: dict[str, list[str]] = {}
                if ki_job_ids:
                    for vrow in session.scalars(
                        select(RrugcImageOutputVersionModel)
                        .where(
                            RrugcImageOutputVersionModel.tenant_id == tenant,
                            RrugcImageOutputVersionModel.stage == "stage1",
                            RrugcImageOutputVersionModel.job_id.in_(ki_job_ids),
                        )
                        .order_by(RrugcImageOutputVersionModel.version.asc())
                    ):
                        all_vers_by_job.setdefault(vrow.job_id, []).append(
                            f"/api/v1/realistic-review-ugc/generation-jobs/stage1/{vrow.job_id}/outputs/{vrow.version}"
                        )
                for it in ki_items:
                    if not isinstance(it, dict):
                        continue
                    jid = str(it.get("job_id") or "")
                    out_u = it.get("output_url")
                    it["thumbnail_url"] = f"{out_u}?thumbnail=true&size=512" if out_u else None
                    ver_urls = all_vers_by_job.get(jid, [])
                    if not ver_urls and out_u:
                        ver_urls = [str(out_u)]
                    it["output_urls"] = ver_urls
                return bounded(sanitize_mcp_payload({"dataset": "keyword_images", **ki_payload}))

            if dataset == "products":
                include_archived = status in {"all", "archived"}
                products = repo.list_products(tenant, include_archived=include_archived)
                if status == "archived":
                    products = [p for p in products if p.status == "archived" or p.archived_at is not None]
                if query:
                    needle = query.casefold()
                    products = [
                        p
                        for p in products
                        if needle in (p.name or "").casefold()
                        or needle in (p.sku or "").casefold()
                        or needle in (p.brand or "").casefold()
                    ]
                total = len(products)
                page_rows = products[offset : offset + page_size]
                prod_ids = [p.id for p in page_rows]
                ref_urls_by_prod: dict[str, list[str]] = {}
                if prod_ids:
                    for pref in session.scalars(
                        select(RrugcProductReferenceModel)
                        .where(
                            RrugcProductReferenceModel.tenant_id == tenant,
                            RrugcProductReferenceModel.product_id.in_(prod_ids),
                            RrugcProductReferenceModel.archived_at.is_(None),
                            RrugcProductReferenceModel.remote_file_id.is_not(None),
                        )
                        .order_by(
                            RrugcProductReferenceModel.view_type.asc(),
                            desc(RrugcProductReferenceModel.version),
                        )
                    ):
                        ref_urls_by_prod.setdefault(pref.product_id, []).append(
                            f"/api/v1/realistic-review-ugc/products/{pref.product_id}/references/{pref.id}/image"
                        )
                serialized = []
                for p in page_rows:
                    p_dict = _as_dict(rrugc_router._product(repo, p))
                    r_urls = ref_urls_by_prod.get(p.id, [])
                    p_dict["primary_image_url"] = r_urls[0] if r_urls else (
                        p_dict["source_images"][0]
                        if isinstance(p_dict.get("source_images"), list) and p_dict["source_images"]
                        else None
                    )
                    p_dict["reference_image_urls"] = r_urls
                    serialized.append(p_dict)
                extra: dict[str, Any] = {}
                if include_extra:
                    front_bp = session.get(RrugcFrontPlacementSettingModel, tenant)
                    tq_bps = list(
                        session.scalars(
                            select(RrugcThreeQuarterPlacementSettingModel)
                            .where(RrugcThreeQuarterPlacementSettingModel.tenant_id == tenant)
                            .order_by(RrugcThreeQuarterPlacementSettingModel.color_key)
                        )
                    )
                    extra["hat_stock_catalog"] = list_stock(settings)
                    extra["front_placement_blueprint"] = (
                        {
                            "guide_left": front_bp.guide_left,
                            "guide_top": front_bp.guide_top,
                            "guide_width": front_bp.guide_width,
                            "guide_height": front_bp.guide_height,
                            "upper_line": front_bp.upper_line,
                            "lower_line": front_bp.lower_line,
                            "revision": front_bp.revision,
                            "updated_at": front_bp.updated_at,
                        }
                        if front_bp
                        else None
                    )
                    extra["three_quarter_placement_blueprints"] = [
                        {
                            "color_key": row.color_key,
                            "corners": row.corners_json,
                            "revision": row.revision,
                            "updated_at": row.updated_at,
                        }
                        for row in tq_bps
                    ]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "products",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": serialized,
                            **extra,
                        }
                    )
                )

            if dataset == "source_plans":
                workflow = str(arguments.get("workflow") or "reviews").strip().lower()
                cw_workflow = "products" if workflow == "products" else "reviews"
                colorway_sources = bool(arguments.get("colorway_sources", False)) or workflow == "products"
                folder_path = arguments.get("folder_path")
                sp_sort = (
                    sort_by
                    if sort_by
                    in {
                        "source",
                        "updated",
                        "analyzed",
                        "group_size",
                        "status",
                        "progress",
                        "refs",
                        "active_jobs",
                        "outputs",
                    }
                    else "source"
                )
                plans_res = rrugc_router.get_source_plans(
                    page=page,
                    page_size=page_size,
                    q=query or None,
                    sort_by=sp_sort,
                    sort_dir=sort_dir,
                    stage2_only=False,
                    source_prefix=None,
                    folder_path=str(folder_path) if folder_path is not None else None,
                    colorway_sources=colorway_sources,
                    colorway_workflow=cw_workflow,
                    workspace="gatorhats",
                    session=session,
                    principal=principal,
                )
                folders = (
                    rrugc_router.get_source_plan_folders(
                        workspace="gatorhats", session=session, principal=principal
                    )
                    if include_extra and not colorway_sources
                    else None
                )
                plans_dict = _as_dict(plans_res)
                for sp_item in plans_dict.get("items") or []:
                    if isinstance(sp_item, dict) and sp_item.get("id"):
                        sp_item.setdefault(
                            "source_image_url",
                            f"/api/v1/realistic-review-ugc/source-plans/{sp_item['id']}/image",
                        )
                        for member in sp_item.get("source_group_images") or []:
                            if isinstance(member, dict) and member.get("id"):
                                member.setdefault(
                                    "source_image_url",
                                    f"/api/v1/realistic-review-ugc/source-plans/{member['id']}/image",
                                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "source_plans",
                            "workspace": "gatorhats",
                            "workflow": cw_workflow,
                            "colorway_sources": colorway_sources,
                            "folders": folders,
                            **plans_dict,
                        }
                    )
                )

            if dataset == "ecommerce_jobs":
                ec_sub = str(arguments.get("sub_type") or "list").strip().lower()
                source_plan_id = str(arguments.get("source_plan_id") or "").strip()
                color_key = str(arguments.get("color_key") or "").strip()
                if ec_sub in {"readiness", "ugc_scout_gallery"}:
                    if source_plan_id:
                        gh_plan = session.scalar(
                            select(RrugcSourcePlanModel.id).where(
                                RrugcSourcePlanModel.tenant_id == tenant,
                                RrugcSourcePlanModel.id == source_plan_id,
                                source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                            )
                        )
                        if gh_plan is None:
                            raise McpToolExecutionError(
                                "item_not_found",
                                f"GatorHats source plan '{source_plan_id}' not found.",
                            )
                    if ec_sub == "ugc_scout_gallery":
                        if not source_plan_id:
                            raise McpToolExecutionError(
                                "invalid_arguments",
                                "sub_type='ugc_scout_gallery' requires 'source_plan_id'.",
                            )
                        gallery = rrugc_router.ugc_scout_gallery(
                            source_plan_id=source_plan_id,
                            session=session,
                            principal=principal,
                        )
                        return bounded(
                            sanitize_mcp_payload(
                                {
                                    "dataset": "ecommerce_jobs",
                                    "sub_type": "ugc_scout_gallery",
                                    "workspace": "gatorhats",
                                    **_as_dict(gallery),
                                }
                            )
                        )
                    eff_color = color_key or "natural-black"
                    pipeline_ready = rrugc_router.product_photo_pipeline_readiness(
                        session=session, principal=principal
                    )
                    input_ready = (
                        rrugc_router.ecommerce_input_readiness(
                            source_plan_id=source_plan_id,
                            color_key=eff_color,
                            session=session,
                            principal=principal,
                        )
                        if source_plan_id
                        else None
                    )
                    run_all_st = (
                        rrugc_router.ecommerce_run_all_status(
                            source_plan_id=source_plan_id,
                            color_key=eff_color,
                            session=session,
                            principal=principal,
                        )
                        if source_plan_id
                        else None
                    )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "ecommerce_jobs",
                                "sub_type": "readiness",
                                "workspace": "gatorhats",
                                "pipeline_readiness": pipeline_ready,
                                "input_readiness": input_ready,
                                "run_all_status": run_all_st,
                            }
                        )
                    )
                if ec_sub != "list":
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'ecommerce_jobs' must be list, readiness, or ugc_scout_gallery.",
                    )
                conds = [
                    RrugcEcommerceJobModel.tenant_id == tenant,
                    source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                ]
                if source_plan_id:
                    conds.append(RrugcEcommerceJobModel.source_plan_id == source_plan_id)
                if color_key:
                    conds.append(RrugcEcommerceJobModel.color_key == color_key)
                if status and status != "all":
                    conds.append(RrugcEcommerceJobModel.status == status)
                stmt = (
                    select(RrugcEcommerceJobModel)
                    .join(
                        RrugcSourcePlanModel,
                        (RrugcSourcePlanModel.id == RrugcEcommerceJobModel.source_plan_id)
                        & (RrugcSourcePlanModel.tenant_id == tenant),
                    )
                    .where(*conds)
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                rows = list(
                    session.scalars(
                        stmt.order_by(
                            desc(RrugcEcommerceJobModel.updated_at), RrugcEcommerceJobModel.id
                        )
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                run_all_conds = [
                    RrugcProductsRunAllModel.tenant_id == tenant,
                    source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                ]
                if source_plan_id:
                    run_all_conds.append(RrugcProductsRunAllModel.source_plan_id == source_plan_id)
                run_all_rows = list(
                    session.scalars(
                        select(RrugcProductsRunAllModel)
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcProductsRunAllModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(*run_all_conds)
                        .order_by(desc(RrugcProductsRunAllModel.updated_at))
                        .limit(25)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "ecommerce_jobs",
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": [_serialize_ecommerce_job(r) for r in rows],
                            "run_all_batches": [
                                {
                                    "id": b.id,
                                    "source_plan_id": b.source_plan_id,
                                    "source_revision": b.source_revision,
                                    "color_key": b.color_key,
                                    "status": b.status,
                                    "current_slot": b.current_slot,
                                    "error_code": b.error_code,
                                    "error_message": b.error_message,
                                    "created_at": b.created_at,
                                    "completed_at": b.completed_at,
                                    "updated_at": b.updated_at,
                                }
                                for b in run_all_rows
                            ],
                        }
                    )
                )

            if dataset == "colorways":
                cw_sub = str(arguments.get("sub_type") or "list").strip().lower()
                workflow = str(arguments.get("workflow") or "all").strip().lower()
                if cw_sub == "readiness":
                    ready = rrugc_router.colorway_readiness(
                        workflow="products" if workflow == "products" else "reviews",
                        session=session,
                        principal=principal,
                    )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "colorways",
                                "sub_type": "readiness",
                                "workspace": "gatorhats",
                                **_as_dict(ready),
                            }
                        )
                    )
                if cw_sub != "list":
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'colorways' must be list or readiness.",
                    )
                source_plan_id = str(arguments.get("source_plan_id") or "").strip()
                color_key = str(arguments.get("color_key") or "").strip()
                conds = [
                    RrugcColorwayJobModel.tenant_id == tenant,
                    source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                ]
                if workflow == "products":
                    conds.append(RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT)
                elif workflow == "reviews":
                    conds.append(RrugcSourcePlanModel.root_folder_id == RRUGC_SOURCE_ROOT_FOLDER_ID)
                if source_plan_id:
                    conds.append(RrugcColorwayJobModel.source_plan_id == source_plan_id)
                if color_key:
                    conds.append(RrugcColorwayJobModel.color_key == color_key)
                if status and status != "all":
                    conds.append(RrugcColorwayJobModel.status == status)
                stmt = (
                    select(RrugcColorwayJobModel)
                    .join(
                        RrugcSourcePlanModel,
                        (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                        & (RrugcSourcePlanModel.tenant_id == tenant),
                    )
                    .where(*conds)
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                rows = list(
                    session.scalars(
                        stmt.order_by(
                            desc(RrugcColorwayJobModel.updated_at), RrugcColorwayJobModel.id
                        )
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                readiness = (
                    ColorwayService(session).readiness(
                        workflow="products" if workflow == "products" else "reviews"
                    )
                    if include_extra
                    else None
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "colorways",
                            "workspace": "gatorhats",
                            "workflow": workflow,
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "readiness": readiness,
                            "items": [_serialize_colorway_job(r) for r in rows],
                        }
                    )
                )

            if dataset == "products_videos":
                source_plan_id = str(arguments.get("source_plan_id") or "").strip()
                conds = [
                    VideoGenerationRunModel.tenant_id == tenant,
                    RrugcSourcePlanModel.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT,
                ]
                if source_plan_id:
                    conds.append(RrugcColorwayJobModel.source_plan_id == source_plan_id)
                if status and status != "all":
                    conds.append(VideoGenerationRunModel.status == status)
                stmt = (
                    select(VideoGenerationRunModel)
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
                    .where(*conds)
                    .distinct()
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                runs = list(
                    session.scalars(
                        stmt.order_by(desc(VideoGenerationRunModel.created_at))
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "products_videos",
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": [
                                _enrich_product_video_dict(products_video_stage._response(r))
                                for r in runs
                            ],
                        }
                    )
                )

            if dataset == "campaigns":
                conds = [RrugcCampaignModel.tenant_id == tenant, non_tik_campaign]
                if status and status != "all":
                    conds.append(RrugcCampaignModel.status == status)
                product_id = str(arguments.get("product_id") or "").strip()
                if product_id:
                    conds.append(RrugcCampaignModel.product_id == product_id)
                if query:
                    conds.append(
                        or_(
                            RrugcCampaignModel.name.ilike(f"%{query[:160]}%"),
                            RrugcCampaignModel.query.ilike(f"%{query[:160]}%"),
                        )
                    )
                total = int(
                    session.scalar(select(func.count(RrugcCampaignModel.id)).where(*conds)) or 0
                )
                rows = list(
                    session.scalars(
                        select(RrugcCampaignModel)
                        .where(*conds)
                        .order_by(desc(RrugcCampaignModel.updated_at), RrugcCampaignModel.id)
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "campaigns",
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": [rrugc_router._campaign(repo, r) for r in rows],
                        }
                    )
                )

            if dataset == "candidates":
                campaign_id = str(arguments.get("campaign_id") or "").strip()
                label = str(arguments.get("label") or "all").strip()
                conds = [RrugcCandidateModel.tenant_id == tenant, non_tik_campaign]
                if campaign_id:
                    conds.append(RrugcCandidateModel.campaign_id == campaign_id)
                if status and status != "all":
                    conds.append(RrugcCandidateModel.status == status)
                if label == "pending":
                    conds.append(RrugcCandidateModel.ai_manual_label.is_(None))
                elif label != "all":
                    conds.append(RrugcCandidateModel.ai_manual_label == label)
                if query:
                    conds.append(
                        or_(
                            RrugcCandidateModel.alt_text.ilike(f"%{query[:160]}%"),
                            RrugcCandidateModel.analysis_summary.ilike(f"%{query[:160]}%"),
                            RrugcCandidateModel.pin_url.ilike(f"%{query[:160]}%"),
                        )
                    )
                stmt = (
                    select(RrugcCandidateModel)
                    .join(
                        RrugcCampaignModel,
                        (RrugcCampaignModel.id == RrugcCandidateModel.campaign_id)
                        & (RrugcCampaignModel.tenant_id == tenant),
                    )
                    .where(*conds)
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                rows = list(
                    session.scalars(
                        stmt.order_by(
                            RrugcCandidateModel.final_score.desc().nulls_last(),
                            desc(RrugcCandidateModel.created_at),
                            RrugcCandidateModel.id,
                        )
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "candidates",
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": [rrugc_router._candidate(r) for r in rows],
                        }
                    )
                )

            if dataset == "stage4_jobs":
                s4_sub = str(arguments.get("sub_type") or "list").strip().lower()
                if s4_sub in {"active", "completions"}:
                    cursor = str(arguments.get("cursor") or "").strip() or None
                    fn = (
                        rrugc_router.list_stage4_active_jobs
                        if s4_sub == "active"
                        else rrugc_router.list_stage4_completions
                    )
                    res = fn(
                        cursor=cursor,
                        limit=page_size,
                        workspace="gatorhats",
                        session=session,
                        principal=principal,
                    )
                    s4_dict = _as_dict(res)
                    if isinstance(s4_dict.get("items"), list):
                        s4_dict["items"] = [
                            _enrich_stage4_job_dict(it) if isinstance(it, dict) else it
                            for it in s4_dict["items"]
                        ]
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "stage4_jobs",
                                "sub_type": s4_sub,
                                "workspace": "gatorhats",
                                **s4_dict,
                            }
                        )
                    )
                if s4_sub != "list":
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'stage4_jobs' must be list, active, or completions.",
                    )
                source_plan_id = str(arguments.get("source_plan_id") or "").strip()
                campaign_id = str(arguments.get("campaign_id") or "").strip()
                conds = [
                    RrugcStage2JobModel.tenant_id == tenant,
                    source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                    RrugcStage2JobModel.skill_name != TIKTOKSHOP_APPAREL_SKILL,
                ]
                if source_plan_id:
                    conds.append(RrugcStage2JobModel.source_plan_id == source_plan_id)
                if campaign_id:
                    conds.append(RrugcStage2JobModel.campaign_id == campaign_id)
                if status and status != "all":
                    conds.append(RrugcStage2JobModel.status == status)
                if query:
                    conds.append(
                        or_(
                            RrugcStage2JobModel.skill_name.ilike(f"%{query[:120]}%"),
                            RrugcSourcePlanModel.source_name.ilike(f"%{query[:160]}%"),
                        )
                    )
                stmt = (
                    select(RrugcStage2JobModel)
                    .join(
                        RrugcSourcePlanModel,
                        (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                        & (RrugcSourcePlanModel.tenant_id == tenant),
                    )
                    .where(*conds)
                )
                total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                rows = list(
                    session.scalars(
                        stmt.order_by(desc(RrugcStage2JobModel.created_at), RrugcStage2JobModel.id)
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                ctrl = session.get(RrugcStage4QueueControlModel, tenant)
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "stage4_jobs",
                            "workspace": "gatorhats",
                            "queue_paused": bool(ctrl.paused) if ctrl else False,
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": [
                                _enrich_stage4_job_dict(
                                    rrugc_router._stage2_job(r, current_user_id=principal.user_id),
                                    r,
                                )
                                for r in rows
                            ],
                        }
                    )
                )

            if dataset == "stage5_reviews":
                s5_sub = str(arguments.get("sub_type") or "list").strip().lower()
                if s5_sub == "loox_export":
                    resp = rrugc_router.export_stage5_loox_review_concepts(
                        format="csv",
                        workspace="gatorhats",
                        session=session,
                        principal=principal,
                    )
                    raw_csv = (
                        resp.body.decode("utf-8-sig")
                        if isinstance(getattr(resp, "body", None), (bytes, bytearray))
                        else str(getattr(resp, "body", "") or "")
                    )
                    reader = csv.DictReader(io.StringIO(raw_csv))
                    all_rows = list(reader)
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "stage5_reviews",
                                "sub_type": "loox_export",
                                "workspace": "gatorhats",
                                "total": len(all_rows),
                                "page": page,
                                "page_size": page_size,
                                "columns": list(reader.fieldnames or []),
                                "items": all_rows[offset : offset + page_size],
                            }
                        )
                    )
                if s5_sub != "list":
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'stage5_reviews' must be list or loox_export.",
                    )
                cursor = str(arguments.get("cursor") or "").strip() or None
                folder_path = arguments.get("folder_path")
                res = rrugc_router.list_stage3_review_groups(
                    limit=page_size,
                    page_size=page_size,
                    cursor=cursor,
                    folder_path=str(folder_path) if folder_path is not None else None,
                    workspace="gatorhats",
                    session=session,
                    principal=principal,
                )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "stage5_reviews",
                            "workspace": "gatorhats",
                            **_as_dict(res),
                        }
                    )
                )

            if dataset == "generation_and_delivery":
                sub = str(arguments.get("sub_type") or "attempts").strip().lower()
                campaign_id = str(arguments.get("campaign_id") or "").strip()
                if sub == "attempts":
                    conds = [RrugcGenerationAttemptModel.tenant_id == tenant, non_tik_campaign]
                    if campaign_id:
                        conds.append(RrugcGenerationAttemptModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcGenerationAttemptModel.status == status)
                    stmt = (
                        select(RrugcGenerationAttemptModel)
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcGenerationAttemptModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    rows = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcGenerationAttemptModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        _enrich_generation_attempt_dict(rrugc_router._generation_attempt(r), r)
                        for r in rows
                    ]
                elif sub == "supervisor_results":
                    conds = [RrugcSupervisorResultModel.tenant_id == tenant, non_tik_campaign]
                    if campaign_id:
                        conds.append(RrugcSupervisorResultModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcSupervisorResultModel.status == status)
                    stmt = (
                        select(RrugcSupervisorResultModel)
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcSupervisorResultModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    rows = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcSupervisorResultModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [rrugc_router._supervisor_result(repo, r) for r in rows]
                elif sub == "review_tasks":
                    conds = [RrugcReviewTaskModel.tenant_id == tenant, non_tik_campaign]
                    if campaign_id:
                        conds.append(RrugcReviewTaskModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcReviewTaskModel.status == status)
                    stmt = (
                        select(RrugcReviewTaskModel)
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcReviewTaskModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    rows = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcReviewTaskModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        {
                            "id": r.id,
                            "campaign_id": r.campaign_id,
                            "candidate_id": r.candidate_id,
                            "product_id": r.product_id,
                            "generation_attempt_id": r.generation_attempt_id,
                            "supervisor_result_id": r.supervisor_result_id,
                            "queue_reason": r.queue_reason,
                            "priority": r.priority,
                            "status": r.status,
                            "output_url": (
                                f"/api/v1/realistic-review-ugc/generation-attempts/{r.generation_attempt_id}/output"
                                if r.generation_attempt_id
                                else None
                            ),
                            "review_note": r.review_note,
                            "reviewed_at": r.reviewed_at,
                            "created_at": r.created_at,
                            "updated_at": r.updated_at,
                        }
                        for r in rows
                    ]
                elif sub == "exports":
                    conds = [RrugcExportModel.tenant_id == tenant, non_tik_campaign]
                    if campaign_id:
                        conds.append(RrugcExportModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcExportModel.status == status)
                    stmt = (
                        select(RrugcExportModel)
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcExportModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    rows = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcExportModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        {
                            **_as_dict(rrugc_router._export(r)),
                            "output_url": (
                                f"/api/v1/realistic-review-ugc/generation-attempts/{r.generation_attempt_id}/output"
                                if r.generation_attempt_id
                                else None
                            ),
                        }
                        for r in rows
                    ]
                elif sub == "deliveries":
                    conds = [RrugcDeliveryPackageModel.tenant_id == tenant, non_tik_campaign]
                    if campaign_id:
                        conds.append(RrugcDeliveryPackageModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcDeliveryPackageModel.status == status)
                    stmt = (
                        select(RrugcDeliveryPackageModel)
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcDeliveryPackageModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    pkgs = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcDeliveryPackageModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    dests = [
                        rrugc_router._delivery_destination(d)
                        for d in session.scalars(
                            select(RrugcDeliveryDestinationModel).where(
                                RrugcDeliveryDestinationModel.tenant_id == tenant
                            )
                        )
                    ]
                    pkg_ids = [p.id for p in pkgs]
                    items_by_pkg: dict[str, list[Any]] = {}
                    if pkg_ids:
                        for di in session.scalars(
                            select(RrugcDeliveryItemModel).where(
                                RrugcDeliveryItemModel.tenant_id == tenant,
                                RrugcDeliveryItemModel.package_id.in_(pkg_ids),
                            )
                        ):
                            items_by_pkg.setdefault(di.package_id, []).append(
                                rrugc_router._delivery_item(di)
                            )
                    events = [
                        rrugc_router._delivery_event(ev)
                        for ev in session.scalars(
                            select(RrugcDeliveryEventModel)
                            .where(
                                RrugcDeliveryEventModel.tenant_id == tenant,
                                or_(
                                    RrugcDeliveryEventModel.campaign_id.is_(None),
                                    ~_tiktokshop_campaign_exists(
                                        tenant, RrugcDeliveryEventModel.campaign_id
                                    ),
                                ),
                            )
                            .order_by(desc(RrugcDeliveryEventModel.created_at))
                            .limit(25)
                        )
                    ]
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "generation_and_delivery",
                                "sub_type": "deliveries",
                                "workspace": "gatorhats",
                                "total": total,
                                "page": page,
                                "page_size": page_size,
                                "destinations": dests,
                                "items": [
                                    {
                                        "id": p.id,
                                        "campaign_id": p.campaign_id,
                                        "destination_id": p.destination_id,
                                        "status": p.status,
                                        "export_count": p.export_count,
                                        "delivered_count": p.delivered_count,
                                        "failed_count": p.failed_count,
                                        "auto_retry_count": p.auto_retry_count,
                                        "items": items_by_pkg.get(p.id, []),
                                        "delivered_at": p.delivered_at,
                                        "created_at": p.created_at,
                                        "updated_at": p.updated_at,
                                    }
                                    for p in pkgs
                                ],
                                "recent_events": events,
                            }
                        )
                    )
                else:
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'generation_and_delivery' must be attempts, supervisor_results, review_tasks, exports, or deliveries.",
                    )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "generation_and_delivery",
                            "sub_type": sub,
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": items,
                        }
                    )
                )

            if dataset == "cap_stack":
                label = str(arguments.get("label") or "all").strip()
                caps_count = arguments.get("caps_count")
                if caps_count is not None:
                    caps_count = _clamp_int(
                        caps_count, default=2, minimum=1, maximum=50, field_name="caps_count"
                    )
                include_unverified = bool(arguments.get("include_unverified", False))
                vision_status = status if status else "all"
                if not include_unverified:
                    res = cap_stack_router.list_cap_stack(
                        q=query,
                        label=label,
                        caps_count=caps_count,
                        vision_status=vision_status,
                        page=page,
                        page_size=page_size,
                        session=session,
                        principal=principal,
                    )
                    return bounded(sanitize_mcp_payload({"dataset": "cap_stack", **res}))

                conds = [RrugcCapStackImageModel.tenant_id == tenant]
                if query:
                    conds.append(
                        or_(
                            RrugcCapStackImageModel.alt_text.ilike(f"%{query[:160]}%"),
                            RrugcCapStackImageModel.source_query.ilike(f"%{query[:160]}%"),
                        )
                    )
                if label == "pending":
                    conds.append(RrugcCapStackImageModel.manual_label.is_(None))
                elif label != "all":
                    conds.append(RrugcCapStackImageModel.manual_label == label)
                if vision_status != "all":
                    conds.append(RrugcCapStackImageModel.count_status == vision_status)
                if caps_count is not None:
                    eff_cnt = func.coalesce(
                        RrugcCapStackImageModel.manual_caps_count,
                        RrugcCapStackImageModel.caps_detected,
                    )
                    conds.append(eff_cnt == caps_count)
                total = int(
                    session.scalar(select(func.count(RrugcCapStackImageModel.id)).where(*conds)) or 0
                )
                rows = list(
                    session.scalars(
                        select(RrugcCapStackImageModel)
                        .where(*conds)
                        .order_by(desc(RrugcCapStackImageModel.created_at), RrugcCapStackImageModel.id)
                        .offset(offset)
                        .limit(page_size)
                    )
                )
                ctrl = session.get(RrugcCapStackControlModel, tenant)
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "cap_stack",
                            "include_unverified": True,
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "scout_enabled": bool(ctrl.enabled) if ctrl else False,
                            "items": [cap_stack_router.image_dict(r) for r in rows],
                        }
                    )
                )

            if dataset == "references_and_skills":
                sub = str(arguments.get("sub_type") or "reference_assets").strip().lower()
                campaign_id = str(arguments.get("campaign_id") or "").strip()
                if sub == "reference_assets":
                    conds = [
                        RrugcReferenceAssetModel.tenant_id == tenant,
                        or_(
                            RrugcReferenceAssetModel.source_campaign_id.is_(None),
                            ~_tiktokshop_campaign_exists(
                                tenant, RrugcReferenceAssetModel.source_campaign_id
                            ),
                        ),
                    ]
                    if campaign_id:
                        conds.append(RrugcReferenceAssetModel.source_campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcReferenceAssetModel.status == status)
                    if query:
                        conds.append(
                            RrugcReferenceAssetModel.original_filename.ilike(f"%{query[:160]}%")
                        )
                    total = int(
                        session.scalar(select(func.count(RrugcReferenceAssetModel.id)).where(*conds))
                        or 0
                    )
                    rows = list(
                        session.scalars(
                            select(RrugcReferenceAssetModel)
                            .where(*conds)
                            .order_by(desc(RrugcReferenceAssetModel.updated_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        {
                            **_as_dict(rrugc_router._reference_asset(r)),
                            "image_url": (
                                f"/api/v1/realistic-review-ugc/reference-assets/{r.id}/image"
                                if r.remote_file_id
                                else None
                            ),
                        }
                        for r in rows
                    ]
                elif sub == "reference_sets":
                    conds = [
                        RrugcReferenceSetModel.tenant_id == tenant,
                        or_(
                            RrugcReferenceSetModel.campaign_id.is_(None),
                            ~_tiktokshop_campaign_exists(tenant, RrugcReferenceSetModel.campaign_id),
                        ),
                    ]
                    if campaign_id:
                        conds.append(RrugcReferenceSetModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcReferenceSetModel.status == status)
                    total = int(
                        session.scalar(select(func.count(RrugcReferenceSetModel.id)).where(*conds))
                        or 0
                    )
                    rows = list(
                        session.scalars(
                            select(RrugcReferenceSetModel)
                            .where(*conds)
                            .order_by(desc(RrugcReferenceSetModel.updated_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = []
                    for r in rows:
                        rs_dict = _as_dict(rrugc_router._reference_set(repo, r))
                        for rs_item in rs_dict.get("items") or []:
                            if isinstance(rs_item, dict) and rs_item.get("reference_asset_id"):
                                rs_item["image_url"] = (
                                    f"/api/v1/realistic-review-ugc/reference-assets/{rs_item['reference_asset_id']}/image"
                                )
                        items.append(rs_dict)
                elif sub == "skills":
                    reg_rows = list(
                        session.scalars(
                            select(RrugcStage2SkillRegistryModel)
                            .where(
                                RrugcStage2SkillRegistryModel.tenant_id == tenant,
                                RrugcStage2SkillRegistryModel.deleted_at.is_(None),
                            )
                            .order_by(RrugcStage2SkillRegistryModel.skill_name)
                        )
                    )
                    defaults = {
                        d.stage: d.registry_id
                        for d in session.scalars(
                            select(RrugcStageSkillDefaultModel).where(
                                RrugcStageSkillDefaultModel.tenant_id == tenant
                            )
                        )
                    }
                    versions_by_reg: dict[str, list[dict[str, Any]]] = {}
                    for v in session.scalars(
                        select(RrugcStage2SkillVersionModel)
                        .where(RrugcStage2SkillVersionModel.tenant_id == tenant)
                        .order_by(RrugcStage2SkillVersionModel.version.asc())
                    ):
                        versions_by_reg.setdefault(v.registry_id, []).append(
                            {
                                "version": v.version,
                                "is_default": v.is_default,
                                "is_synced": v.is_synced,
                                "status": v.status,
                                "bundle_sha256": v.bundle_sha256,
                                "created_at": v.created_at,
                            }
                        )
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "references_and_skills",
                                "sub_type": "skills",
                                "stage_defaults": defaults,
                                "total": len(reg_rows),
                                "items": [
                                    {
                                        "id": r.id,
                                        "source": r.source,
                                        "skill_id": r.skill_id,
                                        "skill_name": r.skill_name,
                                        "display_name": r.display_name,
                                        "description": r.description,
                                        "note": r.note,
                                        "workflow": r.workflow,
                                        "enabled": r.enabled,
                                        "default_version": r.default_version,
                                        "latest_version": r.latest_version,
                                        "synced_version": r.synced_version,
                                        "sync_state": r.sync_state,
                                        "validation_status": r.validation_status,
                                        "versions": versions_by_reg.get(r.id, []),
                                        "updated_at": r.updated_at,
                                    }
                                    for r in reg_rows
                                ],
                            }
                        )
                    )
                elif sub == "scout_agents":
                    rows = list(
                        session.scalars(
                            select(RrugcScoutAgentModel)
                            .where(
                                RrugcScoutAgentModel.tenant_id == tenant,
                                RrugcScoutAgentModel.workspace == "gatorhats",
                            )
                            .order_by(desc(RrugcScoutAgentModel.created_at))
                        )
                    )
                    total = len(rows)
                    items = [
                        {
                            "id": a.id,
                            "name": a.name,
                            "workspace": a.workspace,
                            "status": a.status,
                            "active": a.active,
                            "client_version": a.client_version,
                            "machine_label": a.machine_label,
                            "last_error_code": a.last_error_code,
                            "last_seen_at": a.last_seen_at,
                            "created_at": a.created_at,
                            "archived_at": a.archived_at,
                        }
                        for a in rows[offset : offset + page_size]
                    ]
                elif sub == "scout_runs":
                    conds = [
                        RrugcScoutRunModel.tenant_id == tenant,
                        RrugcScoutAgentModel.workspace == "gatorhats",
                        non_tik_campaign,
                    ]
                    if campaign_id:
                        conds.append(RrugcScoutRunModel.campaign_id == campaign_id)
                    if status and status != "all":
                        conds.append(RrugcScoutRunModel.status == status)
                    stmt = (
                        select(RrugcScoutRunModel)
                        .join(
                            RrugcScoutAgentModel,
                            (RrugcScoutAgentModel.id == RrugcScoutRunModel.agent_id)
                            & (RrugcScoutAgentModel.tenant_id == tenant),
                        )
                        .join(
                            RrugcCampaignModel,
                            (RrugcCampaignModel.id == RrugcScoutRunModel.campaign_id)
                            & (RrugcCampaignModel.tenant_id == tenant),
                        )
                        .where(*conds)
                    )
                    total = int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
                    rows = list(
                        session.scalars(
                            stmt.order_by(desc(RrugcScoutRunModel.created_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        {
                            "id": r.id,
                            "campaign_id": r.campaign_id,
                            "agent_id": r.agent_id,
                            "status": r.status,
                            "query": r.query,
                            "target_count": r.target_count,
                            "submitted_count": r.submitted_count,
                            "created_count": r.created_count,
                            "existing_count": r.existing_count,
                            "keyword_stats": r.keyword_stats_json,
                            "last_error_code": r.last_error_code,
                            "started_at": r.started_at,
                            "completed_at": r.completed_at,
                        }
                        for r in rows
                    ]
                elif sub == "scout_queries":
                    conds = [RrugcScoutQueryModel.tenant_id == tenant]
                    if query:
                        conds.append(RrugcScoutQueryModel.query.ilike(f"%{query[:160]}%"))
                    total = int(
                        session.scalar(select(func.count(RrugcScoutQueryModel.id)).where(*conds)) or 0
                    )
                    rows = list(
                        session.scalars(
                            select(RrugcScoutQueryModel)
                            .where(*conds)
                            .order_by(desc(RrugcScoutQueryModel.updated_at))
                            .offset(offset)
                            .limit(page_size)
                        )
                    )
                    items = [
                        {
                            "id": qrow.id,
                            "query": qrow.query,
                            "lane": qrow.lane,
                            "source_keyword": qrow.source_keyword,
                            "completed_cycles": qrow.completed_cycles,
                            "failed_cycles": qrow.failed_cycles,
                            "scanned_pins": qrow.scanned_pins,
                            "found_quotes": qrow.found_quotes,
                            "new_keywords": qrow.new_keywords,
                            "duplicate_pins": qrow.duplicate_pins,
                            "last_searched_at": qrow.last_searched_at,
                        }
                        for qrow in rows
                    ]
                elif sub == "scout_metrics":
                    metrics = rrugc_router.list_scout_metrics(session=session, principal=principal)
                    return bounded(
                        sanitize_mcp_payload(
                            {
                                "dataset": "references_and_skills",
                                "sub_type": "scout_metrics",
                                **metrics,
                            }
                        )
                    )
                elif sub == "codex_configs":
                    rows = list(
                        session.scalars(
                            select(RrugcCodexAccountConfigModel)
                            .where(RrugcCodexAccountConfigModel.tenant_id == tenant)
                            .order_by(RrugcCodexAccountConfigModel.account_id)
                        )
                    )
                    total = len(rows)
                    items = [
                        {
                            "account_id": c.account_id,
                            "display_name": c.display_name,
                            "enabled": c.enabled,
                            "max_concurrent": c.max_concurrent,
                            "stages": c.stages_json,
                            "updated_at": c.updated_at,
                        }
                        for c in rows
                    ]
                else:
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type for 'references_and_skills' must be reference_assets, reference_sets, skills, scout_agents, scout_runs, scout_queries, scout_metrics, or codex_configs.",
                    )
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "dataset": "references_and_skills",
                            "sub_type": sub,
                            "workspace": "gatorhats",
                            "total": total,
                            "page": page,
                            "page_size": page_size,
                            "items": items,
                        }
                    )
                )

            # dataset == "typography"
            _require_tool_permission(principal, "typography_reference.read")
            if not typography_router._tenant_can_use_v2(tenant):
                return {
                    "dataset": "typography",
                    "enabled": False,
                    "items": [],
                    "total": 0,
                    "message": "Typography V2 is not enabled for this workspace.",
                }
            sub = str(arguments.get("sub_type") or "references").strip().lower()
            if sub == "pilot_shortlist":
                res = typography_router.list_g3_pilot_shortlist(session=session, principal=principal)
                return bounded(sanitize_mcp_payload({"dataset": "typography", "sub_type": sub, **res}))
            if sub == "style_lab_options":
                kw_arg = str(arguments.get("keyword_id") or query or "").strip()
                resolved_kw_id = (
                    resolve_gatorhats_keyword(session, tenant, kw_arg).id if kw_arg else None
                )
                res = typography_router.typography_style_lab_options(
                    selected_keyword_id=resolved_kw_id,
                    session=session,
                    principal=principal,
                )
                return bounded(
                    sanitize_mcp_payload({"dataset": "typography", "sub_type": sub, **_as_dict(res)})
                )
            if sub == "style_preview":
                kw_arg = str(arguments.get("keyword_id") or query or "").strip()
                ref_arg = str(arguments.get("reference_id") or "").strip()
                if not kw_arg or not ref_arg:
                    raise McpToolExecutionError(
                        "invalid_arguments",
                        "sub_type='style_preview' requires 'keyword_id' (or 'query') and 'reference_id'.",
                    )
                kw_row = resolve_gatorhats_keyword(session, tenant, kw_arg)
                preview_req = typography_router.TypographyPreviewRequest(
                    reference_id=ref_arg,
                    keyword_id=kw_row.id,
                )
                res = typography_router.preview_typography_style(
                    request=preview_req,
                    session=session,
                    principal=principal,
                )
                return bounded(
                    sanitize_mcp_payload({"dataset": "typography", "sub_type": sub, **_as_dict(res)})
                )
            if sub != "references":
                raise McpToolExecutionError(
                    "invalid_arguments",
                    "sub_type for 'typography' must be references, pilot_shortlist, style_lab_options, or style_preview.",
                )
            typo_status = (
                status if status in {"candidate", "approved", "rejected", "archived"} else None
            )
            res = typography_router.list_typography_references(
                status=typo_status,
                query=query[:100] if query else None,
                source_type=None,
                scope=None,
                style_role=None,
                my_uploads_only=False,
                sort="newest",
                limit=page_size,
                offset=offset,
                session=session,
                principal=principal,
            )
            for tref in res.get("items") or []:
                if isinstance(tref, dict) and tref.get("image_url"):
                    tref.setdefault("thumbnail_url", f"{tref['image_url']}?thumbnail=true&size=512")
            return bounded(sanitize_mcp_payload({"dataset": "typography", "sub_type": "references", **res}))
    except McpToolExecutionError:
        raise
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc


def execute_gatorhats_get_item(arguments: dict[str, Any], principal: CurrentPrincipal) -> dict[str, Any]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError, _require_tool_permission

    require_gatorhats_access(principal)
    item_type = str(arguments.get("item_type") or "").strip().lower()
    if item_type not in GATORHATS_ITEM_TYPES:
        raise McpToolExecutionError(
            "invalid_arguments",
            f"Unsupported GatorHats item_type '{item_type}'.",
        )
    item_id = str(arguments.get("item_id") or "").strip()
    if not item_id:
        raise McpToolExecutionError("invalid_arguments", "'item_id' must not be empty.")

    tenant = principal.active_tenant_id

    try:
        with mcp_tools.SessionLocal() as session:
            repo = RrugcRepository(session)

            if item_type == "keyword":
                row = resolve_gatorhats_keyword(session, tenant, item_id)
                kw_id = row.id
                detail = rrugc_router.get_keyword_analysis_detail(
                    keyword_id=kw_id, session=session, principal=principal
                )
                intelligence = rrugc_router.get_keyword_intelligence(
                    keyword_id=kw_id, session=session, principal=principal
                )
                brief = session.scalar(
                    select(RrugcKeywordCreativeBriefModel).where(
                        RrugcKeywordCreativeBriefModel.tenant_id == tenant,
                        RrugcKeywordCreativeBriefModel.keyword_id == kw_id,
                    )
                )
                v3_preview = None
                try:
                    v3_preview = creative_brief_router.creative_engine_v3_preview(
                        keyword_id=kw_id, session=session, principal=principal
                    )
                except HTTPException:
                    v3_preview = None
                typo_history = None
                if (
                    "typography_reference.read" in principal.effective_permissions
                    and typography_router._tenant_can_use_v2(tenant)
                ):
                    try:
                        typo_history = typography_router.typography_v2_saved_history(
                            keyword_id=kw_id, session=session, principal=principal
                        )
                    except HTTPException:
                        typo_history = None
                origins = list(
                    session.scalars(
                        select(RrugcKeywordAgentOriginModel)
                        .where(
                            RrugcKeywordAgentOriginModel.tenant_id == tenant,
                            RrugcKeywordAgentOriginModel.keyword_normalized == row.keyword_normalized,
                        )
                        .order_by(RrugcKeywordAgentOriginModel.first_seen_at.asc())
                    )
                )
                image_jobs = list(
                    session.scalars(
                        select(RrugcKeywordImageJobModel)
                        .where(
                            RrugcKeywordImageJobModel.tenant_id == tenant,
                            RrugcKeywordImageJobModel.keyword_id == kw_id,
                        )
                        .order_by(desc(RrugcKeywordImageJobModel.created_at))
                    )
                )
                job_ids = [j.id for j in image_jobs]
                versions_by_job: dict[str, list[dict[str, Any]]] = {}
                if job_ids:
                    for ver in session.scalars(
                        select(RrugcImageOutputVersionModel)
                        .where(
                            RrugcImageOutputVersionModel.tenant_id == tenant,
                            RrugcImageOutputVersionModel.stage == "stage1",
                            RrugcImageOutputVersionModel.job_id.in_(job_ids),
                        )
                        .order_by(RrugcImageOutputVersionModel.version.asc())
                    ):
                        versions_by_job.setdefault(ver.job_id, []).append(
                            {
                                "id": ver.id,
                                "version": ver.version,
                                "output_name": ver.output_name,
                                "front_design_size": ver.front_design_size,
                                "font_info": ver.font_info_json,
                                "content_type": ver.content_type,
                                "size_bytes": ver.size_bytes,
                                "width": ver.width,
                                "height": ver.height,
                                "output_url": f"/api/v1/realistic-review-ugc/generation-jobs/stage1/{ver.job_id}/outputs/{ver.version}",
                                "thumbnail_url": (
                                    f"/api/v1/realistic-review-ugc/generation-jobs/stage1/{ver.job_id}/outputs/{ver.version}?thumbnail=true&size=512"
                                ),
                                "created_at": ver.created_at,
                            }
                        )
                if isinstance(typo_history, dict) and isinstance(typo_history.get("items"), list):
                    for th_item in typo_history["items"]:
                        if isinstance(th_item, dict) and th_item.get("version") is not None:
                            th_item["output_url"] = (
                                f"/api/v1/realistic-review-ugc/typography/history/{kw_id}/outputs/{th_item['version']}"
                            )
                kw_detail_dict = _as_dict(detail)
                collected_urls: list[str] = []
                for j in image_jobs:
                    j_vers = versions_by_job.get(j.id, [])
                    if j_vers:
                        for v_entry in j_vers:
                            u = v_entry.get("output_url")
                            if isinstance(u, str) and u not in collected_urls:
                                collected_urls.append(u)
                    elif j.output_remote_file_id:
                        u = f"/api/v1/realistic-review-ugc/keyword-images/jobs/{j.id}/output"
                        if u not in collected_urls:
                            collected_urls.append(u)
                if isinstance(typo_history, dict):
                    for th_item in typo_history.get("items") or []:
                        if isinstance(th_item, dict) and isinstance(th_item.get("output_url"), str):
                            if th_item["output_url"] not in collected_urls:
                                collected_urls.append(th_item["output_url"])
                src_img = kw_detail_dict.get("source_image_url")
                if isinstance(src_img, str) and src_img and src_img not in collected_urls:
                    collected_urls.append(src_img)
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "keyword",
                            "workspace": "gatorhats",
                            "image_urls": collected_urls,
                            "keyword": kw_detail_dict,
                            "intelligence": intelligence,
                            "creative_brief": (
                                {
                                    "id": brief.id,
                                    "status": brief.status,
                                    "prompt_version": brief.prompt_version,
                                    "brief": brief.brief_json,
                                    "last_error_code": brief.last_error_code,
                                    "completed_at": brief.completed_at,
                                    "updated_at": brief.updated_at,
                                }
                                if brief
                                else None
                            ),
                            "creative_v3_preview": v3_preview,
                            "typography_v2_saved_history": typo_history,
                            "agent_origins": [
                                {
                                    "agent_key": o.agent_key,
                                    "agent_name": o.agent_name,
                                    "source_platform": o.source_platform,
                                    "source_channel": o.source_channel,
                                    "source_url": o.source_url,
                                    "first_seen_at": o.first_seen_at,
                                }
                                for o in origins
                            ],
                            "stage1_image_jobs": [
                                {
                                    **_serialize_keyword_image_job(j),
                                    "versions": versions_by_job.get(j.id, []),
                                }
                                for j in image_jobs
                            ],
                        }
                    )
                )

            if item_type == "product":
                prod = repo.get_product(tenant, item_id)
                if prod is None:
                    raise McpToolExecutionError("item_not_found", f"Product '{item_id}' not found.")
                prod_view = _as_dict(rrugc_router._product(repo, prod))
                refs = []
                active_ref_urls: list[str] = []
                for r in repo.list_product_references(tenant, item_id, include_archived=True):
                    r_dict = _as_dict(rrugc_router._product_reference(r))
                    r_img = (
                        f"/api/v1/realistic-review-ugc/products/{r.product_id}/references/{r.id}/image"
                        if r.remote_file_id
                        else None
                    )
                    r_dict["image_url"] = r_img
                    if r_img and r.archived_at is None:
                        active_ref_urls.append(r_img)
                    refs.append(r_dict)
                prod_view["reference_image_urls"] = active_ref_urls
                prod_view["primary_image_url"] = active_ref_urls[0] if active_ref_urls else (
                    prod_view["source_images"][0]
                    if isinstance(prod_view.get("source_images"), list) and prod_view["source_images"]
                    else None
                )
                linked_campaigns = [
                    rrugc_router._campaign(repo, c)
                    for c in session.scalars(
                        select(RrugcCampaignModel).where(
                            RrugcCampaignModel.tenant_id == tenant,
                            RrugcCampaignModel.product_id == item_id,
                            ~_tiktokshop_campaign_exists(tenant, RrugcCampaignModel.id),
                        )
                    )
                ]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "product",
                            "workspace": "gatorhats",
                            "product": prod_view,
                            "references": refs,
                            "linked_campaigns": linked_campaigns,
                        }
                    )
                )

            if item_type == "source_plan":
                plan = session.scalar(
                    select(RrugcSourcePlanModel).where(
                        RrugcSourcePlanModel.tenant_id == tenant,
                        RrugcSourcePlanModel.id == item_id,
                        source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                    )
                )
                if plan is None:
                    raise McpToolExecutionError(
                        "item_not_found",
                        f"GatorHats source plan '{item_id}' not found.",
                    )
                ecom_jobs = list(
                    session.scalars(
                        select(RrugcEcommerceJobModel)
                        .where(
                            RrugcEcommerceJobModel.tenant_id == tenant,
                            RrugcEcommerceJobModel.source_plan_id == item_id,
                        )
                        .order_by(RrugcEcommerceJobModel.stage, desc(RrugcEcommerceJobModel.created_at))
                    )
                )
                cw_jobs = list(
                    session.scalars(
                        select(RrugcColorwayJobModel)
                        .where(
                            RrugcColorwayJobModel.tenant_id == tenant,
                            RrugcColorwayJobModel.source_plan_id == item_id,
                        )
                        .order_by(RrugcColorwayJobModel.color_key)
                    )
                )
                st4_jobs = list(
                    session.scalars(
                        select(RrugcStage2JobModel)
                        .where(
                            RrugcStage2JobModel.tenant_id == tenant,
                            RrugcStage2JobModel.source_plan_id == item_id,
                            RrugcStage2JobModel.skill_name != TIKTOKSHOP_APPAREL_SKILL,
                        )
                        .order_by(desc(RrugcStage2JobModel.created_at))
                        .limit(50)
                    )
                )
                st4_ids = [j.id for j in st4_jobs]
                st5_by_job: dict[str, dict[str, Any]] = {}
                if st4_ids:
                    for ana in session.scalars(
                        select(RrugcStage3AnalysisModel).where(
                            RrugcStage3AnalysisModel.tenant_id == tenant,
                            RrugcStage3AnalysisModel.stage2_job_id.in_(st4_ids),
                        )
                    ):
                        st5_by_job[ana.stage2_job_id] = {
                            "id": ana.id,
                            "status": ana.status,
                            "final_score": ana.final_score,
                            "photorealism_score": ana.photorealism_score,
                            "review_fit_score": ana.review_fit_score,
                            "scene_type": ana.scene_type,
                            "framing_type": ana.framing_type,
                            "summary": ana.summary,
                            "reviewer_name": ana.reviewer_name,
                            "star_rating": ana.star_rating,
                            "review_text": ana.review_text,
                            "reject_reasons": ana.reject_reasons_json,
                            "completed_at": ana.completed_at,
                        }
                visor = session.scalar(
                    select(RrugcVisorAccentSelectionModel)
                    .where(
                        RrugcVisorAccentSelectionModel.tenant_id == tenant,
                        RrugcVisorAccentSelectionModel.source_plan_id == item_id,
                    )
                    .order_by(desc(RrugcVisorAccentSelectionModel.created_at))
                    .limit(1)
                )
                videos = []
                if plan.root_folder_id == PRODUCTS_STAGE1_SELECTED_ROOT:
                    try:
                        videos = products_video_stage.list_products_stage3_videos(
                            source_plan_id=item_id, session=session, principal=principal
                        )
                    except HTTPException:
                        videos = []
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "source_plan",
                            "workspace": "gatorhats",
                            "source_plan": _serialize_source_plan_row(plan),
                            "visor_accent_selection": (
                                {
                                    "id": visor.id,
                                    "algorithm_version": visor.algorithm_version,
                                    "selection_method": visor.selection_method,
                                    "selected_pixels": visor.selected_pixels,
                                    "thread_pixels": visor.thread_pixels,
                                    "mask_sha256": visor.mask_sha256,
                                    "layer_sha256": visor.layer_sha256,
                                    "reference_sha256": visor.reference_sha256,
                                    "created_at": visor.created_at,
                                }
                                if visor
                                else None
                            ),
                            "ecommerce_jobs": [_serialize_ecommerce_job(j) for j in ecom_jobs],
                            "colorway_jobs": [_serialize_colorway_job(j) for j in cw_jobs],
                            "stage4_jobs": [
                                {
                                    **_enrich_stage4_job_dict(
                                        rrugc_router._stage2_job(j, current_user_id=principal.user_id),
                                        j,
                                    ),
                                    "stage5_review": st5_by_job.get(j.id),
                                }
                                for j in st4_jobs
                            ],
                            "products_stage3_videos": [_enrich_product_video_dict(v) for v in videos],
                        }
                    )
                )

            if item_type == "campaign":
                camp = repo.get_campaign(tenant, item_id)
                if camp is None or not _is_gatorhats_campaign(session, tenant, item_id):
                    raise McpToolExecutionError(
                        "item_not_found",
                        f"GatorHats campaign '{item_id}' not found.",
                    )
                camp_view = rrugc_router._campaign(repo, camp, include_keyword_health=True)
                candidates = [
                    rrugc_router._candidate(c)
                    for c in repo.list_candidates(tenant, item_id, limit=50, offset=0)
                ]
                seeds = [
                    {
                        "id": s.id,
                        "reference_asset_id": s.reference_asset_id,
                        "profile_key": s.profile_key,
                        "label": s.label,
                        "note": s.note,
                        "created_at": s.created_at,
                    }
                    for s in session.scalars(
                        select(RrugcReferenceSeedModel).where(
                            RrugcReferenceSeedModel.tenant_id == tenant,
                            RrugcReferenceSeedModel.campaign_id == item_id,
                        )
                    )
                ]
                runs = [
                    {
                        "id": r.id,
                        "agent_id": r.agent_id,
                        "status": r.status,
                        "query": r.query,
                        "submitted_count": r.submitted_count,
                        "created_count": r.created_count,
                        "existing_count": r.existing_count,
                        "started_at": r.started_at,
                        "completed_at": r.completed_at,
                    }
                    for r in repo.list_scout_runs(tenant, campaign_id=item_id, limit=25)
                ]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "campaign",
                            "workspace": "gatorhats",
                            "campaign": camp_view,
                            "reference_seeds": seeds,
                            "recent_scout_runs": runs,
                            "top_candidates": candidates,
                        }
                    )
                )

            if item_type == "candidate":
                cand = session.scalar(
                    select(RrugcCandidateModel).where(
                        RrugcCandidateModel.tenant_id == tenant,
                        RrugcCandidateModel.id == item_id,
                    )
                )
                if cand is None or not _is_gatorhats_campaign(session, tenant, cand.campaign_id):
                    raise McpToolExecutionError(
                        "item_not_found",
                        f"GatorHats candidate '{item_id}' not found.",
                    )
                ai_fb = [
                    {
                        "id": fb.id,
                        "label": fb.label,
                        "note": fb.note,
                        "ai_risk_score": fb.ai_risk_score,
                        "detector_confidence": fb.detector_confidence,
                        "analyzer_version": fb.analyzer_version,
                        "created_at": fb.created_at,
                    }
                    for fb in session.scalars(
                        select(RrugcAiFeedbackModel)
                        .where(
                            RrugcAiFeedbackModel.tenant_id == tenant,
                            RrugcAiFeedbackModel.candidate_id == item_id,
                        )
                        .order_by(desc(RrugcAiFeedbackModel.created_at))
                    )
                ]
                attempts = [
                    _enrich_generation_attempt_dict(rrugc_router._generation_attempt(a), a)
                    for a in repo.list_generation_attempts(
                        tenant, cand.campaign_id, candidate_id=item_id, limit=50
                    )
                ]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "candidate",
                            "workspace": "gatorhats",
                            "candidate": rrugc_router._candidate(cand),
                            "ai_signal": cand.ai_signal_json,
                            "ai_feedback_history": ai_fb,
                            "generation_attempts": attempts,
                        }
                    )
                )

            if item_type == "job":
                job_kind = str(arguments.get("job_kind") or "auto").strip().lower()
                found_kind = None
                job_data: dict[str, Any] | None = None
                stage_key = None

                if job_kind in {"auto", "keyword_image"}:
                    ki = session.scalar(
                        select(RrugcKeywordImageJobModel).where(
                            RrugcKeywordImageJobModel.tenant_id == tenant,
                            RrugcKeywordImageJobModel.id == item_id,
                        )
                    )
                    if ki is not None:
                        found_kind = "keyword_image"
                        stage_key = "stage1"
                        job_data = _serialize_keyword_image_job(ki)

                if job_data is None and job_kind in {"auto", "ecommerce"}:
                    ec = session.scalar(
                        select(RrugcEcommerceJobModel)
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcEcommerceJobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcEcommerceJobModel.tenant_id == tenant,
                            RrugcEcommerceJobModel.id == item_id,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                        )
                    )
                    if ec is not None:
                        found_kind = "ecommerce"
                        stage_key = "ecommerce"
                        job_data = _serialize_ecommerce_job(ec)

                if job_data is None and job_kind in {"auto", "colorway"}:
                    cw = session.scalar(
                        select(RrugcColorwayJobModel)
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcColorwayJobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcColorwayJobModel.tenant_id == tenant,
                            RrugcColorwayJobModel.id == item_id,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                        )
                    )
                    if cw is not None:
                        found_kind = "colorway"
                        stage_key = "colorway"
                        job_data = _serialize_colorway_job(cw)

                if job_data is None and job_kind in {"auto", "stage4"}:
                    s4 = session.scalar(
                        select(RrugcStage2JobModel)
                        .join(
                            RrugcSourcePlanModel,
                            (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                            & (RrugcSourcePlanModel.tenant_id == tenant),
                        )
                        .where(
                            RrugcStage2JobModel.tenant_id == tenant,
                            RrugcStage2JobModel.id == item_id,
                            source_root_sql_clause(RrugcSourcePlanModel.root_folder_id, "gatorhats"),
                            RrugcStage2JobModel.skill_name != TIKTOKSHOP_APPAREL_SKILL,
                        )
                    )
                    if s4 is not None:
                        found_kind = "stage4"
                        stage_key = "stage4"
                        job_data = _enrich_stage4_job_dict(
                            rrugc_router._stage2_job(s4, current_user_id=principal.user_id),
                            s4,
                        )

                if job_data is None and job_kind in {"auto", "generation_attempt"}:
                    ga = repo.get_generation_attempt(tenant, item_id)
                    if ga is not None and _is_gatorhats_campaign(session, tenant, ga.campaign_id):
                        found_kind = "generation_attempt"
                        job_data = _enrich_generation_attempt_dict(
                            rrugc_router._generation_attempt(ga),
                            ga,
                        )

                if job_data is None:
                    raise McpToolExecutionError(
                        "item_not_found",
                        f"GatorHats job '{item_id}' not found.",
                    )

                versions = []
                if stage_key:
                    stage_values = ("colorway", "stage2") if stage_key == "colorway" else (stage_key,)
                    for v in session.scalars(
                        select(RrugcImageOutputVersionModel)
                        .where(
                            RrugcImageOutputVersionModel.tenant_id == tenant,
                            RrugcImageOutputVersionModel.stage.in_(stage_values),
                            RrugcImageOutputVersionModel.job_id == item_id,
                        )
                        .order_by(RrugcImageOutputVersionModel.version.asc())
                    ):
                        if stage_key == "ecommerce":
                            v_out = (
                                f"/api/v1/realistic-review-ugc/products-stage2/ecommerce/jobs/{item_id}/output"
                                f"?version={v.version}"
                            )
                            v_thumb = f"{v_out}&thumbnail=true&size=512"
                        else:
                            route_stage = "stage2" if stage_key == "colorway" else stage_key
                            v_out = (
                                f"/api/v1/realistic-review-ugc/generation-jobs/{route_stage}/{item_id}/outputs/{v.version}"
                            )
                            v_thumb = f"{v_out}?thumbnail=true&size=512"
                        versions.append(
                            {
                                "id": v.id,
                                "version": v.version,
                                "output_name": v.output_name,
                                "front_design_size": v.front_design_size,
                                "font_info": v.font_info_json,
                                "content_type": v.content_type,
                                "size_bytes": v.size_bytes,
                                "width": v.width,
                                "height": v.height,
                                "output_url": v_out,
                                "thumbnail_url": v_thumb,
                                "created_at": v.created_at,
                            }
                        )
                proc_logs = [
                    {
                        "id": p.id,
                        "job_type": p.job_type,
                        "status": p.status,
                        "attempt_count": p.attempt_count,
                        "last_error_code": p.last_error_code,
                        "last_error_message": p.last_error_message,
                        "created_at": p.created_at,
                        "completed_at": p.completed_at,
                    }
                    for p in session.scalars(
                        select(ProcessingJobModel)
                        .where(
                            ProcessingJobModel.tenant_id == tenant,
                            ProcessingJobModel.entity_id == item_id,
                        )
                        .order_by(ProcessingJobModel.created_at.asc())
                    )
                ]
                return bounded(
                    sanitize_mcp_payload(
                        {
                            "item_type": "job",
                            "job_kind": found_kind,
                            "workspace": "gatorhats",
                            "job": job_data,
                            "output_versions": versions,
                            "processing_attempts": proc_logs,
                        }
                    )
                )

            # item_type == "typography_reference"
            _require_tool_permission(principal, "typography_reference.read")
            if not typography_router._tenant_can_use_v2(tenant):
                raise McpToolExecutionError(
                    "typography_v2_disabled",
                    "Typography V2 is not enabled for this workspace.",
                )
            ref = session.scalar(
                select(RrugcTypographyReferenceModel).where(
                    RrugcTypographyReferenceModel.tenant_id == tenant,
                    RrugcTypographyReferenceModel.id == item_id,
                )
            )
            can_manage_typo = (
                principal.platform_admin
                or "typography_reference.manage" in principal.effective_permissions
            )
            if ref is None or (
                not can_manage_typo
                and ref.privacy != "workspace"
                and ref.created_by_user_id != principal.user_id
            ):
                raise McpToolExecutionError(
                    "item_not_found",
                    f"Typography reference '{item_id}' not found.",
                )
            dna_rows = list(
                session.scalars(
                    select(RrugcTypographyStyleDnaModel)
                    .where(
                        RrugcTypographyStyleDnaModel.tenant_id == tenant,
                        RrugcTypographyStyleDnaModel.reference_id == item_id,
                    )
                    .order_by(desc(RrugcTypographyStyleDnaModel.analyzed_at))
                )
            )
            ana_jobs = list(
                session.scalars(
                    select(RrugcTypographyAnalysisJobModel)
                    .where(
                        RrugcTypographyAnalysisJobModel.tenant_id == tenant,
                        RrugcTypographyAnalysisJobModel.reference_id == item_id,
                    )
                    .order_by(desc(RrugcTypographyAnalysisJobModel.created_at))
                )
            )
            shortlist = session.scalar(
                select(RrugcTypographyPilotShortlistModel).where(
                    RrugcTypographyPilotShortlistModel.tenant_id == tenant,
                    RrugcTypographyPilotShortlistModel.reference_id == item_id,
                )
            )
            return bounded(
                sanitize_mcp_payload(
                    {
                        "item_type": "typography_reference",
                        "workspace": "gatorhats",
                        "reference": {
                            "id": ref.id,
                            "asset_id": ref.asset_id,
                            "content_hash": ref.content_hash,
                            "source_type": ref.source_type,
                            "source_url": ref.source_url,
                            "source_platform": ref.source_platform,
                            "source_rights_status": ref.source_rights_status,
                            "source_attribution": ref.source_attribution,
                            "privacy": ref.privacy,
                            "scope": ref.scope,
                            "campaign_id": ref.campaign_id,
                            "keyword_id": ref.keyword_id,
                            "skill_name": ref.skill_name,
                            "reference_roles": ref.reference_roles_json,
                            "influence": ref.influence,
                            "preference": ref.preference,
                            "priority": ref.priority,
                            "tags": ref.tags_json,
                            "notes": ref.notes,
                            "analysis_status": ref.analysis_status,
                            "editorial_status": ref.editorial_status,
                            "pilot_shortlist_slot": shortlist.slot if shortlist else None,
                            "image_url": f"/api/v1/realistic-review-ugc/typography/references/{ref.id}/image",
                            "thumbnail_url": (
                                f"/api/v1/realistic-review-ugc/typography/references/{ref.id}/image?thumbnail=true&size=512"
                            ),
                            "created_at": ref.created_at,
                            "reviewed_at": ref.reviewed_at,
                            "updated_at": ref.updated_at,
                        },
                        "style_dna": [
                            {
                                "id": d.id,
                                "schema_version": d.schema_version,
                                "analyzer_version": d.analyzer_version,
                                "image_hash": d.image_hash,
                                "style_family": d.style_family,
                                "typography_region": d.typography_region_json,
                                "font_mood": d.font_mood_json,
                                "layout_graph": d.layout_graph_json,
                                "overlap_rules": d.overlap_rules_json,
                                "color_description": d.color_description,
                                "embroidery_risks": d.embroidery_risks_json,
                                "distinctiveness_features": d.distinctiveness_features_json,
                                "confidence": d.confidence,
                                "manual_override": d.manual_override_json,
                                "analyzed_at": d.analyzed_at,
                            }
                            for d in dna_rows
                        ],
                        "analysis_jobs": [
                            {
                                "id": j.id,
                                "analyzer_version": j.analyzer_version,
                                "status": j.status,
                                "attempt_count": j.attempt_count,
                                "last_error_code": j.last_error_code,
                                "started_at": j.started_at,
                                "completed_at": j.completed_at,
                                "created_at": j.created_at,
                            }
                            for j in ana_jobs
                        ],
                    }
                )
            )
    except McpToolExecutionError:
        raise
    except HTTPException as exc:
        raise _translate_http_exc(exc) from exc
