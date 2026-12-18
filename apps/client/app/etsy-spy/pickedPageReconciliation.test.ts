import { describe, expect, it } from "vitest";
import { pickedBackoff, pickedPollInterval, reconcilePickedPage } from "./pickedPageReconciliation";
import type { Listing, Page } from "./api";

const row = (listingKey: string, status = "pending") =>
  ({ listingKey, picked: true, pageTitle: "Sample " + listingKey,
    designs: [], tiktokListing: { status } }) as unknown as Listing;

const page = (items: Listing[], total = items.length): Page<Listing> => ({
  items, page: 1, page_size: 50, total, pages: 1,
  last_synced_at: "2026-11-12T12:00:00Z", source_status: "online",
});

describe("Picked background poll reconciliation", () => {
  it("polls active TikTok jobs in one 15s request, but idle Picked every 30s", () => {
    expect(pickedPollInterval([row("a", "pending")])).toBe(15_000);
    expect(pickedPollInterval([row("a", "retry")])).toBe(15_000);
    expect(pickedPollInterval([row("a", "processing")])).toBe(15_000);
    expect(pickedPollInterval([row("a", "completed")])).toBe(30_000);
    expect(pickedPollInterval([row("a", "needs_fact_check")])).toBe(30_000);
    expect(pickedPollInterval([])).toBe(30_000);
  });

  it("ignores identical polls and timestamp-only updates without resetting row identity", () => {
    const old = page([row("a"), row("b")]);
    const incoming = { ...page([row("a"), row("b")]),
      last_synced_at: "2026-11-12T12:00:30Z" };
    expect(reconcilePickedPage(old, incoming)).toBe(old);
  });

  it("updates only the changed job or Design while reusing other rows", () => {
    const unchanged = row("a");
    const old = page([unchanged, row("b")]);
    const updated = page([row("a"), row("b", "completed")]);
    const result = reconcilePickedPage(old, updated);
    expect(result).not.toBe(old);
    expect(result.items[0]).toBe(unchanged);
    expect(result.items[1].tiktokListing?.status).toBe("completed");
  });

  it("refreshes an empty Eligible result when its diagnostic changes", () => {
    const old = { ...page([]), visibilityDiagnostic: { listingKey: "911912150", reason: "later" } };
    const identical = { ...page([]), visibilityDiagnostic: { ...old.visibilityDiagnostic } };
    expect(reconcilePickedPage(old, identical)).toBe(old);
    const changed = { ...page([]), visibilityDiagnostic: { listingKey: "911912150", reason: "different_observed_day" } };
    expect(reconcilePickedPage(old, changed).visibilityDiagnostic).toEqual(changed.visibilityDiagnostic);
    const restored = page([row("911912150")]);
    expect(reconcilePickedPage(changed, restored)).toEqual(restored);
  });

  it("respects listing reorder, removal, totals and source status", () => {
    const a = row("a"), b = row("b");
    const old = page([a, b]);
    const reordered = reconcilePickedPage(old, page([row("b"), row("a")]));
    expect(reordered.items).toEqual([b, a]);
    expect(reordered.items[0]).toBe(b);
    expect(reconcilePickedPage(old, page([row("a")])).items).toHaveLength(1);
    expect(reconcilePickedPage(old, page([row("a"), row("b")], 42)).total).toBe(42);
    expect(reconcilePickedPage(old, { ...page([row("a"), row("b")]),
      source_status: "offline" }).source_status).toBe("offline");
  });
});

it("slows unchanged media, caps errors and resumes immediately on focus or progress", () => {
  const cadence = pickedBackoff(15_000);
  const ticks = (count: number) => Array.from({length:count}, () => cadence.due(false));
  for (let i=0; i<6; i++) {
    cadence.record("same", true);
    expect(cadence.due(false)).toBe(true);
  }
  cadence.record("changed", false);
  expect(cadence.due(false)).toBe(true);
  for (const skip of [0, 1, 1, 3, 3]) {
    cadence.record("same", false);
    expect(ticks(skip+1)).toEqual([...Array(skip).fill(false), true]);
  }
  for (const skip of [1, 3, 7, 7]) {
    cadence.record("failed", false);
    expect(ticks(skip+1)).toEqual([...Array(skip).fill(false), true]);
  }
  cadence.record("failed", false);
  expect(cadence.due(true)).toBe(true);
  cadence.record("same", false);
  expect(cadence.due(false)).toBe(true);
});
