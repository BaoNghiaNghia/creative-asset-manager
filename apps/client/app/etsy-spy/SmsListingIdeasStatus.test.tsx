// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { SmsListingIdeasStatus } from "./SmsListingIdeasStatus";
import type { SmsListingIdea } from "./api";

describe("SMS listing ideas status", () => {
  it("shows status symbol, compact idea code and trailing SMS icon in each badge", () => {
    const ideas: SmsListingIdea[] = [
      {ideaId:"idea-1", ideaCode:"I1672", status:"open", workflow:"idea", observedAt:null, evidence:"sms_open_list"},
      {ideaId:"idea-2", ideaCode:"I1673", status:"discarded", workflow:"idea", observedAt:null, evidence:"sms_discarded_list"},
      {ideaId:"idea-3", ideaCode:"I1812", status:"deleted", workflow:null, observedAt:null, evidence:"sms_explicit_delete_event"},
      {ideaId:"idea-4", ideaCode:"I1813", status:"unverified", workflow:null, observedAt:null, evidence:"sms_direct_not_found"},
      {ideaId:"idea-5", ideaCode:"I1814", status:"reported", workflow:null, observedAt:null, evidence:"historical_sms_readback"},
    ];
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<SmsListingIdeasStatus ideas={ideas}/>);
    const strip = host.querySelector(".etsy-listing-idea-status-stack");
    expect(strip?.querySelectorAll(".etsy-listing-idea-status")).toHaveLength(5);
    for (const badge of Array.from(strip?.querySelectorAll(".etsy-listing-idea-status") ?? [])) {
      const icon = badge.lastElementChild;
      expect(icon?.tagName).toBe("IMG");
      expect(icon?.getAttribute("src")).toBe("/brands/sms-favicon.png");
      expect(icon?.getAttribute("alt")).toBe("");
      expect(icon?.getAttribute("width")).toBe("12");
      expect(icon?.getAttribute("height")).toBe("12");
      expect(icon?.previousElementSibling?.tagName).toBe("STRONG");
    }
    expect(strip?.querySelector(".status-open")?.textContent).toBe("✓ I-1672");
    expect(strip?.querySelector(".status-discarded")?.textContent).toBe("✘ I-1673");
    expect(strip?.querySelector(".status-deleted")?.textContent).toBe("✘ I-1812");
    expect(strip?.querySelector(".status-unverified")?.textContent).toBe("? I-1813");
    expect(strip?.querySelector(".status-reported")?.textContent).toBe("… I-1814");
    expect(strip?.querySelector(".status-open strong")?.textContent).toBe("I-1672");
    expect(strip?.querySelector(".status-discarded")?.getAttribute("title")).toContain("Discarded");
    expect(strip?.querySelector(".status-deleted")?.getAttribute("title")).toContain("Deleted");
    expect(ideas[0].ideaCode).toBe("I1672");
  });
  it("renders no badge when there are no observations", () => {
    expect(renderToStaticMarkup(<SmsListingIdeasStatus ideas={[]}/>)).toBe("");
  });
});
