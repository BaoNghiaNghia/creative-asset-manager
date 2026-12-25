from __future__ import annotations

import base64
import binascii
import io
import ipaddress
import logging
from pathlib import PurePosixPath
from typing import Any, Sequence
from urllib.parse import unquote, urljoin, urlsplit
import warnings

from fastapi import Request, UploadFile
import httpx
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from app.domain.providers.contracts import OpenStoredAssetInput, StorageProviderError
from app.infrastructure.downloader.secure_image import (
    CLOUD_METADATA_ADDRESSES,
    REDIRECT_STATUSES,
    SecureImageDownloader,
    resolve_hostname,
)
from app.modules.asset_details.router import source_provider
from app.modules.assets.model import (
    AssetModel,
    AssetSourceLinkModel,
    ExternalSourceModel,
    SourceAssetModel,
)
from app.modules.authorization.folder_scope import ViewerFolderScopeService
from app.modules.authorization.principal import CurrentPrincipal, is_pure_viewer
from app.modules.explorer.media_types import infer_media_type
from app.modules.explorer.tenant_source import TenantSourceResolver
from app.modules.mcp import auth as mcp_auth
from app.modules.mcp.auth import McpAuthContext
from app.modules.mcp.media_links import (
    _canonical_query_without_ticket,
    _enforce_explorer_viewer_folder_scope,
    _verify_non_tiktokshop_media_target,
    match_mcp_media_target,
    resolve_public_origin,
    sign_mcp_media_url,
)
from app.modules.realistic_review_ugc import typography_router
from app.modules.realistic_review_ugc.model import (
    RrugcColorwayJobModel,
    RrugcEcommerceJobModel,
    RrugcGenerationAttemptModel,
    RrugcImageOutputVersionModel,
    RrugcKeywordImageJobModel,
    RrugcProductReferenceModel,
    RrugcReferenceAssetModel,
    RrugcStage2JobModel,
)
from app.modules.realistic_review_ugc.typography_model import RrugcTypographyReferenceModel
from app.modules.realistic_review_ugc.typography_output_history import HISTORY_STAGE
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.storage.provider_factory import build_managed_storage_provider
from app.providers.google.drive import (
    close_media_stream as close_google_media,
    open_media_stream as open_google_media,
)
from app.providers.microsoft.onedrive import (
    close_media_stream as close_onedrive_media,
    open_media_stream as open_onedrive_media,
)
from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider

logger = logging.getLogger("app.mcp.media")

MAX_MCP_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_INLINE_IMAGE_FETCH_BYTES = 15 * 1024 * 1024
MAX_INLINE_IMAGE_PIXELS = 80_000_000
INLINE_IMAGE_MAX_DIM = 512
INLINE_IMAGE_WEBP_QUALITY = 78

INLINE_VISION_TOOL_NAMES = frozenset(
    {
        "cam_get_asset",
        "cam_gatorhats_get_item",
        "cam_etsy_spy_get_listing",
        "cam_review_board_query",
    }
)


def _opt_str(arguments: dict[str, Any], key: str) -> str | None:
    raw = arguments.get(key)
    if raw is None:
        return None
    val = str(raw).strip()
    return val if val else None


async def _read_async_chunks_bounded(chunks_iter, *, max_bytes: int) -> bytes:
    from app.modules.mcp.tools import McpToolExecutionError

    buf = bytearray()
    async for chunk in chunks_iter:
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise McpToolExecutionError(
                "payload_too_large",
                f"Media payload exceeds {max_bytes} bytes.",
            )
    return bytes(buf)


async def _open_managed_storage_bytes(
    *,
    tenant_id: str,
    asset_id: str,
    remote_file_id: str,
    content_type: str,
    size_bytes: int | None,
    max_bytes: int,
) -> tuple[bytes, str] | None:
    storage = build_managed_storage_provider(mcp_auth.get_settings())
    if isinstance(storage, UnconfiguredAssetStorageProvider):
        return None
    stream = await storage.open_asset(
        OpenStoredAssetInput(
            tenant_id=tenant_id,
            asset_id=asset_id,
            remote_file_id=remote_file_id,
            content_type=content_type,
            size_bytes=size_bytes,
        )
    )
    try:
        data = await _read_async_chunks_bounded(stream.body, max_bytes=max_bytes)
        return data, (stream.content_type or content_type)
    finally:
        await stream.close()


async def load_tenant_asset_bytes(
    session: Session,
    *,
    tenant: str,
    principal: CurrentPrincipal,
    asset_id: str,
    max_bytes: int = MAX_MCP_UPLOAD_BYTES,
) -> tuple[bytes, str | None, str | None]:
    from app.modules.mcp.tools import McpToolExecutionError

    asset = session.scalar(
        select(AssetModel).where(AssetModel.tenant_id == tenant, AssetModel.id == asset_id)
    )
    if asset is None:
        raise McpToolExecutionError("asset_not_found", f"Asset '{asset_id}' not found.")

    source_rows = session.execute(
        select(SourceAssetModel, ExternalSourceModel)
        .join(
            AssetSourceLinkModel,
            (AssetSourceLinkModel.tenant_id == SourceAssetModel.tenant_id)
            & (AssetSourceLinkModel.source_asset_id == SourceAssetModel.id),
        )
        .join(
            ExternalSourceModel,
            (ExternalSourceModel.tenant_id == SourceAssetModel.tenant_id)
            & (ExternalSourceModel.id == SourceAssetModel.external_source_id),
        )
        .where(
            AssetSourceLinkModel.tenant_id == tenant,
            AssetSourceLinkModel.asset_id == asset.id,
            SourceAssetModel.tenant_id == tenant,
            ExternalSourceModel.tenant_id == tenant,
        )
        .order_by(SourceAssetModel.created_at.asc())
    ).all()

    scope_service = ViewerFolderScopeService(session)
    visible_rows: list[tuple[SourceAssetModel, ExternalSourceModel]] = []
    for src_asset, ext_source in source_rows:
        access = scope_service.access(
            tenant_id=tenant,
            membership_id=principal.membership_id,
            roles=principal.effective_roles,
            external_source_id=ext_source.id,
        )
        if not access.restricted or scope_service.allows_external_asset(
            tenant_id=tenant,
            access=access,
            external_asset_id=src_asset.external_asset_id,
        ):
            visible_rows.append((src_asset, ext_source))

    if (source_rows and not visible_rows) or (is_pure_viewer(principal) and not visible_rows):
        raise McpToolExecutionError(
            "viewer_folder_scope_denied",
            "Asset is outside the permitted viewer folder scope.",
        )

    active_visible = [pair for pair in visible_rows if pair[0].deleted_at is None]
    primary_src = active_visible[0][0] if active_visible else (visible_rows[0][0] if visible_rows else None)
    filename = primary_src.filename if primary_src and primary_src.filename else None
    mime_type = (primary_src.mime_type if primary_src and primary_src.mime_type else None) or asset.mime_type

    if asset.size_bytes is not None and int(asset.size_bytes) > max_bytes:
        raise McpToolExecutionError(
            "payload_too_large",
            f"Asset size ({asset.size_bytes} bytes) exceeds {max_bytes} bytes.",
        )

    stored = session.scalar(
        select(AssetStorageObjectModel)
        .where(
            AssetStorageObjectModel.tenant_id == tenant,
            AssetStorageObjectModel.asset_id == asset.id,
            AssetStorageObjectModel.status == "stored",
            AssetStorageObjectModel.remote_file_id.is_not(None),
        )
        .order_by(AssetStorageObjectModel.updated_at.desc())
        .limit(1)
    )
    if stored is not None and stored.remote_file_id:
        try:
            opened = await _open_managed_storage_bytes(
                tenant_id=tenant,
                asset_id=asset.id,
                remote_file_id=stored.remote_file_id,
                content_type=mime_type or "application/octet-stream",
                size_bytes=asset.size_bytes,
                max_bytes=max_bytes,
            )
            if opened is not None:
                return opened[0], filename, opened[1]
        except StorageProviderError:
            pass

    if active_visible:
        src_row, ext_row = active_visible[0]
        prov = source_provider(ext_row.source_type)
        resolver = TenantSourceResolver(session)
        try:
            if prov == "google-drive":
                resolved = await resolver.google_drive(
                    tenant_id=tenant, external_source_id=ext_row.id
                )
                client, upstream = await open_google_media(
                    resolved.access_token, src_row.external_asset_id, None
                )
                try:
                    data = await _read_async_chunks_bounded(
                        upstream.aiter_bytes(), max_bytes=max_bytes
                    )
                    ct = infer_media_type(
                        src_row.filename,
                        mime_type,
                        upstream.headers.get("content-type"),
                    )
                    return data, src_row.filename, ct
                finally:
                    await close_google_media(client, upstream, True)
            if prov == "onedrive":
                resolved = await resolver.onedrive(
                    tenant_id=tenant, external_source_id=ext_row.id
                )
                client, upstream = await open_onedrive_media(
                    resolved.access_token, src_row.external_asset_id, None
                )
                try:
                    data = await _read_async_chunks_bounded(
                        upstream.aiter_bytes(), max_bytes=max_bytes
                    )
                    ct = infer_media_type(
                        src_row.filename,
                        mime_type,
                        upstream.headers.get("content-type"),
                    )
                    return data, src_row.filename, ct
                finally:
                    await close_onedrive_media(client, upstream)
        except Exception as exc:
            if exc.__class__.__name__ == "McpToolExecutionError":
                raise
            raise McpToolExecutionError(
                "asset_content_unavailable",
                "Unable to stream asset content from connected source provider.",
            ) from exc

    raise McpToolExecutionError(
        "asset_content_unavailable",
        f"Binary content for asset '{asset_id}' is unavailable in Managed Storage or connected source.",
    )


async def _validate_external_https_target(
    raw_url: str,
    *,
    dns_resolver=resolve_hostname,
) -> tuple[str, tuple[str, ...]]:
    from app.modules.mcp.tools import McpToolExecutionError

    parsed = urlsplit(raw_url)
    if parsed.scheme.lower() != "https":
        raise McpToolExecutionError(
            "unsafe_file_url",
            "External 'file_url' must use HTTPS.",
        )
    if not parsed.hostname:
        raise McpToolExecutionError(
            "unsafe_file_url",
            "External 'file_url' hostname is required.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise McpToolExecutionError(
            "unsafe_file_url",
            "External 'file_url' must not contain embedded credentials.",
        )
    hostname = parsed.hostname.rstrip(".").lower()
    try:
        addresses: tuple[str, ...] = (hostname,) if ipaddress.ip_address(hostname) else ()
    except ValueError:
        try:
            addresses = await dns_resolver(hostname)
        except OSError as exc:
            raise McpToolExecutionError(
                "unsafe_file_url",
                "External 'file_url' hostname could not be resolved.",
            ) from exc
    if not addresses:
        raise McpToolExecutionError(
            "unsafe_file_url",
            "External 'file_url' hostname did not resolve to any address.",
        )
    validated: list[str] = []
    for raw_addr in addresses:
        try:
            addr = ipaddress.ip_address(raw_addr)
        except ValueError as exc:
            raise McpToolExecutionError(
                "unsafe_file_url",
                "External 'file_url' resolved to an invalid IP address.",
            ) from exc
        if addr in CLOUD_METADATA_ADDRESSES or not addr.is_global:
            raise McpToolExecutionError(
                "unsafe_file_url",
                "External 'file_url' resolves to a non-public or disallowed address.",
            )
        validated.append(str(addr))
    return hostname, tuple(validated)


async def download_external_https_bytes(
    url: str,
    *,
    max_bytes: int = MAX_MCP_UPLOAD_BYTES,
    dns_resolver=resolve_hostname,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bytes, str | None, str | None]:
    from app.modules.mcp.tools import McpToolExecutionError

    current_url = url.strip()
    timeout = httpx.Timeout(20.0, connect=5.0)
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    ) as client:
        for redirect_idx in range(4):
            hostname, addresses = await _validate_external_https_target(
                current_url, dns_resolver=dns_resolver
            )
            pinned_url, host_header = SecureImageDownloader._pin_url(current_url, addresses[0])
            try:
                async with client.stream(
                    "GET",
                    pinned_url,
                    headers={"Host": host_header, "Accept": "image/*,application/zip,*/*;q=0.8"},
                    extensions={"sni_hostname": hostname},
                ) as response:
                    if response.status_code in REDIRECT_STATUSES:
                        loc = response.headers.get("location")
                        if not loc or redirect_idx >= 3:
                            raise McpToolExecutionError(
                                "file_url_download_failed",
                                "External 'file_url' exceeded redirect limits.",
                            )
                        current_url = urljoin(current_url, loc)
                        continue
                    if response.status_code >= 400:
                        raise McpToolExecutionError(
                            "file_url_download_failed",
                            f"External 'file_url' returned HTTP {response.status_code}.",
                        )
                    declared_len = response.headers.get("content-length")
                    if declared_len and declared_len.isdigit() and int(declared_len) > max_bytes:
                        raise McpToolExecutionError(
                            "payload_too_large",
                            f"External 'file_url' exceeds {max_bytes} bytes.",
                        )
                    data = await _read_async_chunks_bounded(
                        response.aiter_bytes(65536), max_bytes=max_bytes
                    )
                    if not data:
                        raise McpToolExecutionError(
                            "invalid_arguments",
                            "External 'file_url' returned an empty body.",
                        )
                    raw_ct = (response.headers.get("content-type") or "").split(";", 1)[0].strip()
                    url_name = PurePosixPath(unquote(urlsplit(current_url).path)).name or None
                    return data, url_name, (raw_ct or None)
            except McpToolExecutionError:
                raise
            except httpx.HTTPError as exc:
                raise McpToolExecutionError(
                    "file_url_download_failed",
                    "Failed to download external 'file_url'.",
                ) from exc
    raise McpToolExecutionError("file_url_download_failed", "Failed to download external 'file_url'.")


def _is_internal_cam_url(raw_url: str, *, request: Request | None = None) -> tuple[bool, str, str]:
    parts = urlsplit(raw_url.strip())
    if not parts.scheme and not parts.netloc:
        return parts.path.startswith("/api/"), parts.path, parts.query
    origins = {resolve_public_origin(mcp_auth.get_settings(), request).casefold()}
    if request is not None:
        req_base = str(getattr(request, "base_url", "") or "").strip().rstrip("/")
        if req_base:
            origins.add(req_base.casefold())
    origin = f"{parts.scheme}://{parts.netloc}".rstrip("/").casefold()
    if origin in origins and parts.path.startswith("/api/"):
        return True, parts.path, parts.query
    return False, parts.path, parts.query


async def _try_load_managed_internal_media(
    session: Session,
    *,
    context: McpAuthContext,
    kind: str,
    groups: dict[str, str],
    path: str,
    kept_pairs: Sequence[tuple[str, str]],
    max_bytes: int,
) -> tuple[bytes, str | None, str | None] | None:
    tenant = context.tenant_id
    principal = context.principal
    entity_id = groups.get("id") or ""

    remote_id: str | None = None
    content_type = "image/png"
    size_bytes: int | None = None
    filename: str | None = None
    storage_asset_key = f"mcp-media:{kind}:{entity_id}"

    if kind == "explorer":
        item_id = groups.get("item_id") or ""
        ext_src_id = next((v for k, v in kept_pairs if k == "external_source_id" and v), None)
        if ext_src_id and item_id:
            aid = session.scalar(
                select(AssetSourceLinkModel.asset_id)
                .join(
                    SourceAssetModel,
                    (SourceAssetModel.tenant_id == AssetSourceLinkModel.tenant_id)
                    & (SourceAssetModel.id == AssetSourceLinkModel.source_asset_id),
                )
                .where(
                    AssetSourceLinkModel.tenant_id == tenant,
                    SourceAssetModel.tenant_id == tenant,
                    SourceAssetModel.external_source_id == ext_src_id,
                    SourceAssetModel.external_asset_id == item_id,
                    SourceAssetModel.deleted_at.is_(None),
                )
            )
            if aid:
                return await load_tenant_asset_bytes(
                    session,
                    tenant=tenant,
                    principal=principal,
                    asset_id=str(aid),
                    max_bytes=max_bytes,
                )
        return None

    if kind == "rrugc_keyword_image":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        row = session.scalar(
            select(RrugcKeywordImageJobModel).where(
                RrugcKeywordImageJobModel.tenant_id == tenant,
                RrugcKeywordImageJobModel.id == entity_id,
            )
        )
        if row is not None and row.output_remote_file_id:
            remote_id = row.output_remote_file_id
            filename = f"keyword-image-{entity_id}.png"

    elif kind == "rrugc_gen_job":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        stage = groups.get("stage") or ""
        ver_str = path.rstrip("/").rsplit("/", 1)[-1]
        if ver_str.isdigit():
            stage_vals = ("colorway", "stage2") if stage == "stage2" else (stage,)
            ver = session.scalar(
                select(RrugcImageOutputVersionModel).where(
                    RrugcImageOutputVersionModel.tenant_id == tenant,
                    RrugcImageOutputVersionModel.stage.in_(stage_vals),
                    RrugcImageOutputVersionModel.job_id == entity_id,
                    RrugcImageOutputVersionModel.version == int(ver_str),
                )
            )
            if ver is not None and ver.remote_file_id:
                remote_id = ver.remote_file_id
                content_type = ver.content_type or "image/png"
                size_bytes = ver.size_bytes
                filename = ver.output_name or f"{stage}-{entity_id}-v{ver_str}.png"

    elif kind == "rrugc_ecommerce":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        ec = session.scalar(
            select(RrugcEcommerceJobModel).where(
                RrugcEcommerceJobModel.tenant_id == tenant,
                RrugcEcommerceJobModel.id == entity_id,
            )
        )
        if ec is not None and ec.output_remote_file_id:
            remote_id = ec.output_remote_file_id
            filename = f"ecommerce-{entity_id}.png"

    elif kind == "rrugc_colorway":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        cw = session.scalar(
            select(RrugcColorwayJobModel).where(
                RrugcColorwayJobModel.tenant_id == tenant,
                RrugcColorwayJobModel.id == entity_id,
            )
        )
        if cw is not None and cw.output_remote_file_id:
            remote_id = cw.output_remote_file_id
            filename = f"colorway-{entity_id}.png"

    elif kind == "rrugc_stage2_job" and path.endswith("/output"):
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        s2 = session.scalar(
            select(RrugcStage2JobModel).where(
                RrugcStage2JobModel.tenant_id == tenant,
                RrugcStage2JobModel.id == entity_id,
            )
        )
        if s2 is not None and s2.output_remote_file_id:
            remote_id = s2.output_remote_file_id
            filename = f"stage4-{entity_id}.png"

    elif kind == "rrugc_product_ref":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        prod_id = groups.get("product_id") or ""
        pref = session.scalar(
            select(RrugcProductReferenceModel).where(
                RrugcProductReferenceModel.tenant_id == tenant,
                RrugcProductReferenceModel.product_id == prod_id,
                RrugcProductReferenceModel.id == entity_id,
            )
        )
        if pref is not None and pref.remote_file_id:
            remote_id = pref.remote_file_id
            filename = f"product-ref-{entity_id}.{pref.image_format or 'png'}"
            content_type = f"image/{(pref.image_format or 'png').lower()}"

    elif kind == "rrugc_reference_asset":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        ref_a = session.scalar(
            select(RrugcReferenceAssetModel).where(
                RrugcReferenceAssetModel.tenant_id == tenant,
                RrugcReferenceAssetModel.id == entity_id,
            )
        )
        if ref_a is not None and ref_a.remote_file_id:
            remote_id = ref_a.remote_file_id
            ext = (ref_a.image_format or "png").lower()
            filename = f"reference-{entity_id}.{ext}"
            content_type = f"image/{'jpeg' if ext == 'jpg' else ext}"

    elif kind == "rrugc_gen_attempt":
        if "realistic_review_ugc.read" not in principal.effective_permissions:
            return None
        ga = session.scalar(
            select(RrugcGenerationAttemptModel).where(
                RrugcGenerationAttemptModel.tenant_id == tenant,
                RrugcGenerationAttemptModel.id == entity_id,
            )
        )
        if ga is not None and ga.output_remote_file_id:
            remote_id = ga.output_remote_file_id
            filename = f"attempt-{entity_id}.png"

    elif kind == "rrugc_typo_ref":
        if "typography_reference.read" not in principal.effective_permissions:
            return None
        tref = session.scalar(
            select(RrugcTypographyReferenceModel).where(
                RrugcTypographyReferenceModel.tenant_id == tenant,
                RrugcTypographyReferenceModel.id == entity_id,
            )
        )
        if tref is not None and tref.asset_id:
            return await load_tenant_asset_bytes(
                session,
                tenant=tenant,
                principal=principal,
                asset_id=tref.asset_id,
                max_bytes=max_bytes,
            )

    elif kind == "rrugc_typo_history":
        if (
            "realistic_review_ugc.read" not in principal.effective_permissions
            or "typography_reference.read" not in principal.effective_permissions
            or not typography_router._tenant_can_use_v2(tenant)
        ):
            return None
        ver_str = path.rstrip("/").rsplit("/", 1)[-1]
        if ver_str.isdigit():
            ver = session.scalar(
                select(RrugcImageOutputVersionModel).where(
                    RrugcImageOutputVersionModel.tenant_id == tenant,
                    RrugcImageOutputVersionModel.stage == HISTORY_STAGE,
                    RrugcImageOutputVersionModel.job_id == entity_id,
                    RrugcImageOutputVersionModel.version == int(ver_str),
                )
            )
            if ver is not None and ver.remote_file_id:
                remote_id = ver.remote_file_id
                content_type = ver.content_type or "image/png"
                size_bytes = ver.size_bytes
                filename = ver.output_name or f"typo-v2-{entity_id}-v{ver_str}.png"

    if not remote_id:
        return None
    try:
        opened = await _open_managed_storage_bytes(
            tenant_id=tenant,
            asset_id=storage_asset_key,
            remote_file_id=remote_id,
            content_type=content_type,
            size_bytes=size_bytes,
            max_bytes=max_bytes,
        )
        if opened is not None:
            return opened[0], filename, opened[1]
    except StorageProviderError:
        return None
    return None


async def load_url_bytes(
    raw_url: str,
    *,
    session: Session | None,
    context: McpAuthContext,
    request: Request | None = None,
    max_bytes: int = MAX_MCP_UPLOAD_BYTES,
) -> tuple[bytes, str | None, str | None]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    is_internal, path, raw_query = _is_internal_cam_url(raw_url, request=request)
    if not is_internal:
        return await download_external_https_bytes(raw_url, max_bytes=max_bytes)

    _, kept_pairs, _ = _canonical_query_without_ticket(raw_query)
    matched = match_mcp_media_target(path, kept_pairs)
    if matched is None:
        raise McpToolExecutionError(
            "unsafe_file_url",
            "Internal CAM URL is not an authorized media endpoint.",
        )

    def _check_and_try_managed(db_sess: Session) -> None:
        try:
            _verify_non_tiktokshop_media_target(
                db_sess,
                tenant_id=context.tenant_id,
                kind=matched[0],
                groups=matched[1],
            )
            _enforce_explorer_viewer_folder_scope(
                db_sess,
                principal=context.principal,
                kind=matched[0],
                groups=matched[1],
                query_items=kept_pairs,
                has_ticket=False,
            )
        except Exception as exc:
            raise McpToolExecutionError(
                "permission_denied",
                "Internal CAM media URL is not accessible for this MCP credential.",
            ) from exc

    if session is not None:
        _check_and_try_managed(session)
        direct = await _try_load_managed_internal_media(
            session,
            context=context,
            kind=matched[0],
            groups=matched[1],
            path=unquote(path),
            kept_pairs=kept_pairs,
            max_bytes=max_bytes,
        )
        if direct is not None:
            return direct
    else:
        with mcp_tools.SessionLocal() as db_sess:
            _check_and_try_managed(db_sess)
            direct = await _try_load_managed_internal_media(
                db_sess,
                context=context,
                kind=matched[0],
                groups=matched[1],
                path=unquote(path),
                kept_pairs=kept_pairs,
                max_bytes=max_bytes,
            )
            if direct is not None:
                return direct

    app = getattr(request, "app", None) if request is not None else None
    if app is not None and context.secret_hash:
        settings = mcp_auth.get_settings()
        rel_with_q = f"{path}?{raw_query}" if raw_query else path
        signed = sign_mcp_media_url(
            rel_with_q,
            context=context,
            base_origin="http://cam.internal",
            settings=settings,
            ttl_seconds=120,
        )
        signed_parts = urlsplit(signed)
        target_rel = (
            f"{signed_parts.path}?{signed_parts.query}"
            if signed_parts.query
            else signed_parts.path
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://cam.internal",
            timeout=15.0,
        ) as client:
            resp = await client.get(target_rel)
            if resp.status_code == 200 and resp.content:
                if len(resp.content) > max_bytes:
                    raise McpToolExecutionError(
                        "payload_too_large",
                        f"Internal media payload exceeds {max_bytes} bytes.",
                    )
                ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip() or None
                fname = PurePosixPath(unquote(path)).name or None
                return resp.content, fname, ct

    raise McpToolExecutionError(
        "media_unavailable",
        "Requested CAM media content could not be loaded.",
    )


async def resolve_mcp_upload_file(
    arguments: dict[str, Any],
    *,
    session: Session,
    context: McpAuthContext,
    request: Request | None = None,
    default_filename: str,
    default_content_type: str,
    max_bytes: int = MAX_MCP_UPLOAD_BYTES,
) -> UploadFile:
    from app.modules.mcp.tools import McpToolExecutionError

    raw_b64 = str(arguments.get("file_base64") or "").strip()
    file_url = str(arguments.get("file_url") or "").strip()
    asset_id = str(arguments.get("asset_id") or "").strip()

    provided = sum((bool(raw_b64), bool(file_url), bool(asset_id)))
    if provided == 0:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide 'file_base64', 'file_url', or 'asset_id' for file upload actions.",
        )
    if provided > 1:
        raise McpToolExecutionError(
            "invalid_arguments",
            "Provide only one upload source ('file_base64', 'file_url', or 'asset_id').",
        )

    explicit_filename = _opt_str(arguments, "filename")
    explicit_ct = _opt_str(arguments, "content_type")

    if raw_b64:
        content_type = explicit_ct or default_content_type
        b64_body = raw_b64
        if b64_body.startswith("data:") and "," in b64_body:
            header, b64_body = b64_body.split(",", 1)
            mime_part = header[5:].split(";", 1)[0].strip()
            if mime_part and not explicit_ct:
                content_type = mime_part
        try:
            decoded = base64.b64decode(b64_body, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise McpToolExecutionError(
                "invalid_arguments",
                "Invalid base64 encoding in 'file_base64'.",
            ) from exc
        if not decoded:
            raise McpToolExecutionError("invalid_arguments", "Decoded upload payload is empty.")
        if len(decoded) > max_bytes:
            raise McpToolExecutionError(
                "payload_too_large",
                f"Decoded upload exceeds {max_bytes} bytes.",
            )
        return UploadFile(
            filename=explicit_filename or default_filename,
            file=io.BytesIO(decoded),
            headers=Headers({"content-type": content_type}),
        )

    if asset_id:
        data, src_name, src_ct = await load_tenant_asset_bytes(
            session,
            tenant=context.tenant_id,
            principal=context.principal,
            asset_id=asset_id,
            max_bytes=max_bytes,
        )
        return UploadFile(
            filename=explicit_filename or src_name or default_filename,
            file=io.BytesIO(data),
            headers=Headers({"content-type": explicit_ct or src_ct or default_content_type}),
        )

    data, url_name, url_ct = await load_url_bytes(
        file_url,
        session=session,
        context=context,
        request=request,
        max_bytes=max_bytes,
    )
    return UploadFile(
        filename=explicit_filename or url_name or default_filename,
        file=io.BytesIO(data),
        headers=Headers({"content-type": explicit_ct or url_ct or default_content_type}),
    )


def encode_webp_inline_thumbnail(
    raw_bytes: bytes,
    *,
    max_dim: int = INLINE_IMAGE_MAX_DIM,
    quality: int = INLINE_IMAGE_WEBP_QUALITY,
) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw_bytes)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_INLINE_IMAGE_PIXELS:
                raise ValueError("Image dimensions exceed safety bounds.")
            transposed = ImageOps.exif_transpose(img)
            work = transposed if transposed is not None else img.copy()
            has_alpha = "A" in work.getbands() or "transparency" in work.info
            if work.mode not in {"RGB", "RGBA"}:
                work = work.convert("RGBA" if has_alpha else "RGB")
            work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            work.save(out, format="WEBP", quality=quality, method=4)
            return base64.b64encode(out.getvalue()).decode("ascii")


def _push_url(acc: list[str], candidate: Any) -> None:
    if not isinstance(candidate, str):
        return
    val = candidate.strip()
    if not val:
        return
    low = val.lower().split("?", 1)[0]
    if low.endswith((".mp4", ".mov", ".webm", ".mkv", ".avi", ".pdf", ".zip")) or "/video" in low:
        return
    if val not in acc:
        acc.append(val)


def _extract_candidate_image_urls(tool_name: str, payload: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    if tool_name == "cam_review_board_query":
        issue = payload.get("issue")
        if isinstance(issue, dict):
            asset = issue.get("asset")
            if isinstance(asset, dict):
                _push_url(urls, asset.get("preview_url"))
                _push_url(urls, asset.get("image_url"))
        return urls

    if tool_name == "cam_get_asset":
        asset = payload.get("asset")
        if isinstance(asset, dict):
            _push_url(urls, asset.get("preview_url"))
            _push_url(urls, asset.get("image_url"))
        for src in payload.get("sources") or []:
            if isinstance(src, dict) and not src.get("deleted"):
                _push_url(urls, src.get("preview_url"))
                _push_url(urls, src.get("image_url"))
        return urls

    if tool_name == "cam_gatorhats_get_item":
        itype = str(payload.get("item_type") or "")
        if itype == "keyword":
            for job in payload.get("stage1_image_jobs") or []:
                if isinstance(job, dict):
                    for ver in job.get("versions") or []:
                        if isinstance(ver, dict):
                            _push_url(urls, ver.get("thumbnail_url") or ver.get("output_url"))
                    _push_url(urls, job.get("thumbnail_url") or job.get("output_url"))
            for u in payload.get("image_urls") or []:
                _push_url(urls, u)
            kw = payload.get("keyword")
            if isinstance(kw, dict):
                _push_url(urls, kw.get("source_image_url"))
        elif itype == "product":
            prod = payload.get("product")
            if isinstance(prod, dict):
                _push_url(urls, prod.get("primary_image_url"))
                for u in prod.get("reference_image_urls") or []:
                    _push_url(urls, u)
            for ref in payload.get("references") or []:
                if isinstance(ref, dict) and not ref.get("archived_at"):
                    _push_url(urls, ref.get("image_url"))
        elif itype == "source_plan":
            sp = payload.get("source_plan")
            if isinstance(sp, dict):
                _push_url(urls, sp.get("thumbnail_url") or sp.get("image_url"))
            for key in ("ecommerce_jobs", "colorway_jobs", "stage4_jobs"):
                for job in payload.get(key) or []:
                    if isinstance(job, dict):
                        _push_url(urls, job.get("thumbnail_url") or job.get("output_url"))
        elif itype == "campaign":
            for cand in payload.get("top_candidates") or []:
                if isinstance(cand, dict):
                    _push_url(urls, cand.get("thumbnail_url") or cand.get("image_url"))
        elif itype == "candidate":
            cand = payload.get("candidate")
            if isinstance(cand, dict):
                _push_url(urls, cand.get("thumbnail_url") or cand.get("image_url"))
            for att in payload.get("generation_attempts") or []:
                if isinstance(att, dict):
                    _push_url(urls, att.get("thumbnail_url") or att.get("output_url"))
        elif itype == "job":
            job = payload.get("job")
            if isinstance(job, dict):
                _push_url(urls, job.get("thumbnail_url") or job.get("output_url"))
            for ver in payload.get("output_versions") or []:
                if isinstance(ver, dict):
                    _push_url(urls, ver.get("thumbnail_url") or ver.get("output_url"))
        elif itype == "typography_reference":
            ref = payload.get("reference")
            if isinstance(ref, dict):
                _push_url(urls, ref.get("thumbnail_url") or ref.get("image_url"))
        return urls

    if tool_name == "cam_etsy_spy_get_listing":
        for d in payload.get("designs") or []:
            if isinstance(d, dict):
                _push_url(urls, d.get("thumbnail_url") or d.get("original_url"))
        for rev in payload.get("internal_reviews") or []:
            if isinstance(rev, dict):
                _push_url(urls, rev.get("thumbnail_url") or rev.get("original_url"))
        gal = payload.get("listing_gallery")
        if isinstance(gal, dict):
            for grp in gal.get("groups") or []:
                if isinstance(grp, dict):
                    for slot in grp.get("slots") or grp.get("images") or []:
                        if isinstance(slot, dict):
                            _push_url(
                                urls,
                                slot.get("previewUrl")
                                or slot.get("thumbnailUrl")
                                or slot.get("originalUrl"),
                            )
        obs = payload.get("primary_observation")
        if isinstance(obs, dict):
            _push_url(urls, obs.get("thumbnailUrl") or obs.get("fullImageUrl"))
    return urls


async def build_inline_image_content_blocks(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    signed_output: Any,
    context: McpAuthContext,
    request: Request | None = None,
) -> list[dict[str, str]]:
    from app.modules.mcp import tools as mcp_tools
    from app.modules.mcp.tools import McpToolExecutionError

    if tool_name not in INLINE_VISION_TOOL_NAMES:
        return []
    raw_flag = arguments.get("include_inline_image", False)
    if not isinstance(raw_flag, bool):
        raise McpToolExecutionError(
            "invalid_arguments",
            "'include_inline_image' must be a boolean.",
        )
    if not raw_flag or not isinstance(signed_output, dict):
        return []

    raw_max = arguments.get("max_inline_images")
    if raw_max is None:
        max_images = 1
    elif isinstance(raw_max, bool) or not isinstance(raw_max, int) or not 1 <= raw_max <= 4:
        raise McpToolExecutionError(
            "invalid_arguments",
            "'max_inline_images' must be an integer between 1 and 4.",
        )
    else:
        max_images = raw_max

    blocks: list[dict[str, str]] = []

    if tool_name == "cam_review_board_query":
        principal = context.principal
        can_read_assets = "assets.read" in principal.effective_permissions and (
            principal.platform_admin
            or principal.navigation_modules is None
            or "assets" in principal.navigation_modules
        )
        issue_obj = signed_output.get("issue")
        asset_obj = issue_obj.get("asset") if isinstance(issue_obj, dict) else None
        direct_aid = asset_obj.get("asset_id") if isinstance(asset_obj, dict) else None
        direct_mime = str((asset_obj or {}).get("media_type") or "").lower()
        if (
            can_read_assets
            and isinstance(direct_aid, str)
            and direct_aid
            and (not direct_mime or direct_mime.startswith("image/"))
        ):
            try:
                with mcp_tools.SessionLocal() as db_sess:
                    raw_bytes, _, _ = await load_tenant_asset_bytes(
                        db_sess,
                        tenant=context.tenant_id,
                        principal=principal,
                        asset_id=direct_aid,
                        max_bytes=MAX_INLINE_IMAGE_FETCH_BYTES,
                    )
                b64_webp = encode_webp_inline_thumbnail(raw_bytes)
                blocks.append({"type": "image", "data": b64_webp, "mimeType": "image/webp"})
                if len(blocks) >= max_images:
                    return blocks
            except (Exception, UnidentifiedImageError):
                pass

    if tool_name == "cam_get_asset":
        asset_obj = signed_output.get("asset")
        direct_aid = asset_obj.get("id") if isinstance(asset_obj, dict) else None
        direct_mime = str((asset_obj or {}).get("mime_type") or "").lower()
        if isinstance(direct_aid, str) and direct_aid and (
            not direct_mime or direct_mime.startswith("image/")
        ):
            try:
                with mcp_tools.SessionLocal() as db_sess:
                    raw_bytes, _, _ = await load_tenant_asset_bytes(
                        db_sess,
                        tenant=context.tenant_id,
                        principal=context.principal,
                        asset_id=direct_aid,
                        max_bytes=MAX_INLINE_IMAGE_FETCH_BYTES,
                    )
                b64_webp = encode_webp_inline_thumbnail(raw_bytes)
                blocks.append({"type": "image", "data": b64_webp, "mimeType": "image/webp"})
                if len(blocks) >= max_images:
                    return blocks
            except (Exception, UnidentifiedImageError):
                pass

    candidates = _extract_candidate_image_urls(tool_name, signed_output)
    for url in candidates:
        if len(blocks) >= max_images:
            break
        try:
            raw_bytes, _, _ = await load_url_bytes(
                url,
                session=None,
                context=context,
                request=request,
                max_bytes=MAX_INLINE_IMAGE_FETCH_BYTES,
            )
            b64_webp = encode_webp_inline_thumbnail(raw_bytes)
            blocks.append({"type": "image", "data": b64_webp, "mimeType": "image/webp"})
        except (Exception, UnidentifiedImageError) as exc:
            logger.debug("Skipping inline image candidate on %s: %s", tool_name, exc.__class__.__name__)
            continue

    return blocks
