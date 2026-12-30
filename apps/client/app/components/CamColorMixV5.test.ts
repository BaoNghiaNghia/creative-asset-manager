// @ts-expect-error Vitest resolves this Node-only CSS source import.
import { readFileSync, readdirSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("CAM Rounded Color Icon V2 navigation assets", () => {
  it("contains the 35 approved rounded vector icons and restrained color palette", () => {
    const folder = new URL("../../assets/navigation/", import.meta.url);
    const icons = (readdirSync(folder) as string[]).filter(name => name.endsWith(".svg")).sort();
    const expected = [
      "access-management", "ai-analysis", "ai-operations", "amazon-spy", "asset-explorer",
      "branding-dna", "configuration", "cost-usage", "creative-pipeline",
      "embroly", "etsy-spy", "gatorhats-products", "gatorhats-reviews",
      "inventory-daily", "job-queue", "pipeline-overview", "pod-extract",
      "pod-library", "pod-orders", "pod-overview", "pod-personalization",
      "pod-print-ready", "pod-production", "pod-restore", "pod-upscale",
      "processing", "providers", "realistic-review-ugc", "review-board",
      "scout-ugc", "shop", "shopify", "tiktokshop", "video-generation",
      "videos", "visual-search",
    ].map(name => name + ".svg").sort();
    expect(icons).toEqual(expected);
    const palette = new Set(["#142344", "#A8D2FF", "#6FE0C6", "#B7F5C8", "#D8DCE6", "#FFFFFF", "#4398EC", "#30A969"]);
    for (const name of icons) {
      const svg: string = readFileSync(new URL(name, folder), "utf8");
      expect(svg, name).toContain('viewBox="0 0 24 24"');
      expect(svg, name).toContain('stroke="#142344"');
      expect(svg, name).toContain('stroke-linecap="round"');
      expect(svg, name).toContain('stroke-linejoin="round"');
      const colors = svg.match(/#[0-9a-f]{6}/gi) ?? [];
      expect(colors.some(color => color !== "#142344" && color !== "#FFFFFF"), name).toBe(true);
      for (const color of colors) expect(palette.has(color), name + ": " + color).toBe(true);
      expect(svg, name).not.toMatch(/<script|<foreignObject|https?:\/\/(?!www\.w3\.org)|\bon\w+\s*=/i);
    }
  });
  it("loads the local variable font and shared V5 styles", () => {
    const boot = readFileSync(new URL("../main.tsx", import.meta.url), "utf8");
    expect(boot).toContain('import "@fontsource-variable/inter";');
    expect(boot).toContain('import "../styles/cam-color-mix-v5.css";');
  });
});
