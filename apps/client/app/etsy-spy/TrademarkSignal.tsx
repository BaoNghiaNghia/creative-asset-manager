import { useState } from "react";
import type { Listing } from "./api";
import "./TrademarkSignal.css";

const labels: Record<string, string> = {
  LIVE: "LIVE · Cần xem", DEAD: "Chỉ thấy DEAD",
  review: "Cần xem", no_match: "Chưa thấy trùng", pending: "Chờ kiểm tra", unverified: "Cần xác minh",
};
export const trademarkFilters = { attention: "Cần xem lại", sms: "SMS đã loại", ...labels };

function date(value?: string | null) {
  return value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "";
}

export function TrademarkSignal({ item }: { item: Listing }) {
  const [open, setOpen] = useState(false);
  const key = Object.prototype.hasOwnProperty.call(labels, item.tm) ? item.tm : "unverified";
  const label = item.tmStatus === "running" ? "Đang kiểm tra" : labels[key];
  const sms = item.tmSms;
  const marks = Array.isArray(item.tmMatches)
    ? item.tmMatches.filter(m => m && typeof m.markText === "string" && m.markText).slice(0, 12) : [];
  return <div className="etsy-title-tm" data-state={key}>
    <button type="button" aria-expanded={open}
      aria-label={"Trademark " + item.listingKey + " · " + label + (sms ? " · SMS đã loại" : "")}
      onClick={() => setOpen(value => !value)}>
      <span>TM · {label} <span aria-hidden="true">{open ? "⌃" : "⌄"}</span></span>
      {sms && <span className="etsy-title-sms-risk">SMS đã loại</span>}
    </button>
    {open && <div className="etsy-title-tm-info">
      {sms && <div><b>SMS · {sms.code}</b> đã loại vì nhãn hiệu hoặc giấy phép. Đối chiếu {date(sms.asOf)}.</div>}
      {item.tmSource && <div>{item.tmSource} · {date(item.tmCheckedAt) || "Chưa có ngày kiểm tra"}
        {item.tmSourceAsOf && <> · Dữ liệu {date(item.tmSourceAsOf)}</>}</div>}
      {marks.map((mark, i) => <div key={i}>
        <b>{mark.markText}</b>{" "}
        {["LIVE", "DEAD"].includes(mark.liveStatus) ? mark.liveStatus : ""}
        {/^\d{8}$/.test(mark.serialNumber || "") && <a
          href={"https://tsdr.uspto.gov/#caseNumber=" + mark.serialNumber + "&caseSearchType=US_APPLICATION&caseType=DEFAULT&searchType=statusSearch"}
          target="_blank" rel="noopener noreferrer"> USPTO #{mark.serialNumber}</a>}
      </div>)}
      {key === "unverified" && <div>Thiếu dữ liệu hoặc nguồn chưa phản hồi đầy đủ.</div>}
      {key === "pending" && <div>Chưa có kết quả cho tiêu đề này.</div>}
      <div>Sàng lọc tiêu đề · Mỹ · Nhóm 025. Cần xem hình in và quyền sử dụng.</div>
    </div>}
  </div>;
}
