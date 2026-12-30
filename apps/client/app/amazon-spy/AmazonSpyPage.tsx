import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchAccessIdentity } from "../../features/access_management";
import { AmazonCompactIcon } from "../components/Icons";
import { WorkspacePageHeader } from "../components/WorkspacePageHeader";
import {
  addAmazonBlacklistPhrase,
  bulkSetAmazonListingPick,
  fetchAmazonAgents,
  fetchAmazonBlacklist,
  fetchAmazonKeywords,
  fetchAmazonListings,
  fetchAmazonSummary,
  pairAmazonAgent,
  removeAmazonBlacklistPhrase,
  revokeAmazonAgent,
  rotateAmazonAgent,
  setAmazonListingLater,
  setAmazonListingPick,
  type AmazonAgentItem,
  type AmazonBlacklistItem,
  type AmazonKeywordItem,
  type AmazonPairedAgentCredential,
  type AmazonSpyListingItem,
  type AmazonSpySummary,
} from "./api";
import "./AmazonSpyPage.css";

type AmazonTab = "eligible" | "picked" | "later" | "blacklist" | "keywords";

const OCCASION_LABELS: Record<string, string> = {
  evergreen: "Evergreen",
  halloween: "Halloween",
  christmas: "Christmas",
  thanksgiving: "Thanksgiving",
  valentines_day: "Valentine's Day",
  st_patricks_day: "St. Patrick's Day",
  easter: "Easter",
  mothers_day: "Mother's Day",
  fathers_day: "Father's Day",
  fourth_of_july: "4th of July",
  back_to_school: "Back to School",
  graduation: "Graduation",
};

function formatOccasion(key: string | null | undefined): string {
  const clean = (key || "evergreen").trim();
  if (!clean) return "Evergreen";
  return OCCASION_LABELS[clean] || clean.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
}

function formatFulfillment(cls: string | null | undefined): { label: string; tone: "merch" | "fba" | "fbm" } {
  if (cls === "MERCH_ON_DEMAND") return { label: "Merch on Demand", tone: "merch" };
  if (cls === "FBA_3P") return { label: "FBA 3P POD", tone: "fba" };
  return { label: "FBM POD", tone: "fbm" };
}

function formatNumber(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return val.toLocaleString("en-US");
}

function formatBought(val: number | null | undefined): string {
  if (val === null || val === undefined || val <= 0) return "BSR Proven";
  return `${val.toLocaleString("en-US")}+/mo`;
}

function formatRelativeMoment(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const parsed = Date.parse(iso);
  if (!Number.isFinite(parsed)) return "Never";
  const diffSec = Math.max(0, Math.round((Date.now() - parsed) / 1000));
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

function statusLabel(status: AmazonSpySummary["source_status"] | undefined): string {
  if (status === "online") return "Windows Scout Online";
  if (status === "sync_delayed") return "Scout Sync Delayed";
  if (status === "offline") return "Windows Scout Offline";
  return "Scout Unpaired";
}

function redesignStateLabel(item: AmazonSpyListingItem): { text: string; ready: boolean } {
  const slotCount = item.listingImageSlots?.length ?? 0;
  const designCount = item.designs?.length ?? item.extraction?.design_count ?? 0;
  const st = item.extraction?.status || "queued_on_worker";
  if (slotCount >= 10) return { text: `C1717 Complete (${slotCount}/10)`, ready: true };
  if (slotCount > 0) return { text: `Redesign ${slotCount}/10 saved`, ready: true };
  if (designCount > 0) return { text: `Design PNG Ready (${designCount})`, ready: true };
  if (st === "watermark_hold") return { text: "Watermark QA Hold", ready: false };
  if (st === "processing" || item.extraction?.job_status === "processing") {
    return { text: "Extracting Design…", ready: false };
  }
  return { text: "Queued for CAM Image Extension", ready: false };
}

export function AmazonSpyPage() {
  const [canManage, setCanManage] = useState(false);
  const [tab, setTab] = useState<AmazonTab>("eligible");
  const [summary, setSummary] = useState<AmazonSpySummary | null>(null);

  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [occasion, setOccasion] = useState("all");
  const [fulfillment, setFulfillment] = useState("all");
  const [sort, setSort] = useState("demandScore");
  const [direction, setDirection] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);
  const [refreshTick, setRefreshTick] = useState(0);

  const [listings, setListings] = useState<AmazonSpyListingItem[]>([]);
  const [listingsTotal, setListingsTotal] = useState(0);
  const [keywords, setKeywords] = useState<AmazonKeywordItem[]>([]);
  const [keywordsTotal, setKeywordsTotal] = useState(0);
  const [blacklist, setBlacklist] = useState<AmazonBlacklistItem[]>([]);
  const [newPhrase, setNewPhrase] = useState("");

  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);

  // Preview Modal
  const [previewModal, setPreviewModal] = useState<{ title: string; imageUrl: string; externalUrl?: string } | null>(null);

  // Pair Windows Scout Modal
  const [pairOpen, setPairOpen] = useState(false);
  const [agents, setAgents] = useState<AmazonAgentItem[]>([]);
  const [agentName, setAgentName] = useState("DESKTOP-DV7AHB9 Amazon Scout");
  const [pairedCred, setPairedCred] = useState<AmazonPairedAgentCredential | null>(null);
  const [copiedConfig, setCopiedConfig] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchAccessIdentity()
      .then(id => {
        if (alive) setCanManage(id.permissions.includes("etsy_spy.manage"));
      })
      .catch(() => {
        if (alive) setCanManage(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQuery(queryInput.trim());
      setPage(1);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [queryInput]);

  const loadSummary = useCallback((signal?: AbortSignal) => {
    return fetchAmazonSummary(signal)
      .then(data => setSummary(data))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadSummary(ctrl.signal);
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadSummary();
    }, 25000);
    return () => {
      ctrl.abort();
      window.clearInterval(interval);
    };
  }, [loadSummary, refreshTick]);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError("");

    if (tab === "eligible" || tab === "picked" || tab === "later") {
      fetchAmazonListings(
        {
          state: tab,
          q: query,
          occasion,
          fulfillment,
          sort: tab === "picked" && sort === "demandScore" ? "pickedAt" : sort,
          direction,
          page,
          pageSize: 50,
        },
        ctrl.signal,
      )
        .then(res => {
          if (ctrl.signal.aborted) return;
          setListings(res.items);
          setListingsTotal(res.total);
          setSelectedKeys(prev => prev.filter(k => res.items.some(item => item.listingKey === k)));
        })
        .catch(err => {
          if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : "Unable to load Amazon listings");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false);
        });
    } else if (tab === "blacklist") {
      fetchAmazonBlacklist(ctrl.signal)
        .then(res => {
          if (!ctrl.signal.aborted) setBlacklist(res.items);
        })
        .catch(err => {
          if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : "Unable to load blacklist");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false);
        });
    } else if (tab === "keywords") {
      fetchAmazonKeywords({ q: query, occasion, page, pageSize: 100 }, ctrl.signal)
        .then(res => {
          if (!ctrl.signal.aborted) {
            setKeywords(res.items);
            setKeywordsTotal(res.total);
          }
        })
        .catch(err => {
          if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : "Unable to load keywords");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false);
        });
    }

    return () => ctrl.abort();
  }, [tab, query, occasion, fulfillment, sort, direction, page, refreshTick]);

  useEffect(() => {
    if (!pairOpen && !previewModal) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (previewModal) setPreviewModal(null);
        else if (pairOpen) setPairOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pairOpen, previewModal]);

  const openPairModal = async () => {
    setPairOpen(true);
    setPairedCred(null);
    setCopiedConfig(false);
    try {
      const res = await fetchAmazonAgents();
      setAgents(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load Scout agents");
    }
  };

  const handleCreateAgent = async () => {
    if (!agentName.trim() || busyKey) return;
    setBusyKey("pair-agent");
    setError("");
    try {
      const created = await pairAmazonAgent(agentName.trim());
      setPairedCred(created);
      setCopiedConfig(false);
      const list = await fetchAmazonAgents();
      setAgents(list.items);
      void loadSummary();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to pair Windows Scout");
    } finally {
      setBusyKey(null);
    }
  };

  const handleRotateAgent = async (agentId: string) => {
    if (busyKey) return;
    setBusyKey(`rotate-${agentId}`);
    try {
      const rotated = await rotateAmazonAgent(agentId);
      setPairedCred(rotated);
      setCopiedConfig(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to rotate token");
    } finally {
      setBusyKey(null);
    }
  };

  const handleRevokeAgent = async (agentId: string) => {
    if (busyKey) return;
    setBusyKey(`revoke-${agentId}`);
    try {
      await revokeAmazonAgent(agentId);
      const list = await fetchAmazonAgents();
      setAgents(list.items);
      void loadSummary();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to revoke agent");
    } finally {
      setBusyKey(null);
    }
  };

  const handleTogglePick = async (item: AmazonSpyListingItem, nextPicked: boolean) => {
    if (!canManage || busyKey) return;
    setBusyKey(`pick-${item.listingKey}`);
    setError("");
    setNotice("");
    try {
      const res = await setAmazonListingPick(item.listingKey, nextPicked);
      setNotice(
        nextPicked
          ? `Picked ${item.listingKey} — ${res.redesignQueued ? "queued for AI Redesign (CAM Image Extension)." : "added to Picked."}`
          : `Unpicked ${item.listingKey} and cancelled pending extraction.`,
      );
      setRefreshTick(v => v + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update Pick status");
    } finally {
      setBusyKey(null);
    }
  };

  const handleBulkPick = async (nextPicked: boolean) => {
    if (!canManage || !selectedKeys.length || busyKey) return;
    setBusyKey("bulk-pick");
    setError("");
    setNotice("");
    try {
      const res = await bulkSetAmazonListingPick(selectedKeys, nextPicked);
      setSelectedKeys([]);
      setNotice(
        nextPicked
          ? `Picked ${res.count} Amazon listings (${res.redesignQueued} queued for AI Redesign).`
          : `Unpicked ${res.count} Amazon listings.`,
      );
      setRefreshTick(v => v + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Bulk Pick operation failed");
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleLater = async (item: AmazonSpyListingItem, nextLater: boolean) => {
    if (!canManage || busyKey) return;
    setBusyKey(`later-${item.listingKey}`);
    setError("");
    try {
      await setAmazonListingLater(item.listingKey, nextLater);
      setNotice(nextLater ? `Moved ${item.listingKey} to Later vault.` : `Restored ${item.listingKey} to Eligible listings.`);
      setRefreshTick(v => v + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update Later status");
    } finally {
      setBusyKey(null);
    }
  };

  const handleAddBlacklist = async () => {
    const phrases = newPhrase
      .split(/[;,\n]+/)
      .map(value => value.trim())
      .filter(Boolean);
    if (!canManage || !phrases.length || busyKey) return;
    setBusyKey("add-bl");
    setError("");
    try {
      const res = await addAmazonBlacklistPhrase(phrases.length === 1 ? phrases[0] : phrases);
      setNewPhrase("");
      if (Array.isArray(res.items)) {
        setBlacklist(res.items);
        setSummary(prev => (prev ? { ...prev, blacklist: res.items!.length } : prev));
        void loadSummary();
      } else {
        setRefreshTick(v => v + 1);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to add blacklist phrase");
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemoveBlacklist = async (phrase: string) => {
    if (!canManage || busyKey) return;
    setBusyKey(`rm-bl-${phrase}`);
    setError("");
    try {
      const res = await removeAmazonBlacklistPhrase(phrase);
      if (Array.isArray(res.items)) {
        setBlacklist(res.items);
        setSummary(prev => (prev ? { ...prev, blacklist: res.items!.length } : prev));
        void loadSummary();
      } else {
        setRefreshTick(v => v + 1);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to remove blacklist phrase");
    } finally {
      setBusyKey(null);
    }
  };

  const syncConfigJson = useMemo(() => {
    if (!pairedCred) return "";
    return JSON.stringify(
      {
        enabled: true,
        apiBase: window.location.origin,
        agentId: pairedCred.agent_id,
        token: pairedCred.token,
        routePrefix: pairedCred.route_prefix || "/api/v1/amazon-spy/agents",
      },
      null,
      2,
    );
  }, [pairedCred]);

  const isListingTab = tab === "eligible" || tab === "picked" || tab === "later";
  const allOnPageSelected = listings.length > 0 && listings.every(item => selectedKeys.includes(item.listingKey));
  const totalPages = Math.max(1, Math.ceil((tab === "keywords" ? keywordsTotal : listingsTotal) / (tab === "keywords" ? 100 : 50)));

  return (
    <main className="amazon-spy-page" data-testid="amazon-spy-page">
      <WorkspacePageHeader
        route="etsy-spy"
        title="Amazon Spy"
        actions={
          <div className="amz-header-actions">
            <span className={`amz-connection-pill is-${summary?.source_status || "unpaired"}`}>
              {statusLabel(summary?.source_status)}
            </span>
            {canManage && (
              <button type="button" className="amz-btn" onClick={() => void openPairModal()}>
                Pair Windows Scout
              </button>
            )}
            <button
              type="button"
              className="amz-btn"
              onClick={() => setRefreshTick(v => v + 1)}
              aria-label="Refresh Amazon Spy data"
            >
              ↻ Refresh
            </button>
          </div>
        }
      />

      <div className="amz-freshness-bar" role="status" aria-live="polite">
        <span>
          Active Scouts: <strong>{summary?.active_agents ?? 0}</strong>
        </span>
        <span>
          Last Heartbeat: <strong>{formatRelativeMoment(summary?.last_seen_at)}</strong>
        </span>
        <span>
          Last Sync: <strong>{formatRelativeMoment(summary?.last_synced_at)}</strong>
        </span>
        <span>
          AI Redesign Policy: <strong>Picked-only (unpicked Eligible listings never auto-run)</strong>
        </span>
      </div>

      <section className="amz-kpi-grid" aria-label="Amazon Spy summary metrics">
        <button
          type="button"
          className={`amz-kpi-card ${tab === "eligible" && fulfillment === "all" ? "is-active" : ""}`}
          onClick={() => {
            setTab("eligible");
            setFulfillment("all");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">Eligible listings</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.eligible ?? 0)}</strong>
        </button>

        <button
          type="button"
          className={`amz-kpi-card ${tab === "eligible" && fulfillment === "MERCH_ON_DEMAND" ? "is-active" : ""}`}
          onClick={() => {
            setTab("eligible");
            setFulfillment("MERCH_ON_DEMAND");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">Merch on Demand</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.merch_count ?? 0)}</strong>
        </button>

        <button
          type="button"
          className={`amz-kpi-card ${tab === "eligible" && fulfillment === "3P_ALL" ? "is-active" : ""}`}
          onClick={() => {
            setTab("eligible");
            setFulfillment("3P_ALL");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">3P POD (FBA / FBM)</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.pod_3p_count ?? 0)}</strong>
        </button>

        <button
          type="button"
          className={`amz-kpi-card ${tab === "picked" ? "is-active" : ""}`}
          onClick={() => {
            setTab("picked");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">Picked (AI Redesign)</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.picked ?? 0)}</strong>
        </button>

        <button
          type="button"
          className={`amz-kpi-card ${tab === "later" ? "is-active" : ""}`}
          onClick={() => {
            setTab("later");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">Later (Seasonal Vault)</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.later ?? 0)}</strong>
        </button>

        <button
          type="button"
          className={`amz-kpi-card ${tab === "keywords" ? "is-active" : ""}`}
          onClick={() => {
            setTab("keywords");
            setPage(1);
          }}
        >
          <span className="amz-kpi-label">Tracked Keywords</span>
          <strong className="amz-kpi-value">{formatNumber(summary?.keywords ?? 0)}</strong>
        </button>
      </section>

      <div className="amz-tabs-wrap">
        <div className="amz-tabs" role="tablist" aria-label="Amazon Spy sections">
          {([
            ["eligible", "Eligible listings", summary?.eligible ?? 0],
            ["picked", "Picked", summary?.picked ?? 0],
            ["later", "Later", summary?.later ?? 0],
            ["blacklist", "Blacklist", summary?.blacklist ?? 0],
            ["keywords", "Keywords", summary?.keywords ?? 0],
          ] as const).map(([id, label, count]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              className={`amz-tab-btn ${tab === id ? "is-active" : ""}`}
              onClick={() => {
                setTab(id);
                setPage(1);
                setSelectedKeys([]);
              }}
            >
              <span>{label}</span>
              <span className="amz-tab-badge">{formatNumber(count)}</span>
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="amz-banner is-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="amz-banner is-info" role="status">
          {notice}
        </div>
      )}

      {(isListingTab || tab === "keywords") && (
        <div className="amz-filter-bar">
          <input
            type="search"
            className="amz-search-input"
            aria-label="Search Amazon listings or keywords"
            placeholder={
              tab === "keywords"
                ? "Search tracked Amazon keywords…"
                : "Search Parent ASIN, design phrase, title, brand, keyword…"
            }
            value={queryInput}
            onChange={e => setQueryInput(e.target.value)}
          />

          <select
            className="amz-select"
            aria-label="Filter by occasion"
            value={occasion}
            onChange={e => {
              setOccasion(e.target.value);
              setPage(1);
            }}
          >
            <option value="all">All occasions</option>
            <option value="evergreen">Evergreen</option>
            {(summary?.occasions ?? [])
              .filter(o => o.key !== "evergreen")
              .map(o => (
                <option key={o.key} value={o.key}>
                  {formatOccasion(o.key)} ({o.count})
                </option>
              ))}
          </select>

          {isListingTab && (
            <>
              <select
                className="amz-select"
                aria-label="Filter by fulfillment"
                value={fulfillment}
                onChange={e => {
                  setFulfillment(e.target.value);
                  setPage(1);
                }}
              >
                <option value="all">All fulfillment</option>
                <option value="MERCH_ON_DEMAND">Merch on Demand</option>
                <option value="3P_ALL">All 3P POD (FBA + FBM)</option>
                <option value="FBA_3P">FBA 3P POD</option>
                <option value="FBM_POD">FBM POD</option>
              </select>

              <select
                className="amz-select"
                aria-label="Sort Amazon listings"
                value={sort}
                onChange={e => {
                  const next = e.target.value;
                  setSort(next);
                  setDirection(next === "bsrClothing" || next === "daysOnMarket" ? "asc" : "desc");
                  setPage(1);
                }}
              >
                {tab === "picked" && <option value="pickedAt">Sort: Recently Picked</option>}
                <option value="demandScore">Sort: Demand Score</option>
                <option value="boughtPastMonth">Sort: Bought / month</option>
                <option value="bsrClothing">Sort: Best BSR #Clothing</option>
                <option value="daysOnMarket">Sort: Newest (Days on Market)</option>
                <option value="observedAt">Sort: Recently Observed</option>
                <option value="priceUsd">Sort: Price (USD)</option>
              </select>
            </>
          )}

          {(queryInput || occasion !== "all" || fulfillment !== "all") && (
            <button
              type="button"
              className="amz-btn"
              onClick={() => {
                setQueryInput("");
                setQuery("");
                setOccasion("all");
                setFulfillment("all");
                setPage(1);
              }}
            >
              Reset filters
            </button>
          )}
        </div>
      )}

      {isListingTab && (summary?.occasions?.length ?? 0) > 0 && (
        <div className="amz-occasion-pills" aria-label="Quick occasion filters">
          <button
            type="button"
            className={`amz-occasion-pill ${occasion === "all" ? "is-active" : ""}`}
            onClick={() => {
              setOccasion("all");
              setPage(1);
            }}
          >
            All ({summary?.eligible ?? 0})
          </button>
          {(summary?.occasions ?? []).map(o => (
            <button
              key={o.key}
              type="button"
              className={`amz-occasion-pill ${occasion === o.key ? "is-active" : ""}`}
              onClick={() => {
                setOccasion(o.key);
                setPage(1);
              }}
            >
              {formatOccasion(o.key)} ({o.count})
            </button>
          ))}
        </div>
      )}

      {isListingTab && canManage && listings.length > 0 && (
        <div className="amz-bulk-bar">
          <label style={{ display: "inline-flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={allOnPageSelected}
              onChange={e =>
                setSelectedKeys(e.target.checked ? listings.map(item => item.listingKey) : [])
              }
            />
            <span>
              {selectedKeys.length > 0
                ? `${selectedKeys.length} Parent ASIN(s) selected`
                : `Select page (${listings.length} items)`}
            </span>
          </label>
          {selectedKeys.length > 0 && (
            <div className="amz-bulk-actions">
              {tab !== "picked" ? (
                <button
                  type="button"
                  className="amz-btn is-primary"
                  disabled={busyKey !== null}
                  onClick={() => void handleBulkPick(true)}
                >
                  Pick {selectedKeys.length} & Queue AI Redesign
                </button>
              ) : (
                <button
                  type="button"
                  className="amz-btn is-danger"
                  disabled={busyKey !== null}
                  onClick={() => void handleBulkPick(false)}
                >
                  Unpick {selectedKeys.length}
                </button>
              )}
              <button type="button" className="amz-btn" onClick={() => setSelectedKeys([])}>
                Clear selection
              </button>
            </div>
          )}
        </div>
      )}

      {isListingTab && (
        <section className="amz-list-container" aria-label={`${tab} Amazon listings`}>
          {loading ? (
            <div className="amz-empty-state" role="status">
              <strong>Loading Amazon Spy listings…</strong>
              <span>Fetching verified Parent-ASIN velocity and fulfillment signals.</span>
            </div>
          ) : listings.length === 0 ? (
            <div className="amz-empty-state">
              <strong>
                {tab === "picked"
                  ? "No Picked Amazon listings yet"
                  : tab === "later"
                    ? "No seasonal listings in Later vault"
                    : "No Eligible Amazon listings match your current filters"}
              </strong>
              <span>
                {summary?.source_status === "unpaired"
                  ? "Pair your Windows Amazon Scout machine to replicate Eligible listings automatically."
                  : "Click Pick on any Eligible listing when you want CAM Image Extension to extract its design and build a 10-image C1717 pack."}
              </span>
            </div>
          ) : (
            listings.map(item => {
              const fulfill = formatFulfillment(item.fulfillmentClass);
              const selected = selectedKeys.includes(item.listingKey);
              const redesign = redesignStateLabel(item);
              const thumb = item.thumbnailUrl || item.fullImageUrl;
              const hiRes = item.fullImageUrl || item.thumbnailUrl;

              return (
                <article
                  key={item.listingKey}
                  className={`amz-listing-card ${tab === "picked" ? "is-picked-view" : ""} ${selected ? "is-selected" : ""}`}
                >
                  <div className="amz-check-cell">
                    <input
                      type="checkbox"
                      aria-label={`Select ${item.listingKey}`}
                      checked={selected}
                      onChange={e =>
                        setSelectedKeys(prev =>
                          e.target.checked
                            ? [...prev, item.listingKey]
                            : prev.filter(k => k !== item.listingKey),
                        )
                      }
                    />
                  </div>

                  <button
                    type="button"
                    className="amz-thumb-btn"
                    aria-label={`Preview product photo for ${item.listingKey}`}
                    onClick={() =>
                      hiRes &&
                      setPreviewModal({
                        title: `${item.listingKey} · ${item.pageTitle}`,
                        imageUrl: hiRes,
                        externalUrl: item.url,
                      })
                    }
                  >
                    {thumb ? (
                      <img src={thumb} alt={item.pageTitle} loading="lazy" referrerPolicy="no-referrer" />
                    ) : (
                      <span className="amz-thumb-placeholder">No CDN photo</span>
                    )}
                  </button>

                  <div className="amz-main-col">
                    <div className="amz-title-row">
                      <a
                        className="amz-title-link"
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {item.pageTitle}
                      </a>
                    </div>

                    {item.designPhrase && (
                      <div className="amz-design-phrase" title="Extracted printable quote / design concept">
                        “{item.designPhrase}”
                      </div>
                    )}

                    <div className="amz-meta-chips">
                      <a
                        className="amz-chip"
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        title="Open on Amazon US"
                      >
                        <AmazonCompactIcon />
                        <strong>{item.listingKey}</strong>
                      </a>
                      <span className="amz-chip">{item.apparelType}</span>
                      {item.brandName && <span className="amz-chip">Brand: {item.brandName}</span>}
                      <span className="amz-chip">Seed: {item.keyword}</span>
                      {item.variationCount > 1 && (
                        <span className="amz-chip">{item.variationCount} variations</span>
                      )}
                    </div>

                    {item.keywordSms.length > 0 && (
                      <div className="amz-sms-tags" aria-label="Amazon autocomplete keywords">
                        {item.keywordSms.slice(0, 4).map(kw => (
                          <span key={kw} className="amz-sms-tag">
                            {kw}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>

                  {tab === "picked" ? (
                    <div className="amz-redesign-col" aria-label="Picked AI Redesign progress">
                      <div className="amz-redesign-head">
                        <span className={`amz-redesign-state ${redesign.ready ? "is-ready" : ""}`}>
                          {redesign.text}
                        </span>
                        {item.redesignListingKey && (
                          <small style={{ color: "#68778d", fontSize: 10.5 }}>
                            Key #{item.redesignListingKey.slice(-6)}
                          </small>
                        )}
                      </div>

                      <div className="amz-redesign-thumbs">
                        {(item.designs ?? []).map((d, idx) => {
                          const dThumb = d.thumbnail_url || d.download_url || d.original_url;
                          const dFull = d.original_url || d.download_url || d.thumbnail_url;
                          if (!dThumb) return null;
                          return (
                            <button
                              key={`design-${idx}`}
                              type="button"
                              className="amz-mini-thumb is-design"
                              title={`Separated Design PNG (${d.position || "front"})`}
                              onClick={() =>
                                dFull &&
                                setPreviewModal({
                                  title: `Separated Design PNG · ${item.listingKey}`,
                                  imageUrl: dFull,
                                  externalUrl: dFull,
                                })
                              }
                            >
                              <img src={dThumb} alt="Separated Design PNG" loading="lazy" />
                              <span className="amz-mini-slot">PNG</span>
                            </button>
                          );
                        })}

                        {(item.listingImageSlots ?? []).slice(0, 10).map(slot => (
                          <button
                            key={`${slot.packId}-${slot.slot}`}
                            type="button"
                            className="amz-mini-thumb"
                            title={`${slot.garmentCode} · Slot ${String(slot.slot).padStart(2, "0")}`}
                            onClick={() =>
                              setPreviewModal({
                                title: `${slot.garmentCode} Redesign Slot ${String(slot.slot).padStart(2, "0")} · ${item.listingKey}`,
                                imageUrl: slot.originalUrl,
                                externalUrl: slot.originalUrl,
                              })
                            }
                          >
                            <img src={slot.thumbnailUrl} alt={`Slot ${slot.slot}`} loading="lazy" />
                            <span className="amz-mini-slot">{String(slot.slot).padStart(2, "0")}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : (
                    <div className="amz-signals-col">
                      <span className={`amz-badge is-${fulfill.tone}`}>{fulfill.label}</span>
                      <span className="amz-badge is-occasion">{formatOccasion(item.occasionLane)}</span>
                      {item.eligibilityLabel && (
                        <span className="amz-gate-note">{item.eligibilityLabel}</span>
                      )}
                    </div>
                  )}

                  <div className="amz-metrics-col" aria-label="Amazon demand metrics">
                    <div className="amz-metric-item is-highlight">
                      <span>Bought / mo</span>
                      <strong>{formatBought(item.boughtPastMonth)}</strong>
                    </div>
                    <div className="amz-metric-item">
                      <span>BSR #Clothing</span>
                      <strong>{item.bsrClothing ? `#${formatNumber(item.bsrClothing)}` : "—"}</strong>
                    </div>
                    <div className="amz-metric-item">
                      <span>Days live</span>
                      <strong>{item.daysOnMarket !== null ? `${item.daysOnMarket}d` : "—"}</strong>
                    </div>
                    <div className="amz-metric-item">
                      <span>Price</span>
                      <strong>{item.priceUsd !== null ? `$${item.priceUsd.toFixed(2)}` : "—"}</strong>
                    </div>
                    <div className="amz-metric-item">
                      <span>Demand Score</span>
                      <strong>{item.demandScore}/100</strong>
                    </div>
                  </div>

                  <div className="amz-actions-col">
                    {canManage ? (
                      <>
                        {item.picked ? (
                          <button
                            type="button"
                            className="amz-btn is-picked"
                            disabled={busyKey !== null}
                            onClick={() => void handleTogglePick(item, false)}
                          >
                            ✓ Picked (Unpick)
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="amz-btn is-primary"
                            disabled={busyKey !== null}
                            onClick={() => void handleTogglePick(item, true)}
                          >
                            Pick & Redesign
                          </button>
                        )}

                        {!item.picked && (
                          <button
                            type="button"
                            className="amz-btn"
                            disabled={busyKey !== null}
                            onClick={() => void handleToggleLater(item, !item.later)}
                          >
                            {item.later ? "Move to Eligible" : "Save for Later"}
                          </button>
                        )}
                        {item.url && (
                          <a
                            className="amz-btn"
                            href={item.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            View on Amazon ↗
                          </a>
                        )}
                      </>
                    ) : (
                      <a
                        className="amz-btn"
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        View on Amazon ↗
                      </a>
                    )}
                  </div>
                </article>
              );
            })
          )}

          {listingsTotal > 50 && (
            <div className="amz-pager">
              <span>
                Page <strong>{page}</strong> of <strong>{totalPages}</strong> ({formatNumber(listingsTotal)} listings)
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="amz-btn"
                  disabled={page <= 1}
                  onClick={() => setPage(p => Math.max(1, p - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="amz-btn"
                  disabled={page >= totalPages}
                  onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {tab === "blacklist" && (
        <section className="amz-panel-card" aria-label="Amazon Spy Blacklist">
          {canManage && (
            <div className="amz-blacklist-form">
              <input
                type="text"
                className="amz-search-input"
                aria-label="New blacklist phrase"
                placeholder="Add brand or restricted phrase to hide from Eligible & sync to Windows Scout…"
                value={newPhrase}
                onChange={e => setNewPhrase(e.target.value)}
                onKeyDown={e => {
                  if (e.key === "Enter") void handleAddBlacklist();
                }}
              />
              <button
                type="button"
                className="amz-btn is-primary"
                disabled={!newPhrase.trim() || busyKey !== null}
                onClick={() => void handleAddBlacklist()}
              >
                Add phrase
              </button>
            </div>
          )}
          {blacklist.length === 0 ? (
            <div className="amz-empty-state">
              <strong>No blacklisted phrases yet</strong>
              <span>Phrases added here immediately filter CAM Cloud Eligible listings and sync back to Windows Scout.</span>
            </div>
          ) : (
            <div className="amz-blacklist-chips">
              {blacklist.map(item => (
                <span key={item.phrase} className="amz-blacklist-chip">
                  <span>{item.phrase}</span>
                  {canManage && (
                    <button
                      type="button"
                      aria-label={`Remove ${item.phrase}`}
                      onClick={() => void handleRemoveBlacklist(item.phrase)}
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </div>
          )}
        </section>
      )}

      {tab === "keywords" && (
        <section className="amz-panel-card" aria-label="Tracked Amazon Keywords">
          {keywords.length === 0 ? (
            <div className="amz-empty-state">
              <strong>No tracked Amazon keywords found</strong>
              <span>Keywords discovered by the Windows Amazon Spy tree & autocomplete engine appear here.</span>
            </div>
          ) : (
            <div className="amz-keywords-table-wrap">
              <table className="amz-keywords-table">
                <thead>
                  <tr>
                    <th>Keyword</th>
                    <th>Occasion</th>
                    <th>Source</th>
                    <th>Priority</th>
                    <th>Eligible ASINs</th>
                    <th>Top Bought/mo</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {keywords.map(kw => (
                    <tr key={kw.keyword}>
                      <td>
                        <strong>{kw.keyword}</strong>
                      </td>
                      <td>{formatOccasion(kw.occasionLane)}</td>
                      <td>{kw.sourceKind}</td>
                      <td>{kw.priority}</td>
                      <td>{formatNumber(kw.eligibleCount)}</td>
                      <td>{kw.topBoughtPastMonth > 0 ? `${formatNumber(kw.topBoughtPastMonth)}+/mo` : "—"}</td>
                      <td>{kw.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {previewModal && (
        <div
          className="amz-modal-backdrop"
          role="presentation"
          onMouseDown={e => {
            if (e.target === e.currentTarget) setPreviewModal(null);
          }}
        >
          <section className="amz-modal is-preview" role="dialog" aria-modal="true" aria-label={previewModal.title}>
            <header className="amz-modal-head">
              <h2>{previewModal.title}</h2>
              <div style={{ display: "flex", gap: 8 }}>
                {previewModal.externalUrl && (
                  <a
                    className="amz-btn"
                    href={previewModal.externalUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Open Original ↗
                  </a>
                )}
                <button type="button" className="amz-btn" onClick={() => setPreviewModal(null)}>
                  Close
                </button>
              </div>
            </header>
            <div className="amz-preview-stage">
              <img src={previewModal.imageUrl} alt={previewModal.title} referrerPolicy="no-referrer" />
            </div>
          </section>
        </div>
      )}

      {pairOpen && (
        <div
          className="amz-modal-backdrop"
          role="presentation"
          onMouseDown={e => {
            if (e.target === e.currentTarget) setPairOpen(false);
          }}
        >
          <section className="amz-modal" role="dialog" aria-modal="true" aria-label="Pair Windows Amazon Scout">
            <header className="amz-modal-head">
              <h2>Pair Windows Amazon Scout</h2>
              <button type="button" className="amz-btn" onClick={() => setPairOpen(false)}>
                Close
              </button>
            </header>
            <p style={{ margin: "0 0 12px", color: "#5e6d82", fontSize: 12.5, lineHeight: 1.5 }}>
              Issue a dedicated outbound-only sync token for <code>data/cam-sync-config.json</code> on your Windows
              Amazon Spy Scout machine. The raw token is shown once and stored as SHA-256 on CAM Cloud.
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <input
                type="text"
                className="amz-search-input"
                aria-label="Windows Scout label"
                value={agentName}
                onChange={e => setAgentName(e.target.value)}
              />
              <button
                type="button"
                className="amz-btn is-primary"
                disabled={!agentName.trim() || busyKey !== null}
                onClick={() => void handleCreateAgent()}
              >
                Issue Pairing Token
              </button>
            </div>

            {pairedCred && (
              <div style={{ marginTop: 14 }}>
                <strong style={{ fontSize: 12, color: "#187743" }}>
                  Save to <code>data/cam-sync-config.json</code> on Windows Scout (shown once):
                </strong>
                <pre className="amz-code-block">{syncConfigJson}</pre>
                <button
                  type="button"
                  className="amz-btn"
                  onClick={() => {
                    void navigator.clipboard?.writeText(syncConfigJson).then(() => setCopiedConfig(true));
                  }}
                >
                  {copiedConfig ? "✓ Copied JSON" : "Copy cam-sync-config.json"}
                </button>
              </div>
            )}

            <div className="amz-agents-list">
              {agents.map(ag => (
                <div key={ag.id} className="amz-agent-row">
                  <div>
                    <strong>{ag.name}</strong>{" "}
                    <small style={{ color: ag.active ? "#187743" : "#a1342f" }}>
                      ({ag.active ? "Active" : "Revoked"})
                    </small>
                    <div style={{ fontSize: 11, color: "#68778c" }}>
                      Seen: {formatRelativeMoment(ag.lastSeenAt)} · Inventory: {ag.lastInventoryCount} ASINs
                    </div>
                  </div>
                  {ag.active && (
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="amz-btn"
                        disabled={busyKey !== null}
                        onClick={() => void handleRotateAgent(ag.id)}
                      >
                        Rotate
                      </button>
                      <button
                        type="button"
                        className="amz-btn is-danger"
                        disabled={busyKey !== null}
                        onClick={() => void handleRevokeAgent(ag.id)}
                      >
                        Revoke
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </section>
        </div>
      )}
    </main>
  );
}
