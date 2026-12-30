import { useEffect, useId, useRef, useState } from "react";
import { checkExtractedDesignTrademark, type Listing } from "./api";
import "./TrademarkSignal.css";

const labels: Record<string, string> = {
  LIVE: "LIVE · Cần xem",
  DEAD: "Chỉ thấy DEAD",
  review: "Cần xem",
  no_match: "Chưa thấy trùng",
  pending: "Chờ kiểm tra",
  unverified: "Cần xác minh",
};

const surfaceLabels: Record<string, string> = {
  title: "Title",
  design_slogan: "Chữ Design",
  design_visual: "Hình IP Design",
};

const designTrackLabels: Record<string, string> = {
  LIVE: "Phát hiện TM / bản quyền",
  review: "Cần xem thủ công",
  no_match: "Chưa thấy trùng chữ hoặc hình",
  pending_scan: "Chờ quét PNG",
  awaiting_design: "Chờ tách PNG",
};

function date(value?: string | null) {
  return value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })
    : "";
}

const compactLabels: Record<string, string> = {
  LIVE: "LIVE",
  DEAD: "Chỉ có DEAD",
  review: "Cần xem",
  no_match: "Chưa trùng",
  pending: "Chờ kiểm tra",
  unverified: "Cần xác minh",
  running: "Đang quét",
  common_word: "Từ phổ biến",
  pending_scan: "Chờ soi PNG",
  awaiting_design: "Chờ tách PNG",
};

function signalState(item: Listing, key: string) {
  if (item.tmStatus === "running") return "running";
  if (key === "LIVE" && item.tmCommonWord) return "common_word";
  if (key === "no_match" && (item.tmDesign === "pending_scan" || item.tmDesign === "awaiting_design")) {
    return item.tmDesign;
  }
  return key;
}

export function TrademarkSignal({
  item,
  onChanged,
}: {
  item: Listing;
  onChanged?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [scanBusy, setScanBusy] = useState(false);
  const [scanMessage, setScanMessage] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  const key = Object.prototype.hasOwnProperty.call(labels, item.tm) ? item.tm : "unverified";
  const state = signalState(item, key);
  const running = state === "running";
  const common = state === "common_word";
  const conflict = (state === "LIVE" || state === "review") && item.tmPrimaryConflict?.trim();
  const surface = item.tmTriggerSurface === "both" ? "Title + Design"
    : item.tmTriggerSurface?.startsWith("design") ? "Design"
    : item.tmTriggerSurface === "title" ? "Title" : "";
  const compact = state === "LIVE" && surface ? surface : compactLabels[state];
  const summary = [
    running ? "Đang kiểm tra" : common ? "LIVE · Từ phổ biến" : labels[key],
    !running && item.tmDesign && (designTrackLabels[item.tmDesign] || item.tmDesign),
    conflict && [surface, conflict].filter(Boolean).join(" · "),
    item.tmSms && "SMS đã loại",
  ].filter(Boolean).join(" · ");

  const checked = open && date(item.tmCheckedAt);
  const designChecked = open && date(item.tmDesignCheckedAt);
  const asOf = open && date(item.tmSourceAsOf);
  const sms = item.tmSms;
  const displayId =
    item.marketplace === "amazon" && item.amazonAsin
      ? "ASIN " + item.amazonAsin
      : "#" + item.listingKey;
  const marks =
    open && !running && Array.isArray(item.tmMatches)
      ? item.tmMatches
          .filter(m => m && typeof m.markText === "string" && m.markText)
          .slice(0, 12)
      : [];

  const canScanDesign =
    Boolean(item.tmDesign && item.tmDesign !== "awaiting_design") ||
    Boolean(Array.isArray(item.designs) && item.designs.length > 0);

  useEffect(() => {
    if (open) {
      setScanMessage("");
      dialog.current?.showModal?.();
    }
  }, [open]);

  const triggerDesignScan = async (force: boolean) => {
    if (scanBusy) return;
    setScanBusy(true);
    setScanMessage("");
    try {
      const res = await checkExtractedDesignTrademark(item.listingKey, force);
      if (res.status === "complete") {
        setScanMessage("Đã cập nhật kết quả soi PNG Design.");
        onChanged?.();
      } else if (res.status === "awaiting_design") {
        setScanMessage("Chưa có file PNG Design đã tách cho sản phẩm này.");
      } else {
        setScanMessage("Tạm thời chưa đọc được PNG Design, thử lại sau.");
      }
    } catch (err) {
      setScanMessage(err instanceof Error ? err.message : "Không thể soi Design lúc này.");
    } finally {
      setScanBusy(false);
    }
  };

  return (
    <div
      className="etsy-title-tm"
      data-state={state}
    >
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={["Trademark", item.amazonAsin || item.listingKey, compact, summary].join(" · ")}
        title={summary}
        onClick={event => {
          event.currentTarget.focus({ preventScroll: true });
          setOpen(true);
        }}
      >
        <span className="etsy-tm-result">
          <span className="etsy-tm-label">{compact}</span>
          <svg
            aria-hidden="true"
            width="10"
            height="10"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="m6 4 4 4-4 4"></path>
          </svg>
        </span>
        {conflict && <span className="etsy-tm-phrase">{conflict}</span>}
        {sms && <span className="etsy-title-sms-risk">SMS đã loại</span>}
      </button>
      {open && (
        <dialog
          ref={dialog}
          className="etsy-title-tm-info"
          aria-labelledby={titleId}
          onClose={() => setOpen(false)}
          onClick={event => {
            if (event.target === event.currentTarget) event.currentTarget.close();
          }}
        >
          <div className="etsy-tm-detail">
            <div className="etsy-tm-heading">
              <strong id={titleId}>Trademark <span>{displayId}</span></strong>
              <button
                type="button"
                aria-label="Đóng chi tiết Trademark"
                onClick={() => dialog.current?.close()}
              >
                <svg
                  aria-hidden="true"
                  width="18"
                  height="18"
                  viewBox="0 0 20 20"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                >
                  <path d="M5 5l10 10M15 5 5 15"></path>
                </svg>
              </button>
            </div>
            <div className="etsy-tm-product">{item.pageTitle}</div>
            {conflict && <div className="etsy-tm-conflict">
              <span>{surface || "Cụm từ"} · {state === "LIVE" ? "LIVE" : "Cần xem"}</span>
              <b>{conflict}</b>
            </div>}
            <div className="etsy-tm-tracks">
              <div className="etsy-tm-track">
                <span>Tiêu đề</span>
                <strong data-track-state={running ? "pending" : item.tmTitle || key}>
                  {running ? "Đang kiểm tra" : labels[item.tmTitle || key] || labels.unverified}
                </strong>
              </div>
              {item.tmDesign && (
                <div className="etsy-tm-track">
                  <span>Design PNG</span>
                  <strong data-track-state={item.tmDesign}>
                    {designTrackLabels[item.tmDesign] || item.tmDesign}
                  </strong>
                </div>
              )}
            </div>
            {item.tmDesignPhrases && (
              <div className="etsy-tm-ocr-box">
                <small>Chữ trên ảnh</small>
                <div>{item.tmDesignPhrases}</div>
              </div>
            )}
            {canScanDesign && (
              <div className="etsy-tm-actions">
                <button
                  type="button"
                  className="etsy-tm-scan-btn"
                  disabled={scanBusy}
                  onClick={() => void triggerDesignScan(item.tmDesign === "no_match" || item.tmDesign === "LIVE" || item.tmDesign === "review")}
                >
                  {scanBusy
                    ? "Đang quét…"
                    : item.tmDesign === "pending_scan"
                      ? "Quét PNG"
                      : "Quét lại PNG"}
                </button>
                {scanMessage && <small role="status">{scanMessage}</small>}
              </div>
            )}
            {sms && (
              <div className="etsy-tm-warning">
                <b>SMS đã loại · {sms.code}</b>
                <div>
                  Lý do liên quan đến nhãn hiệu hoặc giấy phép.
                  {date(sms.asOf) && " Đối chiếu ngày " + date(sms.asOf) + "."}
                </div>
              </div>
            )}
            {!running && common && (
              <div>
                Chỉ trùng từ phổ biến trong các hồ sơ LIVE. Hãy kiểm tra cách dùng trên hình in.
              </div>
            )}
            {!running && key === "unverified" && (
              <div>Thiếu dữ liệu hoặc nguồn chưa phản hồi đầy đủ.</div>
            )}
            {!running && key === "pending" && <div>Chưa có kết quả cho tiêu đề này.</div>}
            {running && <div>Kết quả sẽ có sau khi kiểm tra xong.</div>}
            {marks.map((mark, i) => (
              <div className="etsy-tm-match" key={i}>
                {mark.surface && surfaceLabels[mark.surface] && (
                  <span className={"etsy-tm-surface is-" + mark.surface}>
                    {surfaceLabels[mark.surface]}
                  </span>
                )}
                <b>{mark.markText}</b>
                <span className="etsy-tm-mark-status" data-track-state={mark.liveStatus}>
                  {["LIVE", "DEAD"].includes(mark.liveStatus)
                    ? mark.liveStatus
                    : mark.liveStatus === "PENDING"
                      ? "Đơn chờ duyệt"
                      : "Cần xem"}
                </span>
                {mark.owner && <small className="etsy-tm-owner">({mark.owner})</small>}
                {/^\d{8}$/.test(mark.serialNumber || "") && (
                  <a
                    href={
                      "https://tsdr.uspto.gov/#caseNumber=" +
                      mark.serialNumber +
                      "&caseSearchType=US_APPLICATION&caseType=DEFAULT&searchType=statusSearch"
                    }
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    USPTO #{mark.serialNumber}
                  </a>
                )}
              </div>
            ))}
            {(item.tmSource || checked || designChecked || asOf) && (
              <div className="etsy-tm-source">
                {item.tmSource && <span>Nguồn {item.tmSource}</span>}
                {checked && <span>Tiêu đề {checked}</span>}
                {designChecked && <span>PNG {designChecked}</span>}
                {asOf && <span>USPTO đến {asOf}</span>}
              </div>
            )}
            <div className="etsy-tm-note">
              Sàng lọc tự động theo USPTO Class 025, Product TM và hình in.
              Kết quả không thay thế tư vấn pháp lý.
            </div>
          </div>
        </dialog>
      )}
    </div>
  );
}
