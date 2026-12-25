/* Outbound HTTPS client to Creative Asset Manager (CAM) for all 5 Pinterest lanes.
 * Enforces HTTPS, client_version = rrugc-scout-v66-spy-ext-1.0.0, and workspace isolation.
 */
import {
  CLIENT_VERSION,
  allowedImageUrl,
  allowedPinUrl,
  normalizeCandidate
} from './pinterest-utils.mjs';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class CamHttpError extends Error {
  constructor(message, { status = 0, code = null, retryAfterSeconds = null, detail = null } = {}) {
    super(message);
    this.name = 'CamHttpError';
    this.status = status;
    this.code = code;
    this.retryAfterSeconds = retryAfterSeconds;
    this.detail = detail;
  }
}

export function createCamRelayClient(getConfig, logger = () => {}) {
  function resolveCreds(workspace = 'gatorhats') {
    const cfg = getConfig();
    const allowLoopbackMock =
      process.env.CAM_ALLOW_INSECURE_TEST_MOCK === '1' &&
      cfg.baseUrl.startsWith('http://127.0.0.1:');
    if (!cfg.baseUrl.startsWith('https://') && !allowLoopbackMock) {
      throw new Error('CAM endpoint must use HTTPS');
    }
    const target = workspace === 'tiktokshop' ? cfg.tiktokshop : cfg.gatorhats;
    if (!target?.paired || !target.agentId || !target.token) {
      const err = new Error(`CAM pairing missing for workspace: ${workspace}`);
      err.code = 'PAIRING_MISSING';
      throw err;
    }
    return {
      baseUrl: cfg.baseUrl,
      agentId: target.agentId,
      token: target.token,
      machineLabel: cfg.machineLabel,
      clientVersion: cfg.clientVersion || CLIENT_VERSION
    };
  }

  async function requestJson(
    workspace,
    method,
    pathSuffix,
    {
      operation = 'cam_request',
      body = undefined,
      formData = undefined,
      headers = {},
      timeoutMs = 35000,
      retries = 2
    } = {}
  ) {
    const creds = resolveCreds(workspace);
    const url = `${creds.baseUrl}${pathSuffix}`;
    let lastErr = null;

    for (let attempt = 0; attempt <= retries; attempt++) {
      const started = Date.now();
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), timeoutMs);
      try {
        const reqHeaders = {
          Authorization: `Bearer ${creds.token}`,
          'X-Scout-Version': creds.clientVersion,
          'X-Scout-Machine': creds.machineLabel,
          ...headers
        };
        let payloadBody;
        if (formData) {
          payloadBody = formData;
        } else if (body !== undefined) {
          reqHeaders['Content-Type'] = 'application/json';
          payloadBody = JSON.stringify(body);
        }
        const res = await fetch(url, {
          method,
          headers: reqHeaders,
          body: payloadBody,
          redirect: 'error',
          signal: ctrl.signal
        });
        const durationMs = Date.now() - started;
        const text = await res.text();
        let parsed = null;
        if (text) {
          try {
            parsed = JSON.parse(text);
          } catch {
            parsed = null;
          }
        }
        if (!res.ok) {
          const detail = parsed?.detail;
          const errCode =
            (detail && typeof detail === 'object' && detail.code) ||
            parsed?.code ||
            null;
          const errMsg =
            (detail && typeof detail === 'object' && detail.message) ||
            (typeof detail === 'string' ? detail : null) ||
            `CAM HTTP ${res.status}`;
          const retryAfterRaw = Number(res.headers.get('retry-after'));
          const retryAfterSeconds = Number.isFinite(retryAfterRaw) && retryAfterRaw > 0
            ? retryAfterRaw
            : null;
          const httpErr = new CamHttpError(String(errMsg).slice(0, 300), {
            status: res.status,
            code: errCode ? String(errCode) : null,
            retryAfterSeconds,
            detail
          });

          const isNonRetryableSpecial =
            (res.status === 502 && String(errCode || '') === 'quote_scout_image_fetch_failed') ||
            (res.status === 503 &&
              [
                'rrugc_analysis_backpressure',
                'rrugc_keyword_fair_share_wait',
                'rrugc_keyword_review_queue_wait'
              ].includes(String(errCode || '')));

          logger({
            level: res.status >= 500 ? 'warning' : 'error',
            lane: workspace,
            action: `${operation}_http_error`,
            message: `${method} ${operation} -> HTTP ${res.status}`,
            meta: { status_code: res.status, error_code: errCode, duration_ms: durationMs },
            remote: false
          });

          if (isNonRetryableSpecial || (res.status < 500 && res.status !== 429)) {
            throw httpErr;
          }
          lastErr = httpErr;
        } else {
          logger({
            level: 'info',
            lane: workspace,
            action: 'cam_request',
            message: `${operation} HTTP ${res.status} (${durationMs}ms)`,
            meta: { operation, status_code: res.status, duration_ms: durationMs },
            remote: false
          });
          return parsed;
        }
      } catch (err) {
        if (
          err instanceof CamHttpError &&
          ((err.status < 500 && err.status !== 429) ||
            (err.status === 502 && err.code === 'quote_scout_image_fetch_failed') ||
            (err.status === 503 &&
              [
                'rrugc_analysis_backpressure',
                'rrugc_keyword_fair_share_wait',
                'rrugc_keyword_review_queue_wait'
              ].includes(String(err.code || ''))))
        ) {
          throw err;
        }
        lastErr = err;
        if (attempt < retries) {
          const wait = (err?.status === 429 ? 4000 : 1000) * 2 ** attempt + Math.random() * 500;
          await sleep(wait);
          continue;
        }
      } finally {
        clearTimeout(timer);
      }
    }
    throw lastErr || new Error(`${operation} failed`);
  }

  // --- 1. Review & TikTokShop Auto Scout ---
  async function reviewHeartbeat(workspace, status, { runId = null, errorCode = null } = {}) {
    const creds = resolveCreds(workspace);
    return requestJson(
      workspace,
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/heartbeat`,
      {
        operation: 'heartbeat',
        body: {
          status,
          client_version: creds.clientVersion,
          machine_label: creds.machineLabel,
          run_id: runId,
          error_code: errorCode
        }
      }
    );
  }

  async function reviewClaim(workspace) {
    const creds = resolveCreds(workspace);
    const payload = await requestJson(
      workspace,
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/claim`,
      { operation: 'claim' }
    );
    return payload && payload.campaign_id ? payload : null;
  }

  async function reviewDiagnostics(workspace = 'gatorhats') {
    const creds = resolveCreds(workspace);
    return requestJson(
      workspace,
      'GET',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/diagnostics`,
      { operation: 'diagnostics', timeoutMs: 15000 }
    );
  }

  async function reviewSubmit(workspace, runId, rows, sourceQuery = null) {
    const creds = resolveCreds(workspace);
    const valid = (rows || [])
      .map(normalizeCandidate)
      .filter((r) => r && allowedPinUrl(r.pin_url) && allowedImageUrl(r.image_url));
    if (!valid.length) throw new Error('Review submit requires at least 1 valid resolved image');
    const safeQuery = sourceQuery
      ? String(sourceQuery).trim().replace(/\s+/g, ' ').slice(0, 500) || null
      : null;
    return requestJson(
      workspace,
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/runs/${runId}/candidates`,
      {
        operation: 'submit_candidates',
        body: {
          items: valid,
          source_query: safeQuery
        }
      }
    );
  }

  async function reviewComplete(workspace, runId, status, errorCode = null) {
    const creds = resolveCreds(workspace);
    return requestJson(
      workspace,
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/runs/${runId}/complete`,
      {
        operation: 'complete_run',
        body: { status, error_code: errorCode }
      }
    );
  }

  // --- 2. Cap Stack Shared Library Lane ---
  async function capStackStatus() {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'GET',
      `/api/v1/realistic-review-ugc/cap-stack/scout-agents/${creds.agentId}/status`,
      { operation: 'cap_stack_status', timeoutMs: 15000 }
    );
  }

  async function capStackClaim() {
    const creds = resolveCreds('gatorhats');
    const payload = await requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/cap-stack/scout-agents/${creds.agentId}/claim`,
      { operation: 'cap_stack_claim' }
    );
    return payload && payload.run ? payload : null;
  }

  async function capStackHeartbeat(runId, status = 'busy') {
    if (!runId) return { ok: true };
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/cap-stack/scout-agents/${creds.agentId}/runs/${runId}/heartbeat`,
      { operation: 'cap_stack_heartbeat', body: { status } }
    );
  }

  async function capStackSubmit(runId, rows, sourceQuery = null) {
    const creds = resolveCreds('gatorhats');
    const valid = (rows || [])
      .map(normalizeCandidate)
      .filter((r) => r && allowedPinUrl(r.pin_url) && allowedImageUrl(r.image_url));
    if (!valid.length) throw new Error('Cap Stack submit requires resolved Pinterest images');
    const safeQuery = sourceQuery
      ? String(sourceQuery).trim().replace(/\s+/g, ' ').slice(0, 256) || null
      : null;
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/cap-stack/scout-agents/${creds.agentId}/runs/${runId}/candidates`,
      {
        operation: 'cap_stack_submit',
        body: { items: valid, source_query: safeQuery }
      }
    );
  }

  async function capStackComplete(runId, status, errorCode = null) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/cap-stack/scout-agents/${creds.agentId}/runs/${runId}/complete`,
      {
        operation: 'cap_stack_complete',
        body: { status, error_code: errorCode }
      }
    );
  }

  // --- 3. Stage 0 Keyword & Quote Scout ---
  async function keywordFetchFeedback() {
    const creds = resolveCreds('gatorhats');
    const payload = await requestJson(
      'gatorhats',
      'GET',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/feedback`,
      { operation: 'keyword_feedback', timeoutMs: 15000 }
    );
    return {
      blockedKeywords: (payload?.blocked_keywords || []).map((x) => String(x).toLowerCase()),
      blockedPins: (payload?.blocked_pins || []).map((x) => String(x))
    };
  }

  async function keywordClaimDynamicQuery() {
    const creds = resolveCreds('gatorhats');
    const payload = await requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/query/claim`,
      { operation: 'claim_dynamic_keyword_query', body: {} }
    );
    return payload?.task && typeof payload.task === 'object' ? payload.task : null;
  }

  async function keywordRenewDynamicQuery(task) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/query/renew`,
      {
        operation: 'renew_dynamic_keyword_query',
        body: { id: task.id, lease_token: task.lease_token }
      }
    );
  }

  async function keywordFinishDynamicQuery(task, stats) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/query/complete`,
      {
        operation: 'complete_dynamic_keyword_query',
        body: {
          id: task.id,
          lease_token: task.lease_token,
          success: Boolean(stats.success),
          retryable: Boolean(stats.retryable),
          scanned_pins: Number(stats.scannedPins || 0),
          found_quotes: Number(stats.foundQuotes || 0),
          new_keywords: Number(stats.newKeywords || 0),
          duplicate_pins: Number(stats.duplicatePins || 0)
        }
      }
    );
  }

  async function keywordClaimPriorityTask() {
    const creds = resolveCreds('gatorhats');
    const payload = await requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/priority/claim`,
      { operation: 'claim_keyword_priority', body: {} }
    );
    return payload?.task && typeof payload.task === 'object' ? payload.task : null;
  }

  async function keywordRenewPriorityTask(task) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/priority/renew`,
      {
        operation: 'renew_keyword_priority',
        body: { id: task.id, lease_token: task.lease_token }
      }
    );
  }

  async function keywordFinishPriorityTask(task, success) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/priority/complete`,
      {
        operation: 'finish_keyword_priority',
        body: { id: task.id, lease_token: task.lease_token, success: Boolean(success) }
      }
    );
  }

  async function keywordSubmitCycleMetrics(cycleId, metrics) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/metrics`,
      {
        operation: 'record_keyword_cycle_metrics',
        body: {
          mode: 'keyword',
          cycle_id: cycleId,
          machine_label: creds.machineLabel,
          scanned_pins: Number(metrics.scannedPins || 0),
          found_quotes: Number(metrics.foundQuotes || 0),
          new_keywords: Number(metrics.newKeywords || 0),
          duplicate_pins: Number(metrics.duplicatePins || 0)
        }
      }
    );
  }

  async function keywordExtractQuote(candidate, { imageBase64 = null, imageMimeType = null } = {}) {
    const creds = resolveCreds('gatorhats');
    const body = {
      pin_url: candidate.pin_url,
      image_url: candidate.image_url,
      alt_text: candidate.alt_text || null
    };
    if (imageBase64 && imageMimeType) {
      body.image_base64 = imageBase64;
      body.image_mime_type = imageMimeType;
    }
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/quote-analysis/extract`,
      {
        operation: imageBase64 ? 'extract_hat_quote_browser_fallback' : 'extract_hat_quote',
        body,
        timeoutMs: 60000
      }
    );
  }

  async function keywordResolveVolume(quotes, { sourceImageUrl = null, sourcePinUrl = null, force = false } = {}) {
    const creds = resolveCreds('gatorhats');
    const body = { keywords: quotes, force: Boolean(force) };
    if (sourceImageUrl) body.source_image_url = sourceImageUrl;
    if (sourcePinUrl) body.source_pin_url = sourcePinUrl;
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/keyword-analysis/resolve`,
      { operation: 'resolve_keyword_volume', body, timeoutMs: 40000 }
    );
  }

  // --- 4. Typography 1-Shot Design Scout ---
  async function typographyFetchKeywords(limit = 3) {
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'GET',
      `/api/v1/realistic-review-ugc/typography/scout-agents/${creds.agentId}/keywords?limit=${encodeURIComponent(
        Math.max(1, Math.min(6, limit))
      )}`,
      { operation: 'typography_keywords' }
    );
  }

  async function typographyUploadReference({ pinId, pinUrl, sourceQuery, keywordId, bytes, mimeType, ext }) {
    const creds = resolveCreds('gatorhats');
    const fd = new FormData();
    fd.set('source_url', pinUrl);
    fd.set('source_query', String(sourceQuery || '').slice(0, 120));
    fd.set('keyword_id', String(keywordId));
    fd.set('file', new Blob([bytes], { type: mimeType }), `typography-pin-${pinId}${ext}`);
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/typography/scout-agents/${creds.agentId}/references`,
      { operation: 'typography_upload', formData: fd, timeoutMs: 35000, retries: 1 }
    );
  }

  // --- 5. Research Inbox Signals & Remote Logs ---
  async function importResearchSignals(signals) {
    if (!Array.isArray(signals) || !signals.length) return { imported: 0 };
    const creds = resolveCreds('gatorhats');
    return requestJson(
      'gatorhats',
      'POST',
      `/api/v1/realistic-review-ugc/research/scout-agents/${creds.agentId}/signals/import`,
      {
        operation: 'import_research_signals',
        body: { signals: signals.slice(0, 50) },
        timeoutMs: 20000,
        retries: 1
      }
    );
  }

  async function uploadRemoteLogs(workspace, events) {
    if (!Array.isArray(events) || !events.length) return { ok: true };
    const creds = resolveCreds(workspace);
    return requestJson(
      workspace,
      'POST',
      `/api/v1/realistic-review-ugc/scout-agents/${creds.agentId}/logs`,
      {
        operation: 'upload_remote_logs',
        body: { events: events.slice(0, 50) },
        timeoutMs: 12000,
        retries: 0
      }
    );
  }

  return {
    resolveCreds,
    reviewHeartbeat,
    reviewClaim,
    reviewDiagnostics,
    reviewSubmit,
    reviewComplete,
    capStackStatus,
    capStackClaim,
    capStackHeartbeat,
    capStackSubmit,
    capStackComplete,
    keywordFetchFeedback,
    keywordClaimDynamicQuery,
    keywordRenewDynamicQuery,
    keywordFinishDynamicQuery,
    keywordClaimPriorityTask,
    keywordRenewPriorityTask,
    keywordFinishPriorityTask,
    keywordSubmitCycleMetrics,
    keywordExtractQuote,
    keywordResolveVolume,
    typographyFetchKeywords,
    typographyUploadReference,
    importResearchSignals,
    uploadRemoteLogs
  };
}
