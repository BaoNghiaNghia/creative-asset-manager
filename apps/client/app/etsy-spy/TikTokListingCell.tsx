import {useCallback, useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {garmentQuerySuffix, spyFetch, type GarmentCode, type Listing, type TikTokListingDraft, type TikTokListingView} from "./api";
import "./TikTokListingModalV4.css";
import {ListingIdeaPreflightPanel} from "./ListingIdeaPreflightPanel";
import {GarmentModalTabs, resolveActiveGarment, resolveGarmentBundles, resolveTargetGarments} from "./GarmentBundleBar";

const LABELS: Record<string, string> = {
  not_queued: "Chưa tạo", pending: "Đang chờ", retry: "Chờ retry",
  processing: "Đang tạo", needs_fact_check: "Cần duyệt",
  failed: "Tạo lỗi", cancelled: "Đã hủy",
};
const ACTIVE_STATUSES = ["pending", "retry", "processing"];
const MAX_PREVIEW_KEYWORDS = 3;

type ResearchRow = NonNullable<TikTokListingView["ytrends_keywords_preview"]>[number];
const COMPETITION = new Map([
  ["very_low", "Rất thấp"], ["low", "Thấp"], ["medium", "Trung bình"],
  ["high", "Cao"], ["very_high", "Rất cao"],
]);
const COMPETITION_ORDER = Array.from(COMPETITION.keys());

function competitionKey(value: string | null | undefined) {
  return value?.trim().toLowerCase().replace(/[ -]+/g, "_") ?? "";
}

function formatCompetition(value: string | null | undefined) {
  return COMPETITION.get(competitionKey(value)) ?? "—";
}

function verifiedKeyword(row: ResearchRow) {
  return row.status === "connected" && typeof row.listings === "number" &&
    Number.isFinite(row.listings) && row.listings >= 0 && Boolean(row.as_of_date);
}

function byCompetition(rows: ResearchRow[] | null = []) {
  return (rows ?? []).map(row => {
    const verified = verifiedKeyword(row);
    const key = verified ? competitionKey(row.competition) : "";
    const level = COMPETITION.has(key) ? key : null;
    const rank = level ? COMPETITION_ORDER.indexOf(level) : COMPETITION_ORDER.length;
    return {...row, listings: verified ? row.listings : null, competition: level, rank};
  }).sort((a, b) => a.rank - b.rank ||
    (a.competition && b.competition ? a.listings! - b.listings! : 0));
}

export function canQueueTikTokDraft(status: string | null | undefined): boolean {
  return !status || status === "not_queued" || status === "failed";
}

export function formatTikTokDraft(draft: TikTokListingDraft): string {
  return [
    "PRODUCT TITLE", draft.title,
    "PRODUCT DESCRIPTION", draft.description,
    "PRODUCT HIGHLIGHTS", ...draft.highlights.map((text, index) => (index + 1) + ". " + text),
    "SEARCH TERMS", draft.search_terms.join(", "),
  ].join("\n\n");
}

const EDITORIAL_HEADINGS = new Set([
  "Design Details", "Size & Fit", "Perfect Gift For", "Care Instructions",
]);

function EditorialDescription({value}: {value: string}) {
  return <div className="etsy-tiktok-editorial-description">
    {value.split(/\r?\n/).map((rawLine, index) => {
      const line = rawLine.trim();
      if (!line) return null;
      const heading = line.replace(/^\*\*/, "").replace(/\*\*:?$/, "").replace(/:$/, "");
      if (EDITORIAL_HEADINGS.has(heading)) {
        return <strong key={index} className="etsy-tiktok-editorial-heading">{heading}</strong>;
      }
      const bullet = line.match(/^[-*•]\s+(.+)$/);
      if (bullet) {
        return <p key={index} className="etsy-tiktok-editorial-bullet">{bullet[1]}</p>;
      }
      return <p key={index} className="etsy-tiktok-editorial-paragraph">{line}</p>;
    })}
  </div>;
}

function CopyField({label, value, count, richDescription = false}: {
  label: string; value: string; count?: string; richDescription?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  useEffect(() => { setCopied(false); setCopyError(false); }, [value]);
  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true); setCopyError(false);
    } catch {
      setCopied(false); setCopyError(true);
    }
  };
  return <section className="etsy-tiktok-copy-field">
    <div className="etsy-tiktok-copy-title"><strong>{label}</strong>
      {count && <span>{count}</span>}
      <button type="button" onClick={() => void onCopy()} disabled={!value}
        aria-label={"Copy " + label}>{copied ? "Đã copy" : "Copy"}</button>
    </div>
    <div className={"etsy-tiktok-copy-content" + (richDescription ? " is-editorial" : "")}>{richDescription && value
      ? <EditorialDescription value={value} /> : value || "—"}</div>
    {copyError && <p role="alert" className="etsy-tiktok-copy-error">
      Không thể sao chép tự động. Hãy chọn và copy văn bản.
    </p>}
  </section>;
}

export function TikTokListingCell({item, canManage, optimizerEnabled, onQueued, garmentCode, onSelectGarment, onDialogClose}: {
  onDialogClose?: () => void;
  item: Listing; canManage: boolean; optimizerEnabled: boolean; onQueued: () => void;
  garmentCode?: GarmentCode; onSelectGarment?: (sku: GarmentCode) => void;
}) {
  const [open, setOpen] = useState(Boolean(onDialogClose));
  const [localGarment, setLocalGarment] = useState<GarmentCode | null>(null);
  const [detail, setDetail] = useState<TikTokListingView | null>(null);
  const [loading, setLoading] = useState(false);
  const [queueing, setQueueing] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [researchExpanded, setResearchExpanded] = useState(true);
  const [researching, setResearching] = useState(false);
  const [error, setError] = useState("");
  const [copiedAll, setCopiedAll] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const queuedInDialog = useRef(false);

  const activeGarment = localGarment ?? garmentCode ?? resolveActiveGarment(item);
  useEffect(() => { setLocalGarment(null); }, [garmentCode, item.listingKey]);
  const detailRequest = useRef(0);
  const selectBundleGarment = (sku: GarmentCode) => {
    detailRequest.current++;
    setDetail(null);
    setLocalGarment(sku);
    onSelectGarment?.(sku);
  };
  const gQuery = garmentQuerySuffix(activeGarment);
  const multiGarment = resolveTargetGarments(item).length > 1;
  const activeBundle = resolveGarmentBundles(item).find(b => b.garmentCode === activeGarment);
  const listing = item.tiktokListingByGarment?.[activeGarment] ??
    (activeGarment === "C1717" ? item.tiktokListing : undefined);
  const status = listing?.status || "not_queued";
  // The Picked table already displays the Etsy product title. Use only
  // TikTok-specific search terms here; keep the full draft in the detail modal.
  const hasDraft = Boolean(listing?.title_preview?.trim()) || status === "needs_fact_check";
  const seoTerms = [...new Set((listing?.search_terms_preview ?? [])
    .filter((term): term is string => typeof term === "string")
    .map(term => term.trim()).filter(Boolean))].slice(0, MAX_PREVIEW_KEYWORDS);
  const researchRows = byCompetition(listing?.ytrends_keywords_preview).slice(0, MAX_PREVIEW_KEYWORDS);
  const previewRows = researchRows.length ? researchRows : seoTerms.map(keyword => ({
    keyword, status: "unavailable", listings: null, competition: null, as_of_date: null,
  }));
  const canGenerate = canManage && optimizerEnabled && canQueueTikTokDraft(status);
  const loadDetail = useCallback(async () => {
    const request = ++detailRequest.current;
    setLoading(true); setError("");
    try {
      const next = await spyFetch<TikTokListingView>(
        "/listings/" + encodeURIComponent(item.listingKey) + "/tiktok-listing" + gQuery);
      if (request !== detailRequest.current) return null;
      if (next.garmentCode && next.garmentCode !== activeGarment) throw new Error("Bản nháp không khớp mã áo");
      setDetail(next);
      return next;
    } catch (err) {
      if (request === detailRequest.current) setError(err instanceof Error ? err.message : "Không thể tải bản nháp");
      return null;
    } finally {
      if (request === detailRequest.current) setLoading(false);
    }
  }, [item.listingKey, gQuery, activeGarment]);
  const closeDialog = () => {
    detailRequest.current++;
    setDetail(null);
    setOpen(false);
    onDialogClose?.();
    if (queuedInDialog.current) {
      queuedInDialog.current = false;
      onQueued();
    }
  };

  useEffect(() => {
    if (!open) return;
    void loadDetail();
    const previousOverflow = document.body.style.overflow;
    const restoreFocus = document.activeElement instanceof HTMLElement &&
      document.activeElement !== document.body
      ? document.activeElement : triggerRef.current;
    document.body.style.overflow = "hidden";
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeDialog();
      } else if (event.key === "Tab") {
        const buttons = Array.from(dialogRef.current?.querySelectorAll<HTMLButtonElement>(
          "button:not([disabled])") ?? []);
        if (!buttons.length) return;
        const first = buttons[0];
        const last = buttons[buttons.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault(); last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault(); first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previousOverflow;
      restoreFocus?.focus();
    };
    // Opening/closing is the focus boundary; callback identities must not
    // repeatedly steal focus while the worker status refreshes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, loadDetail]);

  const enqueue = async () => {
    const currentStatus = (open && detail?.status) || status;
    if (!canManage || !optimizerEnabled || queueing || !canQueueTikTokDraft(currentStatus)) return;
    setQueueing(true); setError("");
    try {
      await spyFetch(
        "/listings/" + encodeURIComponent(item.listingKey) +
        (currentStatus === "failed" ? "/tiktok-listing/retry" : "/tiktok-listing/queue") + gQuery,
        {method: "POST"});
      if (open) {
        // Refresh the parent row only when the dialog closes; otherwise a
        // table fetch unmounts the dialog before the result/status can be read.
        queuedInDialog.current = true;
        await loadDetail();
      } else {
        onQueued();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể thêm vào hàng đợi");
      if (!open) setOpen(true);
    } finally {
      setQueueing(false);
    }
  };

  useEffect(() => {
    if (!open || !detail || !ACTIVE_STATUSES.includes(detail.status)) return;
    const timer = window.setTimeout(() => void loadDetail(), 12000);
    return () => window.clearTimeout(timer);
  }, [open, detail, loadDetail]);

  // Keep the previous draft as a fallback while a new job is in progress,
  // without displaying review/status banners or adding a history switch.
  const result = detail?.result ?? detail?.previous_draft;
  const metrics = result?.metrics;
  const evidence = result?.ytrends_evidence;
  const keywordRows = byCompetition(evidence?.keywords);
  const verifiedKeywords = keywordRows.filter(row => row.listings !== null).length;

  const detailStatus = detail?.status || status;
  const regenerate = async () => {
    if (!canManage || !optimizerEnabled || !detail?.can_regenerate ||
        detailStatus !== "needs_fact_check" || regenerating || queueing) return;
    setRegenerating(true); setError("");
    try {
      await spyFetch<TikTokListingView>(
        "/listings/" + encodeURIComponent(item.listingKey) + "/tiktok-listing/regenerate" + gQuery,
        {method: "POST"});
      queuedInDialog.current = true;
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tạo lại bản nháp");
    } finally {
      setRegenerating(false);
    }
  };
  const refreshResearch = async () => {
    if (!canManage || !result || detailStatus !== "needs_fact_check" || researching) return;
    const request = ++detailRequest.current;
    setResearching(true); setError("");
    try {
      const next = await spyFetch<TikTokListingView>(
        "/listings/" + encodeURIComponent(item.listingKey) + "/tiktok-listing/ytrends/refresh" + gQuery,
        {method: "POST"});
      if (request === detailRequest.current) setDetail(next);
    } catch (err) {
      if (request === detailRequest.current) setError(err instanceof Error ? err.message : "YTrends chưa sẵn sàng");
    } finally {
      setResearching(false);
    }
  };
  const copyAll = async () => {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(formatTikTokDraft(result));
      setCopiedAll(true); setError("");
    } catch {
      setError("Không thể sao chép tự động. Hãy copy từng trường.");
    }
  };

  return <>
    {!onDialogClose && <td className="etsy-tiktok-listing-cell">
    <div className="etsy-tiktok-cell-stack">
      <button type="button" className={"etsy-tiktok-listing-open" +
        (hasDraft || previewRows.length > 0 ? " has-preview" : " is-empty")} ref={triggerRef}
        title={researchRows.length ? "YTrends · Etsy: từ khóa / số sản phẩm / mức cạnh tranh"
          : seoTerms.length ? "Search terms TikTok: " + seoTerms.join(" · ") : "Mở bản nháp TikTok SEO"}
        aria-label={"Mở TikTok SEO cho " + item.pageTitle}
        onClick={() => setOpen(true)}>
        {hasDraft || previewRows.length > 0 ? <>
          {previewRows.length > 0 ? <span className="etsy-tiktok-term-list">
            {previewRows.map(row => {
              const verified = row.listings !== null;
              const level = row.competition;
              return <span className="etsy-tiktok-term-row" key={row.keyword}>
                <span className="etsy-tiktok-term" title={row.keyword}>{row.keyword}</span>
                <span className="etsy-tiktok-term-count" title={verified ? "Sản phẩm Etsy · " + row.as_of_date : "Chưa có số liệu xác minh"}>
                  {verified ? row.listings!.toLocaleString("vi-VN") : "—"}
                </span>
                <span className={level ? "etsy-tiktok-competition is-" + level : "etsy-tiktok-muted"}
                  title={level ? "Mức cạnh tranh Etsy · " + formatCompetition(level) : "Chưa xác định"}>
                  {formatCompetition(level)}
                </span>
              </span>;
            })}
          </span> : <span className="etsy-tiktok-empty-preview">
            Mở để xem nội dung SEO
          </span>}
        </> : <span className="etsy-tiktok-empty-preview">
          {ACTIVE_STATUSES.includes(status) ? "Đang tạo nội dung SEO…"
            : status === "failed" ? "Chưa tạo được nội dung SEO"
            : multiGarment && activeBundle?.state === "queued" ? `Chờ bộ trước (${activeGarment})`
            : "Chưa có bản nháp SEO"}
        </span>}
        {multiGarment && <span className="etsy-sku-inline-chip">{activeGarment}</span>}
        {status !== "needs_fact_check" && status !== "not_queued" &&
          <span className="etsy-tiktok-preview-footer">
            <span className={"etsy-tiktok-state is-" + status}>
              {LABELS[status] || status}
            </span>
          </span>}
      </button>
      {canGenerate && <button type="button" className="etsy-tiktok-queue-action"
        disabled={queueing} onClick={() => void enqueue()}
        aria-label={(status === "failed" ? "Retry TikTok SEO cho " : "Tạo TikTok SEO cho ") + item.pageTitle}>
        {queueing ? "Đang gửi…" : status === "failed" ? "Thử lại" : "Tạo SEO"}
      </button>}
      {!optimizerEnabled && <span className="etsy-tiktok-offline">Worker đang tắt</span>}
    </div>
    </td>}
    {open && typeof document !== "undefined" && createPortal(
      <div className="etsy-tiktok-dialog-backdrop" onClick={closeDialog}>
        <section className="etsy-tiktok-dialog" role="dialog" aria-modal="true"
          aria-label={"TikTok listing for " + item.pageTitle} ref={dialogRef}
          onClick={event => event.stopPropagation()}>
          <div className="etsy-tiktok-dialog-header">
            <div>
              <strong>TikTok Shop US <span className="etsy-tiktok-title-divider">/</span> Listing Optimizer</strong>
              <small title={item.pageTitle}>{item.pageTitle}</small>
            </div>
            <button type="button" ref={closeRef} aria-label="Close TikTok listing"
              onClick={closeDialog}>×</button>
          </div>
          <GarmentModalTabs item={item} activeGarment={activeGarment} onSelect={selectBundleGarment} />
          <div className="etsy-tiktok-dialog-body">
            <ListingIdeaPreflightPanel key={item.listingKey + ":" + activeGarment} listingKey={item.listingKey} canManage={canManage} garmentCode={activeGarment}/>
            {loading && <p role="status" className="etsy-tiktok-loading">Đang cập nhật trạng thái…</p>}
            {result ? <>
              {evidence && <section className="etsy-tiktok-research" aria-label="Nghiên cứu Etsy từ YTrends">
                <div className="etsy-tiktok-research-heading">
                  <div>
                    <span className="etsy-tiktok-section-eyebrow">DỮ LIỆU THỊ TRƯỜNG · ETSY</span>
                    <h3>1. YTrends Keyword Research</h3>
                  </div>
                  <div className="etsy-tiktok-research-tools">
                    {keywordRows.length > 0 && <span className="etsy-tiktok-research-count">
                      {verifiedKeywords}/{keywordRows.length} từ khóa có số liệu
                    </span>}
                    <button type="button" className="etsy-tiktok-text-button"
                      onClick={() => setResearchExpanded(value => !value)}
                      aria-expanded={researchExpanded}>
                      {researchExpanded ? "Thu gọn" : "Xem chi tiết"}
                    </button>
                  </div>
                </div>
                {researchExpanded && <>
                  {keywordRows.length ? <div className="etsy-tiktok-keyword-scroll">
                    <table className="etsy-tiktok-keyword-table">
                      <thead><tr><th scope="col">Từ khóa</th><th scope="col">Sản phẩm Etsy</th><th scope="col">Mức cạnh tranh</th></tr></thead>
                      <tbody>{keywordRows.map((row, index) =>
                        <tr key={row.keyword + index}>
                          <td className="etsy-tiktok-keyword-name">{row.keyword}</td>
                          <td>{row.listings == null
                            ? <span className="etsy-tiktok-muted">Chưa có số liệu</span>
                            : row.listings.toLocaleString("vi-VN")}</td>
                          <td><span className={row.competition
                            ? "etsy-tiktok-competition is-" + row.competition
                            : "etsy-tiktok-muted"}>
                            {formatCompetition(row.competition)}</span></td>
                        </tr>)}</tbody>
                    </table>
                  </div> : <p className="etsy-tiktok-research-empty">
                    Chưa có bảng từ khóa. Cụm từ đang nghiên cứu: <strong>{evidence.query || "Chưa có"}</strong>.
                  </p>}
                  {keywordRows.length > 0 && verifiedKeywords === 0 && <p
                    role="status" className="etsy-tiktok-research-source-state">
                    {evidence.status === "no_data"
                      ? "YTrends đã phản hồi nhưng không có số liệu cho các từ khóa này trong tập Etsy được lập chỉ mục."
                      : "Đây là từ khóa đề xuất, chưa phải số liệu Etsy xác minh. YTrends đang không trả số liệu hợp lệ; hệ thống không tự tạo số liệu."}
                  </p>}
                  <p className="etsy-tiktok-seo-guide"><strong>Gợi ý sử dụng:</strong> Ưu tiên từ khóa
                    khớp thiết kế và đúng loại áo. Số sản phẩm ít không đồng nghĩa với nhu cầu tìm kiếm cao.</p>
                </>}
                <div className="etsy-tiktok-research-footnote">
                  <span>Nguồn: YTrends MCP · Etsy</span>
                  {evidence.last_checked_at && <span>Kiểm tra lại: {new Date(evidence.last_checked_at).toLocaleString("vi-VN")}</span>}
                  {evidence.last_refresh_status === "unavailable" && <span>YTrends tạm lỗi — đã giữ số liệu xác minh trước đó</span>}
                  <span>Dữ liệu: {evidence.as_of_date || "Chưa xác định"}
                    {evidence.median_data_age_days != null
                      ? " · Tuổi dữ liệu trung vị " + evidence.median_data_age_days + " ngày" : ""}</span>
                  {keywordRows.length === 0 && evidence.total_listings != null && <span>
                    {evidence.total_listings.toLocaleString("vi-VN")} listings
                    {evidence.total_sellers != null ? " · " + evidence.total_sellers.toLocaleString("vi-VN") + " sellers" : ""}
                    {evidence.competition_level ? " · Cạnh tranh: " + formatCompetition(evidence.competition_level) : ""}
                  </span>}
                </div>
                <small>Đây là tập dữ liệu Etsy được lập chỉ mục, không phải số liệu TikTok Shop.</small>
              </section>}
              <div className="etsy-tiktok-section-heading" id="etsy-tiktok-copy-heading">
                <div><span className="etsy-tiktok-section-eyebrow">BẢN NHÁP NIÊM YẾT</span>
                  <h3>2. Nội dung TikTok Shop</h3></div>
                <small>Kiểm tra và copy từng trường trước khi đăng</small>
              </div>
              <CopyField label="Product Title" value={result.title}
                count={metrics ? metrics.title_characters + " / 200 ký tự" : undefined} />
              <CopyField label="Product Description" value={result.description}
                richDescription
                count={metrics ? metrics.description_words + " words · " +
                  metrics.description_characters + " ký tự" : undefined} />
              <CopyField label={result.skill_version === "tiktok-us-buyer-pain-points-20261112-v6"
                ? "Product Highlights · Buyer Pain Points V2" : "Product Highlights"}
                value={result.highlights.map((v, i) => (i + 1) + ". " + v).join("\n")}
                count={metrics ? metrics.highlights_count + " mục · " +
                  metrics.highlights_characters_total + " / 1500" : undefined} />
              <CopyField label="Search Terms" value={result.search_terms.join(", ")}
                count={metrics ? metrics.search_terms_count + " cụm · " +
                  metrics.search_terms_joined_characters + " / 250" : undefined} />
            </> : !loading && <p className="etsy-tiktok-empty-state">
              {ACTIVE_STATUSES.includes(detailStatus)
                ? "Đang xử lý bản nháp. Trạng thái sẽ được cập nhật tự động."
                : "Chưa có bản nháp. Chọn Tạo listing để đưa vào hàng đợi Gemini."}
            </p>}
            {detail?.error_code && <p className="etsy-tiktok-copy-notice">
              Job error: {detail.error_code}. Retry thủ công tối đa 2 lần.
            </p>}
            {error && <p role="alert" className="etsy-error">{error}</p>}
          </div>
          <div className="etsy-tiktok-dialog-actions">
            {result && <button type="button" className="etsy-tiktok-copy-all"
              onClick={() => void copyAll()}>{copiedAll ? "Đã copy tất cả" : "Copy tất cả"}</button>}
            {canManage && detail?.enabled && canQueueTikTokDraft(detailStatus) &&
              <button type="button" className="etsy-tiktok-dialog-run" disabled={queueing || loading}
                onClick={() => void enqueue()}>{queueing ? "Đang gửi…" :
                  detailStatus === "failed" ? "Retry failed draft" : "Run listing skill"}</button>}
            {canManage && detail?.enabled && detail.can_regenerate &&
              detailStatus === "needs_fact_check" &&
              <button type="button" className="etsy-tiktok-dialog-run"
                disabled={regenerating || researching || queueing || loading}
                onClick={() => void regenerate()}>
                {regenerating ? "Đang tạo job…" : "Tạo lại với Codex + YTrends"}
              </button>}
            {canManage && detail?.enabled && detail?.result && detailStatus === "needs_fact_check" &&
              <button type="button" disabled={researching || regenerating || loading}
                onClick={() => void refreshResearch()}>
                {researching ? "Đang lấy YTrends…" : "Cập nhật YTrends"}
              </button>}
            <button type="button" onClick={() => void loadDetail()} disabled={loading}>Làm mới</button>
            <button type="button" onClick={closeDialog}>Đóng</button>
          </div>
        </section>
      </div>, document.body)}
  </>;
}