export type SpyTab = "products" | "keywords" | "trademarks" | "logs";
export type MarketplaceScope = "all" | "etsy" | "amazon";
export type GarmentCode = "C1717" | "G180" | "G185" | "G500";
export const GARMENT_CODES: readonly GarmentCode[] = ["C1717", "G180", "G185", "G500"] as const;
export type GarmentOption = {
  code: GarmentCode;
  label: string;
  shortLabel: string;
  category: "tshirt" | "sweatshirt" | "hoodie";
  subtitle: string;
  previewUrl: string;
  defaultSelected: boolean;
  deliverables: { images: number; videoCount: number; videoAspect: "9:16" };
};
export const DEFAULT_GARMENT_OPTIONS: readonly GarmentOption[] = [
  {
    code: "C1717",
    label: "Comfort Colors 1717",
    shortLabel: "C1717",
    category: "tshirt",
    subtitle: "Garment-Dyed Heavyweight Tee · 100% Ring-Spun Cotton",
    previewUrl: "/garments/c1717.webp",
    defaultSelected: true,
    deliverables: { images: 10, videoCount: 1, videoAspect: "9:16" },
  },
  {
    code: "G180",
    label: "Gildan 18000 Crewneck",
    shortLabel: "G180",
    category: "sweatshirt",
    subtitle: "Heavy Blend Crewneck Sweatshirt · Unbranded Collar",
    previewUrl: "/garments/g180.webp",
    defaultSelected: false,
    deliverables: { images: 10, videoCount: 1, videoAspect: "9:16" },
  },
  {
    code: "G185",
    label: "Gildan 18500 Hoodie",
    shortLabel: "G185",
    category: "hoodie",
    subtitle: "Heavy Blend Pullover Hoodie · Kangaroo Pouch Pocket",
    previewUrl: "/garments/g185.webp",
    defaultSelected: false,
    deliverables: { images: 10, videoCount: 1, videoAspect: "9:16" },
  },
  {
    code: "G500",
    label: "Gildan 5000 Classic Tee",
    shortLabel: "G500",
    category: "tshirt",
    subtitle: "Heavy Cotton Classic Tee · Seamless Rib Collar",
    previewUrl: "/garments/g500.webp",
    defaultSelected: false,
    deliverables: { images: 10, videoCount: 1, videoAspect: "9:16" },
  },
];
export type GarmentBundleState =
  | "completed"
  | "running_images"
  | "running_video"
  | "queued"
  | "held"
  | "advanced_override";
export type PrintStatus = {
  state:"verified"|"confirmed"|"hold"|"review"; placement:string; count:number;
  reasons:string[]; ready:boolean; order:string[]; selectedCount:number;
};
export type GarmentBundleSummary = {
  printReview?: PrintStatus|null;
  garmentCode: GarmentCode;
  label: string;
  shortLabel: string;
  category: "tshirt" | "sweatshirt" | "hoodie";
  order: number;
  state: GarmentBundleState;
  isActive: boolean;
  isCompleted: boolean;
  advancedOverride?: boolean;
  canAdvance?: boolean;
  imageCount: number;
  imageTarget: number;
  imagePlanState?: string | null;
  previewThumbnailUrl?: string | null;
  videoStatus: string;
  videoReady: boolean;
  videoCount: number;
  videoTarget: number;
  videoAspect: "9:16";
  tiktokStatus?: string;
};
export type Page<T> = {
  items: T[]; page: number; page_size: number; total: number; pages: number;
  visibilityDiagnostic?: { listingKey: string; reason: string };
  last_synced_at: string | null; source_status: string;
};
export type AgentStatus = {
  id: string; name: string; active: boolean;
  machine_label: string | null; last_seen_at: string | null;
  last_synced_at: string | null; extension_version: string | null;
  local_api_version: string | null;
};
export type ImageAgentStatus = {
  id: string; name: string; active: boolean;
  last_seen_at: string | null;
};
export type ExtractionOverview = {
  enabled: boolean; daily_cap: number; claimed_today: number;
  remaining_today: number; queued: number; processing: number;
  completed_today: number; needs_review_today: number;
  needs_ai_today: number; failed_today: number;
  timezone: "Asia/Ho_Chi_Minh";
  storage?: {
    ready: boolean; reason: string; used_bytes: number;
    quota_bytes: number; free_bytes: number | null;
  };
};
export type Summary = {
  keywords: number; listings: number; picked: number; later?: number; later_seeds?: number; sessions: number;
  search: number; shop: number; trademarks: number; tm_pending: number; tm_checked?: number;
  errors: number; warnings: number; online_agents: number; agent_count: number;
  source_status: "online" | "offline" | "sync_delayed" | "never_synced";
  last_synced_at: string | null; last_seen_at: string | null;
  last_inventory_at?: string | null;
  picked_images?: { checked: number; complete: number; missing: number };
  picked_ideas?: { unlisted: number; listed: number; discarded: number };
  marketplace?: MarketplaceScope;
  marketplace_counts?: { all: number; etsy: number; amazon: number };
};
export type ObservedDayBucket = { day: string; count: number; pickedCount: number };
export type ListingScope = "eligible" | "picked" | "later";
export type ObservedDaysSummary = {
  pick_state: ListingScope;
  timezone: "Asia/Ho_Chi_Minh"; start_hour: 6; items: ObservedDayBucket[];
};
export type DayGroup = { key: string; label: string; count: number };
export type DayGroupsSummary = {
  day: string; pick_state: ListingScope; listing_ideas?: string;
  timezone: "Asia/Ho_Chi_Minh"; start_hour: 6;
  total: number; items: DayGroup[];
};
export type Session = {
  id: string; status: string | null; keyword: string | null;
  phase: string | null; revision: number; startedAt: string | null; updatedAt: string | null;
};
export type Mark = {
  markText: string; serialNumber: string; liveStatus: string;
  matchedText?: string; category?: string; surface?: string; severity?: string;
  owner?: string; reason?: string; position?: string;
  isHardIp?: boolean; classes?: string; suppReg?: boolean; incontestable?: boolean;
  type?: string; filedOn?: string; registeredOn?: string; source?: string;
};
export type DesignAsset = {
  id: string; job_id: string; listing_key: string;
  position: string; variant: number; method: string;
  status: string; source: string; output_sha256: string;
  thumbnail_url: string; original_url: string;
  artwork_kind?: string; native_width?: number | null; native_height?: number | null;
  print_ready: false; rights_status: "unverified";
  manual_qa_required: true; created_at?: string | null;
  inventory_v3?: {
    inventory_version: 3; listing_type: string; design_evidence_id: string;
    artwork_id: string; ink_variant_id: string; garment_group_id: string;
    set_id: string | null; view_side: string; region: string; observation_count: number;
  };
  color_match?: {
    version: "colormatch-pixel-v1" | "colormatch-pixel-v2" | "colormatch-pixel-v3" | "colormatch-sms-c1717-v4" | "colormatch-sms-c1717-v5" | "colormatch-sms-c1717-v6" | "colormatch-sms-c1717-v7" | "colormatch-sms-c1717-v8" | "colormatch-sms-c1717-v9" | "colormatch-sms-c1717-v10"; output_sha256: string;
    recommended: string[]; method: "thumbnail_pixel_contrast" | "thumbnail_pixel_contrast_sales_prior" | "thumbnail_ink_readability_sales_prior" | "design_region_alpha_sales_prior" | "design_region_alpha_sales_prior_ten" | "design_region_alpha_quality_first" | "role_aware_salience_ciede2000_v10";
    unsafe_colors?: string[]; eligible_colors?: string[]; review_colors?: string[];
    review_reasons?: Record<string, "text_low_contrast" | "illustration_low_contrast" | "print_review" | "text_review" | "low_rank">;
    insufficient_safe_colors?: boolean;
    analysis?: { resolution: number[]; source: "medium" | "thumbnail";
      regions: Array<{kind: "probable_text" | "critical_ink"; pigment: string; bbox: number[]; opacity: number}>;
      text_regions: number; microtext_regions: number;
      faded_ink: boolean; print_review_required: boolean };
    readability_check?: "foreground_ink_connected_components_proxy_v1" | "region_ink_alpha_composite_v2" | "region_ink_alpha_composite_v3" | "role_salience_alpha_composite_v4";
  };
};
export type TikTokListingDraft = {
  title: string; description: string; highlights: string[]; search_terms: string[];
  qa_status: "needs_fact_check"; keyword_source: string;
  skill_version?: string;
  ytrends_status: "connected" | "no_data" | "unavailable" | "disabled";
  ytrends_evidence?: {
    status: string; source: string; marketplace: "etsy"; query: string;
    as_of_date?: string | null; median_data_age_days?: number | null;
    total_listings?: number | null; total_sellers?: number | null;
    competition_level?: string | null; opportunity_score?: number | null;
    dataset_note: string;
    refreshed_at?: string; last_checked_at?: string;
    last_refresh_status?: string; research_revision?: string;
    keywords?: Array<{ keyword: string; status: string; listings: number | null;
      competition: string | null; as_of_date: string | null }>;
  };
  warnings: string[]; published: false;
  metrics: { title_characters: number; description_characters: number;
    description_words: number; highlights_count: number;
    highlights_characters_total: number; search_terms_count: number;
    search_terms_characters_total: number; search_terms_joined_characters: number; };
};
export type TikTokListingView = {
  listingKey?: string; garmentCode?: GarmentCode; enabled?: boolean; status: string;
  job_id?: string | null; draft_only: true;
  title_preview?: string | null; search_terms_preview?: string[];
  ytrends_keywords_preview?: Array<{keyword: string; status: string; listings: number | null;
    competition: string | null; as_of_date: string | null}>;
  ytrends_status?: string; qa_status?: string | null;
  error_code?: string | null;
  generation_engine?: "codex" | "gemini"; generation_provider?: string | null;
  regeneration_count?: number; can_regenerate?: boolean;
  previous_job_id?: string; previous_draft?: TikTokListingDraft;
  result?: TikTokListingDraft;
};
export type ListingImageGenerationSource = "extension" | "muse" | "unknown";
export type GarmentColorObservation = {
  status: "candidate" | "review" | "not_applicable";
  candidate_name: string | null;
  candidate_hex: string | null;
  observed_hex: string | null;
  confidence: number;
  input_source: "original" | "thumbnail";
  reason: string;
  alternatives?: Array<{ name: string; hex: string; distance: number }>;
  sms_verified: false;
};
export type SmsColorChoice = { name: string; hex: string | null; referenceUrl?: string | null };
export type GarmentColorDisplay = {
  name: string | null; hex: string | null;
  status: "verified" | "planned" | "candidate" | "mismatch" | "review" | "not_applicable";
  revision: string; suggestions: SmsColorChoice[];
};
export type ListingImageBadge = {
  garmentCode: string; count: number; reviewCount?: number; nativeMuseCount?: number;
  generationCounts?: Record<ListingImageGenerationSource, number>;
  mainThumbnailUrl?: string; mainPackId?: string;
  mainGenerationSource?: ListingImageGenerationSource;
  mainColorObservation?: GarmentColorObservation | null;
  mainColorDisplay?: GarmentColorDisplay;
  previewThumbnailUrl?: string; previewPackId?: string; previewSlot?: number;
  previewGenerationSource?: ListingImageGenerationSource;
  previewColorObservation?: GarmentColorObservation | null;
  previewColorDisplay?: GarmentColorDisplay;
};
export type ListingImageRerun = {
  jobId: string; listingKey: string; packId: string; slot: number;
  outputSha256: string; protocol: "CAM_MUSE_IMAGE_SLOT_RERUN_V1";
  priority: "highest"; status: string; state: string;
  workerContractReady: boolean; errorCode?: string | null;
};
export type ListingImageOutput = {
  rerun?: ListingImageRerun | null;
  generationSource?: ListingImageGenerationSource;
  colorObservation?: GarmentColorObservation | null;
  colorDisplay?: GarmentColorDisplay;
  colorMetadata?: { color_name: string | null; color_source: string } | null;
  packId: string; slot: number; sha256: string;
  designSha256: string; placement: string; manifestReady: boolean;
  previewOnly?: boolean; nativeMuseOutput?: boolean;
  width: number | null; height: number | null; savedAt: string | null;
  thumbnailUrl: string; previewUrl?: string; originalUrl: string;
};
export type ListingImageGallery = {
  listingKey: string; total: number;
  groups: Array<{ garmentCode: string; count: number; images: ListingImageOutput[] }>;
};
export type ReviewAssessment = {
  version: number; source: "etsy_item_reviews_modal";
  status: "observed" | "unavailable"; verdict: "take" | "review" | "skip";
  label: string; reason: string; itemReviews: number | null;
  average: number | null; sampled: number; pages: number;
  positive: number; negative: number; at?: string;
  concerns: { key: string; label: string; count: number }[];
  evidence: { stars: number | null; text: string }[];
};
export type VideoUgcItem = {
  aspectRatio: "9:16" | "16:9"; url: string;
  garmentCode?: GarmentCode;
  posterUrl?: string; thumbnailUrl?: string; sha256?: string;
  width?: number; height?: number; durationSeconds?: number;
  qaStatus: "pending_review" | "pass" | "hold";
};
export type VideoUgcView = {
  garmentCode?: GarmentCode;
  status: string; count: number; videos: VideoUgcItem[];
  targetCount?: number;
  targetAspectRatios?: VideoUgcItem["aspectRatio"][];
  verticalReady?: boolean;
  missingAspectRatios?: VideoUgcItem["aspectRatio"][];
  contentQa?: string | null; artworkSha256?: string | null;
  regeneratingAspectRatios?: VideoUgcItem["aspectRatio"][];
};
export type SmsListingIdea = {
  ideaId: string; ideaCode: string;
  status: "open" | "discarded" | "deleted" | "unverified" | "reported";
  workflow: string | null; observedAt: string | null; evidence: string;
};
export type ListingOccasion = { key: string; label: string; primary: boolean };
export type Listing = {
  marketplace?: "etsy" | "amazon";
  amazonAsin?: string | null;
  parentAsin?: string | null;
  representativeAsin?: string | null;
  fulfillmentClass?: string | null;
  fulfillmentLabel?: string | null;
  brandName?: string | null;
  sellerName?: string | null;
  priceUsd?: number | null;
  boughtPastMonth?: number | null;
  bsrClothing?: number | null;
  bsrSub?: number | null;
  bsrSubCategory?: string | null;
  dateFirstAvailable?: string | null;
  daysOnMarket?: number | null;
  rating?: number | null;
  eligibilityGate?: string | null;
  occasions?: ListingOccasion[];
  smsListingIdeas?: SmsListingIdea[];
  sessionId: string; keyword: string; sourceKind: string; sourceKinds?: string[]; listingKey: string;
  picked: boolean;
  targetGarments?: GarmentCode[];
  activeBundleGarment?: GarmentCode;
  garmentBundles?: GarmentBundleSummary[];
  videoUgcByGarment?: Partial<Record<GarmentCode, VideoUgcView>>;
  tiktokListingByGarment?: Partial<Record<GarmentCode, TikTokListingView>>;
  designs?: DesignAsset[];
  internalReview?: Array<{ id: string; kind: "opaque_design" | "held_design" | "muse_preview" | "picked_preview";
    label: string; width: number; height: number; print_ready: false }>;
  listingImages?: ListingImageBadge[]; galleryLater?: boolean;
  videoUgc?: VideoUgcView;
  tiktokListing?: TikTokListingView;
  smsPush?: { status: string; code?: string | null; sentAt?: string | null;
    updatedAt?: string | null } | null;
  extraction?: {
    job_id?: string | null; status: string; engine?: string;
    design_retry?: { state: "waiting" | "running" | "exhausted"; round: number };
    extension_progress?: { state: string; accepted?: number; expected?: number | null;
      captured?: number | null; worker_state?: string };
    manual_qa_required?: boolean; reason?: string | null;
    review_flags?: string[]; upscale_factor?: number | null;
    print_ready?: boolean; rights_status?: string;
    candidate_ready?: boolean; candidate_method?: string | null; };
  later?: boolean; laterManual?: boolean; laterReason?: string | null;
  laterScore?: number | null; laterSeedKey?: string | null;
  // Seasonal server rule (e.g. Halloween); cannot be dismissed or picked.
  laterAutoKeyword?: string | null;
  pageTitle: string; url: string | null; badge: string | null;
  thumbnailUrl?: string | null; fullImageUrl?: string | null;
  thumbnailOverrideUrl?: string | null;
  searchBadge: string | null; bought24h: number | null; views24h: number | null;
  inCarts: number | null; itemReviews?: number | null;
  cartLowerBound?: boolean | null;
  demandScore: number | null; observedAt: string | null;
  reviewAssessment?: ReviewAssessment | null;
  keywordSms?: string[]; keywordSmsQuery?: string;
  keywordSmsStatus?: string; keywordSmsCheckedAt?: string | null;
  metadata?: {sourceKinds: string[]; keywordAliases: string[];
    occurrences: number | null; keywordCount: number | null; sessionCount: number | null;
    keywordSms?: string[]; keywordSmsQuery?: string; keywordSmsStatus?: string;
    thumbnailUrl?: string | null; fullImageUrl?: string | null;
    imageUrls?: string[];
    reviewAssessment?: ReviewAssessment | null;} | null;
  tmSms?: { code: string; asOf: string };
  tm: string; tmCommonWord?: boolean; tmStatus: string; tmSource: string | null; tmCheckedAt: string | null;
  tmSourceAsOf: string | null; tmMatches?: Mark[] | null;
  tmTitle?: string; tmDesign?: string; tmDesignPhrases?: string | null;
  tmDesignCheckedAt?: string | null; tmTriggerSurface?: string | null;
  tmPrimaryConflict?: string | null;
  tmDecision?: "block_ip" | "safe_scrub_seo" | "review_ornamental" | "clean";
  tmScrubTerms?: string[];
  tmVisualStage?: "extracted_design" | "mockup_triage" | null;
};
export type Keyword = {
  sessionId: string; id: string; parentId: string | null; keyword: string;
  status: string | null; depth: number | null; priority: number | null;
  reason: string | null; evidence: unknown; matchedCount: number | null;
  sourceUrl: string | null; updatedAt?: string | null;
};
export type Trademark = {
  checkId: string; kind: string; keyword: string | null; title: string | null;
  status: string | null; risk: string | null; liveCount: number; deadCount: number;
  unknownCount: number; matched?: Mark[] | null; checkedAt: string | null;
  source: string | null; sourceAsOf: string | null;
};
export type SpyLog = {
  eventId: string; sessionId: string | null; at: string; level: string | null;
  source: string | null; phase: string | null; keyword: string | null;
  category: string | null; action: string | null; message: string | null;
  stack: string | null;
};

const ROOT = "/api/v1/etsy-spy";
const RETRYABLE_READ_STATUS = new Set([502, 503, 504]);

async function waitForReadRetry(ms: number, signal?: AbortSignal | null): Promise<void> {
  await new Promise<void>((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(new DOMException("Request aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, ms);
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, { once: true });
  });
}

export async function spyFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const safeRead = method === "GET" && !init?.body;
  const request: RequestInit = {
    credentials: "include",
    cache: "no-store",
    ...init,
    headers: {
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  };
  for (let attempt = 0; ; attempt += 1) {
    const response = await fetch(ROOT + path, request);
    // One bounded retry for transient gateway overload. Never retry writes
    // (Pick, Later, SMS, Job actions) or authentication/permission failures.
    if (safeRead && attempt === 0 && RETRYABLE_READ_STATUS.has(response.status)) {
      const retryAfterSeconds = Number(response.headers.get("Retry-After"));
      const delay = retryAfterSeconds > 0 && Number.isFinite(retryAfterSeconds)
        ? Math.min(4000, retryAfterSeconds * 1000)
        : 1200 + Math.floor(Math.random() * 500);
      await waitForReadRetry(delay, init?.signal);
      continue;
    }
    if (!response.ok) {
      let error = "HTTP " + response.status;
      try {
        const payload = await response.json();
        error = typeof payload?.detail === "string" ? payload.detail
          : payload?.detail?.message || error;
      } catch { /* Proxy may return an HTML error. */ }
      throw new Error(error);
    }
    return response.json() as Promise<T>;
  }
}
export function csvPath(tab: "products" | "logs", query: URLSearchParams) {
  return ROOT + (tab === "logs" ? "/logs/export.csv" : "/export.csv") +
    "?" + query.toString();
}
export function garmentQuerySuffix(garmentCode?: GarmentCode | null): string {
  return garmentCode && garmentCode !== "C1717"
    ? "?garment=" + encodeURIComponent(garmentCode)
    : "";
}
export async function updatePickedListingGarments(
  listingKey: string,
  garments: GarmentCode[],
  mode: "append" | "set" = "append",
) {
  return spyFetch<{
    ok: boolean;
    listingKey: string;
    targetGarments: GarmentCode[];
    activeBundleGarment: GarmentCode;
    garmentBundles: GarmentBundleSummary[];
  }>("/listings/" + encodeURIComponent(listingKey) + "/garments", {
    method: "PUT",
    body: JSON.stringify({ garments, mode }),
  });
}
export async function advancePickedGarmentBundle(
  listingKey: string,
  garmentCode: GarmentCode,
  reason = "operator_ui_advance",
) {
  return spyFetch<{
    ok: boolean;
    listingKey: string;
    advancedGarment: GarmentCode;
    activeBundleGarment: GarmentCode;
    garmentBundles: GarmentBundleSummary[];
  }>(
    "/listings/" +
      encodeURIComponent(listingKey) +
      "/bundles/" +
      encodeURIComponent(garmentCode) +
      "/advance",
    { method: "POST", body: JSON.stringify({ reason }) },
  );
}
export async function checkExtractedDesignTrademark(
  listingKey: string,
  force = false,
) {
  return spyFetch<{
    status: string;
    stage?: "extracted_design" | "mockup_triage" | null;
    visual_stage?: "extracted_design" | "mockup_triage" | null;
    listing_key: string;
    risk?: string;
    live_count?: number;
    review_count?: number;
    phrases?: string;
    matches?: Mark[];
    advisory?: string;
  }>(
    "/trademarks/check-design/" +
      encodeURIComponent(listingKey) +
      (force ? "?force=true" : ""),
    { method: "POST" },
  );
}
export async function addTrademarkIpMemory(payload: {
  phrase: string;
  owner?: string;
  reason?: string;
  listingKey?: string;
}) {
  return spyFetch<{
    status: string;
    rule: {
      phrase: string;
      owner: string;
      reason: string;
      origin: string;
      listingKey?: string | null;
    };
  }>("/trademarks/ip-memory", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
export function readableTime(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "—";
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "short", timeStyle: "medium", timeZone: "Asia/Ho_Chi_Minh",
  }).format(date);
}