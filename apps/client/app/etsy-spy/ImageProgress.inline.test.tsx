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
  it("opens the correct private Picked preview beside Muse and Design receipts", async () => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = listing(true);
    item.internalReview!.push({id:"private-1", kind:"picked_preview", label:"C1717 · Ảnh 1",
      width:1254, height:1254, print_ready:false});
    await act(async () => root?.render(<ImageProgress item={item} inGallery />));
    const btn = Array.from(host.querySelectorAll("button")).find(x => x.textContent?.includes("Ảnh listing chờ duyệt"));
    expect(btn).toBeDefined();
    const dlg = host.querySelector("dialog")!;
    dlg.showModal = vi.fn();
    await act(async () => btn!.click());
    expect(dlg.querySelector("img")?.src).toContain("internal-review/private-1/original");
    expect(dlg.textContent).toContain("Chỉ xem nội bộ");
    expect(dlg.textContent).toContain("1254 × 1254");
    await act(async () => { dlg.dispatchEvent(new KeyboardEvent("keydown", {key:"ArrowLeft",bubbles:true})); });
    expect(dlg.querySelector("img")?.src).toContain("internal-review/id-1/original");
  });
  it.each([false, true])("shows every private design and excludes listing photos (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = listing(picked);
    await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    const thumbs = host.querySelectorAll<HTMLButtonElement>(".etsy-design-thumb");
    expect(thumbs).toHaveLength(2);
    expect(thumbs[0].querySelector("img")?.src).toContain("internal-review/id-0/thumbnail");
    expect(thumbs[1].querySelector("img")?.src).toContain("internal-review/id-2/thumbnail");
    expect(host.textContent).not.toMatch(/Chờ kiểm tra|chưa đồng bộ|Chờ duyệt|Đang chờ/);
    expect(host.textContent?.trim()).toBe("");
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
  it.each([false, true])("includes mapped and distinct private designs in one rail (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = {...listing(picked), extraction: {status: "processing", extension_progress: {state: "waiting_result"}}, designs: [{
      id: "mapped", job_id: "job", listing_key: "1234567890", position: "front",
      variant: 1, thumbnail_url: "/mapped/thumbnail", original_url: "/mapped/original",
    }]} as Listing;
    await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    const thumbs = host.querySelectorAll(".etsy-design-thumb");
    expect(host.querySelectorAll(".etsy-design-thumbnails")).toHaveLength(1);
    expect(thumbs).toHaveLength(3);
    expect(thumbs[0].querySelector("img")?.src).toContain("/mapped/thumbnail");
    const privateDialog = host.querySelector("dialog")!;
    privateDialog.showModal = vi.fn();
    await act(async () => (thumbs[2] as HTMLButtonElement).click());
    expect(privateDialog.querySelector("img")?.src).toContain("internal-review/id-2/original");
    await act(async () => { privateDialog.dispatchEvent(new Event("close")); });
    expect(host.textContent?.trim()).toBe("");
    expect(host.querySelector(".etsy-internal-review-link")).toBeNull();
    await act(async () => (thumbs[0] as HTMLButtonElement).click());
    const gallery = document.body.querySelector(".etsy-design-gallery")!;
    const review = gallery.querySelector<HTMLButtonElement>(".etsy-internal-review-link")!;
    const dialog = gallery.querySelector("dialog")!;
    dialog.showModal = vi.fn();
    await act(async () => review.click());
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.querySelector("img")?.src).toContain("internal-review/id-0/original");
    await act(async () => dialog.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowRight", bubbles: true})));
    expect(dialog.querySelector("img")?.src).toContain("internal-review/id-2/original");
    expect(document.body.querySelector(".etsy-design-gallery")).toBe(gallery);
  });
  it.each([false, true])("keeps progress and watermark text out of a cell with an internal image (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    for (const extraction of [
      {status: "processing", extension_progress: {state: "waiting_result"}},
      {status: "watermark_hold", reason: "watermark_protected_source"},
    ]) {
      await act(async () => root?.render(<><DesignCell item={{...listing(picked), extraction}} /><ImageProgress item={{...listing(picked), extraction}} /></>));
      expect(host.querySelectorAll(".etsy-design-thumb")).toHaveLength(2);
      expect(host.textContent?.trim()).toBe("");
    }
  });
  it.each([false, true])("renders only status text when no design exists (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const item = {...listing(picked, 0), internalReview: []};
    await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    expect(host.querySelectorAll("img")).toHaveLength(0);
    expect(host.textContent).toContain("Chưa có PNG");
  });
  it.each([false, true])("shows the retry once and hides it after delivery (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    for (const [state, round, label] of [
      ["waiting", 1, "Chờ retry 1/2"], ["running", 1, "Đang retry 1/2"],
      ["waiting", 2, "Chờ retry 2/2"], ["running", 2, "Đang retry 2/2"],
      ["exhausted", 2, "Đã hết 2 lượt retry · Cần kiểm tra"],
    ] as const) {
      const extraction = {status: state === "running" ? "processing" : "pending",
        design_retry: {state, round}};
      const item = {...listing(picked, 0), internalReview: [], extraction};
      await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
      expect(host.textContent).toBe(label);
      await act(async () => root?.render(<ImageProgress item={{...listing(picked), extraction}} />));
      expect(host.textContent?.trim()).toBe("");
      expect(progressText({...item, extraction: {...extraction,
        extension_progress: {state: "waiting_sync", captured: 1}}})).not.toContain("retry");
    }
  });
  it.each([false, true])("explains closed empty jobs once and updates on late evidence (picked=%s)", async picked => {
    const host = document.createElement("div");
    root = createRoot(host);
    const show = async (item: Listing) => {
      await act(async () => root?.render(<><DesignCell item={item} /><ImageProgress item={item} /></>));
    };
    const empty = {...listing(picked), internalReview: []};
    for (const [state, reason, label] of [
      ["timeout_review", "imagegen_extension_queued", "Quá hạn nhận kết quả"],
      ["timeout_review", "gemini_inventory_result_timeout", "Quá hạn nhận vị trí in"],
      ["send_unconfirmed", "gemini_send_receipt_unverified", "Thiếu xác nhận gửi"],
      ["qa_hold", "imagegen_extension_queued", "Chưa có PNG để duyệt"],
      ["", "gemini_provider_refusal", "Gemini từ chối yêu cầu"],
      ["", "gemini_pre_send_recovery_exhausted", "Lỗi trước khi gửi"],
      ["", "gemini_inventory_requires_review", "Cần kiểm tra vị trí in"],
    ]) {
      await show({...empty, extraction: {status: "needs_ai", reason,
        extension_progress: state ? {state, accepted: 0} : undefined}});
      expect(host.textContent).toBe("Đã dừng · " + label);
      expect(host.querySelector("[title='Lượt này không tự chạy lại.']")).not.toBeNull();
      expect(host.querySelector("button")).toBeNull();
    }
    await show({...empty, extraction: {status: "needs_ai", reason: "gemini_provider_refusal",
      extension_progress: {state: "waiting_result"}}});
    expect(host.textContent).toBe("Đang tạo ảnh");
    await show({...empty, extraction: {status: "watermark_hold"}});
    expect(host.textContent).toContain("Watermark · Cần thay nguồn");
    await show({...listing(picked), extraction: {status: "needs_ai", reason: "gemini_provider_refusal"}});
    expect(host.querySelectorAll(".etsy-design-thumb")).toHaveLength(2);
    expect(host.textContent?.trim()).toBe("");
  });
  it("distinguishes no PNG from a capture that CAM has not yet received", () => {
    expect(progressText({...listing(false, 0), internalReview: []})).toContain("Chưa có PNG");
    expect(progressText({...listing(true, 1), internalReview: [listing(true).internalReview![1]]}))
      .toContain("chưa đồng bộ");
    expect(progressText(listing(true))).toBe("");
  });
});
