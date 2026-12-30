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
  LIVE: "Phát hiện TM / Bản quyền",
  review: "Cần xem thủ công",
  no_match: "Sạch chữ & hình IP",
  pending_scan: "Đã tách PNG · Chờ soi",
  awaiting_design: "Chờ tách PNG Design",
};

function date(value?: string | null) {
  return value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })
    : "";
}

function truncatePhrase(value: string, maxLen = 22): string {
  const clean = value.trim();
  return clean.length <= maxLen ? clean : clean.slice(0, maxLen - 1).trimEnd() + "…";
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
  const common = key === "LIVE" && item.tmCommonWord === true;
  const running = item.tmStatus === "running";
  const baseLabel = running ? "Đang kiểm tra" : common ? "LIVE · Từ phổ biến" : labels[key];

  let compact = !running && common ? "LIVE · Phổ biến" : baseLabel;
  if (!running && !common) {
    if (key === "LIVE" && item.tmPrimaryConflict) {
      const prefix = item.tmTriggerSurface === "both"
        ? "Title+Design"
        : item.tmTriggerSurface?.startsWith("design")
          ? "Design"
          : "Title";
      compact = `${prefix}: ${truncatePhrase(item.tmPrimaryConflict)}`;
    } else if (key === "no_match" && item.tmDesign) {
      if (item.tmDesign === "no_match") compact = "Sạch TM & Design";
      else if (item.tmDesign === "pending_scan") compact = "Title sạch · Chờ soi";
      else if (item.tmDesign === "awaiting_design") compact = "Title sạch · Chờ PNG";
    } else if (key === "review" && item.tmPrimaryConflict) {
      compact = `Cần xem: ${truncatePhrase(item.tmPrimaryConflict, 18)}`;
    }
  }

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
      data-state={running ? "pending" : common ? "common_word" : key}
    >
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={
          "Trademark " +
          (item.amazonAsin || item.listingKey) +
          " · " +
          baseLabel +
          (sms ? " · SMS đã loại" : "")
        }
        onClick={event => {
          event.currentTarget.focus({ preventScroll: true });
          setOpen(true);
        }}
      >
        <span className="etsy-tm-result">
          {compact}
          <svg
            aria-hidden="true"
            width="12"
            height="12"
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
              <strong id={titleId}>Trademark & Design IP · {displayId}</strong>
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
            <div className="etsy-tm-tracks">
              <div className="etsy-tm-track">
                <span>1. Cụm từ Title:</span>
                <strong data-track-state={item.tmTitle || key}>
                  {labels[item.tmTitle || key] || baseLabel}
                </strong>
              </div>
              {item.tmDesign && (
                <div className="etsy-tm-track">
                  <span>2. PNG Design đã tách:</span>
                  <strong data-track-state={item.tmDesign}>
                    {designTrackLabels[item.tmDesign] || item.tmDesign}
                  </strong>
                </div>
              )}
            </div>
            {item.tmDesignPhrases && (
              <div className="etsy-tm-ocr-box">
                <small>Chữ đọc trên PNG Design:</small>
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
                    ? "Đang soi PNG Design…"
                    : item.tmDesign === "pending_scan"
                      ? "Soi PNG Design ngay"
                      : "Quét lại PNG Design"}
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
            {!running && key === "no_match" && (
              <div>
                {item.tmDesign === "no_match"
                  ? "Đã kiểm tra sạch cả cụm từ Title và PNG Design sau khi tách."
                  : "Chưa thấy nhãn hiệu trùng với cụm từ tiêu đề trong dữ liệu đã kiểm tra."}
              </div>
            )}
            {running && <div>Kết quả sẽ có sau khi kiểm tra xong.</div>}
            {(item.tmSource || checked || designChecked || asOf) && (
              <div className="etsy-tm-source">
                {item.tmSource && <div>Nguồn: {item.tmSource}</div>}
                {checked && <div>Quét Title: {checked}</div>}
                {designChecked && <div>Quét PNG Design: {designChecked}</div>}
                {asOf && <div>Dữ liệu USPTO đến ngày {asOf}</div>}
              </div>
            )}
            {marks.map((mark, i) => (
              <div className="etsy-tm-match" key={i}>
                {mark.surface && surfaceLabels[mark.surface] && (
                  <span className={"etsy-tm-surface is-" + mark.surface}>
                    {surfaceLabels[mark.surface]}
                  </span>
                )}
                <b>{mark.markText}</b>
                <span>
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
            <div className="etsy-tm-note">
              Sàng lọc cụm từ Title (USPTO Class 025 Wordmark + Product TM) &amp; PNG Design sau khi
              tách. Kết quả tự động không thay thế tư vấn pháp lý chính thức.
            </div>
          </div>
        </dialog>
      )}
    </div>
  );
}
