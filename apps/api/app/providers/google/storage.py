from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import PurePath
from urllib.parse import urlsplit

import httpx

from app.domain.providers.contracts import (
    AssetStorageProvider,
    DeleteStoredAssetInput,
    StorageProviderError,
    OpenStoredAssetInput,
    StoredAssetReadStream,
    StoreAssetInput,
    StoredAsset,
    StoredMetadataSidecar,
    StoreMetadataSidecarInput,
)


def _escape_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDriveAssetStorage(AssetStorageProvider):
    """Managed storage adapter; credentials are independent from Source Drive."""

    provider_name = "google_drive_managed"
    token_uri = "https://oauth2.googleapis.com/token"

    def __init__(
        self,
        storage_access_token: str | None = None,
        *,
        root_folder_id: str,
        transport: httpx.AsyncBaseTransport | None = None,
        refresh_token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        credentials_rejected: Callable[[], None] | None = None,
    ):
        if not root_folder_id:
            raise ValueError("managed storage root folder ID is required")
        if not refresh_token and not storage_access_token:
            raise ValueError("managed storage credentials are required")
        if refresh_token and (not client_id or not client_secret):
            raise ValueError(
                "managed storage refresh token requires Google client credentials"
            )
        self._static_access_token = storage_access_token
        self._refresh_token = refresh_token
        self._client_id = client_id
        self._client_secret = client_secret
        self._cached_access_token: str | None = None
        self._access_token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._root_folder_id = root_folder_id
        self._transport = transport
        self._clock = clock
        self._credentials_rejected = credentials_rejected
        self._credentials_invalid = False

    @property
    def credentials_invalid(self) -> bool:
        """Expose only the permanent rejection latch, never credential material."""
        return self._credentials_invalid

    async def open_asset(self, input: OpenStoredAssetInput) -> StoredAssetReadStream:
        access_token = await self._get_access_token()
        client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=httpx.Timeout(60, connect=10, read=60),
            transport=self._transport,
        )
        try:
            request = client.build_request(
                "GET",
                f"https://www.googleapis.com/drive/v3/files/{input.remote_file_id}",
                params={"alt": "media", "supportsAllDrives": "true"},
            )
            response = await client.send(request, stream=True)
            self._raise_for_status(response)
        except StorageProviderError:
            await client.aclose()
            raise
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            await client.aclose()
            raise StorageProviderError(
                "Google Drive managed asset read failed.", retryable=True
            ) from exc

        async def body():
            async for chunk in response.aiter_bytes():
                yield chunk

        closed = False

        async def close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            await response.aclose()
            await client.aclose()

        size_header = response.headers.get("content-length")
        return StoredAssetReadStream(
            body=body(),
            close=close,
            content_type=response.headers.get(
                "content-type", input.content_type or "application/octet-stream"
            ),
            size_bytes=(
                int(size_header) if size_header and size_header.isdigit() else input.size_bytes
            ),
        )

    async def get_access_token(self) -> str:
        """Return a short-lived managed-storage token to managed adapters.

        Refresh tokens and client secrets remain encapsulated by this provider.
        """
        return await self._get_access_token()

    async def count_folder_files_up_to(self, folder_id: str, limit: int) -> int:
        """Count active direct children, stopping once ``limit`` is reached.

        The bounded count is used as a back-pressure check for a managed
        Google Drive staging folder; it never exposes credentials to callers.
        """
        folder_id = str(folder_id or "").strip()
        if not folder_id:
            raise ValueError("Google Drive temporary folder ID is required")
        if limit < 1:
            return 0

        access_token = await self._get_access_token()
        files = 0
        page_token: str | None = None
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=httpx.Timeout(30, connect=10, read=30),
                transport=self._transport,
            ) as client:
                while files < limit:
                    params: dict[str, str] = {
                        "q": f"'{_escape_query(folder_id)}' in parents and trashed = false",
                        "pageSize": str(min(1000, limit - files)),
                        "fields": "nextPageToken,files(id)",
                        "supportsAllDrives": "true",
                        "includeItemsFromAllDrives": "true",
                    }
                    if page_token:
                        params["pageToken"] = page_token
                    response = await client.get(
                        "https://www.googleapis.com/drive/v3/files", params=params
                    )
                    self._raise_for_status(response)
                    payload = response.json()
                    files += len(payload.get("files") or [])
                    page_token = str(payload.get("nextPageToken") or "") or None
                    if not page_token:
                        break
        except StorageProviderError:
            raise
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Google Drive temporary folder count failed.", retryable=True
            ) from exc
        return files

    async def copy_asset_to_folder(
        self,
        *,
        tenant_id: str,
        asset_id: str,
        content_hash: str,
        source_remote_file_id: str,
        destination_folder_id: str,
        delivery_item_id: str,
        filename: str | None = None,
    ) -> StoredAsset:
        """Idempotently copy a managed asset into an explicitly configured Drive folder.

        Delivery copies are identified by the immutable RRUGC delivery item id, so a
        retry after a timeout can discover the already-created copy instead of
        duplicating the file.
        """
        destination_folder_id = str(destination_folder_id or "").strip()
        source_remote_file_id = str(source_remote_file_id or "").strip()
        delivery_item_id = str(delivery_item_id or "").strip()
        if not destination_folder_id or not source_remote_file_id or not delivery_item_id:
            raise ValueError("delivery copy requires source, destination, and item identity")

        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            async with httpx.AsyncClient(
                headers=headers,
                timeout=httpx.Timeout(60, connect=10, read=60),
                transport=self._transport,
            ) as client:
                query = (
                    f"'{_escape_query(destination_folder_id)}' in parents "
                    "and trashed = false "
                    "and appProperties has { key='cam_rrugc_delivery_item' "
                    f"and value='{_escape_query(delivery_item_id)}' }}"
                )
                existing_response = await client.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params={
                        "q": query,
                        "pageSize": "1",
                        "fields": "files(id,parents,webViewLink,size)",
                        "supportsAllDrives": "true",
                        "includeItemsFromAllDrives": "true",
                    },
                )
                self._raise_for_status(existing_response)
                existing = (existing_response.json().get("files") or [])
                if existing:
                    data = existing[0]
                else:
                    metadata: dict[str, object] = {
                        "parents": [destination_folder_id],
                        "appProperties": {
                            "cam_tenant_id": tenant_id,
                            "cam_asset_id": asset_id,
                            "cam_content_hash": content_hash,
                            "cam_rrugc_delivery_item": delivery_item_id,
                        },
                    }
                    if filename:
                        metadata["name"] = filename
                    copy_response = await client.post(
                        f"https://www.googleapis.com/drive/v3/files/{source_remote_file_id}/copy",
                        params={
                            "supportsAllDrives": "true",
                            "fields": "id,parents,webViewLink,size",
                        },
                        json=metadata,
                    )
                    self._raise_for_status(copy_response)
                    data = copy_response.json()
                remote_file_id = str(data.get("id") or "")
                if not remote_file_id:
                    raise StorageProviderError(
                        "Google Drive delivery copy returned no file ID.",
                        code="managed_storage_delivery_copy_invalid",
                        retryable=True,
                    )
                size = data.get("size")
                return StoredAsset(
                    storage_key=f"{self.provider_name}:{remote_file_id}",
                    content_hash=content_hash,
                    size_bytes=int(size) if str(size or "").isdigit() else None,
                    storage_provider=self.provider_name,
                    remote_file_id=remote_file_id,
                    remote_folder_id=destination_folder_id,
                    web_url=data.get("webViewLink"),
                )
        except StorageProviderError:
            raise
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Google Drive delivery copy failed.",
                code="managed_storage_delivery_copy_network_error",
                retryable=True,
            ) from exc

    async def delete_asset(self, input: DeleteStoredAssetInput) -> None:
        """Delete only a tracked managed-storage object, never a source object."""
        access_token = await self._get_access_token()
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=httpx.Timeout(60, connect=10, read=60),
                transport=self._transport,
            ) as client:
                metadata_response = await client.get(
                    f"https://www.googleapis.com/drive/v3/files/{input.remote_file_id}",
                    params={
                        "fields": "id,parents,trashed",
                        "supportsAllDrives": "true",
                    },
                )
                self._raise_for_status(metadata_response)
                metadata = metadata_response.json()
                parents = metadata.get("parents") or []
                if metadata.get("trashed") or self._root_folder_id not in parents:
                    raise StorageProviderError(
                        "Managed asset is outside the active storage folder.",
                        code="managed_storage_folder_mismatch",
                        retryable=False,
                    )
                response = await client.delete(
                    f"https://www.googleapis.com/drive/v3/files/{input.remote_file_id}",
                    params={"supportsAllDrives": "true"},
                )
                self._raise_for_status(response)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Google Drive managed asset deletion failed.",
                code="managed_storage_network_error",
                retryable=True,
            ) from exc

    async def verify_stored_content(self, input: StoreAssetInput, stored: StoredAsset) -> None:
        """Verify exact managed file metadata, not the echoed input hash."""
        file_id = stored.remote_file_id
        folder = str(input.destination_folder_id or "").strip() or self._root_folder_id
        if (not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", file_id)
            or stored.remote_folder_id != folder):
            raise StorageProviderError(
                "Managed storage file or folder identity invalid.",
                retryable=False, code="managed_storage_remote_identity_mismatch",
            )
        access_token = await self._get_access_token()
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=httpx.Timeout(60, connect=10, read=60),
                transport=self._transport,
            ) as client:
                response = await client.get(
                    f"https://www.googleapis.com/drive/v3/files/{file_id}",
                    params={"fields": "id,parents,trashed,size,sha256Checksum,appProperties",
                            "supportsAllDrives": "true"},
                )
                self._raise_for_status(response)
                data = response.json()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Managed storage content verification unavailable.",
                retryable=True, code="managed_storage_verification_network_error",
            ) from exc
        props = data.get("appProperties") if isinstance(data, dict) else None
        if (not isinstance(data, dict) or data.get("id") != file_id
            or data.get("parents") != [folder] or data.get("trashed") is not False
            or not isinstance(props, dict)
            or props.get("cam_tenant_id") != input.tenant_id
            or props.get("cam_asset_id") != input.asset_id
            or props.get("cam_content_hash") != input.content_hash):
            raise StorageProviderError(
                "Managed storage remote identity does not match expected asset.",
                retryable=False, code="managed_storage_remote_identity_mismatch",
            )
        checksum = data.get("sha256Checksum")
        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", checksum):
            raise StorageProviderError(
                "Managed storage SHA-256 evidence unavailable.",
                retryable=True, code="managed_storage_checksum_unavailable",
            )
        size = data.get("size")
        if isinstance(size, str) and re.fullmatch(r"[0-9]{1,19}", size):
            size = int(size)
        if type(size) is not int or size != input.size_bytes or checksum.lower() != input.content_hash:
            raise StorageProviderError(
                "Managed storage bytes do not match expected asset.",
                retryable=False, code="managed_storage_remote_identity_mismatch",
            )

    async def probe_existing_asset(
        self, input: StoreAssetInput, *, expected_remote_file_id: str | None = None,
    ) -> StoredAsset:
        """Return positive remote identity evidence without creating or deleting a file.

        For source-pipeline reconciliation only. The caller must supply the
        recorded/authorized managed folder and independently known asset bytes.
        An empty lookup is NOT evidence of absence and never permits upload.
        No source body, provider upload, remote deletion or DB receipt is used.
        A verified result is observational, not permission to change a reservation.
        """
        folder = input.destination_folder_id
        if (
            not isinstance(folder, str) or folder != self._root_folder_id
            or not folder.strip()
            or not isinstance(input.tenant_id, str) or not input.tenant_id.strip()
            or not isinstance(input.asset_id, str) or not input.asset_id.strip()
            or not isinstance(input.content_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", input.content_hash)
            or type(input.size_bytes) is not int or not 0 < input.size_bytes <= 25_000_000
            or (expected_remote_file_id is not None and (
                not isinstance(expected_remote_file_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", expected_remote_file_id)
            ))
        ):
            raise StorageProviderError(
                "Managed storage reconciliation requires explicit bounded identity.",
                retryable=False, code="managed_storage_reconciliation_identity_unverified",
            )

        async def probe() -> StoredAsset:
            access_token = await self._get_access_token()
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=httpx.Timeout(60, connect=10, read=60),
                transport=self._transport,
            ) as client:
                found = await self._find_existing(client, input)
            if found is None:
                raise StorageProviderError(
                    "No positive managed storage receipt; retain reservation.",
                    retryable=False, code="managed_storage_reconciliation_required",
                )
            file_id = found.get("id")
            if (
                not isinstance(file_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", file_id)
                or (expected_remote_file_id is not None and file_id != expected_remote_file_id)
            ):
                raise StorageProviderError(
                    "Managed storage reconciliation returned a conflicting file identity.",
                    retryable=False, code="managed_storage_remote_identity_mismatch",
                )
            # Only the independently verified GET, not list metadata or echoed
            # hash, establishes positive evidence. Avoid copying unverified URLs.
            receipt = StoredAsset(
                storage_key=f"{self.provider_name}:{file_id}",
                content_hash=input.content_hash,
                size_bytes=input.size_bytes,
                storage_provider=self.provider_name,
                remote_file_id=file_id,
                remote_folder_id=folder,
            )
            await self.verify_stored_content(input, receipt)
            return receipt

        try:
            return await asyncio.wait_for(probe(), timeout=120)
        except (TimeoutError, httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Managed storage reconciliation temporarily unavailable.",
                retryable=True, code="managed_storage_reconciliation_unavailable",
            ) from exc
        except ValueError as exc:
            raise StorageProviderError(
                "Managed storage reconciliation response invalid.",
                retryable=True, code="managed_storage_reconciliation_unavailable",
            ) from exc

    async def store_asset(self, input: StoreAssetInput) -> StoredAsset:
        try:
            return await self._store_asset_impl(input)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StorageProviderError(
                "Google Drive managed asset upload temporarily unavailable.",
                code="managed_storage_network_error", retryable=True,
            ) from exc

    async def _store_asset_impl(self, input: StoreAssetInput) -> StoredAsset:
        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}"}
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(60, connect=10, read=60),
            transport=self._transport,
        ) as client:
            existing = await self._find_existing(client, input)
            if existing is not None:
                return self._stored(input, existing)

            destination_folder_id = (
                str(input.destination_folder_id or "").strip()
                or self._root_folder_id
            )
            suffix = PurePath(input.filename or "").suffix.lower()
            if input.destination_folder_id and input.filename:
                filename = PurePath(input.filename).name
            else:
                filename = f"{input.content_hash}{suffix}" if suffix else input.content_hash
            metadata = {
                "name": filename,
                "parents": [destination_folder_id],
                "appProperties": {
                    "cam_tenant_id": input.tenant_id,
                    "cam_asset_id": input.asset_id,
                    "cam_content_hash": input.content_hash,
                },
            }
            create_response = await client.post(
                "https://www.googleapis.com/upload/drive/v3/files",
                params={
                    "uploadType": "resumable",
                    "supportsAllDrives": "true",
                    "fields": "id,parents,webViewLink,size",
                },
                headers={
                    "X-Upload-Content-Type": input.content_type or "application/octet-stream",
                    **(
                        {"X-Upload-Content-Length": str(input.size_bytes)}
                        if input.size_bytes is not None
                        else {}
                    ),
                },
                json=metadata,
            )
            self._raise_for_status(create_response)
            upload_url = create_response.headers.get("location")
            self._validate_upload_url(upload_url)
            upload_headers = {"Content-Type": input.content_type or "application/octet-stream"}
            if input.size_bytes is not None:
                upload_headers["Content-Length"] = str(input.size_bytes)
            upload_response = await client.put(
                upload_url,
                headers=upload_headers,
                content=input.body,
            )
            self._raise_for_status(upload_response)
            data = upload_response.json()
            if not data.get("id"):
                raise StorageProviderError("Google Drive upload returned no file ID", retryable=True)
            return self._stored(input, data)

    async def store_metadata_sidecar(
        self, input: StoreMetadataSidecarInput
    ) -> StoredMetadataSidecar:
        access_token = await self._get_access_token()
        headers = {"Authorization": f"Bearer {access_token}"}
        content = json.dumps(
            input.metadata,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(60, connect=10, read=60),
            transport=self._transport,
        ) as client:
            existing = await self._find_existing_sidecar(client, input)
            if existing is not None:
                response = await client.patch(
                    f"https://www.googleapis.com/upload/drive/v3/files/{existing['id']}",
                    params={
                        "uploadType": "media",
                        "supportsAllDrives": "true",
                        "fields": "id,parents,webViewLink",
                    },
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    content=content,
                )
                self._raise_for_status(response)
                return self._stored_sidecar(input, {**existing, **response.json()})

            metadata = {
                "name": f"{input.asset_id}.{input.analysis_id}.metadata.json",
                "parents": [self._root_folder_id],
                "mimeType": "application/json",
                "appProperties": {
                    "cam_tenant_id": input.tenant_id,
                    "cam_asset_id": input.asset_id,
                    "cam_analysis_id": input.analysis_id,
                    "cam_sidecar": "metadata-v1",
                },
            }
            create_response = await client.post(
                "https://www.googleapis.com/upload/drive/v3/files",
                params={
                    "uploadType": "resumable",
                    "supportsAllDrives": "true",
                    "fields": "id,parents,webViewLink",
                },
                headers={
                    "X-Upload-Content-Type": "application/json; charset=utf-8",
                    "X-Upload-Content-Length": str(len(content)),
                },
                json=metadata,
            )
            self._raise_for_status(create_response)
            upload_url = create_response.headers.get("location")
            self._validate_upload_url(upload_url)
            upload_response = await client.put(
                upload_url,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Content-Length": str(len(content)),
                },
                content=content,
            )
            self._raise_for_status(upload_response)
            data = upload_response.json()
            if not data.get("id"):
                raise StorageProviderError(
                    "Google Drive sidecar upload returned no file ID",
                    retryable=True,
                )
            return self._stored_sidecar(input, data)

    async def _get_access_token(self) -> str:
        if self._credentials_invalid:
            raise StorageProviderError(
                "Google managed storage credentials were rejected.",
                retryable=False,
            )
        if not self._refresh_token:
            if not self._static_access_token:
                raise StorageProviderError(
                    "Google Drive managed storage credentials are unavailable.",
                    retryable=False,
                )
            return self._static_access_token

        now = self._clock()
        if (
            self._cached_access_token
            and self._access_token_expires_at > now + 60
        ):
            return self._cached_access_token

        async with self._token_lock:
            now = self._clock()
            if (
                self._cached_access_token
                and self._access_token_expires_at > now + 60
            ):
                return self._cached_access_token
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(20, connect=8),
                    transport=self._transport,
                ) as client:
                    response = await client.post(
                        self.token_uri,
                        data={
                            "client_id": self._client_id,
                            "client_secret": self._client_secret,
                            "refresh_token": self._refresh_token,
                            "grant_type": "refresh_token",
                        },
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise StorageProviderError(
                    "Google managed storage token refresh failed.",
                    retryable=True,
                ) from exc
            if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                raise StorageProviderError(
                    "Google managed storage token refresh failed.",
                    retryable=True,
                )
            if response.status_code >= 400:
                self._credentials_invalid = True
                if self._credentials_rejected is not None:
                    try:
                        self._credentials_rejected()
                    except Exception:
                        # Credential-state bookkeeping must never hide the
                        # provider error that caused the storage operation to fail.
                        pass
                raise StorageProviderError(
                    "Google managed storage credentials were rejected.",
                    retryable=False,
                )
            payload = response.json()
            access_token = payload.get("access_token")
            expires_in = payload.get("expires_in")
            if not isinstance(access_token, str) or not access_token:
                raise StorageProviderError(
                    "Google token response contained no access token.",
                    retryable=True,
                )
            lifetime = float(expires_in) if expires_in is not None else 3600.0
            self._cached_access_token = access_token
            self._access_token_expires_at = self._clock() + max(lifetime, 0.0)
            return access_token

    async def _find_existing_sidecar(
        self,
        client: httpx.AsyncClient,
        input: StoreMetadataSidecarInput,
    ) -> dict | None:
        query = (
            f"'{_escape_query(self._root_folder_id)}' in parents and trashed = false and "
            f"appProperties has {{ key='cam_tenant_id' and value='{_escape_query(input.tenant_id)}' }} and "
            f"appProperties has {{ key='cam_asset_id' and value='{_escape_query(input.asset_id)}' }} and "
            f"appProperties has {{ key='cam_analysis_id' and value='{_escape_query(input.analysis_id)}' }}"
        )
        response = await client.get(
            "https://www.googleapis.com/drive/v3/files",
            params={
                "q": query,
                "spaces": "drive",
                "pageSize": "2",
                "fields": "files(id,name,parents,webViewLink,appProperties)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
        )
        self._raise_for_status(response)
        files = response.json().get("files") or []
        if len(files) > 1:
            raise StorageProviderError(
                "Multiple metadata sidecars exist for one analysis",
                retryable=False,
            )
        return files[0] if files else None

    async def _find_existing(
        self, client: httpx.AsyncClient, input: StoreAssetInput
    ) -> dict | None:
        destination_folder_id = (
            str(input.destination_folder_id or "").strip()
            or self._root_folder_id
        )
        query = (
            f"'{_escape_query(destination_folder_id)}' in parents and trashed = false and "
            f"appProperties has {{ key='cam_tenant_id' and value='{_escape_query(input.tenant_id)}' }} and "
            f"appProperties has {{ key='cam_asset_id' and value='{_escape_query(input.asset_id)}' }}"
        )
        # An empty or single-result page is not proof of uniqueness. Drive
        # may return partial pages, including an empty page with a token.
        # Never begin an upload when the lookup was incomplete or ambiguous.
        params = {
            "q": query,
            "spaces": "drive",
            "pageSize": "2",
            "fields": "nextPageToken,incompleteSearch,files(id,name,parents,webViewLink,size,appProperties)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        matches = []
        seen_tokens = set()
        for _ in range(5):
            response = await client.get(
                "https://www.googleapis.com/drive/v3/files", params=params
            )
            self._raise_for_status(response)
            data = response.json()
            if (
                not isinstance(data, dict)
                or data.get("incompleteSearch", False) is not False
                or not isinstance(data.get("files", []), list)
            ):
                break
            files = data.get("files", [])
            if any(not isinstance(item, dict) or not item.get("id") for item in files):
                break
            matches.extend(files)
            if len(matches) > 1:
                raise StorageProviderError(
                    "Multiple managed files exist for one internal asset",
                    retryable=False, code="managed_storage_remote_identity_mismatch",
                )
            token = data.get("nextPageToken")
            if token is None or token == "":
                return matches[0] if matches else None
            if not isinstance(token, str) or token in seen_tokens:
                break
            seen_tokens.add(token)
            params = {**params, "pageToken": token}
        raise StorageProviderError(
            "Managed storage lookup did not establish a complete unique result.",
            retryable=True, code="managed_storage_lookup_incomplete",
        )

    def _stored(self, input: StoreAssetInput, data: dict) -> StoredAsset:
        return StoredAsset(
            storage_key=f"google-drive:{data['id']}",
            content_hash=input.content_hash,
            size_bytes=int(data["size"]) if data.get("size") else input.size_bytes,
            storage_provider=self.provider_name,
            remote_file_id=data["id"],
            remote_folder_id=(data.get("parents") or [self._root_folder_id])[0],
            web_url=data.get("webViewLink"),
        )

    def _stored_sidecar(
        self,
        input: StoreMetadataSidecarInput,
        data: dict,
    ) -> StoredMetadataSidecar:
        return StoredMetadataSidecar(
            storage_key=f"google-drive:{data['id']}",
            remote_file_id=data["id"],
            remote_folder_id=(data.get("parents") or [self._root_folder_id])[0],
            web_url=data.get("webViewLink"),
            document_hash=input.document_hash,
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status_code = response.status_code
        # Google Drive can report rate limiting as 403, not only 429.
        # Do not retry genuine permission failures.
        if status_code == 403:
            try:
                payload = response.json()
                errors = (payload.get("error") or {}).get("errors") or []
                reasons = {str(item.get("reason") or "") for item in errors if isinstance(item, dict)}
            except (ValueError, TypeError, AttributeError):
                reasons = set()
            if reasons.intersection({"rateLimitExceeded", "userRateLimitExceeded", "backendError"}):
                raise StorageProviderError(
                    "Google Drive temporarily rate limited the storage request.",
                    code="managed_storage_temporarily_unavailable",
                    status_code=status_code, retryable=True,
                    details={"provider": GoogleDriveAssetStorage.provider_name},
                )
        error_by_status = {
            401: ("managed_storage_unauthorized", False),
            403: ("managed_storage_forbidden", False),
            404: ("managed_storage_object_missing", False),
        }
        if status_code in {408, 409, 425, 429, 500, 502, 503, 504}:
            error_by_status[status_code] = (
                "managed_storage_temporarily_unavailable",
                True,
            )
        mapped = error_by_status.get(status_code)
        if mapped is not None:
            code, retryable = mapped
            raise StorageProviderError(
                f"Google Drive storage request failed with HTTP {status_code}.",
                code=code,
                status_code=status_code,
                retryable=retryable,
                details={"provider": GoogleDriveAssetStorage.provider_name},
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise StorageProviderError(
                f"Google Drive storage request failed with HTTP {status_code}.",
                code="managed_storage_http_error",
                status_code=status_code,
                retryable=False,
                details={"provider": GoogleDriveAssetStorage.provider_name},
            ) from exc

    @staticmethod
    def _validate_upload_url(value: str | None) -> None:
        if not value:
            raise StorageProviderError("Google Drive returned no resumable upload URL", retryable=True)
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (
            hostname == "googleapis.com" or hostname.endswith(".googleapis.com")
        ):
            raise StorageProviderError("Google Drive returned an unsafe upload URL", retryable=False)
