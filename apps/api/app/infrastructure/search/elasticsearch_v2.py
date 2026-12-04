from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import httpx

from app.modules.search.index_types import AliasSwitchResult, SearchIndexDocument

_VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")

# Keep provider diagnostics actionable without storing document values,
# arbitrary error reasons, index names, credentials, or raw response bodies.
_BULK_ERROR_TYPES = frozenset({
    "action_request_validation_exception",
    "circuit_breaking_exception",
    "cluster_block_exception",
    "document_missing_exception",
    "document_parsing_exception",
    "es_rejected_execution_exception",
    "illegal_argument_exception",
    "illegal_state_exception",
    "index_not_found_exception",
    "mapper_parsing_exception",
    "resource_not_found_exception",
    "security_exception",
    "strict_dynamic_mapping_exception",
    "too_many_requests_exception",
    "unavailable_shards_exception",
    "validation_exception",
    "version_conflict_engine_exception",
    "x_content_parse_exception",
})


def _bulk_failure_summary(response: Mapping[str, Any]) -> str:
    items = response.get("items")
    failures = 0
    categories: dict[str, int] = {}
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            result = item.get("update")
            if not isinstance(result, Mapping):
                continue
            error = result.get("error")
            status = result.get("status")
            failed_status = type(status) is int and 400 <= status <= 599
            if not error and not failed_status:
                continue
            failures += 1
            types = []
            current = error
            for _ in range(3):
                if not isinstance(current, Mapping):
                    break
                kind = current.get("type")
                if isinstance(kind, str) and kind in _BULK_ERROR_TYPES:
                    if kind not in types:
                        types.append(kind)
                current = current.get("caused_by")
            label = (str(status) if failed_status else "unknown_status")
            label += ":" + ("/".join(types) if types else "unknown_error")
            categories[label] = categories.get(label, 0) + 1
    if not failures:
        return "bulk indexing failed; item diagnostics unavailable"
    # Cap the number and length of categories in persisted job errors.
    ranked = sorted(categories.items(), key=lambda pair: (-pair[1], pair[0]))
    details = ", ".join(f"{key} x{count}" for key, count in ranked[:3])
    if len(ranked) > 3:
        details += f", +{len(ranked)-3} other categories"
    return f"bulk indexing failed for {failures} item(s): {details}"


class ElasticsearchV3RequestError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ElasticsearchV3Config:
    base_url: str
    index_prefix: str = "creative-assets"
    request_timeout_seconds: float = 10.0
    bulk_batch_size: int = 500
    index_generation: str = "v2"

    def __post_init__(self) -> None:
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an HTTP(S) URL")
        if not _VERSION_RE.fullmatch(self.index_prefix):
            raise ValueError("invalid index_prefix")
        if self.request_timeout_seconds <= 0 or self.bulk_batch_size < 1:
            raise ValueError("invalid Elasticsearch limits")
        if self.index_generation not in {"v2", "v3"}:
            raise ValueError("index_generation must be v2 or v3")


class ElasticsearchV3Index:
    def __init__(
        self,
        config: ElasticsearchV3Config,
        *,
        client: httpx.AsyncClient | None = None,
    ):
        self.config = config
        self.read_alias = f"{config.index_prefix}-{config.index_generation}-read"
        self.write_alias = f"{config.index_prefix}-{config.index_generation}-write"
        self._owns_client = client is None
        self._client = client
        self._client_loop: asyncio.AbstractEventLoop | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        """Compatibility accessor; worker requests use the loop-bound client path."""
        if self._client is None:
            self._client = self._new_client()
        return self._client

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.config.base_url.rstrip("/"),
            timeout=self.config.request_timeout_seconds,
        )

    async def _client_for_current_loop(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None:
            self._client = self._new_client()
            self._client_loop = loop
        elif self._client_loop is None:
            self._client_loop = loop
        elif self._client_loop is not loop:
            raise RuntimeError(
                "Elasticsearch async client must be used from its owning event loop."
            )
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        self._client_loop = None
        if self._owns_client and client is not None:
            await client.aclose()

    async def __aenter__(self) -> "ElasticsearchV3Index":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def physical_index_name(self, version: str) -> str:
        normalized = version.strip().lower()
        if not _VERSION_RE.fullmatch(normalized):
            raise ValueError("invalid index version")
        if len(f"{self.config.index_prefix}-{self.config.index_generation}-{normalized}") > 255:
            raise ValueError("physical index name exceeds Elasticsearch limit")
        return f"{self.config.index_prefix}-{self.config.index_generation}-{normalized}"

    @staticmethod
    def index_definition() -> dict[str, Any]:
        return {
            "settings": {
                "analysis": {
                    "char_filter": {
                        "cam_punctuation": {
                            "type": "pattern_replace",
                            "pattern": "[\\p{P}\\p{S}]+",
                            "replacement": " ",
                        }
                    },
                    "analyzer": {
                        "cam_text_v2": {
                            "type": "custom",
                            "char_filter": ["cam_punctuation"],
                            "tokenizer": "standard",
                            "filter": ["lowercase", "asciifolding"],
                        }
                    },
                }
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {
                    "asset_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "filename": {"type": "text", "analyzer": "cam_text_v2"},
                    "folder_path": {"type": "text", "analyzer": "cam_text_v2"},
                    "search_text": {"type": "text", "analyzer": "cam_text_v2"},
                    "search_terms": {"type": "keyword"},
                    "normalized_terms": {"type": "keyword"},
                    "phrases": {"type": "keyword"},
                    "numbers": {"type": "keyword"},
                    "facets": {"type": "flattened"},
                    "path_values": {
                        "type": "nested",
                        "properties": {
                            "path": {"type": "keyword"},
                            "value": {"type": "keyword"},
                        },
                    },
                    "metadata_profile": {"type": "keyword"},
                    "metadata_profile_version": {"type": "keyword"},
                    "search_projection_version": {"type": "keyword"},
                },
            },
        }

    def _index_definition(self) -> dict[str, Any]:
        definition = copy.deepcopy(self.index_definition())
        if self.config.index_generation != "v3":
            return definition
        analysis = definition["settings"]["analysis"]
        analysis["normalizer"] = {
            "cam_normalized": {"type": "custom", "filter": ["lowercase", "asciifolding"]}
        }
        properties = definition["mappings"]["properties"]
        properties["source_id"] = {"type": "keyword"}
        properties["parent_id"] = {"type": "keyword"}
        properties["ancestor_ids"] = {"type": "keyword"}
        properties["filename"] = {
            "type": "text",
            "analyzer": "cam_text_v2",
            "fields": {"normalized": {"type": "keyword", "normalizer": "cam_normalized"}},
        }
        properties["visible_text"] = {"type": "text", "analyzer": "cam_text_v2"}
        properties["search_suggest"] = {
            "type": "search_as_you_type", "analyzer": "cam_text_v2"
        }
        properties.update({
            "media_kind": {"type": "keyword"},
            "mime_type": {"type": "keyword"},
            "extension": {"type": "keyword"},
            "source_provider": {"type": "keyword"},
            "source_created_at": {"type": "date"},
            "source_modified_at": {"type": "date"},
            "width": {"type": "integer"},
            "height": {"type": "integer"},
            "duration_ms": {"type": "long"},
            "file_size_bytes": {"type": "long"},
            "has_visible_text": {"type": "boolean"},
            "has_ai_metadata": {"type": "boolean"},
            "design_type": {"type": "keyword"},
        })
        return definition
    async def create_index(self, version: str) -> str:
        index_name = self.physical_index_name(version)
        await self._request("PUT", f"/{index_name}", json_body=self._index_definition())
        return index_name

    async def bulk_upsert(self, documents: Sequence[SearchIndexDocument]) -> int:
        return await self.bulk_upsert_to_index(documents, self.write_alias)

    async def bulk_upsert_to_index(
        self,
        documents: Sequence[SearchIndexDocument],
        target_index: str,
    ) -> int:
        if target_index != self.write_alias and (
            not _VERSION_RE.fullmatch(target_index)
            or not target_index.startswith(f"{self.config.index_prefix}-{self.config.index_generation}-")
        ):
            raise ValueError("invalid bulk target index")
        count = 0
        for start in range(0, len(documents), self.config.bulk_batch_size):
            batch = documents[start : start + self.config.bulk_batch_size]
            lines: list[str] = []
            for document in batch:
                lines.append(
                    json.dumps(
                        {
                            "update": {
                                "_index": target_index,
                                "_id": document.asset_id,
                            }
                        },
                        separators=(",", ":"),
                    )
                )
                lines.append(
                    json.dumps(
                        {
                            "doc": self._document_body(document),
                            "doc_as_upsert": True,
                        },
                        separators=(",", ":"),
                    )
                )
            if not lines:
                continue
            response = await self._request(
                "POST",
                "/_bulk?refresh=wait_for" if len(documents) == 1 else "/_bulk",
                content=("\n".join(lines) + "\n").encode(),
                headers={"Content-Type": "application/x-ndjson"},
            )
            if response.get("errors"):
                raise ElasticsearchV3RequestError(_bulk_failure_summary(response))
            count += len(batch)
        return count

    async def delete_documents(self, asset_ids: Sequence[str]) -> int:
        """Idempotently delete live-search documents by their internal asset ids."""
        normalized = tuple(dict.fromkeys(
            str(asset_id).strip()
            for asset_id in asset_ids
            if str(asset_id).strip()
        ))
        if not normalized:
            return 0
        lines: list[str] = []
        for asset_id in normalized:
            lines.append(json.dumps({
                "delete": {"_index": self.write_alias, "_id": asset_id}
            }, separators=(",", ":")))
        response = await self._request(
            "POST",
            "/_bulk?refresh=wait_for" if len(normalized) == 1 else "/_bulk",
            content=("\n".join(lines) + "\n").encode(),
            headers={"Content-Type": "application/x-ndjson"},
        )
        failures = []
        for item in response.get("items", []):
            result = item.get("delete", {}) if isinstance(item, dict) else {}
            status = int(result.get("status") or 500)
            if result.get("error") or (status >= 300 and status != 404):
                failures.append(result)
        if failures or response.get("errors") and failures:
            raise ElasticsearchV3RequestError(
                f"bulk delete failed for {len(failures)} item(s)"
            )
        return len(normalized)

    def _document_body(self, document: SearchIndexDocument) -> dict[str, Any]:
        body = document.to_document()
        if self.config.index_generation == "v2":
            for field in (
                "source_id", "parent_id", "ancestor_ids", "visible_text",
                "search_suggest", "media_kind", "mime_type", "extension",
                "source_provider", "source_created_at", "source_modified_at",
                "width", "height", "duration_ms", "file_size_bytes",
                "has_visible_text", "has_ai_metadata", "design_type",
            ):
                body.pop(field, None)
        return body
    async def switch_aliases(self, target_index: str) -> AliasSwitchResult:
        if not _VERSION_RE.fullmatch(target_index) or not target_index.startswith(
            f"{self.config.index_prefix}-{self.config.index_generation}-"
        ):
            raise ValueError("invalid target index")
        await self._request("HEAD", f"/{target_index}")
        current = await self._alias_indices()
        actions: list[dict[str, Any]] = []
        for index in sorted(current["read"]):
            actions.append({"remove": {"index": index, "alias": self.read_alias, "must_exist": True}})
        for index in sorted(current["write"]):
            actions.append({"remove": {"index": index, "alias": self.write_alias, "must_exist": True}})
        actions.extend(
            [
                {"add": {"index": target_index, "alias": self.read_alias}},
                {"add": {"index": target_index, "alias": self.write_alias, "is_write_index": True}},
            ]
        )
        await self._request("POST", "/_aliases", json_body={"actions": actions})
        return AliasSwitchResult(
            target_index,
            tuple(sorted(current["read"])),
            tuple(sorted(current["write"])),
        )

    async def rollback_aliases(self, previous_index: str) -> AliasSwitchResult:
        return await self.switch_aliases(previous_index)

    async def alias_indices(self) -> dict[str, set[str]]:
        return await self._alias_indices()

    async def index_count(self, index_name: str) -> int:
        response = await self._request("GET", f"/{index_name}/_count")
        return int(response.get("count", 0))

    async def index_mapping(self, index_name: str) -> dict[str, Any]:
        return await self._request("GET", f"/{index_name}/_mapping")

    async def index_settings(self, index_name: str) -> dict[str, Any]:
        return await self._request("GET", f"/{index_name}/_settings")

    async def verification_search(
        self, index_name: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        sanitized = {key: value for key, value in body.items() if not key.startswith("_")}
        return await self._request("POST", f"/{index_name}/_search", json_body=sanitized)

    async def delete_index(self, index_name: str) -> None:
        await self._request("DELETE", f"/{index_name}")

    async def search(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        return await self._request("POST", f"/{self.read_alias}/_search", json_body=body)

    async def open_point_in_time(self, *, keep_alive: str = "2m") -> str:
        if keep_alive not in {"1m", "2m", "5m"}:
            raise ValueError("invalid PIT keep alive")
        response = await self._request(
            "POST",
            f"/{self.read_alias}/_pit?keep_alive={keep_alive}",
        )
        pit_id = str(response.get("id") or "").strip()
        if not pit_id:
            raise ElasticsearchV3RequestError(
                "Elasticsearch returned no point-in-time identifier"
            )
        return pit_id

    async def search_with_pit(
        self,
        body: Mapping[str, Any],
        *,
        pit_id: str,
        keep_alive: str = "2m",
    ) -> Mapping[str, Any]:
        if not pit_id or len(pit_id) > 2048:
            raise ValueError("invalid PIT identifier")
        if keep_alive not in {"1m", "2m", "5m"}:
            raise ValueError("invalid PIT keep alive")
        document = copy.deepcopy(dict(body))
        document["pit"] = {"id": pit_id, "keep_alive": keep_alive}
        return await self._request("POST", "/_search", json_body=document)

    async def close_point_in_time(self, pit_id: str) -> bool:
        if not pit_id or len(pit_id) > 2048:
            raise ValueError("invalid PIT identifier")
        response = await self._request(
            "DELETE",
            "/_pit",
            json_body={"id": pit_id},
        )
        return bool(response.get("succeeded", True))

    async def _alias_indices(self) -> dict[str, set[str]]:
        responses = [
            await self._request("GET", f"/_alias/{alias}", allow_not_found=True)
            for alias in (self.read_alias, self.write_alias)
        ]
        result = {"read": set(), "write": set()}
        for response in responses:
            for index, value in response.items():
                aliases = value.get("aliases", {})
                if self.read_alias in aliases:
                    result["read"].add(index)
                if self.write_alias in aliases:
                    result["write"].add(index)
        return result

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> dict[str, Any]:
        client = await self._client_for_current_loop()
        try:
            response = await client.request(
                method, path, json=json_body, content=content, headers=headers
            )
        except httpx.RequestError as exc:
            raise ElasticsearchV3RequestError(
                f"Elasticsearch {method} {path} request failed"
            ) from exc
        if allow_not_found and response.status_code == 404:
            return {}
        if method == "HEAD" and response.is_success:
            return {}
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ElasticsearchV3RequestError(
                f"Elasticsearch {method} {path} returned {response.status_code}",
                status_code=response.status_code,
            ) from exc
        if not response.content:
            return {}
        payload = response.json()
        if not isinstance(payload, dict):
            raise ElasticsearchV3RequestError("Elasticsearch returned a non-object response")
        return payload
