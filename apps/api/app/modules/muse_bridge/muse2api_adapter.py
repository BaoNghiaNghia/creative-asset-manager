"""Internal transport for reviewed, isolated muse2api 0.5.0 instances.

No routes, background scheduler, session import, automatic retries or account
failover. CAM must persist the submission intent and own a verified account
lease before calling submit. An uncertain submission is a reconciliation
case, never permission to submit again. Task status is not QA or idle proof.

Upstream authentication and media exposure require independent hardening
review before any real instance is connected. This module is not activated.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

UPSTREAM_REVISION = "e316a463756422d078cd30e493306ed86247e3a9"
# Deployment instance IDs, NOT worker IDs or inferred provider identities.
# These exact loopback origins are the reviewed Compose instance slots.
# A separately verified registry binding still establishes physical ownership.
INSTANCE_ORIGINS = {
    "muse-01": "http://127.0.0.1:18761",
    "muse-02": "http://127.0.0.1:18762",
    "muse-03": "http://127.0.0.1:18763",
    "muse-04": "http://127.0.0.1:18764",
}
_TASK = re.compile(r"task_[a-f0-9]{16}\Z")
_SIZE = re.compile(r"[1-9][0-9]{0,3}x[1-9][0-9]{0,3}\Z")
_MEDIA = re.compile(r"/v1/media/[A-Za-z0-9_-]+\.[A-Za-z0-9]{2,5}\Z")
_PATH = {"image": "/v1/images/generations", "video": "/v1/videos"}
_OBJECT = {"image": "image.task", "video": "video"}
_STATES = frozenset(("queued", "running", "succeeded", "failed", "cancelled"))
_MAX_REFERENCE = 32 * 1024 * 1024
# HTTPX limits individual socket operations; these limits also bound a
# cooperating async response that continuously delivers slow chunks.
REQUEST_DEADLINE_SECONDS = 60
MEDIA_DEADLINE_SECONDS = 180


class TransportError(RuntimeError):
    """Sanitized failure; do not expose upstream bodies, secrets or prompts."""

    def __init__(self, code: str, *, status_code=None, submission_uncertain=False,
                 retry_after_seconds=None):
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.submission_uncertain = submission_uncertain
        self.retry_after_seconds = retry_after_seconds


def _retry_after(value, now=None):
    """Normalize the safe delta/HTTP-date header, never the provider body."""
    if not isinstance(value,str) or len(value)>128:
        return None
    value=value.strip()
    if re.fullmatch(r"[0-9]{1,18}",value):
        return min(86400,max(60,int(value)))
    try:
        dt=parsedate_to_datetime(value)
        if dt.tzinfo is None:
            return None
        seconds=math.ceil((dt-(now or datetime.now(timezone.utc))).total_seconds())
        return min(86400,max(60,seconds))
    except (ValueError,TypeError,OverflowError):
        return None


@dataclass(frozen=True)
class Reference:
    data: bytes
    mime: str

    def data_url(self):
        if (self.mime not in ("image/png", "image/jpeg", "image/webp")
                or not isinstance(self.data, bytes)
                or not 0 < len(self.data) <= _MAX_REFERENCE):
            raise TransportError("muse_reference_invalid")
        return "data:" + self.mime + ";base64," + base64.b64encode(self.data).decode("ascii")


@dataclass(frozen=True)
class TaskRef:
    account_id: str
    flow: str
    task_id: str


@dataclass(frozen=True)
class TaskSnapshot:
    ref: TaskRef
    status: str
    media_path: str | None = None

    @property
    def needs_reconciliation(self):
        # Even a terminal task must be correlated to CAM's exact attempt and
        # storage receipts. Failure/restart never authorizes a duplicate submit.
        return self.status in ("failed", "cancelled")


@dataclass(frozen=True)
class Media:
    data: bytes
    mime: str
    sha256: str


class Muse2APIAdapter:
    """One server-configured endpoint and dedicated generation key per account.

    The caller resolves the verified binding and secret using CAM's existing
    protected configuration. Never construct this from a public request URL.
    """

    def __init__(self, account_id: str, endpoint: str, api_key: SecretStr, *,
                 transport: httpx.AsyncBaseTransport | None = None):
        try:
            url = urlsplit(endpoint)
            valid = (url.scheme == "http" and url.netloc == f"127.0.0.1:{url.port}"
                     and url.port is not None and 1024 <= url.port <= 65535
                     and url.path in ("", "/") and not url.query and not url.fragment)
        except (ValueError, TypeError, AttributeError):
            valid = False
        if (not valid or not isinstance(account_id, str)
                or endpoint.rstrip("/") != INSTANCE_ORIGINS.get(account_id)):
            raise TransportError("muse_endpoint_invalid")
        if (not isinstance(api_key, SecretStr)
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", api_key.get_secret_value())
                or api_key.get_secret_value().startswith("LLM_")):
            raise TransportError("muse_api_key_invalid")
        self.account_id = account_id
        self._origin = endpoint.rstrip("/")
        self._key = api_key
        self._transport = transport

    async def _request(self, method, path, *, body=None, max_bytes=1024*1024):
        uncertain = method == "POST"
        try:
            deadline = MEDIA_DEADLINE_SECONDS if path.startswith("/v1/media/") else REQUEST_DEADLINE_SECONDS
            async with asyncio.timeout(deadline), httpx.AsyncClient(
                base_url=self._origin, trust_env=False, follow_redirects=False,
                timeout=httpx.Timeout(30.0, connect=5.0), transport=self._transport,
                headers={"Authorization": "Bearer " + self._key.get_secret_value(),
                         "User-Agent": "CAM-Muse-Gateway/3"},
            ) as client:
                async with client.stream(method, path, json=body) as response:
                    if response.status_code != 200:
                        raise TransportError(
                            "muse_submission_uncertain" if uncertain else "muse_read_failed",
                            status_code=response.status_code, submission_uncertain=uncertain,
                            retry_after_seconds=_retry_after(response.headers.get("Retry-After"))
                            if response.status_code==429 else None)
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > max_bytes:
                            raise TransportError("muse_response_too_large",
                                                 submission_uncertain=uncertain)
                        content.extend(chunk)
                    mime = response.headers.get("content-type", "").split(";", 1)[0].strip()
                    return bytes(content), mime
        except (httpx.HTTPError, TimeoutError):
            raise TransportError("muse_submission_uncertain" if uncertain else "muse_read_failed",
                                 submission_uncertain=uncertain) from None

    async def _json(self, method, path, body=None):
        data, mime = await self._request(method, path, body=body)
        try:
            result = json.loads(data)
            if mime != "application/json" or not isinstance(result, dict):
                raise ValueError()
        except (UnicodeError, ValueError):
            raise TransportError("muse_invalid_response", submission_uncertain=method=="POST") from None
        return result

    async def ready(self):
        """Read-only readiness, not proof of provider identity or authorization."""
        health = await self._json("GET", "/healthz")
        state = await self._json("GET", "/readyz")
        driver, accounts = state.get("driver"), state.get("accounts")
        if (health.get("ok") is not True or health.get("version") != "0.5.0"
                or state.get("ready") is not True or not isinstance(driver, dict)
                or driver.get("driver") != "browser" or driver.get("ok") is not True
                or type(driver.get("busy_tabs")) is not int or driver["busy_tabs"] != 0
                or not isinstance(accounts, dict)
                or any(type(accounts.get(k)) is not int or accounts[k] != expected
                       for k, expected in (("total", 1), ("available", 1),
                                           ("invalid", 0), ("inflight", 0)))):
            return False
        models = await self._json("GET", "/v1/models")
        rows = models.get("data")
        if not isinstance(rows, list):
            return False
        ids = {x.get("id") for x in rows if isinstance(x, dict) and isinstance(x.get("id"), str)}
        return {"muse-image", "muse-video"} <= ids

    def _media_path(self, url):
        if not isinstance(url, str):
            raise TransportError("muse_media_identity_invalid")
        try:
            value = urlsplit(url)
        except ValueError:
            raise TransportError("muse_media_identity_invalid") from None
        if (f"{value.scheme}://{value.netloc}" != self._origin
                or value.query or value.fragment or not _MEDIA.fullmatch(value.path)):
            raise TransportError("muse_media_identity_invalid")
        return value.path

    def _snapshot(self, flow, raw, expected_id=None):
        if (raw.get("object") != _OBJECT[flow] or not isinstance(raw.get("id"), str)
                or not _TASK.fullmatch(raw["id"])
                or (expected_id is not None and raw["id"] != expected_id)
                or not isinstance(raw.get("status"), str) or raw["status"] not in _STATES):
            raise TransportError("muse_task_identity_invalid")
        path = None
        if raw["status"] == "succeeded":
            result = raw.get("result")
            if not isinstance(result, dict):
                raise TransportError("muse_result_missing")
            if flow == "image":
                items = result.get("data")
                if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                    raise TransportError("muse_result_missing")
                path = self._media_path(items[0].get("url"))
            else:
                path = self._media_path(result.get("url"))
        return TaskSnapshot(TaskRef(self.account_id, flow, raw["id"]), raw["status"], path)

    @staticmethod
    def _prompt_size(prompt, size):
        if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 40000
                or not isinstance(size, str) or not _SIZE.fullmatch(size)):
            raise TransportError("muse_render_request_invalid")

    async def _submit(self, flow, payload):
        # One POST, never an implicit retry or an alternate account.
        raw = await self._json("POST", _PATH[flow], payload)
        try:
            return self._snapshot(flow, raw)
        except TransportError as exc:
            raise TransportError(exc.code, submission_uncertain=True) from None

    def image_payload(self, *, prompt: str, size: str, references: tuple[Reference, ...]):
        self._prompt_size(prompt, size)
        if (not isinstance(references, tuple) or not 1 <= len(references) <= 4
                or any(not isinstance(r, Reference) or not isinstance(r.data, bytes)
                       for r in references)
                or sum(len(r.data) for r in references) > _MAX_REFERENCE):
            raise TransportError("muse_reference_invalid")
        # No prompt rewriting, synthetic alpha or generic Native Master cutout.
        return {
            "model": "muse-image", "prompt": prompt, "size": size, "n": 1,
            "async": True, "response_format": "url",
            "image": [r.data_url() for r in references]}

    async def submit_image(self, *, prompt: str, size: str, references: tuple[Reference, ...]):
        return await self._submit("image", self.image_payload(
            prompt=prompt, size=size, references=references))

    def video_payload(self, *, prompt: str, size: str, duration: int, first_frame: Reference):
        self._prompt_size(prompt, size)
        if type(duration) is not int or not 1 <= duration <= 60 or not isinstance(first_frame, Reference):
            raise TransportError("muse_render_request_invalid")
        return {
            "model": "muse-video", "prompt": prompt, "size": size,
            "duration": duration, "image": first_frame.data_url()}

    async def submit_video(self, *, prompt: str, size: str, duration: int, first_frame: Reference):
        return await self._submit("video", self.video_payload(
            prompt=prompt, size=size, duration=duration, first_frame=first_frame))

    def _check_ref(self, ref):
        if (not isinstance(ref, TaskRef) or ref.account_id != self.account_id
                or ref.flow not in _PATH or not isinstance(ref.task_id, str)
                or not _TASK.fullmatch(ref.task_id)):
            raise TransportError("muse_task_identity_invalid")

    async def poll(self, ref: TaskRef):
        self._check_ref(ref)
        raw = await self._json("GET", _PATH[ref.flow]+"/"+ref.task_id)
        return self._snapshot(ref.flow, raw, expected_id=ref.task_id)

    async def fetch_media(self, snapshot: TaskSnapshot):
        self._check_ref(snapshot.ref)
        if (snapshot.status != "succeeded" or not isinstance(snapshot.media_path, str)
                or not _MEDIA.fullmatch(snapshot.media_path)):
            raise TransportError("muse_result_missing")
        limit = 32*1024*1024 if snapshot.ref.flow == "image" else 128*1024*1024
        data, mime = await self._request("GET", snapshot.media_path, max_bytes=limit)
        allowed = ("image/png", "image/jpeg", "image/webp") if snapshot.ref.flow == "image" else ("video/mp4",)
        if mime not in allowed or not data:
            raise TransportError("muse_media_invalid")
        return Media(data, mime, hashlib.sha256(data).hexdigest())
