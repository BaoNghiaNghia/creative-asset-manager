import { spyFetch, type ListingImageGallery } from "./api";

type Read = {
  key: string;
  signal: AbortSignal;
  resolve: (value: ListingImageGallery) => void;
  reject: (reason: unknown) => void;
};

let queued: Read[] = [];
export function readInlineGallery(key: string, signal: AbortSignal): Promise<ListingImageGallery> {
  return new Promise((resolve, reject) => {
    if (!queued.length) queueMicrotask(flush);
    queued.push({key, signal, resolve, reject});
  });
}

function flush() {
  const reads = queued;
  queued = [];
  const grouped = new Map<string, Read[]>();
  for (const read of reads) {
    if (read.signal.aborted) { read.reject(read.signal.reason); continue; }
    const list = grouped.get(read.key) || [];
    list.push(read);
    grouped.set(read.key, list);
  }
  const keys = [...grouped.keys()];
  for (let start=0; start<keys.length; start+=12) {
    const part = keys.slice(start, start+12);
    void load(part, part.flatMap(key => grouped.get(key)!));
  }
}

async function load(keys: string[], reads: Read[]) {
  const controller = new AbortController();
  const onAbort = () => {
    if (reads.every(read => read.signal.aborted)) controller.abort();
  };
  for (const read of reads) read.signal.addEventListener("abort", onAbort);
  try {
    const options = {signal: controller.signal};
    const items = keys.length === 1
      ? [await spyFetch<ListingImageGallery>("/listings/" + encodeURIComponent(keys[0]) + "/listing-images", options)]
      : (await spyFetch<{items: ListingImageGallery[]}>("/listing-galleries?keys=" +
          keys.map(encodeURIComponent).join(","), options)).items;
    const results = new Map(items.map(item => [item.listingKey, item]));
    for (const read of reads) {
      const item = results.get(read.key);
      if (read.signal.aborted) read.reject(read.signal.reason);
      else if (!item) read.reject(new Error("Không tìm thấy bộ ảnh của sản phẩm"));
      else read.resolve(item);
    }
  } catch (error) {
    for (const read of reads) read.reject(error);
  } finally {
    for (const read of reads) read.signal.removeEventListener("abort", onAbort);
  }
}
