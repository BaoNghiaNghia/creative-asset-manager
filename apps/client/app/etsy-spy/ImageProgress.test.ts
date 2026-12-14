import { describe, expect, it } from "vitest";
import { progressText } from "./ImageProgress";
import type { Listing } from "./api";

function status(state: string, accepted = 0, captured = 0, expected = 2) {
  return progressText({extraction: {status: "needs_ai", extension_progress: {
    state, accepted, captured, expected,
  }}} as Listing);
}
describe("Image progress is independent of the worker receipt", () => {
  it("uses CAM receipts to count PNGs", () => {
    expect(status("queued")).toBe("Đã nhận job");
    expect(status("waiting_result")).toBe("Đang tạo ảnh");
    expect(status("waiting_sync", 0, 2)).toContain("chờ đồng bộ");
    expect(status("partial_timeout", 1, 1)).toContain("1/2 PNG");
    expect(status("received", 2, 2)).toBe("Đã nhận 2/2 PNG");
  });
  it("omits receipt captions under one or more thumbnails but keeps active states", () => {
    const withDesigns = (count: number, state?: string, expected?: number) =>
      progressText({
        designs: Array.from({ length: count }, (_, id) => ({ id: String(id) })),
        extraction: {
          status: "needs_review", job_id: "job",
          extension_progress: state ? { state, accepted: count, expected } : undefined,
        },
      } as Listing);
    expect(withDesigns(1, "received")).toBe("");
    expect(withDesigns(2, "received")).toBe("");
    expect(withDesigns(2, "received", 2)).toBe("");
    expect(withDesigns(1)).toBe("");
    expect(withDesigns(0)).toBe("Đã nhận PNG");
    expect(withDesigns(1, "waiting_result", 2)).toBe("Đang tạo ảnh");
    expect(withDesigns(1, "partial_timeout", 2)).toBe("Còn vị trí quá hạn");
  });
  it("does not misrepresent a hold or an unconfirmed send", () => {
    expect(status("send_unconfirmed")).toBe("Chưa xác nhận gửi");
    expect(status("timeout_review")).toContain("ảnh trả muộn");
    expect(status("observation_stale")).not.toContain("Đang tạo");
  });
});
