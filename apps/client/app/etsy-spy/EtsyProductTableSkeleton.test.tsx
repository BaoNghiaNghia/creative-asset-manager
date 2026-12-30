// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { EtsyProductTableSkeleton } from "./EtsyProductTableSkeleton";

const common = [
  { id: "pageTitle", text: "Product / Etsy" },
  { id: "design", text: "Design" },
  { id: "redesign", text: "Redesign" },
];
const rest = [
  { id: "keywordSms", text: "Keyword SMS" },
  { id: "occasion", text: "Occasion" },
  { id: "badge", text: "Etsy Badge" },
  { id: "metrics", text: "Demand" },
  { id: "observedAt", text: "Observed" },
  { id: "listingIdeas", text: "Listing Ideas" },
];
const eligible = [common[0], { id: "trademark", text: "Trademark" }, ...common.slice(1), ...rest];
const picked = [
  common[0], { id: "trademark", text: "TM" }, ...common.slice(1),
  { id: "tiktokListing", text: "TikTok SEO" },
  { id: "listingImage", text: "Media" },
  { id: "videoUgc", text: "Video UGC" },
  ...rest,
];

describe("Etsy product table loading skeleton", () => {
  for (const scope of ["eligible", "picked"] as const) {
    it("preserves the " + scope + " column layout with bounded inert placeholders", () => {
      const columns = scope === "picked" ? picked : eligible;
      const host = document.createElement("div");
      host.innerHTML = renderToStaticMarkup(
        <EtsyProductTableSkeleton columns={columns} scope={scope} selectable />
      );
      const table = host.querySelector("table")!;
      expect(table.dataset.etsyLayout).toBe(scope);
      expect(table.getAttribute("aria-hidden")).toBe("true");
      expect(host.querySelector("[role=status]")?.textContent).toContain(
        scope === "picked" ? "Picked" : "Eligible listings"
      );
      expect(table.querySelectorAll("col")).toHaveLength(columns.length + 2);
      expect(table.querySelectorAll("thead th")).toHaveLength(columns.length + 2);
      const rows = table.querySelectorAll("tbody tr");
      expect(rows).toHaveLength(12);
      for (const row of rows) {
        expect(row.querySelectorAll("td")).toHaveLength(columns.length + 2);
        expect(row.querySelectorAll("[data-etsy-col=occasion] .is-pill").length).toBeLessThanOrEqual(4);
      }
      expect(table.querySelectorAll('td[data-etsy-col="trademark"] .is-pill')).toHaveLength(12);
      expect(table.querySelector("button, input, a, img, select")).toBeNull();
      expect(Boolean(table.querySelector("[data-etsy-col=listingImage]"))).toBe(scope === "picked");
    });
  }
  it("omits the checkbox column when selection is unavailable", () => {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(
      <EtsyProductTableSkeleton columns={eligible} scope="eligible" selectable={false} />
    );
    expect(host.querySelector(".etsy-col-select, .etsy-select-header, .etsy-select-cell")).toBeNull();
  });
});
