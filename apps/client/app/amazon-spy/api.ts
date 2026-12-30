export type AmazonSourceStatus = "online" | "sync_delayed" | "offline" | "unpaired";

export type AmazonOccasionCount = {
  key: string;
  count: number;
};

export type AmazonSpySummary = {
  marketplace: "amazon";
  source_status: AmazonSourceStatus;
  active_agents: number;
  last_seen_at: string | null;
  last_synced_at: string | null;
  last_inventory_at: string | null;
  eligible: number;
  listings: number;
  picked: number;
  later: number;
  blacklist: number;
  keywords: number;
  sessions: number;
  merch_count: number;
  pod_3p_count: number;
  occasions: AmazonOccasionCount[];
};

export type AmazonRedesignDesign = {
  job_id?: string;
  position?: string;
  variant?: number;
  label?: string;
  width?: number;
  height?: number;
  thumbnail_url?: string;
  download_url?: string;
  original_url?: string;
};

export type AmazonListingImageSlot = {
  packId: string;
  slot: number;
  garmentCode: string;
  placement?: string | null;
  thumbnailUrl: string;
  originalUrl: string;
  nativeWidth?: number | null;
  nativeHeight?: number | null;
};

export type AmazonListingImageBadge = {
  garmentCode: string;
  count: number;
  mainThumbnailUrl?: string | null;
  previewThumbnailUrl?: string | null;
};

export type AmazonExtractionInfo = {
  job_id: string | null;
  status: string;
  job_status: string | null;
  design_count: number;
  manual_qa_required?: boolean;
};

export type AmazonSpyListingItem = {
  marketplace: "amazon";
  listingKey: string;
  representativeAsin: string;
  sessionId: string;
  keyword: string;
  sourceKind: "search" | "shop";
  pageTitle: string;
  designPhrase: string | null;
  apparelType: string;
  fulfillmentClass: string;
  brandName: string | null;
  sellerName: string | null;
  merchantId: string | null;
  url: string;
  sourceShopUrl: string | null;
  fullImageUrl: string | null;
  thumbnailUrl: string | null;
  searchBadge: string | null;
  bestseller: boolean;
  priceUsd: number | null;
  boughtPastMonth: number | null;
  bsrClothing: number | null;
  bsrSub: number | null;
  bsrSubCategory: string | null;
  dateFirstAvailable: string | null;
  daysOnMarket: number | null;
  rating: number | null;
  itemReviews: number | null;
  demandScore: number;
  qualificationBucket: string;
  eligibilityGate: string | null;
  eligibilityLabel: string | null;
  occasionLane: string;
  tmRisk: string;
  occurrences: number;
  keywordCount: number;
  variationCount: number;
  scoreReasons: string[];
  keywordAliases: string[];
  keywordSms: string[];
  picked: boolean;
  pickedAt: string | null;
  later: boolean;
  laterManual: boolean;
  laterReason: string | null;
  observedAt: string | null;
  updatedAt: string | null;
  redesignListingKey?: string;
  extraction?: AmazonExtractionInfo;
  designs?: AmazonRedesignDesign[];
  listingImages?: AmazonListingImageBadge[];
  listingImageSlots?: AmazonListingImageSlot[];
};

export type AmazonListingsResponse = {
  items: AmazonSpyListingItem[];
  total: number;
  page: number;
  page_size: number;
  source_status: AmazonSourceStatus;
  active_agents: number;
  last_seen_at: string | null;
  last_synced_at: string | null;
};

export type AmazonKeywordItem = {
  keyword: string;
  occasionLane: string;
  sourceKind: string;
  status: string;
  tmRisk: string;
  priority: number;
  eligibleCount: number;
  topBoughtPastMonth: number;
  updatedAt: string | null;
};

export type AmazonKeywordsResponse = {
  items: AmazonKeywordItem[];
  total: number;
  page: number;
  page_size: number;
};

export type AmazonBlacklistItem = {
  phrase: string;
  createdAt: string;
};

export type AmazonAgentItem = {
  id: string;
  name: string;
  machineLabel: string | null;
  active: boolean;
  extensionVersion: string | null;
  localApiVersion: string | null;
  lastSeenAt: string | null;
  lastSyncedAt: string | null;
  lastInventoryAt: string | null;
  lastInventoryCount: number;
  createdAt: string;
};

export type AmazonPairedAgentCredential = {
  agent_id: string;
  name: string;
  token: string;
  tenant_id: string;
  route_prefix: string;
  notice?: string;
};

const API_BASE = "/api/v1/amazon-spy";

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: "include",
    ...init,
    headers,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const parsed = await res.json();
      if (typeof parsed?.detail === "string") detail = parsed.detail;
      else if (typeof parsed?.detail?.message === "string") detail = parsed.detail.message;
    } catch {
      // Keep status code fallback when body is not JSON.
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export function fetchAmazonSummary(signal?: AbortSignal): Promise<AmazonSpySummary> {
  return requestJson<AmazonSpySummary>("/summary", { signal });
}

export function fetchAmazonListings(
  params: {
    state: "eligible" | "picked" | "later";
    q?: string;
    occasion?: string;
    fulfillment?: string;
    source?: string;
    sort?: string;
    direction?: "asc" | "desc";
    page?: number;
    pageSize?: number;
  },
  signal?: AbortSignal,
): Promise<AmazonListingsResponse> {
  const search = new URLSearchParams();
  search.set("state", params.state);
  if (params.q?.trim()) search.set("q", params.q.trim());
  if (params.occasion && params.occasion !== "all") search.set("occasion", params.occasion);
  if (params.fulfillment && params.fulfillment !== "all") search.set("fulfillment", params.fulfillment);
  if (params.source && params.source !== "all") search.set("source", params.source);
  if (params.sort) search.set("sort", params.sort);
  if (params.direction) search.set("direction", params.direction);
  search.set("page", String(params.page ?? 1));
  search.set("page_size", String(params.pageSize ?? 50));
  return requestJson<AmazonListingsResponse>(`/listings?${search.toString()}`, { signal });
}

export function setAmazonListingPick(
  listingKey: string,
  picked: boolean,
): Promise<{ listingKey: string; picked: boolean; redesignQueued: boolean }> {
  return requestJson(`/listings/${encodeURIComponent(listingKey)}/pick`, {
    method: "PUT",
    body: JSON.stringify({ picked }),
  });
}

export function bulkSetAmazonListingPick(
  listingKeys: string[],
  picked: boolean,
): Promise<{ ok: boolean; count: number; redesignQueued: number }> {
  return requestJson("/listings/bulk-pick", {
    method: "POST",
    body: JSON.stringify({ listing_keys: listingKeys, picked }),
  });
}

export function setAmazonListingLater(
  listingKey: string,
  later: boolean,
  reason?: string,
): Promise<{ listingKey: string; later: boolean }> {
  return requestJson(`/listings/${encodeURIComponent(listingKey)}/later`, {
    method: "PUT",
    body: JSON.stringify({ later, ...(reason ? { reason } : {}) }),
  });
}

export function fetchAmazonBlacklist(
  signal?: AbortSignal,
): Promise<{ items: AmazonBlacklistItem[]; phrases: string[] }> {
  return requestJson("/blacklist", { signal });
}

export function addAmazonBlacklistPhrase(
  phraseOrPhrases: string | string[],
): Promise<{ ok: boolean; phrase: string; items?: AmazonBlacklistItem[]; phrases?: string[] }> {
  const payload = Array.isArray(phraseOrPhrases)
    ? { phrases: phraseOrPhrases }
    : { phrase: phraseOrPhrases };
  return requestJson("/blacklist", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function removeAmazonBlacklistPhrase(
  phrase: string,
): Promise<{ ok: boolean; phrase: string; items?: AmazonBlacklistItem[]; phrases?: string[] }> {
  return requestJson(`/blacklist?phrase=${encodeURIComponent(phrase)}`, {
    method: "DELETE",
  });
}

export function fetchAmazonKeywords(
  params: { q?: string; occasion?: string; page?: number; pageSize?: number },
  signal?: AbortSignal,
): Promise<AmazonKeywordsResponse> {
  const search = new URLSearchParams();
  if (params.q?.trim()) search.set("q", params.q.trim());
  if (params.occasion && params.occasion !== "all") search.set("occasion", params.occasion);
  search.set("page", String(params.page ?? 1));
  search.set("page_size", String(params.pageSize ?? 100));
  return requestJson(`/keywords?${search.toString()}`, { signal });
}

export function fetchAmazonAgents(signal?: AbortSignal): Promise<{ items: AmazonAgentItem[] }> {
  return requestJson("/agents", { signal });
}

export function pairAmazonAgent(name: string): Promise<AmazonPairedAgentCredential> {
  return requestJson("/agents", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export function rotateAmazonAgent(agentId: string): Promise<AmazonPairedAgentCredential> {
  return requestJson(`/agents/${encodeURIComponent(agentId)}/rotate`, {
    method: "POST",
  });
}

export function revokeAmazonAgent(agentId: string): Promise<{ ok: boolean; agent_id: string }> {
  return requestJson(`/agents/${encodeURIComponent(agentId)}`, {
    method: "DELETE",
  });
}
