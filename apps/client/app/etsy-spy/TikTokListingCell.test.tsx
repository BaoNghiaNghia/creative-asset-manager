// @vitest-environment jsdom
import {afterEach, describe, expect, it, vi} from "vitest";
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {canQueueTikTokDraft, formatTikTokDraft, TikTokListingCell} from "./TikTokListingCell";
import type {Listing, TikTokListingDraft} from "./api";

(globalThis as typeof globalThis & {IS_REACT_ACT_ENVIRONMENT: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let mount: HTMLElement | null = null;

function product(status: string): Listing {
  return {
    listingKey: "1234567890",
    pageTitle: "Mountain Sunset Sweatshirt",
    picked: true,
    tiktokListing: {
      status, draft_only: true,
      title_preview: status === "needs_fact_check"
        ? "Mountain Sunset Sweatshirt for Outdoor Fans" : null,
      search_terms_preview: status === "needs_fact_check"
        ? ["mountain sweatshirt", "sunset art"] : [],
    },
  } as Listing;
}
const draft: TikTokListingDraft = {
  title: "Mountain Sunset Sweatshirt for Outdoor Fans",
  description: "Outdoor art with the mountain at sunset and a retro-inspired color palette. Pick this design for a thoughtful present or casual day. Please compare the selected garment measurements before ordering and follow the product care label for washing.",
  highlights: ["Mountain artwork", "Outdoor gift", "Casual shirt"],
  search_terms: ["mountain sweatshirt", "sunset art"],
  qa_status: "needs_fact_check", keyword_source: "unverified", ytrends_status: "unavailable",
  warnings: ["Confirm garment material before publishing"], published: false,
  metrics: {
    title_characters: 46, description_characters: 230, description_words: 39,
    highlights_count: 3, highlights_characters_total: 45,
    search_terms_count: 2, search_terms_characters_total: 27,
    search_terms_joined_characters: 29,
  },
};
function response(data: unknown) {
  return new Response(JSON.stringify(data), {
    status: 200, headers: {"content-type": "application/json"},
  });
}
async function render(status: string, enabled = true, canManage = true,
  evidence?: TikTokListingDraft["ytrends_evidence"], customDraft: TikTokListingDraft = draft) {
  mount = document.createElement("div");
  document.body.appendChild(mount);
  root = createRoot(mount);
  const onQueued = vi.fn();
  const clipboardWrite = vi.fn(async (_text: string) => undefined);
  let regenerated = false;
  Object.defineProperty(navigator, "clipboard", {
    configurable: true, value: {writeText: clipboardWrite},
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const uri = String(input);
    if (uri.endsWith("/tiktok-listing") && (!init || init.method !== "POST")) {
      return response({
        status: regenerated ? "pending" : status, enabled, draft_only: true,
        generation_engine: regenerated ? "codex" : "gemini",
        ytrends_status: "unavailable",
        can_regenerate: !regenerated && status === "needs_fact_check",
        regeneration_count: regenerated ? 1 : 0,
        previous_draft: regenerated ? customDraft : undefined,
        previous_job_id: regenerated ? "parent-job-id" : undefined,
        error_code: status === "failed" ? "temporary_model_error" : null,
        result: !regenerated && status === "needs_fact_check" ? {
          ...customDraft,
          ytrends_status: evidence?.status ?? "unavailable",
          ytrends_evidence: evidence,
        } : undefined,
      });
    }
    if (uri.endsWith("/tiktok-listing/regenerate") && init?.method === "POST") {
      regenerated = true;
      return response({status: "pending", draft_only: true, regeneration_count: 1});
    }
    if (uri.endsWith("/tiktok-listing/ytrends/refresh") && init?.method === "POST") {
      return response({
        status: "needs_fact_check", enabled: true, draft_only: true,
        result: {
          ...draft, ytrends_status: "connected",
          ytrends_evidence: {
            status: "connected", source: "trends.ytuong.ai", marketplace: "etsy",
            query: "oh holy night", as_of_date: "2026-11-12",
            median_data_age_days: 78, total_listings: 36, total_sellers: 31,
            dataset_note: "Indexed Etsy subset; not TikTok Shop search data.",
          },
        },
      });
    }
    if ((uri.endsWith("/tiktok-listing/queue") || uri.endsWith("/tiktok-listing/retry")) &&
        init?.method === "POST") {
      return response({status: "pending", draft_only: true});
    }
    throw Error("Unexpected request: " + uri);
  });
  vi.stubGlobal("fetch", fetchMock);
  await act(async () => {
    const item = product(status);
    if (item.tiktokListing && evidence?.keywords) {
      item.tiktokListing.ytrends_keywords_preview = evidence.keywords;
    }
    root!.render(<table><tbody><tr><TikTokListingCell item={item}
      canManage={canManage} optimizerEnabled={enabled} onQueued={onQueued}/></tr></tbody></table>);
  });
  return {fetchMock, onQueued, clipboardWrite};
}
afterEach(async () => {
  if (root) await act(async () => root!.unmount());
  root = null; mount?.remove(); mount = null;
  document.body.querySelectorAll(".etsy-tiktok-dialog-backdrop").forEach(n => n.remove());
  document.body.style.overflow = "";
  delete (navigator as unknown as {clipboard?: Clipboard}).clipboard;
  vi.unstubAllGlobals();
});

describe("Picked TikTok Shop listing column", () => {
  it("previews unique TikTok search terms without duplicating product title or review badge", async () => {
    const {fetchMock, clipboardWrite} = await render("needs_fact_check");
    const open = document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open");
    expect(open?.textContent).not.toContain("Mountain Sunset Sweatshirt for Outdoor Fans");
    expect(open?.textContent).not.toContain("Mountain Sunset Sweatshirt");
    expect(open?.textContent).not.toContain(draft.description);
    expect(open?.textContent).not.toContain("Cần duyệt");
    expect(open?.textContent).not.toContain("Search terms");
    expect(open?.textContent).not.toContain("2 gợi ý");
    expect(open?.querySelectorAll(".etsy-tiktok-term-row")).toHaveLength(2);
    expect(Array.from(open?.querySelectorAll(".etsy-tiktok-term-count") || [], node => node.textContent))
      .toEqual(["—", "—"]);
    expect(open?.textContent).not.toContain("Mở SEO");
    expect(open?.querySelector(".etsy-tiktok-open-hint")).toBeNull();
    expect(open?.querySelector(".etsy-tiktok-preview-footer")).toBeNull();
    expect(open?.getAttribute("aria-label")).toContain("Mở TikTok SEO");
    expect(Array.from(open?.querySelectorAll(".etsy-tiktok-term") || [], node => node.textContent))
      .toEqual(["mountain sweatshirt", "sunset art"]);
    expect(open?.querySelector(".etsy-tiktok-state.is-needs_fact_check")).toBeNull();
    expect(open?.querySelector(".etsy-tiktok-title-preview")).toBeNull();
    expect(open?.title).toBe("Search terms TikTok: mountain sweatshirt · sunset art");
    // The table already includes a bounded preview; no per-row modal request.
    expect(fetchMock).not.toHaveBeenCalled();
    expect(document.querySelector(".etsy-tiktok-queue-action")).toBeNull();
    await act(async () => {open?.click();});
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog?.textContent).toContain("Product Title");
    expect(dialog?.textContent).toContain("Product Description");
    expect(dialog?.textContent).toContain("Product Highlights");
    expect(dialog?.textContent).toContain("Search Terms");
    expect(dialog?.textContent).toContain("YTrends");
    // The QA data remains in the draft but is no longer displayed in the modal.
    expect(draft.warnings).toContain("Confirm garment material before publishing");
    expect(dialog?.textContent).not.toContain("Confirm garment material");
    expect(dialog?.textContent).not.toContain("Lưu ý QA");
    expect(dialog?.textContent).not.toContain("Bản nháp nội bộ");
    expect(dialog?.textContent).not.toContain("Trước khi đăng: Cần kiểm tra");
    expect(dialog?.textContent).not.toContain("Bản nháp · Không tự đăng");
    expect(dialog?.querySelector(".etsy-tiktok-skill-meta")).toBeNull();
    expect(dialog?.querySelector(".etsy-tiktok-qa-details")).toBeNull();
    expect(dialog?.querySelector(".etsy-tiktok-warnings")).toBeNull();
    expect(dialog?.querySelector(".etsy-tiktok-history-toggle")).toBeNull();
    expect(dialog?.querySelectorAll(".etsy-tiktok-copy-title button")).toHaveLength(4);
    expect(dialog?.querySelector<HTMLButtonElement>(".etsy-tiktok-dialog-header button"))
      .toBe(document.activeElement);
    const all = dialog?.querySelector<HTMLButtonElement>(".etsy-tiktok-copy-all");
    await act(async () => {all?.click();});
    expect(clipboardWrite).toHaveBeenCalledWith(formatTikTokDraft(draft));
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === "POST")).toHaveLength(0);
    expect(dialog?.textContent).not.toContain("Published");
    await act(async () => {window.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"}));});
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(open);
  });
  it("renders screenshot-style editorial headings and bullets while copying raw text", async () => {
    const description = [
      "A vintage Santa illustration makes this sweatshirt design festive and nostalgic.",
      "",
      "Design Details",
      "- Santa holding a red mug beside decorative holiday greenery.",
      "- Hand-lettered seasonal phrase and small golden stars.",
      "",
      "Size & Fit",
      "Review the selected garment size information before choosing a size.",
      "",
      "Perfect Gift For",
      "A cheerful holiday idea for friends who enjoy vintage Christmas graphics.",
      "",
      "Care Instructions",
      "Follow the actual garment care label for the selected product.",
    ].join("\n");
    const custom = {...draft, description};
    const {clipboardWrite} = await render("needs_fact_check", true, true, undefined, custom);
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const content = document.querySelector(".etsy-tiktok-copy-content.is-editorial");
    expect(content).not.toBeNull();
    expect(content?.querySelectorAll(".etsy-tiktok-editorial-heading")).toHaveLength(4);
    expect(content?.querySelectorAll(".etsy-tiktok-editorial-bullet")).toHaveLength(2);
    expect(content?.textContent).toContain("Santa holding a red mug");
    const button = document.querySelectorAll<HTMLButtonElement>(".etsy-tiktok-copy-title button")[1];
    await act(async () => {button?.click();});
    expect(clipboardWrite).toHaveBeenCalledWith(description);
    expect(document.querySelector(".etsy-tiktok-editorial-paragraph")).not.toBeNull();
  });

  it("shows dated Etsy-only YTrends evidence without TikTok volume claims", async () => {
    await render("needs_fact_check", true, true, {
      status: "connected", source: "trends.ytuong.ai", marketplace: "etsy",
      query: "oh holy night", as_of_date: "2026-11-12",
      median_data_age_days: 78, total_listings: 36, total_sellers: 31,
      competition_level: "medium", opportunity_score: 54.5,
      dataset_note: "Indexed Etsy subset; not TikTok Shop search data.",
    });
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    const research = dialog?.querySelector(".etsy-tiktok-research");
    expect(research?.textContent).toContain("oh holy night");
    expect(research?.textContent).toContain("2026-11-12");
    expect(research?.textContent).toContain("78 ngày");
    expect(research?.textContent).toContain("36 listings");
    expect(research?.textContent).toContain("31 sellers");
    expect(dialog?.textContent).toContain("không phải số liệu TikTok Shop");
    expect(dialog?.querySelector(".etsy-tiktok-skill-meta")).toBeNull();
  });

  it("labels YTrends unavailable candidate rows as unverified, not as actual Etsy metrics", async () => {
    await render("needs_fact_check", true, true, {
      status: "unavailable", source: "trends.ytuong.ai", marketplace: "etsy",
      query: "christmas cats", as_of_date: null,
      dataset_note: "Indexed Etsy subset; not TikTok Shop search data.",
      keywords: [
        {keyword: "christmas cats", status: "unavailable", listings: null,
         competition: null, as_of_date: null},
        {keyword: "christmas cats shirt", status: "unavailable", listings: null,
         competition: null, as_of_date: null},
      ],
    });
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog?.textContent).toContain("0/2 từ khóa có số liệu");
    expect(dialog?.textContent).toContain("Đây là từ khóa đề xuất");
    expect(dialog?.textContent).toContain("không tự tạo số liệu");
    expect(dialog?.textContent).not.toContain("YTrends · Etsy:");
  });

  it("shows compact Vietnamese keyword research with verified versus missing data and collapsible detail", async () => {
    await render("needs_fact_check", true, true, {
      status: "connected", source: "trends.ytuong.ai", marketplace: "etsy",
      query: "oh holy night", as_of_date: "2026-11-12",
      median_data_age_days: 78, total_listings: 11245, total_sellers: 3227,
      dataset_note: "Indexed Etsy subset; not TikTok Shop search data.",
      keywords: [
        {keyword: "oh holy night", status: "no_data", listings: null,
          competition: null, as_of_date: "2026-11-12"},
        {keyword: "christmas sweatshirt", status: "connected", listings: 11245,
          competition: "very_high", as_of_date: "2026-11-12"},
        {keyword: "christmas crewneck", status: "connected", listings: 3373,
          competition: "high", as_of_date: "2026-11-12"},
      ],
    });
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const rows = document.querySelectorAll(".etsy-tiktok-term-row");
    expect(rows).toHaveLength(3);
    expect(Array.from(rows, row => Array.from(row.children, cell => cell.textContent))).toEqual([
      ["christmas crewneck", "3.373", "Cao"],
      ["christmas sweatshirt", "11.245", "Rất cao"],
      ["oh holy night", "—", "—"],
    ]);
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog?.textContent).toContain("2/3 từ khóa có số liệu");
    expect(dialog?.textContent).toContain("Chưa có số liệu");
    expect(dialog?.textContent).toContain("Rất cao");
    expect(dialog?.textContent).toContain("Cao");
    expect(dialog?.textContent).toContain("2. Nội dung TikTok Shop");
    expect(Array.from(document.querySelectorAll(".etsy-tiktok-keyword-name"), node => node.textContent))
      .toEqual(["christmas crewneck", "christmas sweatshirt", "oh holy night"]);
    const toggle = dialog?.querySelector<HTMLButtonElement>(".etsy-tiktok-text-button");
    await act(async () => {toggle?.click();});
    expect(toggle?.getAttribute("aria-expanded")).toBe("false");
    expect(dialog?.querySelector(".etsy-tiktok-keyword-table")).toBeNull();
    await act(async () => {toggle?.click();});
    expect(dialog?.querySelectorAll(".etsy-tiktok-keyword-table tbody tr")).toHaveLength(3);
    expect(dialog?.querySelector(".etsy-tiktok-qa-details")).toBeNull();
  });

  it("sorts the entire research set before selecting the three least competitive keywords", async () => {
    const keywords = Array.from({length: 5}, (_, i) => ({
      keyword: "keyword " + (i + 1), status: "connected", listings: 100 + i,
      competition: ["high", "very_high", "medium", "low", "Very Low"][i], as_of_date: "2026-11-12",
    }));
    await render("needs_fact_check", true, true, {
      status: "connected", source: "trends.ytuong.ai", marketplace: "etsy",
      query: "keyword", dataset_note: "Indexed Etsy subset; not TikTok Shop search data.", keywords,
    });
    const trigger = document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open");
    expect(Array.from(trigger?.querySelectorAll(".etsy-tiktok-term") || [], row => row.textContent))
      .toEqual(["keyword 5", "keyword 4", "keyword 3"]);
    await act(async () => {trigger?.click();});
    expect(Array.from(document.querySelectorAll(".etsy-tiktok-keyword-name"), node => node.textContent))
      .toEqual(["keyword 5", "keyword 4", "keyword 3", "keyword 1", "keyword 2"]);
    expect(keywords[0].keyword).toBe("keyword 1");
  });

  it("breaks ties by listing count and keeps unknown or unverified levels last", async () => {
    const row = {status: "connected", listings: 40, competition: "low", as_of_date: "2026-11-12"};
    await render("needs_fact_check", true, true, {
      status: "connected", source: "trends.ytuong.ai", marketplace: "etsy",
      query: "keyword", dataset_note: "Indexed Etsy subset", keywords: [
        {...row, keyword:"missing date", as_of_date:null, competition:"very_low"},
        {...row, keyword:"unknown level", competition:"other"},
        {...row, keyword:"forty"},
        {...row, keyword:"zero", listings:0},
        {...row, keyword:"high", competition:"high", listings:1},
      ],
    });
    expect(Array.from(document.querySelectorAll(".etsy-tiktok-term"), node => node.textContent))
      .toEqual(["zero", "forty", "high"]);
    await act(async () => {document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();});
    expect(Array.from(document.querySelectorAll(".etsy-tiktok-keyword-name"), node => node.textContent))
      .toEqual(["zero", "forty", "high", "missing date", "unknown level"]);
  });

  it("refreshes YTrends for an existing draft without Gemini or listing queue", async () => {
    const {fetchMock, onQueued} = await render("needs_fact_check");
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    const refresh = Array.from(dialog?.querySelectorAll<HTMLButtonElement>("button") || [])
      .find(button => button.textContent?.includes("Cập nhật YTrends"));
    expect(refresh).toBeDefined();
    expect(fetchMock.mock.calls.filter(c => c[1]?.method === "POST")).toHaveLength(0);
    await act(async () => {refresh?.click();});
    expect(fetchMock.mock.calls.filter(c =>
      String(c[0]).endsWith("/tiktok-listing/ytrends/refresh") &&
      c[1]?.method === "POST")).toHaveLength(1);
    expect(dialog?.textContent).toContain("36 listings");
    expect(onQueued).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls.some(c =>
      String(c[0]).endsWith("/tiktok-listing/queue"))).toBe(false);
  });

  it("re-generates a completed draft with YTrends and preserves the previous copy", async () => {
    const {fetchMock, onQueued} = await render("needs_fact_check");
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    const regeneration = Array.from(dialog?.querySelectorAll<HTMLButtonElement>("button") || [])
      .find(button => button.textContent?.includes("Tạo lại với Codex + YTrends"));
    expect(regeneration).toBeDefined();
    expect(fetchMock.mock.calls.filter(c => c[1]?.method === "POST")).toHaveLength(0);
    await act(async () => {regeneration?.click();});
    expect(fetchMock.mock.calls.filter(c =>
      String(c[0]).endsWith("/tiktok-listing/regenerate") &&
      c[1]?.method === "POST")).toHaveLength(1);
    expect(dialog?.textContent).toContain(draft.title);
    expect(dialog?.textContent).not.toContain("Tạo lại với Codex + YTrends");
    expect(dialog?.textContent).not.toContain("Đang xem bản nháp trước");
    expect(dialog?.textContent).not.toContain("Engine: Codex CLI · ChatGPT");
    expect(dialog?.querySelector(".etsy-tiktok-history-toggle")).toBeNull();
    expect(dialog?.querySelector(".etsy-tiktok-skill-meta")).toBeNull();
    expect(onQueued).not.toHaveBeenCalled();
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-dialog-header button")?.click();
    });
    expect(onQueued).toHaveBeenCalledTimes(1);
  });

  it("queues from the Picked row on explicit click without opening the dialog", async () => {
    const {fetchMock, onQueued} = await render("not_queued");
    expect(document.querySelector(".etsy-tiktok-listing-open .etsy-tiktok-empty-preview")
      ?.textContent).toBe("Chưa có bản nháp SEO");
    expect(document.querySelector(".etsy-tiktok-queue-action")?.textContent).toBe("Tạo SEO");
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === "POST")).toHaveLength(0);
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-queue-action")?.click();
    });
    expect(fetchMock.mock.calls.filter(call =>
      String(call[0]).endsWith("/tiktok-listing/queue") &&
        call[1]?.method === "POST")).toHaveLength(1);
    expect(onQueued).toHaveBeenCalledTimes(1);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });
  it("offers explicit failed-job retry, preserving the open modal until close", async () => {
    const {fetchMock, onQueued} = await render("failed");
    const preview = document.querySelector(".etsy-tiktok-listing-open");
    expect(preview?.textContent).not.toContain("Mở SEO");
    expect(preview?.querySelector(".etsy-tiktok-open-hint")).toBeNull();
    expect(preview?.querySelector(".etsy-tiktok-state.is-failed")?.textContent).toBe("Tạo lỗi");
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    const retry = Array.from(document.querySelectorAll<HTMLButtonElement>(
      ".etsy-tiktok-dialog-actions button")).find(button =>
      button.textContent?.includes("Retry failed draft"));
    expect(retry).toBeDefined();
    await act(async () => {retry?.click();});
    expect(fetchMock.mock.calls.some(call =>
      String(call[0]).endsWith("/tiktok-listing/retry") &&
        call[1]?.method === "POST")).toBe(true);
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    expect(onQueued).not.toHaveBeenCalled();
    await act(async () => {
      document.querySelector<HTMLButtonElement>(
        ".etsy-tiktok-dialog-header button")?.click();
    });
    expect(onQueued).toHaveBeenCalledTimes(1);
  });
  it("hides all queue actions when the worker is disabled or user is read-only", async () => {
    await render("not_queued", false);
    expect(document.querySelector(".etsy-tiktok-queue-action")).toBeNull();
    await act(async () => {
      document.querySelector<HTMLButtonElement>(".etsy-tiktok-listing-open")?.click();
    });
    expect(document.querySelector('[role="dialog"]')?.textContent).not.toContain("Run listing skill");
  });
  it("permits only never-queued or failed status for paid manual dispatch", () => {
    expect(canQueueTikTokDraft("not_queued")).toBe(true);
    expect(canQueueTikTokDraft("failed")).toBe(true);
    for (const status of ["pending", "retry", "processing", "needs_fact_check", "cancelled"]) {
      expect(canQueueTikTokDraft(status)).toBe(false);
    }
  });
});
