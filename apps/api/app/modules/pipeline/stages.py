from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncContextManager, Protocol

from PIL import Image, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.domain.providers.contracts import AssetDownloadStream, AssetStorageProvider, StoreAssetInput
from app.modules.assets.content_dedup_service import ContentDeduplicationService
from app.modules.assets.repository import AssetRegistryRepository
from app.modules.pipeline.handlers import DownloadStageResult
from app.modules.pipeline.errors import InvalidPipelineContent, StorageSourceIdentityMismatch
from app.modules.ai_metadata.image_codecs import register_heif_decoder
from app.modules.pipeline.mime_types import SourceContentTooLarge, TemporaryDownloadCapacityReached, normalize_source_mime_type
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.storage.repository import ManagedStorageRepository
from app.modules.storage.service import ManagedAssetStorageService


class PipelineContentResolver(Protocol):
    def open(self, *, tenant_id: str, pipeline: AssetPipelineModel) -> AsyncContextManager[AssetDownloadStream]: ...


class ProviderDownloadStage:
    """Bounded, temporary-file download + validation + authoritative SHA dedup."""

    def __init__(self, session_factory: Callable[[], Session], resolver: PipelineContentResolver, *,
                 max_bytes: int = 25_000_000, max_pixels: int = 80_000_000,
                 temp_directory: str | None = None, max_temp_files: int = 2000,
                 download_timeout_seconds: float = 120.0,
                 google_drive_temp_folder_id: str | None = None,
                 google_drive_file_counter: Callable[[str, int], Awaitable[int]] | None = None):
        self.session_factory = session_factory
        self.resolver = resolver
        self.max_bytes = max_bytes
        self.max_pixels = max_pixels
        self.temp_directory = temp_directory
        self.max_temp_files = max_temp_files
        if download_timeout_seconds <= 0:
            raise ValueError("download_timeout_seconds must be positive")
        self.download_timeout_seconds = download_timeout_seconds
        self.google_drive_temp_folder_id = google_drive_temp_folder_id
        self.google_drive_file_counter = google_drive_file_counter

    async def execute(self, *, tenant_id: str, pipeline: AssetPipelineModel) -> DownloadStageResult:
        path: Path | None = None
        stream: AssetDownloadStream | None = None

        async def download() -> DownloadStageResult:
            nonlocal path, stream
            async with self.resolver.open(tenant_id=tenant_id, pipeline=pipeline) as stream:
                path, _ = await self._bounded_copy(stream.body)
                mime_type = self._validate(
                    path,
                    stream.content_type,
                    self._source_asset_mime_type(tenant_id, pipeline.source_asset_id),
                )
            with self.session_factory() as session:
                source_asset_id = pipeline.source_asset_id
                if not source_asset_id:
                    raise InvalidPipelineContent("download resolver did not attach a source asset")
                repository = AssetRegistryRepository(session)
                before = repository.find_linked_asset(tenant_id, source_asset_id)
                result = await ContentDeduplicationService(repository, enabled=True).ingest(
                    tenant_id=tenant_id, source_asset_id=source_asset_id,
                    content_stream=self._file_chunks(path), mime_type=mime_type,
                )
                return DownloadStageResult(
                    source_asset_id=source_asset_id, asset_id=result.asset.id,
                    content_hash=result.asset.content_hash,
                    duplicate=result.reused_asset and (before is None or before.id != result.asset.id),
                )

        try:
            return await asyncio.wait_for(download(), timeout=self.download_timeout_seconds)
        finally:
            if stream is not None:
                await stream.close()
            if path is not None:
                path.unlink(missing_ok=True)

    async def _bounded_copy(self, body: AsyncIterator[bytes]) -> tuple[Path, int]:
        if self.google_drive_temp_folder_id and self.google_drive_file_counter:
            files = await self.google_drive_file_counter(
                self.google_drive_temp_folder_id, self.max_temp_files
            )
            if files >= self.max_temp_files:
                raise TemporaryDownloadCapacityReached(
                    "Google Drive temporary folder has "
                    f"{files} files; downloads pause at {self.max_temp_files}"
                )
            return await self._copy_to_local_temp_file(body)

        directory = Path(self.temp_directory or tempfile.gettempdir())
        try:
            files = sum(1 for entry in directory.iterdir() if entry.is_file())
        except OSError as exc:
            raise TemporaryDownloadCapacityReached("pipeline temporary directory is unavailable") from exc
        if files >= self.max_temp_files:
            raise TemporaryDownloadCapacityReached(
                f"pipeline temporary directory has {files} files; downloads pause at {self.max_temp_files}"
            )
        return await self._copy_to_local_temp_file(body)

    async def _copy_to_local_temp_file(self, body: AsyncIterator[bytes]) -> tuple[Path, int]:
        descriptor, name = tempfile.mkstemp(prefix="cam-pipeline-", suffix=".asset", dir=self.temp_directory)
        os.close(descriptor)
        path = Path(name)
        size = 0
        try:
            with path.open("wb") as output:
                async for chunk in body:
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise SourceContentTooLarge("source content exceeds configured byte limit")
                    output.write(chunk)
            if size == 0:
                raise InvalidPipelineContent("source content is empty")
            return path, size
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def _source_asset_mime_type(self, tenant_id: str, source_asset_id: str | None) -> str:
        if not source_asset_id:
            return ""
        with self.session_factory() as session:
            source_asset = AssetRegistryRepository(session).get_source_asset(tenant_id, source_asset_id)
            return source_asset.mime_type if source_asset is not None else ""

    @staticmethod
    def _read_ftyp_brands(header: bytes) -> tuple[bytes, ...]:
        """Read the ISO-BMFF major and compatible brands from a complete ftyp box."""
        if len(header) < 16 or header[4:8] != b"ftyp":
            return ()
        box_size = int.from_bytes(header[:4], "big")
        if box_size < 16 or box_size > len(header):
            return ()
        return (header[8:12], *(header[offset:offset + 4] for offset in range(16, box_size, 4)))

    @classmethod
    def _detect_iso_bmff_image_type(cls, header: bytes, source_mime_type: str = "") -> str | None:
        brands = set(cls._read_ftyp_brands(header))
        if not brands:
            return None
        if brands & {b"avif", b"avis"}:
            return "image/avif"
        # HEIF major/compatible brands recognised by pillow-heif's Pillow plugin.
        heif_brands = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"msf1"}
        if brands & heif_brands:
            return "image/heic" if normalize_source_mime_type(source_mime_type).startswith("image/heic") else "image/heif"
        # mif1 is the generic HEIF base brand. It is safe only with a trusted
        # SourceAsset HEIF-family declaration; by itself it must not reclassify
        # arbitrary ISO-BMFF files as image content.
        if b"mif1" in brands and normalize_source_mime_type(source_mime_type) in {
            "image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence",
        }:
            return "image/heic" if normalize_source_mime_type(source_mime_type).startswith("image/heic") else "image/heif"
        return None

    def _validate(self, path: Path, declared_type: str, source_mime_type: str = "") -> str:
        with path.open("rb") as source:
            header = source.read(4096)
        normalized_type = normalize_source_mime_type(declared_type)
        normalized_source_type = normalize_source_mime_type(source_mime_type)
        bmff_image_type = self._detect_iso_bmff_image_type(header, normalized_source_type)
        image = (
            header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
            or (len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP")
            or bmff_image_type is not None
        )
        expected_bmff_image = normalized_source_type in {
            "image/avif", "image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence",
        }
        if expected_bmff_image and bmff_image_type is None:
            raise InvalidPipelineContent("declared image content has an invalid ISO-BMFF image signature")
        # Only after known image brands have been excluded may a generic ftyp
        # container continue through the video path.
        video = len(header) >= 12 and header[4:8] == b"ftyp"
        if image:
            if bmff_image_type in {"image/heic", "image/heif"} and not register_heif_decoder():
                raise InvalidPipelineContent("HEIF image decoder is unavailable")
            try:
                with Image.open(path) as decoded:
                    width, height = decoded.size
                    if width * height > self.max_pixels:
                        raise SourceContentTooLarge("image exceeds configured pixel limit")
                    decoded.verify()
            except (UnidentifiedImageError, OSError) as exc:
                raise InvalidPipelineContent("image decode validation failed") from exc
            if bmff_image_type is not None:
                return bmff_image_type
            return normalized_type if normalized_type.startswith("image/") else "image/unknown"
        if video:
            return normalized_type if normalized_type.startswith("video/") else "video/mp4"
        raise InvalidPipelineContent("unsupported file signature")

    @staticmethod
    async def _file_chunks(path: Path, chunk_size: int = 64 * 1024) -> AsyncIterator[bytes]:
        with path.open("rb") as source:
            while chunk := source.read(chunk_size):
                yield chunk


class ProviderStorageStage:
    """Verify reopened source bytes before any managed storage write."""

    def __init__(self, session_factory: Callable[[], Session], resolver: PipelineContentResolver,
                 provider: AssetStorageProvider, *, staging_folder_id: str | None = None,
                 staging_max_bytes: int = 0, max_source_bytes: int = 25_000_000,
                 download_timeout_seconds: float = 120.0):
        if max_source_bytes <= 0 or download_timeout_seconds <= 0:
            raise ValueError("storage source limits must be positive")
        self.session_factory = session_factory
        self.resolver = resolver
        self.provider = provider
        self.staging_folder_id = staging_folder_id
        self.staging_max_bytes = staging_max_bytes
        self.max_source_bytes = max_source_bytes
        self.download_timeout_seconds = download_timeout_seconds

    async def execute(self, *, tenant_id: str, pipeline: AssetPipelineModel) -> None:
        if pipeline.tenant_id != tenant_id or not pipeline.asset_id or not pipeline.content_hash:
            raise InvalidPipelineContent("pipeline asset identity is incomplete")

        # The initial download stage already caps source bytes at 25 MB.
        # Validate a bounded immutable snapshot before acquiring a Drive slot.
        # Reopening the provider stream during upload could race a source edit.
        async def snapshot():
            content = bytearray()
            digest = hashlib.sha256()
            async with self.resolver.open(tenant_id=tenant_id, pipeline=pipeline) as stream:
                try:
                    if stream.status_code != 200:
                        raise StorageSourceIdentityMismatch("Storage requires the complete source object.")
                    async for chunk in stream.body:
                        if len(content) + len(chunk) > self.max_source_bytes:
                            raise SourceContentTooLarge("Storage source exceeds the byte limit.")
                        digest.update(chunk)
                        content.extend(chunk)
                    mime = stream.content_type
                finally:
                    await stream.close()
            if not content or digest.hexdigest() != pipeline.content_hash:
                raise StorageSourceIdentityMismatch("Source bytes do not match the persisted asset identity.")
            return bytes(content), mime

        raw, mime = await asyncio.wait_for(snapshot(), timeout=self.download_timeout_seconds)

        async def body():
            for offset in range(0, len(raw), 64 * 1024):
                yield raw[offset:offset + 64 * 1024]

        with self.session_factory() as session:
            await ManagedAssetStorageService(
                AssetRegistryRepository(session), ManagedStorageRepository(session), enabled=True,
                staging_folder_id=self.staging_folder_id,
                staging_max_bytes=self.staging_max_bytes,
            ).store(
                StoreAssetInput(
                    tenant_id=tenant_id, asset_id=pipeline.asset_id,
                    content_hash=pipeline.content_hash, body=body(),
                    content_type=mime, size_bytes=len(raw), replay_bytes=raw,
                ),
                self.provider,
            )
