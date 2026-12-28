import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  DEFAULT_GARMENT_OPTIONS,
  GARMENT_CODES,
  type GarmentCode,
  type GarmentOption,
  type Listing,
} from "./api";
import "./GarmentPickModal.css";

function GarmentFallbackSvg({ category }: { category: GarmentOption["category"] }) {
  if (category === "hoodie") {
    return (
      <svg className="etsy-garment-card-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M8.5 4.5c1-1 2.2-1.5 3.5-1.5s2.5.5 3.5 1.5l3.5 2.5 2 5-3 1.5V20H6v-6.5L3 12l2-5 3.5-2.5Z" />
        <path d="M9.5 5.5c.7 1.3 1.5 2 2.5 2s1.8-.7 2.5-2M9 15.5h6v3H9z" />
      </svg>
    );
  }
  if (category === "sweatshirt") {
    return (
      <svg className="etsy-garment-card-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M8.5 4h7l3.8 2.8 1.7 6.2-3 1V20H6v-6l-3-1 1.7-6.2L8.5 4Z" />
        <path d="M9.2 4.3c.8 1.4 1.7 2 2.8 2s2-.6 2.8-2" />
      </svg>
    );
  }
  return (
    <svg className="etsy-garment-card-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M8.5 4h7l4.5 3.5-2 3.5-2-1V20H8V10l-2 1-2-3.5L8.5 4Z" />
      <path d="M9.5 4.2c.7 1.2 1.5 1.8 2.5 1.8s1.8-.6 2.5-1.8" />
    </svg>
  );
}

function GarmentCardPreview({ option }: { option: GarmentOption }) {
  const [failed, setFailed] = useState(false);
  if (failed || !option.previewUrl) {
    return <GarmentFallbackSvg category={option.category} />;
  }
  return (
    <img
      src={option.previewUrl}
      alt={option.label}
      loading="eager"
      decoding="async"
      onError={() => setFailed(true)}
    />
  );
}

export type GarmentPickModalProps = {
  open: boolean;
  mode: "single" | "bulk" | "append";
  listing?: Listing | null;
  bulkCount?: number;
  lockedGarments?: readonly GarmentCode[];
  options?: readonly GarmentOption[];
  busy?: boolean;
  error?: string;
  onClose: () => void;
  onConfirm: (garments: GarmentCode[]) => void;
};

export function GarmentPickModal({
  open,
  mode,
  listing,
  bulkCount = 0,
  lockedGarments = [],
  options = DEFAULT_GARMENT_OPTIONS,
  busy = false,
  error = "",
  onClose,
  onConfirm,
}: GarmentPickModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const lockedSet = new Set<GarmentCode>(mode === "append" ? lockedGarments : []);
  const [selected, setSelected] = useState<GarmentCode[]>(["C1717"]);

  useEffect(() => {
    if (!open) return;
    if (mode === "append") {
      const firstAvailable = GARMENT_CODES.find(code => !lockedSet.has(code));
      setSelected(firstAvailable ? [firstAvailable] : []);
    } else {
      setSelected(["C1717"]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, mode, listing?.listingKey, lockedGarments.join(",")]);

  useEffect(() => {
    if (!open) return;
    const prevOverflow = document.body.style.overflow;
    const restoreFocus =
      document.activeElement instanceof HTMLElement && document.activeElement !== document.body
        ? document.activeElement
        : null;
    document.body.style.overflow = "hidden";
    confirmRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!busy) onClose();
        return;
      }
      if (event.key === "Tab" && dialogRef.current) {
        const nodes = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>("button:not(:disabled)")
        );
        if (!nodes.length) return;
        const first = nodes[0];
        const last = nodes[nodes.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = prevOverflow;
      restoreFocus?.focus();
    };
  }, [open, busy, onClose]);

  if (!open || typeof document === "undefined") return null;

  const toggleCode = (code: GarmentCode) => {
    if (busy || lockedSet.has(code)) return;
    setSelected(current => {
      if (current.includes(code)) {
        if (current.length <= 1) return current; // Keep at least 1 selected
        return current.filter(item => item !== code);
      }
      return [...current, code];
    });
  };

  const selectAllAvailable = () => {
    if (busy) return;
    const unlocked = options.map(o => o.code).filter(code => !lockedSet.has(code));
    const ordered: GarmentCode[] = [
      ...selected.filter(code => unlocked.includes(code)),
      ...unlocked.filter(code => !selected.includes(code)),
    ];
    if (ordered.length) setSelected(ordered);
  };

  const resetDefault = () => {
    if (busy) return;
    if (mode === "append") {
      const firstAvailable = options.map(o => o.code).find(code => !lockedSet.has(code));
      setSelected(firstAvailable ? [firstAvailable] : []);
    } else {
      setSelected(["C1717"]);
    }
  };

  const fullSequence: Array<{ code: GarmentCode; locked: boolean }> = [
    ...(mode === "append" ? lockedGarments.map(code => ({ code, locked: true })) : []),
    ...selected.filter(code => !lockedSet.has(code)).map(code => ({ code, locked: false })),
  ];

  const thumbUrl =
    listing?.thumbnailUrl ||
    listing?.metadata?.thumbnailUrl ||
    listing?.fullImageUrl ||
    null;

  const heading =
    mode === "bulk"
      ? `Chọn mẫu áo Pick hàng loạt (${bulkCount} sản phẩm)`
      : mode === "append"
        ? "Thêm bộ mẫu áo chạy tiếp theo"
        : "Chọn mẫu áo chạy bộ Picked";

  const subheading =
    mode === "bulk"
      ? `${bulkCount} sản phẩm Eligible đã chọn sẽ chạy tuần tự theo danh sách áo bên dưới`
      : listing
        ? `#${listing.listingKey} · ${listing.pageTitle}`
        : "Chọn 1 hoặc nhiều mẫu áo (mặc định C1717)";

  const submitLabel = busy
    ? "Đang lưu…"
    : mode === "append"
      ? `Thêm ${selected.length} bộ áo`
      : mode === "bulk"
        ? `Xác nhận Pick (${bulkCount}) · ${selected.map(s => s).join(" → ")}`
        : selected.length === 1
          ? `Xác nhận Pick · ${selected[0]}`
          : `Xác nhận Pick · ${selected.length} bộ (${selected.join(" → ")})`;

  return createPortal(
    <div
      className="etsy-garment-pick-backdrop"
      role="presentation"
      onClick={() => {
        if (!busy) onClose();
      }}
    >
      <section
        ref={dialogRef}
        className="etsy-garment-pick-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={event => event.stopPropagation()}
      >
        <header className="etsy-garment-pick-header">
          <div className="etsy-garment-pick-header-main">
            {thumbUrl && mode !== "bulk" && (
              <img
                className="etsy-garment-pick-product-thumb"
                src={thumbUrl}
                alt=""
                referrerPolicy="no-referrer"
              />
            )}
            <div className="etsy-garment-pick-titles">
              <span className="etsy-garment-pick-eyebrow">
                GARMENT BUNDLE WORKFLOW · 10 ẢNH + 1 VIDEO 9:16
              </span>
              <h2 id={titleId}>{heading}</h2>
              <p title={subheading}>{subheading}</p>
            </div>
          </div>
          <button
            type="button"
            className="etsy-garment-pick-close"
            aria-label="Đóng bảng chọn mẫu áo"
            disabled={busy}
            onClick={onClose}
          >
            ×
          </button>
        </header>

        <div className="etsy-garment-pick-toolbar">
          <span>Chọn 1 hoặc nhiều mẫu áo · Xong trọn bộ trước mới chạy bộ kế tiếp</span>
          <div className="etsy-garment-pick-presets">
            <button
              type="button"
              className="etsy-garment-pick-preset"
              disabled={busy}
              onClick={selectAllAvailable}
            >
              Chọn tất cả ({options.filter(o => !lockedSet.has(o.code)).length})
            </button>
            <button
              type="button"
              className="etsy-garment-pick-preset"
              disabled={busy}
              onClick={resetDefault}
            >
              {mode === "append" ? "Chọn 1 mẫu" : "Mặc định (C1717)"}
            </button>
          </div>
        </div>

        <div className="etsy-garment-pick-body">
          <div className="etsy-garment-grid" role="group" aria-label="Danh sách 4 mẫu áo">
            {options.map(option => {
              const isLocked = lockedSet.has(option.code);
              const isSelected = isLocked || selected.includes(option.code);
              const seqIdx = fullSequence.findIndex(entry => entry.code === option.code);
              return (
                <button
                  type="button"
                  key={option.code}
                  data-garment-option={option.code}
                  role="checkbox"
                  aria-checked={isSelected}
                  disabled={busy || isLocked}
                  className={
                    "etsy-garment-card" +
                    (isSelected && !isLocked ? " is-selected" : "") +
                    (isLocked ? " is-locked" : "")
                  }
                  onClick={() => toggleCode(option.code)}
                >
                  <span className="etsy-garment-card-media">
                    <GarmentCardPreview option={option} />
                    <span className="etsy-garment-card-check" aria-hidden="true">
                      {isSelected ? "✓" : ""}
                    </span>
                  </span>
                  <span className="etsy-garment-card-info">
                    <span className="etsy-garment-card-topline">
                      <span className="etsy-garment-sku-badge">{option.code}</span>
                      {option.defaultSelected && mode !== "append" && (
                        <span className="etsy-garment-default-tag">Mặc định</span>
                      )}
                      {isLocked ? (
                        <span className="etsy-garment-order-tag is-locked">
                          Đã có · Bộ #{seqIdx + 1}
                        </span>
                      ) : isSelected && fullSequence.length > 1 ? (
                        <span className="etsy-garment-order-tag">Bộ #{seqIdx + 1}</span>
                      ) : null}
                    </span>
                    <strong className="etsy-garment-card-name">{option.label}</strong>
                    <span className="etsy-garment-card-subtitle">{option.subtitle}</span>
                    <span className="etsy-garment-card-deliverables">
                      {option.deliverables.images} ảnh Listing + {option.deliverables.videoCount} video {option.deliverables.videoAspect} + SEO
                    </span>
                  </span>
                </button>
              );
            })}
          </div>

          <div className="etsy-garment-sequence-box" aria-live="polite">
            <span className="etsy-garment-sequence-title">
              Thứ tự thực thi tuần tự trên Picked (đi theo bộ, xong từng bộ):
            </span>
            <div className="etsy-garment-sequence-steps">
              {fullSequence.map((entry, idx) => (
                <span key={entry.code} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  {idx > 0 && (
                    <span className="etsy-garment-sequence-arrow" aria-hidden="true">
                      →
                    </span>
                  )}
                  <span
                    className={
                      "etsy-garment-sequence-step" + (entry.locked ? " is-locked" : "")
                    }
                  >
                    {idx + 1}. {entry.code} (10 ảnh + 1 video 9:16)
                  </span>
                </span>
              ))}
            </div>
          </div>

          {error && (
            <p role="alert" className="etsy-garment-pick-error">
              {error}
            </p>
          )}
        </div>

        <footer className="etsy-garment-pick-footer">
          <span className="etsy-garment-pick-hint">
            Tách Design PNG dùng chung 1 lần · Từng bộ chạy đủ 10/10 ảnh rồi tạo video 9:16
          </span>
          <div className="etsy-garment-pick-actions">
            <button
              type="button"
              className="etsy-garment-pick-cancel"
              disabled={busy}
              onClick={onClose}
            >
              Hủy
            </button>
            <button
              ref={confirmRef}
              type="button"
              data-garment-pick-confirm="true"
              className="etsy-garment-pick-submit"
              disabled={busy || selected.length === 0}
              onClick={() => onConfirm(selected)}
            >
              {submitLabel}
            </button>
          </div>
        </footer>
      </section>
    </div>,
    document.body
  );
}
