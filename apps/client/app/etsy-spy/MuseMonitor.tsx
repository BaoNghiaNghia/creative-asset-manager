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
type Report = {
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

function WorkerStatus({account, flow, report}: {account: GatewayAccount; flow: "image" | "video"; report: Report}) {
  const slot = workerSlot(account, flow, report);
  return <div className="cam-muse-flow">
    <div className="cam-muse-flow-title"><strong>{flow === "image" ? "Image" : "Video"}</strong><small>{slot.workerId ?? "—"}</small></div>
    <strong className={slot.tone}>{slot.status}</strong>
    <small>{slot.registration === "CONFIG_ONLY" ? "Config only · claims disabled" :
      slot.signal?.heartbeatAgeSeconds != null ? "Heartbeat: " + age(slot.signal.heartbeatAgeSeconds) :
      slot.signal?.apiActivityAgeSeconds != null ? "Last API: " + age(slot.signal.apiActivityAgeSeconds) :
      slot.registration === "REGISTERED" ? "Runner signal not confirmed" : "No verified runner signal"}</small>
    {slot.signal?.executionReadiness?.ready === false && slot.registration !== "CONFIG_ONLY" && <small className="warn">Execution not cleared</small>}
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
  useEffect(() => {
    if (!open) return;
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
  }, [open, refresh]);
  function show() {
    setOpen(true); setError(""); setData(null); setWorker("all"); setErrorsOnly(false);
    dialog.current?.showModal();
  }
  function closed() { setOpen(false); setBusy(false); trigger.current?.focus(); }
  const events = data?.recentEvents.filter(e => (worker === "all" || e.payload.workerId === worker) && (!errorsOnly || errorEvent(e))) ?? [];
  return <>
    <button type="button" className="cam-muse-monitor-trigger" ref={trigger} onClick={show}>Muse Settings · 4</button>
    {createPortal(<dialog ref={dialog} onClose={closed} className="cam-muse-monitor" aria-labelledby="cam-muse-monitor-title">
      <header className="cam-muse-monitor-head">
        <div><h2 id="cam-muse-monitor-title">CAM · Muse Settings</h2>
          <small>{data ? "Bridge " + data.bridgeVersion + " · " + dateText(data.asOfUtc) + " GMT+7" : "Live diagnostics · read only"}</small>
        </div>
        <div className="cam-muse-actions">
          <button type="button" onClick={() => setRefresh(x => x + 1)} disabled={busy}>{busy ? "Refreshing…" : "Refresh"}</button>
          <button type="button" aria-label="Close Muse Settings" onClick={() => dialog.current?.close()}>×</button>
        </div>
      </header>
      <div className="cam-muse-monitor-body">
        {error && <p role="alert" className="cam-muse-notice bad">{error}</p>}
        {!data && !error && <p role="status">Loading CAM diagnostics…</p>}
        {data && <>
          <section aria-label="Muse gateway accounts">
            <h3>Muse Accounts · 4 slots</h3>
            {!data.gatewayAccounts && <p className="cam-muse-notice">Shared account status is not available from this backend. Unknown does not mean offline.</p>}
            <div className="cam-muse-account-grid">
              {gatewayAccountSlots(data.gatewayAccounts).map(account => <article key={account.accountId} className="cam-muse-account-card">
                <div className="cam-muse-worker-head">
                  <strong>{account.accountId.replace("muse-", "Muse ")}</strong>
                  <small>Provider login unverified</small>
                </div>
                <div className="cam-muse-account-flows">
                  <WorkerStatus account={account} flow="image" report={data}/>
                  <WorkerStatus account={account} flow="video" report={data}/>
                </div>
                <div className="cam-muse-lease-summary">
                  <small>Shared account lease</small>
                  {account.image === account.video ? <strong className={gatewayTone(account.image)}>{gatewayLabels[account.image] ?? "Unknown"}</strong> :
                    <strong>Image: <span className={gatewayTone(account.image)}>{gatewayLabels[account.image] ?? "Unknown"}</span> · Video: <span className={gatewayTone(account.video)}>{gatewayLabels[account.video] ?? "Unknown"}</span></strong>}
                </div>
                {account.current && <dl>
                  <dt>Gateway work</dt><dd>{account.current.flow === "image" ? "Image" : "Video"}</dd>
                  <dt>Job</dt><dd title={account.current.jobId ?? undefined}>{account.current.jobId?.slice(0,8) ?? "—"}</dd>
                  <dt>Saved receipts</dt><dd>{account.current.saved != null && account.current.required != null ? `${account.current.saved}/${account.current.required}` : "—"}</dd>
                  <dt>Job heartbeat</dt><dd>{account.current.heartbeatAtUtc ? dateText(account.current.heartbeatAtUtc) : "—"}</dd>
                </dl>}
                {(account.completedImageJobs24h != null || account.completedVideoJobs24h != null) && <p className="cam-muse-account-totals">Gateway closed · 24h: {account.completedImageJobs24h ?? "—"} image · {account.completedVideoJobs24h ?? "—"} video</p>}
                {account.current?.errorObserved && <p className="cam-muse-account-warning bad">Job error observed · reconcile</p>}
                {account.current?.leaseExpired && !account.current?.businessClosed && <p className="cam-muse-account-warning bad">Business lease expired · reconcile</p>}
                {account.current?.businessClosed && <p className="cam-muse-account-warning warn">Business closed · account release pending</p>}
              </article>)}
            </div>
            <p className="cam-muse-foot">Worker registration and heartbeat are independent of shared account leases. Unlinked worker IDs are nominal slots, not verified provider pairings. Pending workers cannot claim jobs. Existing workers may continue their current flows; Run/Stop/Resume remain in those controls. Provider login is not verified by heartbeat.</p>
          </section>
          <details open={!data.gatewayAccounts} className="cam-muse-diagnostics">
          <summary>Worker diagnostics</summary>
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