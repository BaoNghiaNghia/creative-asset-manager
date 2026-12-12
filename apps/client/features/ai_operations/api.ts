import type {
  AiOpsDaily, AiOpsDashboardData, AiOpsFailure, AiOpsFilters, AiOpsJob,
  AiOpsConfiguration, AiOpsProvider, AiOpsProviderBreakdown, AiOpsSummary, AiOpsUsage, Page, PipelineSnapshot, AiOpsMediaDashboard,
  AiOpsVideoDetail,
  VisualSearchCoverage, VisualSearchCoverageDashboard, VisualSearchSourceCoverageResponse,
} from "./types";

type Fetcher = typeof fetch;

// The dashboard contains several independent aggregates. Keep the browser and
// the API database pool from being saturated when the page loads or refreshes.
const DASHBOARD_REQUEST_CONCURRENCY = 3;
const DASHBOARD_REQUEST_TIMEOUT_MS = 15_000;
const DASHBOARD_TOTAL_TIMEOUT_MS = 60_000;

export class AiOperationsApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function read<T>(url: string, fetcher: Fetcher, parentSignal?: AbortSignal, timeoutMs = DASHBOARD_REQUEST_TIMEOUT_MS): Promise<T> {
  const controller = new AbortController();
  const abortFromParent = () => controller.abort(parentSignal?.reason);
  if (parentSignal?.aborted) {
    abortFromParent();
  } else {
    parentSignal?.addEventListener("abort", abortFromParent, { once: true });
  }
  const timeout = globalThis.setTimeout(() => controller.abort(), timeoutMs);
  let response: Response;
  try {
    response = await fetcher(url, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
  } catch (error) {
    if (controller.signal.aborted) {
      if (parentSignal?.aborted) {
        const reason = parentSignal.reason;
        if (reason instanceof Error) throw reason;
        throw new AiOperationsApiError("Dashboard request was cancelled.", 499);
      }
      throw new AiOperationsApiError("Dashboard request timed out. Please retry.", 408);
    }
    throw error;
  } finally {
    globalThis.clearTimeout(timeout);
    parentSignal?.removeEventListener("abort", abortFromParent);
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as { detail?: string | { message?: string } };
    const detail = typeof payload.detail === "string" ? payload.detail : payload.detail?.message;
    throw new AiOperationsApiError(detail || `Request failed (${response.status})`, response.status);
  }
  return response.json() as Promise<T>;
}

export function fetchAiOperationsVideoDetail(
  sourceAssetId: string, fetcher: Fetcher = fetch, signal?: AbortSignal,
): Promise<AiOpsVideoDetail> {
  return read("/api/v1/admin/ai-operations/media-dashboard/videos/" + encodeURIComponent(sourceAssetId), fetcher, signal);
}

async function settleDashboardCalls(
  calls: Array<() => Promise<unknown>>,
  onSettled?: (index: number, result: PromiseSettledResult<unknown>) => void,
): Promise<PromiseSettledResult<unknown>[]> {
  const settled: PromiseSettledResult<unknown>[] = new Array(calls.length);
  let next = 0;
  const worker = async () => {
    while (next < calls.length) {
      const index = next++;
      try {
        settled[index] = { status: "fulfilled", value: await calls[index]() };
      } catch (reason) {
        settled[index] = { status: "rejected", reason };
      }
      // Progress notifications are advisory; callback errors must not turn a
      // successful API request into a failed aggregate fetch.
      try { onSettled?.(index, settled[index]); } catch { /* final data still resolves */ }
    }
  };
  await Promise.all(Array.from(
    { length: Math.min(DASHBOARD_REQUEST_CONCURRENCY, calls.length) },
    worker,
  ));
  return settled;
}

function isoRange(days: AiOpsFilters["range"], now: Date): { from: string | null; to: string } {
  if (days === 0) return { from: null, to: now.toISOString() };
  const from = new Date(now);
  from.setUTCDate(from.getUTCDate() - days);
  return { from: from.toISOString(), to: now.toISOString() };
}

function filteredParams(filters: AiOpsFilters, range: { from: string | null; to: string }): URLSearchParams {
  const params = new URLSearchParams({ to: range.to });
  if (range.from) params.set("from", range.from);
  if (range.from === null) params.set("range", "all");
  if (filters.provider) params.set("provider", filters.provider);
  if (filters.model) params.set("model", filters.model);
  if (filters.processingMode) params.set("processing_mode", filters.processingMode);
  if (filters.metadataProfile) params.set("metadata_profile", filters.metadataProfile);
  if (filters.status) params.set("status", filters.status);
  if (filters.jobType) params.set("job_type", filters.jobType);
  return params;
}

export type DashboardResult = {
  data: AiOpsDashboardData;
  errors: string[];
  unauthorized: boolean;
};

export type DashboardField = Exclude<keyof AiOpsDashboardData, "coverage">;
export type DashboardScopeResult = {
  data: Partial<AiOpsDashboardData>;
  errors: string[];
  unauthorized: boolean;
};

/** A settled field is published independently so slow charts cannot block fast ones. */
export type DashboardFieldProgress = {
  field: DashboardField;
  partial: DashboardScopeResult;
  completed: number;
  total: number;
};

function mergeDashboardField(
  result: DashboardScopeResult, field: DashboardField, item: PromiseSettledResult<unknown>,
) {
  if (item.status === "rejected") {
    if (item.reason instanceof AiOperationsApiError && [401, 403].includes(item.reason.status)) {
      result.unauthorized = true;
    }
    // Pipeline is optional during a rolling deploy; keep legacy 404 behavior.
    if (!(field === "pipeline" && item.reason instanceof AiOperationsApiError && item.reason.status === 404)) {
      result.errors.push(String(item.reason?.message || "Request failed"));
    }
    return;
  }
  const value = item.value;
  if (field === "pipeline") result.data.pipeline = normalizePipelineSnapshot(value as PipelineSnapshot);
  else if (field === "media") result.data.media = normalizeMediaDashboard(value as AiOpsMediaDashboard);
  else if (["daily", "providers", "todayProviders", "failures"].includes(field)) {
    Object.assign(result.data, { [field]: (value as { items: unknown[] }).items });
  } else Object.assign(result.data, { [field]: value });
}

// A tab asks only for the aggregates it renders. In particular, independent
// tabs (Visual Search, Creative Pipeline, Inventory, Configuration) never
// trigger the expensive AI Operations dashboard fan-out.
export function fetchPipelineRecentAssets(
  page = 1, pageSize: 25 | 50 | 100 = 25, fetcher: Fetcher = fetch, signal?: AbortSignal,
): Promise<PipelineSnapshot["recent_assets"]> {
  const params = new URLSearchParams({
    recent_page: String(Math.max(1, page)), recent_page_size: String(pageSize),
  });
  return read("/api/v1/admin/ai-operations/pipeline/recent?" + params, fetcher, signal);
}

export function fetchPipelineAttemptDiagnostics(
  fetcher: Fetcher = fetch, signal?: AbortSignal,
): Promise<{ stages: Record<string, {
  total_attempts: number; completed_attempts: number; failed_attempts: number;
}> }> {
  return read("/api/v1/admin/ai-operations/pipeline/attempts", fetcher, signal);
}

export async function fetchAiOperationsScope(
  filters: AiOpsFilters,
  fields: readonly DashboardField[],
  fetcher: Fetcher = fetch,
  now = new Date(),
  signal?: AbortSignal,
  onProgress?: (progress: DashboardFieldProgress) => void,
): Promise<DashboardScopeResult> {
  if (!fields.length) return { data: {}, errors: [], unauthorized: false };
  const range = isoRange(filters.range, now);
  const current = filteredParams(filters, range);
  const todayStart = new Date(now);
  todayStart.setUTCHours(0, 0, 0, 0);
  const monthStart = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
  const today = filteredParams(filters, { from: todayStart.toISOString(), to: now.toISOString() });
  const month = filteredParams(filters, { from: monthStart.toISOString(), to: now.toISOString() });
  const jobs = new URLSearchParams(current);
  jobs.set("page", String(filters.page));
  jobs.set("page_size", String(filters.pageSize || 25));
  const usage = new URLSearchParams(current);
  usage.set("page", String(filters.usagePage || 1));
  usage.set("page_size", String(filters.usagePageSize || 25));
  const media = new URLSearchParams(current);
  media.set("video_page", String(filters.videoPage || 1));
  media.set("video_page_size", String(filters.videoPageSize || 25));
  const base = "/api/v1/admin/ai-operations";
  const urls: Record<DashboardField, string> = {
    summary: `${base}/summary?${current}`,
    today: `${base}/summary?${today}`,
    month: `${base}/summary?${month}`,
    daily: `${base}/daily?${current}`,
    providers: `${base}/providers?${current}`,
    todayProviders: `${base}/providers?${today}`,
    failures: `${base}/failures?${current}`,
    jobs: `${base}/jobs?${jobs}`,
    usage: `${base}/usage?${usage}`,
    // Fast first paint: defer the costly historical attempts and recent asset
    // COUNT + page query until their respective panels are opened.
    pipeline: `${base}/pipeline?include_recent=false&include_attempts=false`,
    media: `${base}/media-dashboard?${media}`,
  };
  const selected = [...new Set(fields)];
  // A large tenant's summary scans historical jobs. The Overview screen asks
  // for three different summary ranges. Starting all three at once can exhaust
  // the API/DB pool and leave unrelated permission checks in Pending.
  // Keep the first requested (KPI) field first, allow lightweight aggregates
  // to fill other slots, then serialize expensive summary variants.
  const expensiveSummary = (field: DashboardField) =>
    field === "summary" || field === "today" || field === "month";
  const ordered = selected.length <= 1 ? selected : [
    selected[0],
    ...selected.slice(1).filter(field => !expensiveSummary(field)),
    ...selected.slice(1).filter(expensiveSummary),
  ];
  let summaryTail = Promise.resolve();
  let summaryStarted = false;
  const operations = ordered.map(field => async () => {
    if (!expensiveSummary(field)) return read<unknown>(urls[field], fetcher, signal);
    let release!: () => void;
    const previous = summaryTail;
    summaryTail = new Promise<void>(resolve => { release = resolve; });
    // First heavy request starts synchronously with the lightweight calls.
    // Later summary ranges wait for its completion to avoid DB contention.
    const waitForPrevious = summaryStarted;
    summaryStarted = true;
    if (waitForPrevious) await previous;
    try {
      if (signal?.aborted) throw new AiOperationsApiError("Dashboard request was cancelled.", 499);
      return await read<unknown>(urls[field], fetcher, signal);
    } finally {
      release();
    }
  });
  let completed = 0;
  const settled = await settleDashboardCalls(operations, (index, item) => {
    completed += 1;
    if (signal?.aborted || !onProgress) return;
    const partial: DashboardScopeResult = { data: {}, errors: [], unauthorized: false };
    mergeDashboardField(partial, ordered[index], item);
    onProgress({
      field: ordered[index], partial, completed, total: ordered.length,
    });
  });
  const result: DashboardScopeResult = { data: {}, errors: [], unauthorized: false };
  ordered.forEach((field, index) => {
    mergeDashboardField(result, field, settled[index]);
  });
  result.errors = [...new Set(result.errors)];
  return result;
}

export type JobQueueResult = {
  jobs: Page<AiOpsJob>;
  summary: AiOpsSummary | null;
};

export async function fetchAiOperationsJobQueue(
  filters: AiOpsFilters,
  fetcher: Fetcher = fetch,
  now = new Date(),
  signal?: AbortSignal,
): Promise<JobQueueResult> {
  const range = isoRange(filters.range, now);
  const summaryParams = filteredParams({ ...filters, provider: "", status: "" }, range);
  const jobParams = filteredParams(filters, range);
  jobParams.set("page", String(filters.page));
  jobParams.set("page_size", String(filters.pageSize || 25));
  const base = "/api/v1/admin/ai-operations";
  const [summary, jobs] = await Promise.all([
    read<AiOpsSummary>(base + "/summary?" + summaryParams, fetcher, signal),
    read<Page<AiOpsJob>>(base + "/jobs?" + jobParams, fetcher, signal),
  ]);
  return { summary, jobs };
}


const emptyMediaStage = (key: string, label: string): AiOpsMediaDashboard["image"] => ({
  key, label, queued: 0, eligible_now: 0, running: 0, completed: 0,
  failed: 0, waiting_rate_limit: 0, state: "idle",
});

export function normalizeMediaDashboard(
  value: AiOpsMediaDashboard | null | undefined,
): AiOpsMediaDashboard | null {
  if (!value || typeof value !== "object") return null;
  const source = value as Partial<AiOpsMediaDashboard>;
  const image = source.image && typeof source.image === "object"
    ? { ...emptyMediaStage("asset_analyze", "Image analysis"), ...source.image }
    : emptyMediaStage("asset_analyze", "Image analysis");
  const video = source.video && typeof source.video === "object"
    ? { ...emptyMediaStage("video_analyze", "Video analysis"), ...source.video }
    : emptyMediaStage("video_analyze", "Video analysis");
  const videoIndexing = source.video_indexing && typeof source.video_indexing === "object"
    ? { ...emptyMediaStage("video_search_index", "Video indexing"), ...source.video_indexing }
    : emptyMediaStage("video_search_index", "Video indexing");
  return {
    ...source,
    image,
    video,
    video_indexing: videoIndexing,
    video_processed_today: Number(source.video_processed_today) || 0,
    pipeline: {
      image: Array.isArray(source.pipeline?.image) ? source.pipeline.image : [image],
      video: Array.isArray(source.pipeline?.video) ? source.pipeline.video : [video, videoIndexing],
    },
    analytics: source.analytics && typeof source.analytics === "object"
      ? {
          daily: Array.isArray(source.analytics.daily) ? source.analytics.daily : [],
          providers: Array.isArray(source.analytics.providers) ? source.analytics.providers : [],
          failures: Array.isArray(source.analytics.failures) ? source.analytics.failures : [],
          latency: {
            average_ms: Number(source.analytics.latency?.average_ms) || 0,
            p95_ms: Number(source.analytics.latency?.p95_ms) || 0,
          },
          cost_available: source.analytics.cost_available === true,
        }
      : { daily: [], providers: [], failures: [], latency: { average_ms: 0, p95_ms: 0 }, cost_available: false },
    recent_video: Array.isArray(source.recent_video)
      ? { page: 1, page_size: 25, total: source.recent_video.length, items: source.recent_video }
      : source.recent_video && typeof source.recent_video === "object" && Array.isArray((source.recent_video as { items?: unknown }).items)
        ? source.recent_video
        : { page: 1, page_size: 25, total: 0, items: [] },
    workers: Array.isArray(source.workers) ? source.workers : [],
    generated_at: typeof source.generated_at === "string" ? source.generated_at : new Date(0).toISOString(),
  };
}

export function normalizePipelineSnapshot(value: PipelineSnapshot | null | undefined): PipelineSnapshot | null | undefined {
  if (!value) return value;
  const recent = (value as unknown as { recent_assets?: unknown }).recent_assets;
  if (Array.isArray(recent)) {
    return {
      ...value,
      recent_assets: { page: 1, page_size: 25, total: recent.length, items: recent },
    };
  }
  if (!recent || typeof recent !== "object" || !Array.isArray((recent as { items?: unknown }).items)) {
    return {
      ...value,
      recent_assets: { page: 1, page_size: 25, total: 0, items: [] },
    };
  }
  return value;
}

export async function fetchAiOperationsDashboard(
  filters: AiOpsFilters,
  fetcher: Fetcher = fetch,
  now = new Date(),
  signal?: AbortSignal,
): Promise<DashboardResult> {
  const dashboardController = new AbortController();
  const abortFromParent = () => dashboardController.abort(signal?.reason);
  if (signal?.aborted) {
    abortFromParent();
  } else {
    signal?.addEventListener("abort", abortFromParent, { once: true });
  }
  const dashboardTimeout = globalThis.setTimeout(
    () => dashboardController.abort(
      new AiOperationsApiError("Dashboard loading timed out. Please retry.", 408),
    ),
    DASHBOARD_TOTAL_TIMEOUT_MS,
  );
  const requestSignal = dashboardController.signal;
  const range = isoRange(filters.range, now);
  const current = filteredParams(filters, range);
  const todayStart = new Date(now);
  todayStart.setUTCHours(0, 0, 0, 0);
  const monthStart = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
  const today = filteredParams(filters, { from: todayStart.toISOString(), to: now.toISOString() });
  const month = filteredParams(filters, { from: monthStart.toISOString(), to: now.toISOString() });
  const jobs = new URLSearchParams(current); jobs.set("page", String(filters.page)); jobs.set("page_size", String(filters.pageSize || 25));
  const usage = new URLSearchParams(current); usage.set("page", String(filters.usagePage || 1)); usage.set("page_size", String(filters.usagePageSize || 25));
  const media = new URLSearchParams(current); media.set("video_page", String(filters.videoPage || 1)); media.set("video_page_size", String(filters.videoPageSize || 25));
  const base = "/api/v1/admin/ai-operations";
  const calls: Array<() => Promise<unknown>> = [
    () => read<AiOpsSummary>(base + "/summary?" + current, fetcher, requestSignal),
    () => read<AiOpsSummary>(base + "/summary?" + today, fetcher, requestSignal),
    () => read<AiOpsSummary>(base + "/summary?" + month, fetcher, requestSignal),
    () => read<{ items: AiOpsDaily[] }>(base + "/daily?" + current, fetcher, requestSignal),
    () => read<{ items: AiOpsProviderBreakdown[] }>(base + "/providers?" + current, fetcher, requestSignal),
    () => read<{ items: AiOpsProviderBreakdown[] }>(base + "/providers?" + today, fetcher, requestSignal),
    () => read<{ items: AiOpsFailure[] }>(base + "/failures?" + current, fetcher, requestSignal),
    () => read<Page<AiOpsJob>>(base + "/jobs?" + jobs, fetcher, requestSignal),
    () => read<Page<AiOpsUsage>>(base + "/usage?" + usage, fetcher, requestSignal),
    () => read<PipelineSnapshot>(base + "/pipeline?recent_page=" + (filters.pipelinePage || 1) + "&recent_page_size=" + (filters.pipelinePageSize || 25), fetcher, requestSignal),
    () => read<AiOpsMediaDashboard>(base + "/media-dashboard?" + media, fetcher, requestSignal),
  ];
  const settled = await settleDashboardCalls(calls);
  const pipelineUnavailable = settled[9]?.status === "rejected"
    && settled[9].reason instanceof AiOperationsApiError
    && settled[9].reason.status === 404;
  // This additive endpoint may be absent during a rolling backend deployment.
  const mediaUnavailable = settled[10]?.status === "rejected";
  const errors = settled.flatMap((item, index) => item.status === "rejected"
    && !(index === 9 && pipelineUnavailable) && !(index === 10 && mediaUnavailable)
    ? [String(item.reason?.message || "Request failed")] : []);
  const unauthorized = settled.some(item => item.status === "rejected" && item.reason instanceof AiOperationsApiError && [401, 403].includes(item.reason.status));
  const value = <T,>(index: number, fallback: T): T => settled[index]?.status === "fulfilled"
    ? (settled[index] as PromiseFulfilledResult<T>).value : fallback;
  globalThis.clearTimeout(dashboardTimeout);
  signal?.removeEventListener("abort", abortFromParent);
  return {
    unauthorized,
    errors: [...new Set(errors)],
    data: {
      summary: value<AiOpsSummary | null>(0, null),
      today: value<AiOpsSummary | null>(1, null),
      month: value<AiOpsSummary | null>(2, null),
      daily: value<{ items: AiOpsDaily[] }>(3, { items: [] }).items,
      providers: value<{ items: AiOpsProviderBreakdown[] }>(4, { items: [] }).items,
      todayProviders: value<{ items: AiOpsProviderBreakdown[] }>(5, { items: [] }).items,
      failures: value<{ items: AiOpsFailure[] }>(6, { items: [] }).items,
      jobs: value<Page<AiOpsJob>>(7, { page: filters.page, page_size: filters.pageSize || 25, total: 0, items: [] }),
      usage: value<Page<AiOpsUsage>>(8, { page: filters.usagePage || 1, page_size: filters.usagePageSize || 25, total: 0, items: [] }),
      coverage: null,
      // The pipeline snapshot was introduced after the original AI Operations API.
      // A rolling deployment may briefly serve the prior API; keep AI metrics usable.
      pipeline: pipelineUnavailable ? undefined : normalizePipelineSnapshot(value<PipelineSnapshot | null>(9, null)),
      media: normalizeMediaDashboard(value<AiOpsMediaDashboard | null>(10, null)),
    },
  };
}

export function filtersFromSearch(search: string): AiOpsFilters {
  const params = new URLSearchParams(search);
  const requestedRange = Number(params.get("range"));
  const range = params.get("range") === "all" ? 0
    : requestedRange === 30 || requestedRange === 90 || requestedRange === 180 ? requestedRange : 90;
  return {
    range,
    provider: params.get("provider") || "",
    model: params.get("model") || "",
    processingMode: params.get("mode") || "",
    metadataProfile: params.get("profile") || "",
    status: params.get("status") || "",
    page: Math.max(1, Number(params.get("page")) || 1),
    pageSize: [25, 50, 100].includes(Number(params.get("page_size"))) ? Number(params.get("page_size")) as 25 | 50 | 100 : 25,
    usagePage: Math.max(1, Number(params.get("usage_page")) || 1),
    usagePageSize: [25, 50, 100].includes(Number(params.get("usage_page_size"))) ? Number(params.get("usage_page_size")) as 25 | 50 | 100 : 25,
    pipelinePage: params.has("pipeline_page") ? Math.max(1, Number(params.get("pipeline_page")) || 1) : undefined,
    pipelinePageSize: params.has("pipeline_page_size") && [25, 50, 100].includes(Number(params.get("pipeline_page_size"))) ? Number(params.get("pipeline_page_size")) as 25 | 50 | 100 : undefined,
    videoPage: params.has("video_page") ? Math.max(1, Number(params.get("video_page")) || 1) : undefined,
    videoPageSize: params.has("video_page_size") && [25, 50, 100].includes(Number(params.get("video_page_size"))) ? Number(params.get("video_page_size")) as 25 | 50 | 100 : undefined,
  };
}

export function searchFromFilters(filters: AiOpsFilters, tab: string, refreshSeconds = 0, media: "image" | "video" = "image"): string {
  const params = new URLSearchParams();
  if (filters.range !== 90) params.set("range", filters.range === 0 ? "all" : String(filters.range));
  if (filters.provider) params.set("provider", filters.provider);
  if (filters.model) params.set("model", filters.model);
  if (filters.processingMode) params.set("mode", filters.processingMode);
  if (filters.metadataProfile) params.set("profile", filters.metadataProfile);
  if (filters.status) params.set("status", filters.status);
  if (filters.page > 1) params.set("page", String(filters.page));
  if ((filters.pageSize || 25) !== 25) params.set("page_size", String(filters.pageSize));
  if ((filters.usagePage || 1) > 1) params.set("usage_page", String(filters.usagePage));
  if ((filters.usagePageSize || 25) !== 25) params.set("usage_page_size", String(filters.usagePageSize));
  if ((filters.pipelinePage || 1) > 1) params.set("pipeline_page", String(filters.pipelinePage));
  if ((filters.pipelinePageSize || 25) !== 25) params.set("pipeline_page_size", String(filters.pipelinePageSize));
  if ((filters.videoPage || 1) > 1) params.set("video_page", String(filters.videoPage));
  if ((filters.videoPageSize || 25) !== 25) params.set("video_page_size", String(filters.videoPageSize));
  if (tab !== "overview") params.set("tab", tab);
  if (media === "video") params.set("media", media);
  if (refreshSeconds) params.set("refresh", String(refreshSeconds));
  return params.toString();
}

type MutationResult = { audit?: import("./types").AiOpsAudit; [key: string]: unknown };

async function mutate<T extends MutationResult>(url: string, method: "POST" | "PATCH" | "PUT" | "DELETE", body: object | undefined, fetcher: Fetcher = fetch): Promise<T> {
  const response = await fetcher(url, {
    method,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as { detail?: string | { message?: string } };
    const detail = typeof payload.detail === "string" ? payload.detail : payload.detail?.message;
    throw new AiOperationsApiError(detail || `Request failed (${response.status})`, response.status);
  }
  return response.json() as Promise<T>;
}

export const fetchAiOperationsConfiguration = (fetcher: Fetcher = fetch) =>
  read<AiOpsConfiguration>("/api/v1/admin/ai-operations/configuration", fetcher);

export const updateAiOperationsConfiguration = (body: object, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/configuration", "PATCH", body, fetcher);

export const updateAiMetadataPromptTemplate = (body: object, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/configuration/metadata-prompt-template", "PATCH", body, fetcher);
export const updateAiVideoPromptTemplate = (body: object, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/configuration/video-prompt-template", "PATCH", body, fetcher);


export const updateAiDefaults = (body: object, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/controls/defaults", "PATCH", body, fetcher);

export const updateAiProvider = (provider: AiOpsProvider, body: object, fetcher: Fetcher = fetch) =>
  mutate(`/api/v1/admin/ai-operations/providers/${provider}`, "PATCH", body, fetcher);

export const setAiProviderPaused = (provider: AiOpsProvider, paused: boolean, reason: string, fetcher: Fetcher = fetch) =>
  mutate(`/api/v1/admin/ai-operations/providers/${provider}/${paused ? "pause" : "resume"}`, "POST", { reason }, fetcher);

export const setTenantAiPaused = (paused: boolean, reason: string, fetcher: Fetcher = fetch) =>
  mutate(`/api/v1/admin/ai-operations/controls/${paused ? "pause" : "resume"}`, "POST", { reason }, fetcher);

export const setVideoAiPaused = (paused: boolean, reason: string, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/controls/video/" + (paused ? "pause" : "resume"), "POST", { reason }, fetcher);

export const updateAiBudget = (body: object, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/budget", "PATCH", body, fetcher);

export const setGlobalAiEmergencyStop = (stopped: boolean, reason: string, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-governance/runtime-controls/global", "PUT", { stopped, reason }, fetcher);
export type AiJobMutationResult = {
  tenant_id: string;
  outcome: "retry_requested" | "force_retry_requested" | "already_requested" | "queued_cancelled" | "running_cancel_requested" | "provider_batch_cancel_requested";
  job: Record<string, unknown>;
};

export const retryAiOperationsJob = (jobId: string, reason: string, force = false, fetcher: Fetcher = fetch) =>
  mutate<AiJobMutationResult>(
    `/api/v1/admin/ai-operations/jobs/${encodeURIComponent(jobId)}/retry`, "POST", { reason, force }, fetcher,
  );

export type AiBulkRetryResult = {
  tenant_id: string;
  error_code: string;
  job_type?: "asset_analyze" | "video_analyze" | "video_search_index" | null;
  matched: number;
  retried: number;
  skipped: number;
  items?: Array<{ job_id: string; outcome: string }>;
  audit?: import("./types").AiOpsAudit;
};

export const retryAiOperationsJobsByError = (
  errorCode: string, reason: string, limit = 1000, fetcher: Fetcher = fetch,
  jobType?: "asset_analyze" | "video_analyze" | "video_search_index",
) => mutate<AiBulkRetryResult>(
  "/api/v1/admin/ai-operations/jobs/retry-by-error", "POST",
  { error_code: errorCode, reason, limit, ...(jobType ? { job_type: jobType } : {}) }, fetcher,
);

export const cancelAiOperationsJob = (jobId: string, reason: string, fetcher: Fetcher = fetch) =>
  mutate<AiJobMutationResult>(
    `/api/v1/admin/ai-operations/jobs/${encodeURIComponent(jobId)}/cancel`, "POST", { reason }, fetcher,
  );

export type AiOperationsExportType = "daily" | "usage" | "failures" | "jobs";

export function aiOperationsExportUrl(
  exportType: AiOperationsExportType,
  filters: AiOpsFilters,
  now = new Date(),
): string {
  const params = filteredParams(filters, isoRange(filters.range, now));
  params.set("row_limit", "5000");
  return `/api/v1/admin/ai-operations/exports/${exportType}.csv?${params}`;
}
export const runSearchCoverageAudit = (body: { verify_elasticsearch?: boolean; limit?: number }, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/coverage/audit", "POST", body, fetcher);

export const fetchVisualSearchCoverage = (fetcher: Fetcher = fetch, signal?: AbortSignal) =>
  read<VisualSearchCoverage>("/api/v1/admin/visual-search/coverage", fetcher, signal);

export const fetchVisualSearchCoverageDashboard = (fetcher: Fetcher = fetch, signal?: AbortSignal) =>
  read<VisualSearchCoverageDashboard>("/api/v1/admin/visual-search/coverage/dashboard", fetcher, signal, DASHBOARD_TOTAL_TIMEOUT_MS);

export const fetchVisualSearchSourceCoverage = (fetcher: Fetcher = fetch, signal?: AbortSignal) =>
  read<VisualSearchSourceCoverageResponse>("/api/v1/admin/visual-search/coverage/sources", fetcher, signal);

export type VisualSearchDiagnostics = {
  enabled: boolean;
  upload_enabled: boolean;
  crop_enabled: boolean;
  hybrid_text_enabled: boolean;
  backfill_enabled: boolean;
  metrics: Record<string, unknown>;
};

export const fetchVisualSearchDiagnostics = (fetcher: Fetcher = fetch, signal?: AbortSignal) =>
  read<VisualSearchDiagnostics>("/api/v1/search/visual/diagnostics", fetcher, signal);

export const repairSearchCoverage = (body: { confirmed: true; limit: number; verify_elasticsearch?: boolean; repair_projections: boolean; repair_indexes: boolean }, fetcher: Fetcher = fetch) =>
  mutate("/api/v1/admin/ai-operations/coverage/repair", "POST", body, fetcher);


export type CreativeGeminiCredential = { provider:"gemini"|"gemini_video"|"gemini_backup"|"gemini_backup_2"; configured:boolean; source:"configuration"|"environment"|"unavailable"; masked_key:string|null; label:string|null; status:string; last_tested_at:string|null; updated_at:string|null; updated_by:string|null };
export type CreativeGeminiCredentialStatus = "VALID"|"INVALID_KEY"|"PERMISSION_DENIED"|"RATE_LIMITED"|"PROVIDER_UNAVAILABLE";
export type GeminiCredentialTestResult = { provider: string; status: CreativeGeminiCredentialStatus; http_status: number | null };
export const getCreativeGeminiCredential = (fetcher: Fetcher = fetch) => read<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini", fetcher);
export const testCreativeGeminiCredential = (api_key?:string, label?:string, fetcher: Fetcher = fetch) => mutate<GeminiCredentialTestResult>("/api/v1/admin/ai-operations/configuration/credentials/gemini/test", "POST", api_key ? {api_key,label} : {}, fetcher);
export const deleteCreativeGeminiCredential = (fetcher: Fetcher = fetch) => mutate<{ provider: "gemini"; deleted: boolean }>("/api/v1/admin/ai-operations/configuration/credentials/gemini", "DELETE", undefined, fetcher);
export const replaceCreativeGeminiCredential = (api_key:string, label?:string, fetcher: Fetcher = fetch) => mutate<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini", "PUT", {api_key,label}, fetcher);

export type VideoGeminiCredential = Omit<CreativeGeminiCredential, "provider"> & { provider:"gemini_video" };
export const getVideoGeminiCredential = (fetcher: Fetcher = fetch) => read<VideoGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-video", fetcher);
export const testVideoGeminiCredential = (api_key?:string, label?:string, fetcher: Fetcher = fetch) => mutate<GeminiCredentialTestResult>("/api/v1/admin/ai-operations/configuration/credentials/gemini-video/test", "POST", api_key ? {api_key,label} : {}, fetcher);
export const deleteVideoGeminiCredential = (fetcher: Fetcher = fetch) => mutate<{ provider: "gemini_video"; deleted: boolean }>("/api/v1/admin/ai-operations/configuration/credentials/gemini-video", "DELETE", undefined, fetcher);
export const replaceVideoGeminiCredential = (api_key:string, label?:string, fetcher: Fetcher = fetch) => mutate<VideoGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-video", "PUT", {api_key,label}, fetcher);
export const getBackupGeminiCredential = (fetcher: Fetcher = fetch) => read<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup", fetcher);
export const testBackupGeminiCredential = (api_key?:string, label?:string, fetcher: Fetcher = fetch) => mutate<GeminiCredentialTestResult>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup/test", "POST", api_key ? {api_key,label} : {}, fetcher);
export const deleteBackupGeminiCredential = (fetcher: Fetcher = fetch) => mutate<{ provider: "gemini_backup"; deleted: boolean }>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup", "DELETE", undefined, fetcher);
export const replaceBackupGeminiCredential = (api_key:string, label?:string, fetcher: Fetcher = fetch) => mutate<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup", "PUT", {api_key,label}, fetcher);

export type ManagedStorageOAuthStatus = {
  root_folder_configured: boolean;
  connected: boolean;
  source: "database" | "none";
  account_email: string | null;
  updated_at: string | null;
  reconnect_required: boolean;
  folder_url?: string | null;
  folder_name?: string | null;
  folder_write_ready?: boolean;
  identity_verified?: boolean;
  account_matches_imagegen_owner?: boolean | null;
  distinct_from_imagegen?: boolean;
  folder_check?: "ready" | "no_write_access" | "not_verified";
};
export const getBackup2GeminiCredential = (fetcher: Fetcher = fetch) => read<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup-2", fetcher);
export const testBackup2GeminiCredential = (api_key?:string, label?:string, fetcher: Fetcher = fetch) => mutate<GeminiCredentialTestResult>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup-2/test", "POST", api_key ? {api_key,label} : {}, fetcher);
export const deleteBackup2GeminiCredential = (fetcher: Fetcher = fetch) => mutate<{ provider: "gemini_backup_2"; deleted: boolean }>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup-2", "DELETE", undefined, fetcher);
export const replaceBackup2GeminiCredential = (api_key:string, label?:string, fetcher: Fetcher = fetch) => mutate<CreativeGeminiCredential>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backup-2", "PUT", {api_key,label}, fetcher);
export const getManagedStorageOAuthStatus = (fetcher: Fetcher = fetch) =>
  read<ManagedStorageOAuthStatus>("/api/auth/google/managed-storage/status", fetcher);
export type ManagedStorageCredentialCheck = {
  status: "VALID";
  account_email: string | null;
  folder_access: "READ_WRITE";
  saved: boolean;
};
export const testManagedStorageRefreshToken = (refresh_token: string, fetcher: Fetcher = fetch) =>
  mutate<ManagedStorageCredentialCheck>("/api/auth/google/managed-storage/credential/test", "POST", { refresh_token }, fetcher);
export const saveManagedStorageRefreshToken = (refresh_token: string, fetcher: Fetcher = fetch) =>
  mutate<ManagedStorageCredentialCheck>("/api/auth/google/managed-storage/credential", "PUT", { refresh_token }, fetcher);

export type GeminiBackupCredential = Omit<CreativeGeminiCredential, "provider"> & { provider: string; slot: number };
export const listGeminiBackupCredentials = (fetcher: Fetcher = fetch) =>
  read<GeminiBackupCredential[]>("/api/v1/admin/ai-operations/configuration/credentials/gemini-backups", fetcher);
export const testGeminiBackupCredential = (slot: number, api_key?: string, label?: string, fetcher: Fetcher = fetch) =>
  mutate<GeminiCredentialTestResult>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-backups/${slot}/test`, "POST", api_key ? { api_key, label } : {}, fetcher);
export const replaceGeminiBackupCredential = (slot: number, api_key: string, label?: string, fetcher: Fetcher = fetch) =>
  mutate<GeminiBackupCredential>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-backups/${slot}`, "PUT", { api_key, label }, fetcher);
export const deleteGeminiBackupCredential = (slot: number, fetcher: Fetcher = fetch) =>
  mutate<{ provider: string; deleted: boolean }>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-backups/${slot}`, "DELETE", undefined, fetcher);

export const listVideoGeminiBackupCredentials = (fetcher: Fetcher = fetch) =>
  read<GeminiBackupCredential[]>("/api/v1/admin/ai-operations/configuration/credentials/gemini-video-backups", fetcher);
export const testVideoGeminiBackupCredential = (slot: number, api_key?: string, label?: string, fetcher: Fetcher = fetch) =>
  mutate<GeminiCredentialTestResult>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-video-backups/${slot}/test`, "POST", api_key ? { api_key, label } : {}, fetcher);
export const replaceVideoGeminiBackupCredential = (slot: number, api_key: string, label?: string, fetcher: Fetcher = fetch) =>
  mutate<GeminiBackupCredential>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-video-backups/${slot}`, "PUT", { api_key, label }, fetcher);
export const deleteVideoGeminiBackupCredential = (slot: number, fetcher: Fetcher = fetch) =>
  mutate<{ provider: string; deleted: boolean }>(`/api/v1/admin/ai-operations/configuration/credentials/gemini-video-backups/${slot}`, "DELETE", undefined, fetcher);