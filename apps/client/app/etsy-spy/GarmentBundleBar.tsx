import {
  DEFAULT_GARMENT_OPTIONS,
  GARMENT_CODES,
  type GarmentBundleSummary,
  type GarmentCode,
  type Listing,
} from "./api";

const OPTION_BY_CODE = Object.fromEntries(
  DEFAULT_GARMENT_OPTIONS.map(opt => [opt.code, opt])
) as Record<GarmentCode, (typeof DEFAULT_GARMENT_OPTIONS)[number]>;

export function isGarmentCode(value: unknown): value is GarmentCode {
  return typeof value === "string" && (GARMENT_CODES as readonly string[]).includes(value);
}

export function resolveTargetGarments(item: Listing): GarmentCode[] {
  const raw = item.targetGarments?.filter(isGarmentCode) ?? [];
  if (raw.length > 0) return raw;
  const fromBundles = item.garmentBundles?.map(b => b.garmentCode).filter(isGarmentCode) ?? [];
  return fromBundles.length > 0 ? fromBundles : ["C1717"];
}

export function resolveActiveGarment(
  item: Listing,
  manualSelection?: GarmentCode | null
): GarmentCode {
  const targets = resolveTargetGarments(item);
  if (manualSelection && targets.includes(manualSelection)) {
    return manualSelection;
  }
  if (item.activeBundleGarment && targets.includes(item.activeBundleGarment)) {
    return item.activeBundleGarment;
  }
  return targets[0];
}

export function resolveGarmentBundles(item: Listing): GarmentBundleSummary[] {
  if (item.garmentBundles && item.garmentBundles.length > 0) {
    return item.garmentBundles;
  }
  const targets = resolveTargetGarments(item);
  const activeSku = item.activeBundleGarment || targets[0];
  return targets.map((sku, idx) => {
    const opt = OPTION_BY_CODE[sku] || OPTION_BY_CODE.C1717;
    const badge = (item.listingImages || []).find(b => b.garmentCode === sku);
    const imgCount = Math.min(10, badge?.count ?? 0);
    const vView =
      item.videoUgcByGarment?.[sku] ?? (sku === "C1717" ? item.videoUgc : undefined);
    const has916 = Boolean(
      vView?.verticalReady || vView?.videos?.some(v => v.aspectRatio === "9:16")
    );
    const done = imgCount >= 10 && has916;
    const state = done
      ? "completed"
      : sku === activeSku
        ? imgCount >= 10
          ? "running_video"
          : "running_images"
        : "queued";
    return {
      garmentCode: sku,
      label: opt.label,
      shortLabel: opt.shortLabel,
      category: opt.category,
      order: idx + 1,
      state,
      isActive: sku === activeSku && !done,
      isCompleted: done,
      imageCount: imgCount,
      imageTarget: 10,
      videoStatus: vView?.status || "not_queued",
      videoReady: has916,
      videoCount: has916 ? 1 : 0,
      videoTarget: 1,
      videoAspect: "9:16",
      tiktokStatus:
        (item.tiktokListingByGarment?.[sku] ?? (sku === "C1717" ? item.tiktokListing : undefined))
          ?.status || "not_queued",
    };
  });
}

function bundleIcon(bundle: GarmentBundleSummary): string {
  switch (bundle.state) {
    case "completed":
      return "✓";
    case "running_images":
    case "running_video":
      return "◐";
    case "held":
      return "!";
    case "advanced_override":
      return "⏭";
    default:
      return "◷";
  }
}

function bundleProgressText(bundle: GarmentBundleSummary): string {
  if (bundle.state === "completed") {
    return `${bundle.garmentCode} · 10/10 · 9:16`;
  }
  if (bundle.state === "running_video") {
    return `${bundle.garmentCode} · 10/10 · Video…`;
  }
  if (bundle.state === "held") {
    return `${bundle.garmentCode} · ${bundle.imageCount}/10 · Giữ`;
  }
  if (bundle.state === "queued") {
    return `${bundle.garmentCode} · Chờ`;
  }
  if (bundle.imageCount > 0 || bundle.videoReady) {
    return `${bundle.garmentCode} · ${bundle.imageCount}/10${bundle.videoReady ? " · 9:16" : ""}`;
  }
  return `${bundle.garmentCode} · 0/10`;
}

export function GarmentBundleBar({
  item,
  activeGarment,
  canManage,
  advancing = false,
  onSelectGarment,
  onAddGarment,
  onAdvanceBundle,
}: {
  item: Listing;
  activeGarment: GarmentCode;
  canManage: boolean;
  advancing?: boolean;
  onSelectGarment: (sku: GarmentCode) => void;
  onAddGarment?: () => void;
  onAdvanceBundle?: (sku: GarmentCode) => void;
}) {
  const bundles = resolveGarmentBundles(item);
  const isSingleDefault = bundles.length === 1 && bundles[0]?.garmentCode === "C1717";
  const canAppendMore = canManage && bundles.length < GARMENT_CODES.length && Boolean(onAddGarment);

  if (isSingleDefault) {
    if (!canAppendMore) return null;
    return (
      <div className="etsy-garment-bundle-bar is-single" data-garment-bundle-bar="single">
        <button
          type="button"
          className="etsy-garment-bundle-add"
          data-add-garment-trigger="true"
          aria-label={"Thêm mẫu áo cho " + item.pageTitle}
          title="Thêm mẫu áo chạy bộ tiếp theo (G180, G185, G500)"
          onClick={onAddGarment}
        >
          + Bộ áo
        </button>
      </div>
    );
  }

  const advancable = bundles.find(b => b.canAdvance);

  return (
    <div
      className="etsy-garment-bundle-bar is-multi"
      data-garment-bundle-bar="multi"
      role="group"
      aria-label={"Chọn bộ áo hiển thị cho " + item.pageTitle}
    >
      {bundles.map(bundle => {
        const selected = bundle.garmentCode === activeGarment;
        return (
          <button
            type="button"
            key={bundle.garmentCode}
            data-bundle-pill={bundle.garmentCode}
            aria-pressed={selected}
            className={
              "etsy-garment-bundle-pill state-" +
              bundle.state +
              (selected ? " is-selected" : "")
            }
            title={
              `Bộ #${bundle.order} · ${bundle.label}: ${bundle.imageCount}/10 ảnh · ` +
              (bundle.videoReady ? "Đã có video 9:16" : `Video: ${bundle.videoStatus}`) +
              " — Bấm để xem bộ này"
            }
            onClick={() => onSelectGarment(bundle.garmentCode)}
          >
            <span className="etsy-garment-bundle-dot" aria-hidden="true">
              {bundleIcon(bundle)}
            </span>
            <span>{bundleProgressText(bundle)}</span>
          </button>
        );
      })}
      {canManage && advancable && onAdvanceBundle && (
        <button
          type="button"
          className="etsy-garment-bundle-advance"
          data-advance-bundle={advancable.garmentCode}
          disabled={advancing}
          title={`Mở khóa chạy bộ áo kế tiếp khi ${advancable.garmentCode} đang tạm giữ`}
          onClick={() => onAdvanceBundle(advancable.garmentCode)}
        >
          {advancing ? "Đang mở…" : "⏭ Bộ kế"}
        </button>
      )}
      {canAppendMore && (
        <button
          type="button"
          className="etsy-garment-bundle-add"
          data-add-garment-trigger="true"
          aria-label={"Thêm mẫu áo cho " + item.pageTitle}
          title="Thêm mẫu áo chạy bộ tiếp theo"
          onClick={onAddGarment}
        >
          +
        </button>
      )}
    </div>
  );
}

export function GarmentModalTabs({
  item,
  activeGarment,
  onSelect,
  imagesOnly = false,
}: {
  imagesOnly?: boolean;
  item: Listing;
  activeGarment: GarmentCode;
  onSelect: (sku: GarmentCode) => void;
}) {
  const bundles = resolveGarmentBundles(item);
  if (bundles.length === 0 || (bundles.length === 1 && bundles[0].garmentCode === "C1717")) return null;
  return (
    <div
      className="etsy-garment-modal-tabs"
      role="group"
      aria-label="Chuyển đổi bộ mẫu áo"
    >
      {!imagesOnly && <span className="etsy-garment-modal-tabs-label">Bộ mẫu áo:</span>}
      {bundles.map(bundle => {
        const selected = bundle.garmentCode === activeGarment;
        return (
          <button
            type="button"
            key={bundle.garmentCode}
            title={imagesOnly ? bundle.label + " · " + bundleProgressText(bundle) : undefined}
            data-modal-bundle-pill={bundle.garmentCode}
            aria-pressed={selected}
            className={
              "etsy-garment-bundle-pill state-" +
              bundle.state +
              (selected ? " is-selected" : "")
            }
            onClick={() => onSelect(bundle.garmentCode)}
          >
            {imagesOnly ? <>
              <span>{bundle.garmentCode}</span>
              <small>{bundle.imageCount}/{bundle.imageTarget || 10}</small>
            </> : <>
              <span className="etsy-garment-bundle-dot" aria-hidden="true">
                {bundleIcon(bundle)}
              </span>
              <span>{bundleProgressText(bundle)}</span>
            </>}
          </button>
        );
      })}
    </div>
  );
}
