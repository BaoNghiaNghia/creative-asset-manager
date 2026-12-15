// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { ImageProgress, progressText } from "./ImageProgress";
import { DesignCell } from "./DesignCell";
import type { Listing } from "./api";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const listing = (picked: boolean, captured = 2) => ({
  listingKey: "1234567890", picked,
  extraction: { status: "needs_ai", extension_progress: { state: "qa_hold", captured } },
  internalReview: (["held_design", "muse_preview", "opaque_design"] as const).map((kind, i) => ({
    kind, id: "id-" + i, label: "front " + i, width: 1086, height: 1448, print_ready: false,
  })),
}) as Listing;

describe("Inline Design previews", () => {
  let root: Root | undefined;
  afterEach(async () => {
    if (root) await act(async () => root?.unmount());
  });
  it.each([false, true])("shows one representative and preserves all saved artwork (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = listing(picked);
    await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    const thumbs = host.querySelectorAll<HTMLButtonElement>(".etsy-design-thumb");
    expect(thumbs).toHaveLength(1);
    expect(thumbs[0].querySelector("img")?.src).toContain("internal-review/id-0/thumbnail");
    expect(host.textContent).not.toMatch(/Chờ kiểm tra|chưa đồng bộ|Chờ duyệt|Đang chờ/);
    expect(host.textContent).toContain("Ảnh ngoài bộ Muse (1)");
    expect(host.querySelector("dialog img")).toBeNull();
    const dialog = host.querySelector("dialog")!;
    dialog.showModal = vi.fn();
    await act(async () => thumbs[0].click());
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.querySelector("img")?.src).toContain("internal-review/id-0/original");
    expect(dialog.textContent).toContain("Chưa sẵn sàng in");
    await act(async () => { dialog.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowRight", bubbles: true})); });
    expect(dialog.querySelector("img")?.src).toContain("internal-review/id-2/original");
    await act(async () => { dialog.querySelector("img")?.dispatchEvent(new Event("error")); });
    expect(dialog.querySelector("[role=alert]")).not.toBeNull();
  });
  it.each([false, true])("prefers the mapped design and preserves the review gallery (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = {...listing(picked), designs: [{
      id: "mapped", job_id: "job", listing_key: "1234567890", position: "front",
      variant: 1, thumbnail_url: "/mapped/thumbnail", original_url: "/mapped/original",
    }]} as Listing;
    await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    const thumbs = host.querySelectorAll(".etsy-design-thumb");
    expect(thumbs).toHaveLength(1);
    expect(thumbs[0].querySelector("img")?.src).toContain("/mapped/thumbnail");
    const review = host.querySelector<HTMLButtonElement>(".etsy-internal-review-link")!;
    const dialog = host.querySelector("dialog")!;
    dialog.showModal = vi.fn();
    await act(async () => review.click());
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.querySelector("img")?.src).toContain("internal-review/id-0/original");
  });
  it("distinguishes no PNG from a capture that CAM has not yet received", () => {
    expect(progressText({...listing(false, 0), internalReview: []})).toContain("Chưa có PNG");
    expect(progressText({...listing(true, 1), internalReview: [listing(true).internalReview![1]]}))
      .toContain("chưa đồng bộ");
    expect(progressText(listing(true))).toBe("");
  });
});
