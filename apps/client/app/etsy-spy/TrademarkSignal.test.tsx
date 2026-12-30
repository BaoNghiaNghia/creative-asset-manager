// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { TrademarkSignal } from "./TrademarkSignal";
import type { Listing } from "./api";

function signal(fields: Partial<Listing>) {
  const item = { listingKey: "123", tm: "no_match", tmStatus: "complete", ...fields } as Listing;
  const root = document.createElement("div");
  root.innerHTML = renderToStaticMarkup(<TrademarkSignal item={item} />);
  return root.querySelector<HTMLElement>(".etsy-title-tm")!;
}

describe("Compact TM status", () => {
  it.each([
    ["pending_scan", "Chờ soi PNG"],
    ["awaiting_design", "Chờ tách PNG"],
    ["no_match", "Chưa trùng"],
  ])("distinguishes design state %s from a complete scan", (tmDesign, label) => {
    const el = signal({ tmDesign });
    expect(el.dataset.state).toBe(tmDesign);
    expect(el.querySelector("button")?.textContent).toBe(label);
    expect(el.querySelector("dialog")).toBeNull();
  });
  it("retains the full conflict and SMS rejection even for a long combined match", () => {
    const phrase = "A very long phrase that must remain readable in the details";
    const el = signal({
      tm: "LIVE", tmTriggerSurface: "both", tmPrimaryConflict: phrase,
      tmSms: { code: "review", asOf: "2026-12-30" },
    });
    expect(el.querySelector(".etsy-tm-label")?.textContent).toBe("Title + Design");
    expect(el.querySelector("button")?.title).toContain(phrase);
    expect(el.querySelector("button")?.getAttribute("aria-label")).toContain("SMS đã loại");
    expect(el.querySelector(".etsy-tm-phrase")?.textContent).toBe(phrase);
  });
  it("hides stale matches when running and treats unknown states as unverified", () => {
    const el = signal({ tm: "LIVE", tmStatus: "running", tmPrimaryConflict: "Stale match" });
    expect(el.dataset.state).toBe("running");
    expect(el.innerHTML).not.toContain("Stale match");
    expect(signal({tm: "unexpected"}).dataset.state).toBe("unverified");
  });
  it("highlights safe_scrub_seo when competitor SEO filler will be auto-scrubbed", () => {
    const el = signal({
      tm: "no_match",
      tmDesign: "no_match",
      tmDecision: "safe_scrub_seo",
      tmScrubTerms: ["cool aunt"],
      tmVisualStage: "mockup_triage",
    });
    expect(el.dataset.state).toBe("no_match");
    expect(el.dataset.decision).toBe("safe_scrub_seo");
    expect(el.querySelector(".etsy-tm-label")?.textContent).toBe("Sạch · Lọc SEO");
    expect(el.querySelector("button")?.title).toContain("cool aunt");
  });
});
