import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { spyFetch } from "./api";
import "./MuseMonitor.css";

type Event = {eventType: string; occurredAtUtc: string; receivedAtUtc: string; traceId: string | null; payload: Record<string, unknown>};
type Worker = {workerId: string; status: string; heartbeatAgeSeconds: number | null; apiActivityAgeSeconds: number | null; lastHeartbeat?: Event | null; lastApiActivity?: Event | null; lastError?: Event | null; cooldown?: {cooldownActive: boolean; secondsRemaining?: number}; executionReadiness?: {ready: boolean; reason?: string | null}};
type GatewayState = "NOT_LINKED" | "PENDING" | "FENCED" | "WAITING" | "BUSY" | "RECONCILE" | "UNKNOWN" | "COOLDOWN" | "HOLD";
type GatewayWork = {flow: "image" | "video"; jobId: string | null; heartbeatAtUtc: string | null; saved: number | null; required: number | null; errorObserved: boolean; leaseExpired?: boolean; businessClosed: boolean};
type Registration = "REGISTERED" | "CONFIG_ONLY" | "NOT_REGISTERED" | "DISABLED" | "UNKNOWN";
type Registrations = Record<"image" | "video", Record<string, Registration>>;
type GatewayAccount = {accountId: string; image: GatewayState; video: GatewayState;
  imageWorkerId?: string; videoWorkerId?: string;
  providerConnection?: "UNVERIFIED"; current?: GatewayWork | null;
  completedImageJobs24h?: number | null; completedVideoJobs24h?: number | null;
  runnerHeartbeatAgeSeconds?: number | null;
};
type Counts = {byStatus: Record<string, number>; expiredClaims: number; missingLeaseExpiry: number};
type ManualControl = {revision: number; enabled: Record<string, boolean>; canManage: boolean};
type StorageHealth = {enabled: boolean; unavailable?: boolean; limit?: number; active?: number; waiting?: number; ok?: number; transient?: number; permanent?: number; cooldownSeconds?: number; queuePolicy?: string; scope?: string};
type Report = {
  storageHealth?: StorageHealth;
  manualControl?: ManualControl | null;
  bridgeVersion: string; asOfUtc: string; videoAspectPhase: string;
  workers: Worker[]; commands: Counts; jobs: Counts;
  gatewayAccounts?: GatewayAccount[];
  workerRegistrations?: Registrations;
  queueRecovery: {enabled: boolean; status: string; lastSweepAgeSeconds: number | null; lastSweep: Event | null};
  rendererCircuit?: {state: string; retryAfterSeconds: number; retryAtUtc?: string | null};
  recentEvents: Event[]; alerts: {id: string; severity: string; message: string}[];
};
const labels: Record<string, string> = {
  HEARTBEAT_RECENT: "Heartbeat OK",
  API_ACTIVE_HEARTBEAT_UNCONFIRMED: "API active · heartbeat unconfirmed",
  NO_RECENT_SIGNAL: "No recent signal",
  NOT_OBSERVED: "Not observed",
  RECENT: "Running", STALE: "Stale", LAST_SWEEP_FAILED: "Last sweep failed", DISABLED: "Disabled",
};
const gatewayLabels: Record<GatewayState, string> = {
  NOT_LINKED: "Lease not linked", PENDING: "Pending activation", FENCED: "Lease verified",
  WAITING: "Waiting", BUSY: "Reserved", RECONCILE: "Review required", UNKNOWN: "Unknown",
  COOLDOWN: "Cooldown", HOLD: "Hold",
};
const gatewayTone = (state: GatewayState) =>
  ["BUSY", "FENCED"].includes(state) ? "good" : ["RECONCILE", "HOLD", "UNKNOWN"].includes(state) ? "bad" : "warn";
const age = (seconds: number | null | undefined) => seconds == null ? "—" :
  seconds < 60 ? seconds + "s ago" : seconds < 3600 ? Math.floor(seconds / 60) + "m ago" :
  Math.floor(seconds / 3600) + "h ago";
const field = (e: Event | null | undefined, key: string) => {
  const value = e?.payload?.[key];
  return typeof value === "string" || typeof value === "number" ? String(value) : "—";
};
const dateText = (value: string) => {
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? "—" : d.toLocaleString("en-GB", {timeZone:"Asia/Ho_Chi_Minh", hour12:false});
};
const errorEvent = (e: Event) => Boolean(e.payload.errorCode) && e.payload.errorCode !== "NONE" || e.eventType === "CAM_RECOVERY_FAILED";
const tone = (status: string) => ["HEARTBEAT_RECENT", "RECENT", "closed"].includes(status) ? "good" : ["NO_RECENT_SIGNAL", "LAST_SWEEP_FAILED", "STALE"].includes(status) ? "bad" : "warn";

const ACCOUNT_IDS = ["muse-01", "muse-02", "muse-03", "muse-04"] as const;

export function gatewayAccountSlots(accounts?: GatewayAccount[]): GatewayAccount[] {
  return ACCOUNT_IDS.map(accountId => {
    const account = accounts?.find(row => row.accountId === accountId);
    return account ?? {accountId, image: "UNKNOWN", video: "UNKNOWN", providerConnection: "UNVERIFIED"};
  });
}

const registrationLabels: Record<Registration, string> = {
  REGISTERED: "Registered", CONFIG_ONLY: "Pending activation", NOT_REGISTERED: "Not registered",
  DISABLED: "Disabled", UNKNOWN: "Unknown",
};

export function workerSlot(account: GatewayAccount, flow: "image" | "video", report: Pick<Report, "workers" | "gatewayAccounts" | "workerRegistrations">) {
  const key = flow === "image" ? "imageWorkerId" : "videoWorkerId";
  const nominal = flow === "image" ? account.accountId.replace("muse-", "muse-image-") : account.accountId;
  const explicit = account[key];
  // A nominal slot is not evidence that two worker IDs share a physical login.
  // Never attribute another account's explicitly bound worker to this slot.
  const workerId = explicit ?? ((report.gatewayAccounts ?? []).some(a => a.accountId !== account.accountId && a[key] === nominal) ? null : nominal);
  const registration = workerId ? report.workerRegistrations?.[flow]?.[workerId] ?? "UNKNOWN" : "UNKNOWN";
  const signal = workerId ? report.workers.find(w => w.workerId === workerId) : undefined;
  const status = !workerId ? "Assigned elsewhere" :
    registration === "CONFIG_ONLY" || registration === "NOT_REGISTERED" || registration === "DISABLED" ? registrationLabels[registration] :
    signal?.status === "HEARTBEAT_RECENT" ? "Heartbeat OK" :
    signal?.status === "API_ACTIVE_HEARTBEAT_UNCONFIRMED" ? "CAM API active" :
    signal?.status === "NO_RECENT_SIGNAL" ? "No recent signal" :
    registrationLabels[registration];
  return {workerId, registration, status, signal, tone: status === "Heartbeat OK" ? "good" :
    registration === "DISABLED" || status === "No recent signal" ? "bad" : registration === "CONFIG_ONLY" ? "warn" : "neutral"};
}

function WorkerStatus({account, flow, report, saving, stale, onToggle}: {
  account: GatewayAccount; flow: "image" | "video"; report: Report; saving: string | null;
  stale: boolean; onToggle: (workerId: string, enabled: boolean) => void;
}) {
  const slot = workerSlot(account, flow, report);
  const control = report.manualControl;
  const value = slot.workerId ? control?.enabled[slot.workerId] : undefined;
  const admitted = slot.registration === "REGISTERED";
  const enabled = admitted && value === true;
  const canToggle = admitted && value !== undefined && control?.canManage === true && !saving && !stale;
  const reason = !admitted ? "Activation required" : value === undefined ? "Control unavailable" :
    !control?.canManage ? "Manage permission required" : stale ? "Refresh required" :
    enabled ? "Pause new jobs; finish current work" : "Allow new jobs when eligible";
  const status = admitted && value === false ? "Paused" : slot.status;
  const display = status === "Heartbeat OK" ? "Online" : status === "No recent signal" ? "No signal" :
    status === "Pending activation" ? "Pending" : status === "Registered" ? "Registered" : status;
  return <div className="cam-muse-flow" title={slot.workerId ?? undefined}>
    <div className="cam-muse-flow-status">
      <strong className={status === "Paused" ? "neutral" : slot.tone}><span className="cam-muse-dot" aria-hidden="true"/>{display}</strong>
      <small>{slot.registration === "CONFIG_ONLY" ? "Config only" :
        slot.signal?.heartbeatAgeSeconds != null ? age(slot.signal.heartbeatAgeSeconds) :
        slot.signal?.apiActivityAgeSeconds != null ? "API " + age(slot.signal.apiActivityAgeSeconds) :
        slot.registration === "REGISTERED" ? "Signal unconfirmed" : slot.registration === "UNKNOWN" ? "Unknown" : "Not ready"}</small>
    </div>
    <button type="button" role="switch" aria-checked={enabled}
      aria-label={(slot.workerId ?? account.accountId + "-" + flow) + " accept new jobs"}
      title={reason} disabled={!canToggle} className={"cam-muse-switch " + (enabled ? "is-on" : "")}
      onClick={() => slot.workerId && onToggle(slot.workerId, !enabled)}>
      <span className="cam-muse-switch-track" aria-hidden="true"/><span>{saving === slot.workerId ? "…" : enabled ? "ON" : "OFF"}</span>
    </button>
  </div>;
}

export function MuseMonitor() {
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [worker, setWorker] = useState("all");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [saving, setSaving] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const toggleLock = useRef(false);
  useEffect(() => {
    if (!open || saving) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      setBusy(true);
      try {
        const report = await spyFetch<Report>("/muse-monitor", {signal:abort.signal});
        if (!abort.signal.aborted) { setData(report); setError(""); }
      } catch {
        if (!abort.signal.aborted) setError("Could not refresh CAM diagnostics. Last snapshot, if any, is not live.");
      } finally {
        if (!abort.signal.aborted) { setBusy(false); timer = setTimeout(load, 15000); }
      }
    };
    void load();
    return () => { abort.abort(); if (timer) clearTimeout(timer); };
  }, [open, refresh, saving]);
  async function toggleWorker(workerId: string, enabled: boolean) {
    const control = data?.manualControl;
    if (!control?.canManage || toggleLock.current || error || control.enabled[workerId] === undefined) return;
    toggleLock.current = true; setSaving(workerId); setActionError("");
    try {
      const result = await spyFetch<Omit<ManualControl, "canManage">>("/muse-monitor/workers/" + encodeURIComponent(workerId), {
        method:"PUT", body:JSON.stringify({enabled, expectedRevision:control.revision}),
      });
      if (result.enabled[workerId] !== enabled) throw Error("Unconfirmed state");
      setData(current => current ? {...current, manualControl:{...result, canManage:control.canManage}} : current);
    } catch {
      setActionError("Worker change not confirmed. Refreshing the server state.");
    } finally {
      toggleLock.current = false; setSaving(null); setRefresh(x => x + 1);
    }
  }
  function show() {
    setOpen(true); setError(""); setActionError(""); setData(null); setWorker("all"); setErrorsOnly(false);
    dialog.current?.showModal();
  }
  function closed() { setOpen(false); setBusy(false); trigger.current?.focus(); }
  const events = data?.recentEvents.filter(e => (worker === "all" || e.payload.workerId === worker) && (!errorsOnly || errorEvent(e))) ?? [];
  return <>
    <button type="button" className="cam-muse-monitor-trigger" ref={trigger} onClick={show}
      title="Muse Settings · 4" aria-label="Muse Settings · 4" aria-haspopup="dialog">
      Muse<span className="etsy-muse-detail"> Settings</span> · 4
    </button>
    {createPortal(<dialog ref={dialog} onClose={closed} className="cam-muse-monitor" aria-labelledby="cam-muse-monitor-title">
      <header className="cam-muse-monitor-head">
        <div><h2 id="cam-muse-monitor-title">CAM · Muse Settings</h2>
          <small>{data ? "Bridge " + data.bridgeVersion + " · " + dateText(data.asOfUtc) + " GMT+7" : "Live worker controls"}</small>
        </div>
        <div className="cam-muse-actions">
          <button type="button" onClick={() => setRefresh(x => x + 1)} disabled={busy || !!saving}>{busy ? "Refreshing…" : "Refresh"}</button>
          <button type="button" aria-label="Close Muse Settings" onClick={() => dialog.current?.close()}>×</button>
        </div>
      </header>
      <div className="cam-muse-monitor-body">
        {error && <p role="alert" className="cam-muse-notice bad">{error}</p>}
        {actionError && <p role="alert" className="cam-muse-notice bad">{actionError}</p>}
        {!data && !error && <p role="status">Loading CAM diagnostics…</p>}
        {data && <>
          <section aria-label="Muse gateway accounts">
            <div className="cam-muse-overview"><strong>4 accounts</strong><small>Switches control new jobs · Current jobs finish safely</small></div>
            {!data.manualControl && <p className="cam-muse-notice">Manual controls unavailable. Refresh after the CAM backend update.</p>}
            {!data.gatewayAccounts && <p className="cam-muse-notice">Account links unavailable. Worker registration is shown separately.</p>}
            <div className="cam-muse-accounts">
              <div className="cam-muse-account-header"><span>Account</span><span>Image</span><span>Video</span><span>Shared lease</span></div>
              {gatewayAccountSlots(data.gatewayAccounts).map(account => <article key={account.accountId} className="cam-muse-account-row">
                <div className="cam-muse-account-id"><strong>{account.accountId.replace("muse-", "Muse ")}</strong><small title="Provider login is not verified by CAM heartbeat">Login unverified</small></div>
                <WorkerStatus account={account} flow="image" report={data} saving={saving} stale={!!error} onToggle={toggleWorker}/>
                <WorkerStatus account={account} flow="video" report={data} saving={saving} stale={!!error} onToggle={toggleWorker}/>
                <div className="cam-muse-lease-cell">
                  {account.image === account.video ? <strong className={gatewayTone(account.image)}>{gatewayLabels[account.image] ?? "Unknown"}</strong> :
                    <><small className={gatewayTone(account.image)}>I · {gatewayLabels[account.image] ?? "Unknown"}</small><small className={gatewayTone(account.video)}>V · {gatewayLabels[account.video] ?? "Unknown"}</small></>}
                  {account.current && <small title={account.current.jobId ?? undefined}>{account.current.flow === "image" ? "Image" : "Video"} · {account.current.saved != null && account.current.required != null ? `${account.current.saved}/${account.current.required}` : "Active job"}</small>}
                  {(account.current?.errorObserved || account.current?.leaseExpired) && <small className="bad">Reconcile required</small>}
                  {account.current?.businessClosed && <small className="warn">Release pending</small>}
                </div>
              </article>)}
            </div>
            <p className="cam-muse-foot">Pending workers require activation. ON allows eligible claims, not proof of an online renderer. Unlinked slots do not establish shared provider login.</p>
          </section>
          <details open={!data.gatewayAccounts} className="cam-muse-diagnostics">
          <summary>Worker diagnostics</summary>
          {data.storageHealth && <section aria-label="Storage health">
            <h3>Storage Health · Google Drive</h3>
            <a href="/ai-operations?tab=providers#imagegen-drive-oauth">Kiểm tra kết nối ImageGen Drive · Quản trị viên</a>
            {data.storageHealth.enabled ? <div className="cam-muse-metrics">
              <div><small>Upload slots</small><strong>{data.storageHealth.active ?? 0} / {data.storageHealth.limit ?? "—"}</strong><small>Active / adaptive limit</small></div>
              <div><small>Waiting for Drive</small><strong>{data.storageHealth.waiting ?? 0}</strong><small>FIFO · shared CAM host</small></div>
              <div><small>Completed writes</small><strong className="good">{data.storageHealth.ok ?? 0}</strong><small>Cumulative storage operations</small></div>
              <div><small>Transient / permanent</small><strong>{data.storageHealth.transient ?? 0} / {data.storageHealth.permanent ?? 0}</strong><small>{data.storageHealth.cooldownSeconds ? "Cooldown " + data.storageHealth.cooldownSeconds + "s" : "No shared cooldown"}</small></div>
            </div> : <p>{data.storageHealth.unavailable ? "Storage diagnostics unavailable." : "Drive admission is not enabled."}</p>}
          </section>}
          <div className="cam-muse-metrics">
            <div><small>Queue recovery</small><strong className={tone(data.queueRecovery.status)}>{labels[data.queueRecovery.status] ?? data.queueRecovery.status}</strong><small>{age(data.queueRecovery.lastSweepAgeSeconds)}</small></div>
            <div><small>Renderer circuit</small><strong className={tone(data.rendererCircuit?.state ?? "")}>{data.rendererCircuit?.state ?? "Unknown"}</strong><small>{data.rendererCircuit?.retryAfterSeconds ? "Retry in " + data.rendererCircuit.retryAfterSeconds + "s" : "CAM-side policy"}</small></div>
            <div><small>Video commands</small><strong>{data.commands.byStatus.receipt_submitted ?? 0} receipts</strong><small>{data.commands.byStatus.pending ?? 0} pending · {data.commands.byStatus.claimed ?? 0} claimed</small></div>
            <div><small>Video jobs</small><strong>{data.jobs.byStatus.qa_hold ?? 0} QA hold</strong><small>{data.videoAspectPhase === "vertical_first" ? "9:16 first" : data.videoAspectPhase} · {data.jobs.expiredClaims} expired</small></div>
          </div>
          <h3>Workers</h3>
          <div className="cam-muse-workers">
            {data.workers.map(w => <article key={w.workerId}>
              <div className="cam-muse-worker-head"><strong>{w.workerId}</strong><span className={tone(w.status)}>{labels[w.status] ?? w.status}</span></div>
              <dl>
                <dt>Last API</dt><dd>{age(w.apiActivityAgeSeconds)}</dd>
                <dt>Heartbeat V2</dt><dd>{age(w.heartbeatAgeSeconds)}</dd>
                <dt>Execution</dt><dd>{w.executionReadiness?.ready === false ? "Standby / not cleared" : w.executionReadiness?.ready === true ? "Allowed" : "Unconfirmed"}</dd>
                <dt>Cooldown</dt><dd>{w.cooldown?.cooldownActive ? String(w.cooldown.secondsRemaining ?? "—") + "s" : w.cooldown ? "No active cooldown" : "Unknown"}</dd>
                <dt>Last error</dt><dd>{w.lastError ? field(w.lastError,"errorCode") + " · " + dateText(w.lastError.occurredAtUtc) : "None observed"}</dd>
              </dl>
            </article>)}
          </div>
          <h3>Active diagnostics</h3>
          {data.alerts.length ? <div className="cam-muse-alerts">{data.alerts.map(a => <div key={a.id} className={a.severity === "error" ? "bad" : a.severity === "warning" ? "warn" : ""}><span>{a.severity.toUpperCase()}</span> {a.message}</div>)}</div> : <p>No active alerts from available CAM evidence.</p>}
          <div className="cam-muse-timeline-head">
            <h3>Recent events <small>(last {data.recentEvents.length})</small></h3>
            <div className="cam-muse-actions">
              <select aria-label="Filter Muse worker" value={worker} onChange={e => setWorker(e.target.value)}><option value="all">All sources</option>{data.workers.map(w => <option key={w.workerId} value={w.workerId}>{w.workerId}</option>)}</select>
              <label><input type="checkbox" checked={errorsOnly} onChange={e=>setErrorsOnly(e.target.checked)}/> Errors only</label>
            </div>
          </div>
          <div className="cam-muse-table-wrap"><table><thead><tr><th>Time · GMT+7</th><th>Source</th><th>Event / Route</th><th>Listing</th><th>HTTP / Outcome</th><th>Error</th></tr></thead>
            <tbody>{events.map((e,i)=><tr key={(e.traceId ?? e.receivedAtUtc)+":"+i}><td>{dateText(e.occurredAtUtc)}</td><td>{field(e,"workerId") === "—" ? "CAM" : field(e,"workerId")}</td><td>{e.eventType}<small>{field(e,"route")}</small></td><td>{field(e,"listingId")}</td><td>{field(e,"httpStatus")} / {field(e,"outcome")}</td><td className={errorEvent(e) ? "bad" : ""}>{field(e,"errorCode")}</td></tr>)}
            {!events.length && <tr><td colSpan={6}>No matching recent events.</td></tr>}</tbody></table></div>
          <p className="cam-muse-foot">CAM API activity is not proof of a live renderer or successful output. Alerts here are read-only; no manual retry or lease release. Refreshes every 15 seconds while open.</p>
          </details>
        </>}
      </div>
    </dialog>, document.body)}
  </>;
}