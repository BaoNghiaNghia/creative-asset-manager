"""Compact Vietnamese operator messages without incident UUIDs."""
import re

LANES=("image","video")


def lane_for(incident_id):
    return "image" if incident_id.startswith("image-") else "video"


def worker_name(w):
    return {"muse-01":"Video 1","muse-02":"Video 2","muse-image-01":"Image 1",
            "muse-image-02":"Image 2","legacy":"Video"}.get(w,w)


def short(incident_id,entry):
    message=str(entry.get("message",""))
    if entry.get("telegram"):
        value=str(entry["telegram"])
        return re.sub(r"muse-(?:image-)?0[12]|\blegacy\b",lambda m:worker_name(m[0]),value)[:180]
    minutes=re.search(r"(\d+) min",message)
    elapsed=f"{minutes[1]} phút" if minutes else "quá lâu"
    listing=re.search(r"listing (\d{5,20})",message)
    sp=f" | SP {listing[1]}" if listing else ""
    if incident_id=="image-extract:queue":
        count=re.match(r"\d+",message)
        return f"Nguồn design: {count[0] if count else 'nhiều'} job đang chờ."
    if incident_id.startswith("image-extract:"):
        return f"Extension{sp}: kẹt {elapsed}."
    if incident_id=="image-muse:source-starved":
        return "Hết job đủ điều kiện; kiểm tra Native Master."
    if incident_id=="image-muse:ready-queue":
        return "Có job ảnh đang chờ nhưng chưa được nhận."
    if incident_id.startswith("image-muse:"):
        worker=worker_name(message.split(" ",1)[0])
        coverage=re.search(r"\((\d+/13) verified\)",message)
        return f"{worker}{sp}: kẹt {elapsed}"+(f" ({coverage[1]} ảnh)." if coverage else ".")
    if incident_id.startswith("image-qa:"):
        worker=worker_name(incident_id.split(":",1)[1])
        count=re.search(r"(\d+) recent zero-receipt",message)
        return f"{worker}: {count[1] if count else 'nhiều'} job lỗi, 0 ảnh."
    if incident_id=="image-monitor:read-failed":
        return "Không đọc được trạng thái ảnh."
    if incident_id.startswith("video-progress:"):
        return {
            "video-progress:ready-queue-polling-without-video-progress":"Có job chờ nhưng Video chưa tiến triển.",
            "video-progress:ready-queue-claim-rejections":"Video không nhận được job (claim lỗi).",
            "video-progress:ready-queue-discovery-mismatch":"Có job Video nhưng runner không thấy.",
            "video-progress:ready-queue-no-observed-discovery":"Có job Video nhưng runner chưa tìm job.",
        }.get(incident_id,"Hàng đợi Video không tiến triển.")
    if incident_id in ("queue-recovery","queue-recovery-disabled"):
        return "CAM: cơ chế phục hồi queue Video không hoạt động."
    if incident_id=="renderer-circuit":
        return "Video tạm dừng do lỗi renderer."
    if incident_id.endswith(":signal"):
        return worker_name(incident_id.split(":",1)[0])+": mất kết nối."
    if incident_id.endswith(":heartbeat"):
        name = worker_name(incident_id.split(":",1)[0])
        if "only reads configuration" in message:
            return name+": chỉ đọc config, chưa xác nhận heartbeat."
        if "calls CAM but independent" in message:
            return name+": có kết nối CAM, thiếu heartbeat riêng."
        return name+": chưa xác nhận heartbeat."
    if incident_id.endswith(":expired") or incident_id.endswith(":missing-expiry"):
        count=re.match(r"\d+",message)
        return f"Video: {count[0] if count else 'có'} lease lỗi."
    return message[:160] or "Cần kiểm tra CAM."


def render(lane,active,resolved):
    title="MUSE IMAGE" if lane=="image" else "MUSE VIDEO"
    if not active:
        return f"✅ {title}\nĐã phục hồi ({len(resolved)} sự cố)."
    severe=any(a.get("severity")=="error" for a in active.values())
    lines=[("🚨 " if severe else "⚠️ ")+title]
    for key,item in sorted(active.items())[:8]:
        lines.append("• "+short(key,item))
    if len(active)>8:
        lines.append(f"• Còn {len(active)-8} sự cố khác.")
    if resolved:
        lines.append(f"Đã xử lý: {len(resolved)} sự cố.")
    return "\n".join(lines)