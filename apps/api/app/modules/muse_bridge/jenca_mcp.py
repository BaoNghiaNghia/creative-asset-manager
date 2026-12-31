"""Jenca Studio Streamable HTTP. No SDK, ambient proxy, retries or redirects."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
from urllib.parse import urljoin, urlsplit

from .native_mp4 import MAX_VIDEO_BYTES
from .jenca_story import ASPECT, DURATION, RESOLUTION

HOST = "studio-worker.jenca.dev"
BASE = "https://" + HOST
MAX_REFERENCE = 8 * 1024 * 1024
MAX_PROMPT_CHARS = 8000
CONTENT_CHECK_PATH = "/v1/check-content"
CONTENT_MIMES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
VERSIONS = ("2025-06-18", "2025-03-26", "2025-11-25")
TOOLS = ("quote_standard_media", "create_video_job", "get_job", "get_wallet")
EXT_TOOLS = ("quote_extended_job", "create_extended_job")
VEO_LITE_8S = "model-4b61eb44-9c99-4e6a-bba2-c2eff81be7e6"
VEO_LITE_8S_CAP = 621
VEO_LITE_8S_INPUT = dict(duration="8", resolution=RESOLUTION, aspect_ratio=ASPECT)
# Muse Server 2 exposes native 720p as the default, not a resolution field.
MUSE_2_8S = "model-dd462a63-1dcb-466f-a3a0-a82a214db2ac"
MUSE_2_8S_CAP = 279
MUSE_2_8S_INPUT = dict(mode="i2v", duration="8", aspect_ratio=ASPECT, audio="none", upscale4k="goc")
GROK_15_FULL = "model-8dd23ffc-a210-4392-b275-e771fa8a7d14"
GROK_15_FULL_CAP = 688
GROK_15_FULL_INPUT = dict(mode="i2v", seconds="8", resolution=RESOLUTION, aspect_ratio=ASPECT)
SERVER2 = "model-97c585a6-0649-4998-b932-71e39d40f831"
SERVER2_CAP = 688
SERVER2_INPUT = dict(mode="i2v", seconds=DURATION.removesuffix("s"), resolution=RESOLUTION, aspect_ratio=ASPECT)
EXTENDED_SPECS = {
    MUSE_2_8S: (MUSE_2_8S_CAP, MUSE_2_8S_INPUT),
    VEO_LITE_8S: (VEO_LITE_8S_CAP, VEO_LITE_8S_INPUT),
    GROK_15_FULL: (GROK_15_FULL_CAP, GROK_15_FULL_INPUT),
    SERVER2: (SERVER2_CAP, SERVER2_INPUT),
}
EXTENDED_MODELS = tuple(EXTENDED_SPECS)


class Unavailable(Exception):
    """Pre-submit failure. After create starts treat as uncertain."""


class Rejected(Exception):
    """Only responses known to reject before accepting work."""

    def __init__(self, delay=60, status=None):
        super().__init__()
        self.status = status
        self.delay = min(86400, max(1, delay)) if type(delay) is int else 60


class PreflightHold(Rejected):
    """No accepted render. Unknown outcomes must never produce this signal."""

    def __init__(self, reason, *, cost=None, delay=60, status=None, phase=None):
        super().__init__(delay, status)
        self.phase = phase
        self.reason = reason
        self.cost = cost

    @classmethod
    def provider(cls, error):
        reason = {401: "authentication_failed", 402: "waiting_for_credit",
                  429: "provider_rate_limit"}.get(error.status, "provider_wait")
        return cls(reason, delay=error.delay, status=error.status)


class Refusal(Exception):
    """An unclassified tool error is not permission to switch providers."""


class FailedJob(Refusal):
    """The requested job ID and model have a final failure without output."""


    def __init__(self, kind="unknown"):
        super().__init__()
        self.kind = kind


def _clean_content_source(value):
    if not isinstance(value, str):
        return "unknown"
    token = re.sub(r"[^a-z0-9_-]+", "_", value.strip().lower()).strip("_")[:32]
    if token in ("prompt", "text"):
        return "prompt"
    if token in ("image", "file", "reference", "reference_image", "media"):
        return "image"
    if token == "both":
        return "both"
    return "unknown"


def _clean_content_category(value):
    if not isinstance(value, str):
        return "policy"
    token = re.sub(r"[^a-z0-9_-]+", "_", value.strip().lower()).strip("_")[:48]
    return token or "policy"


class ContentRejected(Refusal):
    """Free /v1/check-content verdict allowed=false. Never upload, spend or switch providers."""

    def __init__(self, source="unknown", category="policy"):
        self.source = _clean_content_source(source)
        self.category = _clean_content_category(category)
        super().__init__(f"{self.source}:{self.category}")


REFUNDED_ERRORS = (
    "Máy chủ AI gặp lỗi khi tạo, tiền đã được hoàn lại vào ví, bạn có thể tạo lại ngay.",
    "Nội dung yêu cầu vi phạm chính sách của Grok nên không thể tạo video. Số dư đã được hoàn lại. Vui lòng chỉnh sửa prompt hoặc ảnh rồi thử lại.",
    "Nội dung yêu cầu vi phạm chính sách của Veo nên không thể tạo video. Số dư đã được hoàn lại. Vui lòng chỉnh sửa prompt hoặc ảnh rồi thử lại.",
    "Nội dung yêu cầu vi phạm chính sách nên không thể tạo video. Số dư đã được hoàn lại. Vui lòng chỉnh sửa prompt hoặc ảnh rồi thử lại.",
)


def confirmed_refund(job):
    # Only Jenca's explicit final, refunded server errors. Never infer from HTTP status.
    return (job.get("status") == "failed" and job.get("outputs") in (None, [])
            and job.get("error") in REFUNDED_ERRORS)


def failure_kind(job):
    if confirmed_refund(job):
        return "refunded"
    # Never persist provider text, prompts, URLs or other untrusted response data.
    fields = ("error", "error_code", "error_message", "errorMessage", "failure_reason",
              "failureReason", "message", "reason", "fail_reason", "failReason")
    message = " ".join(str(job.get(key) or "")[:512] for key in fields).lower().replace("_", " ")
    for kind, cues in (
        ("content", ("moderation", "unsafe", "policy", "sensitive", "restricted", "nsfw", "safety", "filtered")),
        ("credit", ("insufficient credit", "not enough credit", "insufficient balance", "insufficient funds")),
        ("rate", ("rate limit", "too many", "429", "quota")),
        ("capacity", ("busy", "capacity", "overload", "unavailable", "no available", "try again", "503")),
        ("timeout", ("timeout", "timed out", "deadline")),
        ("reference", ("reference image", "input image", "invalid image", "image url", "upload", "download image")),
        ("settings", ("invalid input", "parameter", "aspect ratio", "duration", "resolution", "prompt length")),
        ("upstream", ("upstream", "provider", "internal", "service error", "gateway", "server error")),
        ("render", ("failed", "generation", "processing", "unable to generate")),
    ):
        if any(cue in message for cue in cues):
            return kind
    return "unknown"


def media_path(url):
    if not isinstance(url, str) or not url or len(url) > 8192 or not url.isascii():
        raise Refusal()
    if any(ord(ch) <= 32 or ord(ch) == 127 or ch in "\\#" for ch in url):
        raise Refusal()
    parsed = urlsplit(urljoin(BASE, url))
    if (parsed.scheme != "https" or parsed.netloc != HOST
            or not parsed.path.startswith("/media/") or "%" in parsed.path
            or any(part in (".", "..") for part in parsed.path.split("/"))):
        raise Refusal()
    return parsed.path + ("?" + parsed.query if parsed.query else "")


class _PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # The DNS result is also the connection destination. Keep normal TLS + SNI.
        rows = socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
        if not rows or any(not ipaddress.ip_address(r[4][0]).is_global
                           or ipaddress.ip_address(r[4][0]).is_multicast for r in rows):
            raise Refusal()
        family, kind, proto, _, addr = rows[0]
        with socket.socket(family, kind, proto) as raw:
            raw.settimeout(self.timeout)
            raw.connect(addr)
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)


def request(method, path, headers, body, limit, *, timeout=15):
    conn = _PinnedHTTPS(HOST, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        if response.status in (401, 402, 429):
            delay = response.getheader("Retry-After") or ""
            raise Rejected(int(delay) if re.fullmatch("[0-9]{1,8}", delay) else 60, response.status)
        if response.status not in (200, 201, 202, 204):
            raise Unavailable()
        if response.length is not None and response.length > limit:
            raise Refusal()
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise Refusal()
        return {k.lower(): v for k, v in response.getheaders()}, raw
    except TimeoutError:
        raise Unavailable("timeout") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise Unavailable() from None
    finally:
        conn.close()


def _reply(headers, raw, ident):
    data = raw.decode("utf-8")
    if "text/event-stream" in headers.get("content-type", ""):
        records = ("\n".join(line[5:].lstrip() for line in part.splitlines()
                              if line.startswith("data:"))
                   for part in data.replace("\r\n", "\n").split("\n\n"))
    else:
        records = (data,)
    for record in records:
        if not record:
            continue
        item = json.loads(record)
        if item.get("jsonrpc") != "2.0" or item.get("id") != ident:
            continue
        if "error" in item or not isinstance(item.get("result"), dict):
            raise Refusal()
        return item["result"]
    raise Unavailable()


def _amount(result):
    for key in ("cost", "costCredits", "cost_credits", "credits", "sell_price"):
        amount = result.get(key)
        if type(amount) is int and amount > 0:
            return amount
    raise Refusal()


def catalog_price(transport, model, ratio):
    if ratio != ASPECT:
        raise Refusal()
    # Fixed-price standard models use the catalog. The standard estimate
    # tool is only available for compatible models with live pricing.
    _, raw = transport("GET", "/v1/models", {}, None, 12 * 1024 * 1024)
    catalog = json.loads(raw)
    matches = [m for m in catalog["models"] if m.get("id") == model]
    if len(matches) != 1:
        raise Unavailable()
    selected = matches[0]
    caps = selected["caps"]
    if (not selected["is_active"] or selected["is_maintenance"]
            or selected["type"] != "video" or "i2v" not in caps["modes"]
            or ratio not in caps["aspectRatios"] or caps.get("maxRefs", 0) < 1
            or DURATION not in caps["durations"] or RESOLUTION not in caps["resolutions"]):
        raise Unavailable()
    if caps.get("livePricing"):
        return None
    rows = [p for p in catalog["pricing"]
            if (p.get("model"), p.get("input_mode"), p.get("duration"),
                p.get("resolution"), p.get("price_unit"), p.get("service_type"))
            == (model, "i2v", DURATION, RESOLUTION, "per_video", "video")]
    if len(rows) != 1:
        raise Refusal()
    return _amount({"sell_price": rows[0]["sell_price"]})


def extended_catalog_price(transport, model, *, duration="8s", resolution=RESOLUTION, ratio=ASPECT):
    if ratio != ASPECT:
        raise Refusal()
    _, raw = transport("GET", "/v1/models", {}, None, 12 * 1024 * 1024)
    catalog = json.loads(raw)
    matches = [m for m in catalog["models"] if m.get("id") == model]
    if len(matches) != 1:
        raise Unavailable()
    selected = matches[0]
    caps = selected["caps"]
    if (not selected["is_active"] or selected["is_maintenance"]
            or selected["type"] != "video" or "i2v" not in caps["modes"]
            or ratio not in caps["aspectRatios"] or caps.get("maxRefs", 0) < 1
            or (caps.get("durations") and duration not in caps["durations"])
            or (caps.get("resolutions") and resolution not in caps["resolutions"])):
        raise Unavailable()
    rows = [
        p for p in catalog["pricing"]
        if p.get("model") == model
        and p.get("service_type") == "video"
        and p.get("duration") in (duration, None)
        and p.get("resolution") in (resolution, None)
    ]
    if len(rows) != 1:
        raise Refusal()
    return _amount({"sell_price": rows[0]["sell_price"]})


class Jenca:
    def __init__(self, key, transport=request):
        self._auth = {"Authorization": "Bearer " + key}
        self._http = transport
        self._headers = {**self._auth, "Content-Type": "application/json",
                         "Accept": "application/json, text/event-stream"}
        self._id = 0
        self.schemas = {}

    def rpc(self, method, params):
        self._id += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            msg["id"] = self._id
        # Extended jobs validate uploaded media synchronously. Allow the reply
        # to finish, especially after a paid POST. Never replay that POST.
        extended = method == "tools/call" and params.get("name") in EXT_TOOLS
        options = {"timeout": 60} if extended and self._http is request else {}
        headers, raw = self._http("POST", "/mcp", self._headers,
                                  json.dumps(msg).encode(), 2 * 1024 * 1024, **options)
        if "id" not in msg:
            return None
        result = _reply(headers, raw, self._id)
        if method == "initialize":
            version = result["protocolVersion"]
            if version not in VERSIONS:
                raise Unavailable()
            self._headers["MCP-Protocol-Version"] = version
            session = headers.get("mcp-session-id")
            if session:
                if not re.fullmatch(r"[!-~]{1,256}", session):
                    raise Refusal()
                self._headers["Mcp-Session-Id"] = session
        return result

    def connect(self):
        self.rpc("initialize", {"protocolVersion": VERSIONS[0], "capabilities": {},
                                "clientInfo": {"name": "cam-video", "version": "1.0"}})
        self.rpc("notifications/initialized", {})
        params = {}
        for _ in range(5):
            page = self.rpc("tools/list", params)
            for tool in page["tools"]:
                if tool["name"] in TOOLS + EXT_TOOLS:
                    self.schemas[tool["name"]] = tool["inputSchema"]
            if not page.get("nextCursor"):
                break
            params = {"cursor": page["nextCursor"]}
        if not set(TOOLS).issubset(self.schemas):
            raise Unavailable()
        self.lookup_args("1")  # Verify polling is possible before a paid call.

    def args(self, name, values):
        schema = self.schemas[name]
        fields = schema["properties"]
        if any(k not in values for k in schema.get("required", [])):
            raise Refusal()
        return {k: v for k, v in values.items() if k in fields}

    def call(self, name, args):
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        result = r.get("structuredContent")
        if result is None:
            blocks = [b["text"] for b in r["content"] if b.get("type") == "text"]
            if len(blocks) != 1:
                raise Refusal()
            result = json.loads(blocks[0])
        if not isinstance(result, dict):
            raise Refusal()
        if "status" in result and type(result["status"]) is int:
            status = result["status"]
            if status in (401, 402, 429):
                data = result.get("data")
                identifiers = ("id", "job", "jobId", "job_id", "taskId", "task_id", "outputs")
                if (any(k in result for k in identifiers)
                        or (data is not None and not isinstance(data, dict))
                        or isinstance(data, dict) and any(k in data for k in identifiers)):
                    raise Refusal()
                raise Rejected(result.get("retryAfterSeconds", 60), status)
            if not 200 <= status < 300 or result.get("error"):
                raise Refusal()
            result = result.get("data")
        if (r.get("isError") or not isinstance(result, dict)
                or result.get("error") or result.get("ok") is False):
            raise Refusal()
        return result

    def balance(self):
        data = self.call("get_wallet", self.args("get_wallet", {}))
        value = data.get("wallet", data).get("available")
        if type(value) is not int or value < 0:
            raise Refusal()
        return value

    def quote(self, model, ratio):
        params = dict(model=model, mode="i2v", duration=DURATION, resolution=RESOLUTION,
                      aspectRatio=ratio)
        price = catalog_price(self._http, model, ratio)
        if price is not None:
            return params, price
        args = self.args(TOOLS[0], {**params, "type": "video", "kind": "video",
                                     "mediaType": "video", "referenceImageCount": 1})
        if not {"model", "mode", "duration", "resolution"} <= args.keys():
            raise Refusal()
        quote = self.call(TOOLS[0], args)
        return params, _amount(quote.get("quote", quote))

    def funded_quote(self, model, ratio, cap):
        if ratio != ASPECT or (cap is not None and (type(cap) is not int or cap <= 0)):
            raise Refusal()
        try:
            self.connect()
            if model in EXTENDED_SPECS:
                # A real quote requires the reviewed image. First check the fixed
                # ceiling and both schemas without uploading any product data.
                ext_cap, _ = EXTENDED_SPECS[model]
                for name, keys in zip(EXT_TOOLS, (("model", "inputs"), ("model", "inputs", "expectedCost"))):
                    if name not in self.schemas or set(self.args(name, dict.fromkeys(keys))) != set(keys):
                        raise PreflightHold("provider_wait")
                params, cost = {"model": model}, ext_cap
            else:
                params, cost = self.quote(model, ratio)
            if type(cost) is not int or cost <= 0:
                raise Refusal()
            if cap is not None and cost > cap:
                raise PreflightHold("price_above_cap", cost=cost)
            if self.balance() < cost:
                raise PreflightHold("waiting_for_credit", cost=cost)
        except PreflightHold:
            raise
        except Rejected as exc:
            raise PreflightHold.provider(exc) from None
        return params, cost

    def check_content(self, *, prompt=None, image=None, mime="image/png", raise_on_reject=True):
        if prompt is None and image is None:
            raise Refusal()
        parts = []
        boundary = secrets.token_hex(24)
        if prompt is not None:
            if (not isinstance(prompt, str) or not prompt.strip()
                    or len(prompt) > MAX_PROMPT_CHARS):
                raise Refusal()
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="prompt"\r\n\r\n'.encode()
                + prompt.encode("utf-8")
                + b"\r\n"
            )
        if image is not None:
            if (not isinstance(image, (bytes, bytearray))
                    or not 0 < len(image) <= MAX_REFERENCE
                    or mime not in CONTENT_MIMES):
                raise Refusal()
            ext = CONTENT_MIMES[mime]
            parts.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="image"; '
                    f'filename="reference.{ext}"\r\nContent-Type: {mime}\r\n\r\n'
                ).encode()
                + bytes(image)
                + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        options = {"timeout": 30} if self._http is request else {}
        _, raw = self._http(
            "POST",
            CONTENT_CHECK_PATH,
            {
                **self._auth,
                "Content-Type": "multipart/form-data; boundary=" + boundary,
                "Accept": "application/json",
            },
            body,
            65536,
            **options,
        )
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise Refusal() from None
        if not isinstance(parsed, dict):
            raise Refusal()
        verdict = (
            parsed["data"]
            if isinstance(parsed.get("data"), dict) and "allowed" in parsed["data"]
            else parsed
        )
        allowed = verdict.get("allowed")
        if type(allowed) is not bool:
            raise Refusal()
        if allowed:
            return {"allowed": True, "source": None, "category": None}
        source = _clean_content_source(verdict.get("source"))
        category = _clean_content_category(verdict.get("category"))
        if raise_on_reject:
            raise ContentRejected(source=source, category=category)
        return {"allowed": False, "source": source, "category": category}

    def preflight_content(self, *, prompt=None, image=None, mime="image/png"):
        try:
            return self.check_content(prompt=prompt, image=image, mime=mime, raise_on_reject=True)
        except ContentRejected:
            raise
        except PreflightHold:
            raise
        except Rejected as exc:
            raise PreflightHold.provider(exc) from None
        except (Unavailable, Refusal) as exc:
            kind = "refused" if isinstance(exc, Refusal) else "unavailable"
            if exc.args == ("timeout",):
                kind = "timeout"
            raise PreflightHold("provider_wait", phase="content_check_" + kind) from None

    def prepare(self, model, ratio, cap, image, mime, prompt):
        if cap is None:
            raise Refusal()
        params, cost = self.funded_quote(model, ratio, cap)
        if not 0 < len(image) <= MAX_REFERENCE or mime not in ("image/png", "image/jpeg"):
            raise Refusal()
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
            raise Refusal()
        # Reject incompatible tool schemas before any customer image leaves CAM.
        if model not in EXTENDED_SPECS:
            values = {**params, "prompt": prompt, "referenceImages": []}
            args = self.args(TOOLS[1], values)
            if not values.keys() <= args.keys():
                raise Refusal()
        # Free, no-strike policy check of both prompt and opening frame before upload or billing.
        self.preflight_content(prompt=prompt, image=image, mime=mime)
        boundary = secrets.token_hex(24)
        ext = "png" if mime == "image/png" else "jpg"
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                  f'filename="reference.{ext}"\r\nContent-Type: {mime}\r\n\r\n').encode()
        body = prefix + image + f"\r\n--{boundary}--\r\n".encode()
        try:
            _, raw = self._http("POST", "/v1/media/upload",
                                {**self._auth, "Content-Type": "multipart/form-data; boundary=" + boundary},
                                body, 65536)
        except Rejected as exc:
            raise PreflightHold.provider(exc) from None
        ref = BASE + media_path(json.loads(raw)["url"])
        if model in EXTENDED_SPECS:
            ext_cap, ext_input = EXTENDED_SPECS[model]
            args = dict(model=model, inputs=dict(ext_input, prompt=prompt, image_url=ref))
            phase = "extended_quote"
            try:
                quote = self.call(EXT_TOOLS[0], args)
                phase = "quote_format"
                cost = quote.get("cost")
                charge = quote.get("charge")
                if type(cost) is not int or type(charge) is not int or not 0 < charge <= cost:
                    raise Refusal()
                if cost > min(cap, ext_cap):
                    raise PreflightHold("price_above_cap", cost=cost)
                phase = "credit_recheck"
                if self.balance() < cost:
                    raise PreflightHold("waiting_for_credit", cost=cost)
            except PreflightHold:
                raise
            except Rejected as exc:
                raise PreflightHold.provider(exc) from None
            except (Unavailable, Refusal) as exc:
                kind = "refused" if isinstance(exc, Refusal) else "unavailable"
                if exc.args == ("timeout",):
                    kind = "timeout"
                raise PreflightHold("provider_wait", phase=phase + "_" + kind) from None
            return dict(args, expectedCost=cost), cost
        args["referenceImages"] = [ref]
        return args, cost

    def create(self, args):
        if args.get("model") in EXTENDED_SPECS:
            ext_cap, ext_input = EXTENDED_SPECS[args["model"]]
            inputs, price = args.get("inputs"), args.get("expectedCost")
            if (set(args) != {"model", "inputs", "expectedCost"} or type(price) is not int
                    or not 0 < price <= ext_cap or not isinstance(inputs, dict)
                    or set(inputs) != set(ext_input) | {"prompt", "image_url"}
                    or any(inputs[k] != val for k, val in ext_input.items())
                    or not isinstance(inputs["prompt"], str) or not inputs["prompt"].strip()
                    or inputs["image_url"] != BASE + media_path(inputs["image_url"])):
                raise Refusal()
            result = self.call(EXT_TOOLS[1], args)
        else:
            if (args.get("aspectRatio"), args.get("duration"), args.get("resolution")) != (
                    ASPECT, DURATION, RESOLUTION):
                raise Refusal()
            result = self.call(TOOLS[1], args)
        job = result.get("job", result)
        value = job.get("jobId", job.get("id"))
        if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
            raise Refusal()
        return str(value)

    def lookup_args(self, job_id):
        fields = self.schemas[TOOLS[2]]["properties"]
        key = next((k for k in ("jobId", "id", "job_id") if k in fields), None)
        if not key:
            raise Refusal()
        return self.args(TOOLS[2], {key: str(job_id) if fields[key].get("type") == "string"
                                    else int(job_id)})

    def job_status(self, job_id, model):
        self.connect()
        result = self.call(TOOLS[2], self.lookup_args(job_id))
        job = result.get("job", result)
        if (str(job.get("id", job.get("jobId"))) != job_id
                or job.get("model") != model):
            raise Refusal()
        return job

    def poll(self, job_id, model):
        job = self.job_status(job_id, model)
        if job["status"] in ("running", "queued", "pending"):
            return None
        if job["status"] == "failed" and job.get("outputs") in (None, []):
            raise FailedJob(failure_kind(job))
        if job["status"] != "completed" or job.get("outputs_expired"):
            raise Refusal()
        outputs = job["outputs"]
        if not isinstance(outputs, list) or len(outputs) != 1:
            raise Refusal()
        path = media_path(outputs[0])
        # Signed relay downloads never receive the MCP or CAM credentials.
        return self._http("GET", path, {}, None, MAX_VIDEO_BYTES)[1]
