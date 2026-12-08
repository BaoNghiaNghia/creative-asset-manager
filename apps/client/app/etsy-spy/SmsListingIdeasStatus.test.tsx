// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { SmsListingIdeasStatus } from "./SmsListingIdeasStatus";
import type { SmsListingIdea } from "./api";

describe("SMS listing ideas status", () => {
  it("formats idea codes without changing status labels or source identities", () => {
    const ideas: SmsListingIdea[] = [
      {ideaId:"idea-1", ideaCode:"I1742", status:"open", workflow:"idea", observedAt:null, evidence:"sms_open_list"},
      {ideaId:"idea-2", ideaCode:"I1757", status:"discarded", workflow:"idea", observedAt:null, evidence:"sms_discarded_list"},
      {ideaId:"idea-3", ideaCode:"I1812", status:"deleted", workflow:null, observedAt:null, evidence:"sms_explicit_delete_event"},
    ];
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<SmsListingIdeasStatus ideas={ideas}/>);
    const strip = host.querySelector(".etsy-listing-idea-status-stack");
    expect(strip?.querySelectorAll(".etsy-listing-idea-status")).toHaveLength(3);
    expect(strip?.querySelector(".status-open")?.textContent).toBe("✓ Listing Ideas I- 1742");
    expect(strip?.querySelector(".status-discarded")?.textContent).toBe("Discarded I- 1757");
    expect(strip?.querySelector(".status-deleted")?.textContent).toBe("Deleted I- 1812");
    expect(strip?.querySelector(".status-open strong")?.textContent).toBe("I- 1742");
    expect(ideas[0].ideaCode).toBe("I1742");
  });
  it("renders no badge when there are no observations", () => {
    expect(renderToStaticMarkup(<SmsListingIdeasStatus ideas={[]}/>)).toBe("");
  });
});
