import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { spyFetch } from "./api";
import "./ScoutMonitor.css";

type Root = { keyword: string; status: string; matches: number; batch: boolean };
type Machine = {
  station: number; machine: string; status: string; phase?: string; keyword?: string;
  applied: boolean; syncedAt?: string; completedAt?: string; observedAt?: string;
  errors: number; roots: Root[];
};
type Report = { at: string; machines: Machine[] };
const labels: Record<string, string> = {
  offline: "Mất kết nối", stalled: "Kẹt trên 15 phút", no_telemetry: "Thiếu dữ liệu quét",
  verification: "Cần xác minh", repeated_error: "Lỗi lặp lại", running: "Đang chạy",
  complete: "Đã xong", completed: "Đã xong", paused: "Tạm dừng", idle: "Đang nghỉ",
  waiting: "Chờ nhận", pending: "Chờ quét", retry_wait: "Chờ thử lại", exploring: "Đang quét",
  leased: "Đang quét", done: "Đã quét", no_results: "Không có kết quả",
  failed: "Lỗi", skipped: "Đã bỏ qua",
};
const finished = (item: Root) => ["done", "no_results", "complete", "completed"].includes(item.status);
const stamp = (iso?: string) => iso && Number.isFinite(Date.parse(iso)) ?
  new Date(iso).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", hour:"2-digit",
    minute:"2-digit", second:"2-digit", day:"2-digit", month:"2-digit" }) : "—";

function Station({ machine: m }: { machine: Machine }) {
  const count = m.roots.filter(finished).length;
  const warning = !["running","complete","completed","idle"].includes(m.status);
  return <article>
    <header><strong>Máy {m.station} · {m.machine}</strong>
      <span data-warn={warning}>{labels[m.status] || m.status}</span></header>
    {!m.applied && <p data-warn="true">Chưa nhận xác nhận phân công từ máy.</p>}
    <p>{m.keyword || "Chưa có từ khóa hiện tại"}{m.phase && " · " + m.phase}</p>
    <dl>
      <dt>Đồng bộ</dt><dd>{stamp(m.syncedAt)}</dd>
      <dt>Ghi nhận sản phẩm</dt><dd>{stamp(m.observedAt)}</dd>
      <dt>Kết thúc lượt quét</dt><dd>{stamp(m.completedAt)}</dd>
    </dl>
    {m.errors >= 3 && <p data-warn="true">Cùng một lỗi lặp {m.errors} lần trong 15 phút.</p>}
    <strong>Đã quét {count}/{m.roots.length} từ khóa</strong>
    <progress aria-label={"Tiến độ máy " + m.station} max={Math.max(1,m.roots.length)} value={count}/>
    <ul>{m.roots.map(item => <li key={item.keyword}>
      <span>{item.keyword}</span>
      <span data-warn={item.status === "failed"}>{labels[item.status] || item.status}
        {item.matches > 0 ? " · " + item.matches + " SP" : ""}</span>
    </li>)}</ul>
  </article>;
}

export function ScoutMonitor() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const [report, setReport] = useState<Report | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      try {
        const result = await spyFetch<Report>("/scout-progress", { signal: controller.signal });
        if (!Array.isArray(result.machines)) throw new Error("Missing Scout data");
        if (!controller.signal.aborted) { setReport(result); setFailed(false); }
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 30000);
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [open]);
  return <>
    <button type="button" className="etsy-btn scout-trigger" aria-haspopup="dialog"
      title="Theo dõi máy quét và từ khóa" onClick={() => {
        dialog.current?.showModal(); setOpen(true);
      }}>Scout</button>
    {createPortal(<dialog className="scout-monitor" aria-labelledby="scout-heading" ref={dialog}
      onClose={() => { setOpen(false); setFailed(false); setReport(null); }}>
      <header><div><h2 id="scout-heading">Tiến độ Tiktok Spy</h2>
        <small>Giờ Việt Nam · Cập nhật mỗi 30 giây{report && " · " + stamp(report.at)}</small></div>
        <button type="button" onClick={() => dialog.current?.close()}>Đóng</button>
      </header>
      {failed && <p role="alert">Không tải được tiến độ mới. Hệ thống sẽ tự thử lại.</p>}
      {!failed && !report && <p role="status">Đang tải tiến độ…</p>}
      {report?.machines.length === 0 && <p>Chưa có máy quét nào kết nối.</p>}
      <div className="scout-stations">{report?.machines.map(m =>
        <Station key={m.station} machine={m}/>)}</div>
    </dialog>, document.body)}
  </>;
}
