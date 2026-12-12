from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from weakref import WeakKeyDictionary

from app.core.config import Settings
from app.domain.providers.contracts import AssetStorageProvider
from app.modules.storage.managed_oauth import (
    mark_managed_storage_reconnect_required,
    resolve_managed_storage_credential,
    get_managed_storage_access_token,
)
from app.providers.google import drive_io
from app.providers.google.storage import GoogleDriveAssetStorage
from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider


# Cache per event loop, re-resolving credentials on every build.
# The provider's existing lock single-flights refresh on that loop.
_CACHE = WeakKeyDictionary()


def clear_managed_storage_provider_cache():
    _CACHE.pop(asyncio.get_running_loop(), None)


def build_managed_storage_provider(settings: Settings) -> AssetStorageProvider:
    credentials = resolve_managed_storage_credential(settings)
    if not (
        settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID
        and (
            credentials.refresh_token
            or credentials.access_token
        )
    ):
        return UnconfiguredAssetStorageProvider()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    cache = _CACHE.setdefault(loop, OrderedDict()) if loop is not None else None
    connection_id = getattr(credentials, "connection_id", None)
    key = hashlib.sha256(repr((settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID,
        connection_id, credentials.refresh_token, credentials.access_token if not connection_id else None, settings.GOOGLE_CLIENT_ID,
        settings.GOOGLE_CLIENT_SECRET)).encode()).hexdigest()
    if cache is not None and key in cache:
        cached = cache[key]
        if not cached.credentials_invalid:
            cache.move_to_end(key)
            return cached
        del cache[key]
    provider = GoogleDriveAssetStorage(
        credentials.access_token,
        root_folder_id=settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID,
        refresh_token=credentials.refresh_token,
        transport=drive_io.transport(),
        shared_token=(lambda: get_managed_storage_access_token(settings, connection_id, credentials.refresh_token))
            if connection_id and credentials.refresh_token else None,
        refresh_rejected=(lambda rejected: get_managed_storage_access_token(
            settings, connection_id, credentials.refresh_token, rejected_access_token=rejected))
            if connection_id and credentials.refresh_token else None,
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
        credentials_rejected=lambda: mark_managed_storage_reconnect_required(
            settings,
            code="google_refresh_token_rejected",
        ),
    )
    if cache is not None:
        cache[key] = provider
        while len(cache) > 8:
            cache.popitem(last=False)
    return provider