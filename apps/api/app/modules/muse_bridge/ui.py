"""Tenant-scoped Etsy Spy Video UGC projection from existing CamMuseJob rows."""
from __future__ import annotations


def video_ugc_views(db, tenant, jobs):
    """Check unresolved sources in one batch for both table and detail."""
    from . import latest_artwork, source_auto_approval
    result = {j.listing_key: video_ugc_view(j) for j in jobs}
    if source_auto_approval.enabled(tenant):
        waiting = [k for k, view in result.items() if view["status"] == "qa_hold"]
        selected = latest_artwork.load(db, tenant, waiting) if waiting else {}
        for key in waiting:
            source = selected.get(key)
            if (not source or source.state != "saved" or not source.source_url
                    or source.digest != result[key]["artworkSha256"]):
                result[key]["status"] = "missing_source"
    return result


def video_ugc_view(job) -> dict:
    """Never expose Muse tokens, Drive internal IDs or unverified receipt URLs."""
    if job is None:
        return {"status": "not_queued", "count": 0, "videos": []}
    r = job.output_receipts if isinstance(job.output_receipts, dict) else {}
    uploads = r.get("drive_uploads")
    checked = (uploads if isinstance(uploads, dict) else {})
    videos = []
    review = r.get("independentVideoReviewV33")
    review = review if isinstance(review, dict) else {}
    for ratio, slug in (("9:16", "vertical"), ("16:9", "horizontal")):
        item = checked.get(ratio)
        if (not isinstance(item, dict)
                or item.get("storageVerified") is not True
                or item.get("storage_provider") != "google_drive_managed"
                or not item.get("drive_file_id")
                or not item.get("drive_folder_id")):
            continue
        qa = "pending_review"
        if (review.get("artworkSha256") == job.artwork_sha256
                and isinstance(item.get("sha256"), str)
                and (review.get("reviewedVideoSha256ByAspect") or {}).get(ratio) == item["sha256"]
                and review.get("verdict") in ("pass", "hold")):
            qa = review["verdict"]
        videos.append({
            "aspectRatio": ratio,
            "sha256": item.get("sha256"),
            "url": f"/api/v1/etsy-spy/video-ugc/{job.listing_key}/{slug}",
            "posterUrl": f"/api/v1/etsy-spy/video-ugc/{job.listing_key}/{slug}/poster/640",
            "thumbnailUrl": f"/api/v1/etsy-spy/video-ugc/{job.listing_key}/{slug}/poster/320",
            "width": item.get("width"),
            "height": item.get("height"),
            "durationSeconds": item.get("durationSeconds"),
            "qaStatus": qa,
            "storageVerified": True,
            "creativePolicy": item.get("creativePolicy"),
        })
    if videos:
        state = "saved" if len(videos) == 2 else "partial"
    elif job.status == "qa_hold":
        # A missing master or rejected source is not awaiting a new review.
        from . import source_auto_approval
        verdict = r.get("visual_qa")
        unavailable = (not job.artwork_sha256 or not getattr(job, "product_image_url", None)
                       or (isinstance(verdict, dict) and verdict.get("verdict") == "fail"
                           and not r.get("sourceQaScopeRecheck")))
        state = ("missing_source" if unavailable and source_auto_approval.enabled(
            getattr(job, "tenant_id", None)) else "qa_hold")
    elif job.status == "missing_source":
        state = "missing_source"
    elif job.status == "claimed":
        state = "rendering"
    elif job.status == "pending":
        state = "queued"
    elif job.status == "submitted":
        state = "receipt_only"
    else:
        state = job.status
    return {
        "status": state, "count": len(videos),
        "videos": videos,
        "contentQa": (("hold" if any(v["qaStatus"] == "hold" for v in videos)
                       else "pass" if all(v["qaStatus"] == "pass" for v in videos)
                       else "pending_review") if videos else None),
        "camLinked": bool(len(videos) == 2 and r.get("camLinked")),
        "missingAspectRatios": [ratio for ratio in ("9:16", "16:9")
                                if ratio not in {v["aspectRatio"] for v in videos}],
        "artworkSha256": job.artwork_sha256,
        "regeneratingAspectRatios": [ratio for ratio in (r.get("videoRegeneration") or {}).get("requiredVideoAspectRatios", [])
                                     if ratio not in {v["aspectRatio"] for v in videos}],
    }
