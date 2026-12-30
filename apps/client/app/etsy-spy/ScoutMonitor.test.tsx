// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ScoutMonitor } from "./ScoutMonitor";

const get = vi.hoisted(() => vi.fn());
vi.mock("./api", () => ({ spyFetch: get }));
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("shows each station, keeps data on errors and stops polling on close", async () => {
  vi.useFakeTimers();
  const mount = document.createElement("div");
  document.body.append(mount);
  const root = createRoot(mount);
  const machine = { station: 1, machine: "A", status: "stalled", errors: 0, applied: true,
    roots: [{ keyword: "alpha", status: "done", matches: 2 }, { keyword: "beta", status: "failed", matches: 0 }] };
  get.mockResolvedValueOnce({ machines: [machine, { ...machine, station: 2, machine: "B",
    status: "running", roots: [{ keyword: "gamma", status: "no_results", matches: 0 }] }] })
    .mockRejectedValueOnce(new Error("offline"));
  try {
    await act(async () => root.render(<ScoutMonitor/>));
    expect(get).not.toHaveBeenCalled();
    const dialog = document.querySelector<HTMLDialogElement>(".scout-monitor")!;
    dialog.showModal = () => dialog.setAttribute("open","");
    await act(async () => mount.querySelector("button")!.click());
    expect(get.mock.calls[0][0]).toBe("/scout-progress");
    const stations = dialog.querySelectorAll("article");
    expect(stations).toHaveLength(2);
    expect(stations[0].textContent).toContain("Kẹt");
    expect(stations[0].textContent).toContain("1/2");
    expect(stations[1].textContent).toContain("1/1");
    expect(stations[1].textContent).not.toContain("alpha");
    await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
    expect(dialog.querySelector('[role="alert"]')).toBeTruthy();
    expect(dialog.textContent).toContain("gamma");
    await act(async () => { dialog.dispatchEvent(new Event("close")); });
    await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
    expect(get).toHaveBeenCalledTimes(2);
  } finally {
    await act(async () => root.unmount());
    mount.remove();
    vi.useRealTimers();
  }
});
