import { isPreviewableAsset } from "./utils/fileType";
import { useEffect, useRef, useState, type CSSProperties, type DragEvent, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { ActionMessageToast } from "./components/ActionToast";
import { ASSET_DRAG_OUT_MIME, AssetGrid, AssetGridSkeleton } from "./components/AssetGrid";
import { FolderReviewLinkActions, reviewShareIdForFolder } from "./components/FolderReviewLinkActions";
import { VideoSearchResults } from "./components/VideoSearchResults";
import { VideoSearchPlayer } from "./components/VideoSearchPlayer";
import type { VideoSearchItem } from "./hooks/useVideoSearch";
import { useVideoSearch } from "./hooks/useVideoSearch";
import { useVisualSearch } from "./hooks/useVisualSearch";
import { useRecentVisualSearches } from "./hooks/useRecentVisualSearches";
import { AssetContextMenu, ExplorerPaneContextMenu, type AssetContextMenuPosition } from "./components/AssetContextMenu";
import { PublicReviewManagementDialog } from "./public-review-management/PublicReviewManagementDialog";
import { activeShareFolderIds, ManagementApiError, managementApi, resolveShareLinkForCopy } from "./public-review-management/api";
import { AssetDetailsPanel } from "./components/AssetDetailsPanel";
import { SquareImageGenerationDialog } from "./components/SquareImageGenerationDialog";
import { SearchCategoryFilter, SearchControls } from "./components/SearchControls";
import { VisualSearchPanel } from "./components/VisualSearchPanel";
import { VisualSearchIcon } from "./components/VisualSearchIcon";
import { DriveEmpty } from "./components/DriveEmpty";
import { EmptyAssets } from "./components/EmptyAssets";
import { AmazonLogo, amazonAsin, EtsyLogo, etsyListingId, GridViewIcon, ListViewIcon, SidebarIcon, sourceFolderBrand } from "./components/Icons";
import { MediaViewer } from "./components/MediaViewer";
import { FolderNoteDrawer } from "./components/FolderNoteDrawer";
import { Sidebar } from "./components/Sidebar";
import { formatUploadEta, useDriveExplorer } from "./hooks/useDriveExplorer";
import { useResizableSidebar } from "./hooks/useResizableSidebar";
import { assetPreviewUrl, explorerAssetUrl } from "./utils/mediaUrls";
import { folderNotePreview, productFolderKind } from "./utils/folderNotes";
import { addSearchHistory, loadSearchHistory, saveSearchHistory } from "./utils/searchHistory";
import {
  buildExplorerMoveDragPayload,
  explorerMoveTargetAllowed,
  type ExplorerMoveDragPayload,
} from "./utils/explorerMove";
import type { Asset, SearchSuggestion } from "./types";

export function toggleVisualSearchOpen(currentOpen: boolean, clear: () => void): boolean {
  if (currentOpen) clear();
  return !currentOpen;
}

type FileDragTransfer = Pick<DataTransfer, "types" | "items">;

export function dragContainsFiles(dataTransfer: Pick<DataTransfer, "types">): boolean {
  return Array.from(dataTransfer.types).includes("Files");
}

export function isExternalFileDrag(dataTransfer: FileDragTransfer, desktop = false): boolean {
  const types = Array.from(dataTransfer.types);
  if (!types.includes("Files") || types.includes(ASSET_DRAG_OUT_MIME)) return false;
  const items = Array.from(dataTransfer.items || []);
  const hasFile = items.length === 0 || items.some(item => item.kind === "file");
  if (!hasFile) return false;
  // Electron/Windows can attach URI/HTML flavors to a genuine Explorer file
  // drag. The desktop shell has a dedicated internal-drag MIME marker, so once
  // that marker is excluded it is safe to accept the OS-backed File payload.
  if (desktop) return true;
  return !types.includes("text/html") && !types.includes("text/uri-list");
}

type DesktopIngestionJob = {
  id: string; status: string; discovered: number; supported: number; duplicates: number;
  completed: number; failed: number; skipped: number; uploading: number;
  items: Array<{ id: string; filename: string; relativePath: string; size: number; status: string; bytesUploaded: number; errorCode?: string }>;
};

type ExplorerClipboard = {
  items: Asset[];
  operation: "copy" | "cut";
};

type AssetContextState = {
  item: Asset;
  position: AssetContextMenuPosition;
};

type ShortcutNotice = {
  tone: "copy" | "cut" | "success" | "error";
  message: string;
};

export function accountAvatarLabel(name: string | undefined, provider: string): string {
  const initials = name?.trim().slice(0, 2).toUpperCase();
  return initials || (provider === "sharepoint" ? "S" : "G");
}

export function explorerSourceBootstrapPending(
  applicationAuthenticated: boolean | null,
  providerAuth: { authenticated: boolean; checking: boolean },
): boolean {
  return applicationAuthenticated === true && providerAuth.checking;
}

function AccountAvatar({
  picture,
  name,
  provider,
}: {
  picture: string | undefined;
  name: string | undefined;
  provider: string;
}) {
  const [failed, setFailed] = useState(false);

  useEffect(() => setFailed(false), [picture]);

  if (picture && !failed) {
    return <img
      className="avatar"
      src={picture}
      alt=""
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
    />;
  }

  return <div className="avatar" role="img" aria-label="User avatar">
    {accountAvatarLabel(name, provider)}
  </div>;
}

function AccountMenu({
  picture,
  name,
  email,
  provider,
  onLogout,
}: {
  picture: string | undefined;
  name: string | undefined;
  email: string | undefined;
  provider: string;
  onLogout: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    };
    const closeEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", closeOutside);
    window.addEventListener("keydown", closeEscape);
    return () => {
      window.removeEventListener("mousedown", closeOutside);
      window.removeEventListener("keydown", closeEscape);
    };
  }, [open]);

  return <div className="account-menu" ref={rootRef}>
    <button
      type="button"
      className="account-avatar-trigger"
      aria-label="Account menu"
      aria-haspopup="menu"
      aria-expanded={open}
      onClick={() => setOpen(value => !value)}
    >
      <AccountAvatar picture={picture} name={name} provider={provider} />
    </button>
    {open && <div className="account-dropdown" role="menu">
      <div className="account-dropdown-profile">
        <AccountAvatar picture={picture} name={name} provider={provider} />
        <span>
          {name && <strong>{name}</strong>}
          {email && <small>{email}</small>}
        </span>
      </div>
      <button
        type="button"
        role="menuitem"
        className="account-signout"
        onClick={() => {
          setOpen(false);
          window.location.assign("/settings/mcp");
        }}
      >MCP Connection &amp; Keys</button>
      <button
        type="button"
        role="menuitem"
        className="account-signout"
        onClick={() => {
          setOpen(false);
          void onLogout();
        }}
      >Sign out</button>
    </div>}
  </div>;
}

function LoadMoreSentinel({
  enabled,
  loading,
  onLoadMore,
  root,
  resetKey,
  loadingLabel = "Loading more results…",
  readyLabel = "Scroll to load more",
}: {
  enabled: boolean;
  loading: boolean;
  onLoadMore: () => void;
  root: Element | null;
  resetKey?: string;
  loadingLabel?: string;
  readyLabel?: string;
}) {
  const sentinelRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const node = sentinelRef.current;
    if (!node || !enabled || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) onLoadMore();
    }, { root, rootMargin: "480px 0px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, [enabled, onLoadMore, root, resetKey]);

  if (!enabled && !loading) return null;
  return <div
    ref={sentinelRef}
    className="search-load-more"
    aria-live="polite"
    aria-busy={loading}
  >{loading ? loadingLabel : readyLabel}</div>;
}

export function isEligibleAnalysisItem(item: Asset): boolean {
  return item.kind === "image" && Boolean(item.internal_asset_id?.trim());
}

export function getAnalysisSelectionState(selected: ReadonlySet<string>, visibleItems: Asset[]) {
  const selectedItems = visibleItems.filter(item => selected.has(item.id));
  const stale = selectedItems.length !== selected.size;
  const complete = selected.size > 0 && !stale && selectedItems.every(isEligibleAnalysisItem);
  const assetIds = complete ? selectedItems.map(item => item.internal_asset_id!) : [];
  const tooltip = selected.size === 0
    ? "Select imported image files to analyze."
    : stale
      ? "Selection changed. Reselect the visible images."
      : selectedItems.some(item => item.kind !== "image")
        ? "Only imported image files can be analyzed."
        : selectedItems.some(item => !item.internal_asset_id?.trim())
          ? "Selected images are still being imported. Refresh the folder and try again."
          : "Analyze selected assets.";
  return { selectedItems, assetIds, complete, tooltip };
}

export function formatSearchDuration(durationMs: number | null): string | null {
  if (!Number.isFinite(durationMs) || durationMs === null || durationMs < 0) return null;
  return durationMs < 1_000 ? durationMs + " ms" : (durationMs / 1_000).toFixed(2) + " s";
}

export function getSearchSuggestionKeyAction(
  key: string,
  suggestionCount: number,
  suggestionIndex: number,
): "clear" | "next" | "previous" | "select" | "submit" | null {
  if (key === "Escape") return "clear";
  if (key === "ArrowDown" && suggestionCount > 0) return "next";
  if (key === "ArrowUp" && suggestionCount > 0) return "previous";
  if (key === "Enter") {
    return suggestionIndex >= 0 && suggestionIndex < suggestionCount ? "select" : "submit";
  }
  return null;
}

export const SEARCH_SUGGESTION_DISPLAY_MAX_LENGTH = 160;

/** Trust backend relevance while enforcing only display-safety constraints. */
export function curateSearchSuggestions(query: string, values: SearchSuggestion[]): SearchSuggestion[] {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  const seen = new Set<string>();
  const result: SearchSuggestion[] = [];
  for (const value of values) {
    const text = value.text.trim().slice(0, SEARCH_SUGGESTION_DISPLAY_MAX_LENGTH);
    const key = text.toLocaleLowerCase();
    if (!text || key === normalizedQuery || seen.has(key)) continue;
    seen.add(key);
    const prefix = value.prefix.trim();
    const completion = value.completion.trimEnd();
    result.push({
      ...value,
      text,
      prefix: prefix && text.toLocaleLowerCase().startsWith(prefix.toLocaleLowerCase()) ? prefix : text,
      completion: prefix && text.toLocaleLowerCase().startsWith(prefix.toLocaleLowerCase()) ? completion : "",
    });
    if (result.length === 10) break;
  }
  return result;
}

export function canCreateFolderForExplorer(
  provider: string,
  authenticated: boolean,
  pureViewer: boolean | null,
  pathLength: number,
): boolean {
  return provider === "google-drive"
    && authenticated
    && (pureViewer !== true || pathLength > 0);
}

export function reviewFolderTarget(
  item: Asset | undefined,
  activeExternalSourceId: string | null | undefined,
): Asset | null {
  if (!item || item.kind !== "folder") return null;
  const externalSourceId = item.external_source_id || activeExternalSourceId;
  return externalSourceId ? { ...item, external_source_id: externalSourceId } : null;
}

export default function App() {
  useEffect(() => {
    return window.camDesktop?.onAuthComplete(() => window.location.reload());
  }, []);

  const [imageResultsExpanded, setImageResultsExpanded] = useState(true);
  const [videoResultsExpanded, setVideoResultsExpanded] = useState(true);
  const [assetViewMode, setAssetViewMode] = useState<"grid" | "list">("grid");
  const explorer = useDriveExplorer(true);
  const canManageReviewLinks = explorer.applicationPermissions.includes("public_review.manage");
  const canCreateFolder = canCreateFolderForExplorer(
    explorer.provider,
    explorer.applicationAuthenticated === true,
    explorer.pureViewer,
    explorer.path.length,
  );
  const canSearchAllResources = explorer.pureViewer === null
    ? null
    : explorer.applicationPermissions.includes("search.read");
  const visualSearch = useVisualSearch(explorer.provider, explorer.activeExternalSourceId, explorer.currentFolderId, canSearchAllResources);
  const [visualSearchOpen, setVisualSearchOpen] = useState(false);
  const recentVisualSearches = useRecentVisualSearches(explorer.applicationAuthenticated ? explorer.applicationUser?.id : null);
  useEffect(() => {
    if (!visualSearch.scope || !explorer.applicationUser?.id) return;
    if (visualSearch.reference?.kind === "asset") recentVisualSearches.rememberAsset(visualSearch.reference.asset);
    if (visualSearch.reference?.kind === "upload" && visualSearch.reference.prepared) recentVisualSearches.rememberUpload(visualSearch.reference.file);
  }, [visualSearch.scope, visualSearch.reference, explorer.applicationUser?.id, recentVisualSearches.rememberAsset, recentVisualSearches.rememberUpload]);
  const videoSearch = useVideoSearch({
    authenticated: explorer.applicationAuthenticated === true,
    enabled: true,
    query: explorer.query,
    provider: explorer.provider,
    externalSourceId: null,
    designTypes: explorer.searchV3.selectedFacets.__design_type || [],
  });
  const hasSearchQuery = explorer.query.trim().length > 0;
  const searchBusy = hasSearchQuery && (explorer.searching || videoSearch.loading);
  const hasImageSearchResults = explorer.searchV3.total > 0 || explorer.visibleItems.length > 0;
  const hasVideoSearchResults = videoSearch.total > 0 || videoSearch.items.length > 0;
  const showImageSearchSection = hasSearchQuery
    && (explorer.searching || hasImageSearchResults || Boolean(explorer.searchError));
  const showVideoSearchSection = hasSearchQuery
    && (videoSearch.loading || hasVideoSearchResults || Boolean(videoSearch.error));
  const showMixedSearchEmpty = hasSearchQuery
    && !searchBusy
    && !showImageSearchSection
    && !showVideoSearchSection;
  const sidebar = useResizableSidebar();
  const [previewItem, setPreviewItem] = useState<Asset | null>(null);
  const [playbackItem, setPlaybackItem] = useState<VideoSearchItem | null>(null);
  const initialDetailsAssetId = new URLSearchParams(window.location.search).get("asset");
  const [detailsAssetId, setDetailsAssetId] = useState<string | null>(initialDetailsAssetId);
  const [detailsItem, setDetailsItem] = useState<Asset | null>(null);
  const [detailsVideoAnalysis, setDetailsVideoAnalysis] = useState<VideoSearchItem | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(() => Boolean(initialDetailsAssetId || new URLSearchParams(window.location.search).get("details")));
  const [suggestionIndex, setSuggestionIndex] = useState(-1);
  const [suggestionsDismissed, setSuggestionsDismissed] = useState(false);
  const [searchHistory, setSearchHistory] = useState<string[]>(() => loadSearchHistory());
  const [searchHistoryOpen, setSearchHistoryOpen] = useState(false);
  const [confirm, setConfirm] = useState<{ message: string; run: () => void } | null>(null);
  const [clipboard, setClipboard] = useState<ExplorerClipboard | null>(null);
  const [assetContextMenu, setAssetContextMenu] = useState<AssetContextState | null>(null);
  const [paneContextMenu, setPaneContextMenu] = useState<AssetContextMenuPosition | null>(null);
  const [reviewFolder, setReviewFolder] = useState<Asset | null>(null);
  const [reviewLinkShareIds, setReviewLinkShareIds] = useState<Map<string, string>>(() => new Map());
  const [generationItem, setGenerationItem] = useState<Asset | null>(null);
  const [shortcutNotice, setShortcutNotice] = useState<ShortcutNotice | null>(null);
  const [movingExplorerItems, setMovingExplorerItems] = useState(false);
  const moveInFlightRef = useRef(false);
  const [isDraggingFiles, setIsDraggingFiles] = useState(false);
  const [desktopIngestion, setDesktopIngestion] = useState<DesktopIngestionJob | null>(null);
  const [folderNoteOpen, setFolderNoteOpen] = useState(false);
  const [folderNoteSummary, setFolderNoteSummary] = useState("");
  const [folderNoteAvailable, setFolderNoteAvailable] = useState(false);
  useEffect(() => window.camDesktop?.ingestion.onProgress(setDesktopIngestion), []);
  const refreshedDesktopJobRef = useRef<string | null>(null);
  useEffect(() => {
    if (!desktopIngestion || desktopIngestion.status !== "completed") return;
    if (refreshedDesktopJobRef.current === desktopIngestion.id) return;
    refreshedDesktopJobRef.current = desktopIngestion.id;
    void explorer.refreshCurrentFolder();
  }, [desktopIngestion?.id, desktopIngestion?.status]);

  function reportReviewLinkLoadFailure(error: unknown) {
    const diagnostic = error instanceof ManagementApiError
      ? { status: error.status, code: error.code }
      : { status: undefined, code: undefined };
    console.warn("Unable to load Public Review share mappings", diagnostic);
    setShortcutNotice({
      tone: "error",
      message: "Không thể tải trạng thái đường dẫn chia sẻ. Hãy thử tải lại trang.",
    });
  }

  useEffect(() => {
    if (!canManageReviewLinks) {
      setReviewLinkShareIds(new Map());
      return;
    }
    let alive = true;
    managementApi.list().then(value => {
      if (alive) setReviewLinkShareIds(activeShareFolderIds(value.items));
    }).catch(error => {
      if (alive) reportReviewLinkLoadFailure(error);
    });
    return () => { alive = false; };
  }, [canManageReviewLinks]);

  const dragDepthRef = useRef(0);
  const searchBoxRef = useRef<HTMLDivElement | null>(null);
  const resultContainerRef = useRef<HTMLElement | null>(null);
  const autoAppendAttemptsRef = useRef(0);
  const autoAppendKeyRef = useRef("");
  useEffect(() => {
    if (!window.camDesktop?.isDesktop) return;
    const preventNativeFileNavigation = (event: globalThis.DragEvent) => {
      const transfer = event.dataTransfer;
      if (!transfer || !isExternalFileDrag(transfer, true)) return;
      event.preventDefault();
    };
    window.addEventListener("dragover", preventNativeFileNavigation, true);
    window.addEventListener("drop", preventNativeFileNavigation, true);
    return () => {
      window.removeEventListener("dragover", preventNativeFileNavigation, true);
      window.removeEventListener("drop", preventNativeFileNavigation, true);
    };
  }, []);
  const suggestions = curateSearchSuggestions(explorer.query, explorer.searchV3.suggestions);
  const showSuggestions = !suggestionsDismissed
    && explorer.searchV3.active
    && explorer.query.trim().length >= 2
    && (explorer.searchV3.suggestionsLoading || suggestions.length > 0 || Boolean(explorer.searchV3.suggestionsError));
  const showSearchHistory = searchHistoryOpen && !showSuggestions && !explorer.query.trim() && searchHistory.length > 0;
  const currentFolder = explorer.path.at(-1);
  const currentReviewFolder = canManageReviewLinks
    ? reviewFolderTarget(currentFolder, explorer.activeExternalSourceId)
    : null;
  const currentFolderReviewShareId = canManageReviewLinks
    ? reviewShareIdForFolder(
        currentFolder,
        explorer.activeExternalSourceId,
        reviewLinkShareIds,
      )
    : null;
  useEffect(() => {
    const folder = explorer.path.at(-1);
    if (!folder || folder.id === "root") { setFolderNoteSummary(""); setFolderNoteAvailable(false); return; }
    const controller = new AbortController();
    const params = new URLSearchParams({ provider: explorer.provider });
    if (explorer.activeExternalSourceId) params.set("external_source_id", explorer.activeExternalSourceId);
    fetch("/api/explorer/folders/" + encodeURIComponent(folder.id) + "/note?" + params.toString(), { signal: controller.signal })
      .then(response => response.ok ? response.json() : null)
      .then(value => {
        setFolderNoteAvailable(Boolean(value?.note_owner_folder_id));
        setFolderNoteSummary(value?.content_markdown ? folderNotePreview(value.content_markdown) : "");
      })
      .catch(() => { if (!controller.signal.aborted) { setFolderNoteSummary(""); setFolderNoteAvailable(false); } });
    return () => controller.abort();
  }, [explorer.path, explorer.provider, explorer.activeExternalSourceId]);

  useEffect(() => {
    if (!confirm) return;
    const closeOnEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setConfirm(null);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [confirm]);
  useEffect(() => {
    if (!showSuggestions && !showSearchHistory) return;
    const closeOnOutsidePointer = (event: PointerEvent) => {
      if (!searchBoxRef.current?.contains(event.target as Node)) {
        setSuggestionIndex(-1);
        setSuggestionsDismissed(true);
        setSearchHistoryOpen(false);
      }
    };
    document.addEventListener("pointerdown", closeOnOutsidePointer);
    return () => document.removeEventListener("pointerdown", closeOnOutsidePointer);
  }, [showSuggestions, showSearchHistory]);
  useEffect(() => {
    const query = explorer.query.trim();
    if (!explorer.applicationAuthenticated || query.length < 2) return;
    const timer = window.setTimeout(() => {
      setSearchHistory(current => {
        const next = addSearchHistory(current, query);
        saveSearchHistory(next);
        return next;
      });
    }, 900);
    return () => window.clearTimeout(timer);
  }, [explorer.applicationAuthenticated, explorer.query]);
  function applySuggestion(value: string) {
    setSuggestionIndex(-1);
    setSuggestionsDismissed(true);
    setSearchHistoryOpen(false);
    explorer.setQuery(value);
  }
  function removeSearchHistory(value: string) {
    setSearchHistory(current => {
      const next = current.filter(item => item !== value);
      saveSearchHistory(next);
      return next;
    });
  }
  function clearSearchHistory() {
    setSearchHistory([]);
    saveSearchHistory([]);
  }
  function handleSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const action = getSearchSuggestionKeyAction(event.key, suggestions.length, suggestionIndex);
    if (action === "clear") { setSuggestionIndex(-1); setSuggestionsDismissed(true); explorer.setQuery(""); return; }
    if (action === "next") { event.preventDefault(); setSuggestionIndex(current => (current + 1) % suggestions.length); return; }
    if (action === "previous") { event.preventDefault(); setSuggestionIndex(current => (current - 1 + suggestions.length) % suggestions.length); return; }
    if (action === "select") { event.preventDefault(); applySuggestion(suggestions[suggestionIndex].text); return; }
    if (action === "submit") { event.preventDefault(); setSuggestionIndex(-1); setSuggestionsDismissed(true); }
  }
  function currentMoveDestination(): Asset {
    return explorer.path.at(-1) || {
      provider: explorer.provider,
      id: explorer.currentFolderId,
      name: "Drive root",
      kind: "folder",
      mime_type: "application/vnd.google-apps.folder",
      external_source_id: explorer.activeExternalSourceId || undefined,
    };
  }

  async function moveExplorerItems(payload: ExplorerMoveDragPayload, destination: Asset) {
    if (moveInFlightRef.current) return;
    if (explorer.provider !== "google-drive" || payload.provider !== "google-drive") {
      setShortcutNotice({ tone: "error", message: "Move is currently available for Google Drive items only." });
      return;
    }
    if (!explorerMoveTargetAllowed(payload, destination, explorer.activeExternalSourceId)) {
      setShortcutNotice({ tone: "error", message: "Choose another folder in the same Google Drive source." });
      return;
    }
    if (
      payload.externalSourceId
      && explorer.activeExternalSourceId
      && payload.externalSourceId !== explorer.activeExternalSourceId
    ) {
      setShortcutNotice({ tone: "error", message: "Items cannot be moved between different Drive sources." });
      return;
    }

    moveInFlightRef.current = true;
    setMovingExplorerItems(true);
    const count = payload.itemIds.length;
    try {
      await explorer.moveItems(payload.itemIds, destination.id);
      explorer.clearSelection();
      setClipboard(current => {
        if (current?.operation !== "cut") return current;
        const currentIds = new Set(current.items.map(item => item.id));
        return payload.itemIds.every(id => currentIds.has(id)) ? null : current;
      });
      setShortcutNotice({
        tone: "success",
        message: "Moved " + count + " item" + (count === 1 ? "" : "s") + " to “" + destination.name + "”.",
      });
    } catch (reason) {
      setShortcutNotice({
        tone: "error",
        message: reason instanceof Error ? reason.message : "Could not move the selected items.",
      });
    } finally {
      moveInFlightRef.current = false;
      setMovingExplorerItems(false);
    }
  }

  async function pasteExplorerClipboard() {
    if (!clipboard?.items.length || movingExplorerItems) return;
    if (explorer.provider !== "google-drive") {
      setShortcutNotice({ tone: "error", message: "Copy, cut and paste are currently available for Google Drive only." });
      return;
    }
    const destination = currentMoveDestination();
    const count = clipboard.items.length;
    if (clipboard.operation === "cut") {
      const payload = buildExplorerMoveDragPayload(clipboard.items, explorer.activeExternalSourceId);
      if (!payload) {
        setShortcutNotice({ tone: "error", message: "The cut items are not from the same Drive source." });
        return;
      }
      await moveExplorerItems(payload, destination);
      return;
    }
    try {
      await explorer.copyItems(clipboard.items.map(item => item.id), destination.id);
      explorer.clearSelection();
      const itemLabel = count + " item" + (count === 1 ? "" : "s");
      setShortcutNotice({ tone: "success", message: "Copied " + itemLabel + " to this folder." });
    } catch {
      setShortcutNotice({
        tone: "error",
        message: "Could not paste the copied items. Check that you can edit this folder.",
      });
    }
  }

  useEffect(() => {
    if (!shortcutNotice) return;
    const timer = window.setTimeout(() => setShortcutNotice(null), 4_000);
    return () => window.clearTimeout(timer);
  }, [shortcutNotice]);

  useEffect(() => {
    function targetAcceptsTextInput(target: EventTarget | null) {
      if (!(target instanceof HTMLElement)) return false;
      return target.matches("input, textarea, select, [contenteditable='true']") || Boolean(target.closest("[contenteditable='true']"));
    }
    function selectedVisibleItems() { return explorer.visibleItems.filter(item => explorer.selected.has(item.id)); }
    function storeClipboard(operation: ExplorerClipboard["operation"]) {
      const selectedItems = selectedVisibleItems();
      if (!selectedItems.length) return;
      setClipboard({ items: selectedItems, operation });
      const itemLabel = selectedItems.length + " item" + (selectedItems.length === 1 ? "" : "s");
      setShortcutNotice({ tone: operation, message: operation === "copy"
        ? "Copied " + itemLabel + ". Open a destination folder and press Ctrl+V."
        : "Cut " + itemLabel + ". Open a destination folder and press Ctrl+V to move." });
    }
    function handleExplorerShortcuts(event: globalThis.KeyboardEvent) {
      if (targetAcceptsTextInput(event.target) || confirm) return;
      const command = event.ctrlKey || event.metaKey;
      if (command && event.key.toLowerCase() === "a") {
        if (!explorer.visibleItems.length) return;
        event.preventDefault();
        explorer.replaceSelection(explorer.visibleItems.map(item => item.id));
        return;
      }
      if (event.key === "Escape" && explorer.selected.size) {
        event.preventDefault();
        explorer.clearSelection();
        return;
      }
      if (command && event.key.toLowerCase() === "c") {
        if (!selectedVisibleItems().length) return;
        event.preventDefault(); storeClipboard("copy"); return;
      }
      if (command && event.key.toLowerCase() === "x") {
        if (!selectedVisibleItems().length) return;
        event.preventDefault(); storeClipboard("cut"); return;
      }
      if (command && event.key.toLowerCase() === "v") {
        if (!clipboard?.items.length || movingExplorerItems) return;
        event.preventDefault();
        void pasteExplorerClipboard();
        return;
      }
      if (event.key === "Delete") {
        const selectedItems = selectedVisibleItems();
        if (!selectedItems.length) return;
        event.preventDefault();
        setConfirm({
          message: "Delete " + selectedItems.length + " selected item" + (selectedItems.length === 1 ? "" : "s") + " from Google Drive?",
          run: () => {
            setConfirm(null);
            void explorer.deleteItems(selectedItems.map(item => item.id)).then(() => {
              explorer.clearSelection();
              setShortcutNotice({ tone: "success", message: "Moved " + selectedItems.length + " item" + (selectedItems.length === 1 ? "" : "s") + " to trash." });
            }).catch(() => setShortcutNotice({ tone: "error", message: "Could not move all selected items to trash. Check your Drive permissions." }));
          },
        });
      }
    }
    window.addEventListener("keydown", handleExplorerShortcuts);
    return () => window.removeEventListener("keydown", handleExplorerShortcuts);
  }, [clipboard, confirm, explorer]);

  function openDetails(item: Asset) {
    setDetailsOpen(true);
    setDetailsItem(item);
    setDetailsVideoAnalysis(null);
    setDetailsAssetId(item.internal_asset_id || null);
    const params = new URLSearchParams(window.location.search);
    params.set("details", "1");
    if (item.internal_asset_id) params.set("asset", item.internal_asset_id); else params.delete("asset");
    window.history.replaceState({}, "", window.location.pathname + "?" + params);
  }
  function openGenerator(item: Asset) {
    closeDetails();
    setGenerationItem(item);
  }
  function openGeneratedAssetDetails(assetId: string) {
    setGenerationItem(null);
    setDetailsOpen(true);
    setDetailsItem(null);
    setDetailsVideoAnalysis(null);
    setDetailsAssetId(assetId);
    const params = new URLSearchParams(window.location.search);
    params.set("details", "1");
    params.set("asset", assetId);
    window.history.replaceState({}, "", window.location.pathname + "?" + params);
  }
  function openVideoDetails(item: VideoSearchItem) {
    setDetailsOpen(true);
    setDetailsItem({
      provider: item.source_type === "onedrive" ? "onedrive" : item.source_type?.includes("sharepoint") ? "sharepoint" : "google-drive",
      id: item.external_asset_id || item.source_asset_id,
      name: item.filename,
      kind: "video",
      mime_type: item.mime_type,
      thumbnail_url: item.thumbnail_url || undefined,
      web_url: item.web_url || undefined,
      source_asset_id: item.source_asset_id,
      external_source_id: item.external_source_id || undefined,
    });
    setDetailsAssetId(null);
    setDetailsVideoAnalysis(item);
    const params = new URLSearchParams(window.location.search);
    params.set("details", "1");
    params.delete("asset");
    window.history.replaceState({}, "", window.location.pathname + "?" + params);
  }
  function closeDetails() {
    setDetailsOpen(false); setDetailsItem(null); setDetailsAssetId(null); setDetailsVideoAnalysis(null);
    const params = new URLSearchParams(window.location.search); params.delete("asset"); params.delete("details");
    window.history.replaceState({}, "", window.location.pathname + (params.toString() ? "?" + params : ""));
  }
  function toggleDetails() {
    if (detailsOpen) { closeDetails(); return; }
    const selectedItem = explorer.visibleItems.find(item => explorer.selected.has(item.id)) || detailsItem;
    if (selectedItem) { openDetails(selectedItem); return; }
    setDetailsOpen(true);
    const params = new URLSearchParams(window.location.search); params.set("details", "1");
    window.history.replaceState({}, "", window.location.pathname + "?" + params);
  }
  const activeId = explorer.path.at(-1)?.id;
  const sourceRootId = explorer.provider === "sharepoint" ? "sharepoint-root" : explorer.provider === "onedrive" ? "onedrive-root" : "root";
  const rootFolders = explorer.childrenByParent[sourceRootId] ?? [];
  const sourceName = explorer.provider === "sharepoint" ? "SharePoint" : explorer.provider === "onedrive" ? "OneDrive" : "Google Drive";
  const paginationResetKey = [explorer.query, explorer.provider, explorer.activeExternalSourceId || "", explorer.activeAssignedRootId || "", detailsOpen ? "details" : "no-details"].join("\u001f");
  useEffect(() => {
    if (autoAppendKeyRef.current !== paginationResetKey) {
      autoAppendKeyRef.current = paginationResetKey;
      autoAppendAttemptsRef.current = 0;
    }
  }, [paginationResetKey]);
  useEffect(() => {
    const container = resultContainerRef.current;
    if (!container || !explorer.searchV3.active || !explorer.searchV3.hasMore || explorer.searchV3.loading || explorer.searchV3.loadingMore) return;
    if (container.scrollHeight > container.clientHeight + 1 || autoAppendAttemptsRef.current >= 3) return;
    autoAppendAttemptsRef.current += 1;
    explorer.searchV3.loadMore();
  }, [explorer.searchV3.active, explorer.searchV3.hasMore, explorer.searchV3.loading, explorer.searchV3.loadingMore, explorer.searchV3.items.length, paginationResetKey, explorer.searchV3.loadMore]);
  const activeUploadCount = explorer.uploads.filter(upload => upload.status === "queued" || upload.status === "uploading").length;
  const failedUploadCount = explorer.uploads.filter(upload => upload.status === "failed").length;
  const uploadsCompletionKey = explorer.uploads
    .map(upload => `${upload.id}:${upload.status}`)
    .join("|");
  const activeUpload = explorer.uploads.find(upload => upload.status === "uploading");
  const remainingUploadBytes = explorer.uploads.reduce((total, upload) => {
    if (upload.status !== "queued" && upload.status !== "uploading") return total;
    return total + Math.max(0, upload.sizeBytes - upload.bytesUploaded);
  }, 0);
  const uploadEta = formatUploadEta(
    activeUpload?.speedBps && remainingUploadBytes > 0
      ? remainingUploadBytes / activeUpload.speedBps
      : null,
  );
  useEffect(() => {
    if (
      !explorer.uploads.length
      || !explorer.uploads.every(upload => upload.status === "completed")
    ) return;
    const autoDismissTimer = window.setTimeout(() => {
      explorer.clearUploads?.();
    }, 5000);
    return () => window.clearTimeout(autoDismissTimer);
  }, [uploadsCompletionKey]);

  function handleFileDragEnter(event: DragEvent<HTMLElement>) {
    if (!isExternalFileDrag(event.dataTransfer, Boolean(window.camDesktop?.isDesktop))) return;
    event.preventDefault();
    dragDepthRef.current += 1;
    setIsDraggingFiles(true);
  }
  function handleFileDragLeave(event: DragEvent<HTMLElement>) {
    if (!isExternalFileDrag(event.dataTransfer, Boolean(window.camDesktop?.isDesktop))) return;
    event.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setIsDraggingFiles(false);
  }
  function handleFileDrop(event: DragEvent<HTMLElement>) {
    if (!isExternalFileDrag(event.dataTransfer, Boolean(window.camDesktop?.isDesktop))) return;
    event.preventDefault();
    event.stopPropagation();
    dragDepthRef.current = 0;
    setIsDraggingFiles(false);
    const droppedFiles = event.dataTransfer.files;
    if (!droppedFiles.length) {
      setShortcutNotice({ tone: "error", message: "Windows did not provide the dropped files. Try Upload files instead." });
      return;
    }
    if (!explorer.auth.authenticated) {
      setShortcutNotice({ tone: "error", message: "Connect Google Drive before uploading files." });
      return;
    }
    // Native drag-out re-enters Electron as an OS-backed File payload and can
    // lose CAM's custom drag MIME type. Ask the desktop bridge whether these
    // files came from CAM's own drag cache before treating them as new uploads.
    const files = Array.from(droppedFiles);
    const nativeDrag = window.camDesktop?.nativeDrag;
    if (nativeDrag?.isInternalDrop) {
      void nativeDrag.isInternalDrop(droppedFiles)
        .then(internal => {
          if (!internal) void explorer.uploadFiles(files);
        })
        .catch(() => void explorer.uploadFiles(files));
      return;
    }
    void explorer.uploadFiles(files);
  }
  function handleInternalFileDragStart() {
    // AssetGrid owns drag-out. Do not cancel dragstart here: Electron native
    // drag-out and the browser DownloadURL fallback both require the original
    // drag gesture to remain active. We only clear the upload overlay state.
    dragDepthRef.current = 0;
    setIsDraggingFiles(false);
  }


  function reloadReviewLinkShares() {
    if (!canManageReviewLinks) {
      setReviewLinkShareIds(new Map());
      return;
    }
    void managementApi.list().then(value => {
      setReviewLinkShareIds(activeShareFolderIds(value.items));
    }).catch(error => {
      reportReviewLinkLoadFailure(error);
    });
  }

  async function copyCurrentReviewLink(shareId: string, item: Asset) {
    if (!navigator.clipboard?.writeText) {
      setShortcutNotice({ tone: "error", message: "Trình duyệt không cho phép sao chép vào clipboard." });
      return;
    }
    try {
      const value = await resolveShareLinkForCopy(shareId);
      await navigator.clipboard.writeText(value.share_url);
      setShortcutNotice({
        tone: "success",
        message: value.rotated
          ? "Link cũ không thể khôi phục nên hệ thống đã tạo và sao chép link mới của “" +
            item.name +
            "”. Link cũ đã hết hiệu lực."
          : "Đã sao chép đường dẫn chia sẻ của “" + item.name + "”.",
      });
      if (value.rotated) reloadReviewLinkShares();
    } catch {
      setShortcutNotice({
        tone: "error",
        message: "Không thể lấy hoặc tạo lại đường dẫn chia sẻ.",
      });
    }
  }

  async function refreshReviewLink(shareId: string, item: Asset) {
    if (!navigator.clipboard?.writeText) {
      setShortcutNotice({ tone: "error", message: "Trình duyệt không cho phép sao chép vào clipboard." });
      return;
    }
    let rotated = false;
    try {
      const value = await managementApi.rotate(shareId);
      rotated = true;
      if (!value.share_url) throw new Error("Missing refreshed share URL");
      await navigator.clipboard.writeText(value.share_url);
      setShortcutNotice({
        tone: "success",
        message: "Đã cập nhật và sao chép đường dẫn chia sẻ mới của “" + item.name + "”. Link cũ đã hết hiệu lực.",
      });
      reloadReviewLinkShares();
    } catch {
      setShortcutNotice({
        tone: "error",
        message: rotated
          ? "Đường dẫn đã được cập nhật nhưng chưa sao chép được. Chọn “Sao chép đường dẫn chia sẻ” để lấy link mới."
          : "Không thể cập nhật đường dẫn chia sẻ.",
      });
    }
  }

  function contextAncestors(item: Asset): Asset[] {
    if (!item.ancestor_ids?.length || item.ancestor_ids.length !== item.ancestor_names?.length) {
      return explorer.path;
    }
    return item.ancestor_ids.map((id, index) => ({
      provider: item.provider,
      id,
      name: item.ancestor_names?.[index] || "Folder",
      kind: "folder",
      mime_type: "application/vnd.google-apps.folder",
      external_source_id: item.external_source_id,
    }));
  }

  function openContextItem(item: Asset) {
    if (item.kind === "folder") {
      void explorer.openFolder(item.id, contextAncestors(item));
      return;
    }
    if (isPreviewableAsset(item)) setPreviewItem(item);
    else openDetails(item);
  }

  function contextClipboardItems(item: Asset): Asset[] {
    const selectedItems = selectedExplorerItems();
    return explorer.selected.has(item.id) && selectedItems.length ? selectedItems : [item];
  }

  function copyContextItem(item: Asset) {
    const items = contextClipboardItems(item);
    setClipboard({ items, operation: "copy" });
    setShortcutNotice({
      tone: "copy",
      message: "Copied " + items.length + " item" + (items.length === 1 ? "" : "s") + ". Open a destination folder and press Ctrl+V.",
    });
  }

  function cutContextItem(item: Asset) {
    const items = contextClipboardItems(item);
    setClipboard({ items, operation: "cut" });
    setShortcutNotice({
      tone: "cut",
      message: "Cut " + items.length + " item" + (items.length === 1 ? "" : "s") + ". Open a destination folder and press Ctrl+V to move.",
    });
  }

  function moveContextItem(item: Asset) {
    const destination = window.prompt("Enter destination folder ID");
    if (!destination) return;
    setConfirm({
      message: "Move this item to the selected folder?",
      run: () => {
        setConfirm(null);
        void explorer.moveItem(item.id, destination)
          .then(() => setShortcutNotice({ tone: "success", message: "Item moved successfully." }))
          .catch(() => setShortcutNotice({ tone: "error", message: "Could not move this item." }));
      },
    });
  }

  function createFolderFromPane() {
    const requested = window.prompt("Enter folder name", "New folder");
    if (requested === null) return;
    const name = requested.trim();
    if (!name) {
      setShortcutNotice({ tone: "error", message: "Folder name cannot be empty." });
      return;
    }
    void explorer.createFolder(name)
      .then(() => setShortcutNotice({
        tone: "success",
        message: "Created folder “" + name + "”.",
      }))
      .catch(reason => setShortcutNotice({
        tone: "error",
        message: reason instanceof Error ? reason.message : "Could not create this folder.",
      }));
  }

  function renameContextItem(item: Asset) {
    const requested = window.prompt(
      item.kind === "folder" ? "Enter a new folder name" : "Enter a new file name",
      item.name,
    );
    if (requested === null) return;
    const name = requested.trim();
    if (!name) {
      setShortcutNotice({ tone: "error", message: "File or folder name cannot be empty." });
      return;
    }
    if (name === item.name) return;
    void explorer.renameItem(item.id, name)
      .then(renamedName => {
        setPreviewItem(current => current?.id === item.id ? { ...current, name: renamedName } : current);
        setDetailsItem(current => current?.id === item.id ? { ...current, name: renamedName } : current);
        if (explorer.query.trim()) explorer.retrySearch();
        setShortcutNotice({ tone: "success", message: "Renamed to “" + renamedName + "”." });
      })
      .catch(reason => setShortcutNotice({
        tone: "error",
        message: reason instanceof Error ? reason.message : "Could not rename this item.",
      }));
  }

  function selectedExplorerItems() {
    return explorer.visibleItems.filter(candidate => explorer.selected.has(candidate.id));
  }

  function confirmDeleteItems(items: Asset[]) {
    if (!items.length) return;
    const count = items.length;
    setConfirm({
      message: count === 1
        ? "Move this item to Google Drive trash?"
        : "Move " + count + " selected items to Google Drive trash?",
      run: () => {
        setConfirm(null);
        void explorer.deleteItems(items.map(candidate => candidate.id))
          .then(() => {
            explorer.clearSelection();
            setShortcutNotice({
              tone: "success",
              message: "Moved " + count + " item" + (count === 1 ? "" : "s") + " to trash.",
            });
          })
          .catch(() => setShortcutNotice({
            tone: "error",
            message: count === 1
              ? "Could not move this item to trash."
              : "Could not move all selected items to trash.",
          }));
      },
    });
  }

  function deleteContextItem(item: Asset) {
    const selectedItems = selectedExplorerItems();
    confirmDeleteItems(explorer.selected.has(item.id) && selectedItems.length ? selectedItems : [item]);
  }

  const videoResults = <>
    {videoSearch.error && <div className="search-warning" role="alert"><span>{videoSearch.error}</span></div>}
    {videoSearch.loading
      ? <AssetGridSkeleton />
      : videoSearch.items.length
        ? <VideoSearchResults items={videoSearch.items} onOpen={setPlaybackItem} onDetails={openVideoDetails} />
        : null}
    {videoSearch.hasMore && <button
      type="button"
      className="search-load-more-button"
      onClick={videoSearch.loadMore}
      disabled={videoSearch.loadingMore}
    >{videoSearch.loadingMore ? "Đang tải…" : "Hiển thị thêm"}</button>}
  </>;

  return <main
    className={["shell", "product-shell", "cam-evo-explorer", window.camDesktop?.isDesktop ? "desktop-shell" : "", sidebar.collapsed ? "sidebar-collapsed" : "", detailsOpen ? "details-open" : ""].filter(Boolean).join(" ")}
    style={{ "--sidebar-width": sidebar.width + "px" } as CSSProperties}
    onDragEnter={handleFileDragEnter}
    onDragOver={event => {
      if (!isExternalFileDrag(event.dataTransfer, Boolean(window.camDesktop?.isDesktop))) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    }}
    onDragLeave={handleFileDragLeave}
    onDrop={handleFileDrop}
  >
    <Sidebar
      provider={explorer.provider}
      auth={explorer.auth}
      authByProvider={explorer.authByProvider}
      sources={explorer.sources}
      activeExternalSourceId={explorer.activeExternalSourceId}
      path={explorer.path}
      activeId={activeId}
      rootFolders={rootFolders}
      childrenByParent={explorer.childrenByParent}
      expanded={explorer.expanded}
      loadingNodes={explorer.loadingTreeIds}
      onSelectProvider={explorer.selectProvider}
      onSelectSource={explorer.selectSource}
      onDisconnectSource={explorer.disconnectSource}
      onSyncSource={explorer.syncSource}
      onOpen={explorer.openFolder}
      onToggle={explorer.toggleTree}
      onPrefetch={explorer.scheduleFolderPrefetch}
      onPrefetchNow={explorer.prefetchFolderNow}
      onCancelPrefetch={explorer.cancelFolderPrefetch}
      reviewLinkShareIds={canManageReviewLinks ? reviewLinkShareIds : undefined}
      onCopyReviewLink={copyCurrentReviewLink}
      onRefreshReviewLink={refreshReviewLink}
      onMoveItems={moveExplorerItems}
      onCollapse={sidebar.collapse}
      onResizeStart={sidebar.startResize}
      applicationAuthenticated={explorer.applicationAuthenticated === true}
    />
    {!sidebar.collapsed && <button
      type="button"
      className="sidebar-mobile-scrim"
      aria-label="Close navigation"
      onClick={sidebar.collapse}
    />}

    {sidebar.collapsed && <button
      className="sidebar-restore"
      onClick={sidebar.restore}
      aria-label="Open sidebar"
      title="Open sidebar"
    >
      <SidebarIcon open={false} />
    </button>}

    <section
      ref={resultContainerRef}
      className={isDraggingFiles ? "explorer-content explorer-drop-active" : "explorer-content"}
      onDragStart={handleInternalFileDragStart}
    >
      {isDraggingFiles && explorer.auth.authenticated && <div className="explorer-drop-overlay" role="status" aria-live="polite">
        <div><b>Drop files to upload</b><span>Files will be added to {explorer.path.at(-1)?.name || "My Drive"}.</span></div>
      </div>}
      <header>
        <div className="search-area">
          <div className="search-tools">
            <div
              ref={searchBoxRef}
              className={[
                "search-box",
                searchBusy ? "searching" : "",
              ].filter(Boolean).join(" ")}
              aria-busy={searchBusy}
            >
              <span aria-hidden="true">⌕</span>
              <input
                value={explorer.query}
                disabled={!explorer.applicationAuthenticated || !explorer.explorerReady}
                onFocus={() => setSearchHistoryOpen(true)}
                onChange={event => { setSuggestionIndex(-1); setSuggestionsDismissed(false); explorer.setQuery(event.target.value); }}
                onKeyDown={handleSearchKeyDown}
                placeholder={!explorer.applicationAuthenticated
                  ? "Sign in to search connected sources"
                  : "Search images & videos"}
                aria-label="Search images and videos"
                aria-autocomplete="list"
                aria-expanded={showSuggestions}
                aria-controls={showSuggestions ? "asset-search-suggestions" : undefined}
                aria-activedescendant={suggestionIndex >= 0 ? "asset-search-suggestion-" + suggestionIndex : undefined}
              />
              {explorer.query && <button
                type="button"
                className="search-clear"
                onClick={() => { setSuggestionIndex(-1); setSuggestionsDismissed(true); explorer.setQuery(""); }}
                aria-label="Clear search"
                title="Clear search"
              >{"\u00d7"}</button>}
              <button type="button" className="visual-search-entry" onClick={() => setVisualSearchOpen(current => toggleVisualSearchOpen(current, visualSearch.clear))} aria-label={visualSearchOpen ? "Close image search" : "Search by image"} title={visualSearchOpen ? "Close image search" : "Search by image"} aria-expanded={visualSearchOpen} aria-pressed={visualSearchOpen}>
                <VisualSearchIcon />
              </button>
              {showSearchHistory && <div className="search-history" role="listbox" aria-label="Recent searches">
                <div className="search-history-header"><strong>Recent searches</strong><button type="button" onClick={clearSearchHistory}>Clear all</button></div>
                {searchHistory.map(entry => <div className="search-history-item" key={entry}>
                  <button type="button" role="option" onMouseDown={event => event.preventDefault()} onClick={() => applySuggestion(entry)}><span aria-hidden="true">◷</span><b>{entry}</b></button>
                  <button type="button" className="search-history-remove" onMouseDown={event => event.preventDefault()} onClick={() => removeSearchHistory(entry)} aria-label={"Remove " + entry + " from search history"}>×</button>
                </div>)}
              </div>}
              {showSuggestions && <div id="asset-search-suggestions" className="search-suggestions" role="listbox" aria-label="Search suggestions">
                <div className="search-suggestions-header"><strong>Suggestions</strong><span>Use ↑ ↓ then Enter</span></div>
                {explorer.searchV3.suggestionsError && <div className="search-suggestions-error" role="alert">
                  <span>{explorer.searchV3.suggestionsError}</span>
                  <button type="button" onClick={explorer.searchV3.retrySuggestions}>Retry suggestions</button>
                </div>}
                {explorer.searchV3.suggestionsLoading && !suggestions.length
                  ? <span className="search-suggestions-loading">Finding suggestions...</span>
                  : suggestions.map((suggestion, index) => <button
                    key={suggestion.kind + ":" + suggestion.text}
                    id={"asset-search-suggestion-" + index}
                    type="button"
                    role="option"
                    aria-selected={suggestionIndex === index}
                    className={suggestionIndex === index ? "active" : ""}
                    onMouseDown={event => event.preventDefault()}
                    onMouseEnter={() => setSuggestionIndex(index)}
                    onClick={() => applySuggestion(suggestion.text)}
                  ><span aria-hidden="true">{suggestion.kind === "filename" ? "F" : suggestion.kind === "visible_text" ? "T" : "S"}</span><span className="search-suggestion-text"><b>{suggestion.prefix}</b><em>{suggestion.completion}</em></span><small>{suggestion.kind === "filename" ? "File name" : suggestion.kind === "visible_text" ? "Detected text" : "Indexed text"}</small></button>)}
              </div>}
            </div>

          </div>
          {searchBusy && <small className="search-waiting" role="status" aria-live="polite">
            {explorer.searching && videoSearch.loading
              ? "Searching images & videos..."
              : explorer.searching
                ? "Searching images..."
                : "Searching videos..."}
          </small>}
          {explorer.query.trim() && explorer.searchDurationMs !== null && !explorer.searching && <small className="search-duration" role="status" aria-live="polite">
            {"T\u00ecm ki\u1ebfm ho\u00e0n t\u1ea5t trong "}{formatSearchDuration(explorer.searchDurationMs)}
          </small>}
        </div>
        {explorer.applicationAuthenticated ? <div className="account">
          {explorer.pureViewer && explorer.viewerSources.length > 1 && explorer.activeExternalSourceId && <label>
            <span className="sr-only">Assigned source</span>
            <select
              aria-label="Assigned Google Drive source"
              value={explorer.activeExternalSourceId || ""}
              onChange={event => void explorer.selectViewerSource(event.target.value)}
            >
              {explorer.viewerSources.map(source => <option key={source.external_source_id} value={source.external_source_id}>{source.display_name}</option>)}
            </select>
          </label>}
          <AccountMenu
            picture={explorer.applicationUser?.picture || explorer.authByProvider["google-drive"].user?.picture}
            name={explorer.applicationUser?.name || explorer.authByProvider["google-drive"].user?.name || explorer.auth.user?.name}
            email={explorer.applicationUser?.email || explorer.authByProvider["google-drive"].user?.email || explorer.auth.user?.email}
            provider="google-drive"
            onLogout={explorer.logout}
          />
        </div> : <div className="header-sources" aria-label="Available cloud sources">
          <span className="google">G</span><b>Google Drive</b>
          <i />
          <span className="microsoft">S</span><b>SharePoint</b>
        </div>}
      </header>

      {explorer.metadataIndex.state === "failed" && <div className="indexing-error" role="alert">
        <strong>{sourceName} metadata indexing failed.</strong>
        <span>{explorer.metadataIndex.error || "Check the API terminal for the detailed traceback."}</span>
      </div>}

      {explorer.applicationAuthenticated === null && explorer.error ? <div className="state application-session-error" role="alert">
          <div className="application-session-error-content">
            <span className="application-session-error-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" focusable="false">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 7.5v5.25" />
                <path d="M12 16.5h.01" />
              </svg>
            </span>
            <strong>Unable to verify application session</strong>
            <p>{explorer.error}</p>
            <button type="button" onClick={() => window.location.reload()}>Retry</button>
          </div>
        </div>
        : explorer.applicationAuthenticated === null ? <div className="state">Checking application session...</div>
        : explorer.applicationAuthenticated === false ? <DriveEmpty
          oauthError={explorer.oauthError}
          activeProvider={explorer.provider}
          authByProvider={explorer.authByProvider}
          onSelectProvider={explorer.selectProvider}
          applicationAuthenticated={explorer.applicationAuthenticated}
        />
        : explorerSourceBootstrapPending(explorer.applicationAuthenticated, explorer.auth)
          ? <AssetGridSkeleton label="Loading creative library" />
        : !explorer.auth.authenticated ? <DriveEmpty
          oauthError={explorer.oauthError}
          activeProvider={explorer.provider}
          authByProvider={explorer.authByProvider}
          onSelectProvider={explorer.selectProvider}
          applicationAuthenticated
        />
        : explorer.pureViewer && explorer.viewerBootstrapState === "loading"
          ? <div className="state">Loading assigned Google Drive folders…</div>
        : explorer.pureViewer && explorer.viewerBootstrapState === "permission"
          ? <div className="state" role="alert"><strong>Folder access required</strong><p>{explorer.error || "No folders are assigned to this account."}</p></div>
        : explorer.pureViewer && explorer.viewerSources.length > 1 && !explorer.activeExternalSourceId
          ? <div className="state viewer-source-picker">
            <strong>Select an assigned source</strong>
            <p>Your account can access folders in more than one Google Drive source.</p>
            <div role="list" aria-label="Assigned Google Drive sources">
              {explorer.viewerSources.map(source => <button
                type="button"
                role="listitem"
                key={source.external_source_id}
                onClick={() => void explorer.selectViewerSource(source.external_source_id)}
              >{source.display_name}</button>)}
            </div>
          </div>
        : <>
          {explorer.error && <div className="error">{explorer.error}</div>}
          <ActionMessageToast message={shortcutNotice?.message} nonce={shortcutNotice}
            tone={shortcutNotice?.tone === "error" ? "error" : shortcutNotice?.tone === "success" ? "success" : "info"} />
          <div className="title">
            <span className="search-summary">
              {!explorer.query.trim() && <div className="title-breadcrumb explorer-breadcrumb" aria-label="Folder breadcrumb">
                {explorer.path.map((folder, index) => <button
                  type="button"
                  key={folder.id}
                  onClick={() => void explorer.openFolder(folder.id, explorer.path.slice(0, index))}
                >
                  {folder.name}
                </button>)}
              </div>}
              <h1>
                {currentFolder?.name || "My Drive"}
                {currentFolder && currentFolderReviewShareId && <FolderReviewLinkActions
                  item={currentFolder}
                  shareId={currentFolderReviewShareId}
                  onCopyReviewLink={copyCurrentReviewLink}
                  onRefreshReviewLink={refreshReviewLink}
                  titleContext
                />}
                {folderNoteAvailable && folderNoteSummary && <button
                  type="button"
                  className="folder-note-trigger"
                  onClick={() => setFolderNoteOpen(true)}
                  aria-label="Open folder note"
>{folderNoteSummary}</button>}
                {(() => {
                  const currentName = explorer.path.at(-1)?.name || "";
                  const ancestorNames = explorer.path.slice(0, -1).map(folder => folder.name);
                  const asin = amazonAsin(currentName) || [...ancestorNames].reverse().map(amazonAsin).find(Boolean) || null;
                  const listingId = etsyListingId(currentName) || [...ancestorNames].reverse().map(etsyListingId).find(Boolean) || null;
                  const underEtsy = ancestorNames.some(name => sourceFolderBrand(name) === "etsy");
                  if (asin) return <a
                    className="amazon-redirect"
                    href={"https://www.amazon.com/dp/" + asin}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={"Open " + asin + " on Amazon"}
                    title={"Open " + asin + " on Amazon"}
                  ><AmazonLogo /><span className="amazon-external-mark" aria-hidden="true">⟶</span></a>;
                  return underEtsy && listingId ? <a
                    className="etsy-redirect"
                    href={"https://www.etsy.com/listing/" + listingId}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={"Open listing " + listingId + " on Etsy"}
                    title={"Open listing " + listingId + " on Etsy"}
                  ><EtsyLogo /></a> : null;
                })()}
              </h1>
              {explorer.query.trim() && <small>{searchBusy
                ? "Searching images & videos..."
                : explorer.visibleItems.length + " images / " + videoSearch.total + " videos"}</small>}
            </span>
            <div className="title-actions">
              {currentReviewFolder && <button
                type="button"
                className="review-share-button"
                onClick={() => setReviewFolder(currentReviewFolder)}
                aria-label={currentFolderReviewShareId ? "Manage share links" : "Create share link"}
                title={currentFolderReviewShareId ? "Manage share links" : "Create share link"}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                  <circle cx="18" cy="5" r="2.5" />
                  <circle cx="6" cy="12" r="2.5" />
                  <circle cx="18" cy="19" r="2.5" />
                  <path d="m8.2 10.8 7.5-4.4M8.2 13.2l7.5 4.4" />
                </svg>
                <span>{currentFolderReviewShareId ? "Share links" : "Create share link"}</span>
              </button>}
              <div className="view-tools" role="group" aria-label="View options">
                <div className="layout-option-icons" role="group" aria-label="Layout options">
                  <button
                    type="button"
                    className={"layout-view-button " + (assetViewMode === "grid" ? "active" : "")}
                    aria-label="Grid view"
                    aria-pressed={assetViewMode === "grid"}
                    title="Grid view"
                    onClick={() => setAssetViewMode("grid")}
                  ><GridViewIcon /></button>
                  <button
                    type="button"
                    className={"layout-view-button " + (assetViewMode === "list" ? "active" : "")}
                    aria-label="List view"
                    aria-pressed={assetViewMode === "list"}
                    title="List view"
                    onClick={() => setAssetViewMode("list")}
                  ><ListViewIcon /></button>
                </div>
                {explorer.selected.size > 0 && <button
                  type="button"
                  className={"details-toggle " + (detailsOpen ? "active" : "")}
                  aria-label={detailsOpen ? "Hide file information" : "Show file information"}
                  aria-pressed={detailsOpen}
                  title={detailsOpen ? "Hide details" : "Show details"}
                  onClick={toggleDetails}
                >i</button>}
              </div>
            </div>
          </div>

          <div
            className={[visualSearchOpen && visualSearch.reference ? "visual-search-workbench" : "", "explorer-folder-pane"].filter(Boolean).join(" ")}
            onContextMenu={event => {
              if (!canCreateFolder || hasSearchQuery || visualSearchOpen || event.defaultPrevented) return;
              const target = event.target as HTMLElement;
              if (target.closest("[data-asset-id], button, a, input, textarea, select, label, [role='button'], [role='menu']")) return;
              event.preventDefault();
              setAssetContextMenu(null);
              setPaneContextMenu({ x: event.clientX, y: event.clientY });
            }}
          >
          {visualSearchOpen && <VisualSearchPanel
            canSearchAllResources={canSearchAllResources === true}
            hasCurrentSource={Boolean(explorer.activeExternalSourceId)}
            hasCurrentFolder={Boolean(explorer.activeExternalSourceId && explorer.currentFolderId)}
            reference={visualSearch.reference}
            loading={visualSearch.loading}
            preparingUpload={visualSearch.preparingUpload}
            error={visualSearch.error}
            refinement={visualSearch.refinement}
            onRefinementChange={visualSearch.setRefinement} scope={visualSearch.scope} onScopeChange={visualSearch.setScope}
            onUpload={visualSearch.chooseUpload}
            onApplyCrop={crop => visualSearch.retry(crop)}
            onRetry={visualSearch.retry}
            showRecentImages
            recentImages={recentVisualSearches.images}
            onChooseAsset={visualSearch.chooseAsset}
            onChooseUpload={visualSearch.chooseUpload}
            onClose={() => { visualSearch.clear(); setVisualSearchOpen(false); }}
          />}
          <div className={hasSearchQuery && showImageSearchSection ? "search-results-layout has-category-filter" : "search-results-layout"}>
          {hasSearchQuery && showImageSearchSection && <SearchCategoryFilter
            selected={explorer.searchV3.selectedFacets}
            onChange={explorer.searchV3.setFacetValues}
          />}
          <div id="search-results">
          {showImageSearchSection && <h2 className="mixed-search-heading"><button type="button" className="mixed-search-toggle" aria-expanded={imageResultsExpanded} aria-controls="mixed-image-results" onClick={() => setImageResultsExpanded(value => !value)}><i aria-hidden="true">{imageResultsExpanded ? "−" : "+"}</i><span>Images <small>{explorer.searching ? "Searching..." : explorer.searchV3.total + " results"}</small></span></button></h2>}
          <div id="mixed-image-results" hidden={hasSearchQuery && (!showImageSearchSection || !imageResultsExpanded)}>
                    {explorer.searchV3.active && <SearchControls capabilities={explorer.searchV3.capabilities} facets={explorer.searchV3.facets} selected={explorer.searchV3.selectedFacets} parsed={explorer.searchV3.parsed} onToggle={explorer.searchV3.toggleFacet} />}

          {explorer.searchError && <div className="search-warning" role="alert">
            <span>{explorer.searchError} Showing the current folder contents.</span>
            <button type="button" onClick={explorer.retrySearch}>Retry Search V3</button>
          </div>}
          {visualSearchOpen && visualSearch.reference && visualSearch.loading ? <AssetGridSkeleton viewMode={assetViewMode} /> : explorer.loading || explorer.searching ? <AssetGridSkeleton viewMode={assetViewMode} /> : <AssetGrid
            items={visualSearchOpen && visualSearch.reference ? visualSearch.items : explorer.visibleItems}
            viewMode={assetViewMode}
            path={explorer.path}
            selected={explorer.selected}
            metadataByItem={explorer.metadataByItem}
            onOpen={explorer.openFolder}
            onReplaceSelection={explorer.replaceSelection}
            onPrefetch={explorer.scheduleFolderPrefetch}
            onPrefetchNow={explorer.prefetchFolderNow}
            onCancelPrefetch={explorer.cancelFolderPrefetch}
            onPreview={setPreviewItem}
            onDetails={openDetails}
            onFocus={item => detailsOpen && openDetails(item)}
            onContextMenu={(item, event) => {
              event.preventDefault();
              setPaneContextMenu(null);
              setAssetContextMenu({ item, position: { x: event.clientX, y: event.clientY } });
            }}
            onFindSimilar={item => { setVisualSearchOpen(true); visualSearch.chooseAsset(item); }}
            reviewLinkShareIds={canManageReviewLinks ? reviewLinkShareIds : undefined}
            activeExternalSourceId={explorer.activeExternalSourceId}
            onCopyReviewLink={copyCurrentReviewLink}
            onRefreshReviewLink={refreshReviewLink}
            onMoveItems={moveExplorerItems}
          />}

          {!visualSearchOpen && explorer.searchV3.active && explorer.searchV3.hasMore && <button
            type="button"
            className="search-load-more-button"
            onClick={explorer.searchV3.loadMore}
            disabled={explorer.searchV3.loadingMore}
          >{explorer.searchV3.loadingMore ? "Đang tải…" : "Hiển thị thêm"}</button>}
          {visualSearchOpen && visualSearch.hasMore && <button type="button" className="search-load-more-button" onClick={() => visualSearch.loadMore()} disabled={visualSearch.loading}>Load more similar images</button>}
          {!explorer.query.trim() && !explorer.searchV3.active && <LoadMoreSentinel
            enabled={explorer.hasMoreFolderItems}
            loading={explorer.loadingMoreFolderItems}
            onLoadMore={explorer.loadMoreFolderItems}
            root={resultContainerRef.current}
            resetKey={`${explorer.provider}:${explorer.currentFolderId}:${explorer.items.length}`}
            loadingLabel="Loading more items…"
            readyLabel="Scroll to load more items"
          />}
          {!explorer.query.trim() && explorer.loadMoreFolderError && <div className="search-warning">
            Could not load more items. <button type="button" onClick={explorer.loadMoreFolderItems}>Retry</button>
          </div>}

          {!explorer.loading && !explorer.searching && !explorer.visibleItems.length && <EmptyAssets
            query={explorer.query}
            path={explorer.path}
            onClearSearch={() => explorer.setQuery("")}
            onOpen={explorer.openFolder}
          />}
          </div>
          {showMixedSearchEmpty && <EmptyAssets
            query={explorer.query}
            path={explorer.path}
            onClearSearch={() => explorer.setQuery("")}
            onOpen={explorer.openFolder}
          />}
          {showVideoSearchSection && <section className="mixed-search-section" aria-label="Video results">
            <h2><button type="button" className="mixed-search-toggle" aria-expanded={videoResultsExpanded} aria-controls="mixed-video-results" onClick={() => setVideoResultsExpanded(value => !value)}><i aria-hidden="true">{videoResultsExpanded ? "−" : "+"}</i><span>Videos <small>{videoSearch.loading ? "Searching..." : videoSearch.total + " results"}</small></span></button></h2>
            <div id="mixed-video-results" hidden={!videoResultsExpanded}>{videoResults}</div>
          </section>}
          </div>
          </div>
          </div>
        </>}
    </section>

    {paneContextMenu && <ExplorerPaneContextMenu
      position={paneContextMenu}
      canPaste={Boolean(clipboard?.items.length) && explorer.provider === "google-drive" && !movingExplorerItems}
      onCreateFolder={createFolderFromPane}
      onPaste={() => void pasteExplorerClipboard()}
      onClose={() => setPaneContextMenu(null)}
    />}
    {assetContextMenu && <AssetContextMenu
      item={assetContextMenu.item}
      position={assetContextMenu.position}
      onOpen={() => openContextItem(assetContextMenu.item)}
      onDownload={() => {
        const link = document.createElement("a");
        link.href = explorerAssetUrl(assetContextMenu.item, "media");
        link.download = assetContextMenu.item.name;
        link.click();
      }}
      onCopy={() => copyContextItem(assetContextMenu.item)}
      onCut={() => cutContextItem(assetContextMenu.item)}
      onRename={() => renameContextItem(assetContextMenu.item)}
      onMove={() => moveContextItem(assetContextMenu.item)}
      onGenerate={assetContextMenu.item.kind === "image" && Boolean(assetContextMenu.item.internal_asset_id) ? () => openGenerator(assetContextMenu.item) : undefined}
      onShareForReview={assetContextMenu.item.kind === "folder" && canManageReviewLinks && Boolean(assetContextMenu.item.external_source_id || explorer.activeExternalSourceId)
        ? () => {
          const target = reviewFolderTarget(assetContextMenu.item, explorer.activeExternalSourceId);
          if (target) setReviewFolder(target);
        }
        : undefined}
      onDetails={() => openDetails(assetContextMenu.item)}
      onDelete={() => deleteContextItem(assetContextMenu.item)}
      onClose={() => setAssetContextMenu(null)}
    />}
    {reviewFolder?.external_source_id && <PublicReviewManagementDialog initialScope={{ external_source_id: reviewFolder.external_source_id, folder_external_id: reviewFolder.id, folder_name: reviewFolder.name }} availableScopes={[{ external_source_id: reviewFolder.external_source_id, folder_external_id: reviewFolder.id, folder_name: reviewFolder.name }, ...(reviewFolder.location_breadcrumb || []).map(folder => ({ external_source_id: reviewFolder.external_source_id!, folder_external_id: folder.id, folder_name: folder.name }))]} onClose={() => { setReviewFolder(null); reloadReviewLinkShares(); }} />}
    {generationItem?.internal_asset_id && <SquareImageGenerationDialog
      open
      assetId={generationItem.internal_asset_id}
      sourceName={generationItem.name}
      sourcePreviewUrl={assetPreviewUrl(generationItem)}
      onClose={() => setGenerationItem(null)}
      onOpenAsset={openGeneratedAssetDetails}
    />}
    {previewItem && <MediaViewer item={previewItem} onClose={() => setPreviewItem(null)} />}
    {playbackItem && <VideoSearchPlayer item={playbackItem} onClose={() => setPlaybackItem(null)} />}
    {folderNoteOpen && explorer.path.at(-1) && <FolderNoteDrawer
      folderId={explorer.path.at(-1)!.id}
      folderName={explorer.path.at(-1)!.name}
      provider={explorer.provider}
      externalSourceId={explorer.activeExternalSourceId}
      canManage={!explorer.pureViewer}
      onClose={() => setFolderNoteOpen(false)}
      onSaved={note => setFolderNoteSummary(folderNotePreview(note.content_markdown))}
    />}
    {detailsOpen && explorer.auth.authenticated && <AssetDetailsPanel
      item={detailsItem}
      assetId={detailsAssetId}
      videoAnalysis={detailsVideoAnalysis}
      metadata={detailsItem ? explorer.metadataByItem[detailsItem.id] : undefined}
      onPreview={setPreviewItem}
      onClose={closeDetails}
      onOpenFolder={(folderId, ancestors) => void explorer.openFolder(folderId, ancestors.map(node => ({
        provider: explorer.provider,
        id: node.id,
        name: node.name,
        kind: "folder" as const,
        mime_type: "application/vnd.google-apps.folder",
        external_source_id: detailsItem?.external_source_id || explorer.activeExternalSourceId || undefined,
      })))}
      canManageContent={explorer.provider === "google-drive" && !explorer.pureViewer}
      onOpenGeneratedAsset={openGeneratedAssetDetails}
      onDelete={() => setConfirm({ message: "Delete this file from Google Drive?", run: () => { setConfirm(null); void explorer.deleteItem(detailsItem?.id || "").catch(reason => console.error(reason)); } })}
      onMove={() => { const destination = window.prompt("Enter destination folder ID"); if (destination && detailsItem) setConfirm({ message: "Move this file to the selected folder?", run: () => { setConfirm(null); void explorer.moveItem(detailsItem.id, destination).catch(() => undefined); } }); }}
    />}
    {desktopIngestion && <aside className="upload-panel desktop-ingestion-panel" aria-label="Desktop upload progress" aria-live="polite">
      <header><div><b>{desktopIngestion.status === "paused" ? "Upload queue paused" : desktopIngestion.uploading ? "Uploading " + desktopIngestion.uploading + " file" + (desktopIngestion.uploading === 1 ? "" : "s") : "Desktop ingestion"}</b><small>{desktopIngestion.discovered} found - {desktopIngestion.supported} supported - {desktopIngestion.duplicates} duplicates</small></div><button onClick={() => setDesktopIngestion(null)} aria-label="Close upload progress">x</button></header>
      <div className="desktop-ingestion-actions">
        {desktopIngestion.status === "paused" ? <button onClick={() => void window.camDesktop?.ingestion.resume(desktopIngestion.id).then(setDesktopIngestion)}>Resume queue</button> : <button onClick={() => void window.camDesktop?.ingestion.pause(desktopIngestion.id).then(setDesktopIngestion)} disabled={desktopIngestion.status !== "ready"}>Pause queue</button>}
        <button className="danger" onClick={() => void window.camDesktop?.ingestion.cancel(desktopIngestion.id).then(setDesktopIngestion)} disabled={["completed", "cancelled"].includes(desktopIngestion.status)}>Cancel</button>
      </div>
      <div className="upload-list" role="list">{desktopIngestion.items.map(item => <div className={"upload-row upload-" + item.status} key={item.id} role="listitem"><span className="upload-file-icon" aria-hidden="true"></span><span className="upload-file-name" title={item.relativePath}>{item.relativePath}</span><small>{item.status === "uploading" ? String(Math.round(item.bytesUploaded / Math.max(1, item.size) * 100)) + "%" : item.status === "duplicate" ? "Already in CAM" : item.errorCode || item.status}</small>{item.status === "failed" && <button onClick={() => void window.camDesktop?.ingestion.retry(desktopIngestion.id, item.id).then(setDesktopIngestion)}>Retry</button>}</div>)}</div>
    </aside>}
    {explorer.uploads.length > 0 && <aside className="upload-panel" aria-label="Upload progress" aria-live="polite">
      <header>
        <div>
          <b>{activeUploadCount ? `Uploading ${activeUploadCount} file${activeUploadCount === 1 ? "" : "s"}` : failedUploadCount ? "Uploads need attention" : "Uploads complete"}</b>
          <small>{explorer.uploads.length} file{explorer.uploads.length === 1 ? "" : "s"} in this upload{activeUploadCount && uploadEta ? ` · ${uploadEta}` : ""}</small>
        </div>
        <button onClick={() => explorer.clearUploads?.()} aria-label="Close upload progress">×</button>
      </header>
      <div className="upload-list" role="list">
        {explorer.uploads.map(upload => {
          const rowEta = formatUploadEta(upload.etaSeconds);
          const uploadingCopy = upload.progress >= 100
            ? "Finalizing…"
            : `Uploading · ${Math.round(upload.progress)}%${rowEta ? ` · ${rowEta}` : ""}`;
          return <div className={"upload-row upload-" + upload.status} key={upload.id} role="listitem">
            <span className="upload-file-icon" aria-hidden="true"></span>
            <span className="upload-file-name" title={upload.name}>{upload.name}</span>
            <small title={upload.error || upload.status}>{upload.status === "failed" ? upload.error || "Upload failed" : upload.status === "completed" ? "Uploaded" : upload.status === "queued" ? "Queued" : uploadingCopy}</small>
            <span className="upload-status-icon" aria-label={upload.status === "failed" ? upload.error || "Upload failed." : upload.status === "completed" ? "Completed" : upload.status === "queued" ? "Queued" : `${Math.round(upload.progress)}% uploaded`}>
              {(upload.status === "queued" || upload.status === "uploading") && <svg viewBox="0 0 24 24" aria-hidden="true">
                <circle className="upload-progress-track" cx="12" cy="12" r="9" pathLength="100" />
                <circle className="upload-progress-value" cx="12" cy="12" r="9" pathLength="100" strokeDasharray="100" strokeDashoffset={100 - upload.progress} />
              </svg>}
              {upload.status === "failed" ? "!" : ""}
            </span>
          </div>;
        })}
      </div>
    </aside>}
    {confirm && createPortal(<div
      className="confirm-dialog-backdrop"
      onMouseDown={event => event.target === event.currentTarget && setConfirm(null)}
    >
      <section className="confirm-dialog" role="alertdialog" aria-modal="true" aria-labelledby="confirm-dialog-title" aria-describedby="confirm-dialog-message">
        <span className="confirm-dialog-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24"><path d="M12 3 2.8 19h18.4L12 3Z" /><path d="M12 9v4m0 3h.01" /></svg>
        </span>
        <div className="confirm-dialog-copy">
          <span>CONFIRMATION</span>
          <h2 id="confirm-dialog-title">Confirm action</h2>
          <p id="confirm-dialog-message">{confirm.message}</p>
        </div>
        <div className="confirm-dialog-actions">
          <button type="button" className="secondary" onClick={() => setConfirm(null)}>Cancel</button>
          <button type="button" className="primary" autoFocus onClick={confirm.run}>Confirm</button>
        </div>
      </section>
    </div>, document.body)}
  </main>;
}