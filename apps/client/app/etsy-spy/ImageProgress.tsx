import { useEffect, useRef, useState } from "react";
import type { Listing } from "./api";
import { EtsyDeferredImage } from "./EtsyDeferredImage";
import "./ImageProgress.css";

type Preview = NonNullable<Listing["internalReview"]>[number];
const designPreview = (x: Preview) => x.kind === "opaque_design" || x.kind === "held_design";
const previewUrl = (x: Preview, size: "thumbnail" | "original") =>
  `/api/v1/etsy-spy/image-agents/internal-review/${encodeURIComponent(x.id)}/${size}`;
const title = (x: Preview) => x.kind === "opaque_design" ? "Design nền đục"
  : x.kind === "held_design" ? "Design cần đối chiếu với ảnh gốc" : x.kind === "picked_preview" ? "Ảnh listing chờ duyệt" : "Ảnh Picked ngoài bộ Muse";

const states: Record<string, string> = {
  processing: "Đã nhận job", awaiting_observation: "Đã nhận job", queued: "Đã nhận job",
  preparing: "Đang chuẩn bị", waiting_result: "Đang tạo ảnh",
  waiting_sync: "Chờ đồng bộ PNG",
  stopped: "Đã dừng", watermark_hold: "Giữ do watermark",
  partial_timeout: "Còn vị trí quá hạn", timeout_review: "Quá hạn · kiểm tra ảnh trả muộn",
  send_unconfirmed: "Chưa xác nhận gửi", observation_stale: "Chưa có cập nhật mới",
  lease_expired: "Hết hạn nhận việc", stalled: "Kết nối gián đoạn", offline: "Mất kết nối",
  paused: "Đang tạm dừng",
};

// A worker can finish without a PNG. Only the final observation (or a known
// terminal provider reason) establishes that this attempt has stopped.
export function stoppedDesignReason(item: Listing): string {
  const job = item.extraction;
  if (job?.status !== "needs_ai" || job.reason === "watermark_protected_source" ||
      item.designs?.length || item.internalReview?.some(designPreview)) return "";
  const progress = job.extension_progress;
  if (progress) {
    if (progress.accepted || progress.captured) return "";
    switch (progress.state) {
      case "timeout_review": return job.reason === "gemini_inventory_result_timeout"
        ? "Quá hạn nhận vị trí in" : "Quá hạn nhận kết quả";
      case "send_unconfirmed": return "Thiếu xác nhận gửi";
      case "qa_hold": return "Chưa có PNG để duyệt";
      default: return "";
    }
  }
  switch (job.reason) {
    case "gemini_provider_refusal": return "Gemini từ chối yêu cầu";
    case "gemini_pre_send_recovery_exhausted": return "Lỗi trước khi gửi";
    case "gemini_inventory_requires_review": return "Cần kiểm tra vị trí in";
    default: return "";
  }
}

function retryText(item: Listing) {
  const retry = item.extraction?.design_retry;
  const progress = item.extraction?.extension_progress;
  if (!retry || progress?.accepted || progress?.captured ||
      item.designs?.length || item.internalReview?.some(designPreview)) return "";
  if (retry.state === "exhausted") return "Đã hết 2 lượt retry · Cần kiểm tra";
  return (retry.state === "running" ? "Đang retry " : "Chờ retry ") + retry.round + "/2";
}

export function progressText(item: Listing) {
  const retry = retryText(item);
  if (retry) return retry;
  const reason = stoppedDesignReason(item);
  if (reason) return "Đã dừng · " + reason;
  const hasDesign = Boolean(item.designs?.length || item.internalReview?.some(designPreview));
  const job = item.extraction;
  const progress = job?.extension_progress;
  if (!progress) {
    if (job?.status === "processing") return "Đã nhận job";
    if (!hasDesign && job?.status === "needs_review" && job.job_id) return "Đã nhận PNG";
    return "";
  }
  const { state, accepted = 0, expected, captured } = progress;
  if (state === "qa_hold" || state === "recovered_review") {
    if (hasDesign) return "";
    if (captured) return "Máy đã lưu " + captured + " PNG · chưa đồng bộ";
    return "Chưa có PNG · lượt tách đã dừng";
  }
  const label = states[state] || "";
  // The thumbnails already show the receipt. Keep any pending work or warning.
  if (accepted && hasDesign) return label;
  const count = expected ? `${accepted}/${expected}` : String(accepted);
  if (accepted) return "Đã nhận " + count + " PNG" +
    (state !== "received" && label ? " · " + label : "");
  if (captured && state === "waiting_sync") return "Máy đã lưu " + captured + " PNG · chờ đồng bộ";
  return label;
}

function reviewGroups(item: Listing) {
  const designs = (item.internalReview ?? []).filter(designPreview);
  const previews = (item.internalReview ?? []).filter(x => x.kind === "muse_preview");
  const picked = (item.internalReview ?? []).filter(x => x.kind === "picked_preview");
  const rows = [...designs, ...previews, ...picked];
  return { designs, previews, picked, rows };
}

// The API removes reviews whose PNG already has a mapped design. Keep
// the remaining private images in the same rail, with their own review UI.
export function PrivateDesignThumbnails({ item, watermarkHold }: {
  item: Listing; watermarkHold: boolean;
}) {
  const { designs, rows } = reviewGroups(item);
  if (!designs.length) return null;
  return <ReviewViewer rows={rows} listingKey={item.listingKey} watermarkHold={watermarkHold}>
    {open => designs.map((design, i) => (
      <button type="button" key={design.id} className="etsy-design-thumb"
        aria-label={`Xem ${title(design)} · ${design.label}`}
        title={title(design) + " · " + design.label}
        onClick={() => open(i)}>
        <EtsyDeferredImage src={previewUrl(design, "thumbnail")} alt={design.label} />
      </button>
    ))}
  </ReviewViewer>;
}

export function ImageProgress({ item, inGallery = false }: { item: Listing; inGallery?: boolean }) {
  const { designs, previews, picked, rows } = reviewGroups(item);
  const hasMappedDesign = Boolean(item.designs?.length);
  const hasDesign = hasMappedDesign || designs.length > 0;
  const watermarkHold = item.extraction?.status === "watermark_hold" ||
    item.extraction?.reason === "watermark_protected_source";
  const label = watermarkHold || (hasDesign && !inGallery) ? "" : progressText(item);
  const retry = retryText(item);
  const stopped = stoppedDesignReason(item);
  const hint = retry
    ? [stopped, item.extraction?.design_retry?.state === "waiting"
        ? "Sau thời gian nghỉ và các lượt tách mới, job sẽ chờ tài khoản khác nhận." : ""].filter(Boolean).join(" · ")
    : stopped ? "Lượt này không tự chạy lại." : undefined;
  if (hasMappedDesign && !inGallery) return null;
  if (!inGallery && designs.length) {
    return <div className="etsy-image-progress">
      <div className="etsy-design-thumbnails" aria-label="Bản xem trước thiết kế">
        <PrivateDesignThumbnails item={item} watermarkHold={watermarkHold} />
      </div>
    </div>;
  }
  if (!label && !rows.length) return null;
  return <div className="etsy-image-progress">
    {label && <div title={hint || undefined}>{label}</div>}
    {rows.length > 0 && <ReviewViewer rows={rows} listingKey={item.listingKey} watermarkHold={watermarkHold}>
      {open => <>
      {inGallery && designs.length > 0 && <button type="button" className="etsy-internal-review-link" onClick={() => open(0)}>
        Xem review ({designs.length})
      </button>}
      {previews.length > 0 && (inGallery || !hasDesign) && <button type="button" onClick={() => open(designs.length)}>
        Ảnh ngoài bộ Muse ({previews.length})
      </button>}
      {picked.length > 0 && (inGallery || !hasDesign) && <button type="button" className="etsy-internal-review-link"
        onClick={() => open(designs.length + previews.length)}>
        Ảnh listing chờ duyệt ({picked.length})
      </button>}
      </>}
    </ReviewViewer>}
  </div>;
}

export function ReviewViewer({rows, listingKey, watermarkHold = false, children}: {
  rows: Preview[]; listingKey: string; watermarkHold?: boolean;
  children: (open: (index: number) => void) => React.ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [current, select] = useState<string | null>(null);
  const [load, setLoad] = useState<"waiting" | "ready" | "error">("waiting");
  // Background approval updates can remove or reorder private thumbnails.
  // Keep the opened image by ID, or dismiss the dialog when it disappears.
  const index = rows.findIndex(row => row.id === current);
  const entry = rows[index];
  useEffect(() => {
    if (current !== null && !entry) {
      dialog.current?.close();
      select(null);
    }
  }, [current, entry]);
  const navigate = (i: number) => {
    setLoad("waiting");
    select(rows[(i + rows.length) % rows.length].id);
  };
  const url = entry ? previewUrl(entry, "original") : undefined;
  const open = (i: number) => {
    navigate(i);
    dialog.current?.showModal();
  };
  return <>
    {children(open)}
    <dialog ref={dialog} className="etsy-internal-png" aria-label="Xem ảnh nội bộ"
      onClose={() => select(null)} onKeyDown={event => {
        event.stopPropagation();
        if (rows.length > 1 && ["ArrowLeft", "ArrowRight"].includes(event.key)) {
          event.preventDefault();
          navigate(index + (event.key === "ArrowRight" ? 1 : -1));
        }
      }}>
      {current !== null && entry && <>
        <header><strong>Xem ảnh · {listingKey}</strong>
          <button type="button" onClick={() => dialog.current?.close()}>Đóng</button></header>
        <div>{title(entry)} · {entry.label} · {entry.width} × {entry.height} px</div>
        <div>Chưa sẵn sàng in · Chỉ xem nội bộ{watermarkHold ? " · Watermark · Cần thay nguồn" : ""}</div>
        <div className="etsy-internal-stage">
          {load === "waiting" && <span role="status">Đang tải ảnh…</span>}
          {load === "error" && <span role="alert">Không tải được ảnh. Hãy kiểm tra lại quyền truy cập.</span>}
          <img key={entry.id} src={url} alt={"Bản xem trước " + entry.label}
            onLoad={() => setLoad("ready")} onError={() => setLoad("error")} hidden={load === "error"}/>
        </div>
        <footer>
          <button type="button" disabled={rows.length < 2} onClick={() => navigate(index - 1)}>Trước</button>
          <span aria-live="polite">{index + 1}/{rows.length}</span>
          <button type="button" disabled={rows.length < 2} onClick={() => navigate(index + 1)}>Sau</button>
          <a href={url} target="_blank" rel="noopener noreferrer">Mở ảnh gốc</a>
        </footer>
      </>}
    </dialog>
  </>;
}

export { previewUrl };
