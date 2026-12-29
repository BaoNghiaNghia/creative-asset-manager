"""Always-on 5-tier US Commercial Trending & CC0 Studio Music pool for Jenca 9:16 videos.

Discovers commercial-cleared, non-original TikTok trending tracks via Apify's
Streamable HTTP MCP server (`https://mcp.apify.com`), verifies and normalizes
cached stereo 44.1 kHz AAC `.m4a` clips once per sync cycle (`ffprobe` + `ffmpeg`),
and selects mood-matched tracks deterministically per `(tenant, listing, artwork, garment)`.

Never blocks or breaks Jenca video collection: when disabled, unconfigured,
empty, or temporarily unavailable, callers fall back cleanly to deterministic
silent stereo AAC (`sanitize_mp4_audio`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from app.core.config import get_settings
from app.modules.muse_bridge import jenca_control as control

APIFY_MCP_HOST = "mcp.apify.com"
DEFAULT_APIFY_MCP_URL = (
    "https://mcp.apify.com?tools=call-actor,get-actor-run,get-dataset-items"
)
PRIMARY_ACTOR = "s_actors/tiktok-trending-sounds-scraper"
TOPUP_ACTOR = "memo23/tiktok-music-scraper"
MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2025-11-25")

POOL_SCHEMA_VERSION = "cam_tiktok_music_pool_v1"
MANIFEST_FILENAME = "manifest.json"
MAX_MANIFEST_BYTES = 512 * 1024
MAX_MCP_REPLY_BYTES = 2 * 1024 * 1024
FAILURE_COOLDOWN_SECONDS = 900
RETIRED_TRACK_KEEP_SECONDS = 48 * 3600
MAX_RETIRED_TRACK_FILES = 16
MIN_NORMALIZED_DURATION_SECONDS = 7.5
MAX_SOURCE_DURATION_SECONDS = 900.0
NORMALIZED_CLIP_MAX_SECONDS = 24.0

ALLOWED_AUDIO_HOSTS: tuple[str, ...] = (
    "api.apify.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "ibytedtos.com",
    "ibytedata.com",
    "ibytedns.com",
    "ibytedns-us.com",
    "byteoversea.com",
    "musical.ly",
    "cdn.freesound.org",
    "incompetech.com",
)

MOOD_BUCKETS: tuple[str, ...] = ("energetic", "playful", "warm", "chill")

STORY_MOOD_TO_BUCKET: dict[str, str] = {
    "energetic": "energetic",
    "proud": "energetic",
    "playful": "playful",
    "curious": "playful",
    "deadpan": "playful",
    "warm": "warm",
    "romantic": "warm",
    "casual": "warm",
    "peaceful": "chill",
    "nostalgic": "chill",
    "reflective": "chill",
    "focused": "chill",
    "grounded": "chill",
    "chill": "chill",
}

TOPUP_KEYWORD_TO_BUCKET: tuple[tuple[str, str], ...] = (
    ("upbeat fashion pop", "energetic"),
    ("indie pop aesthetic", "playful"),
    ("warm acoustic aesthetic", "warm"),
    ("chill lofi beat", "chill"),
)

_SAFE_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$")
_SAFE_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_SAFE_SESSION_RE = re.compile(r"^[!-~]{1,256}$")
_TRACK_FILENAME_RE = re.compile(r"^track-([A-Za-z0-9_-]{3,64})-([0-9a-f]{16})\.m4a$")

_UNSUITABLE_AUDIO_RE = re.compile(
    r"\b("
    r"original\s+sound|sonido\s+original|som\s+original|originalton|"
    r"am\s+thanh\s+goc|\u00e2m\s+thanh\s+g\u1ed1c|"
    r"horror|scream|screaming|jumpscare|creepy|siren|alarm|fart|burp|"
    r"podcast|voiceover|voice\s+over|monologue|sermon|speech|dialogue|"
    r"asmr\s+eating|chewing|crying|gunshot|explosion|meme\s+sound"
    r")\b",
    re.IGNORECASE,
)

_ENERGETIC_CUES_RE = re.compile(
    r"\b(upbeat|dance|energetic|workout|hype|edm|electro|house|club|party|fast|runway|strut)\b",
    re.IGNORECASE,
)
_PLAYFUL_CUES_RE = re.compile(
    r"\b(funk|funky|groovy|groove|indie|bouncy|quirky|happy|sunny|pop|disco|retro\s+pop)\b",
    re.IGNORECASE,
)
_CHILL_CUES_RE = re.compile(
    r"\b(lofi|lo-fi|chill|ambient|calm|mellow|dreamy|peaceful|soft\s+piano|jazz|study|downtempo)\b",
    re.IGNORECASE,
)


class MusicSyncError(RuntimeError):
    """Sanitized operational error; never carries tokens, headers, or raw remote bodies."""

    def __init__(self, code: str, message: str, *, retry_after_seconds: int = 0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after_seconds = max(0, min(86400, int(retry_after_seconds or 0)))


@dataclass(frozen=True)
class MusicRuntimeConfig:
    enabled: bool
    apify_token: str
    mcp_url: str
    cache_ttl_seconds: int
    min_pool_tracks: int
    max_pool_tracks: int
    max_audio_bytes: int
    max_charge_usd: float


def mood_to_bucket(mood: str | None) -> str:
    key = str(mood or "").strip().lower()
    return STORY_MOOD_TO_BUCKET.get(key, "warm")


def classify_track_mood_bucket(
    *,
    title: str = "",
    author: str = "",
    keyword: str = "",
    categories: list[str] | tuple[str, ...] = (),
    fallback_index: int = 0,
) -> str:
    kw_lower = str(keyword or "").strip().lower()
    for phrase, bucket in TOPUP_KEYWORD_TO_BUCKET:
        if phrase == kw_lower:
            return bucket
    combined = f"{title} {author} {keyword} {' '.join(str(c) for c in categories)}"
    if _CHILL_CUES_RE.search(combined):
        return "chill"
    if _ENERGETIC_CUES_RE.search(combined):
        return "energetic"
    if _PLAYFUL_CUES_RE.search(combined):
        return "playful"
    cat_set = {str(c).strip().lower() for c in categories}
    if "singing & dancing" in cat_set or "sports" in cat_set or "fitness & health" in cat_set:
        return "energetic"
    if "outfit" in cat_set:
        return ("playful", "warm", "energetic")[fallback_index % 3]
    if "daily life" in cat_set or "beauty care" in cat_set:
        return ("warm", "chill")[fallback_index % 2]
    return MOOD_BUCKETS[fallback_index % len(MOOD_BUCKETS)]


def resolve_music_config(
    settings: Any = None,
    env: dict[str, str] | None = None,
) -> MusicRuntimeConfig:
    cfg = settings if settings is not None else get_settings()
    environ = env if env is not None else os.environ
    env_flag = str(environ.get("CAM_JENCA_TIKTOK_MUSIC_ENABLED") or "").strip().lower()
    if env_flag in ("true", "false"):
        enabled = env_flag == "true"
    else:
        enabled = bool(getattr(cfg, "TIKTOK_MUSIC_MCP_ENABLED", True))

    secret_obj = getattr(cfg, "TIKTOK_MUSIC_APIFY_TOKEN", None)
    cfg_token = (
        secret_obj.get_secret_value().strip()
        if hasattr(secret_obj, "get_secret_value")
        else str(secret_obj or "").strip()
    )
    token = (
        cfg_token
        or str(environ.get("TIKTOK_MUSIC_APIFY_TOKEN") or "").strip()
        or str(environ.get("APIFY_TOKEN") or "").strip()
    )
    mcp_url = str(getattr(cfg, "TIKTOK_MUSIC_MCP_URL", DEFAULT_APIFY_MCP_URL) or DEFAULT_APIFY_MCP_URL).strip()
    ttl = int(getattr(cfg, "TIKTOK_MUSIC_CACHE_TTL_SECONDS", 86400) or 86400)
    min_tracks = int(getattr(cfg, "TIKTOK_MUSIC_MIN_POOL_TRACKS", 15) or 15)
    max_tracks = int(getattr(cfg, "TIKTOK_MUSIC_MAX_POOL_TRACKS", 36) or 36)
    max_bytes = int(getattr(cfg, "TIKTOK_MUSIC_MAX_AUDIO_BYTES", 15 * 1024 * 1024) or (15 * 1024 * 1024))
    max_charge = float(getattr(cfg, "TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD", 0.35) or 0.35)
    return MusicRuntimeConfig(
        enabled=enabled,
        apify_token=token,
        mcp_url=mcp_url,
        cache_ttl_seconds=max(300, min(7 * 86400, ttl)),
        min_pool_tracks=max(1, min(100, min_tracks)),
        max_pool_tracks=max(1, min(100, max(min_tracks, max_tracks))),
        max_audio_bytes=max(262144, min(25 * 1024 * 1024, max_bytes)),
        max_charge_usd=max(0.02, min(5.0, max_charge)),
    )


def is_enabled(settings: Any = None, env: dict[str, str] | None = None) -> bool:
    return resolve_music_config(settings=settings, env=env).enabled


def _ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise MusicSyncError("unsafe_pool_directory", "Music pool directory failed ownership check.")
    if info.st_mode & 0o077:
        os.chmod(path, 0o700)
        info = path.lstat()
    if info.st_mode & 0o077:
        raise MusicSyncError("unsafe_pool_directory", "Music pool directory permissions are unsafe.")
    return path


def _check_existing_private_dir(path: Path) -> None:
    if not path.exists():
        return
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or (info.st_mode & 0o077):
        raise MusicSyncError("unsafe_pool_directory", "Music pool directory failed ownership or permission check.")


def resolve_pool_dir(
    settings: Any = None,
    env: dict[str, str] | None = None,
    *,
    create: bool = True,
) -> Path:
    environ = env if env is not None else os.environ
    if "STATE_DIRECTORY" in environ:
        base = control.directory(environ)
        pool = base.joinpath("tiktok-music-pool")
    else:
        cfg = settings if settings is not None else get_settings()
        staging = Path(str(getattr(cfg, "VIDEO_GENERATION_STAGING_ROOT", "/var/lib/creative-asset-manager/video-generation")))
        if not staging.is_absolute():
            raise MusicSyncError("invalid_staging_root", "Video staging root must be absolute.")
        pool = staging.resolve().joinpath("tiktok-music-pool")
    if create:
        _ensure_private_dir(pool)
        _ensure_private_dir(pool.joinpath("tracks"))
    else:
        _check_existing_private_dir(pool)
        _check_existing_private_dir(pool.joinpath("tracks"))
    return pool


def _write_private_bytes(path: Path, payload: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        parent = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_private_bytes(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or (info.st_mode & 0o077)
            or info.st_nlink != 1
            or not (0 < info.st_size <= max_bytes)
        ):
            raise MusicSyncError("unsafe_pool_file", "Cached music pool file failed integrity check.")
        data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise MusicSyncError("unsafe_pool_file", "Cached music pool file exceeded size cap.")
        return data


def read_pool_manifest(pool_dir: Path) -> dict[str, Any]:
    manifest_path = pool_dir.joinpath(MANIFEST_FILENAME)
    if not manifest_path.exists():
        return {
            "schema": POOL_SCHEMA_VERSION,
            "synced_at": 0,
            "countries": ["US"],
            "tracks": [],
            "last_failure_at": 0,
            "last_failure_code": None,
        }
    try:
        raw = _read_private_bytes(manifest_path, max_bytes=MAX_MANIFEST_BYTES)
        parsed = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {
            "schema": POOL_SCHEMA_VERSION,
            "synced_at": 0,
            "countries": ["US"],
            "tracks": [],
            "last_failure_at": 0,
            "last_failure_code": "corrupt_manifest",
        }
    if not isinstance(parsed, dict) or parsed.get("schema") != POOL_SCHEMA_VERSION:
        return {
            "schema": POOL_SCHEMA_VERSION,
            "synced_at": 0,
            "countries": ["US"],
            "tracks": [],
            "last_failure_at": 0,
            "last_failure_code": None,
        }
    tracks = [t for t in (parsed.get("tracks") or []) if isinstance(t, dict)]
    return {
        "schema": POOL_SCHEMA_VERSION,
        "synced_at": int(parsed.get("synced_at") or 0),
        "countries": [str(c) for c in (parsed.get("countries") or ["US"]) if _SAFE_COUNTRY_RE.fullmatch(str(c))] or ["US"],
        "tracks": tracks,
        "last_failure_at": int(parsed.get("last_failure_at") or 0),
        "last_failure_code": parsed.get("last_failure_code") if isinstance(parsed.get("last_failure_code"), str) else None,
    }


def write_pool_manifest(pool_dir: Path, doc: dict[str, Any]) -> None:
    encoded = json.dumps(doc, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise MusicSyncError("manifest_too_large", "Music pool manifest exceeded maximum size.")
    _write_private_bytes(pool_dir.joinpath(MANIFEST_FILENAME), encoded)


def _is_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return bool(
        addr.is_global
        and not (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        )
    )


def _resolve_pinned_target(host: str, port: int = 443) -> tuple[int, int, int, Any]:
    try:
        rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise MusicSyncError("dns_resolution_failed", "Target hostname could not be resolved.") from exc
    if not rows or any(not _is_public_ip(row[4][0]) for row in rows):
        raise MusicSyncError("ssrf_blocked", "Target hostname resolved to a non-public IP address.")
    family, kind, proto, _, sockaddr = rows[0]
    return family, kind, proto, sockaddr


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, *, timeout: float = 30.0):
        super().__init__(host, port=443, timeout=timeout)
        self._target_host = host

    def connect(self) -> None:
        family, kind, proto, sockaddr = _resolve_pinned_target(self._target_host, 443)
        with socket.socket(family, kind, proto) as raw_sock:
            raw_sock.settimeout(self.timeout)
            raw_sock.connect(sockaddr)
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw_sock, server_hostname=self._target_host)


def _default_https_transport(
    method: str,
    host: str,
    path_with_query: str,
    headers: dict[str, str],
    body: bytes | None,
    limit: int,
    *,
    timeout: float = 60.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = _PinnedHTTPSConnection(host, timeout=timeout)
    try:
        conn.request(method, path_with_query, body=body, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.length is not None and resp.length > limit:
            raise MusicSyncError("payload_too_large", "Remote response exceeded byte limit.")
        raw = resp.read(limit + 1)
        if len(raw) > limit:
            raise MusicSyncError("payload_too_large", "Remote response exceeded byte limit.")
        return status, resp_headers, raw
    except MusicSyncError:
        raise
    except TimeoutError as exc:
        raise MusicSyncError("upstream_timeout", "Remote provider request timed out.") from exc
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise MusicSyncError("upstream_unavailable", "Remote provider transport failed.") from exc
    finally:
        conn.close()


def _validate_apify_mcp_url(url: str) -> tuple[str, str]:
    if not isinstance(url, str) or not url or len(url) > 2048 or not url.isascii():
        raise MusicSyncError("invalid_mcp_url", "Apify MCP URL is invalid.")
    if any(ord(ch) <= 32 or ord(ch) == 127 or ch in "\\#" for ch in url):
        raise MusicSyncError("invalid_mcp_url", "Apify MCP URL contains forbidden characters.")
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or host != APIFY_MCP_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise MusicSyncError("invalid_mcp_url", "Apify MCP URL must target https://mcp.apify.com.")
    path = parsed.path or "/"
    path_q = path + (f"?{parsed.query}" if parsed.query else "")
    return host, path_q


def _validate_audio_url(url: str) -> tuple[str, str]:
    if not isinstance(url, str) or not url or len(url) > 4096 or not url.isascii():
        raise MusicSyncError("audio_url_rejected", "Audio download URL is invalid.")
    if any(ord(ch) <= 32 or ord(ch) == 127 or ch in "\\#" for ch in url):
        raise MusicSyncError("audio_url_rejected", "Audio download URL contains forbidden characters.")
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or not host
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise MusicSyncError("audio_url_rejected", "Audio download URL must use HTTPS on port 443.")
    if not any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_AUDIO_HOSTS):
        raise MusicSyncError("audio_host_rejected", "Audio download host is outside the approved CDN allowlist.")
    path = parsed.path or "/"
    if any(part in ("..",) for part in path.split("/")):
        raise MusicSyncError("audio_url_rejected", "Audio download URL path is invalid.")
    path_q = path + (f"?{parsed.query}" if parsed.query else "")
    return host, path_q


def download_validated_audio(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 30.0,
    transport: Callable[..., tuple[int, dict[str, str], bytes]] = _default_https_transport,
    max_redirects: int = 3,
) -> bytes:
    """Download audio bytes over DNS-pinned HTTPS with redirect SSRF re-validation and zero credential forwarding."""
    current = url
    for hop in range(max_redirects + 1):
        host, path_q = _validate_audio_url(current)
        if transport is not _default_https_transport:
            # Still reject literal private IP hostnames in tests; DNS check runs in default transport.
            try:
                ip_lit = ipaddress.ip_address(host)
                if not _is_public_ip(str(ip_lit)):
                    raise MusicSyncError("ssrf_blocked", "Private IP literal rejected.")
            except ValueError:
                pass
        status, resp_headers, raw = transport(
            "GET",
            host,
            path_q,
            {"Accept": "audio/*, application/octet-stream;q=0.9, */*;q=0.5", "User-Agent": "CAM-AudioVerifier/1.0"},
            None,
            max_bytes,
            timeout=timeout,
        )
        if status in (301, 302, 303, 307, 308):
            loc = (resp_headers.get("location") or "").strip()
            if hop >= max_redirects or not loc:
                raise MusicSyncError("audio_redirect_rejected", "Audio download exceeded redirect policy.")
            current = urljoin(current, loc)
            continue
        if status == 429:
            retry_raw = (resp_headers.get("retry-after") or "").strip()
            delay = int(retry_raw) if retry_raw.isdigit() else 60
            raise MusicSyncError("audio_rate_limited", "Audio CDN rate-limited download.", retry_after_seconds=delay)
        if status != 200 or not raw:
            raise MusicSyncError("audio_download_failed", f"Audio CDN returned HTTP {status}.")
        return raw
    raise MusicSyncError("audio_redirect_rejected", "Audio download exceeded redirect policy.")


def _parse_mcp_jsonrpc_reply(headers: dict[str, str], raw: bytes, expected_id: int) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MusicSyncError("invalid_mcp_encoding", "Apify MCP response was not valid UTF-8.") from exc
    ctype = headers.get("content-type", "").lower()
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:")):
        blocks = [
            "\n".join(line[5:].lstrip() for line in chunk.splitlines() if line.startswith("data:"))
            for chunk in text.replace("\r\n", "\n").split("\n\n")
        ]
    else:
        blocks = [text]
    for block in blocks:
        if not block.strip():
            continue
        try:
            item = json.loads(block)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict) or item.get("jsonrpc") != "2.0" or item.get("id") != expected_id:
            continue
        if "error" in item:
            raise MusicSyncError("apify_mcp_rpc_error", "Apify MCP returned a JSON-RPC error.")
        result = item.get("result")
        if not isinstance(result, dict):
            raise MusicSyncError("apify_mcp_invalid_result", "Apify MCP result envelope is invalid.")
        return result
    raise MusicSyncError("apify_mcp_missing_reply", "Apify MCP response did not match request ID.")


def _extract_mcp_tool_payload(result: dict[str, Any]) -> dict[str, Any]:
    if result.get("isError"):
        raise MusicSyncError("apify_mcp_tool_error", "Apify MCP tool execution reported an error.")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            txt = (block.get("text") or "").strip()
            if txt.startswith("{"):
                try:
                    parsed = json.loads(txt)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue
            if txt.startswith("["):
                try:
                    parsed_list = json.loads(txt)
                    if isinstance(parsed_list, list):
                        return {"items": parsed_list}
                except json.JSONDecodeError:
                    continue
    raise MusicSyncError("apify_mcp_unstructured_output", "Apify MCP tool did not return structured JSON.")


class ApifyMcpClient:
    """Zero-SDK Streamable HTTP MCP client for `https://mcp.apify.com`."""

    def __init__(
        self,
        token: str,
        *,
        mcp_url: str = DEFAULT_APIFY_MCP_URL,
        transport: Callable[..., tuple[int, dict[str, str], bytes]] = _default_https_transport,
    ):
        clean_token = str(token or "").strip()
        if not clean_token or any(ord(ch) <= 32 or ord(ch) >= 127 for ch in clean_token):
            raise MusicSyncError("missing_apify_token", "TIKTOK_MUSIC_APIFY_TOKEN is not configured.")
        host, path_q = _validate_apify_mcp_url(mcp_url)
        self._host = host
        self._path_q = path_q
        self._transport = transport
        self._headers: dict[str, str] = {
            "Authorization": f"Bearer {clean_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self._id = 0
        self._connected = False

    def _rpc(self, method: str, params: dict[str, Any], *, timeout: float = 65.0) -> dict[str, Any] | None:
        self._id += 1
        is_notif = method.startswith("notifications/")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not is_notif:
            payload["id"] = self._id
        status, resp_headers, raw = self._transport(
            "POST",
            self._host,
            self._path_q,
            dict(self._headers),
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            MAX_MCP_REPLY_BYTES,
            timeout=timeout,
        )
        if status in (401, 403):
            raise MusicSyncError("apify_auth_failed", "Apify MCP rejected the configured token.")
        if status == 402:
            raise MusicSyncError("apify_quota_exceeded", "Apify account credit limit reached.", retry_after_seconds=1800)
        if status == 429:
            retry_raw = (resp_headers.get("retry-after") or "").strip()
            delay = int(retry_raw) if retry_raw.isdigit() else 120
            raise MusicSyncError("apify_rate_limited", "Apify MCP rate limit reached.", retry_after_seconds=delay)
        if status not in (200, 201, 202, 204):
            raise MusicSyncError("apify_http_error", f"Apify MCP returned HTTP {status}.")
        if is_notif:
            return None
        result = _parse_mcp_jsonrpc_reply(resp_headers, raw, self._id)
        if method == "initialize":
            version = str(result.get("protocolVersion") or "")
            if version not in MCP_VERSIONS:
                raise MusicSyncError("apify_protocol_mismatch", "Unsupported Apify MCP protocol version.")
            self._headers["MCP-Protocol-Version"] = version
            session_id = (resp_headers.get("mcp-session-id") or "").strip()
            if session_id:
                if not _SAFE_SESSION_RE.fullmatch(session_id):
                    raise MusicSyncError("apify_invalid_session", "Apify MCP returned an invalid session header.")
                self._headers["Mcp-Session-Id"] = session_id
        return result

    def connect(self) -> None:
        if self._connected:
            return
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "cam-tiktok-music", "version": "1.0"},
            },
            timeout=20.0,
        )
        self._rpc("notifications/initialized", {}, timeout=15.0)
        self._connected = True

    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float = 65.0) -> dict[str, Any]:
        self.connect()
        res = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        assert res is not None
        return _extract_mcp_tool_payload(res)

    def run_actor_and_fetch_items(
        self,
        actor: str,
        actor_input: dict[str, Any],
        *,
        max_items: int = 40,
        max_charge_usd: float = 0.35,
        wait_secs: int = 45,
        max_polls: int = 3,
    ) -> list[dict[str, Any]]:
        run_doc = self.call_tool(
            "call-actor",
            {
                "actor": actor,
                "input": actor_input,
                "waitSecs": max(0, min(45, int(wait_secs))),
                "callOptions": {"maxTotalChargeUsd": round(float(max_charge_usd), 2)},
            },
            timeout=65.0,
        )
        if isinstance(run_doc.get("items"), list):
            return [row for row in run_doc["items"][:max_items] if isinstance(row, dict)]

        run_id = str(run_doc.get("runId") or "").strip()
        status = str(run_doc.get("status") or "").strip().upper()
        polls = 0
        while status in ("READY", "RUNNING") and run_id and polls < max_polls:
            polls += 1
            run_doc = self.call_tool(
                "get-actor-run",
                {"runId": run_id, "waitSecs": 30},
                timeout=45.0,
            )
            status = str(run_doc.get("status") or "").strip().upper()

        if status != "SUCCEEDED" or not run_id:
            raise MusicSyncError(
                "apify_actor_failed",
                f"Apify actor '{actor}' finished with status '{status or 'UNKNOWN'}'.",
            )

        storages = run_doc.get("storages") if isinstance(run_doc.get("storages"), dict) else {}
        datasets = storages.get("datasets") if isinstance(storages.get("datasets"), dict) else {}
        default_ds = datasets.get("default") if isinstance(datasets.get("default"), dict) else {}
        dataset_id = str(default_ds.get("id") or "").strip()

        ds_args: dict[str, Any] = {"clean": True, "limit": max(1, min(100, int(max_items)))}
        if dataset_id:
            ds_args["datasetId"] = dataset_id
        else:
            ds_args["runId"] = run_id

        items_doc = self.call_tool("get-dataset-items", ds_args, timeout=30.0)
        items = items_doc.get("items")
        if not isinstance(items, list):
            return []
        return [row for row in items[:max_items] if isinstance(row, dict)]


def _clean_label(value: Any, *, max_len: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"\s+", " ", value).strip()
    cleaned = "".join(ch for ch in cleaned if 32 <= ord(ch) < 127 or ord(ch) >= 160)
    return cleaned[:max_len].strip()


def normalize_candidate_row(
    row: dict[str, Any],
    *,
    source_actor: str,
    fallback_index: int = 0,
    trusted_commercial_pre_filter: bool = False,
) -> dict[str, Any] | None:
    """Validate commercial clearance, non-original song rules, and audio URL from an Actor dataset row."""
    if not isinstance(row, dict) or row.get("error"):
        return None
    row_type = row.get("rowType")
    if row_type is not None and row_type not in ("sound", "chartSound"):
        return None

    raw_id = str(row.get("musicId") or row.get("soundId") or row.get("id") or "").strip()
    if not _SAFE_TRACK_ID_RE.fullmatch(raw_id):
        return None

    # Strict original-sound exclusion (blocks creator speech, vlogs, meme clips).
    for orig_key in ("musicIsOriginal", "isOriginal", "is_original"):
        if orig_key in row and row[orig_key] is not False:
            return None

    # Strict commercial-music clearance check.
    explicit_comm_keys = ("musicIsCommercial", "isCommercialMusic", "commercialStatus", "commercialUse", "is_commerce_music")
    present_comm = [row[k] for k in explicit_comm_keys if k in row and row[k] is not None]
    if present_comm:
        if not all(val is True for val in present_comm):
            return None
    elif not trusted_commercial_pre_filter:
        return None

    if row.get("musicIsCopyrighted") is True and row.get("musicIsCommercial") is not True:
        return None

    title = _clean_label(row.get("musicTitle") or row.get("soundTitle") or row.get("title"), max_len=120)
    author = _clean_label(row.get("musicAuthor") or row.get("soundAuthor") or row.get("author") or row.get("artist"), max_len=90)
    if not title or _UNSUITABLE_AUDIO_RE.search(title) or _UNSUITABLE_AUDIO_RE.search(author):
        return None

    dur_raw = row.get("musicDurationSeconds") if "musicDurationSeconds" in row else row.get("durationSeconds", row.get("duration"))
    if isinstance(dur_raw, (int, float)) and not isinstance(dur_raw, bool):
        if float(dur_raw) < 8.0 or float(dur_raw) > MAX_SOURCE_DURATION_SECONDS:
            return None
        declared_duration = round(float(dur_raw), 2)
    else:
        declared_duration = None

    audio_url = ""
    for url_key in ("audioFileUrl", "downloadedAudioUrl", "musicAudioUrl", "playUrl", "audioUrl"):
        cand_url = str(row.get(url_key) or "").strip()
        if cand_url.startswith("https://"):
            try:
                _validate_audio_url(cand_url)
                audio_url = cand_url
                break
            except MusicSyncError:
                continue
    if not audio_url:
        return None

    country = str(row.get("country") or row.get("chartRegion") or "US").strip().upper()
    if not _SAFE_COUNTRY_RE.fullmatch(country):
        country = "US"

    raw_cats = row.get("categories")
    categories = (
        [_clean_label(c, max_len=40) for c in raw_cats if isinstance(c, str) and _clean_label(c, max_len=40)][:6]
        if isinstance(raw_cats, list)
        else []
    )
    keyword = _clean_label(row.get("keyword"), max_len=64)
    mood_bucket = classify_track_mood_bucket(
        title=title,
        author=author,
        keyword=keyword,
        categories=categories,
        fallback_index=fallback_index,
    )

    tiktok_url = str(row.get("musicUrl") or row.get("soundUrl") or "").strip()
    if not (tiktok_url.startswith("https://www.tiktok.com/music/") and len(tiktok_url) <= 300 and tiktok_url.isascii()):
        tiktok_url = f"https://www.tiktok.com/music/id-{raw_id}"

    rank_val = row.get("position") if "position" in row else row.get("rank")
    rank = int(rank_val) if type(rank_val) is int and 1 <= rank_val <= 10000 else None
    videos_count_val = row.get("videosInSample") if "videosInSample" in row else row.get("videoCount")
    videos_count = int(videos_count_val) if type(videos_count_val) is int and videos_count_val >= 0 else None
    plays_val = row.get("samplePlays")
    sample_plays = int(plays_val) if type(plays_val) is int and plays_val >= 0 else None

    return {
        "track_id": raw_id,
        "title": title,
        "author": author or "TikTok Commercial Artist",
        "declared_duration_seconds": declared_duration,
        "audio_url": audio_url,
        "tiktok_sound_url": tiktok_url,
        "mood_bucket": mood_bucket,
        "commercial": True,
        "is_original": False,
        "country": country,
        "categories": categories,
        "keyword": keyword or None,
        "rank": rank,
        "videos_count": videos_count,
        "sample_plays": sample_plays,
        "source_actor": source_actor,
    }


def _probe_audio_file(path: Path) -> tuple[float, int]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,sample_rate",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
    )
    info = json.loads(proc.stdout.decode("utf-8"))
    streams = info.get("streams") if isinstance(info, dict) else None
    audio_rates = [
        int(s.get("sample_rate") or 0)
        for s in (streams or [])
        if isinstance(s, dict) and s.get("codec_type") == "audio"
    ]
    if not audio_rates or max(audio_rates) < 16000:
        raise MusicSyncError("invalid_audio_stream", "Downloaded media does not contain a valid >=16kHz audio stream.")
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
    duration = float(fmt.get("duration") or 0.0)
    if not (MIN_NORMALIZED_DURATION_SECONDS <= duration <= MAX_SOURCE_DURATION_SECONDS):
        raise MusicSyncError("invalid_audio_duration", "Audio stream duration is outside supported bounds.")
    return round(duration, 2), max(audio_rates)


def normalize_audio_bytes_to_m4a(raw_audio: bytes) -> tuple[bytes, float]:
    """Verify untrusted audio bytes via ffprobe and normalize into clean 44.1 kHz stereo AAC (.m4a)."""
    if not isinstance(raw_audio, bytes) or len(raw_audio) < 1024:
        raise MusicSyncError("invalid_audio_bytes", "Audio payload is empty or too small.")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        src = folder.joinpath("source.audio")
        dst = folder.joinpath("normalized.m4a")
        src.write_bytes(raw_audio)
        try:
            _probe_audio_file(src)
            pre_vol = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-nostdin",
                    "-v",
                    "info",
                    "-threads",
                    "1",
                    "-t",
                    f"{NORMALIZED_CLIP_MAX_SECONDS:.1f}",
                    "-i",
                    str(src),
                    "-map",
                    "0:a:0",
                    "-af",
                    "volumedetect",
                    "-f",
                    "null",
                    "-",
                ],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=20,
            )
            m_pre = re.search(rb"max_volume: (-?\d+(?:\.\d+)?) dB", pre_vol.stderr or b"")
            if pre_vol.returncode != 0 or not m_pre or float(m_pre.group(1)) <= -45.0:
                raise MusicSyncError("silent_audio_rejected", "Source audio track is silent or inaudible.")
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-threads",
                    "1",
                    "-i",
                    str(src),
                    "-vn",
                    "-map",
                    "0:a:0",
                    "-map_metadata",
                    "-1",
                    "-map_chapters",
                    "-1",
                    "-fflags",
                    "+bitexact",
                    "-flags:a",
                    "+bitexact",
                    "-af",
                    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-48dB,"
                    "loudnorm=I=-16:TP=-1.5:LRA=11",
                    "-t",
                    f"{NORMALIZED_CLIP_MAX_SECONDS:.1f}",
                    "-ac",
                    "2",
                    "-ar",
                    "44100",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-movflags",
                    "+faststart",
                    str(dst),
                ],
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=35,
            )
            norm_duration, _ = _probe_audio_file(dst)
            vol = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-nostdin",
                    "-v",
                    "info",
                    "-threads",
                    "1",
                    "-i",
                    str(dst),
                    "-map",
                    "0:a:0",
                    "-af",
                    "volumedetect",
                    "-f",
                    "null",
                    "-",
                ],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=20,
            )
        except subprocess.SubprocessError as exc:
            raise MusicSyncError("audio_transcode_failed", "FFmpeg rejected the downloaded audio file.") from exc
        m_vol = re.search(rb"max_volume: (-?\d+(?:\.\d+)?) dB", vol.stderr or b"")
        if vol.returncode != 0 or not m_vol or float(m_vol.group(1)) <= -45.0:
            raise MusicSyncError("silent_audio_rejected", "Normalized audio track is silent or inaudible.")
        m4a_bytes = dst.read_bytes()
    if not (2048 <= len(m4a_bytes) <= 4 * 1024 * 1024):
        raise MusicSyncError("invalid_normalized_m4a", "Normalized M4A size is out of bounds.")
    return m4a_bytes, norm_duration


def _prune_retired_track_files(tracks_dir: Path, active_filenames: set[str], *, now: float) -> None:
    retired: list[tuple[float, Path]] = []
    for entry in tracks_dir.iterdir():
        if not _TRACK_FILENAME_RE.fullmatch(entry.name) or entry.name in active_filenames:
            continue
        try:
            st = entry.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if now - st.st_mtime > RETIRED_TRACK_KEEP_SECONDS:
            entry.unlink(missing_ok=True)
        else:
            retired.append((st.st_mtime, entry))
    retired.sort(reverse=True)
    for _, old_path in retired[MAX_RETIRED_TRACK_FILES:]:
        old_path.unlink(missing_ok=True)


OPENVERSE_API_HOST = "api.openverse.org"
OPENVERSE_SOURCE = "openverse/cc0-commercial-music"
CURATED_CC0_SOURCE = "curated/freesound-cc0-studio"
CURATED_SECOND_CDN_SOURCE = "curated/incompetech-studio-backup"
EMERGENCY_SYNTH_SOURCE = "emergency/ffmpeg-harmonic-groove"
EMERGENCY_CACHE_TTL_SECONDS = 900

OPENVERSE_MOOD_QUERIES: tuple[tuple[str, str], ...] = (
    ("energetic", "funk beat"),
    ("playful", "funky guitar"),
    ("warm", "acoustic guitar"),
    ("chill", "lofi"),
)

_OPENVERSE_TUNING_NOISE_RE = re.compile(
    r"\b(open\s+e\s+and\s+e|tuning|metronome|one[\s-]?shot|single\s+note|test\s+tone|white\s+noise|pink\s+noise)\b",
    re.IGNORECASE,
)

CURATED_CC0_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "track_id": "cc0_en_538719",
        "title": "Funk Beat Groove",
        "author": "eliot-beats (CC0)",
        "declared_duration_seconds": 151.4,
        "audio_url": "https://cdn.freesound.org/previews/538/538719_11865776-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/538719/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_en_536250",
        "title": "Streetwear Hip-Hop Groove",
        "author": "Cloud-10 (CC0)",
        "declared_duration_seconds": 79.7,
        "audio_url": "https://cdn.freesound.org/previews/536/536250_10403690-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/536250/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_en_421888",
        "title": "Retro Runway Beat",
        "author": "B_Sean (CC0)",
        "declared_duration_seconds": 90.0,
        "audio_url": "https://cdn.freesound.org/previews/421/421888_6785762-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/421888/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_en_050720",
        "title": "Upbeat Funk Drums Groove",
        "author": "RutgerMuller (CC0)",
        "declared_duration_seconds": 14.4,
        "audio_url": "https://cdn.freesound.org/previews/50/50720_179538-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/50720/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_pl_347989",
        "title": "Funky Boutique Guitar Groove",
        "author": "leach237 (CC0)",
        "declared_duration_seconds": 73.1,
        "audio_url": "https://cdn.freesound.org/previews/347/347989_5871381-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/347989/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_pl_614130",
        "title": "Arcade Aroma Indie Pop",
        "author": "Touda (CC0)",
        "declared_duration_seconds": 72.3,
        "audio_url": "https://cdn.freesound.org/previews/614/614130_5848783-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/614130/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_pl_347987",
        "title": "Sunny House Guitar Loop",
        "author": "leach237 (CC0)",
        "declared_duration_seconds": 22.5,
        "audio_url": "https://cdn.freesound.org/previews/347/347987_5871381-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/347987/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_pl_583698",
        "title": "Upbeat Major Piano Groove",
        "author": "deadrobotmusic (CC0)",
        "declared_duration_seconds": 22.1,
        "audio_url": "https://cdn.freesound.org/previews/583/583698_11532701-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/583698/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_wm_211963",
        "title": "Acoustic Guitar Rhythm",
        "author": "maurolupo (CC0)",
        "declared_duration_seconds": 21.3,
        "audio_url": "https://cdn.freesound.org/previews/211/211963_3931578-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/211963/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_wm_338082",
        "title": "Warm Acoustic Guitar Melody",
        "author": "Garuda1982 (CC0)",
        "declared_duration_seconds": 16.3,
        "audio_url": "https://cdn.freesound.org/previews/338/338082_2061858-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/338082/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_wm_449812",
        "title": "Acoustic Guitar and Keys",
        "author": "tyballer92 (CC0)",
        "declared_duration_seconds": 60.2,
        "audio_url": "https://cdn.freesound.org/previews/449/449812_1696610-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/449812/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_wm_536488",
        "title": "Warm Piano and Bass Loop",
        "author": "Jadis0x_ (CC0)",
        "declared_duration_seconds": 14.8,
        "audio_url": "https://cdn.freesound.org/previews/536/536488_11915007-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/536488/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_ch_629154",
        "title": "Lofi Jazz Organ 95 BPM",
        "author": "HoliznaCC0",
        "declared_duration_seconds": 40.4,
        "audio_url": "https://cdn.freesound.org/previews/629/629154_12574855-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/629154/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_ch_629147",
        "title": "Chill Lofi Melody 95 BPM",
        "author": "HoliznaCC0",
        "declared_duration_seconds": 40.4,
        "audio_url": "https://cdn.freesound.org/previews/629/629147_12574855-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/629147/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_ch_629150",
        "title": "Lofi Guitar Groove 119 BPM",
        "author": "HoliznaCC0",
        "declared_duration_seconds": 38.3,
        "audio_url": "https://cdn.freesound.org/previews/629/629150_12574855-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/629150/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
    {
        "track_id": "cc0_ch_629170",
        "title": "Chill Lofi Electric Piano 80 BPM",
        "author": "HoliznaCC0",
        "declared_duration_seconds": 24.0,
        "audio_url": "https://cdn.freesound.org/previews/629/629170_12574855-hq.mp3",
        "tiktok_sound_url": "https://freesound.org/s/629170/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "CC0 Commercial"],
    },
)

CURATED_SECOND_CDN_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "track_id": "inc_en_funkorama",
        "title": "Funkorama Groove",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 201.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Funkorama.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "Studio Backup"],
    },
    {
        "track_id": "inc_en_wallpaper",
        "title": "Wallpaper Upbeat Pop",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 220.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Wallpaper.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "energetic",
        "categories": ["Outfit", "Studio Backup"],
    },
    {
        "track_id": "inc_pl_carefree",
        "title": "Carefree Acoustic Pop",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 205.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Carefree.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "Studio Backup"],
    },
    {
        "track_id": "inc_pl_cheery_monday",
        "title": "Cheery Monday Strut",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 80.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Cheery%20Monday.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "playful",
        "categories": ["Outfit", "Studio Backup"],
    },
    {
        "track_id": "inc_wm_bossa_antigua",
        "title": "Bossa Antigua Warm Groove",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 283.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Bossa%20Antigua.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "Studio Backup"],
    },
    {
        "track_id": "inc_wm_lobby_time",
        "title": "Lobby Time Boutique Lounge",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 193.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Lobby%20Time.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "warm",
        "categories": ["Daily Life", "Studio Backup"],
    },
    {
        "track_id": "inc_ch_chill_wave",
        "title": "Chill Wave Street Lounge",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 240.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Chill%20Wave.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "Studio Backup"],
    },
    {
        "track_id": "inc_ch_airport_lounge",
        "title": "Airport Lounge Mellow Groove",
        "author": "Studio Instrumental Backup",
        "declared_duration_seconds": 308.0,
        "audio_url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Airport%20Lounge.mp3",
        "tiktok_sound_url": "https://incompetech.com/music/royalty-free/",
        "mood_bucket": "chill",
        "categories": ["Daily Life", "Studio Backup"],
    },
)


def _is_test_runtime(settings: Any = None, env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    if str(environ.get("TESTING") or "").strip().lower() == "true":
        return True
    if "PYTEST_CURRENT_TEST" in environ:
        return True
    cfg = settings if settings is not None else get_settings()
    app_env = str(getattr(cfg, "APP_ENV", "") or environ.get("APP_ENV") or "").strip().lower()
    return app_env == "test"


def _build_curated_candidates(
    catalog: tuple[dict[str, Any], ...],
    *,
    source_actor: str,
    country: str = "US",
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(catalog, start=1):
        out.append(
            {
                "track_id": item["track_id"],
                "title": item["title"],
                "author": item["author"],
                "declared_duration_seconds": item["declared_duration_seconds"],
                "audio_url": item["audio_url"],
                "tiktok_sound_url": item["tiktok_sound_url"],
                "mood_bucket": item["mood_bucket"],
                "commercial": True,
                "is_original": False,
                "country": country,
                "categories": list(item.get("categories") or []),
                "keyword": None,
                "rank": idx,
                "videos_count": None,
                "sample_plays": None,
                "source_actor": source_actor,
            }
        )
    return out


def fetch_openverse_cc0_candidates(
    *,
    per_bucket: int = 4,
    country: str = "US",
    transport: Callable[..., tuple[int, dict[str, str], bytes]] = _default_https_transport,
    pace_seconds: float | None = None,
) -> list[dict[str, Any]]:
    """Zero-token live discovery of CC0 / Public-Domain commercial music via Openverse HTTPS API."""
    from urllib.parse import quote

    delay = (0.9 if transport is _default_https_transport else 0.0) if pace_seconds is None else max(0.0, float(pace_seconds))
    discovered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    headers = {
        "Accept": "application/json",
        "User-Agent": "CAM-TikTok-Music-Pool/1.0",
    }
    for q_idx, (bucket, query) in enumerate(OPENVERSE_MOOD_QUERIES):
        if q_idx > 0 and delay > 0:
            time.sleep(delay)
        path_q = f"/v1/audio/?q={quote(query)}&license=cc0,pdm&page_size=20"
        status, _, raw = transport(
            "GET",
            OPENVERSE_API_HOST,
            path_q,
            headers,
            None,
            MAX_MCP_REPLY_BYTES,
            timeout=15.0,
        )
        if status == 429:
            raise MusicSyncError("openverse_rate_limited", "Openverse audio discovery API rate-limited request.")
        if status != 200 or not raw:
            raise MusicSyncError("openverse_http_error", f"Openverse audio discovery API returned HTTP {status}.")
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MusicSyncError("openverse_invalid_json", "Openverse audio discovery API returned invalid JSON.") from exc
        rows = doc.get("results") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            continue
        bucket_added = 0
        for row in rows:
            if bucket_added >= per_bucket or not isinstance(row, dict):
                break
            lic = str(row.get("license") or "").strip().lower()
            if lic not in ("cc0", "pdm"):
                continue
            raw_uuid = re.sub(r"[^A-Za-z0-9]", "", str(row.get("id") or ""))[:16].lower()
            if len(raw_uuid) < 6:
                continue
            track_id = f"ov_{bucket[:2]}_{raw_uuid}"
            if track_id in seen_ids:
                continue
            dur_ms = row.get("duration")
            if not isinstance(dur_ms, (int, float)) or isinstance(dur_ms, bool):
                continue
            dur_s = round(float(dur_ms) / 1000.0, 2)
            if not (10.0 <= dur_s <= 240.0):
                continue
            raw_title = re.sub(r"\.(wav|mp3|flac|aiff?|ogg|m4a)$", "", str(row.get("title") or ""), flags=re.IGNORECASE)
            title = _clean_label(raw_title, max_len=120)
            author = _clean_label(row.get("creator") or "Openverse CC0 Studio", max_len=90) or "Openverse CC0 Studio"
            if not title or _UNSUITABLE_AUDIO_RE.search(title) or _UNSUITABLE_AUDIO_RE.search(author) or _OPENVERSE_TUNING_NOISE_RE.search(title):
                continue
            audio_url = str(row.get("url") or "").strip()
            if not audio_url.startswith("https://"):
                continue
            try:
                _validate_audio_url(audio_url)
            except MusicSyncError:
                continue
            landing = str(row.get("foreign_landing_url") or "").strip()
            if not (landing.startswith("https://") and len(landing) <= 300 and landing.isascii()):
                landing = f"https://openverse.org/audio/{row.get('id')}"
            seen_ids.add(track_id)
            bucket_added += 1
            discovered.append(
                {
                    "track_id": track_id,
                    "title": title,
                    "author": f"{author} (CC0)",
                    "declared_duration_seconds": dur_s,
                    "audio_url": audio_url,
                    "tiktok_sound_url": landing,
                    "mood_bucket": bucket,
                    "commercial": True,
                    "is_original": False,
                    "country": country,
                    "categories": ["CC0 Commercial", query.title()],
                    "keyword": query,
                    "rank": bucket_added,
                    "videos_count": None,
                    "sample_plays": None,
                    "source_actor": OPENVERSE_SOURCE,
                }
            )
    return discovered


def synthesize_emergency_harmonic_groove_m4a(mood_bucket: str) -> tuple[bytes, float]:
    """Offline last-resort warm stereo harmonic electric-piano & soft bass groove (-18 LUFS)."""
    chords = {
        "energetic": ("130.81", "261.63", "329.63", "392.00", "493.88", "2.0"),
        "playful": ("174.61", "261.63", "349.23", "440.00", "523.25", "1.8"),
        "warm": ("196.00", "246.94", "293.66", "392.00", "493.88", "1.4"),
        "chill": ("110.00", "220.00", "261.63", "329.63", "493.88", "1.25"),
    }
    f0, f1, f2, f3, f4, rate = chords.get(mood_bucket, chords["warm"])
    expr_l = (
        f"(0.72+0.28*sin(2*PI*{rate}*t))*"
        f"(0.24*sin(2*PI*{f0}*t)+0.20*sin(2*PI*{f1}*t)+0.17*sin(2*PI*{f2}*t)+0.14*sin(2*PI*{f3}*t)+0.10*sin(2*PI*{f4}*t))"
    )
    expr_r = (
        f"(0.72+0.28*sin(2*PI*{rate}*t+0.35))*"
        f"(0.24*sin(2*PI*{f0}*t)+0.19*sin(2*PI*{f1}*1.001*t)+0.17*sin(2*PI*{f2}*t)+0.15*sin(2*PI*{f3}*0.999*t)+0.10*sin(2*PI*{f4}*t))"
    )
    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp).joinpath("emergency.m4a")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-threads",
                "1",
                "-f",
                "lavfi",
                "-i",
                f"aevalsrc='{expr_l}|{expr_r}':s=44100:d=12.0",
                "-af",
                "lowpass=f=1450,loudnorm=I=-18:TP=-1.5:LRA=7,afade=t=in:st=0:d=0.25,afade=t=out:st=11.15:d=0.85",
                "-map_metadata",
                "-1",
                "-fflags",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-ac",
                "2",
                "-ar",
                "44100",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                str(dst),
            ],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        dur, _ = _probe_audio_file(dst)
        return dst.read_bytes(), dur


def sync_trending_music_pool(
    *,
    settings: Any = None,
    env: dict[str, str] | None = None,
    countries: list[str] | tuple[str, ...] = ("US",),
    force_refresh: bool = False,
    max_tracks: int | None = None,
    allow_backup: bool = True,
    allow_emergency_synth: bool = True,
    mcp_transport: Callable[..., tuple[int, dict[str, str], bytes]] = _default_https_transport,
    openverse_transport: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
    audio_transport: Callable[..., tuple[int, dict[str, str], bytes]] = _default_https_transport,
    now_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Synchronize commercial background music across 5 resilient tiers (Apify Primary -> Apify Top-up -> Openverse CC0 -> Multi-CDN Curated Studio -> Stale Cache / Offline FFmpeg Groove)."""
    cfg = resolve_music_config(settings=settings, env=env)
    ov_tx = openverse_transport if openverse_transport is not None else _default_https_transport
    norm_countries = [
        str(c).strip().upper()
        for c in (countries or ("US",))
        if _SAFE_COUNTRY_RE.fullmatch(str(c).strip().upper())
    ][:3]
    if not norm_countries:
        norm_countries = ["US"]
    cap_tracks = max(4, min(cfg.max_pool_tracks, int(max_tracks or cfg.max_pool_tracks)))
    target_min = min(cfg.min_pool_tracks, cap_tracks)
    pool_dir = resolve_pool_dir(settings=settings, env=env)
    tracks_dir = pool_dir.joinpath("tracks")
    lock_fd = os.open(
        pool_dir.joinpath("sync.lock"),
        os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        now = int(now_fn())
        existing = read_pool_manifest(pool_dir)
        valid_existing = [
            t for t in existing["tracks"]
            if _TRACK_FILENAME_RE.fullmatch(str(t.get("filename") or ""))
            and tracks_dir.joinpath(str(t["filename"])).is_file()
        ]
        existing_sources = {str(t.get("source_actor") or "") for t in valid_existing}
        existing_is_emergency = bool(valid_existing) and existing_sources <= {EMERGENCY_SYNTH_SOURCE}
        existing_has_apify = bool(existing_sources & {PRIMARY_ACTOR, TOPUP_ACTOR})
        effective_ttl = EMERGENCY_CACHE_TTL_SECONDS if existing_is_emergency else cfg.cache_ttl_seconds
        should_upgrade_to_apify = bool(cfg.apify_token) and not existing_has_apify

        age = max(0, now - int(existing.get("synced_at") or 0)) if existing.get("synced_at") else None
        if (
            not force_refresh
            and not should_upgrade_to_apify
            and valid_existing
            and age is not None
            and age < effective_ttl
            and existing.get("countries") == norm_countries
        ):
            return {
                "outcome": "cached",
                "synced_at": existing["synced_at"],
                "age_seconds": age,
                "total_tracks": len(valid_existing),
                "countries": norm_countries,
                "actors_queried": sorted(existing_sources),
                "counts_by_mood_bucket": _counts_by_bucket(valid_existing),
                "tier_warnings": {},
            }

        if not cfg.apify_token and not allow_backup:
            raise MusicSyncError(
                "missing_apify_token",
                "TIKTOK_MUSIC_APIFY_TOKEN (or APIFY_TOKEN) is required when backup tiers are disabled.",
            )

        existing_by_id = {str(t.get("track_id")): t for t in valid_existing}
        verified_tracks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        actors_queried: list[str] = []
        tier_warnings: dict[str, str] = {}
        rejected_audio = 0
        last_apify_exc: MusicSyncError | None = None

        def _ingest_candidates(cands: list[dict[str, Any]]) -> int:
            nonlocal rejected_audio
            added = 0
            for cand in cands:
                if len(verified_tracks) >= cap_tracks:
                    break
                tid = str(cand.get("track_id") or "")
                if not tid or tid in seen_ids:
                    continue
                prior = existing_by_id.get(tid)
                if (
                    not force_refresh
                    and prior is not None
                    and _TRACK_FILENAME_RE.fullmatch(str(prior.get("filename") or ""))
                    and tracks_dir.joinpath(str(prior["filename"])).is_file()
                ):
                    seen_ids.add(tid)
                    verified_tracks.append(
                        {
                            **{k: v for k, v in cand.items() if k != "audio_url"},
                            "filename": prior["filename"],
                            "audio_sha256": prior["audio_sha256"],
                            "duration_seconds": prior["duration_seconds"],
                            "bytes": prior["bytes"],
                        }
                    )
                    added += 1
                    continue
                try:
                    raw_audio = download_validated_audio(
                        cand["audio_url"],
                        max_bytes=cfg.max_audio_bytes,
                        transport=audio_transport,
                    )
                    m4a_bytes, norm_dur = normalize_audio_bytes_to_m4a(raw_audio)
                except MusicSyncError:
                    rejected_audio += 1
                    continue
                audio_sha = sha256(m4a_bytes).hexdigest()
                fname = f"track-{tid}-{audio_sha[:16]}.m4a"
                _write_private_bytes(tracks_dir.joinpath(fname), m4a_bytes)
                seen_ids.add(tid)
                verified_tracks.append(
                    {
                        **{k: v for k, v in cand.items() if k != "audio_url"},
                        "filename": fname,
                        "audio_sha256": audio_sha,
                        "duration_seconds": norm_dur,
                        "bytes": len(m4a_bytes),
                    }
                )
                added += 1
            return added

        def _needs_more_tracks() -> bool:
            if len(verified_tracks) < target_min:
                return True
            if target_min < len(MOOD_BUCKETS):
                return False
            counts = _counts_by_bucket(verified_tracks)
            return any(counts[b] == 0 for b in MOOD_BUCKETS) and len(verified_tracks) < cap_tracks

        # Tier 1 & Tier 2: Apify MCP Live TikTok Trending Commercial Sounds
        if cfg.apify_token:
            try:
                client = ApifyMcpClient(cfg.apify_token, mcp_url=cfg.mcp_url, transport=mcp_transport)
                primary_rows = client.run_actor_and_fetch_items(
                    PRIMARY_ACTOR,
                    {
                        "countries": norm_countries,
                        "categories": ["Outfit", "Daily Life"],
                        "commercialOnly": True,
                        "excludeOriginalSounds": True,
                        "minVideos": 1,
                        "maxSounds": cap_tracks,
                        "downloadAudio": True,
                    },
                    max_items=cap_tracks + 10,
                    max_charge_usd=cfg.max_charge_usd,
                )
                actors_queried.append(PRIMARY_ACTOR)
                p_cands = [
                    c
                    for idx, raw_row in enumerate(primary_rows)
                    if (
                        c := normalize_candidate_row(
                            raw_row,
                            source_actor=PRIMARY_ACTOR,
                            fallback_index=idx,
                            trusted_commercial_pre_filter=False,
                        )
                    )
                    is not None
                ]
                _ingest_candidates(p_cands)
            except MusicSyncError as exc:
                last_apify_exc = exc
                tier_warnings["apify_primary"] = exc.code

            if _needs_more_tracks() and (last_apify_exc is None or last_apify_exc.code not in ("apify_auth_failed", "apify_quota_exceeded")):
                try:
                    client = ApifyMcpClient(cfg.apify_token, mcp_url=cfg.mcp_url, transport=mcp_transport)
                    needed = max(8, cap_tracks - len(verified_tracks))
                    per_kw = max(3, min(10, (needed + 3) // 4))
                    topup_rows = client.run_actor_and_fetch_items(
                        TOPUP_ACTOR,
                        {
                            "keywords": [kw for kw, _ in TOPUP_KEYWORD_TO_BUCKET],
                            "region": norm_countries[0],
                            "onlyCommercial": True,
                            "excludeOriginal": True,
                            "minDurationSeconds": 10,
                            "maxDurationSeconds": 240,
                            "maxSoundsPerKeyword": per_kw,
                            "maxItems": needed + 8,
                            "compact": True,
                        },
                        max_items=needed + 12,
                        max_charge_usd=cfg.max_charge_usd,
                    )
                    actors_queried.append(TOPUP_ACTOR)
                    t_cands = [
                        c
                        for idx, raw_row in enumerate(topup_rows)
                        if (
                            c := normalize_candidate_row(
                                raw_row,
                                source_actor=TOPUP_ACTOR,
                                fallback_index=len(verified_tracks) + idx,
                                trusted_commercial_pre_filter=True,
                            )
                        )
                        is not None
                    ]
                    _ingest_candidates(t_cands)
                except MusicSyncError as exc:
                    last_apify_exc = exc
                    tier_warnings["apify_topup"] = exc.code
        else:
            tier_warnings["apify"] = "no_apify_token_using_backup"

        if not allow_backup:
            if not verified_tracks:
                err = last_apify_exc or MusicSyncError(
                    "no_valid_commercial_tracks",
                    "Apify sync returned zero verified commercial non-original audio tracks.",
                )
                write_pool_manifest(
                    pool_dir,
                    {
                        **existing,
                        "tracks": valid_existing,
                        "last_failure_at": now,
                        "last_failure_code": err.code,
                    },
                )
                raise err

        # Tier 3: Zero-key Live Openverse CC0 / Public-Domain Commercial Music Discovery
        if allow_backup and _needs_more_tracks():
            try:
                per_bkt = max(2, min(6, (max(target_min, 8) + 3) // 4))
                ov_cands = fetch_openverse_cc0_candidates(
                    per_bucket=per_bkt,
                    country=norm_countries[0],
                    transport=ov_tx,
                )
                actors_queried.append(OPENVERSE_SOURCE)
                _ingest_candidates(ov_cands)
            except MusicSyncError as exc:
                tier_warnings["openverse"] = exc.code

        # Tier 4A: Curated Direct CC0 Studio Loops on cdn.freesound.org (no search API dependency)
        if allow_backup and _needs_more_tracks():
            actors_queried.append(CURATED_CC0_SOURCE)
            cur_cc0 = _build_curated_candidates(
                CURATED_CC0_CATALOG,
                source_actor=CURATED_CC0_SOURCE,
                country=norm_countries[0],
            )
            counts_now = _counts_by_bucket(verified_tracks)
            prioritized_cc0 = sorted(
                cur_cc0,
                key=lambda item: (counts_now.get(item["mood_bucket"], 0), item["rank"] or 99),
            )
            _ingest_candidates(prioritized_cc0)

        # Tier 4B: Independent Second-CDN Studio Instrumentals on incompetech.com
        counts_after_4a = _counts_by_bucket(verified_tracks)
        if allow_backup and (len(verified_tracks) < 4 or any(counts_after_4a[b] == 0 for b in MOOD_BUCKETS)):
            actors_queried.append(CURATED_SECOND_CDN_SOURCE)
            cur_inc = _build_curated_candidates(
                CURATED_SECOND_CDN_CATALOG,
                source_actor=CURATED_SECOND_CDN_SOURCE,
                country=norm_countries[0],
            )
            prioritized_inc = sorted(
                cur_inc,
                key=lambda item: (counts_after_4a.get(item["mood_bucket"], 0), item["rank"] or 99),
            )
            _ingest_candidates(prioritized_inc)

        # Tier 5A: Stale-While-Revalidate local verified .m4a preservation
        if not verified_tracks and valid_existing:
            fail_code = (
                (last_apify_exc.code if last_apify_exc else None)
                or tier_warnings.get("openverse")
                or "all_upstreams_unreachable"
            )
            write_pool_manifest(
                pool_dir,
                {
                    **existing,
                    "tracks": valid_existing,
                    "last_failure_at": now,
                    "last_failure_code": fail_code,
                },
            )
            return {
                "outcome": "stale_preserved",
                "synced_at": existing.get("synced_at") or now,
                "age_seconds": age or 0,
                "total_tracks": len(valid_existing),
                "rejected_candidates": rejected_audio,
                "actors_queried": actors_queried,
                "countries": norm_countries,
                "counts_by_mood_bucket": _counts_by_bucket(valid_existing),
                "tier_warnings": tier_warnings,
            }

        # Tier 5B: 100% Offline Multi-Chord Warm Harmonic Groove Synthesizer (cold disk + total network blackout)
        outcome_label = "synced"
        if not verified_tracks and allow_backup and allow_emergency_synth:
            actors_queried.append(EMERGENCY_SYNTH_SOURCE)
            for idx, bkt in enumerate(MOOD_BUCKETS, start=1):
                if len(verified_tracks) >= cap_tracks:
                    break
                try:
                    m4a_bytes, norm_dur = synthesize_emergency_harmonic_groove_m4a(bkt)
                except (subprocess.SubprocessError, MusicSyncError, OSError):
                    continue
                tid = f"em_{bkt}_groove_v1"
                audio_sha = sha256(m4a_bytes).hexdigest()
                fname = f"track-{tid}-{audio_sha[:16]}.m4a"
                _write_private_bytes(tracks_dir.joinpath(fname), m4a_bytes)
                verified_tracks.append(
                    {
                        "track_id": tid,
                        "title": f"CAM Warm {bkt.title()} Studio Groove",
                        "author": "CAM Emergency Harmonic Synth",
                        "declared_duration_seconds": norm_dur,
                        "tiktok_sound_url": "",
                        "mood_bucket": bkt,
                        "commercial": True,
                        "is_original": False,
                        "country": norm_countries[0],
                        "categories": ["Offline Backup"],
                        "keyword": bkt,
                        "rank": idx,
                        "videos_count": None,
                        "sample_plays": None,
                        "source_actor": EMERGENCY_SYNTH_SOURCE,
                        "filename": fname,
                        "audio_sha256": audio_sha,
                        "duration_seconds": norm_dur,
                        "bytes": len(m4a_bytes),
                    }
                )
            if verified_tracks:
                outcome_label = "emergency_synthesized"

        if not verified_tracks:
            fail_code = (last_apify_exc.code if last_apify_exc else None) or "no_valid_commercial_tracks"
            write_pool_manifest(
                pool_dir,
                {
                    **existing,
                    "tracks": valid_existing,
                    "last_failure_at": now,
                    "last_failure_code": fail_code,
                },
            )
            raise MusicSyncError(
                fail_code,
                "All configured music discovery and backup tiers returned zero verified tracks.",
            )

        active_files = {t["filename"] for t in verified_tracks}
        warn_code = next(
            (v for k, v in tier_warnings.items() if v != "no_apify_token_using_backup"),
            None,
        )
        new_manifest = {
            "schema": POOL_SCHEMA_VERSION,
            "synced_at": now,
            "countries": norm_countries,
            "tracks": verified_tracks,
            "last_failure_at": 0,
            "last_failure_code": warn_code,
        }
        write_pool_manifest(pool_dir, new_manifest)
        _prune_retired_track_files(tracks_dir, active_files, now=float(now))
        return {
            "outcome": outcome_label,
            "synced_at": now,
            "age_seconds": 0,
            "total_tracks": len(verified_tracks),
            "rejected_candidates": rejected_audio,
            "actors_queried": actors_queried,
            "countries": norm_countries,
            "counts_by_mood_bucket": _counts_by_bucket(verified_tracks),
            "tier_warnings": tier_warnings,
        }
    finally:
        os.close(lock_fd)


def _counts_by_bucket(tracks: list[dict[str, Any]]) -> dict[str, int]:
    counts = {b: 0 for b in MOOD_BUCKETS}
    for row in tracks:
        b = str(row.get("mood_bucket") or "warm")
        if b in counts:
            counts[b] += 1
    return counts


def maybe_auto_sync_pool(
    settings: Any = None,
    env: dict[str, str] | None = None,
    *,
    allow_in_tests: bool = False,
    now_fn: Callable[[], float] = time.time,
) -> bool:
    """Non-fatal background 24h refresh check for Jenca workers (always works with or without Apify token via 5-tier backup)."""
    cfg = resolve_music_config(settings=settings, env=env)
    if not cfg.enabled:
        return False
    if not allow_in_tests and _is_test_runtime(settings=settings, env=env):
        return False
    try:
        pool_dir = resolve_pool_dir(settings=settings, env=env, create=False)
        manifest = read_pool_manifest(pool_dir)
        now = int(now_fn())
        last_fail = int(manifest.get("last_failure_at") or 0)
        if last_fail and 0 <= now - last_fail < FAILURE_COOLDOWN_SECONDS:
            return False
        synced_at = int(manifest.get("synced_at") or 0)
        tracks_dir = pool_dir.joinpath("tracks")
        valid_rows = [
            t for t in manifest["tracks"]
            if _TRACK_FILENAME_RE.fullmatch(str(t.get("filename") or ""))
            and tracks_dir.joinpath(str(t["filename"])).is_file()
        ]
        sources = {str(t.get("source_actor") or "") for t in valid_rows}
        is_emergency = bool(valid_rows) and sources <= {EMERGENCY_SYNTH_SOURCE}
        has_apify = bool(sources & {PRIMARY_ACTOR, TOPUP_ACTOR})
        ttl = EMERGENCY_CACHE_TTL_SECONDS if is_emergency else cfg.cache_ttl_seconds
        upgrade_apify = bool(cfg.apify_token) and not has_apify
        if valid_rows and not upgrade_apify and synced_at and 0 <= now - synced_at < ttl:
            return False
        sync_trending_music_pool(settings=settings, env=env, now_fn=now_fn)
        return True
    except Exception as exc:
        code = exc.code if isinstance(exc, MusicSyncError) else type(exc).__name__
        control.LOG.info("TikTok music pool background sync skipped reason=%s", str(code)[:48])
        return False


_WARMUP_STARTED = False
_WARMUP_LOCK = threading.Lock()


def start_background_pool_warmup(
    settings: Any = None,
    *,
    logger: Any = None,
) -> bool:
    """Start a single non-blocking daemon thread to warm the commercial music pool on live video-worker startup."""
    global _WARMUP_STARTED
    cfg = resolve_music_config(settings=settings)
    if not cfg.enabled or _is_test_runtime(settings=settings):
        return False
    with _WARMUP_LOCK:
        if _WARMUP_STARTED:
            return False
        _WARMUP_STARTED = True

    def _runner() -> None:
        try:
            synced = maybe_auto_sync_pool(settings=settings)
            snap = query_pool_status(settings=settings)
            if logger is not None:
                logger.info(
                    "tiktok_music_pool_warmup_ready",
                    extra={
                        "synced": synced,
                        "pool_status": snap.get("pool_status"),
                        "active_tier": snap.get("active_tier"),
                        "total_tracks": snap.get("total_tracks"),
                        "counts_by_mood_bucket": snap.get("counts_by_mood_bucket"),
                    },
                )
        except Exception as exc:
            if logger is not None:
                logger.warning(
                    "tiktok_music_pool_warmup_skipped",
                    extra={"reason": type(exc).__name__},
                )

    threading.Thread(
        target=_runner,
        name="cam-tiktok-music-warmup",
        daemon=True,
    ).start()
    return True

def _verified_track_bytes_and_meta(
    tracks_dir: Path,
    track: dict[str, Any],
) -> tuple[bytes, dict[str, Any]] | None:
    fname = str(track.get("filename") or "")
    expected_sha = str(track.get("audio_sha256") or "")
    if not _TRACK_FILENAME_RE.fullmatch(fname) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return None
    fpath = tracks_dir.joinpath(fname)
    if not fpath.exists():
        return None
    try:
        audio_bytes = _read_private_bytes(fpath, max_bytes=4 * 1024 * 1024)
    except MusicSyncError:
        return None
    if sha256(audio_bytes).hexdigest() != expected_sha:
        return None
    return audio_bytes, public_track_summary(track)


def load_pinned_track(
    *,
    track_id: str,
    audio_sha256: str,
    settings: Any = None,
    env: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, Any]] | None:
    """Reload an exact previously selected track for idempotent Jenca poll retries."""
    if not _SAFE_TRACK_ID_RE.fullmatch(str(track_id or "")) or not re.fullmatch(r"[0-9a-f]{64}", str(audio_sha256 or "")):
        return None
    try:
        pool_dir = resolve_pool_dir(settings=settings, env=env, create=False)
    except MusicSyncError:
        return None
    tracks_dir = pool_dir.joinpath("tracks")
    manifest = read_pool_manifest(pool_dir)
    for row in manifest["tracks"]:
        if row.get("track_id") == track_id and row.get("audio_sha256") == audio_sha256:
            loaded = _verified_track_bytes_and_meta(tracks_dir, row)
            if loaded is not None:
                return loaded
    fname = f"track-{track_id}-{audio_sha256[:16]}.m4a"
    fallback_row = {
        "track_id": track_id,
        "title": "Pinned Commercial Track",
        "author": "TikTok Commercial Artist",
        "mood_bucket": "warm",
        "commercial": True,
        "country": "US",
        "source_actor": PRIMARY_ACTOR,
        "tiktok_sound_url": f"https://www.tiktok.com/music/id-{track_id}",
        "filename": fname,
        "audio_sha256": audio_sha256,
        "duration_seconds": 8.0,
    }
    return _verified_track_bytes_and_meta(tracks_dir, fallback_row)


def select_cached_track(
    *,
    tenant_id: str,
    listing_key: str,
    artwork_sha256: str,
    garment_code: str = "C1717",
    story_mood: str = "warm",
    settings: Any = None,
    env: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, Any]] | None:
    """Deterministically pick a mood-matched commercial track from the local verified cache."""
    cfg = resolve_music_config(settings=settings, env=env)
    if not cfg.enabled:
        return None
    try:
        pool_dir = resolve_pool_dir(settings=settings, env=env, create=False)
    except MusicSyncError:
        return None
    manifest = read_pool_manifest(pool_dir)
    if not manifest["tracks"]:
        return None
    tracks_dir = pool_dir.joinpath("tracks")
    target_bucket = mood_to_bucket(story_mood)

    available: list[tuple[bytes, dict[str, Any], str]] = []
    for row in manifest["tracks"]:
        loaded = _verified_track_bytes_and_meta(tracks_dir, row)
        if loaded is not None:
            available.append((loaded[0], loaded[1], str(row.get("mood_bucket") or "warm")))
    if not available:
        return None

    bucket_matches = [(b, m) for b, m, bkt in available if bkt == target_bucket]
    pool = bucket_matches if bucket_matches else [(b, m) for b, m, _ in available]
    sku = str(garment_code or "C1717").strip().upper()
    seed = f"{tenant_id}:{listing_key}:{artwork_sha256}:{sku}".encode("utf-8")
    idx = int(sha256(seed).hexdigest()[:12], 16) % len(pool)
    return pool[idx]


def public_track_summary(track: dict[str, Any]) -> dict[str, Any]:
    """Sanitized public/MCP metadata view; never exposes local filesystem paths."""
    return {
        "track_id": str(track.get("track_id") or ""),
        "title": str(track.get("title") or ""),
        "author": str(track.get("author") or ""),
        "duration_seconds": track.get("duration_seconds"),
        "mood_bucket": str(track.get("mood_bucket") or "warm"),
        "commercial": bool(track.get("commercial", True)),
        "country": str(track.get("country") or "US"),
        "categories": list(track.get("categories") or []),
        "rank": track.get("rank"),
        "videos_count": track.get("videos_count"),
        "sample_plays": track.get("sample_plays"),
        "source_actor": str(track.get("source_actor") or PRIMARY_ACTOR),
        "tiktok_sound_url": str(track.get("tiktok_sound_url") or ""),
        "audio_sha256": str(track.get("audio_sha256") or ""),
    }


def _resolve_active_tier(valid_rows: list[dict[str, Any]], *, enabled: bool) -> str:
    if not enabled:
        return "disabled"
    if not valid_rows:
        return "standby_auto_sync"
    sources = {str(t.get("source_actor") or "") for t in valid_rows}
    if sources & {PRIMARY_ACTOR, TOPUP_ACTOR}:
        return "apify_tiktok_trending"
    if sources & {OPENVERSE_SOURCE, CURATED_CC0_SOURCE}:
        return "backup_commercial_cc0"
    if CURATED_SECOND_CDN_SOURCE in sources:
        return "backup_multi_cdn"
    if EMERGENCY_SYNTH_SOURCE in sources:
        return "emergency_synth"
    return "backup_commercial_cc0"


def query_pool_status(
    *,
    mood: str | None = None,
    tenant_id: str = "",
    listing_key: str = "",
    artwork_sha256: str = "",
    garment_code: str = "C1717",
    limit: int = 25,
    settings: Any = None,
    env: dict[str, str] | None = None,
    now_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Read-only snapshot of the 5-tier Commercial Music pool for CAM MCP."""
    cfg = resolve_music_config(settings=settings, env=env)
    now = int(now_fn())
    try:
        pool_dir = resolve_pool_dir(settings=settings, env=env, create=False)
        manifest = read_pool_manifest(pool_dir)
        tracks_dir = pool_dir.joinpath("tracks")
        valid_rows = [
            t for t in manifest["tracks"]
            if _TRACK_FILENAME_RE.fullmatch(str(t.get("filename") or ""))
            and tracks_dir.joinpath(str(t["filename"])).is_file()
        ]
    except MusicSyncError:
        manifest = {"synced_at": 0, "countries": ["US"], "last_failure_at": 0, "last_failure_code": "pool_unavailable"}
        valid_rows = []

    sources_present = sorted({str(t.get("source_actor") or PRIMARY_ACTOR) for t in valid_rows})
    is_emergency = bool(valid_rows) and set(sources_present) <= {EMERGENCY_SYNTH_SOURCE}
    effective_ttl = EMERGENCY_CACHE_TTL_SECONDS if is_emergency else cfg.cache_ttl_seconds
    synced_at = int(manifest.get("synced_at") or 0)
    age = max(0, now - synced_at) if synced_at else None
    if not cfg.enabled:
        status = "disabled"
    elif not valid_rows:
        status = "empty"
    elif age is not None and age >= effective_ttl:
        status = "stale"
    else:
        status = "ready"

    raw_mood = str(mood or "").strip().lower()
    filter_bucket = None if raw_mood in ("", "all") else mood_to_bucket(raw_mood)
    filtered = [
        public_track_summary(t)
        for t in valid_rows
        if filter_bucket is None or str(t.get("mood_bucket") or "warm") == filter_bucket
    ]

    preview = None
    if listing_key and valid_rows:
        target_bkt = filter_bucket or "warm"
        bkt_rows = [t for t in valid_rows if str(t.get("mood_bucket") or "warm") == target_bkt] or valid_rows
        sku = str(garment_code or "C1717").strip().upper()
        seed = f"{tenant_id}:{listing_key}:{artwork_sha256}:{sku}".encode("utf-8")
        chosen = bkt_rows[int(sha256(seed).hexdigest()[:12], 16) % len(bkt_rows)]
        preview = {
            "listing_key": listing_key,
            "garment_code": sku,
            "requested_mood": raw_mood or "warm",
            "resolved_mood_bucket": target_bkt,
            "selected_track": public_track_summary(chosen),
        }

    return {
        "schema": POOL_SCHEMA_VERSION,
        "enabled": cfg.enabled,
        "token_configured": bool(cfg.apify_token),
        "active_tier": _resolve_active_tier(valid_rows, enabled=cfg.enabled),
        "sources_present": sources_present,
        "backup_tiers": [
            PRIMARY_ACTOR,
            TOPUP_ACTOR,
            OPENVERSE_SOURCE,
            CURATED_CC0_SOURCE,
            CURATED_SECOND_CDN_SOURCE,
            "stale_cache_preserve",
            EMERGENCY_SYNTH_SOURCE,
        ],
        "mcp_server": "https://mcp.apify.com",
        "actors": [PRIMARY_ACTOR, TOPUP_ACTOR],
        "pool_status": status,
        "countries": manifest.get("countries", ["US"]),
        "cache_ttl_seconds": effective_ttl,
        "last_synced_at": datetime.fromtimestamp(synced_at, tz=timezone.utc).isoformat() if synced_at else None,
        "expires_at": (
            datetime.fromtimestamp(synced_at + effective_ttl, tz=timezone.utc).isoformat()
            if synced_at
            else None
        ),
        "age_seconds": age,
        "last_failure_code": manifest.get("last_failure_code"),
        "total_tracks": len(valid_rows),
        "counts_by_mood_bucket": _counts_by_bucket(valid_rows),
        "filter_mood_bucket": filter_bucket,
        "selected_preview": preview,
        "tracks": filtered[: max(1, min(50, int(limit)))],
        "sync_action": {
            "tool": "cam_etsy_spy_action",
            "action": "sync_tiktok_trending_music",
        },
    }
