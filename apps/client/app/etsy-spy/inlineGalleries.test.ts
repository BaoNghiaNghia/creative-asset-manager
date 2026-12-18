import { beforeEach, expect, it, vi } from "vitest";
import { spyFetch } from "./api";
import { readInlineGallery } from "./inlineGalleries";
vi.mock("./api", () => ({spyFetch: vi.fn()}));
const fetcher = vi.mocked(spyFetch);
const item = (listingKey: string) => ({listingKey, total: 0, groups: []});
const read = (key: string, ctl = new AbortController()) => readInlineGallery(key, ctl.signal);
beforeEach(() => { fetcher.mockReset(); });

it("groups 12 nearby rows, deduplicates IDs, matches by key and isolates missing rows", async () => {
  const keys = Array.from({length:13}, (_,i)=>String(10000+i));
  fetcher.mockResolvedValueOnce({items:keys.slice(1,12).reverse().map(item)}).mockResolvedValueOnce(item(keys[12]));
  const result = await Promise.allSettled([...keys.map(key=>read(key)), read(keys[1])]);
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(fetcher.mock.calls[0][0]).toBe("/listing-galleries?keys="+keys.slice(0,12).join(","));
  expect(fetcher.mock.calls[1][0]).toBe("/listings/10012/listing-images");
  expect(result[0].status).toBe("rejected");
  for (let i=1; i<result.length; i++)
    expect(result[i]).toEqual({status:"fulfilled",value:item(keys[i] ?? keys[1])});
});

it("cancels stale rows without cancelling another consumer", async () => {
  const first=new AbortController(), second=new AbortController();
  fetcher.mockImplementationOnce(async (_,opts)=>{
    first.abort();
    expect(opts?.signal?.aborted).toBe(false);
    return {items:[item("10000"),item("10001")]};
  });
  const results=await Promise.allSettled([read("10000",first),read("10001",second)]);
  expect(results.map(r=>r.status)).toEqual(["rejected","fulfilled"]);
  await expect(read("10000",first)).rejects.toBeDefined();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("never fans out failed or denied requests", async () => {
  fetcher.mockRejectedValueOnce(new Error("403"));
  const results=await Promise.allSettled([read("10000"),read("10001")]);
  expect(results.map(r=>r.status)).toEqual(["rejected","rejected"]);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
