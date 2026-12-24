from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import re
import time
from typing import Any, Sequence
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.assets.model import SourceAssetModel
from app.modules.authorization.folder_scope import ViewerFolderScopeService
from app.modules.authorization.principal import (
    CurrentPrincipal,
    authorization_error,
    is_pure_viewer,
)
from app.modules.mcp import auth as mcp_auth
from app.modules.mcp.model import McpApiCredentialModel
from app.modules.realistic_review_ugc.model import (
    RrugcColorwayJobModel,
    RrugcEcommerceJobModel,
    RrugcGenerationAttemptModel,
    RrugcReferenceAssetModel,
    RrugcSourcePlanModel,
    RrugcStage2JobModel,
)
from app.modules.realistic_review_ugc.stage2 import TIKTOKSHOP_APPAREL_SKILL
from app.modules.realistic_review_ugc.workspace import TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID

MCP_TICKET_QUERY_PARAM = "mcp_ticket"
DEFAULT_MCP_MEDIA_TTL_SECONDS = 86_400  # 24 hours

_ID = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
_EXPLORER_ITEM = r"[^/?#\s]{1,256}"

_MEDIA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "explorer",
        re.compile(rf"^/api/explorer/(?:thumbnail|preview|media)/(?P<item_id>{_EXPLORER_ITEM})$"),
    ),
    (
        "rrugc_keyword_image",
        re.compile(rf"^/api/v1/realistic-review-ugc/keyword-images/jobs/(?P<id>{_ID})/output$"),
    ),
    (
        "rrugc_gen_job",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/generation-jobs/(?P<stage>stage1|stage2|stage4)/(?P<id>{_ID})/outputs/[0-9]{{1,4}}$"
        ),
    ),
    (
        "rrugc_ecommerce",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/products-stage2/ecommerce/jobs/(?P<id>{_ID})/output$"
        ),
    ),
    (
        "rrugc_colorway",
        re.compile(rf"^/api/v1/realistic-review-ugc/colorways/(?P<id>{_ID})/output$"),
    ),
    (
        "rrugc_source_plan",
        re.compile(rf"^/api/v1/realistic-review-ugc/source-plans/(?P<id>{_ID})/image$"),
    ),
    (
        "rrugc_stage2_job",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/stage2-jobs/(?P<id>{_ID})/(?:output|reference-image|source-image)$"
        ),
    ),
    (
        "rrugc_reference_asset",
        re.compile(rf"^/api/v1/realistic-review-ugc/reference-assets/(?P<id>{_ID})/image$"),
    ),
    (
        "rrugc_product_ref",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/products/(?P<product_id>{_ID})/references/(?P<id>{_ID})/image$"
        ),
    ),
    (
        "rrugc_hat_stock",
        re.compile(
            r"^/api/v1/realistic-review-ugc/products/hat-stock/[a-z0-9-]{2,64}/(?:front|side|back|three-quarter|side-front)$"
        ),
    ),
    (
        "rrugc_gen_attempt",
        re.compile(rf"^/api/v1/realistic-review-ugc/generation-attempts/(?P<id>{_ID})/output$"),
    ),
    (
        "rrugc_typo_ref",
        re.compile(rf"^/api/v1/realistic-review-ugc/typography/references/(?P<id>{_ID})/image$"),
    ),
    (
        "rrugc_typo_history",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/typography/history/(?P<id>{_ID})/outputs/[0-9]{{1,4}}$"
        ),
    ),
    (
        "rrugc_products_video",
        re.compile(
            rf"^/api/v1/realistic-review-ugc/products-stage3/videos/(?P<id>{_ID})/file$"
        ),
    ),
    (
        "video_generation",
        re.compile(rf"^/api/v1/video-generations/(?P<id>{_ID})/video$"),
    ),
    (
        "etsy_design",
        re.compile(
            rf"^/api/v1/etsy-spy/image-agents/designs/{_ID}/{_ID}/(?:original|thumbnail)$"
        ),
    ),
    (
        "etsy_internal_review",
        re.compile(
            rf"^/api/v1/etsy-spy/image-agents/internal-review/{_ID}/(?:original|thumbnail)$"
        ),
    ),
    (
        "etsy_listing_image",
        re.compile(
            r"^/api/v1/etsy-spy/listing-images/sp-[0-9a-f]{40}/(?:[1-9]|1[0-3])/(?:thumbnail|preview|original)$"
        ),
    ),
    (
        "etsy_video_ugc",
        re.compile(
            r"^/api/v1/etsy-spy/video-ugc/[0-9]{4,20}/(?:vertical|horizontal)(?:/poster/(?:320|640))?$"
        ),
    ),
)

_PUBLIC_STAGE5_PHOTO_PREFIX = "/api/v1/realistic-review-ugc/stage5/public-photo/"


def _invalid_ticket_error(
    message: str = "Invalid, expired, or revoked MCP media ticket.",
) -> HTTPException:
    exc = authorization_error(401, "invalid_mcp_media_ticket", message)
    exc.headers = {"Cache-Control": "no-store"}
    return exc


def _extract_request_path(request: Request) -> str:
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict) and isinstance(scope.get("path"), str):
        return scope["path"]
    url = getattr(request, "url", None)
    return str(getattr(url, "path", "") or "")


def _extract_raw_query(request: Request) -> str:
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict) and isinstance(scope.get("query_string"), (bytes, bytearray)):
        return bytes(scope["query_string"]).decode("latin-1")
    url = getattr(request, "url", None)
    return str(getattr(url, "query", "") or "")


def _canonical_query_without_ticket(
    raw_query: str,
) -> tuple[str, list[tuple[str, str]], list[str]]:
    pairs = parse_qsl(raw_query, keep_blank_values=True)
    tickets: list[str] = []
    kept: list[tuple[str, str]] = []
    for key, val in pairs:
        if key == MCP_TICKET_QUERY_PARAM:
            tickets.append(val)
        else:
            kept.append((key, val))
    canonical = urlencode(sorted(kept), doseq=True)
    return canonical, kept, tickets


def match_mcp_media_target(
    path: str,
    query_items: Sequence[tuple[str, str]] = (),
) -> tuple[str, dict[str, str]] | None:
    if not isinstance(path, str) or not path.startswith("/api/"):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return None
    decoded = unquote(path)
    if (
        ".." in decoded
        or "\\" in decoded
        or "//" in decoded
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
    ):
        return None
    for key, val in query_items:
        if key.strip().lower() == "workspace" and val.strip().lower() == "tiktokshop":
            return None
    for kind, pattern in _MEDIA_PATTERNS:
        m = pattern.fullmatch(decoded)
        if m is not None:
            return kind, m.groupdict()
    return None


def resolve_public_origin(settings: Settings, request: Request | None = None) -> str:
    configured = (settings.PUBLIC_APP_URL or "").strip().rstrip("/")
    if settings.is_production or (configured and configured != "http://localhost:5173"):
        return configured
    if request is not None:
        base = str(getattr(request, "base_url", "") or "").strip().rstrip("/")
        if base:
            return base
    return configured or "http://localhost:5173"


def _derive_signing_key(settings: Settings, secret_hash: str) -> bytes:
    r2_secret = ""
    if hasattr(settings, "R2_VIDEO_MEDIA_SIGNING_SECRET") and hasattr(
        settings.R2_VIDEO_MEDIA_SIGNING_SECRET, "get_secret_value"
    ):
        r2_secret = settings.R2_VIDEO_MEDIA_SIGNING_SECRET.get_secret_value()
    server_material = "|".join(
        (
            str(getattr(settings, "OAUTH_TOKEN_ENCRYPTION_KEYS", "") or ""),
            str(getattr(settings, "SENSITIVE_URL_ENCRYPTION_KEYS", "") or ""),
            r2_secret,
            str(getattr(settings, "CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY", "") or ""),
            str(getattr(settings, "INVENTORY_CREDENTIAL_ENCRYPTION_KEY", "") or ""),
            str(getattr(settings, "DATABASE_URL", "") or ""),
            "cam-mcp-media-ticket-key-v1",
        )
    )
    return hashlib.sha256(f"{server_material}\n{secret_hash}".encode("utf-8")).digest()


def _compute_ticket_mac(
    key: bytes,
    *,
    credential_id: str,
    tenant_id: str,
    exp: int,
    canonical_path: str,
    canonical_query: str,
) -> str:
    message = (
        f"cam-mcp-media-v1\n{credential_id}\n{tenant_id}\n{exp}\n{canonical_path}\n{canonical_query}"
    ).encode("utf-8")
    digest = hmac.new(key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def sign_mcp_media_url(
    raw_url: str,
    *,
    context: mcp_auth.McpAuthContext,
    base_origin: str,
    settings: Settings,
    now_epoch: int | None = None,
    ttl_seconds: int = DEFAULT_MCP_MEDIA_TTL_SECONDS,
) -> str:
    if not isinstance(raw_url, str) or "/api/" not in raw_url:
        return raw_url
    candidate = raw_url.strip()
    parts = urlsplit(candidate)
    if parts.scheme or parts.netloc:
        origin = f"{parts.scheme}://{parts.netloc}".rstrip("/")
        if origin.casefold() != base_origin.casefold() or not parts.path.startswith("/api/"):
            return raw_url
    elif not parts.path.startswith("/api/"):
        return raw_url

    if parts.path.startswith(_PUBLIC_STAGE5_PHOTO_PREFIX):
        return f"{base_origin}{urlunsplit(('', '', parts.path, parts.query, ''))}"

    canonical_query, kept_pairs, _ = _canonical_query_without_ticket(parts.query)
    if match_mcp_media_target(parts.path, kept_pairs) is None:
        return raw_url

    if not context.secret_hash:
        return f"{base_origin}{urlunsplit(('', '', parts.path, urlencode(kept_pairs, doseq=True), ''))}"

    now_ts = int(time.time()) if now_epoch is None else int(now_epoch)
    exp = now_ts + max(60, int(ttl_seconds))
    if context.expires_at_epoch is not None:
        exp = min(exp, int(context.expires_at_epoch))

    canonical_path = unquote(parts.path)
    key = _derive_signing_key(settings, context.secret_hash)
    mac = _compute_ticket_mac(
        key,
        credential_id=context.credential_id,
        tenant_id=context.tenant_id,
        exp=exp,
        canonical_path=canonical_path,
        canonical_query=canonical_query,
    )
    ticket = f"v1.{context.credential_id}.{exp}.{mac}"
    signed_query = urlencode([*kept_pairs, (MCP_TICKET_QUERY_PARAM, ticket)], doseq=True)
    return f"{base_origin}{urlunsplit(('', '', parts.path, signed_query, ''))}"


def sign_mcp_media_urls_in_payload(
    payload: Any,
    *,
    context: mcp_auth.McpAuthContext,
    request: Request | None = None,
    settings: Settings | None = None,
) -> Any:
    eff_settings = settings or mcp_auth.get_settings()
    base_origin = resolve_public_origin(eff_settings, request)
    now_ts = int(time.time())

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            if "/api/" not in node:
                return node
            return sign_mcp_media_url(
                node,
                context=context,
                base_origin=base_origin,
                settings=eff_settings,
                now_epoch=now_ts,
            )
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        return node

    return _walk(payload)


def _is_tiktokshop_campaign(session: Session, tenant_id: str, campaign_id: str | None) -> bool:
    if not campaign_id:
        return False
    tik_plan = session.scalar(
        select(RrugcSourcePlanModel.id)
        .where(
            RrugcSourcePlanModel.tenant_id == tenant_id,
            RrugcSourcePlanModel.campaign_id == campaign_id,
            RrugcSourcePlanModel.root_folder_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID,
        )
        .limit(1)
    )
    return tik_plan is not None


def _verify_non_tiktokshop_media_target(
    session: Session,
    *,
    tenant_id: str,
    kind: str,
    groups: dict[str, str],
) -> None:
    entity_id = groups.get("id") or ""
    if not entity_id:
        return

    def _not_found() -> HTTPException:
        return HTTPException(
            status_code=404,
            detail={"code": "item_not_found", "message": "GatorHats media item not found."},
        )

    if kind == "rrugc_source_plan":
        root_id = session.scalar(
            select(RrugcSourcePlanModel.root_folder_id).where(
                RrugcSourcePlanModel.tenant_id == tenant_id,
                RrugcSourcePlanModel.id == entity_id,
            )
        )
        if root_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID:
            raise _not_found()
        return

    if kind == "rrugc_ecommerce":
        root_id = session.scalar(
            select(RrugcSourcePlanModel.root_folder_id)
            .join(
                RrugcEcommerceJobModel,
                (RrugcEcommerceJobModel.source_plan_id == RrugcSourcePlanModel.id)
                & (RrugcEcommerceJobModel.tenant_id == tenant_id),
            )
            .where(
                RrugcSourcePlanModel.tenant_id == tenant_id,
                RrugcEcommerceJobModel.id == entity_id,
            )
        )
        if root_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID:
            raise _not_found()
        return

    if kind == "rrugc_colorway" or (kind == "rrugc_gen_job" and groups.get("stage") == "stage2"):
        root_id = session.scalar(
            select(RrugcSourcePlanModel.root_folder_id)
            .join(
                RrugcColorwayJobModel,
                (RrugcColorwayJobModel.source_plan_id == RrugcSourcePlanModel.id)
                & (RrugcColorwayJobModel.tenant_id == tenant_id),
            )
            .where(
                RrugcSourcePlanModel.tenant_id == tenant_id,
                RrugcColorwayJobModel.id == entity_id,
            )
        )
        if root_id == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID:
            raise _not_found()
        return

    if kind == "rrugc_stage2_job" or (kind == "rrugc_gen_job" and groups.get("stage") == "stage4"):
        row = session.execute(
            select(RrugcStage2JobModel.skill_name, RrugcSourcePlanModel.root_folder_id)
            .outerjoin(
                RrugcSourcePlanModel,
                (RrugcSourcePlanModel.id == RrugcStage2JobModel.source_plan_id)
                & (RrugcSourcePlanModel.tenant_id == tenant_id),
            )
            .where(
                RrugcStage2JobModel.tenant_id == tenant_id,
                RrugcStage2JobModel.id == entity_id,
            )
        ).first()
        if row is not None and (
            row[0] == TIKTOKSHOP_APPAREL_SKILL or row[1] == TIKTOKSHOP_SOURCE_ROOT_FOLDER_ID
        ):
            raise _not_found()
        return

    if kind == "rrugc_reference_asset":
        camp_id = session.scalar(
            select(RrugcReferenceAssetModel.source_campaign_id).where(
                RrugcReferenceAssetModel.tenant_id == tenant_id,
                RrugcReferenceAssetModel.id == entity_id,
            )
        )
        if _is_tiktokshop_campaign(session, tenant_id, camp_id):
            raise _not_found()
        return

    if kind == "rrugc_gen_attempt":
        camp_id = session.scalar(
            select(RrugcGenerationAttemptModel.campaign_id).where(
                RrugcGenerationAttemptModel.tenant_id == tenant_id,
                RrugcGenerationAttemptModel.id == entity_id,
            )
        )
        if _is_tiktokshop_campaign(session, tenant_id, camp_id):
            raise _not_found()
        return


def _enforce_explorer_viewer_folder_scope(
    session: Session,
    *,
    principal: CurrentPrincipal,
    kind: str,
    groups: dict[str, str],
    query_items: Sequence[tuple[str, str]],
    has_ticket: bool,
) -> None:
    if kind != "explorer" or not is_pure_viewer(principal):
        return
    ext_source_id = next(
        (val.strip() for key, val in query_items if key == "external_source_id" and val.strip()),
        None,
    )
    scope_service = ViewerFolderScopeService(session)
    access = scope_service.access(
        tenant_id=principal.active_tenant_id,
        membership_id=principal.membership_id,
        roles=principal.effective_roles,
        external_source_id=ext_source_id,
    )
    if not access.restricted:
        return
    item_id = groups.get("item_id") or ""
    if not ext_source_id or not item_id:
        raise authorization_error(
            403,
            "viewer_folder_scope_denied",
            "File is outside the viewer folder scope.",
        )
    if scope_service.allows_external_asset(
        tenant_id=principal.active_tenant_id,
        access=access,
        external_asset_id=item_id,
    ):
        return
    if has_ticket:
        indexed_exists = session.scalar(
            select(SourceAssetModel.id).where(
                SourceAssetModel.tenant_id == principal.active_tenant_id,
                SourceAssetModel.external_source_id == ext_source_id,
                SourceAssetModel.external_asset_id == item_id,
                SourceAssetModel.deleted_at.is_(None),
            )
        )
        if indexed_exists is None:
            return
    raise authorization_error(
        403,
        "viewer_folder_scope_denied",
        "File is outside the viewer folder scope.",
    )


def try_authenticate_mcp_media_request(request: Request) -> CurrentPrincipal | None:
    method = str(getattr(request, "method", "GET") or "GET").upper()
    raw_query = _extract_raw_query(request)
    path = _extract_request_path(request)
    query_params = getattr(request, "query_params", None)
    has_ticket = query_params is not None and MCP_TICKET_QUERY_PARAM in query_params

    if has_ticket:
        if method not in {"GET", "HEAD"}:
            raise _invalid_ticket_error(
                "MCP media ticket is only valid for read-only GET or HEAD media requests."
            )
        settings = mcp_auth.get_settings()
        if not settings.CAM_MCP_ENABLED:
            raise HTTPException(status_code=404, detail="Not Found")

        canonical_query, kept_pairs, tickets = _canonical_query_without_ticket(raw_query)
        if len(tickets) != 1 or not tickets[0].strip():
            raise _invalid_ticket_error()
        matched = match_mcp_media_target(path, kept_pairs)
        if matched is None:
            raise _invalid_ticket_error("MCP media ticket is not valid for this endpoint.")

        parts = tickets[0].strip().split(".")
        if len(parts) != 4 or parts[0] != "v1":
            raise _invalid_ticket_error()
        _, cred_id, exp_str, sig = parts
        if not cred_id or not exp_str.isdigit() or not sig:
            raise _invalid_ticket_error()

        exp = int(exp_str)
        now_dt = datetime.now(timezone.utc)
        if exp <= int(now_dt.timestamp()):
            raise _invalid_ticket_error("MCP media ticket has expired.")

        canonical_path = unquote(path)
        with mcp_auth.SessionLocal() as session:
            credential = session.get(McpApiCredentialModel, cred_id)
            if credential is None or credential.status != "active":
                raise _invalid_ticket_error()
            if credential.expires_at is not None:
                cred_exp = (
                    credential.expires_at
                    if credential.expires_at.tzinfo is not None
                    else credential.expires_at.replace(tzinfo=timezone.utc)
                )
                if cred_exp <= now_dt:
                    raise _invalid_ticket_error("MCP credential has expired.")

            key = _derive_signing_key(settings, credential.secret_hash)
            expected_mac = _compute_ticket_mac(
                key,
                credential_id=credential.id,
                tenant_id=credential.tenant_id,
                exp=exp,
                canonical_path=canonical_path,
                canonical_query=canonical_query,
            )
            if not hmac.compare_digest(expected_mac, sig):
                raise _invalid_ticket_error()

            principal = mcp_auth.build_principal_for_mcp_credential(session, credential)
            _verify_non_tiktokshop_media_target(
                session,
                tenant_id=principal.active_tenant_id,
                kind=matched[0],
                groups=matched[1],
            )
            _enforce_explorer_viewer_folder_scope(
                session,
                principal=principal,
                kind=matched[0],
                groups=matched[1],
                query_items=kept_pairs,
                has_ticket=True,
            )
        return principal

    headers = getattr(request, "headers", None)
    auth_header = (headers.get("authorization") if headers is not None else "") or ""
    scheme, _, raw_token = auth_header.strip().partition(" ")
    clean_token = raw_token.strip()
    if scheme.lower() == "bearer" and clean_token.startswith("cam_mcp_"):
        if method not in {"GET", "HEAD"}:
            return None
        _, kept_pairs, _ = _canonical_query_without_ticket(raw_query)
        matched = match_mcp_media_target(path, kept_pairs)
        if matched is None:
            return None
        settings = mcp_auth.get_settings()
        if not settings.CAM_MCP_ENABLED:
            raise HTTPException(status_code=404, detail="Not Found")
        with mcp_auth.SessionLocal() as session:
            ctx = mcp_auth.authenticate_mcp_token(session, clean_token, consume_quota=False)
            _verify_non_tiktokshop_media_target(
                session,
                tenant_id=ctx.tenant_id,
                kind=matched[0],
                groups=matched[1],
            )
            _enforce_explorer_viewer_folder_scope(
                session,
                principal=ctx.principal,
                kind=matched[0],
                groups=matched[1],
                query_items=kept_pairs,
                has_ticket=False,
            )
        return ctx.principal

    return None
