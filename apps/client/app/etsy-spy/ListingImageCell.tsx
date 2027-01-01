import { memo, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, MouseEvent as ReactMouseEvent } from "react";
import { createPortal } from "react-dom";
import { garmentQuerySuffix, spyFetch, type GarmentCode, type Listing, type ListingImageBadge, type ListingImageGallery, type ListingImageOutput, type ListingImageRerun, type ListingImageGenerationSource, type GarmentColorObservation, type GarmentColorDisplay, type SmsColorChoice, type TikTokListingView } from "./api";
import { formatTikTokDraft } from "./TikTokListingCell";
import { EtsyDeferredImage } from "./EtsyDeferredImage";
import { previewUrl, ReviewViewer } from "./ImageProgress";
import { GarmentModalTabs, isGarmentCode, resolveGarmentBundles, resolveTargetGarments } from "./GarmentBundleBar";
import "./ListingImageCell.css";

type MediaSet = ListingImageBadge & { garmentCode: GarmentCode };

export function savedMediaSets(item: Listing, targets: GarmentCode[]): MediaSet[] {
  // Listing summaries carry all thumbnails. Never fetch a gallery for each row.
  const saved = new Map<GarmentCode, MediaSet>();
  const validCount = (count: number) => Number.isSafeInteger(count) && count > 0 && count <= 1000;
  for (const badge of item.listingImages ?? []) {
    const code = badge.garmentCode;
    if (isGarmentCode(code) && validCount(badge.count)) {
      const existing = saved.get(code);
      if (!existing || (!existing.mainThumbnailUrl && (badge.mainThumbnailUrl ||
          (!existing.previewThumbnailUrl && badge.previewThumbnailUrl)))) {
        saved.set(code, { ...badge, garmentCode: code });
      }
    }
  }
  for (const bundle of item.garmentBundles ?? []) {
    const { garmentCode, imageCount, previewThumbnailUrl } = bundle;
    if (!isGarmentCode(garmentCode) || !validCount(imageCount)) continue;
    const badge = saved.get(garmentCode);
    if (!badge?.mainThumbnailUrl && !badge?.previewThumbnailUrl) {
      saved.set(garmentCode, { garmentCode, count: imageCount, ...badge, previewThumbnailUrl: previewThumbnailUrl || undefined });
    }
  }
  // Match the bundle bar and keep legacy saved sets without a target entry.
  const order = new Set([...targets, ...saved.keys()]);
  return Array.from(order).flatMap(code => saved.get(code) ?? []);
}

const imageSelectionKey = (image: ListingImageOutput) =>
  image.packId + ":" + image.slot + ":" + image.sha256;

const sourceLabel = (source?: ListingImageGenerationSource) =>
  source === "extension" ? "Extension" : source === "muse" ? "Muse" : "Chưa rõ nguồn";

function GarmentTag({ code }: { code: string }) {
  return <span className="etsy-listing-image-garment" aria-hidden="true">{code}</span>;
}

function GarmentColorBadge({ observation, metadata, display, full = false }: {
  observation?: GarmentColorObservation | null;
  metadata?: ListingImageOutput["colorMetadata"];
  display?: GarmentColorDisplay;
  full?: boolean;
}) {
  const validHex = (hex?: string | null) => hex && /^#[0-9a-f]{6}$/i.test(hex) ? hex.toUpperCase() : undefined;
  if (display) {
    if (display.status === "not_applicable") return null;
    const swatch=validHex(display.hex);
    const label=display.name ? (display.status==="candidate"?"≈ ":"")+display.name : "Chọn màu";
    const hint=({verified:"Đã xác nhận",planned:"Màu theo plan, chưa xác minh độc lập",
      candidate:"Màu đề xuất",mismatch:"CV khác màu plan, cần đối chiếu",review:"Chưa đủ bằng chứng",not_applicable:"Infographic"})[display.status];
    const compact=display.status==="verified"?"✓":display.status==="candidate"?"≈":
      display.status==="mismatch"?"!":display.status==="review"?"?":"";
    const title=label+" · "+hint+(display.suggestions.length?" · Gợi ý: "+display.suggestions.map(c=>c.name).join(" / "):"");
    return <span className={"etsy-garment-color is-"+display.status+(full?" is-full":"")}
      data-color-status={display.status} data-observed-hex={swatch} title={title} aria-label={title}>
      <span className="etsy-garment-color-dot" style={{backgroundColor:swatch||"#9ca3af"}} aria-hidden="true"/>
      <span className="etsy-garment-color-label">{full?label+(display.status==="mismatch"?" !":display.status==="verified"?" ✓":""):compact}</span>
    </span>;
  }
  const verified = metadata?.color_source === "operator_verified" ? metadata.color_name : null;
  const status = verified ? "verified" : observation?.status || "missing";
  if (status === "missing" || status === "not_applicable") return null;
  const swatch = validHex(observation?.observed_hex);
  const nearest = (Array.isArray(observation?.alternatives) ? observation.alternatives : [])
    .filter(c => typeof c.name === "string" && c.name.trim() && validHex(c.hex)).slice(0, 3);
  const candidate = status === "candidate" ? observation?.candidate_name : null;
  const label = verified || (candidate ? "≈ " + candidate : nearest.length ? "? " + nearest[0].name : "? " + (swatch || "Chưa rõ màu"));
  const tooltip = [verified ? "Màu đã xác minh: " + verified : label,
    swatch ? "HEX: " + swatch : null,
    nearest.length ? "Gần nhất: " + nearest.map(c => c.name).join(" / ") : null,
    observation ? "Nguồn: " + (observation.input_source === "original" ? "PNG gốc" : "Backfill thumbnail") : null,
    observation ? "Điểm bằng chứng: " + Math.round(observation.confidence * 100) + "/100" : null,
    metadata?.color_name && !verified ? "Màu dự kiến: " + metadata.color_name : null,
    !verified ? "Chưa xác minh màu SKU SMS" : null
  ].filter(Boolean).join(" · ");
  return <span className={"etsy-garment-color is-" + status + (full ? " is-full" : "")}
    data-color-status={status} data-observed-hex={swatch} title={tooltip} aria-label={tooltip}>
    <span className="etsy-garment-color-dot" style={{ backgroundColor: swatch || "#9ca3af" }} aria-hidden="true" />
    <span className="etsy-garment-color-label">{full ? label : verified ? "✓" : candidate ? "≈" : "?"}</span>
  </span>;
}

function ImageColorSelector({image,garment,listingKey,onSaved}: {
  image: ListingImageOutput; garment: string; listingKey: string;
  onSaved: (display:GarmentColorDisplay)=>void;
}) {
  const [editing,setEditing]=useState(false);
  const [choices,setChoices]=useState<SmsColorChoice[]>([]);
  const [choice,setChoice]=useState(image.colorDisplay?.name||"");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{
    if (!editing) return;
    let active=true;
    void spyFetch<{colors:SmsColorChoice[]}>("/listing-image-colors/"+garment)
      .then(result=>{if(active)setChoices(result.colors);})
      .catch(()=>{if(active)setError("Không tải được bảng màu SMS");});
    return ()=>{active=false;};
  },[editing,garment]);
  const save=async()=>{
    if(!choice||busy||!image.colorDisplay)return;
    setBusy(true);setError("");
    try {
      const result=await spyFetch<{colorDisplay:GarmentColorDisplay}>(
        "/listings/"+listingKey+"/listing-images/"+image.packId+"/"+image.slot+"/color",{
          method:"POST",body:JSON.stringify({confirm:true,color_name:choice,
            output_sha256:image.sha256,expected_color_revision:image.colorDisplay.revision})});
      onSaved(result.colorDisplay);setEditing(false);
    } catch(e) {setError(e instanceof Error?e.message:"Không lưu được màu");}
    finally {setBusy(false);}
  };
  if(!image.colorDisplay||image.colorDisplay.status==="not_applicable")return null;
  return <div className="etsy-image-color-editor">
    {!editing ? <button type="button" className="etsy-image-color-edit-button" onClick={()=>setEditing(true)}>
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
        <path d="m3 21 5-1L21 7l-4-4L4 16zM14 6l4 4" />
      </svg>
      Sửa màu
    </button> : <>
      <select aria-label="Màu áo SMS" value={choice} disabled={busy} onChange={e=>setChoice(e.target.value)}>
        <option value="">Chọn màu áo SMS</option>
        {choices.map(c=><option key={c.name} value={c.name}>{c.name}</option>)}
      </select>
      {choices.find(c=>c.name===choice)?.hex && <span className="etsy-garment-color-dot"
        style={{backgroundColor:choices.find(c=>c.name===choice)?.hex||undefined}}/>}
      {choices.find(c=>c.name===choice)?.referenceUrl && <a target="_blank" rel="noopener noreferrer"
        href={choices.find(c=>c.name===choice)?.referenceUrl||undefined}>Ảnh mẫu SMS</a>}
      <button type="button" disabled={busy||!choice||!choices.some(c=>c.name===choice)} onClick={()=>void save()}>Lưu</button>
      <button type="button" disabled={busy} onClick={()=>{setEditing(false);setError("");}}>Hủy</button>
      {image.colorDisplay.suggestions?.length>0 && <span className="etsy-image-color-suggestions">
        Gợi ý: {image.colorDisplay.suggestions.map(c=><button type="button" key={c.name}
          disabled={busy} onClick={()=>setChoice(c.name)}>{c.name}</button>)}
      </span>}
    </>}
    {error&&<span role="alert">{error}</span>}
  </div>;
}

type Props = {
  item: Listing;
  garmentCode?: GarmentCode;
  onSelectGarment?: (sku: GarmentCode) => void;
  sourceSort?: "muse" | "extension" | "recent";
  onPreviewStart?: () => void;
  canDelete?: boolean;
  onImageDeleted?: () => void;
  renderSets?: (open: (code: GarmentCode) => void) => React.ReactNode;
  overview?: boolean;
};

// A missing WebP conversion must not trigger an original 1254px+ PNG fetch.
// Use the already saved 192px thumbnail as the fail-safe visual fallback.
function ListingReviewPreview({ image, transform }: { image: ListingImageOutput; transform?: string }) {
  const [fallback, setFallback] = useState(false);
  const initial = image.previewUrl || image.thumbnailUrl;
  const source = fallback ? image.thumbnailUrl : initial;
  return <img src={source} alt={"Ảnh review " + image.slot + " của Listing Image"}
    data-review-quality={fallback ? "thumbnail" : image.previewUrl ? "webp" : "thumbnail"}
    decoding="async" loading="eager" draggable={false} style={{ transform }}
    onError={() => { if (!fallback && initial !== image.thumbnailUrl) setFallback(true); }} />;
}

type ImageZoom = { scale: number; x: number; y: number };
const FIT_ZOOM: ImageZoom = { scale: 1, x: 0, y: 0 };
const MAX_ZOOM = 5;
const constrainOffset = (position: number, scale: number, extent: number) => {
  const limit = Math.max(0, (scale - 1) * extent / 2);
  return Math.max(-limit, Math.min(limit, position));
};

/** Zoom on the preview only: wheel anchors the pixel under the cursor.
 * The middle mouse button resets to fit; switching images remounts the view.
 * Using a non-passive native listener avoids Chrome's passive React wheel trap.
 */
function ListingZoomPreview({ image, garmentCode, children }: {
  image: ListingImageOutput; garmentCode: string; children?: React.ReactNode;
}) {
  const frameRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{
    pointerId: number; originX: number; originY: number;
    startX: number; startY: number; moved: boolean;
  } | null>(null);
  const suppressClickRef = useRef(false);
  const [zoom, setZoom] = useState<ImageZoom>(FIT_ZOOM);
  const [dragging, setDragging] = useState(false);
  const resetZoom = () => {
    dragRef.current = null;
    suppressClickRef.current = false;
    setDragging(false);
    setZoom(FIT_ZOOM);
  };

  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;
    const zoomOnWheel = (event: WheelEvent) => {
      event.preventDefault();
      event.stopPropagation();
      const rect = frame.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0 || !Number.isFinite(event.deltaY)) return;
      const delta = event.deltaMode === 1 ? event.deltaY * 16 :
        event.deltaMode === 2 ? event.deltaY * rect.height : event.deltaY;
      const cursorX = event.clientX - rect.left - rect.width / 2;
      const cursorY = event.clientY - rect.top - rect.height / 2;
      setZoom(previous => {
        const nextScale = Math.max(1, Math.min(MAX_ZOOM,
          previous.scale * Math.exp(-delta * 0.0018)));
        if (nextScale === previous.scale) return previous;
        if (nextScale <= 1.001) return FIT_ZOOM;
        const ratio = nextScale / previous.scale;
        return {
          scale: nextScale,
          x: constrainOffset(cursorX - (cursorX - previous.x) * ratio, nextScale, rect.width),
          y: constrainOffset(cursorY - (cursorY - previous.y) * ratio, nextScale, rect.height),
        };
      });
    };
    frame.addEventListener("wheel", zoomOnWheel, { passive: false });
    return () => frame.removeEventListener("wheel", zoomOnWheel);
  }, []);

  const onPointerDown = (event: ReactPointerEvent<HTMLAnchorElement>) => {
    if (event.button === 1) {
      event.preventDefault();
      resetZoom();
      return;
    }
    if (event.button !== 0 || zoom.scale <= 1) return;
    event.preventDefault();
    dragRef.current = {
      pointerId: event.pointerId, originX: event.clientX, originY: event.clientY,
      startX: zoom.x, startY: zoom.y, moved: false,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setDragging(true);
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLAnchorElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    event.preventDefault();
    const dx = event.clientX - drag.originX;
    const dy = event.clientY - drag.originY;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    const rect = frameRef.current?.getBoundingClientRect();
    if (!rect) return;
    setZoom(previous => ({
      ...previous,
      x: constrainOffset(drag.startX + dx, previous.scale, rect.width),
      y: constrainOffset(drag.startY + dy, previous.scale, rect.height),
    }));
  };
  const onPointerEnd = (event: ReactPointerEvent<HTMLAnchorElement>) => {
    if (!dragRef.current || event.pointerId !== dragRef.current.pointerId) return;
    suppressClickRef.current = dragRef.current.moved;
    dragRef.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture?.(event.pointerId))
      event.currentTarget.releasePointerCapture(event.pointerId);
  };
  const onAuxClick = (event: ReactMouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 1) return;
    event.preventDefault(); // Never open the PNG on middle click.
    event.stopPropagation();
    resetZoom();
  };

  return <div className="etsy-listing-image-review-frame" ref={frameRef}
    data-zoom-scale={zoom.scale.toFixed(3)}>
    <a className={"etsy-listing-image-fullsize" +
      (zoom.scale > 1 ? " is-zoomed" : "") + (dragging ? " is-dragging" : "")}
      href={image.originalUrl}
      target="_blank" rel="noopener noreferrer" title="Mở PNG gốc"
      aria-label={"Mở PNG gốc " + garmentCode + " ảnh " + image.slot + " · " + sourceLabel(image.generationSource)}
      onPointerDown={onPointerDown} onPointerMove={onPointerMove}
      onPointerUp={onPointerEnd} onPointerCancel={onPointerEnd}
      onMouseDown={event => { if (event.button === 1) { event.preventDefault(); resetZoom(); } }}
      onAuxClick={onAuxClick}
      onDragStart={event => event.preventDefault()}
      onClick={event => {
        if (suppressClickRef.current) {
          event.preventDefault();
          suppressClickRef.current = false;
        }
      }}>
      <ListingReviewPreview image={image}
        transform={`translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.scale})`} />
      <span className="etsy-listing-image-open-icon" aria-hidden="true">↗</span>
      {garmentCode && <GarmentTag code={garmentCode} />}
    </a>
    <GarmentColorBadge observation={image.colorObservation} metadata={image.colorMetadata} display={image.colorDisplay} full />
    {children}
  </div>;
}

// Reopening a gallery should reuse immutable, SHA-versioned metadata.
// Deletion and changed Listing Image badges explicitly invalidate this cache.
const GALLERY_CACHE_MS = 15_000;
const GALLERY_POLL_MS = 15_000;

// Order whole packs by the latest saved receipt, not by Scout date or
// the order in which the old Extension and Muse packs were inserted.
function savedAt(image: ListingImageOutput) {
  return Date.parse(image.savedAt || "") || 0;
}
function orderedPacks(images: ListingImageOutput[], source?: "muse" | "extension" | "recent") {
  const groups = new Map<string, ListingImageOutput[]>();
  for (const image of images) {
    const group = groups.get(image.packId) || [];
    group.push(image);
    groups.set(image.packId, group);
  }
  const score = (group: ListingImageOutput[]) => {
    const matching = source && source !== "recent" ? group.filter(image => image.generationSource === source) : group;
    return {match: matching.length > 0, recent: Math.max(0, ...(matching.length ? matching : group).map(savedAt))};
  };
  return Array.from(groups.entries()).sort((a,b) => {
    const x=score(a[1]), y=score(b[1]);
    return Number(y.match)-Number(x.match) || y.recent-x.recent;
  });
}
function preferredGalleryImage(gallery: ListingImageGallery, source?: "muse" | "extension" | "recent", preferredGarment?: GarmentCode, strictGarment = false) {
  const scopedGroup = preferredGarment
    ? gallery.groups.find(group => group.garmentCode === preferredGarment)
    : undefined;
  if (strictGarment && preferredGarment && (!scopedGroup || scopedGroup.images.length === 0)) {
    return null;
  }
  const images = (scopedGroup ? scopedGroup.images : gallery.groups.flatMap(group => group.images));
  if (!source) {
    if (scopedGroup && scopedGroup.images.length > 0) {
      return scopedGroup.images.find(image => image.slot === 1) ||
        [...scopedGroup.images].sort((a, b) => a.slot - b.slot)[0] || null;
    }
    // Keep the normal table's historical C1717 Main preference.
    return gallery.groups.find(group => group.garmentCode === "C1717")
      ?.images.find(image => image.slot === 1) || gallery.groups.flatMap(g => g.images)[0] || null;
  }
  const pack = orderedPacks(images, source)[0]?.[1] || [];
  const matching = source === "recent" ? pack : pack.filter(image => image.generationSource === source);
  const candidates = matching.length ? matching : pack;
  return candidates.find(image => image.slot === 1) ||
    [...candidates].sort((a,b)=>a.slot-b.slot)[0] || null;
}
type GalleryCache = { identity: string; until: number; value: ListingImageGallery };

const SEO_ACTIVE = new Set(["pending", "retry", "processing"]);
const SEO_STATUS: Record<string, string> = {
  not_queued: "Chưa tạo", pending: "Đang chờ", retry: "Đang thử lại",
  processing: "Đang tạo",
  failed: "Tạo lỗi", cancelled: "Đã hủy",
};

/** Render the existing TikTok listing draft, never an invented SEO draft.
 * Detail is fetched only after this gallery is opened, not on Picked rows.
 */
function TikTokSeoAside({ item, garmentCode }: { item: Listing; garmentCode?: GarmentCode }) {
  const [detail, setDetail] = useState<TikTokListingView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  type CopyField = "title" | "terms" | "draft";
  const [copied, setCopied] = useState<CopyField | null>(null);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(null), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);
  const [copyError, setCopyError] = useState(false);
  const sku = garmentCode || "C1717";
  const gQuery = garmentQuerySuffix(sku);
  const rowSeo = item.tiktokListingByGarment?.[sku] ?? (sku === "C1717" ? item.tiktokListing : undefined);
  const hasDetail = Boolean(rowSeo && (rowSeo.status !== "not_queued" ||
    rowSeo.title_preview || rowSeo.search_terms_preview?.length));

  useEffect(() => {
    setDetail(null);
    if (!hasDetail) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void spyFetch<TikTokListingView>(
      "/listings/" + encodeURIComponent(item.listingKey) + "/tiktok-listing" + gQuery,
      { signal: controller.signal },
    ).then(result => {
      if (!controller.signal.aborted) setDetail(result);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(
        reason instanceof Error ? reason.message : "Không thể tải TikTok SEO");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [item.listingKey, gQuery, hasDetail, retry]);

  const status = detail?.status || rowSeo?.status || "not_queued";
  useEffect(() => {
    if (!hasDetail || !SEO_ACTIVE.has(status)) return;
    const timer = window.setTimeout(() => setRetry(value => value + 1), 15_000);
    return () => window.clearTimeout(timer);
  }, [hasDetail, status, retry]);

  const draft = detail?.result || detail?.previous_draft;
  const title = draft?.title?.trim() || rowSeo?.title_preview?.trim() || "";
  const terms = [...new Set((draft?.search_terms || rowSeo?.search_terms_preview || [])
    .filter((value): value is string => typeof value === "string")
    .map(value => value.trim()).filter(Boolean))];
  const description = draft?.description?.trim() || "";
  const onCopy = async (field: CopyField) => {
    if (!draft) return;
    const value = field === "draft" ? formatTikTokDraft(draft)
      : field === "title" ? draft.title.trim() : terms.join(", ");
    try {
      await navigator.clipboard.writeText(value);
      setCopied(field);
      setCopyError(false);
    } catch {
      setCopied(null);
      setCopyError(true);
    }
  };
  const copyIcon = (field: CopyField) => (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" aria-hidden="true">
      {copied === field ? <path d="m4 12 5 5L20 6"/> : <>
        <rect x="8" y="8" width="13" height="13" rx="2"/>
        <path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9a1 1 0 0 0 1 1h1"/>
      </>}
    </svg>
  );
  const copyField = (field: "title" | "terms", label: string) => (
    <button type="button" className="etsy-listing-image-copy-field" title={label}
      aria-label={copied === field ? "Đã sao chép" : label} onClick={() => void onCopy(field)}>
      {copyIcon(field)}
    </button>
  );

  return <aside className="etsy-listing-image-seo" aria-label="TikTok SEO">
    <div className="etsy-listing-image-seo-topline">
      <span>TikTok Shop · SEO</span>
      {status !== "needs_fact_check" && <span
        className="etsy-listing-image-seo-state" data-seo-status={status}>
        {SEO_STATUS[status] || status}
      </span>}
    </div>
    {title ? <section className="etsy-listing-image-seo-section is-title">
      <h4>Tiêu đề sản phẩm
        {draft?.title?.trim() && copyField("title", "Sao chép tiêu đề")}
      </h4>
      <h3>{title}</h3>
    </section> : <div className="etsy-listing-image-seo-empty">
      <strong>Chưa có bản nháp TikTok SEO</strong>
      <p>{SEO_ACTIVE.has(status) ? "Đang xử lý nội dung SEO. Ảnh đã lưu vẫn có thể xem trước." :
        "Khi Listing Optimizer tạo xong, nội dung SEO sẽ hiển thị tại đây."}</p>
    </div>}
    {terms.length > 0 && <section className="etsy-listing-image-seo-section">
      <h4>Từ khóa <small>{terms.length}</small>
        {draft?.search_terms?.length ? copyField("terms", "Sao chép từ khóa") : null}
      </h4>
      <div className="etsy-listing-image-seo-terms">
        {terms.map(term => <span key={term}>{term}</span>)}
      </div>
    </section>}
    {!!draft?.highlights?.length && <section className="etsy-listing-image-seo-section">
      <h4>Điểm nổi bật</h4>
      <ul>{draft.highlights.map((value, i) => <li key={i}>{value}</li>)}</ul>
    </section>}
    {description && <section className="etsy-listing-image-seo-section">
      <h4>Mô tả sản phẩm</h4>
      <p className="etsy-listing-image-seo-description">
        {description.length > 260 ? description.slice(0, 260).trimEnd() + "…" : description}
      </p>
      {description.length > 260 && <details className="etsy-listing-image-seo-more">
        <summary>Xem toàn bộ mô tả</summary>
        <p>{description}</p>
      </details>}
    </section>}
    {loading && <p className="etsy-listing-image-seo-activity" role="status">Đang tải TikTok SEO…</p>}
    {error && <div className="etsy-listing-image-seo-error" role="alert">
      {error} <button type="button" onClick={() => setRetry(v => v + 1)}>Thử lại</button>
    </div>}
    <div className="etsy-listing-image-seo-actions">
      <button type="button" onClick={() => void onCopy("draft")} disabled={!draft} aria-live="polite">
        {copyIcon("draft")}
        {copied === "draft" ? "Đã sao chép" : "Sao chép TikTok SEO"}
      </button>
      <span>Chỉ là bản nháp · chưa xuất bản</span>
      {copyError && <small role="alert">Không thể sao chép tự động. Hãy thử lại.</small>}
    </div>
  </aside>;
}

// Private review summaries expose their position only in the label.
function reviewSlot(label: string) {
  const match = /Ảnh\s+(0?[1-9]|10)\s*$/i.exec(label);
  return match ? Number(match[1]) : null;
}
function reviewGarment(label: string): string | null {
  const match = /\b(C1717|G500|G180|G185)\b/i.exec(label);
  return match ? match[1].toUpperCase() : null;
}

export function MediaCover({ badge, current, pageTitle, onOpen, target, selectFirst }: {
  target?: number;
  selectFirst?: boolean;
  badge: MediaSet;
  current: boolean;
  pageTitle: string;
  onOpen: (sku: GarmentCode) => void;
}) {
  const { garmentCode, mainThumbnailUrl, previewThumbnailUrl } = badge;
  const [failedMain, setFailedMain] = useState<string>();
  const fallback = previewThumbnailUrl && previewThumbnailUrl !== mainThumbnailUrl;
  const main = Boolean(mainThumbnailUrl && (!fallback || failedMain !== mainThumbnailUrl));
  const url = main ? mainThumbnailUrl : previewThumbnailUrl;
  const label = (main ? "ảnh Main " : "bộ ảnh ") + garmentCode + " · " + badge.count + " ảnh";
  return <button type="button" data-media-garment={garmentCode}
    className={"etsy-listing-image-badge" + (url ? " etsy-listing-image-main" : "")}
    aria-current={current ? "true" : undefined}
    aria-label={(selectFirst ? "Chọn " : "Xem ") + label + " cho " + pageTitle}
    title={(selectFirst ? "Chọn để xem SEO và video · " : "Xem ") + label + (url ? "" : " · Chưa có preview")}
    onClick={() => onOpen(garmentCode)}>
    <span className="etsy-media-cover">
      {url ? <>
        <EtsyDeferredImage src={url} alt={(main ? "Ảnh Main " : "Ảnh xem trước ") + garmentCode}
          onFailure={main && fallback ? () => setFailedMain(url) : undefined} />
        <GarmentColorBadge observation={main ? badge.mainColorObservation : badge.previewColorObservation}
          display={main ? badge.mainColorDisplay : badge.previewColorDisplay} />
      </> : <span className="etsy-image-error" aria-hidden="true">—</span>}
      <GarmentTag code={garmentCode} />
    </span>
    <span className="etsy-listing-image-count">{target ? badge.count + "/" + target : badge.count + " ảnh"}</span>
  </button>;
}

export const ListingImageCell = memo(function ListingImageCell({item, garmentCode, onSelectGarment, sourceSort, onPreviewStart, canDelete, onImageDeleted, renderSets, overview}: Props) {
  const [open, setOpen] = useState(false);
  const libraryRef = useRef<HTMLElement>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const targetGarments = resolveTargetGarments(item);
  const badges = savedMediaSets(item, targetGarments);
  const hasBundleTabs = Boolean(renderSets) || targetGarments.length > 1 || (targetGarments[0] && targetGarments[0] !== "C1717");
  const [modalGarment, setModalGarment] = useState<GarmentCode>(() => (garmentCode || targetGarments[0] || "C1717") as GarmentCode);
  useEffect(() => {
    if (garmentCode) setModalGarment(garmentCode);
  }, [garmentCode]);
  const [gallery, setGallery] = useState<ListingImageGallery | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<ListingImageOutput | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const [deleteMode, setDeleteMode] = useState(false);
  const [markedImageKeys, setMarkedImageKeys] = useState<string[]>([]);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteProgress, setDeleteProgress] = useState<{done: number; total: number} | null>(null);
  const [deleteError, setDeleteError] = useState("");
  const [deleteNotice, setDeleteNotice] = useState("");
  const [rerunRequests, setRerunRequests] = useState<Record<string, ListingImageRerun>>({});
  const [rerunBusy, setRerunBusy] = useState(false);
  const [rerunError, setRerunError] = useState("");
  const [rerunNotice, setRerunNotice] = useState("");
  const rerunLock = useRef(false);
  const galleryCache = useRef<GalleryCache | null>(null);
  const isScopedBundleView = Boolean(garmentCode && (targetGarments.length > 1 || garmentCode !== "C1717"));
  const scopedBundle = isScopedBundleView && !badges.length
    ? resolveGarmentBundles(item).find(b => b.garmentCode === garmentCode)
    : undefined;
  const galleryIdentity = item.listingKey + "|" + (sourceSort || "") + "|" + badges.map(b =>
    b.garmentCode + ":" + (b.mainPackId || "") + ":" + (b.previewPackId || "") +
    ":" + b.count + ":" + (b.reviewCount || 0) +
    ":" + (b.mainThumbnailUrl || "") + ":" +
    (b.previewThumbnailUrl || "") + ":" + (b.previewSlot || "") + ":" +
    (b.mainGenerationSource || "") + ":" + (b.previewGenerationSource || "") + ":" +
    JSON.stringify(b.generationCounts || {}) + ":" + (b.nativeMuseCount || 0)).join("|");
  const reviews = (item.internalReview ?? []).filter(entry => {
    if (entry.kind !== "picked_preview") return false;
    if (!isScopedBundleView) return true;
    const rSku = reviewGarment(entry.label);
    return !rSku || rSku === garmentCode;
  });
  const used = new Set<number>();
  const reviewSku = isScopedBundleView ? garmentCode : "C1717";
  const reviewBadge = badges.find(b => b.garmentCode === reviewSku);
  const savedSlot = reviewBadge?.mainThumbnailUrl ? 1 : reviewBadge?.previewSlot;
  if (savedSlot) used.add(savedSlot);
  const picked = reviews.filter(review => {
    const slot = reviewSlot(review.label);
    if (slot === null) return true;
    if (used.has(slot)) return false;
    used.add(slot);
    return true;
  }).sort((a,b) => (reviewSlot(a.label) ?? 11) - (reviewSlot(b.label) ?? 11));
  const selectedGarment = gallery?.groups.find(group => group.images.some(image =>
    image.packId === selected?.packId && image.sha256 === selected?.sha256))?.garmentCode;
  const activeModalGarment: GarmentCode = hasBundleTabs
    ? modalGarment
    : (isGarmentCode(selectedGarment) ? selectedGarment : modalGarment);
  const visibleGroups = gallery
    ? (hasBundleTabs
        ? gallery.groups.filter(group => group.garmentCode === activeModalGarment)
        : gallery.groups)
    : [];
  const orderedImages = visibleGroups.flatMap(group => orderedPacks(group.images, sourceSort)
    .flatMap(([, images]) => [...images].sort((a,b)=>a.slot-b.slot)));
  const selectedRerun = selected
    ? (rerunRequests[imageSelectionKey(selected)] || selected.rerun)
    : null;
  const rerunPending = selectedRerun && ["pending", "processing", "retry"].includes(selectedRerun.status);
  const rerunSelected = async () => {
    if (!selected || !canDelete || deleteMode || deleting || rerunLock.current || rerunPending) return;
    const image = selected;
    const key = imageSelectionKey(image);
    rerunLock.current = true;
    setRerunBusy(true); setRerunError(""); setRerunNotice("");
    try {
      const result = await spyFetch<ListingImageRerun>(
        "/listings/" + encodeURIComponent(item.listingKey) + "/listing-images/" +
        encodeURIComponent(image.packId) + "/" + image.slot + "/rerun", {
          method: "POST", body: JSON.stringify({confirm: true, output_sha256: image.sha256})
        });
      if (!result || result.listingKey !== item.listingKey || result.packId !== image.packId ||
          result.slot !== image.slot || result.outputSha256 !== image.sha256 ||
          result.protocol !== "CAM_MUSE_IMAGE_SLOT_RERUN_V1" || result.priority !== "highest" || !result.jobId)
        throw new Error("CAM chưa xác nhận yêu cầu tạo lại đúng ảnh đã chọn.");
      setRerunRequests(previous => ({...previous, [key]: result}));
      galleryCache.current = null;
      setRetryKey(previous => previous + 1);
      setRerunNotice("Ảnh " + String(image.slot).padStart(2, "0") +
        (result.state === "waiting_worker_contract"
          ? " · Đã lưu yêu cầu, chờ Muse hỗ trợ tạo lại từng ảnh."
          : " · Đã ghi nhận yêu cầu ưu tiên cao nhất."));
    } catch (reason) {
      setRerunError(reason instanceof Error ? reason.message : "Không thể tạo yêu cầu Muse.");
    } finally {
      rerunLock.current = false;
      setRerunBusy(false);
    }
  };
  const markedSet = new Set(markedImageKeys);
  const deleteQueue = orderedImages.filter(image => markedSet.has(imageSelectionKey(image)));
  const allMarked = orderedImages.length > 0 && deleteQueue.length === orderedImages.length;
  const closeGallery = () => {
    setOpen(false);
    setDeleteMode(false);
    setMarkedImageKeys([]);
    setConfirmDelete(false);
    setDeleteError("");
    setDeleteProgress(null);
  };
  // Reuse the existing tenant-checked, SHA-guarded single-image endpoint.
  // Delete serially so we can report partial Drive failures without hiding
  // or marking other files as deleted. Never delete a whole Drive folder.
  const deleteSelected = async () => {
    if (!confirmDelete || deleting || !gallery || !canDelete || !deleteQueue.length) return;
    const targets = [...deleteQueue];
    const deletingWholeDesign = targets.length === orderedImages.length;
    const completed: ListingImageOutput[] = [];
    let failure = "";
    setDeleting(true);
    setDeleteError("");
    setDeleteProgress({done: 0, total: targets.length});
    try {
      for (const target of targets) {
        try {
          const result = await spyFetch<{
            ok: boolean; deleted: boolean; drive_deleted: boolean;
            packId: string; slot: number; sha256: string;
          }>("/listings/" + encodeURIComponent(item.listingKey) +
            "/listing-images/" + encodeURIComponent(target.packId) +
            "/" + target.slot + "?sha256=" + encodeURIComponent(target.sha256), {
            method: "DELETE",
          });
          if (!result.ok || !result.deleted || !result.drive_deleted ||
            result.packId !== target.packId || result.slot !== target.slot ||
            result.sha256 !== target.sha256) {
            throw new Error("CAM chưa xác nhận đã xóa cả PNG gốc và thumbnail trên Drive.");
          }
          completed.push(target);
          setDeleteProgress({done: completed.length, total: targets.length});
        } catch (reason) {
          failure = reason instanceof Error ? reason.message :
            "Không thể xác nhận thao tác xóa ảnh trên Google Drive.";
          break; // Do not retry an uncertain remote deletion automatically.
        }
      }
      if (completed.length) {
        const deletedKeys = new Set(completed.map(imageSelectionKey));
        const after = gallery.groups.map(group => {
          const images = group.images.filter(image => !deletedKeys.has(imageSelectionKey(image)));
          return {...group, images, count: images.length};
        }).filter(group => group.count > 0);
        const remaining = after.flatMap(group => group.images);
        const formerIndex = orderedImages.findIndex(image =>
          deletedKeys.has(imageSelectionKey(image)));
        const confirmedGallery = {...gallery, groups: after, total: remaining.length};
        // Resume polling from the acknowledged post-delete snapshot. A
        // stale pre-delete request must never repopulate deleted tiles.
        galleryCache.current = {identity: galleryIdentity,
          until: Date.now() + GALLERY_CACHE_MS, value: confirmedGallery};
        const remainingInScope = hasBundleTabs
          ? after.filter(g => g.garmentCode === activeModalGarment).flatMap(g => g.images)
          : remaining;
        setGallery(confirmedGallery);
        setSelected(previous => previous && !deletedKeys.has(imageSelectionKey(previous))
          ? previous : remainingInScope[Math.min(formerIndex, Math.max(0, remainingInScope.length - 1))] || null);
        setMarkedImageKeys(current => current.filter(key => !deletedKeys.has(key)));
        onImageDeleted?.();
      }
      if (failure) {
        setDeleteError("Đã xóa " + completed.length + "/" + targets.length +
          " ảnh. Dừng khi gặp lỗi: " + failure +
          " Các ảnh chưa xóa vẫn được chọn; hãy kiểm tra lại trước khi thử tiếp.");
      } else {
        setConfirmDelete(false);
        setDeleteMode(false);
        setMarkedImageKeys([]);
        setDeleteNotice((deletingWholeDesign ? "Đã xóa toàn bộ " : "Đã xóa ") +
          targets.length + " ảnh Listing Image của design này khỏi CAM và Google Drive. " +
          "Các slot trống sẽ được tạo lại ở lượt sau, không tự chạy ngay.");
      }
    } finally {
      setDeleting(false);
    }
  };
  const selectedIndex = selected ? orderedImages.findIndex(image =>
    imageSelectionKey(image) === imageSelectionKey(selected)) : -1;
  const moveImage = (step: -1 | 1) => {
    if (orderedImages.length < 2) return;
    setSelected(orderedImages[(selectedIndex + step + orderedImages.length) % orderedImages.length]);
  };

  useEffect(() => {
    if (!open) return;
    const trigger = document.activeElement;
    dialogRef.current?.focus({preventScroll: true});
    return () => {
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({preventScroll: true});
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const library = libraryRef.current;
    const tile = library?.querySelector<HTMLElement>(".etsy-listing-image-tile.is-selected");
    if (!library || !tile) return;
    const row = library.getBoundingClientRect();
    const rect = tile.getBoundingClientRect();
    if (rect.left < row.left || rect.right > row.right) {
      library.scrollLeft += rect.left - row.left - (row.width - rect.width)/2;
    }
    if (rect.top < row.top || rect.bottom > row.bottom) {
      library.scrollTop += rect.top - row.top - (row.height - rect.height)/2;
    }
  }, [open, selectedIndex, activeModalGarment]);

  useEffect(() => {
    if (!open || deleteMode || confirmDelete || deleting) return;
    const controller = new AbortController();
    let pending = false;
    const apply = (result: ListingImageGallery) => {
      if (controller.signal.aborted) return;
      galleryCache.current = {identity: galleryIdentity,
        until: Date.now() + GALLERY_CACHE_MS, value: result};
      setError("");
      setGallery(result);
      const images = result.groups.flatMap(group => group.images);
      setRerunRequests(previous => {
        const next = {...previous};
        for (const image of images) {
          if (image.rerun) next[imageSelectionKey(image)] = image.rerun;
        }
        return next;
      });
      setSelected(previous => {
        const scopedPool = hasBundleTabs
          ? result.groups.filter(g => g.garmentCode === activeModalGarment).flatMap(g => g.images)
          : images;
        return (previous && (scopedPool.find(image => imageSelectionKey(image) === imageSelectionKey(previous))
          || scopedPool.find(image => image.packId === previous.packId && image.slot === previous.slot)))
          || preferredGalleryImage(result, sourceSort, activeModalGarment, hasBundleTabs);
      });
    };
    const refresh = async () => {
      if (pending || controller.signal.aborted || document.visibilityState === "hidden") return;
      pending = true;
      try {
        const result = await spyFetch<ListingImageGallery>(
          "/listings/" + encodeURIComponent(item.listingKey) + "/listing-images",
          {signal: controller.signal});
        if (!result || result.listingKey !== item.listingKey || !Array.isArray(result.groups))
          throw new Error("CAM chưa trả về Gallery hợp lệ");
        apply(result);
      } catch (reason) {
        if (!controller.signal.aborted)
          setError(reason instanceof Error ? reason.message : "Không thể đọc ảnh ImageGen đã lưu");
      } finally {pending = false;}
    };
    const cached = galleryCache.current;
    if (cached?.identity === galleryIdentity && cached.until > Date.now()) {
      // Reuse a quick reopen without extending cache expiry.
      setError("");
      setGallery(cached.value);
      setSelected(previous => {
        const scopedPool = hasBundleTabs
          ? cached.value.groups.filter(g => g.garmentCode === activeModalGarment).flatMap(g => g.images)
          : cached.value.groups.flatMap(group => group.images);
        return (previous && scopedPool.find(image => imageSelectionKey(image) === imageSelectionKey(previous)))
          || preferredGalleryImage(cached.value, sourceSort, activeModalGarment, hasBundleTabs);
      });
    } else {
      void refresh();
    }
    const interval = window.setInterval(refresh, GALLERY_POLL_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [open, galleryIdentity, item.listingKey, retryKey, sourceSort, deleteMode, confirmDelete, deleting, activeModalGarment, hasBundleTabs]);

  useEffect(() => {
    if (!open) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || deleting) return;
      if (confirmDelete) {
        setConfirmDelete(false);
        setDeleteError("");
        setDeleteProgress(null);
      } else if (deleteMode) {
        setDeleteMode(false);
        setMarkedImageKeys([]);
      } else {
        closeGallery();
      }
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [open, confirmDelete, deleteMode, deleting]);

  const openGallery = (sku: GarmentCode) => {
    onPreviewStart?.();
    setModalGarment(sku);
    if (sku !== garmentCode && targetGarments.includes(sku)) onSelectGarment?.(sku);
    setSelected(null);
    setOpen(true);
  };
  const hasCover = badges.some(b => b.mainThumbnailUrl || b.previewThumbnailUrl);
  const reviewTrigger = picked.length > 0 && (
    <ReviewViewer rows={picked} listingKey={item.listingKey} watermarkHold={
      item.extraction?.status === "watermark_hold" || item.extraction?.reason === "watermark_protected_source"}>
      {showReview => <button type="button"
        className={hasCover || renderSets ? "etsy-listing-image-reviews" : "etsy-listing-image-main is-pending"}
        aria-label={"Xem " + picked.length + " ảnh chờ duyệt cho " + item.pageTitle}
        onClick={() => { onPreviewStart?.(); showReview(0); }}>
        {hasCover || renderSets ? picked.length + " chờ duyệt" : <>
          <EtsyDeferredImage src={previewUrl(picked[0], "thumbnail")} alt={picked[0].label} />
          <GarmentTag code={reviewGarment(picked[0].label) || reviewSku || "C1717"} />
        </>}
      </button>}
    </ReviewViewer>
  );
  return <>
    <td className="etsy-listing-image-cell" data-etsy-col="listingImage" colSpan={overview ? 3 : undefined}>
      {renderSets ? renderSets(openGallery) : badges.length > 0 && <div className="etsy-media-sets">
        {badges.map(badge => <MediaCover key={badge.garmentCode} badge={badge}
          current={badges.length > 1 && badge.garmentCode === garmentCode}
          pageTitle={item.pageTitle} onOpen={openGallery} />)}
      </div>}
      {reviewTrigger && <div className="etsy-media-reviews">
        {reviewTrigger}
        {!hasCover && !renderSets && <span className="etsy-listing-image-reviews">{picked.length} chờ duyệt</span>}
      </div>}
      {!renderSets && !badges.length && !reviewTrigger && <div className="etsy-listing-image-layout is-empty">
        <span className="etsy-listing-image-pending">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6"
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="3" y="4" width="18" height="16" rx="2" />
            <circle cx="8.5" cy="9" r="1.5" />
            <path d="m5 18 5.5-5.5 3.5 3 2.5-2.5 2.5 3" />
          </svg>
          <span className="etsy-listing-image-pending-label">
            {isScopedBundleView
              ? (scopedBundle?.state === "queued" ? "Chờ bộ trước (" + garmentCode + ")" : "Chưa có ảnh " + garmentCode)
              : "Chưa có ảnh"}
          </span>
        </span>
      </div>}
    </td>
    {open && createPortal(
      <div className="etsy-listing-image-overlay"
        role="presentation"
        onMouseDown={event => {
          if (event.target === event.currentTarget && !deleting && !confirmDelete) closeGallery();
        }}>
        <section role="dialog" aria-modal="true" ref={dialogRef} tabIndex={-1}
          onKeyDown={event => {
            if (confirmDelete || deleting || deleteMode || event.altKey || event.ctrlKey ||
              event.metaKey || event.shiftKey || orderedImages.length < 2 ||
              (event.target instanceof Element && event.target.closest("select, input, textarea, [contenteditable]"))) return;
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
            event.preventDefault();
            event.stopPropagation();
            moveImage(event.key === "ArrowLeft" ? -1 : 1);
          }}
          aria-label={"Listing Image đã lưu cho " + item.pageTitle}
          className={"etsy-listing-image-dialog" + (gallery && gallery.total <= 2 ? " is-sparse" : "")}>
          <header className="etsy-listing-image-dialog-head">
            <div className="etsy-listing-image-heading">
              <h2>Listing Image</h2>
              {selectedIndex >= 0 && <span className="etsy-listing-image-position" aria-live="polite">
                {String(selectedIndex + 1).padStart(2, "0")}/{orderedImages.length}
              </span>}
            </div>
            <GarmentModalTabs
              imagesOnly
              item={item}
              activeGarment={activeModalGarment}
              onSelect={sku => {
                setModalGarment(sku);
                onSelectGarment?.(sku);
                setDeleteMode(false);
                setMarkedImageKeys([]);
                setConfirmDelete(false);
                setDeleteError("");
                if (gallery) {
                  setSelected(preferredGalleryImage(gallery, sourceSort, sku, true));
                } else {
                  setSelected(null);
                }
              }}
            />
            <div className="etsy-listing-image-head-actions">
              {canDelete && selected && !deleteMode && <button type="button"
                className="etsy-listing-image-rerun-trigger"
                disabled={rerunBusy || !!rerunPending || deleting}
                title="Chỉ tạo lại ảnh đang chọn bằng Muse, ưu tiên cao nhất; giữ nguyên ảnh cũ đến khi ảnh mới được xác nhận."
                onClick={() => void rerunSelected()}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M20 11a8 8 0 1 0-2.1 5.4M20 4v7h-7"/>
                </svg>
                <span>{rerunBusy ? "Đang gửi…" : rerunPending ?
                  (selectedRerun?.state === "waiting_worker_contract" ? "Chờ Muse hỗ trợ" :
                    selectedRerun?.status === "processing" ? "Đang tạo lại…" : "Đã ưu tiên") :
                  "Tạo lại ảnh"}</span>
              </button>}
              {canDelete && orderedImages.length > 0 && (deleteMode ? <>
                <span className="etsy-listing-image-selected-count" aria-live="polite">
                  {deleteQueue.length}/{orderedImages.length} ảnh đã chọn
                </span>
                <button type="button" className="etsy-listing-image-select-all"
                  disabled={deleting} aria-pressed={allMarked}
                  onClick={() => setMarkedImageKeys(allMarked ? [] :
                    orderedImages.map(imageSelectionKey))}>
                  {allMarked ? "Bỏ chọn tất cả" : "Chọn tất cả"}
                </button>
                <button type="button" className="etsy-listing-image-delete-trigger is-danger"
                  disabled={deleting || deleteQueue.length === 0}
                  onClick={() => {
                    setDeleteError("");
                    setDeleteProgress(null);
                    setConfirmDelete(true);
                  }}>
                  Xóa {deleteQueue.length} ảnh
                </button>
                <button type="button" className="etsy-listing-image-select-cancel"
                  disabled={deleting} onClick={() => {
                    setDeleteMode(false);
                    setMarkedImageKeys([]);
                    setDeleteError("");
                  }}>Hủy chọn</button>
              </> : <button type="button" className="etsy-listing-image-delete-trigger"
                disabled={deleting}
                onClick={() => {
                  setDeleteMode(true);
                  setMarkedImageKeys([]);
                  setDeleteNotice("");
                  setDeleteError("");
                }}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M3 6h18M9 6V3h6v3m-10 0 1 15h12l1-15M10 10v7m4-7v7" />
                </svg>
                <span>Chọn ảnh để xóa</span>
              </button>)}
              <button type="button" className="etsy-listing-image-close"
                disabled={deleting} onClick={closeGallery}
                aria-label="Đóng Listing Image">×</button>
            </div>
          </header>
          {(rerunError || rerunNotice) && <p className={"etsy-listing-image-rerun-notice" + (rerunError ? " is-error" : "")}
            role={rerunError ? "alert" : "status"}>{rerunError || rerunNotice}</p>}
          {deleteNotice && <p className="etsy-listing-image-delete-notice" role="status">
            {deleteNotice}
          </p>}
          {confirmDelete && deleteQueue.length > 0 &&
            <div className="etsy-listing-image-confirm-backdrop">
              <div className="etsy-listing-image-confirm" role="alertdialog"
                aria-modal="true" aria-labelledby="etsy-listing-image-delete-title"
                aria-describedby="etsy-listing-image-delete-description">
                <h3 id="etsy-listing-image-delete-title">
                  {allMarked
                    ? "Xóa toàn bộ " + deleteQueue.length + " ảnh của design này?"
                    : "Xóa " + deleteQueue.length + " ảnh đã chọn?"}
                </h3>
                <p id="etsy-listing-image-delete-description">
                  Chỉ xóa Listing Image thuộc design đang mở, gồm PNG gốc và
                  thumbnail trên Google Drive cùng bản ghi trong CAM.
                  {allMarked
                    ? " Bạn đang chọn tất cả ảnh Listing Image của design này."
                    : " Các ảnh không được chọn sẽ được giữ nguyên."}
                  {" "}Ảnh thiết kế gốc không bị xóa. Các slot trống chỉ được tạo lại ở lượt sau.
                </p>
                <p className="etsy-listing-image-confirm-selection">
                  {deleteQueue.length} / {orderedImages.length} ảnh của design này
                  {visibleGroups.map(group => {
                    const count = group.images.filter(image =>
                      markedSet.has(imageSelectionKey(image))).length;
                    return count ? <span key={group.garmentCode}>
                      {group.garmentCode}: {count} ảnh
                    </span> : null;
                  })}
                </p>
                {deleteProgress && deleting && <p role="status">
                  Đang xóa trên Drive: {deleteProgress.done}/{deleteProgress.total} ảnh…
                </p>}
                {deleteError && <p className="etsy-listing-image-confirm-error" role="alert">
                  {deleteError}
                </p>}
                <div className="etsy-listing-image-confirm-actions">
                  <button type="button" disabled={deleting}
                    onClick={() => {
                      setConfirmDelete(false);
                      setDeleteError("");
                      setDeleteProgress(null);
                    }}>Hủy</button>
                  <button type="button" className="is-danger"
                    disabled={deleting || deleteQueue.length === 0}
                    onClick={() => { void deleteSelected(); }}>
                    {deleting ? "Đang xóa…" :
                      allMarked ? "Xóa tất cả " + deleteQueue.length + " ảnh" :
                      "Xóa " + deleteQueue.length + " ảnh đã chọn"}
                  </button>
                </div>
              </div>
            </div>}
          {!gallery && !error && <div className="etsy-listing-image-notice" role="status">Đang tải ảnh…</div>}
          {error && <div className="etsy-listing-image-notice is-error" role="alert">
            {error} <button type="button" onClick={() => {
              galleryCache.current = null;
              setRetryKey(value => value + 1);
            }}>Thử lại</button>
          </div>}
          {gallery && <div className="etsy-listing-image-body">
            {gallery.total === 0 && !hasBundleTabs ? <div className="etsy-listing-image-notice">
              Chưa có ảnh đã lưu.
            </div> : visibleGroups.length === 0 ? <div className="etsy-listing-image-workspace is-sparse">
              <div className="etsy-listing-image-notice">
                {gallery.total === 0 ? "Chưa có ảnh đã lưu." : "Chưa có ảnh đã lưu cho mẫu " + activeModalGarment + "."}
              </div>
              <TikTokSeoAside key={activeModalGarment} item={item} garmentCode={activeModalGarment} />
            </div> : <div className={"etsy-listing-image-workspace" +
              (orderedImages.length <= 2 ? " is-sparse" : "")}>
              <aside ref={libraryRef} className="etsy-listing-image-library" aria-label="Danh sách ảnh theo sản phẩm">
                {visibleGroups.map(group => <section
                  className="etsy-listing-image-group" key={group.garmentCode}>
                  <h3 className="etsy-listing-image-group-heading">{group.garmentCode}</h3>
                  {orderedPacks(group.images, sourceSort).map(([packId, packImages]) => {
                    const designImages = [...packImages].sort((a, b) => a.slot - b.slot);
                    return <div className="etsy-listing-image-design" key={packId}>
                      <div className="etsy-listing-image-grid">
                        {designImages.map(image => <button type="button"
                          className={"etsy-listing-image-tile" +
                            (!!selected && imageSelectionKey(selected) === imageSelectionKey(image) ? " is-selected" : "") +
                            (deleteMode && markedSet.has(imageSelectionKey(image)) ? " is-marked" : "")}
                          key={image.packId + "-" + image.slot}
                          disabled={deleting}
                          title={group.garmentCode + " · Ảnh " + String(image.slot).padStart(2, "0") + " · " + sourceLabel(image.generationSource)}
                          aria-label={(deleteMode
                            ? (markedSet.has(imageSelectionKey(image)) ? "Bỏ chọn ảnh " : "Chọn ảnh ") +
                              image.slot + " / " + group.garmentCode + " để xóa"
                            : "Xem ảnh " + image.slot + " / " + group.garmentCode) + " · " + sourceLabel(image.generationSource)}
                          aria-pressed={deleteMode
                            ? markedSet.has(imageSelectionKey(image))
                            : !!selected && imageSelectionKey(selected) === imageSelectionKey(image)}
                          onClick={() => {
                            setSelected(image);
                            if (deleteMode) setMarkedImageKeys(current => {
                              const key = imageSelectionKey(image);
                              return current.includes(key) ?
                                current.filter(value => value !== key) : [...current, key];
                            });
                          }}>
                          <span className="etsy-listing-image-thumbnail-frame"><EtsyDeferredImage src={image.thumbnailUrl} alt="" />
                          {deleteMode && <span
                            className={"etsy-listing-image-select-mark" +
                              (markedSet.has(imageSelectionKey(image)) ? " is-checked" : "")}
                            aria-hidden="true">
                            {markedSet.has(imageSelectionKey(image)) ? "✓" : ""}
                          </span>}
                          <span className="etsy-listing-image-slot" aria-hidden="true">
                            {String(image.slot).padStart(2, "0")}
                          </span>
                          <GarmentTag code={group.garmentCode} />
                          <GarmentColorBadge observation={image.colorObservation} metadata={image.colorMetadata} display={image.colorDisplay} /></span>
                        </button>)}
                      </div>
                    </div>;
                  })}
                </section>)}
              </aside>
              <section className="etsy-listing-image-preview" aria-label="Ảnh xem trước">
                {selected && <ListingZoomPreview key={imageSelectionKey(selected)}
                  image={selected} garmentCode={selectedGarment || ""}>
                    {selectedGarment && canDelete && !deleteMode && <ImageColorSelector
                      key={imageSelectionKey(selected)} image={selected} garment={selectedGarment} listingKey={item.listingKey}
                      onSaved={display=>{
                        const next={...selected,colorDisplay:display};
                        setSelected(current=>current&&imageSelectionKey(current)===imageSelectionKey(next)?next:current);galleryCache.current=null;
                        setGallery(current=>current?{...current,groups:current.groups.map(g=>({...g,images:g.images.map(i=>imageSelectionKey(i)===imageSelectionKey(next)?next:i)}))}:current);
                        onImageDeleted?.();
                      }}/>}
                </ListingZoomPreview>}
                {selected?.nativeMuseOutput && <small className="etsy-native-muse-note"
                  title="Ảnh native đã lưu và khớp receipt CAM; không thay thế manifest hay QA SMS">
                  Native Muse · {selected.width} × {selected.height}
                </small>}
                {orderedImages.length > 1 && <>
                  <button type="button" className="etsy-listing-image-nav is-prev"
                    onClick={() => moveImage(-1)} aria-label="Ảnh trước" title="Ảnh trước (←)" aria-keyshortcuts="ArrowLeft">‹</button>
                  <button type="button" className="etsy-listing-image-nav is-next"
                    onClick={() => moveImage(1)} aria-label="Ảnh tiếp theo" title="Ảnh tiếp theo (→)" aria-keyshortcuts="ArrowRight">›</button>
                </>}
              </section>
              <TikTokSeoAside key={activeModalGarment} item={item} garmentCode={activeModalGarment} />
            </div>}
          </div>}
        </section>
      </div>, document.body
    )}
  </>;
});