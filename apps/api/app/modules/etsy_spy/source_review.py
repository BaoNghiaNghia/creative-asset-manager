"""Source-bound watermark HOLD receipt policy (no IO or database access)."""
from __future__ import annotations

import re
from typing import Any

REASON = "watermark_protected_source"
HOLD_ERROR = "Source review hold: an authorized replacement source is required"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_JOB_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def parse_source_review(data: dict) -> tuple[str, str, dict]:
    """Validate a bounded worker report; never accept client status or authority."""
    job_id, listing_key, browser_job = (
        data.get("job_id"), data.get("listing_key"), data.get("browser_job_id")
    )
    if (
        not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id)
        or not isinstance(listing_key, str) or not re.fullmatch(r"[0-9]{5,20}", listing_key)
        or not isinstance(browser_job, str) or not re.fullmatch(r"or-[0-9a-f]{40}", browser_job)
        or not all(_sha(data.get(key)) for key in ("source_sha256", "target_source_sha256", "prompt_sha256"))
        or data.get("reason") != REASON
        or any(data.get(key) is not True for key in (
            "original_send_preserved", "no_retry", "requires_authorized_source"
        ))
    ):
        raise ValueError("Invalid source review receipt")
    return job_id, listing_key, {
        "schema": "cam-source-review-v1", "status": "hold", "reason": REASON,
        "source_sha256": data["source_sha256"],
        "target_source_sha256": data["target_source_sha256"],
        "browser_job_id": browser_job, "prompt_sha256": data["prompt_sha256"],
        "original_send_preserved": True, "no_retry": True,
        "requires_authorized_source": True, "reported_by": "chatgpt_assisted",
    }


def watermark_source_hold(payload: Any) -> bool:
    """One read/write predicate: a HOLD applies only to the original source hash."""
    if not isinstance(payload, dict):
        return False
    original, review = payload.get("result"), payload.get("source_review")
    return (
        isinstance(original, dict) and isinstance(review, dict)
        and _sha(original.get("source_sha256"))
        and review.get("reason") == REASON
        and review.get("source_sha256") == original.get("source_sha256")
    )


def prepare_source_review_payload(payload: dict, evidence: dict, reported_at: str) -> dict | None:
    """Append once, preserve the original receipt and prior artifacts, or replay."""
    original = payload.get("result")
    if (
        not isinstance(original, dict)
        or original.get("status") != "needs_ai"
        or original.get("engine") != "ai_review"
        or original.get("source_sha256") != evidence["source_sha256"]
    ):
        raise ValueError("Source review does not match original extraction")
    previous = payload.get("source_review")
    if previous is not None:
        if not isinstance(previous, dict) or any(previous.get(k) != v for k, v in evidence.items()):
            raise ValueError("Source review receipt is immutable")
        return None
    return {**payload, "source_review": {**evidence, "reported_at": reported_at}}
