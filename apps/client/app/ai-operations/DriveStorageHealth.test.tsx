import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { DriveStorageHealth } from "./ProvidersConfiguration";

it("shows actual bounded queue metrics and indicates snapshot scope", () => {
  const markup = renderToStaticMarkup(<DriveStorageHealth health={{enabled:true, active:2, limit:3, waiting:4, activeLarge:1, transient:5, journalPending:2, journalMaxStripe:96, cooldownSeconds:8}} />);
  for (const s of ["2/3", "Journal cần đối soát", "Backoff", "toàn VPS", "tích lũy"]) expect(markup).toContain(s);
  expect(markup).not.toContain("NaN");
});

it("does not fabricate counters when the API cannot verify health", () => {
  expect(renderToStaticMarkup(<DriveStorageHealth />)).toContain("Chưa có số liệu");
  expect(renderToStaticMarkup(<DriveStorageHealth health={{enabled:false, unavailable:true}} />)).toContain("Chưa đọc được trạng thái");
  expect(renderToStaticMarkup(<DriveStorageHealth health={{enabled:true}} />)).toContain("—");
});
