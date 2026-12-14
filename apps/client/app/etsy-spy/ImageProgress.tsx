import { useRef, useState } from "react";
import type { Listing } from "./api";
import "./ImageProgress.css";

const states: Record<string, string> = {
  processing: "Đã nhận job", awaiting_observation: "Đã nhận job", queued: "Đã nhận job",
  preparing: "Đang chuẩn bị", waiting_result: "Đang tạo ảnh",
  waiting_sync: "Chờ đồng bộ PNG", recovered_review: "Đã tìm thấy ảnh · chờ kiểm tra",
  stopped: "Đã dừng", watermark_hold: "Giữ do watermark", qa_hold: "Chờ kiểm tra ảnh",
  partial_timeout: "Còn vị trí quá hạn", timeout_review: "Quá hạn · kiểm tra ảnh trả muộn",
  send_unconfirmed: "Chưa xác nhận gửi", observation_stale: "Chưa có cập nhật mới",
  lease_expired: "Hết hạn nhận việc", stalled: "Kết nối gián đoạn", offline: "Mất kết nối",
  paused: "Đang tạm dừng",
};

export function progressText(item: Listing) {
  const hasDesign = Boolean(item.designs?.length);
  const job = item.extraction;
  const progress = job?.extension_progress;
  if (!progress) {
    if (job?.status === "processing") return "Đã nhận job";
    if (!hasDesign && job?.status === "needs_review" && job.job_id) return "Đã nhận PNG";
    return "";
  }
  const { state, accepted = 0, expected, captured } = progress;
  const label = states[state] || "";
  // The thumbnails already show the receipt. Keep any pending work or warning.
  if (accepted && hasDesign) return label;
  const count = expected ? accepted + "/" + expected : String(accepted);
  if (accepted) return "Đã nhận " + count + " PNG" +
    (state !== "received" && label ? " · " + label : "");
  if (captured && state === "waiting_sync") return "Máy đã lưu " + captured + " PNG · chờ đồng bộ";
  return label;
}

export function ImageProgress({ item }: { item: Listing }) {
  const rows = item.internalReview ?? [];
  const dialog = useRef<HTMLDialogElement>(null);
  const [current, select] = useState<number | null>(null);
  const [load, setLoad] = useState<"waiting" | "ready" | "error">("waiting");
  const index = Math.min(current ?? 0, rows.length - 1);
  const entry = rows[index];
  const label = item.extraction?.status === "watermark_hold" ? "" : progressText(item);
  const navigate = (i: number) => {
    setLoad("waiting");
    select((i + rows.length) % rows.length);
  };
  if (!label && !entry) return null;
  const url = entry && "/api/v1/etsy-spy/image-agents/internal-review/" + encodeURIComponent(entry.id) + "/original";
  return <div className="etsy-image-progress">
    {label && <div>{label}</div>}
    {entry && <>
      <button type="button" onClick={() => { navigate(0); dialog.current?.showModal(); }}>
        Chờ duyệt nội bộ ({rows.length})
      </button>
      <dialog ref={dialog} className="etsy-internal-png" aria-label="Ảnh chờ duyệt nội bộ"
        onClose={() => select(null)} onKeyDown={event => {
          if (rows.length > 1 && ["ArrowLeft", "ArrowRight"].includes(event.key)) {
            event.preventDefault();
            navigate(index + (event.key === "ArrowRight" ? 1 : -1));
          }
        }}>
        {current !== null && <>
          <header><strong>Chờ duyệt nội bộ · {item.listingKey}</strong>
            <button type="button" onClick={() => dialog.current?.close()}>Đóng</button></header>
          <div>{entry.kind === "opaque_design" ? "Design nền đục" : "Ảnh Picked ngoài bộ Muse"} · {entry.label} · {entry.width} × {entry.height} px</div>
          <div>Chưa sẵn sàng in · Chỉ xem nội bộ</div>
          <div className="etsy-internal-stage">
            {load === "waiting" && <span role="status">Đang tải ảnh…</span>}
            {load === "error" && <span role="alert">Không tải được ảnh. Hãy kiểm tra lại quyền truy cập.</span>}
            <img key={entry.id} src={url} alt={"Ảnh chờ duyệt " + entry.label}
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
    </>}
  </div>;
}
