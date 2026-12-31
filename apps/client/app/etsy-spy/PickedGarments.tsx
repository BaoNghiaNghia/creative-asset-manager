import {useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {GARMENT_CODES, type GarmentCode, type Listing, type TikTokListingView} from "./api";
import {resolveTargetGarments} from "./GarmentBundleBar";
import {ListingImageCell, MediaCover, savedMediaSets} from "./ListingImageCell";
import {TikTokListingCell} from "./TikTokListingCell";
import {garmentVideo, getVideoUgcState, VideoUGCCell, VideoUgcThumbnail} from "./VideoUGCCell";
import "./PickedGarments.css";

type Tone = "ok" | "wait" | "work" | "review" | "idle";
type Signal = {tone: Tone; label: string; hint?: string};
export type GarmentMode = "overview" | "keywords";
export type GarmentFilter = {sku: GarmentCode | ""; status: "all" | "images" | "video" | "review"};
export const allGarments: GarmentFilter = {sku: "", status: "all"};

function seoSignal(draft?: TikTokListingView, bundleStatus?: string): Signal {
  const status = draft?.status || bundleStatus;
  // Picked receives bounded previews of validated copy. The API projects a
  // completed job with a result as needs_fact_check, even after generation.
  if (status === "needs_fact_check" || status === "completed") {
    const title = draft?.title_preview?.trim();
    const term = draft?.search_terms_preview?.find(value => value?.trim())?.trim();
    return title && term
      ? {tone:"ok", label:"Đã duyệt", hint:term}
      : {tone:"idle", label:"Thiếu dữ liệu", hint:"Chưa đủ tiêu đề và từ khóa SEO."};
  }
  if (status === "failed") return {tone:"review", label:"Tạo lỗi"};
  if (status === "processing") return {tone:"work", label:"Đang tạo"};
  if (status === "pending" || status === "retry") return {tone:"wait", label:"Đang chờ"};
  if (status === "cancelled") return {tone:"idle", label:"Đã hủy"};
  return {tone:"idle", label:"Chưa tạo"};
}

/** Use only listing summaries. A cover or a job receipt alone is never a verified video. */
export function garmentSets(item: Listing) {
  const targets = resolveTargetGarments(item);
  const saved = savedMediaSets(item, targets);
  const codes = new Set([...targets, ...saved.map(b => b.garmentCode)]);
  return Array.from(codes, code => {
    const bundle = item.garmentBundles?.find(b => b.garmentCode === code);
    const badge = saved.find(b => b.garmentCode === code) ?? {garmentCode:code, count:0};
    const target = bundle?.imageTarget || 10;
    const draft = item.tiktokListingByGarment?.[code] ??
      (code === (item.tiktokListing?.garmentCode ?? "C1717") ? item.tiktokListing : undefined);
    const seo = seoSignal(draft?.garmentCode && draft.garmentCode !== code ? undefined : draft, bundle?.tiktokStatus);
    const {view, files} = garmentVideo(item, code);
    const status = view?.status || bundle?.videoStatus || "not_queued";
    const state = getVideoUgcState(status);
    let video: Signal;
    if (files.length) {
      video = {tone:"ok", label:"Đã lưu", hint:files.map(file => file.aspectRatio).join(" / ")};
    } else if (status === "qa_hold" || bundle?.imagePlanState === "review") {
      video = {tone:"review", label:"Chờ QA ảnh", hint:"Cần kiểm tra ảnh trước khi tạo video."};
    } else if (state.tone === "attention" || status === "failed") {
      video = {tone:"review", label:status === "failed" ? "Tạo lỗi" : state.label, hint:state.hint};
    } else if (state.tone === "processing" || view?.regeneratingAspectRatios?.length) {
      video = {tone:"work", label:"Đang tạo"};
    } else if (bundle?.videoReady || view?.verticalReady) {
      video = {tone:"wait", label:"Chờ đồng bộ", hint:"Chưa có tệp phát được trong danh sách."};
    } else if (bundle?.state === "queued") {
      video = {tone:"idle", label:"Chờ bộ trước"};
    } else if (badge.count < target) {
      video = {tone:"wait", label:"Chờ ảnh", hint:"Còn thiếu " + (target - badge.count) + " ảnh."};
    } else {
      video = {tone:state.tone === "idle" ? "idle" : "wait", label:state.label, hint:state.hint};
    }
    return {code, badge, target, seo, video, files};
  });
}
type SetInfo = ReturnType<typeof garmentSets>[number];
export type PickedSetRow = {item: Listing; sets: SetInfo[]};
const scopes = [
  ["all","Tất cả", () => true],
  ["images","Thiếu ảnh", (s: SetInfo) => s.badge.count < s.target],
  ["video","Chờ video", (s: SetInfo) => s.badge.count >= s.target && !s.files.length && s.video.tone !== "review"],
  ["review","Cần xử lý", (s: SetInfo) => s.video.tone === "review"],
] as const;

export function pickedPage(items: Listing[], filter: GarmentFilter) {
  const scoped = items.map(item => ({item, sets: garmentSets(item).filter(s => !filter.sku || s.code === filter.sku)}));
  const counts = scopes.map(([status, label, test]) => ({
    status, label, count:scoped.reduce((n, row) => n + row.sets.filter(test).length, 0),
  }));
  const match = scopes.find(([status]) => status === filter.status)![2];
  const rows = scoped.map(({item,sets}) => ({item,sets:sets.filter(match)})).filter(row => row.sets.length);
  return {counts, rows};
}

export function GarmentToolbar({mode, setMode, filter, onFilter, counts}: {
  mode: GarmentMode; setMode: (value: GarmentMode) => void;
  filter: GarmentFilter; onFilter: (value: GarmentFilter) => void;
  counts: ReturnType<typeof pickedPage>["counts"];
}) {
  return <div className="picked-toolbar">
    <div className="picked-scopes" role="group" aria-label="Lọc bộ áo trên trang hiện tại">
      <span>Áo trên trang</span>
      {counts.map(({status,label,count}) => <button type="button" key={status}
        aria-pressed={status === filter.status} onClick={() => onFilter({...filter,status})}>
        {label} <b>{count}</b>
      </button>)}
    </div>
    <select aria-label="Lọc mã áo trên trang" value={filter.sku}
      onChange={e => onFilter({...filter,sku:e.target.value as GarmentFilter["sku"]})}>
      <option value="">Tất cả áo</option>
      {GARMENT_CODES.map(code => <option key={code}>{code}</option>)}
    </select>
    <div className="picked-modes" role="group" aria-label="Chế độ hiển thị bộ áo">
      <button type="button" aria-pressed={mode === "overview"} onClick={() => setMode("overview")}>Tổng quan</button>
      <button type="button" aria-pressed={mode === "keywords"} onClick={() => setMode("keywords")}>Từ khóa</button>
    </div>
  </div>;
}

const glyph = {
  ok:"M5 12l4 4 10-10", wait:"M12 6v6l4 2", work:"M9 7l7 5-7 5z",
  review:"M12 6v7m0 4v.3", idle:"M8 12h8",
};
function StatusButton({kind,set,size,onOpen}: {
  kind:"seo"|"video"; set:SetInfo; size:number; onOpen:(button:HTMLButtonElement)=>void;
}) {
  const {label,tone,hint} = set[kind];
  const name = kind === "seo" ? "SEO" : "UGC";
  const title = set.code + " · " + (kind === "seo" ? "TikTok SEO" : "Video UGC") + " · " + label + (hint ? " · "+hint : "");
  return <button type="button" className="picked-signal" data-kind={kind} data-tone={tone}
    title={title} aria-label={title} aria-haspopup="dialog" onClick={e => onOpen(e.currentTarget)}>
    <span><svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><path d={glyph[tone]}/></svg>
      {name}</span>
    {size < 4 && <strong>{label}</strong>}
  </button>;
}

function PendingVideo({set,onClose}: {set:SetInfo; onClose:()=>void}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return createPortal(<dialog ref={ref} className="picked-video-status" aria-label={"Video UGC " + set.code}
    onClose={onClose} onClick={e => {if (e.target === e.currentTarget) ref.current?.close();}}>
    <div><b>{set.code} · Video UGC</b>
      <p>{set.video.label} · {set.badge.count}/{set.target} ảnh</p>
      {set.video.hint && <p>{set.video.hint}</p>}
      <button type="button" onClick={() => ref.current?.close()}>Đóng</button>
    </div>
  </dialog>,document.body);
}

export function PickedGarmentCells({item,sets,mode,active,onSelect,canManage,optimizerEnabled,onChanged,onPreviewStart,sourceSort}: {
  item:Listing; sets:SetInfo[]; mode:GarmentMode; active:GarmentCode; onSelect:(sku:GarmentCode)=>void;
  canManage:boolean; optimizerEnabled:boolean; onChanged:()=>void; onPreviewStart:()=>void;
  sourceSort?:"extension"|"muse"|"recent";
}) {
  const [detail,setDetail] = useState<{kind:"seo"|"video"; code:GarmentCode; trigger:HTMLButtonElement} | null>(null);
  const overview = mode === "overview";
  const selected = detail?.code ?? active;
  const close = () => { setDetail(null); detail?.trigger.focus({preventScroll:true}); };
  const choose = (code:GarmentCode) => {
    onSelect(code);
    setDetail(prev => prev && {...prev,code});
  };
  const open = (kind:"seo"|"video", code:GarmentCode, trigger:HTMLButtonElement) => {
    onPreviewStart();
    onSelect(code);
    setDetail({kind,code,trigger});
  };
  const current = sets.find(s => s.code === selected);
  const common = {item, garmentCode:selected, onSelectGarment:choose};
  const writable = canManage && resolveTargetGarments(item).includes(selected);
  return <>
    <ListingImageCell {...common} sourceSort={sourceSort} overview={overview} canDelete={writable}
      onImageDeleted={onChanged} onPreviewStart={onPreviewStart} renderSets={show =>
        <div className="etsy-media-sets picked-strip" data-size={sets.length} data-mode={mode}>
          {sets.map(set => {
            const code = set.code;
            const selectFirst = !overview && active !== code;
            return <div key={code} className="picked-pack" role="group" aria-label={"Bộ áo " + code}
              data-code={code} data-current={sets.length > 1 && code === active}>
              <MediaCover badge={set.badge} pageTitle={item.pageTitle} target={set.target}
                current={sets.length > 1 && code === active} selectFirst={selectFirst}
                onOpen={sku => { onSelect(sku); if (!selectFirst) show(sku); }}/>
              {overview && <div className="picked-signals">
                <StatusButton kind="seo" set={set} size={sets.length} onOpen={trigger => open("seo",code,trigger)}/>
                {set.files.length ? <button type="button" className="picked-video-button" data-kind="video"
                  aria-haspopup="dialog" aria-label={"Phát video UGC " + code + " · " + set.video.hint}
                  title={"Phát video UGC " + code + " · " + set.video.hint}
                  onClick={event => open("video",code,event.currentTarget)}>
                  <VideoUgcThumbnail item={item} code={code} files={set.files}/>
                </button> : <StatusButton kind="video" set={set} size={sets.length}
                  onOpen={trigger => open("video",code,trigger)}/>}
              </div>}
            </div>;
          })}
        </div>}/>
    {(!overview || detail?.kind === "seo") &&
      <TikTokListingCell {...common} canManage={writable} optimizerEnabled={optimizerEnabled}
        onQueued={onChanged} onDialogClose={overview ? close : undefined}/>}
    {overview && detail?.kind === "video" && current && !current.files.length
      ? <PendingVideo set={current} onClose={close}/>
      : (!overview || detail?.kind === "video") && <VideoUGCCell {...common} canDelete={writable}
        onRegenerated={onChanged} onDialogClose={overview ? close : undefined}/>}
  </>;
}
