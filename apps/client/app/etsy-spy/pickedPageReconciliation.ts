import type { Listing, Page } from "./api";

const ACTIVE_TIKTOK_STATUSES = new Set(["pending", "retry", "processing"]);

/** Active jobs need fresher visible statuses; idle Picked pages can poll less. */
export function pickedPollInterval(items: readonly Listing[]): number {
  const hasActiveWork = items.some(item =>
    ACTIVE_TIKTOK_STATUSES.has(item.tiktokListing?.status || "") ||
    Object.values(item.tiktokListingByGarment || {}).some(view =>
      ACTIVE_TIKTOK_STATUSES.has(view?.status || "")
    ) ||
    (item.garmentBundles || []).some(bundle =>
      bundle.state === "running_images" || bundle.state === "running_video"
    )
  );
  return hasActiveWork ? 15_000 : 30_000;
}

/**
 * Keep unchanged Picked row objects stable across background Scout/SMS polls.
 * The view only consumes page counts, source status and the row projections;
 * last_synced_at alone must not churn every row or an open dialog.
 */
export function reconcilePickedPage(
  previous: Page<Listing>,
  incoming: Page<Listing>,
): Page<Listing> {
  const byKey = new Map(previous.items.map(item => [item.listingKey, item]));
  let changed = previous.items.length !== incoming.items.length;
  const items = incoming.items.map((item, index) => {
    const old = byKey.get(item.listingKey);
    if (old && JSON.stringify(old) === JSON.stringify(item)) {
      if (previous.items[index] !== old) changed = true;
      return old;
    }
    changed = true;
    return item;
  });

  if (!changed &&
    previous.page === incoming.page &&
    previous.page_size === incoming.page_size &&
    previous.total === incoming.total &&
    previous.pages === incoming.pages &&
    previous.source_status === incoming.source_status &&
    JSON.stringify(previous.visibilityDiagnostic) === JSON.stringify(incoming.visibilityDiagnostic)) {
    return previous;
  }
  return { ...incoming, items };
}

/** Keep the existing tick and suppress idle network reads. A new projection
 * or a manual foreground event resets the wait without spawning extra timers. */
export function pickedBackoff(baseMs: number) {
  let unchanged = 0;
  let errors = 0;
  let remaining = 0;
  return {
    due(foreground: boolean) {
      if (foreground) {
        unchanged = errors = remaining = 0;
        return true;
      }
      if (!remaining) return true;
      remaining--;
      return false;
    },
    record(outcome: "same" | "changed" | "failed", active: boolean) {
      unchanged = outcome === "same" ? unchanged + 1 : 0;
      errors = outcome === "failed" ? Math.min(errors + 1, 3) : 0;
      const delay = errors ? Math.min(120_000, baseMs * 2 ** errors)
        : active || unchanged < 2 ? baseMs
        : Math.min(60_000, baseMs * (unchanged < 4 ? 2 : 4));
      remaining = Math.max(0, Math.ceil(delay / baseMs) - 1);
    },
  };
}
