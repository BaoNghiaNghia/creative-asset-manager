import { useEffect, useId, useRef, useState } from "react";
import type { Listing } from "./api";
import "./TrademarkSignal.css";

const labels: Record<string, string> = {
  LIVE: "LIVE · Cần xem", DEAD: "Chỉ thấy DEAD",
  review: "Cần xem", no_match: "Chưa thấy trùng", pending: "Chờ kiểm tra", unverified: "Cần xác minh",
};

function date(value?: string | null) {
  return value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "";
}

export function TrademarkSignal({ item }: { item: Listing }) {
  const [open, setOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const key = Object.prototype.hasOwnProperty.call(labels, item.tm) ? item.tm : "unverified";
  const common = key === "LIVE" && item.tmCommonWord === true;
  const running = item.tmStatus === "running";
  const label = running ? "Đang kiểm tra" : common ? "LIVE · Từ phổ biến" : labels[key];
  const compact = !running && common ? "LIVE · Phổ biến" : label;
  const checked = open && date(item.tmCheckedAt);
  const asOf = open && date(item.tmSourceAsOf);
  const sms = item.tmSms;
  const displayId = item.marketplace === "amazon" && item.amazonAsin ? "ASIN " + item.amazonAsin : "#" + item.listingKey;
  const marks = open && !running && Array.isArray(item.tmMatches)
    ? item.tmMatches.filter(m => m && typeof m.markText === "string" && m.markText).slice(0, 12) : [];

  useEffect(() => {
    if (open) dialog.current?.showModal?.();
  }, [open]);

  return <div className="etsy-title-tm" data-state={running ? "pending" : common ? "common_word" : key}>
    <button type="button" aria-haspopup="dialog" aria-expanded={open}
      aria-label={"Trademark " + (item.amazonAsin || item.listingKey) + " · " + label + (sms ? " · SMS đã loại" : "")}
      onClick={event => { event.currentTarget.focus({ preventScroll: true }); setOpen(true); }}>
      <span className="etsy-tm-result">{compact}
        <svg aria-hidden="true" width="12" height="12" viewBox="0 0 16 16" fill="none"
          stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="m6 4 4 4-4 4"></path>
        </svg>
      </span>
      {sms && <span className="etsy-title-sms-risk">SMS đã loại</span>}
    </button>
    {open && <dialog ref={dialog} className="etsy-title-tm-info" aria-labelledby={titleId}
      onClose={() => setOpen(false)} onClick={event => {
        if (event.target === event.currentTarget) event.currentTarget.close();
      }}>
      <div className="etsy-tm-detail">
        <div className="etsy-tm-heading">
          <strong id={titleId}>Trademark · {displayId}</strong>
          <button type="button" aria-label="Đóng chi tiết Trademark" onClick={() => dialog.current?.close()}>
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="none"
              stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M5 5l10 10M15 5 5 15"></path></svg>
          </button>
        </div>
        <div className="etsy-tm-product">{item.pageTitle}</div>
        <div><span className="etsy-tm-result">{label}</span></div>
        {sms && <div className="etsy-tm-warning"><b>SMS đã loại · {sms.code}</b>
          <div>Lý do liên quan đến nhãn hiệu hoặc giấy phép.{date(sms.asOf) && " Đối chiếu ngày " + date(sms.asOf) + "."}</div>
        </div>}
        {!running && common && <div>Chỉ trùng từ phổ biến trong các hồ sơ LIVE. Hãy kiểm tra cách dùng trên hình in.</div>}
        {!running && key === "unverified" && <div>Thiếu dữ liệu hoặc nguồn chưa phản hồi đầy đủ.</div>}
        {!running && key === "pending" && <div>Chưa có kết quả cho tiêu đề này.</div>}
        {!running && key === "no_match" && <div>Chưa thấy nhãn hiệu trùng với tiêu đề trong dữ liệu đã kiểm tra.</div>}
        {running && <div>Kết quả sẽ có sau khi kiểm tra xong.</div>}
        {(item.tmSource || checked || asOf) && <div className="etsy-tm-source">
          {item.tmSource && <div>Nguồn: {item.tmSource}</div>}
          {checked && <div>Kiểm tra ngày {checked}</div>}
          {asOf && <div>Dữ liệu đến ngày {asOf}</div>}
        </div>}
        {marks.map((mark, i) => <div className="etsy-tm-match" key={i}>
          <b>{mark.markText}</b>
          {["LIVE", "DEAD"].includes(mark.liveStatus) ? mark.liveStatus : "Cần xác minh"}
          {/^\d{8}$/.test(mark.serialNumber || "") && <a
            href={"https://tsdr.uspto.gov/#caseNumber=" + mark.serialNumber + "&caseSearchType=US_APPLICATION&caseType=DEFAULT&searchType=statusSearch"}
            target="_blank" rel="noopener noreferrer">USPTO #{mark.serialNumber}</a>}
        </div>)}
        <div className="etsy-tm-note">Sàng lọc tiêu đề · Mỹ · Nhóm 025. Cần xem hình in và quyền sử dụng.</div>
      </div>
    </dialog>}
  </div>;
}
