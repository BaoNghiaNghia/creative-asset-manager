import { useEffect, useState } from "react";
import type { Listing } from "./api";

const prettify = (value: number | null | undefined) =>
  value == null ? "—" : value.toLocaleString("vi-VN");

export function safeSpyPreview(url: string | null | undefined): string | null {
  if (!url || typeof url !== "string" || url.length > 1600) return null;
  if (url.startsWith("/") && !url.startsWith("//") && !url.includes("\\")) return url;
  try {
    const parsed = new URL(url.trim());
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.port) return null;
    if (parsed.hostname === "m.media-amazon.com") {
      return parsed.pathname.startsWith("/images/I/") ? parsed.origin + parsed.pathname : null;
    }
    const trusted = ["i.etsystatic.com", "img.etsystatic.com",
      "cam-r2-original-video.baonghia-kht.workers.dev"].includes(parsed.hostname);
    const sameOrigin = typeof window !== "undefined" && parsed.origin === window.location.origin;
    return trusted || sameOrigin ? parsed.href : null;
  } catch {
    return null;
  }
}

export function EtsySpyQuickInspect({
  listing, canManage, busy, onClose, onPicked, onLater,
}: {
  listing: Listing;
  canManage: boolean;
  busy: boolean;
  onClose: () => void;
  onPicked: (listing: Listing) => void;
  onLater: (listing: Listing) => void;
}) {
  const isAmazon = listing.marketplace === "amazon" || Boolean(listing.amazonAsin) || Boolean(listing.representativeAsin) ||
    Boolean(listing.url && /^https:\/\/(?:www\.)?amazon\.com\//i.test(listing.url));
  const firstMetaImg = Array.isArray(listing.metadata?.imageUrls) ? listing.metadata?.imageUrls[0] : undefined;
  const amazonOrEtsyUrl = isAmazon
    ? (listing.url && /^https:\/\/(?:www\.)?amazon\.com\//i.test(listing.url)
        ? listing.url
        : (listing.representativeAsin || listing.amazonAsin)
          ? "https://www.amazon.com/dp/" + encodeURIComponent(listing.representativeAsin || listing.amazonAsin || "")
          : listing.url)
    : listing.url;
  const mainImage = safeSpyPreview(listing.listingImages?.find(group => group.mainThumbnailUrl)?.mainThumbnailUrl)
    ?? safeSpyPreview(listing.fullImageUrl ?? listing.metadata?.fullImageUrl ?? firstMetaImg ?? listing.thumbnailUrl ?? listing.metadata?.thumbnailUrl);
  const originalImage = safeSpyPreview(listing.thumbnailUrl ?? listing.metadata?.thumbnailUrl ?? firstMetaImg ?? listing.fullImageUrl);
  const designImage = safeSpyPreview(listing.designs?.find(design => design.thumbnail_url)?.thumbnail_url);
  const imageChoices = [
    {src: mainImage, label: "Ảnh listing"},
    {src: originalImage, label: isAmazon ? "Ảnh Amazon" : "Ảnh Etsy"},
    {src: designImage, label: "Design"},
  ].filter((image, index, all): image is {src:string;label:string} =>
    Boolean(image.src) && all.findIndex(candidate => candidate.src === image.src) === index);
  const [activeImageIndex, setActiveImageIndex] = useState(0);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    setActiveImageIndex(0);
    setCopied(false);
  }, [listing.listingKey]);
  const activeImage = imageChoices[activeImageIndex] ?? imageChoices[0];
  const seoTerms = listing.tiktokListing?.result?.search_terms ??
    listing.tiktokListing?.search_terms_preview ?? [];
  const smsTerms = listing.keywordSms?.length
    ? listing.keywordSms
    : listing.metadata?.keywordSms ?? [];
  const imageCount = listing.listingImages?.reduce((total, group) => total + group.count, 0) ?? 0;
  // Retain the API-provided total rather than inferring that a saved video passed QA.
  const videoCount = listing.videoUgc?.count ?? 0;
  const badge = listing.badge || listing.searchBadge;
  const badgeNorm = badge?.trim().toLowerCase() || "";
  const badgeKind = (badgeNorm === "bestseller" || badgeNorm === "best seller") ? "bestseller" :
    (badgeNorm === "popular now" || badgeNorm === "amazon's choice") ? "popular" : "neutral";
  const copyTitle = async () => {
    if (!navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(listing.pageTitle);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return <aside className="etsy-v2-inspector" aria-label="Quick Inspect sản phẩm">
    <header className="etsy-v2-inspector-header">
      <div>
        <strong>Quick Inspect</strong>
        <small>{isAmazon ? "Amazon · ASIN " + (listing.amazonAsin || listing.listingKey) : "Listing #" + listing.listingKey}</small>
      </div>
      <button type="button" onClick={onClose} aria-label="Đóng Quick Inspect" title="Đóng Quick Inspect">×</button>
    </header>
    <div className="etsy-v2-inspector-scroll">
      <div className="etsy-v2-inspector-visual">
        <div className="etsy-v2-inspector-hero">
          {activeImage ? <img src={activeImage.src} alt={activeImage.label + " · " + listing.pageTitle}
            referrerPolicy="no-referrer" loading="lazy" decoding="async" /> :
            <div className="etsy-v2-no-preview">Chưa có ảnh preview</div>}
          {activeImage && <span className="etsy-v2-inspector-hero-label">{activeImage.label}</span>}
        </div>
        <div className="etsy-v2-inspector-thumbs" role="group" aria-label="Chọn ảnh xem nhanh">
          {imageChoices.map((choice, index) => <button key={choice.src} type="button"
            className={index === (activeImageIndex < imageChoices.length ? activeImageIndex : 0)
              ? "is-active" : ""}
            aria-label={"Xem " + choice.label} aria-pressed={choice.src === activeImage?.src}
            onClick={() => setActiveImageIndex(index)} title={choice.label}>
            <img src={choice.src} referrerPolicy="no-referrer" loading="lazy" decoding="async" alt="" />
          </button>)}
          {imageCount > 0 && <span
            title={imageCount + " ảnh Listing Image đã lưu · Xem đầy đủ qua cột Media"}>
            {imageCount} ảnh
          </span>}
        </div>
      </div>
      <div className="etsy-v2-inspector-identity">
        <strong className="etsy-v2-inspector-title" title={listing.pageTitle}>{listing.pageTitle}</strong>
        {badge && <span className={"etsy-v2-inspector-badge is-" + badgeKind}
          title={(isAmazon ? "Amazon: " : "Etsy: ") + badge} aria-label={(isAmazon ? "Amazon: " : "Etsy: ") + badge}>{badge}</span>}
      </div>
      <div className="etsy-v2-inspector-metrics" aria-label="Chỉ số listing">
        {isAmazon ? <>
          <div><small>Bought / 30d</small><strong>{listing.boughtPastMonth != null ? prettify(listing.boughtPastMonth) + "+" : "—"}</strong></div>
          <div><small>BSR Clothing</small><strong>{listing.bsrClothing != null ? "#" + prettify(listing.bsrClothing) : "—"}</strong></div>
          <div><small>Reviews</small><strong>{prettify(listing.itemReviews)}</strong></div>
        </> : <>
          <div><small>Views / 24h</small><strong>{prettify(listing.views24h)}</strong></div>
          <div><small>Carts</small><strong>{listing.inCarts === 20 ? "20+" : prettify(listing.inCarts)}</strong></div>
          <div><small>Bought / 24h</small><strong>{prettify(listing.bought24h)}</strong></div>
        </>}
      </div>
      <section className="etsy-v2-inspector-section etsy-v2-inspector-assets">
        <h3>Creative assets</h3>
        <div className="etsy-v2-inspector-medias">
          <span><span>Listing Image</span><strong>{imageCount} <small>ảnh</small></strong></span>
          <span><span>Video UGC</span><strong>{videoCount} <small>video</small></strong></span>
        </div>
        {listing.picked && listing.targetGarments && listing.targetGarments.length > 0 && (
          <div className="etsy-v2-inspector-tags" style={{ marginTop: 8 }}>
            {listing.targetGarments.map((sku, idx) => (
              <span key={sku}>
                {idx + 1}. {sku}{listing.activeBundleGarment === sku ? " (đang chạy)" : ""}
              </span>
            ))}
          </div>
        )}
      </section>
      <div className="etsy-v2-inspector-keywords">
        <section className="etsy-v2-inspector-section">
          <h3>TikTok SEO</h3>
          {seoTerms.length ? <div className="etsy-v2-inspector-tags">
            {seoTerms.slice(0, 8).map((term, index) => <span key={term + index}>{term}</span>)}
          </div> : <p>{listing.tiktokListing?.status || "Chưa có bản SEO"}</p>}
        </section>
        <section className="etsy-v2-inspector-section">
          <h3>Keyword SMS</h3>
          {smsTerms.length ? <div className="etsy-v2-inspector-tags">
            {smsTerms.slice(0, 5).map((term, index) => <span key={term + index}>{term}</span>)}
          </div> : <p>Chưa có keyword đồng bộ</p>}
        </section>
      </div>
    </div>
    <footer className="etsy-v2-inspector-footer">
      <div className="etsy-v2-inspector-actions">
        {amazonOrEtsyUrl ? <a href={amazonOrEtsyUrl} target="_blank" rel="noopener noreferrer">
          {isAmazon ? "View on Amazon ↗" : "Mở trên Etsy ↗"}</a> : <span className="etsy-v2-inspector-action-empty">{isAmazon ? "Không có link Amazon" : "Không có link Etsy"}</span>}
        <button type="button" onClick={() => void copyTitle()}
          aria-label="Sao chép tiêu đề listing">{copied ? "Đã copy ✓" : "Copy title"}</button>
        <button type="button" disabled={!canManage || busy} onClick={() => onPicked(listing)}>
          {listing.picked ? "Bỏ Pick" : "Pick sản phẩm"}</button>
        <button
          type="button"
          disabled={!canManage || busy || listing.picked || Boolean(listing.laterAutoKeyword)}
          title={
            listing.picked
              ? "Bỏ Pick trước khi dùng Later"
              : listing.laterAutoKeyword
                ? "Tự động Later theo mùa (" + listing.laterAutoKeyword + ") · không thể ẩn hoặc bỏ"
                : undefined
          }
          onClick={() => onLater(listing)}
        >
          {listing.laterAutoKeyword ? "Theo mùa" : listing.later ? "Bỏ Later" : "Later"}
        </button>
      </div>
    </footer>
  </aside>;
}
