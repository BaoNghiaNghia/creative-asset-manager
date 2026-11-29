// @vitest-environment jsdom
import {afterEach, describe, expect, it, vi} from "vitest";
import {act} from "react";
import {createRoot, type Root} from "react-dom/client";
import {ProductThumbnail} from "./EtsySpyPage";
import {spyFetch} from "./api";

vi.mock("./api", async original => {
  const actual = await original<typeof import("./api")>();
  return {...actual, spyFetch: vi.fn()};
});
const mockFetch = vi.mocked(spyFetch);
(globalThis as typeof globalThis & {IS_REACT_ACT_ENVIRONMENT: boolean}).IS_REACT_ACT_ENVIRONMENT = true;
const old = "https://i.etsystatic.com/123/il_fullxfull.old.jpg";
const next = "https://i.etsystatic.com/123/il_fullxfull.new.jpg";
describe("thumbnail source replacement", () => {
  let root: Root | undefined;
  let host: HTMLDivElement | undefined;
  const show = async (canEdit = true) => {
    host = document.createElement("div"); document.body.append(host);
    root = createRoot(host);
    const changed = vi.fn();
    await act(async () => root?.render(<ProductThumbnail thumb={old} full={old}
      url={null} title="Shirt" listingKey="1234567890" canEdit={canEdit} onChanged={changed}/>));
    await act(async () => host?.querySelector("a")?.dispatchEvent(new MouseEvent("contextmenu", {
      bubbles: true, cancelable: true, clientX: 30, clientY: 40,
    })));
    return changed;
  };
  afterEach(async () => {
    await act(async () => root?.unmount()); host?.remove(); mockFetch.mockReset();
  });
  it("does not override the browser context menu without manage access", async () => {
    await show(false);
    expect(document.querySelector(".etsy-thumbnail-menu")).toBeNull();
  });
  it("previews a validated image, sends once and refreshes the listing", async () => {
    const changed = await show();
    const item = document.querySelector<HTMLButtonElement>("[role=menuitem]");
    expect(item?.textContent).toContain("tách lại design");
    await act(async () => item?.click());
    const input = document.querySelector<HTMLInputElement>(".etsy-thumbnail-dialog input")!;
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    const enter = async (url: string) => {
      await act(async () => {set.call(input, url); input.dispatchEvent(new Event("input", {bubbles:true}));});
    };
    const submit = document.querySelector<HTMLButtonElement>(".etsy-thumbnail-dialog button[type=submit]")!;
    await enter("https://evil.example/a.jpg");
    expect(submit.disabled).toBe(true);
    await enter(next);
    expect(submit.disabled).toBe(true);
    await act(async () => document.querySelector<HTMLImageElement>('img[alt="Ảnh mới"]')?.dispatchEvent(new Event("load")));
    expect(submit.disabled).toBe(false);
    mockFetch.mockResolvedValue({ok:true});
    await act(async () => {submit.click(); submit.click();});
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(mockFetch).toHaveBeenCalledWith("/listings/1234567890/thumbnail/reextract",
      {method:"POST", body:JSON.stringify({image_url:next})});
    expect(changed).toHaveBeenCalledOnce();
    expect(document.querySelector(".etsy-thumbnail-dialog")).toBeNull();
  });
});
